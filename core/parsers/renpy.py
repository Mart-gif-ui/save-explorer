"""Движок Ren'Py (.save).

Формат (подтверждён по исходникам Ren'Py saveload.py / savelocation.py):
- ZIP-архив с файлами: ``log`` (pickle ``(roots, log)``), ``json`` (обычный
  JSON-метаданные), ``renpy_version``, ``signatures`` (ECDSA-подпись log).
- Переменные стора хранятся в ``roots`` под ключами ``store.*``.
"""
from __future__ import annotations

import copy
import io
import json
import os
import pickle
import shutil
import tempfile
import zipfile
from typing import Any

from core.models.save_data import SaveData
from core.models.tree_node import TreeNode, value_type_name
from core.parsers.base import BaseEngine
from core.plugins.registry import (
    NeedsConfirmation,
    UnsupportedFormatError,
    register_engine,
)
from core.utils import (
    RestrictedPickleError,
    _ShimNode,
    hex_dump,
    human_size,
    is_dictlike,
    is_listlike,
    looks_like_utf16_zip,
    pickle_dump_lenient,
    pickle_load_lenient,
    safe_unpickle,
    unpickle_full,
    unwrap_utf16_zip,
)

MAX_DEPTH = 32


@register_engine("renpy")
class RenPyEngine(BaseEngine):
    engine_name = "renpy"
    display_name = "Ren'Py (.save)"
    editable = True

    @classmethod
    def supported_ext(cls):
        return [".save", ".sav"]

    @classmethod
    def detect(cls, path: str) -> bool:
        def _looks(stream) -> bool:
            try:
                with zipfile.ZipFile(stream) as zf:
                    names = zf.namelist()
                return "log" in names and ("renpy_version" in names or "json" in names)
            except Exception:  # noqa: BLE001
                return False
        try:
            if _looks(path):
                return True
            with open(path, "rb") as fh:
                # Обёртка UTF-16 начинается с PK, все остальные файлы целиком не читаем.
                header = fh.read(6)
                if not looks_like_utf16_zip(header) and not header.startswith(b"P\x00K\x00"):
                    return False
                fh.seek(0)
                raw = fh.read()
            unwrapped = unwrap_utf16_zip(raw)
            if unwrapped is not None and _looks(io.BytesIO(unwrapped)):
                return True
            return looks_like_utf16_zip(raw)
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _build(value: Any, key: str, ref_path: tuple, node_type: str = "value",
               editable: bool = True, depth: int = 0, _seen: set | None = None) -> TreeNode:
        """Строит поддерево значений стора. Изменяемые листья получают ref."""
        if _seen is None:
            _seen = set()
        if depth > MAX_DEPTH:
            node = TreeNode(key, value, node_type="value", meta={"ref": ref_path, "editable": False})
            node.meta["read_only_reason"] = "слишком глубокая вложенность"
            return node

        if isinstance(value, _ShimNode) and value.shim_kind() == "call":
            node = TreeNode(key, None, node_type="value", meta={"ref": ref_path, "editable": False})
            node.meta["read_only_reason"] = "функция или вызов движка"
            node.meta["shim_call"] = f"{type(value).__module__}.{type(value).__qualname__}"
            return node

        if is_dictlike(value):
            value_id = id(value)
            if value_id in _seen:  # цикл в графе объектов (rollback-ссылки и т.п.)
                node = TreeNode(key, None, node_type="value", meta={"ref": ref_path, "editable": False})
                node.meta["read_only_reason"] = "циклическая ссылка"
                return node
            _seen.add(value_id)
            try:
                node = TreeNode(key, node_type="dir")
                node.meta["container_kind"] = "dict"
                for k in sorted(value, key=str):
                    node.add_child(RenPyEngine._build(value[k], str(k), ref_path + (k,),
                                                      depth=depth + 1, _seen=_seen))
            finally:
                _seen.discard(value_id)
            return node

        if is_listlike(value):
            value_id = id(value)
            if value_id in _seen:  # цикл в графе объектов (rollback-ссылки и т.п.)
                node = TreeNode(key, None, node_type="value", meta={"ref": ref_path, "editable": False})
                node.meta["read_only_reason"] = "циклическая ссылка"
                return node
            _seen.add(value_id)
            try:
                node = TreeNode(key, node_type="dir")
                node.meta["container_kind"] = type(value).__name__ if not isinstance(value, _ShimNode) else "list"
                node.meta["editable_container"] = True
                for i, item in enumerate(value):
                    node.add_child(RenPyEngine._build(item, f"[{i}]", ref_path + (i,),
                                                      depth=depth + 1, _seen=_seen))
            finally:
                _seen.discard(value_id)
            return node

        if isinstance(value, (set, frozenset)):
            node = TreeNode(key, value, node_type="value", meta={"ref": ref_path, "editable": False})
            node.meta["read_only_reason"] = "множества не редактируются"
            return node

        if isinstance(value, bytes):
            node = TreeNode(key, value, node_type="value", meta={"ref": ref_path, "editable": False})
            node.meta["read_only_reason"] = "бинарные данные"
            return node

        # скаляры — редактируемые листья
        node = TreeNode(key, value, node_type=node_type)
        node.meta["ref"] = ref_path
        node.meta["editable"] = editable and value_type_name(value) in (
            "int", "float", "str", "bool", "none")
        node.meta["read_only_reason"] = "" if node.meta["editable"] else "сложный объект"
        return node

    # ------------------------------------------------------------------ interface

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        utf16_wrap = False
        zip_source_bytes = None
        try:
            zf = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
            except OSError as oexc:
                raise UnsupportedFormatError(f"Не удалось прочитать файл: {oexc}") from oexc
            unwrapped = unwrap_utf16_zip(raw)
            try:
                valid_zip = unwrapped is not None and zipfile.is_zipfile(io.BytesIO(unwrapped))
            except (ValueError, TypeError, zipfile.BadZipFile):
                valid_zip = False
            if valid_zip:
                zf = zipfile.ZipFile(io.BytesIO(unwrapped))
                utf16_wrap = True
                zip_source_bytes = unwrapped
            elif looks_like_utf16_zip(raw):
                raise UnsupportedFormatError(
                    "Файл содержит ZIP-архив, перекодированный в UTF-16, но структура "
                    "архива при перекодировке не сохранилась (часть байтов утрачена). "
                    "Попробуйте открыть исходный файл или резервную копию."
                )
            else:
                raise UnsupportedFormatError(f"Файл не является ZIP-архивом: {exc}") from exc
        except OSError as exc:
            raise UnsupportedFormatError(f"Не удалось открыть файл: {exc}") from exc
        try:
            names = zf.namelist()
            if "log" not in names:
                raise UnsupportedFormatError("В архиве нет файла log — это не сохранение Ren'Py")

            log_bytes = zf.read("log")
            lenient = False
            try:
                obj = safe_unpickle(log_bytes)
            except RestrictedPickleError:
                try:
                    obj = pickle_load_lenient(log_bytes)
                    lenient = True
                except RestrictedPickleError:
                    if not allow_code:
                        raise NeedsConfirmation(
                            "Сохранение Ren'Py содержит pickle с исполняемым кодом (объекты движка), "
                            "и «мягкая» распаковка не помогла.")
                    try:
                        obj = unpickle_full(log_bytes)
                    except RestrictedPickleError:
                        raise
                    except Exception as exc:
                        raise UnsupportedFormatError(
                            "Не удалось полностью распаковать log (pickle): " + str(exc) + ". "
                            "Формат объектов сохранения не поддерживается или данные повреждены. "
                            "Причина указана выше; отсутствие модулей движка — лишь одна из возможных причин."
                        ) from exc
            except Exception as exc:
                raise UnsupportedFormatError(f"Не удалось распаковать log (pickle): {exc}") from exc

            # верхний уровень — кортеж (roots, log); ищем первый словарь
            root_obj: Any = obj
            if isinstance(obj, (list, tuple)):
                for part in obj:
                    if is_dictlike(part):
                        root_obj = part
                        break

            root = TreeNode("store", node_type="dir")
            store_vars, other = {}, {}
            if is_dictlike(root_obj):
                for k, v in root_obj.items():
                    ks = str(k)
                    if ks.startswith("store."):
                        store_vars[ks[6:]] = (k, v)
                    else:
                        other[ks] = (k, v)
            else:
                store_vars = {}
                other = {"<объект>": (None, root_obj)}

            store_dir = TreeNode("Переменные стора", node_type="dir")
            for name in sorted(store_vars):
                real_key, value = store_vars[name]
                store_dir.add_child(self._build(value, name, (real_key,)))
            root.add_child(store_dir)

            if other:
                other_dir = TreeNode("Другие корни (служебные)", node_type="dir")
                for name in sorted(other):
                    real_key, value = other[name]
                    other_dir.add_child(self._build(value, name, (real_key,) if real_key is not None else ()))
                root.add_child(other_dir)

            # JSON-метаданные: современный Ren'Py хранит их как pickle-словарь,
            # старые версии — как обычный текст JSON. Поддерживаем оба варианта.
            raw_json = None
            json_object = None
            json_text = ""
            json_is_pickle = False
            if "json" in names:
                raw_json = zf.read("json")
                try:
                    decoded = raw_json.decode("utf-8-sig")
                    json_object = json.loads(decoded)
                    json_text = decoded
                except ValueError:
                    json_is_pickle = True
                    try:
                        json_object = safe_unpickle(raw_json)
                    except RestrictedPickleError:
                        # Неизвестные метаданные переносим без исполнения или пересборки.
                        json_object = None

            renpy_version = ""
            if "renpy_version" in names:
                renpy_version = zf.read("renpy_version").decode("utf-8", "replace").strip()


            for node in root.walk():
                if node.meta.get("ref"):
                    node.meta.setdefault("base", root_obj)
                if node.node_type == "value" and "ref" in node.meta:
                    try:
                        node.meta.setdefault("orig", copy.deepcopy(node.value))
                    except Exception:  # noqa: BLE001
                        node.meta["orig"] = None

            warnings = [
                "Файл .save содержит данные pickle. Открывайте только проверенные сохранения.",
            ]
            if lenient:
                warnings.append(
                    "Объекты движка Ren'Py прочитаны по их «рецептам» (без выполнения кода). "
                    "Редактирование работает: изменения пересохраняются в собственном формате "
                    "Ren'Py, зависимости от движка не требуется."
                )
            if utf16_wrap:
                warnings.append(
                    "Файл оказался ZIP-архивом, перекодированным в UTF-16. Он был распакован "
                    "в памяти; при сохранении будет записан обычный ZIP (правильный формат).")

            data = SaveData(
                engine=self.engine_name,
                source_path=os.path.abspath(path),
                root=root,
                dirty=False,
                warnings=warnings,
            )
            data.metadata.update(
                {
                    "zip_path": path,
                    "log_object": obj,
                    "root_obj": root_obj,
                    "log_original_bytes": log_bytes,
                    "json_object": json_object,
                    "json_text": json_text,
                    "json_is_pickle": json_is_pickle,
                    "json_original_bytes": raw_json,
                    "renpy_version": renpy_version,
                    "entries": names,
                    "lenient": lenient,
                    "utf16_wrap": utf16_wrap,
                    "zip_source_bytes": zip_source_bytes,
                }
            )
            if "signatures" in names:
                data.metadata["has_signatures"] = True
                data.metadata["signatures_text"] = zf.read("signatures").decode("utf-8", "replace")
            return data
        finally:
            zf.close()

    def save(self, data: SaveData, target: str) -> None:
        src = data.source_path
        target = os.path.abspath(target)
        if not os.path.exists(src):
            raise FileNotFoundError(f"Исходный файл не найден: {src}")

        # резервная копия исходника всегда создаётся до записи
        data.ensure_bak()
        same_file = os.path.abspath(src) == target
        if same_file:
            self._backup_original(target)

        # подготовка JSON-метаданных (текст или pickle — как в оригинале)
        json_is_pickle = bool(data.metadata.get("json_is_pickle"))
        json_object = data.metadata.get("json_object")
        if json_is_pickle:
            json_bytes = data.metadata["json_original_bytes"]
        elif json_object is None:
            json_text = (data.metadata.get("json_text") or "{}").strip() or "{}"
            try:
                json_object = json.loads(json_text)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"JSON-метаданные повреждены: {exc}") from exc
        if not json_is_pickle:
            json_bytes = json.dumps(json_object, ensure_ascii=False, indent=2).encode("utf-8")

        log_unchanged = not data.dirty
        if log_unchanged:
            log_bytes = data.metadata.get("log_original_bytes", b"")
            sig_bytes = data.metadata.get("signatures_text", "").encode("utf-8")
        else:
            try:
                log_bytes = pickle_dump_lenient(data.metadata.get("log_object"))
            except (TypeError, pickle.PickleError, RecursionError, MemoryError) as exc:
                raise ValueError(
                    "Не удалось пересобрать log в формате Ren'Py: " + str(exc) + ". "
                    "В сохранении есть объекты, «рецепт» которых не удаётся воспроизвести. "
                    "Откатите правку или выполните её на более простом значении."
                ) from exc
            sig_bytes = b""

        src_zip = io.BytesIO(data.metadata["zip_source_bytes"]) if data.metadata.get("utf16_wrap") else src
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".save", prefix=".save_explorer_", dir=os.path.dirname(target))
        os.close(tmp_fd)
        try:
            with zipfile.ZipFile(src_zip) as zin, zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zout:
                written = set()
                for info in zin.infolist():
                    name = info.filename
                    if info.is_dir():
                        zout.writestr(name, b"")
                        continue
                    if name == "log":
                        payload = log_bytes
                    elif name == "json":
                        payload = json_bytes
                    elif name == "signatures":
                        payload = sig_bytes
                    else:
                        payload = zin.read(name)
                    zout.writestr(name, payload, compress_type=zipfile.ZIP_DEFLATED)
                    written.add(name)
                for name, payload in (("log", log_bytes), ("json", json_bytes)):
                    if name not in written:
                        zout.writestr(name, payload)
            os.replace(tmp_path, target)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
        data.source_path = target
        data.dirty = False
        data.metadata["utf16_wrap"] = False
        data.metadata["log_original_bytes"] = log_bytes
        data.metadata["signatures_text"] = sig_bytes.decode("utf-8", "replace")

    @staticmethod
    def _backup_original(target: str) -> None:
        """Копия '<target>.original' рядом (не перезаписывает существующую)."""
        candidate = target + ".original"
        suffix = 1
        while os.path.exists(candidate):
            suffix += 1
            candidate = f"{target}.original-{suffix}"
        try:
            shutil.copy2(target, candidate)
        except OSError:
            pass

    def describe_detected(self, data: SaveData) -> list[str]:
        lines = ["Движок: Ren'Py (.save)"]
        lines.append(f"Версия движка из файла renpy_version: {data.metadata.get('renpy_version', '—') or '—'}")
        lines.append(f"Подпись log (signatures): {'есть' if data.metadata.get('has_signatures') else 'нет'}")
        if data.metadata.get("lenient"):
            lines.append("Мягкое чтение (shim): объекты движка прочитаны по «рецептам», без выполнения кода.")
            lines.append("Редактирование работает и сохраняется в собственном формате Ren'Py (движок игры не нужен).")
        if data.metadata.get("utf16_wrap"):
            lines.append("Файл был ZIP-архивом, перекодированным в UTF-16; распакован в памяти.")
        lines.append("")
        lines.append("Содержимое ZIP-архива:")
        try:
            with zipfile.ZipFile(data.source_path) as zf:
                for info in zf.infolist():
                    lines.append(
                        f"  {info.filename}: размер {human_size(info.file_size)}, "
                        f"CRC32={info.CRC:08X}"
                    )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"  ошибка чтения: {exc}")
        if data.metadata.get("has_signatures"):
            lines.append("")
            lines.append("ВНИМАНИЕ: после изменения значений стора подпись станет неверной.")
            lines.append("Сохраняемый файл будет без подписи — игра запросит подтверждение загрузки.")
        lines.append("")
        log_dump = hex_dump(data.metadata.get("log_original_bytes", b""), 16)
        if data.metadata.get("log_original_bytes"):
            lines.append("[log] первые 8 байт (pickle): " + log_dump[0] if log_dump else "[log] пуст")
        else:
            lines.append("[log] отсутствует")
        return lines
