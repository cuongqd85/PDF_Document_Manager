"""WheelGuardEventFilter preventing accidental mouse-wheel changes on unfocused form controls."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QScrollArea,
    QSlider,
    QSpinBox,
    QWidget,
)

WHEEL_GUARDED_TYPES = (QComboBox, QSpinBox, QDoubleSpinBox, QSlider)


def _find_ancestor_scroll_area(widget: QWidget | None) -> QScrollArea | None:
    cur = widget.parentWidget() if widget is not None else None
    while cur is not None:
        if isinstance(cur, QScrollArea):
            return cur
        cur = cur.parentWidget()
    return None


class WheelGuardEventFilter(QObject):
    """Blocks QWheelEvent on unfocused ComboBox/SpinBox/DoubleSpinBox/Slider and forwards scrolling to parent QScrollArea."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._forwarding = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel and isinstance(watched, WHEEL_GUARDED_TYPES):
            if not watched.hasFocus():
                if isinstance(event, QWheelEvent) and not self._forwarding:
                    scroll_area = _find_ancestor_scroll_area(watched)
                    if scroll_area is not None:
                        self._forwarding = True
                        try:
                            forwarded = QWheelEvent(
                                event.position(),
                                event.globalPosition(),
                                event.pixelDelta(),
                                event.angleDelta(),
                                event.buttons(),
                                event.modifiers(),
                                event.phase(),
                                event.inverted(),
                                event.source(),
                            )
                            QApplication.sendEvent(scroll_area.viewport(), forwarded)
                        finally:
                            self._forwarding = False
                event.ignore()
                return True
        return super().eventFilter(watched, event)


def install_wheel_guard(root_widget: QWidget) -> WheelGuardEventFilter:
    """Install a shared WheelGuardEventFilter on every guarded input control under `root_widget`."""
    existing = getattr(root_widget, "_wheel_guard_filter", None)
    guard = existing if isinstance(existing, WheelGuardEventFilter) else WheelGuardEventFilter(root_widget)
    root_widget._wheel_guard_filter = guard  # type: ignore[attr-defined]

    targets: list[QWidget] = []
    if isinstance(root_widget, WHEEL_GUARDED_TYPES):
        targets.append(root_widget)
    for cls in WHEEL_GUARDED_TYPES:
        targets.extend(root_widget.findChildren(cls))

    for ctrl in targets:
        if ctrl.focusPolicy() == Qt.FocusPolicy.WheelFocus:
            ctrl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        elif ctrl.focusPolicy() != Qt.FocusPolicy.NoFocus:
            ctrl.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        if not bool(ctrl.property("_wheel_guard_installed")):
            ctrl.installEventFilter(guard)
            ctrl.setProperty("_wheel_guard_installed", True)
    return guard
