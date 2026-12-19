"""Запасной бинарный движок: hex-просмотр, честное «формат не определён»."""
from __future__ import annotations

import os

from core.models.save_data import SaveData
from core.models.tree_node import TreeNode
from core.parsers.base import BaseEngine
from core.plugins.registry import register_engine
from core.utils import hex_dump, human_size, magic_bytes

MAX_RAW = 300 * 1024 * 1024


@register_engine("binary")
class BinaryEngine(BaseEngine):
    engine_name = "binary"
    display_name = "Бинарный файл"
    editable = False

    @classmethod
    def supported_ext(cls):
        return []

    @classmethod
    def detect(cls, path: str) -> bool:
        return True

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        size = os.path.getsize(path)
        raw = None
        truncated = False
        if size <= MAX_RAW:
            with open(path, "rb") as fh:
                raw = fh.read()
        else:
            truncated = True
            with open(path, "rb") as fh:
                raw = fh.read(1024 * 1024)

        magic = magic_bytes(path, 16)
        root = TreeNode("Бинарный файл", node_type="dir")
        info = TreeNode("Сведения", node_type="dir")
        info.add_child(TreeNode("Магик-байты", magic.hex(), node_type="value"))
        info.add_child(TreeNode("Размер", human_size(size), node_type="value"))
        info.add_child(TreeNode("Хранится в памяти", "нет (фрагмент)" if truncated else "да", node_type="value"))
        root.add_child(info)

        data = SaveData(
            engine=self.engine_name,
            source_path=os.path.abspath(path),
            root=root,
            raw=raw,
            dirty=False,
            warnings=[
                "Формат не распознан. Для разбора этого файла можно зарегистрировать плагин.",
            ],
        )
        data.metadata["size"] = size
        data.metadata["truncated"] = truncated
        data.metadata["magic"] = magic
        data.metadata["hint"] = self._detect_hint(magic)
        return data

    @staticmethod
    def _detect_hint(magic: bytes) -> str:
        if magic.startswith((b"BT", b"WARC")):
            return "Возможно, формат сохранения WARC/Archon."
        if magic.startswith((b"DOS", b"MZ")):
            return "PE-исполняемый файл — вряд ли сохранение."
        if magic.startswith(b"IW") and len(magic) >= 16:
            return "Возможно, это издательские данные (открытый формат)."
        return ""

    def save(self, data: SaveData, target: str) -> None:
        # Для больших файлов raw содержит только начало файла.
        data.copy_source(target)

    def describe_detected(self, data: SaveData) -> list[str]:
        lines = ["Движок: бинарный (формат не определён)"]
        lines.append(f"Размер: {human_size(data.metadata.get('size'))}")
        m = data.metadata.get("magic", b"")
        lines.append(f"Магик-байты (первые 16): {m.hex()}")
        lines.append("  ASCII: " + "".join(chr(b) if 32 <= b < 127 else "." for b in m))
        if data.metadata.get("hint"):
            lines.append("Примечание: " + data.metadata["hint"])
        lines.append("")
        lines.append("Hex первых 64 байт:")
        lines.extend(hex_dump((data.raw or m)[:64])[:4])
        lines.append("")
        lines.append(
            "Чтобы разбирать этот формат, создайте плагин: файл *.py в папке plugins/ "
            "с классом, наследующим BaseEngine и декоратором @register_engine('имя')."
        )
        return lines
