"""Просмотр «до/после»: собственный простой diff двух текстов."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.utils import diff_lines

COLORS = {
    " ": QColor("#d8dee9"),
    "+": QColor("#7fdda0"),
    "-": QColor("#ff8a8a"),
}


def build_numbered_html(lines) -> str:
    html = ["<html><body style='font-family:Consolas,monospace;'>"]
    for text, kind in lines:
        color = COLORS[kind].name()
        prefix = " " if kind == " " else kind
        esc = (
            text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        html.append(f"<div style='color:{color};white-space:pre;'>{prefix} {esc}</div>")
    html.append("</body></html>")
    return "".join(html)


class DiffDialog(QDialog):
    def __init__(self, before_text: str, after_text: str, title: str = "Просмотр до/после", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1000, 640)

        layout = QVBoxLayout(self)

        needle = QLabel(
            "<b>До</b> — исходное значение из файла, <b>После</b> — текущее значение "
            "(возможно, изменённое)."
        )
        layout.addWidget(needle)

        before_lines = before_text.splitlines() or [""]
        after_lines = after_text.splitlines() or [""]
        ops = diff_lines(before_lines, after_lines)
        self._ops = ops

        # левая панель: только " " (без изменений) и "-" (удалённые); добавленные — пустыми
        before_items = [
            (t if k != "+" else "\u00a0", k if k != "+" else " ") for t, k in ops
        ]
        # правая панель: только " " и "+" (добавленные); удалённые — пустыми
        after_items = [
            (t if k != "-" else "\u00a0", k if k != "-" else " ") for t, k in ops
        ]

        splitter = QSplitter()
        layout.addWidget(splitter)

        self.before_view = QTextEdit()
        self.before_view.setReadOnly(True)
        self.before_view.setFont(QFont("Consolas", 10))
        self.before_view.setHtml(build_numbered_html(before_items))
        left = _Panel("До", self.before_view)
        splitter.addWidget(left)

        self.after_view = QTextEdit()
        self.after_view.setReadOnly(True)
        self.after_view.setFont(QFont("Consolas", 10))
        self.after_view.setHtml(build_numbered_html(after_items))
        right = _Panel("После", self.after_view)
        splitter.addWidget(right)

        # сводная статистика
        added = sum(1 for _, k in ops if k == "+")
        removed = sum(1 for _, k in ops if k == "-")
        stats = QLabel(
            f"Изменено строк: {added + removed}  "
            f"(<span style='color:{COLORS['+'].name()}'>+{added}</span> / "
            f"<span style='color:{COLORS['-'].name()}'>-{removed}</span>)"
        )
        layout.addWidget(stats)

        button_row = QHBoxLayout()
        button_row.addStretch()
        btn_copy = QPushButton("Скопировать diff")
        btn_close = QPushButton("Закрыть")
        button_row.addWidget(btn_copy)
        button_row.addWidget(btn_close)
        layout.addLayout(button_row)

        btn_close.clicked.connect(self.accept)
        btn_copy.clicked.connect(self._copy)

    def _copy(self) -> None:
        lines = []
        for text, kind in self._ops:
            prefix = " " if kind == " " else kind
            lines.append(f"{prefix} {text}")
        QApplication.clipboard().setText("\n".join(lines))


class _Panel(QWidget):
    def __init__(self, title: str, view: QTextEdit):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(title))
        layout.addWidget(view)