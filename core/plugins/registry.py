"""Реестр движков и базовые исключения.

Этот модуль НЕ импортирует парсеры (во избежание циклических импортов).
Регистрация движков происходит декоратором ``@register_engine``.
"""
from __future__ import annotations

from typing import Any


class EngineError(Exception):
    """Базовая ошибка движка."""


class UnsupportedFormatError(EngineError):
    """Формат не распознан."""


class OperationCancelled(EngineError):
    """Действие отменено пользователем."""


class NeedsConfirmation(Exception):
    """Для продолжения нужно явное согласие пользователя (риск выполнения кода)."""


REGISTRY: dict[str, Any] = {}


def register_engine(name: str = ""):
    """Декоратор: регистрирует класс движка в реестре."""

    def deco(cls):
        engine = name or cls.__module__.split(".")[-1] + "." + cls.__name__
        REGISTRY[engine] = cls
        cls.engine_name = engine
        return cls

    return deco