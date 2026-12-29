"""Offline regression fixtures; no game data is included."""

import hashlib
import os
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from core.parsers.gta_vi import GtaViEngine, find_slots, read_slot, restore_slot
from core.parsers.gta_vi_codec import (
    HDR,
    Asav,
    Document,
    _sha_continue,
    companion,
    compress,
    crypt,
    header_hash,
    integrity,
)


def fixture():
    # Deliberately duplicate keys, include UTF-8, and vary edit length.
    a = b'{"C":{"$0x12345678":{"x":1,"x":2,"text":"\xd0\xbc"}}}'
    b = b'{"S":{"$0x12345678":{"other":3}}}'
    pre = b'{"CodeSaveBlocks":['
    mid = b'], "ScriptSaveBlocks":['
    body = pre + a + mid + b + b"]}"
    off = 64
    jsav = bytearray(struct.pack("<4sIII", b"JSAV", 3, 1, 1))
    jsav += struct.pack("<5I", 0x12345678, 1, 0, off + len(pre), len(a))
    jsav += struct.pack("<5I", 0x12345678, 1, 0, off + len(pre) + len(a) + len(mid), len(b))
    jsav += bytes(off - len(jsav)) + body
    jsav += bytes(16 - len(jsav) % 16)
    comp = compress(jsav)
    pad = 16 - len(comp) % 16
    ct = crypt(comp + bytes([pad]) * pad)
    hdr = bytearray(HDR)
    hdr[:4] = b"ASAV"
    struct.pack_into("<7I", hdr, 4, 2, 1, 3, 0x180, HDR, HDR + len(comp), HDR + len(jsav))
    hdr[0x128:0x130] = b"SARC0000"
    struct.pack_into("<I", hdr, 0x168, HDR + len(ct) + 32)
    struct.pack_into("<I", hdr, 0x160, header_hash(hdr))
    data = bytes(hdr) + ct
    return data + integrity(data), bytes(jsav)


class CodecTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GTA_VI_KEY=os.urandom(32).hex()))
        self.raw, self.jsav = fixture()
        self.asav = Asav.open(self.raw)

    def test_sha256_standard_vector(self):
        standard = (
            0x6A09E667,
            0xBB67AE85,
            0x3C6EF372,
            0xA54FF53A,
            0x510E527F,
            0x9B05688C,
            0x1F83D9AB,
            0x5BE0CD19,
        )
        for data in (b"", b"abc", bytes(64), bytes(range(255))):
            self.assertEqual(_sha_continue(standard, data, 0), hashlib.sha256(data).digest())

    def test_noop_preserves_entire_container(self):
        self.assertEqual(self.asav.document.jsav, self.jsav)
        self.assertEqual(self.asav.encode({}), self.raw)

    def test_duplicate_keys_and_unicode_preserved(self):
        doc = self.asav.document
        _one, two, three = [t for t in doc.leaves.values() if type(t.value) is int]
        result = self.asav.encode({two.start: 123456, three.start: 9})
        new = Asav.open(result).document
        self.assertIn(b'"x":1,"x":123456', new.jsav)
        self.assertIn(b'"other":9', new.jsav)
        self.assertIn(b"\xd0\xbc", new.jsav)
        self.assertEqual(len(new.entries), 2)

    def test_type_and_invalid_position_rejected(self):
        leaf = next(t for t in self.asav.document.leaves.values() if type(t.value) is int)
        with self.assertRaises(ValueError):
            self.asav.encode({leaf.start: "number"})
        with self.assertRaises(ValueError):
            self.asav.encode({-1: 0})

    def test_corruption_rejected(self):
        for pos in (0x160, HDR + 2, len(self.raw) - 1):
            b = bytearray(self.raw)
            b[pos] ^= 1
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                Asav.open(bytes(b))

    def test_bad_index_rejected(self):
        broken = bytearray(self.jsav)
        broken[28] ^= 1
        with self.assertRaises(ValueError):
            Document.parse(bytes(broken))

    def test_companion_roundtrip(self):
        meta = bytearray(296)
        struct.pack_into("<I", meta, 0, 6)
        value = companion(self.raw, meta)
        self.assertEqual(companion(self.raw, value), value)
        leaf = next(t for t in self.asav.document.leaves.values() if type(t.value) is int)
        edited = self.asav.encode({leaf.start: 33})
        self.assertNotEqual(companion(edited, value), value)

    def test_export_and_restore_with_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            version = root / "saves" / ("0" * 16) / "11111111-2222-3333-4444-555555555555" / "SARC0000" / "v1"
            version.mkdir(parents=True)
            source = version / "0"
            source.write_bytes(self.raw)
            meta = bytearray(296)
            struct.pack_into("<I", meta, 0, 6)
            (version / "1").write_bytes(companion(self.raw, meta))
            (version / "blobs").write_bytes(bytes([2, 0, 0, 0]))
            (version / "manifest").write_bytes(b"fixture")
            slot = find_slots(root / "saves")[0][0]
            self.assertEqual(slot, read_slot(source))
            engine = GtaViEngine()
            data = engine.open(str(source))
            self.assertTrue(engine.editable)
            leaf = data.root.find(lambda n: n.meta.get("gta_offset") is not None and n.value == 2)
            self.assertTrue(engine.apply_edit(data, leaf, 700))
            output = root / "edited.zip"
            engine.save(data, str(output))
            self.assertEqual(source.read_bytes(), self.raw)
            with self.assertRaises(ValueError):
                engine.save(data, str(output))
            with zipfile.ZipFile(output) as archive:
                result = archive.read(next(n for n in archive.namelist() if n.endswith("/0")))
                info = archive.read(next(n for n in archive.namelist() if n.endswith("/1")))
                self.assertEqual(companion(result, info), info)
                self.assertIn(b'"x":700', Asav.open(result).document.jsav)
            backup = root / "before.zip"
            restore_slot(slot, output, backup, lambda _: True)
            self.assertEqual(source.read_bytes(), result)
            with zipfile.ZipFile(backup) as archive:
                self.assertEqual(
                    archive.read(next(n for n in archive.namelist() if n.endswith("/0"))), self.raw
                )

    def test_gta_navigation_filter_and_undo(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        from ui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "0"
            source.write_bytes(self.raw)
            win = MainWindow()
            win.show()
            win._open_path(str(source))
            app.processEvents()
            self.assertTrue(win.isVisible())
            self.assertEqual(win.gta_section.count(), 10)
            for i in range(10):
                win.gta_section.setCurrentIndex(i)
                self.assertIsNotNone(win.model.root_node())
                self.assertEqual(win.gta_settings.isVisible(), i == 9)
                self.assertEqual(win.gta_backups.isVisible(), i == 8)
            win.gta_section.setCurrentText("Расширенный редактор хешей")
            win.gta_diff.setChecked(False)
            win.search_edit.setText("0x12345678")
            win._on_search_changed()
            self.assertEqual(win.model.rowCount(), 2)
            win.search_edit.setText("value:2")
            win._on_search_changed()
            self.assertEqual(win.model.rowCount(), 1)
            node = win.model.root_node().find(lambda n: n.value == 2)
            win.tree.setCurrentIndex(win.model.index_from_node(node))
            with patch("ui.main_window.open_value_edit", return_value=(True, 7)):
                win._edit_value()
            self.assertEqual(win.model.rowCount(), 0)
            self.assertTrue(win.gta_undo.isEnabled())
            win.gta_undo.click()
            self.assertEqual(win.model.rowCount(), 1)
            self.assertFalse(win.data.dirty)
            self.assertEqual(node.value, 2)
            self.assertFalse(win.gta_undo.isEnabled())
            win.close()

    def test_standalone_export_undo_and_external_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "0"
            source.write_bytes(self.raw)
            engine = GtaViEngine()
            data = engine.open(str(source))
            nodes = data.metadata["raw_nodes"]
            script = next(n for n in nodes.values() if n.value == 3)
            self.assertFalse(engine.apply_edit(data, script, 0))
            node = next(n for n in nodes.values() if n.value == 2)
            self.assertTrue(engine.apply_edit(data, node, 177))
            target = Path(tmp) / "edited.asav"
            engine.save(data, str(target))
            self.assertFalse(data.dirty)
            self.assertEqual(source.read_bytes(), self.raw)
            reopened = GtaViEngine().open(str(target))
            self.assertTrue(any(n.value == 177 for n in reopened.metadata["raw_nodes"].values()))
            self.assertTrue(engine.undo(data))
            self.assertTrue(data.dirty)
            self.assertEqual(node.value, 2)
            source.write_bytes(b"changed")
            another = Path(tmp) / "changed.asav"
            with self.assertRaises(ValueError):
                engine.save(data, str(another))
            self.assertFalse(another.exists())

    def test_missing_local_key_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GTA_VI_KEY="invalid"):
            source = Path(tmp) / "0"
            source.write_bytes(self.raw)
            engine = GtaViEngine()
            data = engine.open(str(source))
            self.assertFalse(engine.editable)
            self.assertIn("gta_vi.key", data.warnings[0])

    def test_invalid_source_stays_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "0"
            p.write_bytes(self.raw[:-1] + bytes([self.raw[-1] ^ 1]))
            engine = GtaViEngine()
            data = engine.open(str(p))
            self.assertFalse(engine.editable)
            self.assertNotIn("asav", data.metadata)


@unittest.skipUnless(os.environ.get("GTA_VI_TEST_ZIP"), "No private test slot supplied")
class PrivateSlotTest(unittest.TestCase):
    def test_real_slot(self):
        path = Path(os.environ["GTA_VI_TEST_ZIP"])
        before = hashlib.sha256(path.read_bytes()).digest()
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(path) as archive:
            root = Path(tmp)
            # Read only one complete four-file version; choose a fresh local path
            # and never extract arbitrary paths from the supplied archive.
            files = [i for i in archive.infolist() if not i.is_dir()]
            self.assertEqual(len(files), 4)
            names = {Path(i.filename).name: i for i in files}
            self.assertEqual(set(names), {"0", "1", "blobs", "manifest"})
            self.assertLess(sum(i.file_size for i in files), 16 * 1024 * 1024)
            raw = archive.read(names["0"])
            code = raw[0x128:0x130].decode("ascii")
            self.assertRegex(code, r"^SARC[0-9]{4}$")
            version = root / "saves" / ("0" * 16) / "11111111-2222-3333-4444-555555555555" / code / "v1"
            version.mkdir(parents=True)
            for name, info in names.items():
                (version / name).write_bytes(archive.read(info))
            source = version / "0"
            engine = GtaViEngine()
            data = engine.open(str(source))
            self.assertTrue(engine.editable, data.warnings)
            asav = data.metadata["asav"]
            self.assertEqual(asav.encode({}), raw)
            self.assertEqual(companion(raw, (version / "1").read_bytes()), (version / "1").read_bytes())
            node = data.root.find(
                lambda n: (
                    n.meta.get("gta_offset") is not None
                    and n.meta.get("editable")
                    and type(n.value) is int
                    and 0 < n.value < 100
                )
            )
            self.assertIsNotNone(node)
            self.assertTrue(engine.apply_edit(data, node, node.value + 1))
            output = root / "edited.zip"
            engine.save(data, str(output))
            self.assertEqual(source.read_bytes(), raw)
            with zipfile.ZipFile(output) as out:
                new = out.read(next(n for n in out.namelist() if n.endswith("/0")))
                meta = out.read(next(n for n in out.namelist() if n.endswith("/1")))
                self.assertEqual(companion(new, meta), meta)
                self.assertEqual(
                    Asav.open(new).document.jsav, asav.document.rebuild(data.metadata["changes"])
                )
            rollback = root / "rollback.zip"
            restore_slot(read_slot(source), output, rollback, lambda _: True)
            self.assertEqual(source.read_bytes(), new)
            with zipfile.ZipFile(rollback) as backup:
                self.assertEqual(backup.read(next(n for n in backup.namelist() if n.endswith("/0"))), raw)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)


if __name__ == "__main__":
    unittest.main()
