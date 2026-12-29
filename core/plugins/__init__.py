"""Система плагинов.

PluginManager загружает встроенные парсеры и пользовательские модули из папки
``plugins/`` рядом с программой (или из переданного пути).
Реестр движков и декоратор ``register_engine`` живут в ``core.plugins.registry``.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from pathlib import Path

from core.plugins.registry import (  # noqa: F401
    REGISTRY,
    EngineError,
    NeedsConfirmation,
    OperationCancelled,
    UnsupportedFormatError,
    register_engine,
)

_DEFAULT_MODULES = ("renpy", "archive", "gta_vi", "json_db", "binary")


class PluginManager:
    """Загрузка движков и определение движка для файла."""

    def __init__(self, plugin_dir: str | None = None):
        self.plugin_dir = plugin_dir
        self._loaded = False

    def load(self) -> None:
        """Импортирует встроенные парсеры и пользовательские плагины."""
        if self._loaded:
            return
        for module in _DEFAULT_MODULES:
            try:
                importlib.import_module("core.parsers." + module)
            except Exception as exc:  # noqa: BLE001
                print(f"[plugins] не удалось импортировать core.parsers.{module}: {exc}")
        if self.plugin_dir and os.path.isdir(self.plugin_dir):
            self._load_dir(self.plugin_dir)
        self._loaded = True

    def _load_dir(self, directory: str) -> None:
        for filename in sorted(os.listdir(directory)):
            if not filename.endswith(".py") or filename.startswith("_"):
                continue
            module_name = "user_plugin_" + os.path.splitext(filename)[0]
            path = os.path.join(directory, filename)
            try:
                spec = importlib.util.spec_from_file_location(module_name, path)
                if spec and spec.loader:
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[module_name] = module
                    spec.loader.exec_module(module)
            except Exception as exc:  # noqa: BLE001
                print(f"[plugins] не удалось загрузить {filename}: {exc}")

    def engines(self):
        self.load()
        return list(REGISTRY.values())

    def by_name(self, name: str):
        self.load()
        return REGISTRY.get(name)

    def detect(self, path: str):
        """Определяет движок по файлу. Бинарный — запасной (всегда True)."""
        self.load()
        if not os.path.isfile(path):
            raise UnsupportedFormatError("Файл не существует")
        for cls in self.engines():
            if getattr(cls, "engine_name", "") == "binary":
                continue
            try:
                if cls.detect(path):
                    return cls
            except Exception:
                logging.getLogger(__name__).debug("Ошибка определения формата %s", cls, exc_info=True)
        for cls in self.engines():
            if getattr(cls, "engine_name", "") == "binary":
                return cls
        raise UnsupportedFormatError("Формат не определён")

    def make(self, cls):
        return cls()

    @staticmethod
    def plugin_dir_default() -> str:
        path = Path(__file__).resolve().parents[2] / "plugins"
        path.mkdir(exist_ok=True)
        return str(path)
