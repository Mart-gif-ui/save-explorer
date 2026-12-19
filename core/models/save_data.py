"""Состояние открытого сохранения. Всё состояние приложения — здесь, без глобальных переменных."""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.models.tree_node import TreeNode


@contextmanager
def atomic_output(target: str):
    """Запись во временный файл на том же диске. При ошибке цель не меняется."""
    fd, tmp = tempfile.mkstemp(prefix=".save_explorer_", dir=os.path.dirname(os.path.abspath(target)))
    os.close(fd)
    try:
        yield tmp
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def sqlite_backup(source: str, destination: str) -> None:
    """Копирует согласованный снимок БД вместе с зафиксированными записями WAL."""
    try:
        uri = Path(source).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
    except sqlite3.Error as exc:
        raise OSError(f"Ошибка копирования SQLite: {exc}") from exc


@dataclass
class SqliteEdit:
    """Правка ячейки таблицы SQLite."""

    table: str
    rowid: int
    column: str
    old_value: Any
    new_value: Any

    def as_dict(self) -> dict:
        return {
            "table": self.table,
            "rowid": self.rowid,
            "column": self.column,
            "old": self.old_value,
            "new": self.new_value,
        }


@dataclass
class FileEdit:
    """Перезаписанный файл внутри архива (ZIP / 7z)."""

    name: str
    new_bytes: bytes

    def as_dict(self) -> dict:
        return {"name": self.name, "bytes": self.new_bytes.hex()}


@dataclass
class SaveData:
    """Состояние одного открытого сохранения."""

    engine: str
    source_path: str
    root: TreeNode
    metadata: dict = field(default_factory=dict)       # данные движка (json, log_object, root_obj, ...)
    raw: bytes | None = None                        # исходные байты (для бинарного движка)
    edits: list = field(default_factory=list)          # SqliteEdit / FileEdit
    dirty: bool = False
    warnings: list = field(default_factory=list)

    def bak_path(self) -> str:
        return self.source_path + ".bak"

    def ensure_bak(self) -> str:
        """Создаёт автоматическую .bak-копию рядом с файлом и возвращает её путь."""
        path = self.bak_path()
        if not self.has_bak():
            self.copy_source(path)
        return path

    def copy_source(self, target: str) -> None:
        with atomic_output(target) as tmp:
            if self.engine == "sqlite":
                sqlite_backup(self.source_path, tmp)
            else:
                shutil.copy2(self.source_path, tmp)

    def backup_before_save(self, target: str) -> None:
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(self.source_path):
            self.ensure_bak()
        elif not os.path.exists(target + ".original"):
            self.copy_source(target + ".original")

    def has_bak(self) -> bool:
        return os.path.isfile(self.bak_path())

    def restore_from_bak(self) -> bool:
        """Восстанавливает исходник из .bak-копии. Возвращает True при успехе."""
        path = self.bak_path()
        if not self.has_bak():
            return False
        if self.engine == "sqlite":
            sqlite_backup(path, self.source_path)
        else:
            with atomic_output(self.source_path) as tmp:
                shutil.copy2(path, tmp)
        return True
