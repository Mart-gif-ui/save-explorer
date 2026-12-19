"""Универсальный движок ZIP / 7z: дерево файлов, просмотр текста, правка JSON внутри."""
from __future__ import annotations

import json
import os
import tempfile
import zipfile
from typing import Any

from core.models.save_data import SaveData, atomic_output
from core.models.tree_node import TreeNode
from core.parsers.base import BaseEngine
from core.plugins.registry import register_engine
from core.utils import human_size, magic_bytes, set_by_ref

_JSON_SUFFIXES = (".json", ".js", ".cfg", ".ini", ".txt", ".properties", ".yaml", ".yml")

try:
    import py7zr
    from py7zr.io import BytesIOFactory

    _HAS_7Z = True
except ImportError:
    py7zr = None
    _HAS_7Z = False


def _is_text(bytes_: bytes) -> bool:
    if not bytes_:
        return True
    try:
        bytes_.decode("utf-8")
        return True
    except UnicodeDecodeError:
        try:
            bytes_.decode("cp1251")
            return True
        except UnicodeDecodeError:
            return False


@register_engine("zip")
class ZipEngine(BaseEngine):
    engine_name = "zip"
    display_name = "ZIP-архив"
    editable = True

    @classmethod
    def supported_ext(cls):
        return [".zip", ".dat", ".pak", ".bin", ".save"]

    @classmethod
    def detect(cls, path: str) -> bool:
        try:
            return bool(zipfile.is_zipfile(path))
        except Exception:  # noqa: BLE001
            return False

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        try:
            zin = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise ValueError(f"Файл не является ZIP-архивом: {exc}") from exc

        root = TreeNode("/", node_type="dir")
        for info in zin.infolist():
            self._insert(root, info.filename, info, data_source="zip")
        root.meta["editable"] = True
        zin.close()

        data = SaveData(
            engine=self.engine_name,
            source_path=os.path.abspath(path),
            root=root,
            dirty=False,
            warnings=["Архив открыт в режиме просмотра файлов."],
        )
        data.metadata["zip_path"] = path
        data.metadata["file_overrides"] = {}
        self._attach_json_children(data, root)
        return data

    # ------------------------------------------------------------------ helpers

    def _insert(self, root: TreeNode, name: str, info: Any, data_source: str) -> None:
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts:
            return
        node = root
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                child = TreeNode(part, node_type="file")
                child.meta["zip_name"] = name
                child.meta["entry"] = info
                child.meta["editable"] = False
                node.add_child(child)
            else:
                nxt = self._find_child_dir(node, part)
                if nxt is None:
                    nxt = TreeNode(part, node_type="dir")
                    node.add_child(nxt)
                node = nxt

    @staticmethod
    def _find_child_dir(node: TreeNode, key: str):
        for c in node.children:
            if c.node_type == "dir" and c.key == key:
                return c
        return None

    def _attach_json_children(self, data: SaveData, root: TreeNode) -> None:
        """Для json-файлов внутри архива строим дерево значений.

        Пути (ref) строятся ПОЛНЫМИ от корня json-файла, чтобы правка
        вложенных ячеек попадала в правильное место файла.
        """
        try:
            source = data.metadata["zip_path"]
            with zipfile.ZipFile(source) as zf:
                for node in list(root.walk()):
                    if node.node_type != "file":
                        continue
                    name = node.meta.get("zip_name", "")
                    if not name.lower().endswith(".json"):
                        continue
                    raw = zf.read(name)
                    text = raw.decode("utf-8", "replace")
                    try:
                        obj = json.loads(text)
                    except ValueError:
                        node.meta["text_content"] = text
                        node.meta["is_json"] = False
                        continue
                    node.meta["is_json"] = True
                    node.meta["json_obj"] = obj
                    node.meta["json_entry"] = name
                    self._json_tree(obj, node, depth=0)
        except (OSError, RuntimeError, zipfile.BadZipFile, ValueError) as exc:
            data.warnings.insert(0, f"Не удалось прочитать все JSON-файлы архива: {exc}")

    def _json_tree(self, obj: Any, parent: TreeNode, depth: int, prefix: tuple = ()) -> None:
        """Строит поддерево JSON. meta['base'] — корень файла, meta['ref'] — полный путь."""
        if depth > 32:
            parent.value = obj
            return
        entry = parent.meta.get("json_entry", "")
        file_root = parent.meta.get("json_obj")
        if isinstance(obj, dict):
            for k in sorted(obj, key=str):
                v = obj[k]
                node = TreeNode(str(k), node_type="dir" if isinstance(v, (dict, list)) else "value")
                node.meta["json_obj"] = file_root
                node.meta["json_root"] = file_root
                node.meta["json_entry"] = entry
                node.meta["base"] = file_root
                node.meta["ref"] = prefix + (k,)
                if isinstance(v, (dict, list)):
                    node.meta["container_kind"] = "dict"
                    parent.add_child(node)
                    self._json_tree(v, node, depth + 1, prefix + (k,))
                else:
                    node.value = v
                    node.meta["orig"] = v
                    node.meta["editable"] = isinstance(v, (bool, int, float, str)) or v is None
                    parent.add_child(node)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                node = TreeNode(f"[{i}]", node_type="dir" if isinstance(v, (dict, list)) else "value")
                node.meta["json_obj"] = file_root
                node.meta["json_root"] = file_root
                node.meta["json_entry"] = entry
                node.meta["base"] = file_root
                node.meta["ref"] = prefix + (i,)
                if isinstance(v, (dict, list)):
                    node.meta["container_kind"] = "list"
                    parent.add_child(node)
                    self._json_tree(v, node, depth + 1, prefix + (i,))
                else:
                    node.value = v
                    node.meta["orig"] = v
                    node.meta["editable"] = isinstance(v, (bool, int, float, str)) or v is None
                    parent.add_child(node)
        else:
            parent.value = obj
            parent.meta["ref"] = prefix
            parent.meta["base"] = file_root

    def read_entry(self, data: SaveData, name: str) -> bytes | None:
        try:
            with zipfile.ZipFile(data.metadata["zip_path"]) as zf:
                return zf.read(name)
        except Exception:  # noqa: BLE001
            return None

    def apply_edit(self, data: SaveData, node: TreeNode, new_value: Any) -> bool:
        if node.meta.get("json_entry"):
            base = node.meta.get("base")
            ref = node.meta.get("ref")
            if base is not None and ref:
                set_by_ref(base, ref, new_value)
                # пересборка json-файла
                text = json.dumps(base, ensure_ascii=False, indent=2)
                data.metadata.setdefault("file_overrides", {})[node.meta["json_entry"]] = text.encode("utf-8")
                node.value = new_value
                data.dirty = True
                return True
        return super().apply_edit(data, node, new_value)

    # ------------------------------------------------------------------ save

    def save(self, data: SaveData, target: str) -> None:
        source = data.metadata["zip_path"]
        overrides = data.metadata.get("file_overrides") or {}
        target = os.path.abspath(target)
        if not os.path.exists(source):
            raise FileNotFoundError(f"Исходный файл не найден: {source}")

        data.backup_before_save(target)
        with (
            atomic_output(target) as tmp_path,
            zipfile.ZipFile(source) as zin,
            zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout,
        ):
            zout.comment = zin.comment
            for info in zin.infolist():
                payload = overrides.get(info.filename)
                if payload is None:
                    payload = zin.read(info)
                zout.writestr(info, payload)
        data.metadata["zip_path"] = target
        data.source_path = target
        data.dirty = False

    def describe_detected(self, data: SaveData) -> list[str]:
        lines = ["Движок: универсальный ZIP-архив"]
        lines.append("")
        lines.append("Содержимое архива:")
        try:
            with zipfile.ZipFile(data.metadata["zip_path"]) as zf:
                for info in zf.infolist():
                    kind = "текст" if info.filename.lower().endswith(_JSON_SUFFIXES) else "bin"
                    lines.append(
                        f"  {info.filename}: {human_size(info.file_size)} ({kind}), "
                        f"CRC32={info.CRC:08X}, сжато {human_size(info.compress_size)}"
                    )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  ошибка чтения: {exc}")
        return lines


@register_engine("7z")
class SevenZipEngine(BaseEngine):
    engine_name = "7z"
    display_name = "7z-архив"
    editable = _HAS_7Z

    @classmethod
    def supported_ext(cls):
        return [".7z"]

    @classmethod
    def detect(cls, path: str) -> bool:
        if not _HAS_7Z:
            return False
        try:
            return magic_bytes(path, 6) == b"7z\xbc\xaf\x27\x1c"
        except Exception:  # noqa: BLE001
            return False

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        if not _HAS_7Z:
            raise ValueError("Для открытия .7z обновите зависимости из requirements.txt")
        try:
            with py7zr.SevenZipFile(path, "r") as z7:
                members = z7.list()
                if len({m.filename for m in members}) != len(members):
                    raise ValueError("Архив содержит повторяющиеся имена")
                if any(not (m.is_directory or m.is_file) for m in members):
                    raise ValueError("Поддерживаются только обычные файлы и каталоги")
                files = [m for m in members if m.is_file]
                factory = BytesIOFactory(limit=max((m.uncompressed for m in files), default=0))
                z7.extractall(factory=factory)
                entries = {}
                for member in files:
                    name = member.filename.replace("\\", "/")
                    buf = factory.get(name)
                    buf.seek(0)
                    payload = buf.read()
                    if len(payload) != member.uncompressed or name in entries:
                        raise ValueError(f"Ошибка чтения файла {name}")
                    entries[name] = payload
        except Exception as exc:
            raise ValueError(f"Не удалось открыть 7z: {exc}") from exc

        root = TreeNode("/", node_type="dir")
        for name in sorted(entries):
            self._insert(root, name.replace("\\", "/"))
        data = SaveData(
            engine=self.engine_name,
            source_path=os.path.abspath(path),
            root=root,
            dirty=False,
            warnings=["7z-архив открыт."],
        )
        data.metadata["file_overrides"] = {}
        data.metadata["entries"] = entries
        data.metadata["directories"] = [m.filename for m in members if m.is_directory]
        self._attach_json_children(data, root)
        return data

    def _insert(self, root: TreeNode, name: str) -> None:
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts:
            return
        node = root
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                child = TreeNode(part, node_type="file")
                child.meta["zip_name"] = name
                child.meta["editable"] = False
                node.add_child(child)
            else:
                nxt = self._find_child_dir(node, part)
                if nxt is None:
                    nxt = TreeNode(part, node_type="dir")
                    node.add_child(nxt)
                node = nxt

    @staticmethod
    def _find_child_dir(node: TreeNode, key: str):
        for c in node.children:
            if c.node_type == "dir" and c.key == key:
                return c
        return None

    def _attach_json_children(self, data: SaveData, root: TreeNode) -> None:
        entries = data.metadata["entries"]
        for node in list(root.walk()):
            if node.node_type != "file":
                continue
            name = node.meta.get("zip_name", "")
            if not name.lower().endswith(".json"):
                continue
            raw = entries.get(name, b"")
            text = raw.decode("utf-8", "replace")
            try:
                obj = json.loads(text)
            except ValueError:
                node.meta["text_content"] = text
                node.meta["is_json"] = False
                continue
            node.meta["is_json"] = True
            node.meta["json_obj"] = obj
            node.meta["json_entry"] = name
            ZipEngine()._json_tree(obj, node, depth=0)

    def read_entry(self, data: SaveData, name: str) -> bytes | None:
        return data.metadata.get("entries", {}).get(name)

    def apply_edit(self, data: SaveData, node: TreeNode, new_value: Any) -> bool:
        if node.meta.get("json_entry"):
            base = node.meta.get("base")
            ref = node.meta.get("ref")
            if base is not None and ref:
                set_by_ref(base, ref, new_value)
                text = json.dumps(base, ensure_ascii=False, indent=2)
                name = node.meta["json_entry"]
                data.metadata.setdefault("file_overrides", {})[name] = text.encode("utf-8")
                data.metadata["entries"][name] = text.encode("utf-8")
                node.value = new_value
                data.dirty = True
                return True
        return super().apply_edit(data, node, new_value)

    def save(self, data: SaveData, target: str) -> None:
        if not _HAS_7Z:
            raise ValueError("Установите py7zr для сохранения 7z")
        entries = dict(data.metadata.get("entries") or {})
        overrides = data.metadata.get("file_overrides") or {}
        entries.update(overrides)
        target = os.path.abspath(target)
        data.backup_before_save(target)
        with atomic_output(target) as tmp_path, py7zr.SevenZipFile(tmp_path, "w") as z7:
            # Записываем содержимое из памяти. Для пустых каталогов нужен объект каталога.
            if data.metadata.get("directories"):
                with tempfile.TemporaryDirectory() as empty:
                    for directory in data.metadata["directories"]:
                        z7.write(empty, arcname=directory)
            for name, payload in entries.items():
                z7.writestr(payload, name)
        data.source_path = target
        data.dirty = False

    def describe_detected(self, data: SaveData) -> list[str]:
        lines = [f"Движок: 7z-архив (поддержка: {'есть' if _HAS_7Z else 'нет — установите py7zr'})"]
        entries = data.metadata.get("entries") or {}
        lines.append(f"Файлов в архиве: {len(entries)}")
        return lines
