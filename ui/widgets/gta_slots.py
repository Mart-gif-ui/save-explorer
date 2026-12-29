"""Выбор, резервное копирование и восстановление слотов GTA VI."""
from __future__ import annotations

import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.parsers.gta_vi import Slot, backup_slot, default_saves, find_slots, restore_slot
from core.utils import human_size

_ZIP_ERRORS = (OSError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, EOFError, zlib.error)


def save_slot_zip(parent: QWidget, slot: Slot) -> Path | None:
    name = f"GTA-VI-{slot.code}-{datetime.now():%Y-%m-%d_%H-%M-%S}.zip"
    documents = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
    target, _ = QFileDialog.getSaveFileName(
        parent, "Резервная копия слота", str(Path(documents) / name), "ZIP-архив (*.zip)",
        options=QFileDialog.DontConfirmOverwrite,
    )
    if not target:
        return None
    path = Path(target)
    if not path.suffix:
        path = path.with_suffix(".zip")
    try:
        count = backup_slot(slot, path)
    except _ZIP_ERRORS as exc:
        QMessageBox.warning(parent, "Не удалось создать копию", str(exc))
        return None
    QMessageBox.information(
        parent, "Резервная копия создана",
        f"Слот {slot.code} сохранён. Проверено файлов: {count}.\n\n{path}",
    )
    return path


def restore_slot_zip(parent: QWidget, slot: Slot) -> Slot | None:
    path, _ = QFileDialog.getOpenFileName(parent, "Выберите свою ZIP-копию слота", "", "ZIP (*.zip)")
    if not path:
        return None
    source = Path(path)
    rollback = source.with_name(f"GTA-VI-{slot.code}-before-{datetime.now():%Y-%m-%d_%H-%M-%S-%f}.zip")

    def confirm(versions: list[Slot]) -> bool:
        latest = versions[0]
        box = QMessageBox(parent)
        box.setWindowTitle("Восстановление слота GTA VI")
        box.setIcon(QMessageBox.Warning)
        box.setTextFormat(Qt.PlainText)
        box.setText(f"Заменить все версии {slot.code} из ZIP? Перед заменой закройте игру и лаунчер.")
        box.setInformativeText(
            f"Выбрано сейчас: {slot.title} · {slot.date_label}\n"
            f"В копии: {latest.title} · {latest.date_label}\n"
            f"Версий в копии: {len(versions)} · {latest.platform}\n\n"
            f"Текущий слот будет сохранён в отдельный ZIP для отката:\n{rollback}"
        )
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        box.setDefaultButton(QMessageBox.Cancel)
        return box.exec() == QMessageBox.Yes

    try:
        restored = restore_slot(slot, source, rollback, confirm)
    except _ZIP_ERRORS as exc:
        QMessageBox.warning(parent, "Восстановление слота GTA VI", str(exc))
        return None
    if restored:
        QMessageBox.information(parent, "Слот восстановлен", f"Копия для отката:\n{rollback}")
    return restored


class SlotDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, root: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("Слоты GTA VI")
        self.resize(930, 456)
        self.root = root or default_saves()
        self.slots: list[Slot] = []
        self.selected: Slot | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        title = QLabel("Сохранения GTA VI")
        title.setStyleSheet("font-size: 21px; font-weight: 600;")
        heading.addWidget(title)
        heading.addStretch()
        self.summary = QLabel()
        self.summary.setStyleSheet("color: #aec1db;")
        heading.addWidget(self.summary)
        layout.addLayout(heading)

        tools = QHBoxLayout()
        self.location = QLineEdit()
        self.location.setReadOnly(True)
        self.location.setPlaceholderText("Выберите папку saves или SARC…")
        self.location.setAccessibleName("Папка сохранений")
        tools.addWidget(self.location, 1)
        choose = QPushButton("Выбрать папку…")
        choose.clicked.connect(self._choose)
        tools.addWidget(choose)
        refresh = QPushButton("Обновить")
        refresh.setShortcut("F5")
        refresh.clicked.connect(self.reload)
        tools.addWidget(refresh)
        layout.addLayout(tools)

        self.listing = QTreeWidget()
        self.listing.setRootIsDecorated(False)
        self.listing.setAlternatingRowColors(True)
        self.listing.setSelectionMode(QAbstractItemView.SingleSelection)
        self.listing.setAccessibleName("Сохранения GTA VI")
        self.listing.setHeaderLabels(["Название", "Тип", "Дата и время", "Слот", "Папка", "Размер"])
        self.listing.setStyleSheet(
            "QTreeView::item { padding: 8px 4px; }"
            "QTreeView::item:selected { background: #294873; color: white; }"
            "QHeaderView::section { padding: 7px 5px; }"
        )
        header = self.listing.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column, width in enumerate((154, 164, 104, 78, 94), 1):
            self.listing.setColumnWidth(column, width)
        self.listing.currentItemChanged.connect(self._selection)
        self.listing.itemDoubleClicked.connect(self._accept_slot)
        layout.addWidget(self.listing, 1)
        self.notice = QLabel()
        self.notice.setTextFormat(Qt.PlainText)
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet("color: #f6c37e;")
        layout.addWidget(self.notice)
        self.note = QLabel()
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: #b7c8df;")
        layout.addWidget(self.note)

        actions = QHBoxLayout()
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        actions.addStretch()
        self.inspect = QPushButton("Открыть в дереве")
        self.inspect.clicked.connect(self._accept_slot)
        self.inspect.setDefault(True)
        actions.addWidget(self.inspect)
        self.backup = QPushButton("Создать ZIP-копию…")
        self.backup.setObjectName("primary")
        self.backup.clicked.connect(self._backup)
        actions.addWidget(self.backup)
        layout.addLayout(actions)
        self.reload()

    def _choose(self):
        path = QFileDialog.getExistingDirectory(self, "Выберите папку saves или SARC", str(self.root or ""))
        if path:
            self.root = Path(path)
            self.reload()

    def reload(self):
        previous = self.selected.path if self.selected else None
        self.listing.clear()
        self.selected = None
        self.location.setText(str(self.root or ""))
        self.location.setToolTip(self.location.text())
        self.slots, issues = find_slots(self.root) if self.root else ([], [])
        self.notice.setVisible(bool(issues))
        self.notice.setText(f"Пропущено: {len(issues)}. {issues[0]}" if issues else "")
        self.notice.setToolTip("\n".join(issues))
        self.summary.setText(f"Найдено: {len(self.slots)}   ·   Местное время")
        selected_index = 0
        for index, slot in enumerate(self.slots):
            if slot.path == previous:
                selected_index = index
            title = slot.title
            if slot.kind == "Автосохранение":
                title = title.partition(")")[2].strip() or title
            item = QTreeWidgetItem([
                title, slot.kind, slot.date_label, slot.code, slot.path.parent.name, human_size(slot.size)
            ])
            for column in range(6):
                item.setToolTip(column, str(slot.path))
            self.listing.addTopLevelItem(item)
        self.listing.setCurrentItem(self.listing.topLevelItem(selected_index))
        self._selection()

    def _selection(self):
        row = self.listing.indexOfTopLevelItem(self.listing.currentItem())
        slot = self.slots[row] if 0 <= row < len(self.slots) else None
        self.selected = slot
        self.inspect.setEnabled(slot is not None)
        missing = slot.missing if slot else []
        self.backup.setEnabled(slot is not None and not missing)
        if not slot:
            self.note.setText("Слоты не найдены. Выберите папку saves или папку слота SARC…")
        elif missing:
            self.note.setText(f"Слот неполный. Проверьте файлы: {', '.join(missing)}.")
        else:
            self.note.setText(
                f"{slot.platform}  ·  {slot.folder.name}  ·  Поддерживаемые поля можно изменить в копии.\n"
                "ZIP включает все версии слота. Для восстановления откройте слот в дереве и выберите "
                "«Восстановить слот из ZIP…»."
            )

    def _accept_slot(self):
        if self.selected:
            self.accept()

    def _backup(self):
        if self.selected:
            save_slot_zip(self, self.selected)
