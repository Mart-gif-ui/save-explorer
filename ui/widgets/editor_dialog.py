"""Диалог редактирования значения по типу с валидацией и кнопками
«Применить» / «Сбросить» / «Отмена»; показывает путь к .bak-копии."""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

_INT_RE = "integer"
_FLOAT_RE = "float"
_BOOL_RE = "bool"
_STR_RE = "str"
_JSON_RE = "json"
_NONE_RE = "none"


def _guess_edit_type(value: Any) -> tuple[str, str]:
    tname = type(value).__name__
    if value is None:
        return _NONE_RE, "JSON (значение было None)"
    if tname == "int":
        return _INT_RE, "целое число"
    if tname == "float":
        return _FLOAT_RE, "число с плавающей точкой"
    if tname == "bool":
        return _BOOL_RE, "логическое значение"
    if tname == "str":
        return _STR_RE, "строка"
    if tname in ("list", "tuple", "dict", "set"):
        return _JSON_RE, type(value).__name__
    return _STR_RE, "текст (repr)"


def validate(text: str, kind: str) -> tuple[Any, str | None]:
    if kind == _STR_RE:
        return text, None
    text = text.strip()
    if kind == _INT_RE:
        try:
            return int(text), None
        except ValueError:
            return None, "Ожидается целое число."
    if kind == _FLOAT_RE:
        try:
            return float(text), None
        except ValueError:
            return None, "Ожидается число с плавающей точкой."
    if kind == _BOOL_RE:
        return text.lower() in ("истина", "true", "1", "да", "yes"), None
    if kind == _JSON_RE or kind == _NONE_RE:
        if not text:
            return None, None
        try:
            return json.loads(text), None
        except ValueError as exc:
            return None, f"Некорректный JSON: {exc}"
    return text, None


class ValueEditDialog(QDialog):
    def __init__(self, node, bak_path: str | None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Изменение значения")
        self.resize(560, 460)
        self.node = node
        self.result_value = None
        self._kind, type_label = _guess_edit_type(node.value)
        self._initial = node.value

        layout = QVBoxLayout(self)

        path_label = QLabel(f"Путь: <b>{node.path_str('/')}</b>")
        path_label.setWordWrap(True)
        layout.addWidget(path_label)

        if bak_path:
            bak = QLabel(f"Резервная копия: <span style='color:#8fd3ff'>{bak_path}</span>")
        else:
            bak = QLabel("Исходный файл не изменяется. Результат сохраняется отдельно."
                         if ("gta_offset" in node.meta or "gta_semantic" in node.meta) else "Резервная копия отсутствует")
        bak.setWordWrap(True)
        layout.addWidget(bak)
        if node.meta.get("gta_note"):
            hint = QLabel(node.meta["gta_note"])
            hint.setWordWrap(True)
            layout.addWidget(hint)

        form = QFormLayout()
        form.addRow("Тип:", QLabel(type_label))
        layout.addLayout(form)

        # поле ввода по типу
        self._field = None
        if self._kind == _BOOL_RE:
            box = QComboBox()
            box.addItems(["Истина", "Ложь"])
            box.setCurrentIndex(0 if node.value else 1)
            self._field = box
        elif self._kind in (_INT_RE, _FLOAT_RE):
            line = QLineEdit(str(node.value))
            self._field = line
        elif self._kind in (_STR_RE,):
            text = QPlainTextEdit()
            text.setPlainText(node.value if isinstance(node.value, str) else repr(node.value))
            text.setMaximumHeight(220)
            self._field = text
        else:  # json / none
            text = QPlainTextEdit()
            try:
                text.setPlainText(json.dumps(node.value, ensure_ascii=False, indent=2))
            except (TypeError, ValueError):
                text.setPlainText(repr(node.value))
            text.setMaximumHeight(260)
            self._field = text
        layout.addWidget(self._field)

        self._error_label = QLabel("")
        self._error_label.setStyleSheet(f"color: {QColor('#ff6b6b').name()};")
        self._error_label.setWordWrap(True)
        layout.addWidget(self._error_label)

        buttons = QDialogButtonBox()
        reset_btn = QPushButton("Сбросить")
        apply_btn = QPushButton("Применить")
        apply_btn.setObjectName("primary")
        cancel_btn = QPushButton("Отмена")
        buttons.addButton(reset_btn, QDialogButtonBox.ResetRole)
        buttons.addButton(apply_btn, QDialogButtonBox.AcceptRole)
        buttons.addButton(cancel_btn, QDialogButtonBox.RejectRole)
        layout.addWidget(buttons)

        reset_btn.clicked.connect(self._reset)
        apply_btn.clicked.connect(self._apply)
        cancel_btn.clicked.connect(self.reject)

    def _reset(self) -> None:
        if self._kind == _BOOL_RE:
            self._field.setCurrentIndex(0 if self._initial else 1)
        elif self._kind in (_INT_RE, _FLOAT_RE):
            self._field.setText(str(self._initial))
        elif self._kind == _STR_RE:
            self._field.setPlainText(str(self._initial))
        else:
            try:
                self._field.setPlainText(json.dumps(self._initial, ensure_ascii=False, indent=2))
            except (TypeError, ValueError):
                self._field.setPlainText(repr(self._initial))
        self._error_label.setText("")

    @property
    def _raw_text(self) -> str:
        if isinstance(self._field, QPlainTextEdit):
            return self._field.toPlainText()
        if isinstance(self._field, QComboBox):
            return self._field.currentText()
        return self._field.text()

    def _apply(self) -> None:
        if self._kind == _BOOL_RE:
            raw = self._field.currentText()
        else:
            raw = self._raw_text
        value, error = validate(raw, self._kind)
        if error:
            self._error_label.setText("Ошибка: " + error)
            return
        self.result_value = value
        self.accept()

    def get_result(self) -> Any:
        return self.result_value


def open_value_edit(node, bak_path, parent=None) -> tuple[bool, Any]:
    """Открывает диалог. Возвращает (применено, новое_значение)."""
    dlg = ValueEditDialog(node, bak_path, parent)
    if dlg.exec():
        return True, dlg.get_result()
    return False, None
