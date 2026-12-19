"""Парсеры сохранений. Импорт модулей регистрирует движки в реестре.

Порядок импорта важен: Ren'Py проверяется первым, чтобы ZIP-движок не
перехватывал его архивы.
"""
from core.parsers.base import BaseEngine

# isort: split
from core.parsers import renpy

# isort: split
from core.parsers import archive, binary, json_db

__all__ = ["BaseEngine", "archive", "binary", "json_db", "renpy"]