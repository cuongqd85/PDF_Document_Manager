"""Lightweight native QPainter horizontal bar chart widget supporting Vietnamese text."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget


class HorizontalBarChartWidget(QWidget):
    """Crisp offline bar chart widget with clickable category bars."""

    item_clicked = Signal(str)

    def __init__(
        self,
        *,
        bar_color: str = "#1B5E9E",
        empty_text: str = "Chưa có dữ liệu thống kê.",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._items: list[tuple[str, int]] = []
        self._bar_color = QColor(bar_color)
        self._empty_text = empty_text
        self._hit_rects: list[tuple[QRectF, str]] = []
        self.setMinimumHeight(180)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_data(self, items: list[tuple[str, int]], *, max_items: int = 10) -> None:
        self._items = list(items[:max_items])
        min_h = max(160, 28 * max(1, len(self._items)) + 20)
        self.setMinimumHeight(min_h)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        painter.fillRect(rect, QColor("#FFFFFF"))
        self._hit_rects.clear()

        if not self._items:
            painter.setPen(QColor("#64748B"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._empty_text)
            return

        max_val = max((v for _, v in self._items), default=1) or 1
        left_label_w = min(210, max(120, int(rect.width() * 0.36)))
        right_val_w = 54
        bar_area_w = max(40, rect.width() - left_label_w - right_val_w - 24)

        row_h = max(24, int((rect.height() - 16) / len(self._items)))
        font = QFont("Segoe UI", 9)
        painter.setFont(font)

        for idx, (label, val) in enumerate(self._items):
            y = 8 + idx * row_h
            row_rect = QRectF(8, y, rect.width() - 16, row_h)
            self._hit_rects.append((row_rect, label))

            # Category label
            lbl_rect = QRectF(8, y, left_label_w - 8, row_h)
            painter.setPen(QColor("#1E293B"))
            elided = painter.fontMetrics().elidedText(
                label, Qt.TextElideMode.ElideRight, int(lbl_rect.width())
            )
            painter.drawText(
                lbl_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                elided,
            )

            # Background track
            bar_y = y + (row_h - 14) / 2
            track_rect = QRectF(left_label_w, bar_y, bar_area_w, 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#EEF2F6"))
            painter.drawRoundedRect(track_rect, 3, 3)

            # Value bar
            fill_w = max(4.0 if val > 0 else 0.0, (val / max_val) * bar_area_w)
            fill_rect = QRectF(left_label_w, bar_y, fill_w, 14)
            painter.setBrush(self._bar_color)
            painter.drawRoundedRect(fill_rect, 3, 3)

            # Numeric label
            val_rect = QRectF(left_label_w + bar_area_w + 8, y, right_val_w - 8, row_h)
            painter.setPen(QColor("#334155"))
            painter.drawText(
                val_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                str(val),
            )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for rect, label in self._hit_rects:
                if rect.contains(pos):
                    self.item_clicked.emit(label)
                    break
        super().mouseReleaseEvent(event)
