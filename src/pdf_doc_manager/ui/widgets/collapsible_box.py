"""Collapsible secondary section widget (collapsed by default to keep primary workspaces clean)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QLayout,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


class CollapsibleBox(QWidget):
    """Lightweight collapsible container with `▶` / `▼` header toggle button."""

    toggled = Signal(bool)  # emits True when expanded, False when collapsed

    def __init__(
        self,
        title: str,
        *,
        collapsed: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._collapsed = bool(collapsed)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.toggle_button = QToolButton()
        self.toggle_button.setObjectName("CollapsibleHeaderButton")
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(not self._collapsed)
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.toggle_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.toggle_button.setStyleSheet(
            "QToolButton#CollapsibleHeaderButton {"
            "  background-color: #F1F5F9; color: #1B3A5C; border: 1px solid #CBD5E1; "
            "  border-radius: 5px; padding: 6px 10px; font-weight: 700; text-align: left;"
            "}"
            "QToolButton#CollapsibleHeaderButton:hover { background-color: #E2E8F0; }"
        )
        outer.addWidget(self.toggle_button)

        self.content_area = QFrame()
        self.content_area.setObjectName("CollapsibleContentArea")
        self.content_area.setStyleSheet(
            "QFrame#CollapsibleContentArea {"
            "  background-color: #FFFFFF; border: 1px solid #D9E0E8; "
            "  border-top: none; border-bottom-left-radius: 5px; border-bottom-right-radius: 5px;"
            "}"
        )
        self.content_area.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._content_layout = QVBoxLayout(self.content_area)
        self._content_layout.setContentsMargins(10, 8, 10, 10)
        self._content_layout.setSpacing(8)
        outer.addWidget(self.content_area)

        self.toggle_button.toggled.connect(self._on_toggled)
        self._sync_state()

    def _sync_state(self) -> None:
        arrow = "▶" if self._collapsed else "▼"
        safe_title = self._title.replace("&&", "\x00").replace("&", "&&").replace("\x00", "&&")
        self.toggle_button.setText(f"{arrow}  {safe_title}")
        self.content_area.setVisible(not self._collapsed)

    def _on_toggled(self, expanded: bool) -> None:
        self._collapsed = not expanded
        self._sync_state()
        self.toggled.emit(expanded)

    def is_collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.toggle_button.blockSignals(True)
        self.toggle_button.setChecked(not self._collapsed)
        self.toggle_button.blockSignals(False)
        self._sync_state()

    def set_content_widget(self, widget: QWidget) -> None:
        self._content_layout.addWidget(widget)

    def set_content_layout(self, layout: QLayout) -> None:
        self._content_layout.addLayout(layout)
