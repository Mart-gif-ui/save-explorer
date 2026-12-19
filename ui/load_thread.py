"""Фоновая загрузка больших файлов в QThread."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal


class LoadThread(QThread):
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, engine, path: str, allow_code: bool = False, parent=None):
        super().__init__(parent)
        self._engine = engine
        self._path = path
        self._allow_code = allow_code

    def run(self) -> None:
        try:
            data = self._engine.open(self._path, self._allow_code)
            self.loaded.emit(data)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))