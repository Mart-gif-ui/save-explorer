"""Проверки команд окна без показа диалогов на рабочем столе."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from core.models.tree_node import TreeNode
from core.plugins import PluginManager
from ui.main_window import MainWindow, coerce_import
from ui.widgets.editor_dialog import ValueEditDialog, validate


class InterfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "game.json"
        self.path.write_bytes(b'{"a": 1, "b": {"score": 3}}')
        self.win = MainWindow(plugin_dir=str(self.folder))
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.DeferredDelete)
        self.addCleanup(self.win.deleteLater)
        self.addCleanup(self.win.close)
        self.addCleanup(self.win._reset_state)
        self.win._open_path(str(self.path))

    def test_save_copy_keeps_source_and_unsaved_changes(self):
        data = self.win.data
        self.win.engine.apply_edit(data, data.root.children[0], 5)
        target = self.folder / "copy.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            self.win._save_copy()
        self.assertEqual(json.loads(target.read_bytes())["a"], 5)
        self.assertEqual(json.loads(self.path.read_bytes())["a"], 1)
        self.assertEqual(data.source_path, str(self.path))
        self.assertTrue(data.dirty)
        self.win.engine.apply_edit(data, data.root.children[0], 8)
        self.win._save()
        self.assertEqual(json.loads(self.path.read_bytes())["a"], 8)
        self.assertEqual(json.loads(target.read_bytes())["a"], 5)

    def test_copy_cannot_replace_open_file(self):
        data = self.win.data
        self.win.engine.apply_edit(data, data.root.children[0], 11)
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.path), "")), \
                patch.object(QMessageBox, "warning") as warn:
            self.win._save_copy()
        warn.assert_called_once()
        self.assertTrue(data.dirty)
        self.assertEqual(json.loads(self.path.read_bytes())["a"], 1)

    def test_cancel_close_and_open(self):
        self.win.engine.apply_edit(self.win.data, self.win.data.root.children[0], 10)
        other = self.folder / "other.json"
        other.write_bytes(b"{}")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel):
            self.win._open_path(str(other))
            self.assertEqual(self.win.data.source_path, str(self.path))
            self.assertFalse(self.win.close())
            self.assertTrue(self.win.data.dirty)

    def test_draft_survives_selection_and_saves(self):
        self.win.doc_edit.selectAll()
        self.win.doc_edit.insertPlainText('{"x": 99}')
        self.win.tree.setCurrentIndex(self.win.model.index(1, 0))
        self.assertEqual(json.loads(self.win.doc_edit.toPlainText()), {"x": 99})
        self.win._save()
        self.assertEqual(json.loads(self.path.read_bytes()), {"x": 99})
        self.assertFalse(self.win.data.dirty)
        self.assertFalse(self.win.doc_edit.document().isModified())

    def test_failed_save_blocks_close(self):
        data = self.win.data
        self.win.engine.apply_edit(data, data.root.children[0], 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Save), \
                patch.object(QMessageBox, "critical") as error, \
                patch.object(data, "ensure_bak", side_effect=OSError("disk full")):
            self.assertFalse(self.win.close())
        error.assert_called_once()
        self.assertTrue(data.dirty)
        self.assertEqual(json.loads(self.path.read_bytes())["a"], 1)

    def test_sqlite_cell_edit_export_import(self):
        db = self.folder / "save.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE stats(level INTEGER, picture BLOB)")
            conn.execute("INSERT INTO stats VALUES (1, X'01')")
            conn.commit()
        self.win._open_path(str(db))
        level, blob = self.win.data.root.children[0].children[0].children
        self.win.tree.setCurrentIndex(self.win.model.index_from_node(blob))
        self.assertFalse(self.win.btn_edit.isEnabled())
        self.win.tree.setCurrentIndex(self.win.model.index_from_node(level))
        self.assertTrue(self.win.btn_edit.isEnabled())
        self.assertEqual(self.win._flatten_values(), {level.path_str(): 1})
        state = self.folder / "stats.state.json"
        state.write_text(json.dumps({"flat": {level.path_str(): 15}}), encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(state), "")):
            self.win._import_json()
        self.assertEqual(level.value, 15)
        self.win._save()
        self.assertIs(self.win.model.root_node(), self.win.data.root)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT * FROM stats").fetchone(), (15, b"\x01"))

    def test_filter_and_selection(self):
        self.win.search_edit.setText("score")
        self.win._on_search_changed()
        self.assertEqual(self.win.model.rowCount(), 2)
        self.win.filter_only.setChecked(True)
        self.win._on_search_changed()
        self.assertEqual(self.win.model.rowCount(), 1)
        node = self.win.data.root.find(lambda n: n.key == "score")
        idx = self.win.model.index_from_node(node)
        self.assertEqual(idx.parent().data(), "b")
        self.assertIs(idx.internalPointer(), node)

    def test_string_reset_and_spaces(self):
        value = "  text \n"
        dialog = ValueEditDialog(TreeNode("name", value), None, self.win)
        dialog._field.setPlainText("changed")
        dialog._reset()
        self.assertEqual(dialog._raw_text, value)
        self.assertEqual(validate(value, "str"), (value, None))

    def test_import_preserves_large_integer(self):
        self.assertEqual(coerce_import(2**60 + 1, 0), 2**60 + 1)

    def test_hex_click_matches_ascii_column(self):
        view = self.win.hex_view
        view.set_data(bytes(range(32)))
        start = view._offset_col_w + view._hex_w + 8
        self.assertEqual(view._byte_at(QPoint(start, 5)), 0)
        self.assertEqual(view._byte_at(QPoint(start + 15 * view._char_w, 5)), 15)
        self.assertIsNone(view._byte_at(QPoint(start - 2, 5)))

    def test_export_cannot_overwrite_backup(self):
        backup = Path(self.win.data.ensure_bak())
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(backup), "")), \
                patch.object(QMessageBox, "warning") as warn:
            self.win._export_json()
        warn.assert_called_once()
        self.assertEqual(backup.read_bytes(), self.path.read_bytes())

    def test_invalid_json_blocks_save(self):
        self.win.doc_edit.selectAll()
        self.win.doc_edit.insertPlainText('{"a":')
        with patch.object(QMessageBox, "warning") as warn:
            self.assertFalse(self.win._save())
        warn.assert_called_once()
        self.assertTrue(self.win.doc_edit.document().isModified())
        self.assertEqual(json.loads(self.path.read_bytes())["a"], 1)

    def test_plugin_directory(self):
        actual = Path(PluginManager.plugin_dir_default())
        self.assertEqual(actual, Path(__file__).parent / "plugins")
        with patch.object(self.win.manager, "plugin_dir_default", return_value=str(self.folder / "unused")):
            self.win._create_plugin_template()
        self.assertTrue((self.folder / "my_engine.py").is_file())


if __name__ == "__main__":
    unittest.main()
