"""Простой hex-вьювер с побайтовой навигацией."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractScrollArea

COLORS = {
    "offset": QColor("#6b7280"),
    "hex_lo": QColor("#b8c4d6"),
    "hex_hi": QColor("#6fa8dc"),
    "selected": QColor("#2f4471"),
    "ascii": QColor("#d8dee9"),
    "ascii_sel": QColor("#ffffff"),
    "cursor": QColor("#ffd54f"),
}


class HexView(QAbstractScrollArea):
    bytes_per_row = 16

    #: сигнал: (смещение_байта, значение_байта_или_-1, число_выделенных_байт)
    selection_changed = Signal(int, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._data: bytes = b""
        self.setFont(QFont("Consolas", 11))
        self._fm = QFontMetrics(self.font())
        self._char_w = self._fm.horizontalAdvance("0")
        self._row_h = self._fm.height() + 6

        self._offset_col_w = self._char_w * 9 + 12
        gap = self._char_w * 2
        self._cell_w = self._char_w * 2 + 6
        self._group_w = self._cell_w * 8 + gap
        self._hex_w = self._group_w * 2 + 4
        self._ascii_w = self._char_w * self.bytes_per_row + 8

        self._sel_start: int | None = None
        self._sel_end: int | None = None
        self.setMouseTracking(True)

    # ------------------------------------------------------------------ data

    def set_data(self, data: bytes) -> None:
        self._data = data or b""
        self._sel_start = self._sel_end = None
        self.verticalScrollBar().setRange(0, self._total_rows() - self._visible_rows())
        self.verticalScrollBar().setValue(0)
        self.viewport().update()
        self.selection_changed.emit(-1, -1, 0)

    def data_size(self) -> int:
        return len(self._data)

    # ------------------------------------------------------------------ layout

    def _total_rows(self) -> int:
        import math

        return max(1, math.ceil(len(self._data) / self.bytes_per_row))

    def _visible_rows(self) -> int:
        return max(1, self.viewport().height() // self._row_h)

    def _row_offset(self, row: int) -> int:
        return row * self.bytes_per_row

    # ------------------------------------------------------------------ paint

    def paintEvent(self, event) -> None:
        painter = QPainter(self.viewport())
        painter.fillRect(self.viewport().rect(), QColor("#14171e"))
        fm = self._fm
        char_w = self._char_w
        first_row = self.verticalScrollBar().value()
        rows = self._visible_rows()
        y = 0
        for r in range(rows):
            y = r * self._row_h + 4
            row_off = first_row + r
            base = self._row_offset(row_off)
            y_base = r * self._row_h + 4
            painter.setPen(COLORS["offset"])
            painter.drawText(4, y_base + fm.ascent(), f"{base:08X}")

            hex_x0 = self._offset_col_w
            for b_i in range(self.bytes_per_row):
                idx = base + b_i
                if idx >= len(self._data):
                    continue
                byte_ = self._data[idx]
                if self._is_selected(idx):
                    col = COLORS["selected"]
                    painter.fillRect(
                        int(hex_x0 + b_i * self._cell_w - 2),
                        y_base - 1,
                        int(self._cell_w + 2),
                        self._row_h,
                        col,
                    )
                    painter.setPen(COLORS["hex_hi"])
                elif idx == self._sel_end:
                    painter.fillRect(
                        int(hex_x0 + b_i * self._cell_w - 2),
                        y_base - 1,
                        int(self._cell_w + 2),
                        self._row_h,
                        COLORS["cursor"],
                    )
                    painter.setPen(QColor("#14171e"))
                else:
                    painter.setPen(COLORS["hex_lo"])
                text = f"{byte_:02X} "
                painter.drawText(int(hex_x0 + b_i * self._cell_w), y_base + fm.ascent(), text)

            # ascii
            ascii_x0 = hex_x0 + self._hex_w + 8
            painter.setPen(QColor("#39414f"))
            rect = QRect(int(ascii_x0 - 6), y_base - 1, int(self._hex_w + 14), int(self._row_h))
            painter.fillRect(rect, QColor("#181d26"))
            painter.drawRect(rect)
            for b_i in range(self.bytes_per_row):
                idx = base + b_i
                if idx >= len(self._data):
                    break
                b = self._data[idx]
                ch = chr(b) if 32 <= b < 127 else "·"
                if self._is_selected(idx):
                    painter.fillRect(
                        int(ascii_x0 + b_i * char_w - 1),
                        y_base,
                        char_w + 1,
                        self._row_h - 2,
                        COLORS["selected"],
                    )
                    painter.setPen(COLORS["ascii_sel"])
                else:
                    painter.setPen(COLORS["ascii"])
                painter.drawText(int(ascii_x0 + b_i * char_w), y_base + fm.ascent(), ch)
            _ = y

    def _is_selected(self, idx: int) -> bool:
        if self._sel_start is None or self._sel_end is None:
            return False
        lo, hi = sorted((self._sel_start, self._sel_end))
        return lo <= idx <= hi

    # ------------------------------------------------------------------ navigation

    def goto(self, offset: int) -> None:
        limit = max(1, len(self._data))
        offset = max(0, min(int(offset), limit - 1))
        self._sel_start = self._sel_end = offset
        row = offset // self.bytes_per_row
        vbar = self.verticalScrollBar()
        vbar.setValue(max(0, min(row, vbar.maximum())))
        self.viewport().update()
        byte_ = self._data[offset] if offset < len(self._data) else -1
        self.selection_changed.emit(offset, byte_, 1)

    # ------------------------------------------------------------------ mouse

    def _byte_at(self, pos: QPoint) -> int | None:
        row = self.verticalScrollBar().value() + pos.y() // self._row_h
        base = self._row_offset(row)
        x = pos.x()
        ascii_x0 = self._offset_col_w + self._hex_w + 8
        if x >= ascii_x0:
            b_i = (x - ascii_x0) // self._char_w
        else:
            b_i = (x - self._offset_col_w) // self._cell_w
        if not 0 <= b_i < self.bytes_per_row:
            return None
        idx = base + b_i
        if idx >= len(self._data):
            return None
        return idx

    def mousePressEvent(self, event) -> None:
        idx = self._byte_at(event.position().toPoint())
        if idx is not None:
            self._sel_start = self._sel_end = idx
            self.viewport().update()
            self._emit_status(idx)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton and self._sel_start is not None:
            idx = self._byte_at(event.position().toPoint())
            if idx is not None:
                self._sel_end = idx
                self.viewport().update()
                lo, hi = sorted((self._sel_start, self._sel_end))
                self._emit_status(lo, hi - lo + 1)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        cur = self._sel_end if self._sel_end is not None else 0
        step = {
            Qt.Key_Right: 1,
            Qt.Key_Left: -1,
            Qt.Key_Down: self.bytes_per_row,
            Qt.Key_Up: -self.bytes_per_row,
            Qt.Key_PageDown: self._visible_rows() * self.bytes_per_row,
            Qt.Key_PageUp: -self._visible_rows() * self.bytes_per_row,
        }.get(key)
        if step is not None:
            limit = max(1, len(self._data))
            self.goto(max(0, min(cur + step, limit - 1)))
            return
        if key == Qt.Key_Home:
            row = (cur // self.bytes_per_row) * self.bytes_per_row
            self.goto(row)
            return
        if key == Qt.Key_End:
            row = (cur // self.bytes_per_row) * self.bytes_per_row + self.bytes_per_row - 1
            limit = max(1, len(self._data))
            self.goto(max(0, min(row, limit - 1)))
            return
        super().keyPressEvent(event)

    def _emit_status(self, idx: int, count: int = 1) -> None:
        if idx >= len(self._data):
            return
        byte_ = self._data[idx]
        self.selection_changed.emit(idx, byte_, count)

    def selected_data(self) -> bytes:
        if self._sel_start is None or self._sel_end is None:
            return b""
        lo, hi = sorted((self._sel_start, self._sel_end))
        return self._data[lo : hi + 1]