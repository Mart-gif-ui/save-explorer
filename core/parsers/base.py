"""Базовый класс движка-парсера."""
from __future__ import annotations

from abc import ABC, abstractmethod

from core.models.save_data import SaveData


class BaseEngine(ABC):
    """Интерфейс движка: каждый формат сохранения — отдельный класс.

    Регистрируется декоратором ``@register_engine("имя")``.
    """

    engine_name: str = "base"
    display_name: str = "База"
    editable: bool = True

    @abstractmethod
    def detect(self, path: str) -> bool:
        """True, если движок уверен, что файл по пути принадлежит ему."""

    @abstractmethod
    def open(self, path: str, allow_code: bool = False) -> SaveData:
        """Открывает файл и возвращает состояние SaveData."""

    def save(self, data: SaveData, target: str) -> None:
        """Перезаписывает (переупаковывает) сохранение в target."""
        raise NotImplementedError("Движок не поддерживает сохранение")

    @classmethod
    def supported_ext(cls) -> list[str]:
        return [].copy()

    def describe_detected(self, data: SaveData) -> list[str]:
        """Строки для окна «Сигнатуры / CRC»."""
        return []

    def apply_edit(self, data: SaveData, node, new_value) -> bool:
        """Применяет правку значения узла (по умолчанию — через ref в base)."""
        base = node.meta.get("base")
        ref = node.meta.get("ref")
        if base is not None and ref is not None:
            from core.utils import set_by_ref

            set_by_ref(base, ref, new_value)
            node.value = new_value
            data.dirty = True
            return True
        return False

    def read_entry(self, data: SaveData, name: str) -> bytes | None:
        """Читает файл по имени (для архивных движков)."""
        return None

    def apply_document_edit(self, data: SaveData, text: str) -> str | None:
        """Применяет правку всего документа (JSON). Возвращает текст ошибки или None."""
        return "Редактирование всего документа для этого движка не поддерживается."

    def __str__(self) -> str:  # pragma: no cover - отладка
        return f"<{self.__class__.__name__} {self.engine_name}>"
