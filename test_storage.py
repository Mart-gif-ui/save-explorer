"""Проверки сохранения на временных файлах, без игровых данных."""
import json
import pickle
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import py7zr

from core.parsers.archive import SevenZipEngine, ZipEngine
from core.parsers.binary import BinaryEngine
from core.parsers.json_db import JsonEngine, SqliteEngine
from core.parsers.renpy import RenPyEngine


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_backup_error_stops_overwrite(self):
        path = self.folder / "save.json"
        path.write_bytes(b'{"x": 1}')
        engine = JsonEngine()
        data = engine.open(str(path))
        engine.apply_edit(data, data.root.children[0], 2)
        with patch("shutil.copy2", side_effect=PermissionError("read only")), self.assertRaises(OSError):
            engine.save(data, str(path))
        self.assertEqual(path.read_bytes(), b'{"x": 1}')
        self.assertTrue(data.dirty)
        self.assertFalse(data.has_bak())

    def test_backup_is_original_after_two_saves(self):
        path = self.folder / "save.json"
        path.write_bytes(b'{"x": 1}')
        engine = JsonEngine()
        data = engine.open(str(path))
        for value in (2, 3):
            engine.apply_edit(data, data.root.children[0], value)
            engine.save(data, str(path))
        self.assertEqual(json.loads(path.read_bytes()), {"x": 3})
        self.assertTrue(data.restore_from_bak())
        self.assertEqual(path.read_bytes(), b'{"x": 1}')

    def test_binary_copy_includes_non_preview_bytes(self):
        path = self.folder / "game.bin"
        path.write_bytes(b"\x00" * (1024 * 1024) + b"END")
        copy = self.folder / "copy.bin"
        engine = BinaryEngine()
        with patch("core.parsers.binary.MAX_RAW", 4):
            data = engine.open(str(path))
        engine.save(data, str(copy))
        self.assertEqual(copy.read_bytes(), path.read_bytes())

    def test_zip_repeat_save_uses_current_archive(self):
        path = self.folder / "save.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("level.json", b'{"hp": 1}')
        target = self.folder / "copy.zip"
        engine = ZipEngine()
        data = engine.open(str(path))
        engine.save(data, str(target))
        path.rename(self.folder / "moved.zip")
        engine.apply_edit(data, data.root.find(lambda n: n.key == "hp"), 2)
        engine.save(data, str(target))
        with zipfile.ZipFile(target) as archive:
            self.assertEqual(json.loads(archive.read("level.json")), {"hp": 2})

    def test_7z_round_trip(self):
        source = self.folder / "source.7z"
        target = self.folder / "copy.7z"
        empty_dir = self.folder / "empty_dir"
        empty_dir.mkdir()
        with py7zr.SevenZipFile(source, "w") as archive:
            archive.write(empty_dir, arcname="empty_dir")
            archive.writestr(b'{"stats": {"hp": 1}}', "sub/level.json")
            archive.writestr(b"\x00\xff", "data.bin")
            archive.writestr(b"", "empty.txt")
        engine = SevenZipEngine()
        data = engine.open(str(source))
        self.assertTrue(engine.apply_edit(data, data.root.find(lambda n: n.key == "hp"), 20))
        engine.save(data, str(target))
        self.assertEqual(data.source_path, str(target))
        saved = engine.open(str(target))
        self.assertEqual(saved.root.find(lambda n: n.key == "hp").value, 20)
        self.assertEqual(engine.read_entry(saved, "data.bin"), b"\x00\xff")
        self.assertEqual(engine.read_entry(saved, "empty.txt"), b"")
        self.assertIn("empty_dir", saved.metadata["directories"])

    def test_renpy_opaque_metadata_is_preserved(self):
        path = self.folder / "source.save"
        raw = b"unrecognized metadata"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("log", pickle.dumps(({"store.score": 1}, None)))
            archive.writestr("json", raw)
        engine = RenPyEngine()
        with patch("core.parsers.renpy.unpickle_full") as unsafe:
            data = engine.open(str(path), allow_code=False)
            unsafe.assert_not_called()
        engine.save(data, str(path))
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(archive.read("json"), raw)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "game.db")
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE players(id INTEGER PRIMARY KEY, level INT)")
        self.db.execute("INSERT INTO players VALUES (1, 2)")
        self.db.commit()
        self.engine = SqliteEngine()

    def open_data(self):
        data = self.engine.open(self.path)
        if "conn" in data.metadata:
            self.addCleanup(data.metadata["conn"].close)
        return data

    def test_update_id_and_level_then_save_again(self):
        data = self.open_data()
        self.engine.apply_edit(data, data.root.find(lambda n: n.key == "id"), 4)
        self.engine.apply_edit(data, data.root.find(lambda n: n.key == "level"), 5)
        self.engine.save(data, self.path)
        self.assertEqual(self.db.execute("SELECT * FROM players").fetchall(), [(4, 5)])
        self.assertEqual(data.edits, [])
        self.engine.apply_edit(data, data.root.find(lambda n: n.key == "level"), 7)
        self.engine.save(data, self.path)
        self.assertEqual(self.db.execute("SELECT * FROM players").fetchall(), [(4, 7)])

    def test_conflict_rolls_back_all_rows(self):
        self.db.execute("INSERT INTO players VALUES (2, 10)")
        self.db.commit()
        data = self.open_data()
        for row in data.root.children[0].children:
            self.engine.apply_edit(data, row.children[1], 40)
        self.db.execute("UPDATE players SET level=99 WHERE id=2")
        self.db.commit()
        with self.assertRaises(ValueError):
            self.engine.save(data, self.path)
        self.assertEqual(self.db.execute("SELECT * FROM players ORDER BY id").fetchall(),
                         [(1, 2), (2, 99)])
        self.assertTrue(data.dirty)
        self.assertEqual(len(data.edits), 2)

    def test_quoted_names(self):
        self.db.execute('CREATE TABLE "t""1" ("c""1" TEXT)')
        self.db.execute("""INSERT INTO "t""1" VALUES ('A')""")
        self.db.commit()
        data = self.open_data()
        node = data.root.find(lambda n: n.key == 'c"1')
        self.assertIsNotNone(node)
        self.engine.apply_edit(data, node, "B")
        self.engine.save(data, self.path)
        self.assertEqual(self.db.execute('SELECT * FROM "t""1"').fetchone(), ("B",))

    def test_wal_backup_includes_committed_changes(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("UPDATE players SET level=33")
        self.db.commit()
        data = self.open_data()
        backup = data.ensure_bak()
        with closing(sqlite3.connect(backup)) as saved:
            self.assertEqual(saved.execute("SELECT level FROM players").fetchone(), (33,))
        self.engine.apply_edit(data, data.root.find(lambda n: n.key == "level"), 55)
        self.engine.save(data, self.path)
        self.assertTrue(data.restore_from_bak())
        self.assertEqual(self.db.execute("SELECT level FROM players").fetchone(), (33,))


if __name__ == "__main__":
    unittest.main()
