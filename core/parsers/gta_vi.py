"""Редактирование сюжетных ASAV и управление копиями слотов GTA VI."""

from __future__ import annotations

import math
import os
import re
import shutil
import stat
import tempfile
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from core.models.save_data import SaveData
from core.models.tree_node import TreeNode
from core.parsers.base import BaseEngine
from core.parsers.binary import BinaryEngine
from core.parsers.gta_vi_codec import LIMIT, Asav, Token, companion
from core.parsers.gta_vi_fields import COUNTERS, OWNERS, SemanticModel, key_label, name_for
from core.plugins.registry import register_engine
from core.utils import human_size

_SLOT = re.compile(r"(SARC[0-9]{4})(?:~[0-9a-f]+)?", re.IGNORECASE)
_VERSION = re.compile(r"v[0-9]+", re.IGNORECASE)
_ACCOUNT = re.compile(r"[0-9a-f]{16}", re.IGNORECASE)
_GAME = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_REQUIRED = {"0", "1", "blobs", "manifest"}
_HEADER_SIZE = 0x170
_MAX_BACKUP = 64 * 1024 * 1024


def default_saves() -> Path | None:
    roaming = os.environ.get("APPDATA")
    if roaming:
        path = Path(roaming) / "app.skuza.vodka" / "data" / "7952987A" / "saves"
        if path.is_dir():
            return path
    return None


def _local(path: Path) -> os.stat_result:
    info = path.lstat()
    attrs = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Ссылка или точка подключения в папке слота: {path.name}")
    return info


@dataclass(frozen=True)
class Slot:
    path: Path
    code: str
    title: str
    platform: str
    saved_at: datetime
    size: int

    @property
    def kind(self) -> str:
        title = self.title.casefold()
        if title.startswith(("(автосохранение)", "(autosave)", "(auto save)")):
            return "Автосохранение"
        return "Обычное"

    @property
    def folder(self) -> Path | None:
        directory = self.path.parent
        if _VERSION.fullmatch(directory.name):
            directory = directory.parent
        match = _SLOT.fullmatch(directory.name)
        if match and match[1].upper() == self.code and self.path.name == "0":
            return directory
        return None

    @property
    def date_label(self) -> str:
        return self.saved_at.strftime("%d.%m.%Y %H:%M:%S")

    @property
    def missing(self) -> list[str]:
        missing = []
        for name in sorted(_REQUIRED):
            try:
                info = _local(self.path.parent / name)
                if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
                    missing.append(name)
            except (OSError, ValueError):
                missing.append(name)
        return missing


def read_slot(path: Path) -> Slot:
    """Читает только общедоступный заголовок. Игровое содержимое не интерпретируется."""
    path = path.absolute()
    info = _local(path)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Ожидался файл сохранения")
    with path.open("rb") as stream:
        header = stream.read(_HEADER_SIZE)
    if len(header) != _HEADER_SIZE or header[:4] != b"ASAV":
        raise ValueError("Нет полного заголовка ASAV")
    code = header[0x128:0x148].split(b"\0", 1)[0].decode("ascii")
    if int.from_bytes(header[8:12], "little") != 1 or not re.fullmatch(r"SARC[0-9]{4}", code):
        raise ValueError("Файл не является игровым слотом GTA VI")
    platform = {1: "PS5", 2: "Xbox"}.get(int.from_bytes(header[4:8], "little"), "Неизвестна")
    title = header[0x28:0x128].decode("utf-16le", errors="replace").partition("\0")[0].strip()
    try:
        when = datetime.fromtimestamp(int.from_bytes(header[0x20:0x28], "little"))
    except (OSError, OverflowError, ValueError) as exc:
        raise ValueError("Некорректная дата слота") from exc
    return Slot(path, code, title or "Без названия", platform, when, info.st_size)


def find_slots(root: Path) -> tuple[list[Slot], list[str]]:
    """Ограниченный обход saves / аккаунт / игра / SARC… / v… с любого уровня."""
    found: list[Slot] = []
    issues: list[str] = []

    def visit(directory: Path, depth: int) -> None:
        try:
            if not stat.S_ISDIR(_local(directory).st_mode):
                return
            is_slot = _SLOT.fullmatch(directory.name)
            is_version = _VERSION.fullmatch(directory.name)
            if is_version or (is_slot and (directory / "0").is_file()):
                item = read_slot(directory / "0")
                if item.folder is None:
                    raise ValueError("Код слота не совпадает с именем папки")
                found.append(item)
            if is_version or depth >= 4:
                return
            for child in directory.iterdir():
                if is_slot:
                    match = _VERSION.fullmatch(child.name)
                else:
                    match = any(p.fullmatch(child.name) for p in (_ACCOUNT, _GAME, _SLOT))
                if match:
                    visit(child, depth + 1)
        except (OSError, ValueError) as exc:
            issues.append(f"{directory.name}: {exc}")

    visit(root.absolute(), 0)
    found.sort(key=lambda slot: (slot.saved_at, slot.code), reverse=True)
    return found, issues


def _snapshot(directory: Path) -> dict[Path, tuple[int, int, int]]:
    """Состав и состояние всей папки, без переходов по ссылкам."""
    result = {}

    def visit(path: Path) -> None:
        info = _local(path)
        if stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir()):
                visit(child)
        elif not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Необычный тип файла: {path.name}")
        result[path] = (info.st_mode, info.st_size, info.st_mtime_ns)

    visit(directory)
    return result


def _backup_base(directory: Path) -> Path:
    game = directory.parent
    if _GAME.fullmatch(game.name) and _ACCOUNT.fullmatch(game.parent.name):
        root = game.parent.parent
        return root.parent if root.name.lower() == "saves" else root
    return game


def _protected_root(folder: Path) -> Path:
    return next((p for p in folder.parents if p.name.lower() == "saves"), folder)


def backup_slot(slot: Slot, destination: Path) -> int:
    """Создаёт новый ZIP всего слота и сверяет его файлы с исходниками."""
    folder = slot.folder
    if not folder:
        raise ValueError("Для копии нужна исходная папка SARC со служебными файлами")
    base = _backup_base(folder)
    destination = destination.absolute()
    if destination.suffix.lower() != ".zip":
        raise ValueError("Выберите имя архива с расширением .zip")
    protected = _protected_root(folder)
    if destination.resolve().is_relative_to(protected.resolve()):
        raise ValueError("Выберите место вне папки сохранений")
    before = _snapshot(folder)
    missing = slot.missing
    if missing:
        raise ValueError("Неполный слот. Пустые или отсутствующие файлы: " + ", ".join(missing))
    if read_slot(slot.path) != slot:
        raise ValueError("Слот изменился. Обновите список и повторите копирование.")
    files = [p for p, attrs in before.items() if stat.S_ISREG(attrs[0])]
    # Режим xb не даёт перезаписать существующую копию даже при одновременной записи.
    try:
        handle = destination.open("xb")
    except FileExistsError as exc:
        raise ValueError("Архив с таким именем уже есть. Выберите новое имя.") from exc
    try:
        with handle, zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, attrs in before.items():
                _local(path)
                if stat.S_ISREG(attrs[0]) or not any(path.iterdir()):
                    archive.write(path, path.relative_to(base).as_posix())
        with zipfile.ZipFile(destination) as archive:
            for path in files:
                with archive.open(path.relative_to(base).as_posix()) as saved, path.open("rb") as original:
                    while True:
                        block = saved.read(1024 * 1024)
                        if block != original.read(1024 * 1024):
                            raise ValueError("Данные изменились во время копирования")
                        if not block:
                            break
        if before != _snapshot(folder):
            raise ValueError("Состав слота изменился. Закройте игру и повторите копирование.")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return len(files)


def _check_versions(folder: Path, platform: str) -> list[Slot]:
    versions, issues = find_slots(folder)
    if issues or not versions or any(item.missing for item in versions):
        raise ValueError("Неполная или повреждённая версия слота.")
    if platform == "Неизвестна" or any(item.platform != platform for item in versions):
        raise ValueError("Платформа слота не определена или не совпадает с копией.")
    expected = {folder}
    for item in versions:
        expected.add(item.path.parent)
        expected.update(item.path.parent / name for name in _REQUIRED)
    snapshot = _snapshot(folder)
    if expected != snapshot.keys():
        raise ValueError("Папка слота содержит дополнительные файлы или каталоги.")
    total = sum(size for mode, size, _ in snapshot.values() if stat.S_ISREG(mode))
    if len(versions) > 256 or total > _MAX_BACKUP:
        raise ValueError("Слот превышает лимит в 256 версий или 64 МиБ.")
    return versions


def _unpack_slot(source: Path, folder: Path, staged: Path) -> None:
    # Принимаем только структуру своего профиля. Путь назначения собираем из
    # проверенных частей, без извлечения произвольных имён из ZIP.
    prefix = folder.relative_to(_backup_base(folder)).as_posix() + "/"
    total = 0
    seen = set()
    if source.stat().st_size > _MAX_BACKUP + 1024 * 1024:
        raise ValueError("Размер ZIP превышает 65 МиБ.")
    with zipfile.ZipFile(source) as archive:
        for entry in archive.infolist():
            name = entry.orig_filename
            parts = name.removeprefix(prefix).split("/")
            if not name.startswith(prefix) or len(parts) not in (1, 2) or parts[-1] not in _REQUIRED:
                raise ValueError("Архив не соответствует выбранному профилю или слоту.")
            if len(parts) == 2 and not _VERSION.fullmatch(parts[0]):
                raise ValueError("Недопустимый каталог версии в архиве.")
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or entry.flag_bits & 1:
                raise ValueError("Неподдерживаемый метод упаковки ZIP или архив защищён паролем.")
            if kind not in (0, stat.S_IFREG) or name.casefold() in seen or entry.file_size <= 0:
                raise ValueError("Недопустимый, повторный или пустой файл в архиве.")
            seen.add(name.casefold())
            total += entry.file_size
            if total > _MAX_BACKUP or len(seen) > 1024:
                raise ValueError("Слишком большой архив слота.")
            target = staged.joinpath(*parts)
            target.parent.mkdir(exist_ok=True)
            with archive.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
                if dst.tell() != entry.file_size:
                    raise ValueError("Не удалось полностью прочитать файл из архива.")


def restore_slot(
    slot: Slot, source: Path, rollback: Path, confirm: Callable[[list[Slot]], bool]
) -> Slot | None:
    """Проверяет ZIP до подтверждения. Заменяет целую папку только после создания копии."""
    folder = slot.folder
    if not folder or source.resolve().is_relative_to(_protected_root(folder).resolve()):
        raise ValueError("Выберите исходный слот и ZIP вне папки сохранений.")
    before = _snapshot(folder)
    if slot not in _check_versions(folder, slot.platform):
        raise ValueError("Слот изменился. Откройте его заново.")
    with tempfile.TemporaryDirectory(prefix=".save_explorer_", dir=_protected_root(folder).parent) as tmp:
        staged = Path(tmp) / folder.name
        staged.mkdir()
        _unpack_slot(source, folder, staged)
        versions = _check_versions(staged, slot.platform)
        ready = _snapshot(staged)
        if not confirm(versions):
            return None
        if before != _snapshot(folder):
            raise ValueError("Во время просмотра слот изменился. Закройте игру и повторите операцию.")
        backup_slot(slot, rollback)
        if ready != _snapshot(staged) or before != _snapshot(folder):
            raise ValueError("Файлы изменились во время копирования. Замена отменена.")
        # Старый каталог остаётся за пределами временной папки даже при сбое отката.
        previous = folder.with_name(f".save_explorer_{uuid4().hex}")
        folder.rename(previous)
        try:
            moved = {folder / p.relative_to(previous): attrs for p, attrs in _snapshot(previous).items()}
            if moved != before:
                raise ValueError("Слот изменился при замене. Закройте игру и повторите операцию.")
            staged.rename(folder)
        except (OSError, ValueError):
            try:
                previous.rename(folder)
            except OSError as undo:
                raise OSError(
                    f"Не удалось вернуть папку. Исходные данные: {previous}. ZIP: {rollback}"
                ) from undo
            raise
        try:
            shutil.rmtree(previous)
        except OSError as exc:
            raise OSError(f"Слот восстановлен. Не удалось убрать старую папку: {previous}") from exc
        return read_slot(folder / versions[0].path.relative_to(staged))


@register_engine("gta_vi")
class GtaViEngine(BaseEngine):
    display_name = "GTA VI · ASAV"
    editable = False

    @classmethod
    def detect(cls, path: str) -> bool:
        try:
            read_slot(Path(path))
            return True
        except (OSError, ValueError):
            return False

    def open(self, path: str, allow_code: bool = False) -> SaveData:
        slot = read_slot(Path(path))
        fields = {
            "Название": slot.title,
            "Слот": slot.code,
            "Тип": slot.kind,
            "Сохранено по местному времени": slot.date_label,
            "Платформа": slot.platform,
            "Размер файла": human_size(slot.size),
        }
        if slot.folder:
            fields["Папка"] = slot.folder.name
            fields["Каталог данных"] = slot.path.parent.name
        root = TreeNode("GTA VI", node_type="dir")
        for key, value in fields.items():
            root.add_child(TreeNode(key, value, meta={"editable": False}))
        # Сохраняем существующий режим просмотра Hex для файлов без расширения.
        data = BinaryEngine().open(str(slot.path))
        data.engine = self.engine_name
        data.root = root
        data.warnings.clear()
        data.metadata["slot"] = slot
        self.editable = False
        if slot.size > LIMIT:
            data.warnings.append("GTA VI · Слишком большой файл, только просмотр.")
            return data
        try:
            asav = Asav.open(data.raw)
            if slot.folder:
                if slot.missing:
                    raise ValueError("Неполный слот: " + ", ".join(slot.missing))
                companion_path = slot.path.parent / "1"
                blobs_path = slot.path.parent / "blobs"
                if _local(companion_path).st_size != 296:
                    raise ValueError("Неизвестный размер файла 1.")
                if _local(blobs_path).st_size != 4 or blobs_path.read_bytes() != bytes([2, 0, 0, 0]):
                    raise ValueError("Неизвестный формат blobs.")
                meta = companion_path.read_bytes()
                if companion(asav.raw, meta) != meta:
                    raise ValueError("Контрольные суммы файла 1 не совпадают.")
                data.metadata["companion"] = meta
                data.metadata["version_snapshot"] = _snapshot(slot.path.parent)
            data.metadata["asav"] = asav
            data.metadata.update(changes={}, saved_changes={}, history=[], stat_nodes={})
            semantic = SemanticModel(asav.document)
            data.metadata["semantic"] = semantic
            data.metadata["raw_nodes"] = {}
            data.metadata["semantic_nodes"] = {}
            pages = {
                name: TreeNode(name, node_type="dir")
                for name in (
                    "Деньги",
                    "Инвентарь",
                    "Оружие и боеприпасы",
                    "Персонажи и характеристики",
                    "Статистика",
                    "Сюжетный прогресс",
                    "Расширенный редактор хешей",
                )
            }
            self._quick_tree(semantic, pages, data.metadata["semantic_nodes"])
            self._tree(
                asav.document.root, pages["Расширенный редактор хешей"], semantic, data.metadata["raw_nodes"]
            )
            self._statistics(semantic, pages["Статистика"], data.metadata)
            for page in pages.values():
                if not page.children:
                    page.add_child(
                        TreeNode("Нет подтверждённых полей для этой версии", meta={"editable": False})
                    )
                root.add_child(page)
            if semantic.issues:
                diagnostics = root.add_child(TreeNode("Недоступные поля и диагностика", node_type="dir"))
                for index, issue in enumerate(semantic.issues, 1):
                    diagnostics.add_child(TreeNode(f"Проверка {index}", issue, meta={"editable": False}))
            data.metadata["pages"] = {"Главная панель": root, **pages}
            self.editable = True
            data.warnings.append("GTA VI · Целостность проверена. Правки сохраняются в отдельную копию.")
        except (ValueError, OSError, RecursionError) as exc:
            for name in (
                "asav",
                "changes",
                "companion",
                "semantic",
                "raw_nodes",
                "semantic_nodes",
                "stat_nodes",
                "history",
                "saved_changes",
                "pages",
            ):
                data.metadata.pop(name, None)
            self.editable = False
            data.warnings.append(f"GTA VI · Только просмотр: {exc}")
        return data

    def _quick_tree(self, semantic, pages, nodes):
        groups = {}
        sections = {
            "wallet": "Деньги",
            "bank": "Деньги",
            "attr": "Персонажи и характеристики",
            "relationship": "Персонажи и характеристики",
            "progress": "Статистика",
            "story": "Сюжетный прогресс",
        }
        for field in semantic.fields.values():
            section = sections.get(field.ident.partition(":")[0])
            if field.ident.startswith("progress:record:") or field.ident == "progress:count":
                section = "Сюжетный прогресс"
            if field.ident.startswith("item:"):
                section = "Оружие и боеприпасы" if field.group.startswith("Боеприпасы") else "Инвентарь"
            if field.group not in groups:
                page = pages[section]
                groups[field.group] = (
                    page if section == field.group else page.add_child(TreeNode(field.group, node_type="dir"))
                )
            note = field.note
            if field.editable:
                note += f" Диапазон: {field.minimum}–{field.maximum}."
            node = groups[field.group].add_child(
                TreeNode(
                    field.label,
                    field.value,
                    meta={
                        "editable": field.editable,
                        "ref": ("value",),
                        "base": {"value": field.value},
                        "orig": field.value,
                        "gta_semantic": field.ident,
                        "gta_note": note,
                    },
                )
            )
            nodes[field.ident] = node
        for owner, inv in semantic.invs.items():
            char, ru = OWNERS[owner]
            for row in inv.rows:
                if not row.registered or f"item:{char}:{row.index}" in nodes:
                    continue
                name = name_for("items", row.item)
                if name == "currency_cash":
                    continue
                weapon = name.startswith(("weaponspec_", "weaponkit_", "weaponmod_", "ammo_"))
                page = pages["Оружие и боеприпасы" if weapon else "Инвентарь"]
                title = ("Оружие и детали" if weapon else "Другие строки") + f" · {ru} · просмотр"
                if title not in groups:
                    groups[title] = page.add_child(TreeNode(title, node_type="dir"))
                groups[title].add_child(
                    TreeNode(
                        f"{name} · 0x{row.item:08x} [{row.index}]",
                        row.quantity.value,
                        meta={
                            "editable": False,
                            "read_only_reason": "Связанный предмет или неизвестный лимит.",
                        },
                    )
                )

    def _statistics(self, semantic, page, metadata):
        groups = {}
        for base, scope, qualifier, token in semantic.stat_rows:
            if base not in groups:
                label = f"{COUNTERS[base]} · {base}" if base in COUNTERS else base
                groups[base] = page.add_child(TreeNode(label, node_type="dir"))
            raw = metadata["raw_nodes"][token.start]
            scope_ru = {"charlucia": "Люсия", "charjason": "Джейсон", "story000": "Общий"}.get(scope, scope)
            label = f"{scope_ru} · {qualifier} · {base} · {semantic.labels[token.start].split(' · ')[-1]}"
            alias = groups[base].add_child(TreeNode(label, raw.value, meta=raw.meta))
            metadata["stat_nodes"][token.start] = alias

    def _tree(self, token: Token, parent: TreeNode, semantic, raw_nodes) -> None:
        totals = Counter(k for k, _ in token.children)
        seen = Counter()
        for key, child in token.children:
            seen[key] += 1
            label = key_label(key)
            if totals[key] > 1:
                label += f" [{seen[key]}]"
            if child.kind != "scalar":
                branch = parent.add_child(TreeNode(label, node_type="dir", meta={"editable": False}))
                self._tree(child, branch, semantic, raw_nodes)
            else:
                if child.start in semantic.labels:
                    label += " · " + semantic.labels[child.start]
                protected = child.start in semantic.protected
                meta = {
                    "editable": child.value is not None and not protected,
                    "ref": ("value",),
                    "base": {"value": child.value},
                    "orig": child.value,
                    "gta_offset": child.start,
                }
                if protected:
                    meta["read_only_reason"] = (
                        "Связанное или неподдерживаемое поле. Проверьте соответствующий раздел."
                    )
                elif child.start in semantic.stat_limits:
                    low, high = semantic.stat_limits[child.start]
                    meta["gta_note"] = (
                        f"Экспериментальный счётчик. Диапазон: {low}–{high}. Игра может пересчитать значение."
                    )
                else:
                    meta["gta_note"] = "Экспериментально. Назначение или допустимый диапазон не подтверждены."
                raw_nodes[child.start] = parent.add_child(TreeNode(label, child.value, meta=meta))

    def apply_edit(self, data: SaveData, node: TreeNode, new_value) -> bool:
        data.metadata.pop("gta_edit_error", None)
        if not self.editable or not node.meta.get("editable"):
            return False
        document = data.metadata["asav"].document
        semantic = data.metadata["semantic"]
        changes = data.metadata["changes"]
        try:
            if "gta_semantic" in node.meta:
                plan = semantic.plan(node.meta["gta_semantic"], new_value, changes)
            else:
                pos = node.meta.get("gta_offset")
                original = document.leaves.get(pos)
                if (
                    pos in semantic.protected
                    or original is None
                    or original.value is None
                    or type(new_value) is not type(original.value)
                ):
                    raise ValueError("Недопустимый тип или связанное поле.")
                if pos in semantic.stat_limits:
                    low, high = semantic.stat_limits[pos]
                    if not low <= new_value <= high:
                        raise ValueError(f"Допустимый диапазон: {low}–{high}.")
                if isinstance(new_value, float) and not math.isfinite(new_value):
                    raise ValueError("Число должно быть конечным.")
                if type(new_value) is int and not -(1 << 63) <= new_value < (1 << 64):
                    raise ValueError("Число выходит за 64-битный диапазон.")
                plan = {pos: new_value}
            staged = dict(changes)
            for pos, value in plan.items():
                if value == document.leaves[pos].value:
                    staged.pop(pos, None)
                else:
                    staged[pos] = value
            semantic.refresh(staged)
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            semantic.refresh(changes)
            data.metadata["gta_edit_error"] = str(exc)
            return False
        previous = {
            pos: changes.get(pos, document.leaves[pos].value)
            for pos, value in plan.items()
            if changes.get(pos, document.leaves[pos].value) != value
        }
        if previous:
            data.metadata["history"].append(previous)
        self._sync(data, staged, plan)
        return True

    def undo(self, data: SaveData) -> bool:
        history = data.metadata.get("history")
        if not history:
            return False
        previous = history.pop()
        staged = data.metadata["changes"].copy()
        for pos, old in previous.items():
            if old == data.metadata["asav"].document.leaves[pos].value:
                staged.pop(pos, None)
            else:
                staged[pos] = old
        data.metadata["semantic"].refresh(staged)
        self._sync(data, staged, previous)
        return True

    @staticmethod
    def _sync(data, staged, plan):
        semantic = data.metadata["semantic"]
        data.metadata["changes"] = staged
        for pos, value in plan.items():
            raw = data.metadata["raw_nodes"].get(pos)
            if raw is not None:
                raw.value = raw.meta["base"]["value"] = value
                if pos in staged:
                    raw.meta["after"] = value
                else:
                    raw.meta.pop("after", None)
                if pos in data.metadata["stat_nodes"]:
                    data.metadata["stat_nodes"][pos].value = value
        for ident, quick in data.metadata["semantic_nodes"].items():
            f = semantic.fields[ident]
            quick.value = quick.meta["base"]["value"] = f.value
            if quick.value != quick.meta["orig"]:
                quick.meta["after"] = quick.value
            else:
                quick.meta.pop("after", None)
        data.dirty = staged != data.metadata["saved_changes"]

    def save(self, data: SaveData, target: str) -> None:
        """Write a verified independent ASAV or complete one-version slot ZIP."""
        if not self.editable or "asav" not in data.metadata:
            raise ValueError("Режим только для чтения.")
        slot = data.metadata["slot"]
        path = Path(target).absolute()
        if path.exists() or path.resolve() == slot.path.resolve():
            raise ValueError("Выберите новое имя файла; исходник не перезаписывается.")
        if (
            path.resolve().is_relative_to(_protected_root(slot.folder or slot.path.parent).resolve())
            and slot.folder
        ):
            raise ValueError("Выберите место вне папки сохранений.")
        asav = data.metadata["asav"]
        if _local(slot.path).st_size != len(asav.raw) or slot.path.read_bytes() != asav.raw:
            raise ValueError("Исходник изменился. Откройте сохранение заново.")
        result = asav.encode(data.metadata["changes"])
        if slot.folder:
            if path.suffix.lower() != ".zip":
                raise ValueError("Для слота выберите ZIP.")
            before = _snapshot(slot.path.parent)
            if before != data.metadata["version_snapshot"]:
                raise ValueError("Файлы версии изменились. Откройте сохранение заново.")
            if sum(size for mode, size, _ in before.values() if stat.S_ISREG(mode)) > _MAX_BACKUP:
                raise ValueError("Размер файлов версии превышает 64 МиБ.")
            files = {}
            for name in sorted(_REQUIRED):
                p = slot.path.parent / name
                if not stat.S_ISREG(_local(p).st_mode):
                    raise ValueError("Недопустимый файл в слоте.")
                files[name] = p.read_bytes()
            if files["0"] != asav.raw or files["1"] != data.metadata["companion"]:
                raise ValueError("Исходник изменился. Откройте сохранение заново.")
            if len(files["blobs"]) != 4 or int.from_bytes(files["blobs"], "little") != 2:
                raise ValueError("Неизвестный формат blobs.")
            files["0"] = result
            files["1"] = companion(result, files["1"])
            if before != _snapshot(slot.path.parent):
                raise ValueError("Файлы слота изменились. Закройте игру и повторите.")
            prefix = slot.path.parent.relative_to(_backup_base(slot.folder)).as_posix()
            with path.open("xb") as handle:
                try:
                    with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as archive:
                        for name, value in files.items():
                            archive.writestr(f"{prefix}/{name}", value)
                    with zipfile.ZipFile(path) as archive:
                        for name, value in files.items():
                            if archive.read(f"{prefix}/{name}") != value:
                                raise ValueError("Ошибка проверки ZIP.")
                except BaseException:
                    handle.close()
                    path.unlink(missing_ok=True)
                    raise
        else:
            with path.open("xb") as handle:
                try:
                    handle.write(result)
                    handle.flush()
                    if path.read_bytes() != result:
                        raise ValueError("Ошибка проверки выходного файла.")
                except BaseException:
                    handle.close()
                    path.unlink(missing_ok=True)
                    raise
        data.metadata["saved_changes"] = data.metadata["changes"].copy()
        data.dirty = False

    def describe_detected(self, data: SaveData) -> list[str]:
        report = [f"{n.key}: {n.value}" for n in data.root.children if n.node_type == "value"]
        if "asav" in data.metadata:
            doc = data.metadata["asav"].document
            report.extend(
                [
                    "ASAV: проверены заголовок, код целостности, AES, PKCS#7 и LZ4.",
                    f"JSAV v3: {len(doc.entries)} блоков, {len(doc.leaves)} значений.",
                    "Файл 1: проверен." if "companion" in data.metadata else "Отдельный ASAV.",
                ]
            )
        return report
