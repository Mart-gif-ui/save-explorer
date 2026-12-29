"""Semantic transactions on a user-supplied single-version archive (not bundled)."""

from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.parsers.gta_vi import GtaViEngine, read_slot, restore_slot
from core.parsers.gta_vi_codec import Asav, companion
from core.parsers.gta_vi_fields import OWNERS, SemanticModel, h, key_label, names


class NamesTests(unittest.TestCase):
    def test_dictionary_present_and_hashed(self):
        maps = names()
        self.assertGreater(len(maps["items"]), 5000)
        self.assertEqual(h("currency_cash"), 0x7C407083)
        for group in ("items", "slots", "stat_bases", "stat_owners", "stat_qualifiers"):
            for code, name in maps[group].items():
                self.assertIn(int(code, 16), (h(name), h(name.lower())), (group, code, name))

    def test_labels_preserve_original_hash(self):
        self.assertIn("Inventory", key_label("$0xd3f59a5e"))
        self.assertIn("$0xd3f59a5e", key_label("$0xd3f59a5e"))
        self.assertEqual(key_label("$0x00000000"), "$0x00000000")


@unittest.skipUnless(os.environ.get("GTA_VI_TEST_ZIP"), "No private test slot supplied")
class SemanticSlotTests(unittest.TestCase):
    def test_sequential_transaction_roundtrip_and_restore(self):
        path = Path(os.environ["GTA_VI_TEST_ZIP"])
        before = hashlib.sha256(path.read_bytes()).digest()
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(path) as z:
            entries = [info for info in z.infolist() if not info.is_dir()]
            self.assertEqual(len(entries), 4)
            self.assertLess(sum(info.file_size for info in entries), 16 * 1024 * 1024)
            files = {Path(info.filename).name: z.read(info) for info in entries}
            self.assertEqual(set(files), {"0", "1", "blobs", "manifest"})
            code = files["0"][0x128:0x130].decode("ascii")
            self.assertRegex(code, r"^SARC[0-9]{4}$")
            folder = Path(tmp) / "saves" / ("0" * 16) / "11111111-2222-3333-4444-555555555555" / code / "v1"
            folder.mkdir(parents=True)
            for name, value in files.items():
                (folder / name).write_bytes(value)
            source = folder / "0"
            original = source.read_bytes()
            engine = GtaViEngine()
            data = engine.open(str(source))
            self.assertTrue(engine.editable, data.warnings)
            model = data.metadata["semantic"]
            quick = data.metadata["semantic_nodes"]
            self.assertEqual(model.issues, [])
            self.assertTrue(
                all(
                    ident in quick
                    for ident in ("wallet:lucia", "wallet:jason", "bank:checking", "bank:savings")
                )
            )
            self.assertTrue(model.stat_rows)
            self.assertTrue(model.stat_limits)
            for ident in ("wallet:lucia", "bank:checking"):
                self.assertFalse(engine.apply_edit(data, quick[ident], model.fields[ident].maximum + 1))
            self.assertFalse(engine.apply_edit(data, quick["wallet:lucia"], True))
            self.assertEqual(data.metadata["changes"], {})
            self.assertTrue(engine.apply_edit(data, quick["bank:checking"], 1))
            self.assertTrue(engine.undo(data))
            self.assertFalse(data.dirty)
            self.assertEqual(data.metadata["changes"], {})
            self.assertFalse(engine.undo(data))
            edits = {}
            for ident in ("wallet:lucia", "wallet:jason", "bank:checking", "bank:savings", "relationship"):
                f = model.fields[ident]
                edits[ident] = f.maximum if f.value != f.maximum else f.minimum
            for group in ("Предметы", "Боеприпасы", "Атрибуты · Люсия", "Атрибуты · Джейсон"):
                f = next(
                    f for f in model.fields.values() if f.group.startswith(group) and f.value < f.maximum
                )
                edits[f.ident] = f.value + 1
            progress = next(
                f.ident for f in model.fields.values() if f.label.startswith("Общая статистика (%)")
            )
            edits[progress] = 42.0
            mission_snapshot = {
                f.ident: f.value for f in model.fields.values() if f.ident.startswith("progress:record:")
            }
            self.assertTrue(mission_snapshot)
            for node in data.metadata["pages"]["Сюжетный прогресс"].walk():
                self.assertFalse(node.meta.get("editable"))
            savings = {o: model._stat("moneyownednowsavings", o).value for o in OWNERS}
            initial = quick["bank:savings"].value
            for mirror in savings.values():
                if mirror != initial and mirror <= model.fields["bank:savings"].maximum:
                    self.assertTrue(engine.apply_edit(data, quick["bank:savings"], mirror))
            for ident, new in edits.items():
                self.assertTrue(
                    engine.apply_edit(data, quick[ident], new), data.metadata.get("gta_edit_error")
                )
                self.assertEqual(quick[ident].value, new)
            item = next(ident for ident in edits if ident.startswith("item:"))
            self.assertFalse(engine.apply_edit(data, quick[item], 0))
            stat = model._stat("moneyownednow", 0xC0000002)
            self.assertFalse(engine.apply_edit(data, data.metadata["raw_nodes"][stat.start], 1))
            counter = next(iter(model.stat_limits))
            node = data.metadata["stat_nodes"][counter]
            new_count = int(node.value == 0)
            for invalid in (-1, model.stat_limits[counter][1] + 1):
                self.assertFalse(engine.apply_edit(data, node, invalid))
            self.assertTrue(engine.apply_edit(data, node, new_count))
            self.assertEqual(data.metadata["raw_nodes"][counter].value, new_count)
            desired = data.metadata["asav"].document.rebuild(data.metadata["changes"])
            output = Path(tmp) / "semantic.zip"
            engine.save(data, str(output))
            self.assertEqual(source.read_bytes(), original)
            with zipfile.ZipFile(output) as out:
                new = out.read(next(n for n in out.namelist() if n.endswith("/0")))
                meta = out.read(next(n for n in out.namelist() if n.endswith("/1")))
                self.assertEqual(companion(new, meta), meta)
                doc = Asav.open(new).document
                self.assertEqual(doc.jsav, desired)
                after = SemanticModel(doc)
                self.assertEqual(after.issues, [])
                for ident, val in edits.items():
                    self.assertEqual(after.fields[ident].value, val, ident)
                self.assertEqual(
                    {
                        f.ident: f.value
                        for f in after.fields.values()
                        if f.ident.startswith("progress:record:")
                    },
                    mission_snapshot,
                )
                for owner, (char, _) in OWNERS.items():
                    checking = edits["bank:checking"]
                    self.assertEqual(after._stat("moneyownednowbank", owner).value, checking)
                    self.assertEqual(
                        after._stat("moneyownednow", owner).value, checking + edits["wallet:" + char]
                    )
                    expected = edits["bank:savings"] if savings[owner] == initial else savings[owner]
                    self.assertEqual(after._stat("moneyownednowsavings", owner).value, expected)
                for k, v in (("1e1e8a08", edits["bank:checking"]), ("f4a14422", edits["bank:savings"])):
                    self.assertEqual(after._ledger(k)[1].value, v)
                self.assertEqual(
                    next(t.value for _, _, _, t in after.stat_rows if t.start in after.stat_limits), new_count
                )
            self.assertFalse(data.dirty)
            self.assertTrue(engine.undo(data))
            self.assertTrue(data.dirty)
            rollback = Path(tmp) / "rollback.zip"
            restore_slot(read_slot(source), output, rollback, lambda _: True)
            self.assertEqual(source.read_bytes(), new)
            with zipfile.ZipFile(rollback) as old:
                self.assertEqual(old.read(next(n for n in old.namelist() if n.endswith("/0"))), original)
            restore_slot(read_slot(source), rollback, Path(tmp) / "edited-backup.zip", lambda _: True)
            for name, payload in files.items():
                self.assertEqual((folder / name).read_bytes(), payload)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)


if __name__ == "__main__":
    unittest.main()
