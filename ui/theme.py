"""Тёмная тема приложения."""
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

QSS = """
* {
    font-family: "Segoe UI", "Segoe UI Emoji", sans-serif;
    font-size: 13px;
    color: #d8dee9;
}
QMainWindow, QDialog, QWidget {
    background-color: #1e222b;
}
QTreeView, QTableView, QTextEdit, QPlainTextEdit, QListWidget {
    background-color: #14171e;
    alternate-background-color: #1b2028;
    border: 1px solid #2e3542;
    border-radius: 4px;
    selection-background-color: #2f4471;
    selection-color: #ffffff;
}
QTreeView::item, QTableView::item {
    padding: 2px;
}
QTreeView::item:hover, QTableView::item:hover {
    background-color: #272d3a;
}
QTabWidget::pane {
    border: 1px solid #2e3542;
    background-color: #1e222b;
}
QTabBar::tab {
    background: #262c38;
    padding: 6px 14px;
    border: 1px solid #2e3542;
    border-bottom: none;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #2f4471;
    color: #ffffff;
}
QTabBar::tab:hover:!selected {
    background: #2b3340;
}
QPushButton {
    background-color: #2c3442;
    border: 1px solid #39414f;
    border-radius: 4px;
    padding: 5px 12px;
}
QPushButton:hover { background-color: #354052; }
QPushButton:pressed { background-color: #232a36; }
QPushButton:disabled { color: #6b7280; background-color: #22262e; }
QPushButton#primary {
    background-color: #2f6f4f;
    border: 1px solid #3a855f;
    font-weight: 600;
}
QPushButton#danger {
    background-color: #8a3a3a;
    border: 1px solid #a04a4a;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background-color: #14171e;
    border: 1px solid #39414f;
    border-radius: 4px;
    padding: 4px 6px;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1px solid #5c81c9;
}
QComboBox QAbstractItemView {
    background-color: #14171e;
    selection-background-color: #2f4471;
}
QHeaderView::section {
    background-color: #242a36;
    border: 1px solid #2e3542;
    padding: 4px 8px;
}
QToolBar {
    background-color: #242a36;
    border-bottom: 1px solid #2e3542;
    spacing: 4px;
    padding: 4px;
}
QToolButton {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 4px;
    padding: 4px 8px;
}
QToolButton:hover { background-color: #303949; border-color: #39414f; }
QToolButton:pressed { background-color: #232a36; }
QStatusBar {
    background-color: #242a36;
    color: #aab3c4;
    border-top: 1px solid #2e3542;
}
QScrollBar:vertical { background: #20242e; width: 12px; }
QScrollBar::handle:vertical { background: #39414f; border-radius: 5px; min-height: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { background: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QScrollBar:horizontal { background: #20242e; height: 12px; }
QScrollBar::handle:horizontal { background: #39414f; border-radius: 5px; min-width: 24px; }
QSplitter::handle { background: #2e3542; }
QLabel { color: #d8dee9; }
QLabel#dim { color: #8b94a5; }
QGroupBox {
    border: 1px solid #2e3542;
    border-radius: 4px;
    margin-top: 10px;
    padding-top: 6px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    padding: 0 6px;
    color: #aab3c4;
}
QToolTip {
    background-color: #14171e;
    color: #d8dee9;
    border: 1px solid #39414f;
}
QDockWidget::title {
    background-color: #242a36;
}
"""


def apply_dark_theme(app: QApplication) -> None:
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor("#1e222b"))
    palette.setColor(QPalette.WindowText, QColor("#d8dee9"))
    palette.setColor(QPalette.Base, QColor("#14171e"))
    palette.setColor(QPalette.AlternateBase, QColor("#1b2028"))
    palette.setColor(QPalette.ToolTipBase, QColor("#14171e"))
    palette.setColor(QPalette.ToolTipText, QColor("#d8dee9"))
    palette.setColor(QPalette.Text, QColor("#d8dee9"))
    palette.setColor(QPalette.Button, QColor("#2c3442"))
    palette.setColor(QPalette.ButtonText, QColor("#d8dee9"))
    palette.setColor(QPalette.BrightText, QColor("#ff6b6b"))
    palette.setColor(QPalette.Highlight, QColor("#2f4471"))
    palette.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    palette.setColor(QPalette.Link, QColor("#5c81c9"))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor("#6b7280"))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#6b7280"))
    app.setPalette(palette)
    app.setStyleSheet(QSS)