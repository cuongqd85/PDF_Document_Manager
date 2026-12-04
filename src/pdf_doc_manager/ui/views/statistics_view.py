"""Statistics screen powered exclusively by non-blocking QThreadPool SQLite aggregations."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.stats_service import DashboardStats, StatsService
from pdf_doc_manager.ui.labels_vi import REVIEW_STATUS_LABELS
from pdf_doc_manager.ui.widgets.bar_chart import HorizontalBarChartWidget
from pdf_doc_manager.ui.widgets.kpi_card import KpiCard
from pdf_doc_manager.ui.workers.async_runner import UiTaskSlot, suspend_widget_updates


class StatisticsView(QWidget):
    """Multi-dimensional SQLite analytics with click-through to filtered Document Catalog."""

    drill_down_requested = Signal(dict)
    stats_loaded = Signal(object)

    def __init__(
        self,
        stats_service: StatsService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.stats_service = stats_service
        self._task_slot = UiTaskSlot(self)
        self._scope_folder_id: int | None = None
        self._scope_folder_ids: list[int] = []

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        self.scroll_area = scroll

        self.container = QWidget()
        self.container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.container.setMinimumWidth(0)
        scroll.setWidget(self.container)
        self.content_widget = self.container
        root = QVBoxLayout(self.container)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(12)

        hdr = QHBoxLayout()
        lbl = QLabel("Thống kê hồ sơ văn bản")
        lbl.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        self.btn_refresh = QPushButton("Làm mới số liệu")
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # Summary KPI row
        kpi_row = QHBoxLayout()
        self.k_total = KpiCard("Tổng số văn bản", accent_color="#1B5E9E")
        self.k_pdf_text = KpiCard("PDF_TEXT", accent_color="#0284C7")
        self.k_ocr_done = KpiCard("Đã chạy OCR", accent_color="#7C3AED")
        self.k_pdf_scan = KpiCard("PDF Scan / Hỗn hợp", accent_color="#6D28D9")
        self.k_errors = KpiCard("Lỗi xử lý", accent_color="#DC2626")
        self.k_unproc = KpiCard("Chưa trích xuất", accent_color="#D97706")
        for k in (
            self.k_total,
            self.k_pdf_text,
            self.k_ocr_done,
            self.k_pdf_scan,
            self.k_errors,
            self.k_unproc,
        ):
            kpi_row.addWidget(k)
        root.addLayout(kpi_row)

        grid = QGridLayout()
        grid.setSpacing(12)

        def _make_group(title: str, color: str) -> tuple[QGroupBox, HorizontalBarChartWidget]:
            gb = QGroupBox(title)
            lay = QVBoxLayout(gb)
            ch = HorizontalBarChartWidget(bar_color=color)
            lay.addWidget(ch)
            return gb, ch

        gb_proj, self.c_project = _make_group("Theo dự án", "#1B5E9E")
        gb_type, self.c_doc_type = _make_group("Theo loại văn bản", "#0D9488")
        gb_issuer, self.c_issuer = _make_group("Theo cơ quan ban hành (Top 15)", "#2563EB")
        gb_group, self.c_group = _make_group("Theo nhóm hồ sơ dự án", "#4F46E5")
        gb_year, self.c_year = _make_group("Theo năm ban hành", "#059669")
        gb_month, self.c_month = _make_group("Theo tháng (12 tháng gần nhất)", "#0284C7")
        gb_rev, self.c_review = _make_group("Theo trạng thái rà soát", "#D97706")

        grid.addWidget(gb_proj, 0, 0)
        grid.addWidget(gb_type, 0, 1)
        grid.addWidget(gb_issuer, 1, 0)
        grid.addWidget(gb_group, 1, 1)
        grid.addWidget(gb_year, 2, 0)
        grid.addWidget(gb_month, 2, 1)
        grid.addWidget(gb_rev, 3, 0, 1, 2)
        root.addLayout(grid)

        self.btn_refresh.clicked.connect(self.refresh)
        self.k_total.clicked.connect(lambda: self.drill_down_requested.emit({}))
        self.k_pdf_text.clicked.connect(lambda: self.drill_down_requested.emit({"pdf_type": "TEXT"}))
        self.k_ocr_done.clicked.connect(
            lambda: self.drill_down_requested.emit({"ocr_state": "OCR_DONE"})
        )
        self.k_pdf_scan.clicked.connect(
            lambda: self.drill_down_requested.emit({"pdf_type": "SCANNED"})
        )
        self.k_errors.clicked.connect(
            lambda: self.drill_down_requested.emit({"review_status": "ERROR"})
        )
        self.c_doc_type.item_clicked.connect(
            lambda v: self.drill_down_requested.emit(
                {} if v == "Chưa phân loại" else {"doc_type": v}
            )
        )
        self.c_group.item_clicked.connect(
            lambda v: self.drill_down_requested.emit(
                {} if v == "Chưa phân nhóm" else {"document_group": v}
            )
        )
        self.c_issuer.item_clicked.connect(
            lambda v: self.drill_down_requested.emit(
                {} if v == "Chưa xác định" else {"issuer_name": v}
            )
        )

    def is_loading(self) -> bool:
        return self._task_slot.is_loading()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()

    def apply_stats(self, s: DashboardStats) -> None:
        with suspend_widget_updates(self.container):
            self.k_total.set_value(s.total_docs)
            self.k_pdf_text.set_value(s.pdf_text_docs)
            self.k_ocr_done.set_value(s.ocr_done_docs)
            self.k_pdf_scan.set_value(s.pdf_scanned_docs + s.pdf_hybrid_docs)
            self.k_errors.set_value(s.error_count)
            self.k_unproc.set_value(s.unprocessed_count)

            self.c_project.set_data(s.by_project, max_items=12)
            self.c_doc_type.set_data(s.by_doc_type, max_items=12)
            self.c_issuer.set_data(s.by_issuer, max_items=15)
            self.c_group.set_data(s.by_document_group, max_items=15)
            self.c_year.set_data(s.by_year, max_items=10)
            self.c_month.set_data(s.by_month, max_items=12)
            rev_items = [
                (REVIEW_STATUS_LABELS.get(k, k), v)
                for k, v in s.by_review_status.items()
                if v > 0
            ]
            self.c_review.set_data(rev_items, max_items=10)

    def set_scope_folder_ids(self, folder_ids: list[int] | tuple[int, ...] | None) -> None:
        clean = [int(fid) for fid in dict.fromkeys(folder_ids or []) if fid is not None]
        self._scope_folder_ids = clean
        self._scope_folder_id = clean[0] if len(clean) == 1 else None

    def set_scope_folder_id(self, folder_id: int | None) -> None:
        self.set_scope_folder_ids([int(folder_id)] if folder_id is not None else None)

    def refresh(self) -> None:
        scope_fid = self._scope_folder_id
        scope_fids = list(self._scope_folder_ids)

        def _work() -> DashboardStats:
            return self.stats_service.get_dashboard_stats(
                folder_id=scope_fid if not scope_fids else None,
                folder_ids=scope_fids or None,
            )

        def _on_done(s: DashboardStats) -> None:
            self.apply_stats(s)
            self.stats_loaded.emit(s)

        self._task_slot.submit(_work, _on_done)
