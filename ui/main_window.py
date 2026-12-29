"""Главное окно Save Explorer."""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QStyle,
    QTabWidget,
    QToolBar,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from core.models.save_data import SaveData, atomic_output
from core.models.tree_node import TreeNode, value_type_name
from core.parsers.base import BaseEngine
from core.plugins import OperationCancelled, PluginManager, UnsupportedFormatError
from core.utils import export_state, human_size, json_dumps_pretty, to_jsonable
from ui.load_thread import LoadThread
from ui.tree_model import TreeModel
from ui.widgets.diff_widget import DiffDialog
from ui.widgets.editor_dialog import open_value_edit
from ui.widgets.gta_slots import SlotDialog, restore_slot_zip, save_slot_zip
from ui.widgets.hex_view import HexView
from ui.widgets.signature_dialog import SignatureDialog

LARGE_FILE = 50 * 1024 * 1024  # 50 МБ


def coerce_import(plain: Any, current: Any) -> Any:
    """Приводит импортируемое значение к типу текущего значения узла."""
    if isinstance(current, bool):
        if isinstance(plain, bool):
            return plain
        return str(plain).lower() in ("true", "1", "да", "истина", "yes")
    if isinstance(current, int):
        if isinstance(plain, bool):
            return int(plain)
        if isinstance(plain, float) and not plain.is_integer():
            raise ValueError("Ожидается целое число")
        return int(plain)
    if isinstance(current, float):
        return float(plain)
    if isinstance(current, str):
        if isinstance(plain, str):
            return plain
        return json.dumps(plain, ensure_ascii=False)
    return plain


def _editable_node(node: TreeNode | None) -> bool:
    if node is None or node.node_type not in ("value", "cell"):
        return False
    if node.meta.get("editable") is False:
        return False
    return bool(node.meta.get("sqlite_cell")) or (
        bool(node.meta.get("ref")) and node.meta.get("base") is not None
    )


class MainWindow(QMainWindow):
    def __init__(self, plugin_dir: str | None = None):
        super().__init__()
        self.setWindowTitle("Save Explorer")
        self.resize(1180, 760)
        self.setWindowIcon(self.style().standardIcon(QStyle.SP_ComputerIcon))

        self.manager = PluginManager(plugin_dir=self.manager_default_dir(plugin_dir))
        try:
            self.manager.load()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка плагинов", f"Не удалось загрузить движки:\n{exc}")

        self.data: SaveData | None = None
        self.engine: BaseEngine | None = None
        self._load_thread: LoadThread | None = None
        self._slots_root: Path | None = None
        self._previous_widths: list[int] = []
        self._doc_ctx: dict = {}
        self._doc_editable = False

        self._build_ui()
        self._reset_state()

    @staticmethod
    def manager_default_dir(plugin_dir: str | None) -> str | None:
        if plugin_dir:
            return os.path.abspath(plugin_dir)
        return PluginManager.plugin_dir_default()

    # ================================================================== UI

    def _build_ui(self) -> None:
        self._build_toolbar()

        splitter = QSplitter(Qt.Horizontal)
        self.setCentralWidget(splitter)

        # --- левая панель: поиск + дерево
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(4, 4, 4, 4)

        self.gta_bar = QWidget()
        nav = QHBoxLayout(self.gta_bar)
        nav.setContentsMargins(0, 0, 0, 0)
        self.gta_section = QComboBox()
        self.gta_section.setAccessibleName("Раздел GTA VI")
        self.gta_section.currentTextChanged.connect(self._gta_navigate)
        self.gta_undo = QPushButton("Отменить правку")
        self.gta_undo.clicked.connect(self._gta_undo)
        nav.addWidget(self.gta_section, 1)
        nav.addWidget(self.gta_undo)
        left_layout.addWidget(self.gta_bar)

        self.gta_backups = QWidget()
        backups = QVBoxLayout(self.gta_backups)
        for action in (self.act_save_copy, self.act_restore):
            button = QPushButton()
            action.changed.connect(lambda a=action, b=button: self._sync_action(a, b))
            button.clicked.connect(action.trigger)
            backups.addWidget(button)
        help_text = QLabel("Перед восстановлением программа создаст ZIP отката. "
                           "Восстановление заменит все версии слота.")
        help_text.setWordWrap(True)
        backups.addWidget(help_text)
        left_layout.addWidget(self.gta_backups)

        self.gta_settings = QWidget()
        options = QVBoxLayout(self.gta_settings)
        self.gta_diff = QCheckBox("Показывать сравнение после правки")
        self.gta_diff.setChecked(True)
        self.gta_expand = QCheckBox("Раскрывать результаты поиска")
        self.gta_expand.setChecked(True)
        self.gta_expand.toggled.connect(lambda _: self._search_timer.start())
        options.addWidget(QLabel("Настройки GTA VI на время сеанса"))
        options.addWidget(self.gta_diff)
        options.addWidget(self.gta_expand)
        left_layout.addWidget(self.gta_settings)

        search_row = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Имя / хеш или value:123")
        self.search_edit.setClearButtonEnabled(True)
        self.filter_only = QCheckBox("Только совпадения")
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.filter_only)
        left_layout.addLayout(search_row)

        self.tree = QTreeView()
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(True)
        self.model = TreeModel(self)
        self.tree.setModel(self.model)
        self.tree.setColumnWidth(0, 340)
        left_layout.addWidget(self.tree, 1)
        splitter.addWidget(left)

        # --- правая панель: вкладки
        self.tabs = QTabWidget()
        self.details_tab = self._build_details_tab()
        self.doc_tab = self._build_doc_tab()
        self.hex_tab = self._build_hex_tab()
        self.tabs.addTab(self.details_tab, "Детали")
        self.tabs.addTab(self.doc_tab, "JSON / текст")
        self.tabs.addTab(self.hex_tab, "Hex")
        splitter.addWidget(self.tabs)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([620, 540])

        # сигналы
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._on_search_changed)
        self.search_edit.textChanged.connect(lambda _: self._search_timer.start())
        self.filter_only.toggled.connect(lambda _: self._search_timer.start())
        self.tree.selectionModel().currentChanged.connect(self._on_selection)

        # статус-бар
        self.status = self.statusBar()
        self.status_engine = QLabel("Движок: —")
        self.status_engine.setObjectName("dim")
        self.status.addPermanentWidget(self.status_engine)
        self.status.showMessage("Откройте файл сохранения (Ctrl+O).")

        self._build_menus()

    def _build_toolbar(self) -> None:
        tb = QToolBar("Основная")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        self.addToolBar(tb)
        icon = self.style().standardIcon

        self.act_open = QAction(icon(QStyle.SP_DialogOpenButton), "Открыть", self)
        self.act_open.setShortcut("Ctrl+O")
        self.act_open.triggered.connect(self._open_file)

        self.act_slots = QAction("Слоты GTA VI…", self)
        self.act_slots.setToolTip("Слоты GTA VI и резервное копирование (Ctrl+Shift+G)")
        self.act_slots.setShortcut("Ctrl+Shift+G")
        self.act_slots.triggered.connect(self._browse_slots)

        self.act_save = QAction(icon(QStyle.SP_DialogSaveButton), "Сохранить", self)
        self.act_save.setShortcut("Ctrl+S")
        self.act_save.triggered.connect(self._save)

        self.act_save_copy = QAction(icon(QStyle.SP_FileLinkIcon), "Сохранить копию", self)
        self.act_save_copy.triggered.connect(self._save_copy)

        self.act_restore = QAction(icon(QStyle.SP_DialogResetButton), "Восстановить из копии", self)
        self.act_restore.triggered.connect(self._restore_from_copy)

        self.act_signatures = QAction(icon(QStyle.SP_FileDialogInfoView), "Сигнатуры / CRC", self)
        self.act_signatures.triggered.connect(self._show_signatures)

        self.act_plugin_template = QAction(
            icon(QStyle.SP_FileDialogNewFolder), "Шаблон плагина", self
        )
        self.act_plugin_template.setToolTip(
            "Создать файл-шаблон движка в папке plugins/ (для нераспознанных форматов)."
        )
        self.act_plugin_template.triggered.connect(self._create_plugin_template)

        self.act_export = QAction(icon(QStyle.SP_ArrowDown), "Экспорт JSON", self)
        self.act_export.setShortcut("Ctrl+E")
        self.act_export.triggered.connect(self._export_json)

        self.act_import = QAction(icon(QStyle.SP_ArrowUp), "Импорт JSON", self)
        self.act_import.setShortcut("Ctrl+I")
        self.act_import.triggered.connect(self._import_json)

        self.act_about = QAction(icon(QStyle.SP_MessageBoxInformation), "О программе", self)
        self.act_about.triggered.connect(self._about)

        for act in (self.act_open, self.act_slots, self.act_save, self.act_save_copy, self.act_restore,
                    self.act_signatures, self.act_export, self.act_import,
                    self.act_plugin_template, self.act_about):
            tb.addAction(act)
            if act is self.act_save_copy:
                tb.addSeparator()
            if act is self.act_signatures:
                tb.addSeparator()
            if act is self.act_plugin_template:
                tb.addSeparator()

    def _build_menus(self) -> None:
        file_menu = self.menuBar().addMenu("&Файл")
        file_menu.addAction(self.act_open)
        file_menu.addAction(self.act_slots)
        file_menu.addAction(self.act_save)
        file_menu.addAction(self.act_save_copy)
        file_menu.addAction(self.act_restore)
        file_menu.addSeparator()
        file_menu.addAction(self.act_export)
        file_menu.addAction(self.act_import)
        plugins_menu = self.menuBar().addMenu("&Плагины")
        plugins_menu.addAction(self.act_plugin_template)
        help_menu = self.menuBar().addMenu("&Справка")
        help_menu.addAction(self.act_about)

    def _build_details_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.detail_key = QLabel("—")
        self.detail_key.setWordWrap(True)
        self.detail_path = QLabel("")
        self.detail_path.setObjectName("dim")
        self.detail_path.setWordWrap(True)
        self.detail_type = QLabel("")
        self.detail_value = QLabel("")
        self.detail_value.setObjectName("dim")
        self.detail_value.setWordWrap(True)
        self.detail_size = QLabel("")
        self.detail_note = QLabel("")
        self.detail_note.setObjectName("dim")
        self.detail_note.setWordWrap(True)

        layout.addWidget(QLabel("Имя:"))
        layout.addWidget(self.detail_key)
        layout.addWidget(QLabel("Путь:"))
        layout.addWidget(self.detail_path)
        layout.addWidget(QLabel("Тип:"))
        layout.addWidget(self.detail_type)
        layout.addWidget(QLabel("Значение:"))
        layout.addWidget(self.detail_value)
        layout.addWidget(QLabel("Размер:"))
        layout.addWidget(self.detail_size)
        layout.addWidget(self.detail_note)
        layout.addStretch()

        row = QHBoxLayout()
        self.btn_edit = QPushButton("Изменить значение…")
        self.btn_edit.setObjectName("primary")
        self.btn_diff = QPushButton("Просмотр до/после")
        self.btn_extract = QPushButton("Извлечь файл…")
        row.addWidget(self.btn_edit)
        row.addWidget(self.btn_diff)
        row.addWidget(self.btn_extract)
        layout.addLayout(row)

        self.btn_edit.clicked.connect(self._edit_value)
        self.btn_diff.clicked.connect(self._show_diff_current)
        self.btn_extract.clicked.connect(self._extract_file)
        return tab

    def _build_doc_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.doc_edit = QPlainTextEdit()
        self.doc_edit.setPlaceholderText("Здесь будет содержимое JSON-файла.")
        layout.addWidget(self.doc_edit)
        self.doc_note = QLabel("")
        self.doc_note.setObjectName("dim")
        self.doc_note.setWordWrap(True)
        layout.addWidget(self.doc_note)
        row = QHBoxLayout()
        self.btn_doc_apply = QPushButton("Применить документ")
        self.btn_doc_apply.setObjectName("primary")
        self.btn_doc_reload = QPushButton("Обновить")
        row.addWidget(self.btn_doc_apply)
        row.addWidget(self.btn_doc_reload)
        row.addStretch()
        layout.addLayout(row)
        self.btn_doc_apply.clicked.connect(self._apply_document)
        self.btn_doc_reload.clicked.connect(self._reload_document)
        self.btn_doc_apply.setDisabled(True)
        return tab

    def _build_hex_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.hex_view = HexView()
        layout.addWidget(self.hex_view, 1)

        row = QHBoxLayout()
        row.addWidget(QLabel("Смещение:"))
        self.hex_offset = QLineEdit()
        self.hex_offset.setPlaceholderText("0x или десятичное число")
        self.btn_hex_goto = QPushButton("Перейти")
        self.hex_info = QLabel("")
        self.hex_info.setObjectName("dim")
        row.addWidget(self.hex_offset, 1)
        row.addWidget(self.btn_hex_goto)
        layout.addLayout(row)
        layout.addWidget(self.hex_info)

        self.btn_hex_goto.clicked.connect(self._hex_goto)
        self.hex_offset.returnPressed.connect(self._hex_goto)
        self.hex_view.selection_changed.connect(self._hex_status)
        return tab

    # ================================================================== state

    @staticmethod
    def _sync_action(action, button):
        button.setText(action.text())
        button.setEnabled(action.isEnabled())

    def _gta_navigate(self, name):
        if not name or not self.data or self.data.engine != "gta_vi":
            return
        self.gta_settings.setVisible(name == "Настройки")
        self.gta_backups.setVisible(name == "Резервные копии")
        page = self.data.metadata.get("pages", {}).get(name, self.data.root)
        self.model.set_root(page)
        self.search_edit.clear()
        self._search_timer.stop()
        self.model.set_filter("")
        if page is not self.data.root and name not in ("Статистика", "Расширенный редактор хешей"):
            self.tree.expandToDepth(0)
        self.tabs.setCurrentIndex(0)
        self._select_first()

    def _gta_undo(self):
        if self.data and self.data.engine == "gta_vi" and self.engine.undo(self.data):
            self._refresh_tree()
            self._on_selection(self.tree.currentIndex(), None)
            self._gta_status()
            self.status.showMessage("Последняя правка и все связанные значения отменены.", 5000)

    def _gta_status(self):
        slot = self.data.metadata["slot"]
        self.gta_undo.setEnabled(bool(self.data.metadata.get("history")))
        suffix = " *" if self.data.dirty else ""
        self.setWindowTitle(f"Save Explorer — {slot.code} · {slot.title}{suffix}")

    def _reset_state(self) -> None:
        self.gta_bar.hide()
        self.gta_backups.hide()
        self.gta_settings.hide()
        self.gta_section.clear()
        if self.data is not None:
            if self.data.engine == "gta_vi":
                self.filter_only.setChecked(self._previous_filter)
                self.search_edit.clear()
                self._search_timer.stop()
                self.model.set_filter("")
                for column, width in enumerate(self._previous_widths):
                    self.tree.setColumnWidth(column, width)
            for key in ("zip_obj", "conn"):
                resource = self.data.metadata.get(key)
                if resource is not None:
                    try:
                        resource.close()
                    except Exception:
                        logging.getLogger(__name__).warning("Ошибка закрытия %s", key, exc_info=True)
        self.data = None
        self.engine = None
        self.model.set_root(None)
        self._doc_ctx = {}
        self._doc_editable = False
        for act in (self.act_save, self.act_save_copy, self.act_restore,
                    self.act_signatures, self.act_export, self.act_import,
                    self.act_plugin_template):
            act.setEnabled(False)
        self.detail_key.setText("—")
        self.detail_path.setText("")
        self.detail_type.setText("")
        self.detail_value.setText("")
        self.detail_size.setText("")
        self.detail_note.setText("")
        self.btn_edit.setDisabled(True)
        self.btn_diff.setDisabled(True)
        self.btn_extract.setDisabled(True)
        self.doc_edit.clear()
        self.doc_edit.setReadOnly(True)
        self.btn_doc_apply.setDisabled(True)
        self.hex_view.set_data(b"")
        self.hex_info.setText("")
        self.status_engine.setText("Движок: —")

    # ================================================================== открытие

    def _browse_slots(self) -> None:
        dialog = SlotDialog(self, self._slots_root)
        accepted = dialog.exec()
        self._slots_root = dialog.root
        selected = dialog.selected
        dialog.deleteLater()
        if accepted and selected:
            self._open_path(str(selected.path))

    def _open_file(self) -> None:
        filters = (
            "Все движки (*.save *.sav *.json *.db *.sqlite *.sqlite3 *.db3 *.zip *.7z "
            "*.dat *.pak *.bin *.cfg *.ini *.asav 0);;"
            "Слот GTA VI (0 *.asav);;"
            "Файлы сохранений (*.save *.sav);;"
            "Архивы (*.zip *.7z);;"
            "Базы данных (*.db *.sqlite *.sqlite3 *.db3);;"
            "JSON (*.json *.js *.cfg *.ini);;"
            "Все файлы (*.*)"
        )
        path, _ = QFileDialog.getOpenFileName(self, "Открыть сохранение", "", filters)
        if not path:
            return
        self._open_path(path)

    def _has_draft(self) -> bool:
        return self._doc_editable and self.doc_edit.document().isModified()

    def _can_leave(self) -> bool:
        if self.data is None or not (self.data.dirty or self._has_draft()):
            return True
        answer = QMessageBox.question(
            self, "Несохранённые изменения", "Сохранить изменения перед продолжением?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel,
        )
        return answer == QMessageBox.Discard or (answer == QMessageBox.Save and self._save())

    def _open_path(self, path: str, *, restoring: bool = False) -> None:
        if self._load_thread is not None and self._load_thread.isRunning():
            self.status.showMessage("Дождитесь окончания предыдущей загрузки.", 5000)
            return
        if not restoring and not self._can_leave():
            return
        try:
            cls = self.manager.detect(path)
        except UnsupportedFormatError as exc:
            QMessageBox.critical(self, "Формат не определён", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка", f"Не удалось определить формат:\n{exc}")
            return

        allow_code = False
        if cls.engine_name == "renpy":
            resp = QMessageBox.warning(
                self,
                "Предупреждение о безопасности (pickle)",
                "Файлы сохранений Ren'Py содержат данные, сериализованные через pickle.\n"
                "При загрузке такой файл потенциально исполняет код — открывайте только "
                "СОБСТВЕННЫЕ сохранения из проверенных источников.\n\n"
                "Продолжить открытие?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if resp != QMessageBox.Yes:
                return

        try:
            engine = self.manager.make(cls)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка", f"Не удалось создать движок:\n{exc}")
            return

        size = os.path.getsize(path)
        if size >= LARGE_FILE or (engine.engine_name == "gta_vi" and size >= 64 * 1024):
            self._open_async(engine, path, allow_code)
        else:
            try:
                data = engine.open(path, allow_code)
            except OperationCancelled:
                return
            except Exception as exc:  # noqa: BLE001
                self.status.showMessage(f"Ошибка открытия: {exc}", 8000)
                QMessageBox.critical(self, "Не удалось открыть файл", str(exc))
                return
            self._set_data(data, engine)

    def _open_async(self, engine: BaseEngine, path: str, allow_code: bool) -> None:
        dialog = QProgressDialog("Загрузка большого файла…", "Отмена", 0, 0, self)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        canceled = {"flag": False}
        dialog.canceled.connect(lambda: canceled.__setitem__("flag", True))

        thread = LoadThread(engine, path, allow_code)
        self._load_thread = thread

        def on_loaded(data):
            dialog.cancel()
            if canceled["flag"]:
                return
            self._set_data(data, engine)

        def on_failed(message):
            dialog.cancel()
            if canceled["flag"]:
                return
            self.status.showMessage(f"Ошибка открытия: {message}", 8000)
            QMessageBox.critical(self, "Не удалось открыть файл", message)

        thread.loaded.connect(on_loaded)
        thread.failed.connect(on_failed)
        thread.finished.connect(dialog.close)
        thread.start()

    # ================================================================== данные

    def _set_data(self, data: SaveData, engine: BaseEngine) -> None:
        self._reset_state()
        self.data = data
        self.engine = engine
        self.model.set_root(data.root)
        self.setWindowTitle(f"Save Explorer — {os.path.basename(data.source_path)}")

        editable = engine.editable
        slot = data.metadata.get("slot") if engine.engine_name == "gta_vi" else None
        self.act_save.setEnabled(editable)
        self.act_save.setText("Сохранить отредактированную копию…" if slot and editable else "Сохранить")
        self.act_save_copy.setText("Создать ZIP-копию слота…" if slot else "Сохранить копию")
        self.act_save_copy.setEnabled(not slot or (slot.folder is not None and not slot.missing))
        self.act_restore.setText("Восстановить слот из ZIP…" if slot else "Восстановить из копии")
        self.act_restore.setEnabled(
            not slot or (self.act_save_copy.isEnabled() and slot.platform != "Неизвестна")
        )
        self.act_signatures.setEnabled(True)
        self.act_export.setEnabled(not slot)
        self.act_import.setEnabled(editable and not slot)
        if slot:
            self._previous_widths = [self.tree.columnWidth(c) for c in (0, 1)]
            self._previous_filter = self.filter_only.isChecked()
            self.filter_only.setChecked(True)
            self.gta_bar.show()
            self.gta_section.addItems(list(data.metadata.get("pages", {"Главная панель": data.root})))
            self.gta_section.addItems(["Резервные копии", "Настройки"])
            self._gta_status()
            self.tree.setColumnWidth(0, 360 if editable else 242)
            self.tree.setColumnWidth(1, 130 if editable else 268)
            self.setWindowTitle(f"Save Explorer — {slot.code} · {slot.title}")
            self.tabs.setCurrentIndex(0)
            self.search_edit.clear()
            self._search_timer.stop()
            self.model.set_filter("")
        if engine.engine_name == "binary":
            self.act_plugin_template.setEnabled(True)

        size = os.path.getsize(data.source_path)
        self.status_engine.setText(
            f"Движок: {engine.display_name} · {engine.engine_name} · {human_size(size)}"
        )

        if data.warnings:
            self.status.showMessage(data.warnings[0], 10000)

        if not slot:
            self.tree.expandToDepth(1)
        self._refresh_document_tab(None)
        if slot and data.raw:
            self.hex_view.set_data(data.raw)
            self.hex_info.setText(f"ASAV · {slot.code} · Исходные байты")
        elif engine.engine_name == "binary" and data.raw:
            self.hex_view.set_data(data.raw)
            magic = (data.metadata.get("magic") or b"").hex()
            ascii_form = "".join(chr(b) if 32 <= b < 127 else "." for b in (data.metadata.get("magic") or b"")[:16])
            self.hex_info.setText(
                f"Формат не определён. Магик-байты: 0x{magic}  «{ascii_form}». "
                "Чтобы разбирать формат, создайте плагин (меню «Плагины» → «Шаблон плагина»)."
            )
        elif engine.engine_name == "renpy":
            self.tabs.setCurrentIndex(0)
        self._select_first()

    def _select_first(self) -> None:
        idx = self.model.index(0, 0)
        if idx.isValid():
            self.tree.setCurrentIndex(idx)

    def _current_node(self) -> TreeNode | None:
        idx = self.tree.currentIndex()
        return self.model.node_from_index(idx)

    def _refresh_tree(self) -> None:
        current = self._current_node()
        self.model.refresh()
        if current is not None:
            self.tree.setCurrentIndex(self.model.index_from_node(current))

    # ================================================================== выбор

    def _on_selection(self, current, previous) -> None:
        node = self.model.node_from_index(current) if current.isValid() else None
        editable = _editable_node(node)

        self.btn_edit.setEnabled(editable)
        self.btn_diff.setEnabled(editable and "orig" in node.meta)
        self.btn_extract.setEnabled(node is not None and node.node_type == "file")

        if node is None:
            self.detail_key.setText("—")
            self.detail_path.setText("")
            self.detail_type.setText("")
            self.detail_value.setText("")
            self.detail_size.setText("")
            self.detail_note.setText("")
            return

        self.detail_key.setText(node.key)
        self.detail_path.setText(node.path_str("/"))
        if node.node_type in ("dir", "table", "row"):
            self.detail_type.setText(f"контейнер ({node.node_type})")
        else:
            self.detail_type.setText(value_type_name(node.value))
        self.detail_value.setText(json_dumps_pretty(to_jsonable(node.value))[:2000])
        if node.node_type == "file":
            info = node.meta.get("entry")
            if info is not None and hasattr(info, "file_size"):
                self.detail_size.setText(human_size(info.file_size))
            else:
                self.detail_size.setText("файл")
        elif node.node_type in ("table", "row"):
            self.detail_size.setText("")
        else:
            self.detail_size.setText(human_size(None))

        notes = []
        if node.meta.get("truncated"):
            notes.append(f"показаны первые {len(node.children)} строк из {node.meta.get('total')}")
        if node.meta.get("is_json"):
            notes.append("JSON-файл: значения редактируются в дереве")
        if node.meta.get("gta_note"):
            notes.append(node.meta["gta_note"])
        if node.meta.get("read_only_reason"):
            notes.append("только чтение: " + node.meta["read_only_reason"])
        if not editable and not notes:
            notes.append("не редактируется")
        self.detail_note.setText("; ".join(notes))

        if not self._has_draft():
            self._refresh_document_tab(node)

    def _refresh_document_tab(self, node: TreeNode | None) -> None:
        """Наполняет вкладку «JSON / текст»."""
        if self.data is None or self.engine is None:
            self.doc_note.setText("")
            self.btn_doc_apply.setDisabled(True)
            return

        if self.engine.engine_name == "gta_vi":
            self.doc_edit.clear()
            self.doc_edit.setReadOnly(True)
            self._doc_editable = False
            if "asav" in self.data.metadata:
                self.doc_note.setText(
                    "Правьте значения в дереве. Повторяющиеся ключи и исходный порядок "
                    "сохраняются. Для записи выберите «Сохранить отредактированную копию»."
                )
                if node is not None and ("gta_offset" in node.meta or "gta_semantic" in node.meta):
                    self.doc_edit.setPlainText(json_dumps_pretty(node.value))
            else:
                self.doc_note.setText(self.data.warnings[0] if self.data.warnings else
                                      "Метаданные слота доступны на вкладке «Детали».")
            self.btn_doc_apply.setDisabled(True)
            return

        if self.engine.engine_name == "renpy":
            json_object = self.data.metadata.get("json_object")
            json_is_pickle = bool(self.data.metadata.get("json_is_pickle"))
            if json_object is not None:
                text = json_dumps_pretty(json_object)
            else:
                text = self.data.metadata.get("json_text") or "{}"
            self._doc_ctx = {"kind": "renpy_json"}
            self._doc_editable = not json_is_pickle
            self.doc_edit.setReadOnly(json_is_pickle)
            if json_is_pickle and json_object is None:
                text = ""
            self.doc_edit.setPlainText(text)
            if json_is_pickle:
                self.doc_note.setText(
                    "Метаданные не в формате JSON. Исходные байты сохранятся без изменений."
                )
                self.btn_doc_apply.setDisabled(True)
            else:
                self.doc_note.setText(
                    "JSON-метаданные сохранения (имя слота, версия, заметки). "
                    "Изменения применяются при сохранении."
                )
                self.btn_doc_apply.setEnabled(True)
            return

        if self.engine.engine_name == "json":
            obj = self.data.metadata.get("json_obj")
            self._doc_ctx = {"kind": "whole_json"}
            self._doc_editable = True
            self.doc_edit.setReadOnly(False)
            self.doc_edit.setPlainText(json_dumps_pretty(obj))
            self.doc_note.setText("Весь файл JSON. Применение пересоберёт файл целиком.")
            self.btn_doc_apply.setEnabled(True)
            return

        if node is not None and node.node_type == "file" and node.meta.get("zip_name") is not None:
            name = node.meta["zip_name"]
            raw = self._read_archive_bytes(name)
            if raw is None:
                self.doc_edit.clear()
                self.doc_note.setText("Не удалось прочитать файл.")
                self.btn_doc_apply.setDisabled(True)
                return
            text = _decode(raw)
            if node.meta.get("is_json"):
                self._doc_ctx = {"kind": "archive_json", "name": name}
                self.doc_edit.setPlainText(text)
                self.doc_note.setText(
                    f"Просмотр {name} (только чтение). Значения правьте в дереве слева."
                )
                self.btn_doc_apply.setDisabled(True)
            else:
                self._doc_ctx = {"kind": "archive_text", "name": name}
                if len(raw) <= 1024 * 1024:
                    self.doc_edit.setPlainText(text)
                else:
                    self.doc_edit.setPlainText(text[: 1024 * 1024] + "\n… (фрагмент файла)")
                self.doc_note.setText(f"Текстовое содержимое {name} (просмотр).")
                self.btn_doc_apply.setDisabled(True)
            return

        if node is not None and node.node_type == "value" and self.data.raw is not None:
            self.doc_edit.setPlainText("")
            self.doc_note.setText("Для бинарных данных используйте вкладку Hex.")
            self.btn_doc_apply.setDisabled(True)
            return

        self.doc_edit.clear()
        self.doc_note.setText("")
        self.btn_doc_apply.setDisabled(True)

    def _read_archive_bytes(self, name: str) -> bytes | None:
        if self.engine is None or self.data is None:
            return None
        raw = self.data.metadata.get("file_overrides", {}).get(name)
        if raw is None:
            raw = self.engine.read_entry(self.data, name)
        return raw

    def _reload_document(self) -> None:
        if self._has_draft() and QMessageBox.question(
            self, "Обновление", "Отменить неприменённые изменения текста?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._refresh_document_tab(self._current_node())

    # ================================================================== правка значения

    def _edit_value(self) -> None:
        node = self._current_node()
        if not _editable_node(node) or self.data is None or self.engine is None:
            return
        if self._has_draft():
            QMessageBox.information(self, "JSON", "Сначала примените или отмените изменения в JSON.")
            return
        try:
            bak = (None if self.data.engine == "gta_vi" else self.data.ensure_bak())
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось создать резервную копию", str(exc))
            return
        ok, value = open_value_edit(node, bak, self)
        if not ok:
            return
        before = node.meta.get("orig", node.value)
        applied = self.engine.apply_edit(self.data, node, value)
        if applied:
            if self.data.engine != "gta_vi":
                node.meta["after"] = value
            self._refresh_tree()
            self._on_selection(self.tree.currentIndex(), None)
            if self.data.engine == "gta_vi":
                self._gta_status()
            else:
                self._mark_dirty()
            self.status.showMessage(
                f"Значение {node.path_str('/')} обновлено. "
                + (f"Резервная копия: {bak}" if bak else "Исходное сохранение не изменено."), 6000
            )
            if self.data.engine != "gta_vi" or self.gta_diff.isChecked():
                self._show_diff_dialog(before, value, node)
        elif self.data.engine == "gta_vi":
            QMessageBox.warning(self, "Недопустимое значение", self.data.metadata.get(
                "gta_edit_error", "Сохраните исходный тип значения; числа должны быть конечными."))

    def _show_diff_current(self) -> None:
        node = self._current_node()
        if node is None or "orig" not in node.meta:
            return
        self._show_diff_dialog(node.meta["orig"], node.value, node)

    def _show_diff_dialog(self, before: Any, after: Any, node: TreeNode) -> None:
        from core.utils import json_dumps_pretty, to_jsonable

        dlg = DiffDialog(
            json_dumps_pretty(to_jsonable(before)),
            json_dumps_pretty(to_jsonable(after)),
            f"До/после: {node.path_str('/')}",
            self,
        )
        dlg.exec()

    def _extract_file(self) -> None:
        node = self._current_node()
        if node is None or node.node_type != "file":
            return
        name = node.meta.get("zip_name")
        raw = self._read_archive_bytes(name)
        if raw is None:
            self.status.showMessage("Не удалось прочитать файл из архива", 6000)
            return
        default = os.path.basename(name)
        path, _ = QFileDialog.getSaveFileName(self, "Извлечь файл", default)
        if not path or not self._valid_output(path):
            return
        try:
            with atomic_output(path) as tmp, open(tmp, "wb") as fh:
                fh.write(raw)
            self.status.showMessage(f"Файл сохранён: {path}", 6000)
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка", str(exc))

    # ================================================================== документ

    def _apply_document(self) -> bool:
        if not self._doc_editable:
            self.status.showMessage("Редактирование документа недоступно", 4000)
            return False
        text = self.doc_edit.toPlainText()
        kind = self._doc_ctx.get("kind")
        try:
            if kind in ("renpy_json", "whole_json"):
                parsed = json.loads(text)
                if kind == "renpy_json":
                    self.data.metadata["json_text"] = text
                    self.data.metadata["json_object"] = parsed
                    self.data.metadata["json_is_pickle"] = False
                    self._mark_dirty()
                else:
                    err = self.engine.apply_document_edit(self.data, text)
                    if err:
                        raise ValueError(err)
                    self._mark_dirty()
                    self.model.set_root(self.data.root)
                    self.tree.expandToDepth(1)
                self.doc_edit.document().setModified(False)
                self.status.showMessage("Документ JSON применён", 5000)
                return True
            else:
                self.status.showMessage("Документ не редактируется", 4000)
        except ValueError as exc:
            QMessageBox.warning(self, "Некорректный JSON", str(exc))
        return False

    def _mark_dirty(self) -> None:
        if self.data:
            self.data.dirty = True
            self.setWindowTitle(
                f"Save Explorer — {os.path.basename(self.data.source_path)} *"
            )

    # ================================================================== сохранение

    def _save(self) -> bool:
        if self.data is None or self.engine is None:
            return False
        if not self.engine.editable:
            self.status.showMessage("Движок не поддерживает сохранение", 5000)
            return False
        if self._has_draft() and not self._apply_document():
            return False
        if self.engine.engine_name == "gta_vi":
            return self._save_gta_edit()
        if self.engine.engine_name == "renpy":
            resp = QMessageBox.warning(
                self,
                "Внимание: подпись (signatures)",
                "После изменения значений подпись ECDSA в файле станет недействительной, "
                "поэтому она будет удалена. Игра запросит подтверждение загрузки "
                "изменённого сохранения («неизвестная подпись»).\n\n"
                "Сохранить файл?",
                QMessageBox.Save | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if resp != QMessageBox.Save:
                return False
        try:
            self.data.ensure_bak()
            self.engine.save(self.data, self.data.source_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка сохранения", str(exc))
            self.status.showMessage(f"Ошибка сохранения: {exc}", 8000)
            return False
        self._mark_saved()
        self.status.showMessage("Сохранено", 6000)
        return True

    def _save_gta_edit(self) -> bool:
        slot = self.data.metadata["slot"]
        zipped = slot.folder is not None
        folder = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation)
        name = str(Path(folder) / (f"{slot.code}-edited.zip" if zipped else f"{slot.code}-edited.asav"))
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отредактированную копию GTA VI", name,
            "ZIP (*.zip)" if zipped else "ASAV (*.asav);;Все файлы (*)",
        )
        if not path:
            return False
        if zipped and not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            self.engine.save(self.data, path)
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.critical(self, "Ошибка сохранения GTA VI", str(exc))
            return False
        self._gta_status()
        self.status.showMessage(f"Проверенная копия сохранена: {path}", 8000)
        return True

    def _mark_saved(self) -> None:
        self.data.dirty = False
        if self.model.root_node() is not self.data.root:
            self.model.set_root(self.data.root)
            self.tree.expandToDepth(1)
            self._select_first()
        self.setWindowTitle(f"Save Explorer — {os.path.basename(self.data.source_path)}")
        self._refresh_document_tab(self._current_node())

    def _valid_output(self, path: str) -> bool:
        target = os.path.normcase(os.path.realpath(path))
        for reserved in (self.data.source_path, self.data.bak_path()):
            if target == os.path.normcase(os.path.realpath(reserved)):
                QMessageBox.warning(self, "Выбор файла", "Выберите путь, отличный от исходного файла и .bak.")
                return False
        return True

    def _save_copy(self) -> None:
        if self.data is None or self.engine is None:
            return
        if self.engine.engine_name == "gta_vi":
            path = save_slot_zip(self, self.data.metadata["slot"])
            if path:
                self.status.showMessage(f"Создана копия слота: {path}", 8000)
            return
        ext = os.path.splitext(self.data.source_path)[1]
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить копию", "copy" + ext)
        if not path or not self._valid_output(path):
            return
        if self._has_draft() and not self._apply_document():
            return
        try:
            snapshot = replace(self.data, metadata=self.data.metadata.copy(), edits=self.data.edits.copy())
            self.engine.save(snapshot, path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Ошибка", str(exc))
            return
        self.status.showMessage(f"Копия сохранена: {path}", 6000)

    def _restore_from_copy(self) -> None:
        if self.data is None:
            return
        if self.data.engine == "gta_vi":
            if not self._can_leave():
                return
            restored = restore_slot_zip(self, self.data.metadata["slot"])
            if restored:
                if self._slots_root and not self._slots_root.is_dir():
                    self._slots_root = restored.folder
                self._open_path(str(restored.path), restoring=True)
            return
        if not self.data.has_bak():
            QMessageBox.information(self, "Нет копии", "Резервная .bak-копия не найдена.")
            return
        resp = QMessageBox.question(
            self,
            "Восстановить",
            f"Вернуть файл из резервной копии? Текущие изменения будут потеряны.\n{self.data.bak_path()}",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return
        try:
            if not self.data.restore_from_bak():
                QMessageBox.warning(self, "Ошибка", "Не удалось восстановить копию.")
                return
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка", str(exc))
            return
        self.status.showMessage("Файл восстановлен из копии", 6000)
        self._open_path(self.data.source_path, restoring=True)

    # ================================================================== сигнатуры / crc

    def _show_signatures(self) -> None:
        if self.data is None or self.engine is None:
            return
        report = [
            f"Файл: {self.data.source_path}",
            f"Размер: {human_size(os.path.getsize(self.data.source_path))}",
            f"Изменён: {time.ctime(os.path.getmtime(self.data.source_path))}",
            "",
        ]
        lines = self.engine.describe_detected(self.data) or []
        report.extend(lines)
        SignatureDialog(report, f"Сигнатуры / CRC — {self.engine.engine_name}", self).exec()

    # ================================================================== экспорт / импорт

    def _export_json(self) -> None:
        if self.data is None or self.engine is None:
            return
        if self._has_draft() and not self._apply_document():
            return
        default = os.path.splitext(os.path.basename(self.data.source_path))[0] + ".state.json"
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт состояния", default, "JSON (*.json)")
        if not path or not self._valid_output(path):
            return
        payload = export_state(self.engine.engine_name, self.data.source_path, self.data.root, self.data.edits)
        payload["flat"] = self._flatten_values()
        try:
            with atomic_output(path) as tmp, open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            self.status.showMessage(f"Экспортировано: {path}", 6000)
        except OSError as exc:
            QMessageBox.critical(self, "Ошибка", str(exc))

    def _flatten_values(self) -> dict:
        out: dict[str, Any] = {}
        if self.data is None:
            return out
        for node in self.data.root.walk():
            if _editable_node(node):
                out[node.path_str("/")] = to_jsonable(node.value)
        return out

    def _import_json(self) -> None:
        if self.data is None or self.engine is None:
            QMessageBox.information(self, "Нет файла", "Сначала откройте сохранение.")
            return
        if not self.engine.editable or self.data.engine == "gta_vi":
            QMessageBox.information(self, "Импорт", "Импорт состояния для этого формата недоступен.")
            return
        path, _ = QFileDialog.getOpenFileName(self, "Импорт состояния", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Ошибка", str(exc))
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("flat"), dict):
            QMessageBox.warning(self, "Импорт", "Нужен файл состояния Save Explorer с полем flat.")
            return
        if self._has_draft() and not self._apply_document():
            return
        flat = payload["flat"]
        applied = skipped = 0
        try:
            self.data.ensure_bak()
        except OSError as exc:
            QMessageBox.critical(self, "Не удалось создать резервную копию", str(exc))
            return
        for node in self.data.root.walk():
            if not _editable_node(node):
                continue
            p = node.path_str("/")
            if p not in flat:
                continue
            try:
                new_value = coerce_import(flat[p], node.value)
            except (ValueError, TypeError, OverflowError):
                skipped += 1
                continue
            if self.engine.apply_edit(self.data, node, new_value):
                applied += 1
            else:
                skipped += 1
        if applied:
            self._refresh_tree()
            self._on_selection(self.tree.currentIndex(), None)
            self._mark_dirty()
        self.status.showMessage(f"Импорт: применили {applied}, пропущено {skipped}", 7000)

    # ================================================================== поиск / hex / misc

    def _on_search_changed(self) -> None:
        text = self.search_edit.text()
        self.model.set_filter(text, only_matches=self.filter_only.isChecked())
        if self.data and self.data.engine == "gta_vi" and not self.gta_expand.isChecked():
            return
        if text and self.data and self.data.engine == "gta_vi" and len(text.strip()) < 3:
            self.tree.expandToDepth(1)
        elif text and (self.filter_only.isChecked() or self.data is None or self.data.engine != "gta_vi"):
            self.tree.expandAll()
        elif text:
            self.tree.expandToDepth(1)

    def _create_plugin_template(self) -> None:
        """Создаёт файл-шаблон движка в папке plugins/ (не перезаписывая)."""
        template = Path(__file__).resolve().parents[1] / "plugins" / "template_engine.py.example"
        directory = self.manager.plugin_dir or self.manager.plugin_dir_default()
        target = os.path.join(directory, "my_engine.py")
        if os.path.exists(target):
            base = os.path.splitext(target)[0]
            i = 1
            while os.path.exists(f"{base}_{i}.py"):
                i += 1
            target = f"{base}_{i}.py"
        try:
            os.makedirs(directory, exist_ok=True)
            template_text = template.read_text(encoding="utf-8")
            with open(target, "x", encoding="utf-8") as fh:
                fh.write(template_text)
        except OSError as exc:
            self.status.showMessage(f"Не удалось создать шаблон плагина: {exc}", 8000)
            return
        self.status.showMessage(
            f"Создан шаблон плагина: {os.path.basename(target)}. "
            "Перезапустите программу, чтобы загрузить плагин.", 10000
        )

    def _hex_goto(self) -> None:
        raw = self.hex_offset.text().strip()
        if not raw:
            return
        try:
            offset = int(raw, 0) if raw.lower().startswith("0x") else int(raw)
        except ValueError:
            self.status.showMessage("Некорректное смещение", 4000)
            return
        self.hex_view.goto(offset)

    def _hex_status(self, offset: int, byte_: int, count: int) -> None:
        if offset < 0:
            self.hex_info.setText("")
            return
        text = f"смещение 0x{offset:08X} ({offset})"
        if byte_ >= 0:
            text += f" · значение 0x{byte_:02X}"
        if count > 1:
            text += f" · выделено {count} байт"
        self.hex_info.setText(text)

    def _about(self) -> None:
        QMessageBox.about(
            self,
            "О программе",
            "<b>Save Explorer</b> — редактор/просмотрщик файлов сохранений игр.<br><br>"
            "Движки: GTA VI (редактор и копии слотов), Ren'Py (.save), ZIP/7z, JSON, SQLite, бинарный (hex).<br><br>"
            "<i>Инструмент предназначен ТОЛЬКО для законного редактирования "
            "собственных сохранений. Не изменяйте файлы чужих игр и не нарушайте "
            "условия лицензий.</i>",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._load_thread is not None and self._load_thread.isRunning():
            self.status.showMessage("Загрузка ещё не завершена. Закройте окно после её окончания.", 5000)
            event.ignore()
            return
        if not self._can_leave():
            event.ignore()
            return
        self._reset_state()
        super().closeEvent(event)


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return repr(raw)
