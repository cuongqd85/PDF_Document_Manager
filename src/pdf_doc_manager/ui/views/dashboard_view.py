"""Dashboard screen displaying real SQLite KPIs asynchronously via QThreadPool."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.stats_service import DashboardStats, StatsService
from pdf_doc_manager.domain.models import (
    compute_job_duration_ms,
    format_scan_duration,
    format_scan_timestamp,
)
from pdf_doc_manager.ui.labels_vi import REVIEW_STATUS_LABELS

SCAN_JOB_STATUS_LABELS: dict[str, str] = {
    "RUNNING": "Đang chạy",
    "PAUSED": "Tạm dừng",
    "COMPLETED": "Hoàn tất",
    "CANCELLED": "Đã hủy",
    "FAILED": "Lỗi",
}
from pdf_doc_manager.ui.widgets.bar_chart import HorizontalBarChartWidget
from pdf_doc_manager.ui.widgets.kpi_card import KpiCard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class DashboardView(QWidget):
    """Landing Dashboard populated strictly from real SQLite statistics off the GUI thread."""

    add_folder_requested = Signal()
    scan_requested = Signal()
    open_search_requested = Signal()
    open_review_requested = Signal()
    open_catalog_requested = Signal(dict)
    open_document_requested = Signal(int)
    stats_loaded = Signal(object)

    def __init__(
        self,
        stats_service: StatsService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.stats_service = stats_service
        self._task_slot = UiTaskSlot(self)
        self._active_jobs_count = 0
        self._scope_folder_id: int | None = None
        self._scope_folder_ids: list[int] = []
        self._scope_label: str | None = None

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
        root.setSpacing(14)

        # Header + Responsive Quick actions (2 clean rows so 1280x720 never clips)
        title_row = QHBoxLayout()
        lbl_h1 = QLabel("Tổng quan hệ thống")
        lbl_h1.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        self.lbl_scope_badge = QLabel("")
        self.lbl_scope_badge.setStyleSheet(
            "background-color: #DBEAFE; color: #1E40AF; border: 1px solid #93C5FD; "
            "border-radius: 10px; padding: 2px 10px; font-weight: 600;"
        )
        self.lbl_scope_badge.setVisible(False)
        title_row.addWidget(lbl_h1)
        title_row.addWidget(self.lbl_scope_badge)
        title_row.addStretch(1)
        root.addLayout(title_row)

        top_bar = QHBoxLayout()
        top_bar.setSpacing(6)
        self.btn_add_folder = QPushButton("+ Thư mục quét")
        self.btn_scan = QPushButton("Quét && trích xuất")
        self.btn_scan.setProperty("primary", True)
        self.btn_search = QPushButton("Tìm kiếm")
        self.btn_review = QPushButton("Cần rà soát")
        self.btn_catalog = QPushButton("Danh mục")

        for b in (
            self.btn_add_folder,
            self.btn_scan,
            self.btn_search,
            self.btn_review,
            self.btn_catalog,
        ):
            top_bar.addWidget(b)
        top_bar.addStretch(1)
        root.addLayout(top_bar)

        # 9 KPI Cards
        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.card_total = KpiCard("Tổng số văn bản", accent_color="#1B5E9E")
        self.card_extracted = KpiCard("Đã trích xuất", accent_color="#0D9488")
        self.card_review = KpiCard("Cần rà soát", accent_color="#D97706")
        self.card_verified = KpiCard("Đã duyệt / Đạt chuẩn", accent_color="#15803D")
        self.card_error = KpiCard("Văn bản có lỗi", accent_color="#DC2626")
        self.card_processing = KpiCard("Đang xử lý nền", accent_color="#6366F1")
        self.card_pdf_text = KpiCard("PDF Text gốc", accent_color="#0284C7")
        self.card_pdf_scan = KpiCard("PDF Scan / OCR", accent_color="#7C3AED")
        self.card_projects = KpiCard("Dự án đang quản lý", accent_color="#334155")

        cards = [
            self.card_total,
            self.card_extracted,
            self.card_review,
            self.card_verified,
            self.card_error,
            self.card_processing,
            self.card_pdf_text,
            self.card_pdf_scan,
            self.card_projects,
        ]
        for idx, card in enumerate(cards):
            kpi_grid.addWidget(card, idx // 5, idx % 5)
        root.addLayout(kpi_grid)

        # Charts grid
        charts_grid = QGridLayout()
        charts_grid.setSpacing(12)

        grp_month = QGroupBox("Số văn bản theo tháng")
        v1 = QVBoxLayout(grp_month)
        self.chart_month = HorizontalBarChartWidget(bar_color="#1B5E9E")
        v1.addWidget(self.chart_month)

        grp_type = QGroupBox("Số văn bản theo loại")
        v2 = QVBoxLayout(grp_type)
        self.chart_type = HorizontalBarChartWidget(bar_color="#0D9488")
        v2.addWidget(self.chart_type)

        grp_review = QGroupBox("Trạng thái rà soát")
        v3 = QVBoxLayout(grp_review)
        self.chart_review = HorizontalBarChartWidget(bar_color="#D97706")
        v3.addWidget(self.chart_review)

        grp_group = QGroupBox("Theo dự án && nhóm hồ sơ")
        v4 = QVBoxLayout(grp_group)
        self.chart_group = HorizontalBarChartWidget(bar_color="#4F46E5")
        v4.addWidget(self.chart_group)

        charts_grid.addWidget(grp_month, 0, 0)
        charts_grid.addWidget(grp_type, 0, 1)
        charts_grid.addWidget(grp_review, 1, 0)
        charts_grid.addWidget(grp_group, 1, 1)
        root.addLayout(charts_grid)

        # Consolidated Multi-Folder Project Summary table
        grp_proj_sum = QGroupBox("Tổng hợp Dự án (Gộp đa thư mục Local / Google Drive)")
        vps = QVBoxLayout(grp_proj_sum)
        self.tbl_project_summary = QTableWidget(0, 6)
        self.tbl_project_summary.setHorizontalHeaderLabels(
            [
                "Dự án hợp nhất / Mã DA",
                "Số thư mục",
                "Tổng văn bản",
                "READY",
                "ONLINE_ONLY / Lỗi",
                "Các thư mục nguồn",
            ]
        )
        self.tbl_project_summary.setAlternatingRowColors(True)
        self.tbl_project_summary.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_project_summary.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_project_summary.verticalHeader().setVisible(False)
        self.tbl_project_summary.setMinimumHeight(110)
        self.tbl_project_summary.setMaximumHeight(170)
        ps_hdr = self.tbl_project_summary.horizontalHeader()
        ps_hdr.setMinimumSectionSize(64)
        ps_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        ps_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tbl_project_summary.setColumnWidth(0, 220)
        vps.addWidget(self.tbl_project_summary)
        root.addWidget(grp_proj_sum)

        # Recent scan jobs history (detailed timing + success/error stats)
        grp_scan_hist = QGroupBox("Lịch sử quét gần đây")
        vsh = QVBoxLayout(grp_scan_hist)
        self.tbl_recent_jobs = QTableWidget(0, 7)
        self.tbl_recent_jobs.setHorizontalHeaderLabels(
            [
                "Phiên #",
                "Trạng thái",
                "Thời gian quét (Bắt đầu)",
                "Thời gian cập nhật (Hoàn tất)",
                "Tổng thời gian quét",
                "Thành công / Lỗi",
                "Chi tiết tệp",
            ]
        )
        self.tbl_recent_jobs.setAlternatingRowColors(True)
        self.tbl_recent_jobs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_recent_jobs.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_recent_jobs.verticalHeader().setVisible(False)
        self.tbl_recent_jobs.setMinimumHeight(145)
        sh_hdr = self.tbl_recent_jobs.horizontalHeader()
        sh_hdr.setMinimumSectionSize(60)
        sh_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        sh_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        sh_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        sh_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        sh_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        sh_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        sh_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.tbl_recent_jobs.setColumnWidth(2, 165)
        self.tbl_recent_jobs.setColumnWidth(3, 185)
        self.tbl_recent_jobs.setColumnWidth(4, 175)
        vsh.addWidget(self.tbl_recent_jobs)
        root.addWidget(grp_scan_hist)

        # Recent documents
        grp_recent = QGroupBox("Văn bản cập nhật gần đây (double-click để mở chi tiết)")
        vr = QVBoxLayout(grp_recent)
        self.list_recent = QListWidget()
        self.list_recent.setMinimumHeight(130)
        vr.addWidget(self.list_recent)
        root.addWidget(grp_recent)

        # Connect quick actions
        self.btn_add_folder.clicked.connect(self.add_folder_requested.emit)
        self.btn_scan.clicked.connect(self.scan_requested.emit)
        self.btn_search.clicked.connect(self.open_search_requested.emit)
        self.btn_review.clicked.connect(self.open_review_requested.emit)
        self.btn_catalog.clicked.connect(lambda: self.open_catalog_requested.emit({}))

        self.card_total.clicked.connect(lambda: self.open_catalog_requested.emit({}))
        self.card_review.clicked.connect(self.open_review_requested.emit)
        self.card_error.clicked.connect(
            lambda: self.open_catalog_requested.emit({"review_status": "ERROR"})
        )
        self.card_pdf_text.clicked.connect(
            lambda: self.open_catalog_requested.emit({"pdf_type": "TEXT"})
        )
        self.card_pdf_scan.clicked.connect(
            lambda: self.open_catalog_requested.emit({"pdf_type": "SCANNED"})
        )

        self.chart_type.item_clicked.connect(
            lambda val: self.open_catalog_requested.emit(
                {} if val == "Chưa phân loại" else {"doc_type": val}
            )
        )
        self.list_recent.itemDoubleClicked.connect(self._on_recent_activated)

    def is_loading(self) -> bool:
        return self._task_slot.is_loading()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()

    def set_active_jobs_count(self, count: int) -> None:
        self._active_jobs_count = max(0, count)
        self.card_processing.set_value(self._active_jobs_count)

    def apply_stats(self, s: DashboardStats) -> None:
        with suspend_widget_updates(
            self.container, self.tbl_project_summary, self.tbl_recent_jobs, self.list_recent
        ):
            self.card_total.set_value(s.total_docs, f"{s.total_folders} thư mục")
            self.card_extracted.set_value(s.extracted_docs, f"Chưa XL: {s.unprocessed_count}")
            self.card_review.set_value(s.needs_review_count)
            self.card_verified.set_value(s.verified_count)
            self.card_error.set_value(s.error_count)
            self.card_processing.set_value(self._active_jobs_count)
            self.card_pdf_text.set_value(s.pdf_text_docs)
            self.card_pdf_scan.set_value(
                s.pdf_scanned_docs + s.pdf_hybrid_docs, f"Đã OCR: {s.ocr_done_docs}"
            )
            self.card_projects.set_value(s.total_projects)

            self.chart_month.set_data(s.by_month, max_items=12)
            self.chart_type.set_data(s.by_doc_type, max_items=8)
            rev_items = [
                (REVIEW_STATUS_LABELS.get(k, k), v)
                for k, v in s.by_review_status.items()
                if v > 0
            ]
            self.chart_review.set_data(rev_items, max_items=8)

            combined_pg = s.by_project[:4] + [
                (f"[Nhóm] {g}", c) for g, c in s.by_document_group[:4]
            ]
            self.chart_group.set_data(combined_pg, max_items=8)

            # Populate Consolidated Project Summary table
            proj_rows = list(getattr(s, "consolidated_projects", []) or [])[:MAX_UI_BATCH_ROWS]
            self.tbl_project_summary.setRowCount(len(proj_rows))
            for r, psum in enumerate(proj_rows):
                paths_str = " | ".join(psum.folder_paths)
                vals = [
                    psum.effective_project_label,
                    f"{psum.folder_count} thư mục",
                    str(psum.total_files),
                    str(psum.ready_files),
                    f"{psum.online_only_files} / {psum.error_files}",
                    paths_str,
                ]
                for c, val in enumerate(vals):
                    cell = QTableWidgetItem(val)
                    cell.setToolTip(val)
                    self.tbl_project_summary.setItem(r, c, cell)

            recent_jobs = s.recent_jobs[:MAX_UI_BATCH_ROWS]
            self.tbl_recent_jobs.setRowCount(len(recent_jobs))
            for r, job in enumerate(recent_jobs):
                st_code = job.status.value if hasattr(job.status, "value") else str(job.status)
                st_label = SCAN_JOB_STATUS_LABELS.get(st_code, st_code)
                started_str = format_scan_timestamp(job.started_at)
                finished_str = format_scan_timestamp(
                    job.finished_at,
                    fallback="Đang chạy..." if st_code == "RUNNING" else "—",
                )
                dur_ms = compute_job_duration_ms(job)
                denom_files = job.processed_files or job.total_files
                dur_str = format_scan_duration(
                    dur_ms,
                    file_count=denom_files,
                    running_label="Đang chạy..." if st_code == "RUNNING" else "—",
                )
                ok_cnt = max(0, int(job.processed_files) - int(job.error_files))
                ok_err_str = f"{ok_cnt} thành công / {job.error_files} lỗi"
                detail_str = (
                    f"Tổng: {job.total_files} | Mới: {job.new_files} | "
                    f"Cập nhật: {job.updated_files} | Bỏ qua: {job.skipped_files}"
                )
                vals = [
                    f"#{job.id}" if job.id is not None else "—",
                    st_label,
                    started_str,
                    finished_str,
                    dur_str,
                    ok_err_str,
                    detail_str,
                ]
                for c, val in enumerate(vals):
                    cell = QTableWidgetItem(val)
                    cell.setToolTip(val)
                    self.tbl_recent_jobs.setItem(r, c, cell)

            self.list_recent.clear()
            for doc in s.recent_documents[:MAX_UI_BATCH_ROWS]:
                label = (
                    f"{doc.doc_number or '(Chưa có số)'} | {doc.issue_date or '—'} | "
                    f"{doc.doc_type or '—'} — {doc.summary or doc.file_name}"
                )
                item = QListWidgetItem(label)
                if doc.id is not None:
                    item.setData(Qt.ItemDataRole.UserRole, doc.id)
                self.list_recent.addItem(item)

    def set_scope_folder_ids(
        self,
        folder_ids: list[int] | tuple[int, ...] | None,
        project_label: str | None = None,
    ) -> None:
        """Dynamically filter Dashboard KPIs, charts & recent docs to a consolidated Unified Project."""
        clean = [int(fid) for fid in dict.fromkeys(folder_ids or []) if fid is not None]
        self._scope_folder_ids = clean
        self._scope_folder_id = clean[0] if len(clean) == 1 else None
        self._scope_label = project_label
        if clean and project_label:
            self.lbl_scope_badge.setText(f"Phạm vi: {project_label}")
            self.lbl_scope_badge.setVisible(True)
        else:
            self.lbl_scope_badge.setVisible(False)

    def set_scope_folder_id(
        self,
        folder_id: int | None,
        project_label: str | None = None,
    ) -> None:
        """Dynamically filter Dashboard KPIs, charts & recent docs to a specific project folder (no rescan)."""
        self.set_scope_folder_ids(
            [int(folder_id)] if folder_id is not None else None,
            project_label=project_label,
        )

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

    def _on_recent_activated(self, item: QListWidgetItem) -> None:
        doc_id = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(doc_id, int):
            self.open_document_requested.emit(doc_id)
