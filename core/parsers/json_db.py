"""Движки JSON и SQLite."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from core.models.save_data import SaveData, SqliteEdit, atomic_output, sqlite_backup
from core.models.tree_node import TreeNode
from core.parsers.base import BaseEngine
from core.plugins.registry import register_engine
from core.utils import magic_bytes

MAX_SQLITE_ROWS = 1000


@register_engine("json")
class JsonEngine(BaseEngine):
    engine_name = "json"
    display_name = "JSON-файл"
    editable = True

    @classmethod
    def supported_ext(cls):
        return [".json", ".js", ".cfg", ".ini", ".dat", ".txt"]

    @classmethod
    def detect(cls, path: str) -> bool:
        ext = os.path.splitext(path)[1].lower()
        if ext not in (".json", ".js", ".cfg", ".ini", ".dat", ".txt"):
            return False
        try:
            with open(path, "rb") as fh:
                head = fh.read(2048).strip(b"\xef\xbb\xbf \t\r\n")
        except OSError:
            return False
        if not head:
            return False
        if head[:2] == b"PK" or head[:15] == b"SQLite format 3":
            return False
        return head[:1] in (b"{", b"[")

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        try:
            with open(path, "r", encoding="utf-8-sig") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"Не удалось прочитать файл: {exc}") from exc
        try:
            obj = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"Файл не является корректным JSON: {exc}") from exc

        root = TreeNode("JSON", node_type="dir")
        self._json_tree(obj, root, depth=0)
        data = SaveData(
            engine=self.engine_name,
            source_path=os.path.abspath(path),
            root=root,
            dirty=False,
            warnings=[],
        )
        data.metadata["json_obj"] = obj
        data.metadata["json_text"] = json.dumps(obj, ensure_ascii=False, indent=2)
        return data

    def _json_tree(self, obj: Any, parent: TreeNode, depth: int) -> None:
        if depth > 32:
            parent.value = obj
            return
        if isinstance(obj, dict):
            for k in sorted(obj, key=str):
                v = obj[k]
                node = TreeNode(str(k), node_type="dir" if isinstance(v, (dict, list)) else "value")
                node.meta["base"] = obj
                if isinstance(v, (dict, list)):
                    node.meta["ref"] = (k,)
                    node.meta["container_kind"] = "dict"
                    parent.add_child(node)
                    self._json_tree(v, node, depth + 1)
                else:
                    node.value = v
                    node.meta["ref"] = (k,)
                    node.meta["orig"] = v
                    node.meta["editable"] = isinstance(v, (bool, int, float, str)) or v is None
                    parent.add_child(node)
        elif isinstance(obj, list):
            parent.meta["list_root"] = obj
            for i, v in enumerate(obj):
                node = TreeNode(f"[{i}]", node_type="dir" if isinstance(v, (dict, list)) else "value")
                node.meta["base"] = obj
                if isinstance(v, (dict, list)):
                    node.meta["ref"] = (i,)
                    node.meta["container_kind"] = "list"
                    parent.add_child(node)
                    self._json_tree(v, node, depth + 1)
                else:
                    node.value = v
                    node.meta["ref"] = (i,)
                    node.meta["orig"] = v
                    node.meta["editable"] = isinstance(v, (bool, int, float, str)) or v is None
                    parent.add_child(node)

    def save(self, data: SaveData, target: str) -> None:
        obj = data.metadata.get("json_obj")
        if obj is None:
            raise ValueError("Нет данных JSON для сохранения")
        data.backup_before_save(target)
        with atomic_output(target) as tmp_path, open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        data.source_path = os.path.abspath(target)
        data.dirty = False

    def apply_document_edit(self, data: SaveData, text: str) -> str | None:
        """Полная пересборка JSON-файла из текста вкладки."""
        try:
            obj = json.loads(text)
        except ValueError as exc:
            return str(exc)
        if not isinstance(obj, (dict, list)):
            return "Для повторного открытия нужен объект или массив JSON."
        root = TreeNode("JSON", node_type="dir")
        self._json_tree(obj, root, depth=0)
        data.metadata["json_obj"] = obj
        data.root = root
        data.dirty = True
        return None

    def describe_detected(self, data: SaveData) -> list[str]:
        size = os.path.getsize(data.source_path)
        return [
            "Движок: JSON-файл",
            f"Размер: {size} байт",
            "Корневая структура: " + ("массив" if isinstance(data.metadata["json_obj"], list) else "объект"),
        ]


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@register_engine("sqlite")
class SqliteEngine(BaseEngine):
    engine_name = "sqlite"
    display_name = "SQLite-база данных"
    editable = True

    @classmethod
    def supported_ext(cls):
        return [".db", ".sqlite", ".sqlite3", ".db3", ".sav"]

    @classmethod
    def detect(cls, path: str) -> bool:
        try:
            return magic_bytes(path, 16) == b"SQLite format 3\x00"
        except Exception:  # noqa: BLE001
            return False

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        try:
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as conn:
                return self._read(conn, path)
        except (sqlite3.Error, OSError) as exc:
            raise ValueError(f"Не удалось открыть базу данных: {exc}") from exc

    def _read(self, conn: sqlite3.Connection, path: str) -> SaveData:
        upper = os.path.basename(path).upper()
        is_persistent = "PERSISTENT" in upper or "_RELOAD" in upper
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]

        root = TreeNode("База данных", node_type="dir")
        for table in tables:
            table_node = TreeNode(table, node_type="table")
            table_node.meta["table"] = table
            root.add_child(table_node)
            name = _identifier(table)
            try:
                cur = conn.execute(f'SELECT rowid, * FROM {name} ORDER BY rowid LIMIT {MAX_SQLITE_ROWS}')
                cols = [desc[0] for desc in cur.description]
                rows = cur.fetchall()
                total = conn.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                truncated = total > MAX_SQLITE_ROWS
            except sqlite3.Error as exc:
                table_node.meta["read_only_reason"] = str(exc)
                continue
            shadowed = any(col.lower() == "rowid" for col in cols[1:])
            for row in rows:
                rowid = row[0]
                row_node = TreeNode(f"#{rowid}", node_type="row")
                row_node.meta["rowid"] = rowid
                for idx, col in enumerate(cols[1:], start=1):
                    value = row[idx]
                    cell = TreeNode(col, value=value, node_type="cell")
                    cell.meta["sqlite_cell"] = {
                        "table": table,
                        "rowid": rowid,
                        "column": col,
                        "old": value,
                    }
                    cell.meta["orig"] = value
                    cell.meta["editable"] = not shadowed and not isinstance(value, (bytes, bytearray))
                    if shadowed:
                        cell.meta["read_only_reason"] = "В таблице есть собственный столбец rowid"
                    row_node.add_child(cell)
                table_node.add_child(row_node)
            if truncated:
                table_node.meta["truncated"] = True
                table_node.meta["total"] = total

        data = SaveData(
            engine=self.engine_name,
            source_path=os.path.abspath(path),
            root=root,
            dirty=False,
            warnings=(
                ["Обнаружен persistent-файл. Будьте осторожны при изменении — он влияет на всё сохранение."]
                if is_persistent
                else []
            ),
        )
        data.metadata["db_path"] = path
        data.metadata["tables"] = tables
        return data

    def apply_edit(self, data: SaveData, node: TreeNode, new_value: Any) -> bool:
        cell = node.meta.get("sqlite_cell")
        if not cell or not node.meta.get("editable"):
            return False
        data.edits.append(SqliteEdit(cell["table"], cell["rowid"], cell["column"], cell["old"], new_value))
        node.value = new_value
        node.meta["orig"] = cell["old"]
        data.dirty = True
        return True

    def read_entry(self, data: SaveData, name: str) -> bytes | None:
        return None

    def save(self, data: SaveData, target: str) -> None:
        target = os.path.abspath(target)
        source = data.source_path
        if not os.path.exists(source):
            raise FileNotFoundError(f"Исходный файл не найден: {source}")

        data.backup_before_save(target)
        if os.path.normcase(source) != os.path.normcase(target):
            with atomic_output(target) as tmp:
                sqlite_backup(source, tmp)
                self._apply_edits(data.edits, tmp)
        else:
            self._apply_edits(data.edits, target)
        # При изменении INTEGER PRIMARY KEY старый rowid больше не подходит.
        fresh = self.open(target)
        data.root = fresh.root
        data.metadata = fresh.metadata
        data.edits.clear()
        data.dirty = False
        data.source_path = target

    @staticmethod
    def _apply_edits(edits, db_path: str) -> None:
        if not edits:
            return
        rows = {}
        for edit in edits:
            rows.setdefault((edit.table, edit.rowid), {})[edit.column] = edit
        try:
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.execute("PRAGMA foreign_keys = ON")
                for (table, rowid), changes in rows.items():
                    assignments = ", ".join(f"{_identifier(col)} = ?" for col in changes)
                    checks = " AND ".join(f"{_identifier(col)} IS ?" for col in changes)
                    values = [e.new_value for e in changes.values()]
                    originals = [e.old_value for e in changes.values()]
                    cur = conn.execute(
                        f"UPDATE {_identifier(table)} SET {assignments} WHERE rowid = ? AND {checks}",
                        (*values, rowid, *originals),
                    )
                    if cur.rowcount != 1:
                        raise ValueError(f"Строка {rowid} в {table} изменилась или удалена. Откройте БД заново.")
        except sqlite3.Error as exc:
            raise ValueError(f"Не удалось применить правки к БД: {exc}") from exc

    def describe_detected(self, data: SaveData) -> list[str]:
        lines = ["Движок: SQLite-база данных"]
        tables = data.metadata.get("tables") or []
        lines.append(f"Таблиц: {len(tables)}")
        if tables:
            lines.append("Таблицы: " + ", ".join(tables))
        if data.edits:
            lines.append(f"Неподтверждённых правок ячеек: {len(data.edits)}")
        return lines
