"""Compact real-time job progress panel & collapsible log drawer."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.ui.workers.job_manager import JobProgressSnapshot


class JobProgressPanel(QFrame):
    """Displays real backend progress, current file, pause/cancel buttons, and live log."""

    cancel_requested = Signal()
    pause_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._is_paused = False
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "JobProgressPanel { background-color: #FFFFFF; border-top: 1px solid #CBD5E1; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(4)

        top = QHBoxLayout()
        self.lbl_title = QLabel("Sẵn sàng xử lý.")
        self.lbl_title.setStyleSheet("font-weight: 600; color: #1B3A5C;")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedWidth(220)
        self.lbl_stats = QLabel("0/0 | Thành công: 0 | Lỗi: 0")
        self.lbl_current = QLabel("")
        self.lbl_current.setStyleSheet("color: #475569;")

        self.btn_toggle_log = QPushButton("Xem log")
        self.btn_pause = QPushButton("Tạm dừng")
        self.btn_pause.setEnabled(False)
        self.btn_cancel = QPushButton("Hủy tác vụ")
        self.btn_cancel.setProperty("danger", True)
        self.btn_cancel.setEnabled(False)

        top.addWidget(self.lbl_title)
        top.addWidget(self.progress)
        top.addWidget(self.lbl_stats)
        top.addWidget(self.lbl_current, 1)
        top.addWidget(self.btn_toggle_log)
        top.addWidget(self.btn_pause)
        top.addWidget(self.btn_cancel)
        root.addLayout(top)

        self.txt_log = QPlainTextEdit()
        self.txt_log.setReadOnly(True)
        self.txt_log.setMaximumBlockCount(400)
        self.txt_log.setFixedHeight(110)
        self.txt_log.hide()
        root.addWidget(self.txt_log)

        self.btn_pause.clicked.connect(self._on_pause_clicked)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        self.btn_toggle_log.clicked.connect(self._toggle_log)

    def _on_pause_clicked(self) -> None:
        self._is_paused = not self._is_paused
        self.btn_pause.setText("Tiếp tục" if self._is_paused else "Tạm dừng")
        self.pause_toggled.emit(self._is_paused)

    def _toggle_log(self) -> None:
        vis = not self.txt_log.isVisible()
        self.txt_log.setVisible(vis)
        self.btn_toggle_log.setText("Ẩn log" if vis else "Xem log")

    def on_job_started(self, title: str) -> None:
        self._is_paused = False
        self.lbl_title.setText(title)
        self.progress.setValue(0)
        self.btn_pause.setText("Tạm dừng")
        self.btn_pause.setEnabled(True)
        self.btn_cancel.setEnabled(True)
        self.show()

    def on_progress(self, snap: JobProgressSnapshot) -> None:
        self.lbl_title.setText(snap.title)
        self.progress.setValue(snap.percent)
        self.lbl_stats.setText(
            f"{snap.completed}/{snap.total} | Thành công: {snap.succeeded} | Lỗi: {snap.failed}"
        )
        detail = snap.status_text or snap.current_file
        self.lbl_current.setText(detail)
        if not snap.finished and self._is_paused != bool(getattr(snap, "paused", False)):
            self._is_paused = bool(getattr(snap, "paused", False))
            self.btn_pause.setText("Tiếp tục" if self._is_paused else "Tạm dừng")
        if snap.finished:
            self._is_paused = False
            self.btn_pause.setText("Tạm dừng")
            self.btn_pause.setEnabled(False)
            self.btn_cancel.setEnabled(False)

    def append_log(self, line: str) -> None:
        self.txt_log.appendPlainText(line)

    def append_logs_batch(self, lines: list[str]) -> None:
        if not lines:
            return
        self.txt_log.setUpdatesEnabled(False)
        try:
            self.txt_log.appendPlainText("\n".join(lines))
        finally:
            self.txt_log.setUpdatesEnabled(True)
