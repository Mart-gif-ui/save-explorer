"""Диалог «Сигнатуры / CRC»."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)


class SignatureDialog(QDialog):
    def __init__(self, report: list[str], title: str = "Сигнатуры / CRC", parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 560)
        layout = QVBoxLayout(self)

        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n".join(report))
        layout.addWidget(text)

        buttons = QHBoxLayout()
        buttons.addStretch()
        copy = QPushButton("Скопировать")
        close = QPushButton("Закрыть")
        buttons.addWidget(copy)
        buttons.addWidget(close)
        layout.addLayout(buttons)

        copy.clicked.connect(lambda: QApplication.clipboard().setText("\n".join(report)))
        close.clicked.connect(self.accept)