"""Проверки каталога и ZIP-копий на вымышленных данных без содержимого игры."""
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from core.parsers.gta_vi import GtaViEngine, backup_slot, find_slots, read_slot, restore_slot
from ui.main_window import MainWindow
from ui.widgets.gta_slots import SlotDialog


def sample(folder: Path, code="SARC0000", title="Тест", timestamp=1700000000) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    data = bytearray(368)
    data[:4] = b"ASAV"
    data[4] = 2
    data[8] = 1
    data[32:40] = timestamp.to_bytes(8, "little")
    name = title.encode("utf-16le")
    data[40:40 + len(name)] = name
    data[296:296 + len(code)] = code.encode()
    (folder / "0").write_bytes(data)
    for name in ("1", "blobs", "manifest"):
        (folder / name).write_bytes(b"fixture")
    return folder / "0"


class SlotFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.saves = self.tmp / "saves"
        self.game = self.saves / ("0" * 16) / "11111111-2222-3333-4444-555555555555"
        self.folder = self.game / "SARC0000~aaaaaaaaaaaaaaaa"
        self.source = sample(self.folder / "v1")
        self.target = self.tmp / "backup.zip"


class SlotTests(SlotFixture):
    def test_only_slots_in_date_order(self):
        sample(self.game / "Player~abc" / "v2", "Player")
        sample(self.game / "SettingsProfileSettings~123" / "v1", "SettingsProfileSettings")
        sample(self.game / "SARC0015~efab" / "v37", "SARC0015", "(Автосохранение) Тест", 1700000900)
        slots, problems = find_slots(self.saves)
        self.assertEqual(problems, [])
        self.assertEqual([s.code for s in slots], ["SARC0015", "SARC0000"])
        self.assertEqual(slots[0].kind, "Автосохранение")
        self.assertEqual(slots[1].title, "Тест")
        self.assertEqual(slots[0].platform, "Xbox")
        self.assertEqual(find_slots(self.folder)[0], [slots[1]])
        self.assertEqual(find_slots(self.source.parent)[0], [slots[1]])

    def test_bad_or_mismatched_title_is_skipped(self):
        sample(self.game / "SARC0003" / "v3", "SARC0004")
        bad = sample(self.game / "SARC0005" / "v8", "SARC0005")
        bad.write_bytes(b"ASAV")
        slots, issues = find_slots(self.saves)
        self.assertEqual(len(slots), 1)
        self.assertEqual(len(issues), 2)
        self.assertFalse(GtaViEngine.detect(str(bad)))

    def test_non_slot_record_is_ignored_even_with_slot_name(self):
        data = bytearray(self.source.read_bytes())
        data[8] = 0
        self.source.write_bytes(data)
        self.assertFalse(GtaViEngine.detect(str(self.source)))
        self.assertFalse(find_slots(self.saves)[0])

    def test_backup_includes_all_versions_and_only_one_slot(self):
        sample(self.folder / "v2", title="Другое название")
        sample(self.game / "SARC0015" / "v3", "SARC0015")
        (self.folder / "extra").write_bytes(b"more")
        before = {p.relative_to(self.tmp).as_posix(): p.read_bytes()
                  for p in self.folder.rglob("*") if p.is_file()}
        self.assertEqual(backup_slot(read_slot(self.source), self.target), 9)
        with zipfile.ZipFile(self.target) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(before))
            for name, original in before.items():
                self.assertEqual(archive.read(name), original)
                self.assertEqual((self.tmp / name).read_bytes(), original)

    def test_refuse_collisions_and_inside_saves(self):
        slot = read_slot(self.source)
        self.target.write_bytes(b"keep")
        for path in (self.target, self.saves / "copy.zip", self.folder / "copy.zip", self.source):
            with self.subTest(path=path), self.assertRaises(ValueError):
                backup_slot(slot, path)
        self.assertEqual(self.target.read_bytes(), b"keep")

    def test_invalid_or_incomplete_source(self):
        slot = read_slot(self.source)
        (self.source.parent / "1").write_bytes(b"")
        self.assertEqual(slot.missing, ["1"])
        with self.assertRaises(ValueError):
            backup_slot(slot, self.target)
        sample(self.source.parent, title="Другая миссия")
        with self.assertRaises(ValueError):
            backup_slot(slot, self.target)
        self.assertFalse(self.target.exists())

    def test_interrupted_backup_leaves_no_broken_file(self):
        with patch.object(zipfile.ZipFile, "write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            backup_slot(read_slot(self.source), self.target)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.source.exists())

    def test_change_during_backup(self):
        original_write = zipfile.ZipFile.write

        def write_and_change(archive, path, *args, **kwargs):
            result = original_write(archive, path, *args, **kwargs)
            if path.name == "manifest":
                path.write_bytes(b"changed")
            return result

        with patch.object(zipfile.ZipFile, "write", write_and_change), self.assertRaises(ValueError):
            backup_slot(read_slot(self.source), self.target)
        self.assertFalse(self.target.exists())

    def test_header_only_copy_has_no_slot_backup(self):
        path = self.tmp / "0"
        path.write_bytes(self.source.read_bytes())
        slot = read_slot(path)
        self.assertIsNone(slot.folder)
        with self.assertRaises(ValueError):
            backup_slot(slot, self.target)


class RestoreTests(SlotFixture):
    def setUp(self):
        super().setUp()
        self.rollback = self.tmp / "rollback.zip"
        self.old = read_slot(self.source)
        backup_slot(self.old, self.target)
        self.source.parent.rename(self.folder / "v2")
        self.current = read_slot(sample(self.folder / "v2", title="Новый прогресс"))

    def restore(self, confirm=lambda versions: True):
        return restore_slot(self.current, self.target, self.rollback, confirm)

    def test_round_trip_with_different_versions(self):
        neighbor = sample(self.game / "SARC0015" / "v8", "SARC0015")
        original = neighbor.read_bytes()
        current_bytes = self.current.path.read_bytes()
        self.assertEqual(self.restore(), self.old)
        self.assertFalse(self.current.path.exists())
        self.assertEqual(neighbor.read_bytes(), original)
        with zipfile.ZipFile(self.rollback) as archive:
            self.assertEqual(archive.read(self.current.path.relative_to(self.tmp).as_posix()), current_bytes)
        restored = restore_slot(self.old, self.rollback, self.tmp / "again.zip", lambda versions: True)
        self.assertEqual(restored, self.current)

    def test_cancel_and_existing_rollback(self):
        self.assertIsNone(self.restore(lambda versions: False))
        self.assertFalse(self.rollback.exists())
        self.rollback.write_bytes(b"keep")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertEqual(self.rollback.read_bytes(), b"keep")
        self.assertEqual(read_slot(self.current.path), self.current)

    def test_reject_unsafe_or_incompatible_archives(self):
        with zipfile.ZipFile(self.target) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        key = self.source.relative_to(self.tmp).as_posix()
        for bad in (
            {name: value for name, value in entries.items() if not name.endswith("/manifest")},
            {name.replace("0" * 16, "a" * 16): value for name, value in entries.items()},
            {**entries, key: b"ASAV"},
            {**entries, key: entries[key][:4] + b"\x01" + entries[key][5:]},
            {**entries, key.replace("v1/0", "../outside"): b"bad"},
            {**entries, key.replace("v1/0", "v1/0:stream"): b"bad"},
            {**entries, key.replace("v1/0", "V1/0"): b"bad"},
        ):
            with zipfile.ZipFile(self.target, "w") as archive:
                for name, value in bad.items():
                    archive.writestr(name, value)
            with self.assertRaises(ValueError):
                self.restore(lambda versions: self.fail("Недопустимый архив дошёл до подтверждения"))
            self.assertFalse(self.rollback.exists())
            self.assertEqual(read_slot(self.current.path), self.current)

    def test_change_during_confirmation(self):
        def change(versions):
            (self.current.path.parent / "1").write_bytes(b"changed")
            return True

        with self.assertRaises(ValueError):
            self.restore(change)
        self.assertEqual(read_slot(self.current.path), self.current)

    def test_multiple_versions_open_newest_and_keep_all(self):
        extra = sample(self.folder / "v3", title="Третий слот", timestamp=1700000010)
        multi = self.tmp / "multi.zip"
        backup_slot(self.current, multi)
        self.restore()
        newest = restore_slot(self.old, multi, self.tmp / "safe.zip", lambda versions: len(versions) == 2)
        self.assertEqual(newest.path, extra)
        self.assertEqual(read_slot(self.current.path), self.current)

    def test_corrupt_zip_does_not_replace_slot(self):
        self.target.write_bytes(b"PK")
        with self.assertRaises(zipfile.BadZipFile):
            self.restore()
        self.assertFalse(self.rollback.exists())
        self.assertEqual(read_slot(self.current.path), self.current)

    def test_change_during_swap_preserves_new_data(self):
        rename = Path.rename

        def change_when_moved(path, target):
            result = rename(path, target)
            if path == self.folder:
                (target / "v2" / "1").write_bytes(b"late update")
            return result

        with patch.object(Path, "rename", change_when_moved), self.assertRaises(ValueError):
            self.restore()
        self.assertEqual((self.current.path.parent / "1").read_bytes(), b"late update")
        self.assertEqual(read_slot(self.current.path), self.current)

    def test_failure_during_swap_restores_original(self):
        rename = Path.rename

        def fail_install(path, target):
            if target == self.folder and path.name == self.folder.name:
                raise OSError("locked")
            return rename(path, target)

        with patch.object(Path, "rename", fail_install), self.assertRaises(OSError):
            self.restore()
        self.assertEqual(read_slot(self.current.path), self.current)
        self.assertTrue(self.rollback.exists())


class SlotUiTests(SlotFixture):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.win = MainWindow(plugin_dir=str(self.tmp))
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.DeferredDelete)
        self.addCleanup(self.win.deleteLater)
        self.addCleanup(self.win.close)
        self.dialog = SlotDialog(self.win, self.saves)

    def test_dialog_backup_and_refresh(self):
        self.assertEqual(self.dialog.listing.topLevelItemCount(), 1)
        self.assertTrue(self.dialog.backup.isEnabled())
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.target), "")), \
                patch.object(QMessageBox, "information") as success:
            self.dialog.backup.click()
        success.assert_called_once()
        with zipfile.ZipFile(self.target) as archive:
            self.assertEqual(len(archive.namelist()), 4)
        (self.source.parent / "blobs").unlink()
        self.dialog.reload()
        self.assertFalse(self.dialog.backup.isEnabled())
        self.assertTrue(self.dialog.inspect.isEnabled())
        self.dialog.root = self.tmp / "none"
        self.dialog.reload()
        self.assertFalse(self.dialog.inspect.isEnabled())
        self.assertIsNone(self.dialog.selected)

    def test_restore_action_cancel_then_restore_and_reopen(self):
        backup_slot(read_slot(self.source), self.target)
        self.source.parent.rename(self.folder / "v5")
        current = sample(self.folder / "v5", title="Новый прогресс")
        self.win._slots_root = current.parent
        self.win._open_path(str(current))
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.target), "")), \
                patch.object(QMessageBox, "exec", side_effect=[QMessageBox.Cancel, QMessageBox.Yes]), \
                patch.object(QMessageBox, "information") as success:
            self.win.act_restore.trigger()
            self.assertTrue(current.exists())
            self.assertFalse(list(self.tmp.glob("*before*.zip")))
            self.win.act_restore.trigger()
            success.assert_called_once()
        self.assertEqual(self.win.data.metadata["slot"], read_slot(self.source))
        self.assertEqual(self.win._slots_root, self.folder)
        self.assertEqual(len(list(self.tmp.glob("*before*.zip"))), 1)

    def test_read_only_and_back_to_json(self):
        widths = [self.win.tree.columnWidth(c) for c in (0, 1)]
        self.win._open_path(str(self.source))
        self.assertEqual(self.win.engine.engine_name, "gta_vi")
        self.assertFalse(self.win.act_save.isEnabled())
        self.assertFalse(self.win.act_import.isEnabled())
        self.assertTrue(self.win.act_restore.isEnabled())
        self.assertFalse(self.win.btn_edit.isEnabled())
        self.assertTrue(self.win.act_save_copy.isEnabled())
        self.assertEqual(self.win.hex_view.data_size(), self.source.stat().st_size)
        with patch("ui.main_window.save_slot_zip", return_value=None) as save:
            self.win.act_save_copy.trigger()
        save.assert_called_once()
        normal = self.tmp / "game.json"
        normal.write_text('{"value":1}', encoding="utf-8")
        self.win._open_path(str(normal))
        self.assertEqual(widths, [self.win.tree.columnWidth(c) for c in (0, 1)])
        self.assertTrue(self.win.act_save.isEnabled())
        self.assertEqual(self.win.act_save_copy.text(), "Сохранить копию")
        self.assertEqual(self.win.act_restore.text(), "Восстановить из копии")
        self.assertTrue(self.win.btn_edit.isEnabled())


if __name__ == "__main__":
    unittest.main()
