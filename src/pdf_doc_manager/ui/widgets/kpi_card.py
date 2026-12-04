"""Reusable clickable KPI metric card widget."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget


class KpiCard(QFrame):
    """Compact metric card with accent stripe, numeric value, and click action."""

    clicked = Signal()

    def __init__(
        self,
        title: str,
        *,
        accent_color: str = "#1B5E9E",
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._accent = accent_color
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            f"""
            KpiCard {{
                background-color: #FFFFFF;
                border: 1px solid #D9E0E8;
                border-top: 3px solid {accent_color};
                border-radius: 6px;
            }}
            KpiCard:hover {{
                border-color: {accent_color};
                background-color: #F8FBFF;
            }}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("color: #475569; font-size: 9pt; font-weight: 600;")
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setMinimumWidth(0)
        self.lbl_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self.lbl_value = QLabel("0")
        self.lbl_value.setStyleSheet(
            f"color: {accent_color}; font-size: 18pt; font-weight: 700;"
        )

        self.lbl_subtitle = QLabel(subtitle)
        self.lbl_subtitle.setStyleSheet("color: #64748B; font-size: 8.5pt;")
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setMinimumWidth(0)
        self.lbl_subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if not subtitle:
            self.lbl_subtitle.hide()

        layout.addWidget(self.lbl_title)
        layout.addWidget(self.lbl_value)
        layout.addWidget(self.lbl_subtitle)

    def set_value(self, value: int | str, subtitle: str | None = None) -> None:
        self.lbl_value.setText(str(value))
        if subtitle is not None:
            self.lbl_subtitle.setText(subtitle)
            self.lbl_subtitle.setVisible(bool(subtitle))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)
