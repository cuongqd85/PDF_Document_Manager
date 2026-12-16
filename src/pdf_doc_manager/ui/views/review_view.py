"""3-pane 'Review & Liên kết VB' split-view screen:
(Left) Filterable document list with reply status badges (Đã trả lời / Chờ xử lý / Quá hạn),
(Center) High-res PDF viewer + editable metadata & executive summary card,
(Right) Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời) with 1-click document jumping.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QApplication,
)

from pdf_doc_manager.application.document_service import (
    DocumentDetailBundle,
    DocumentFilter,
    DocumentService,
)
from pdf_doc_manager.application.file_renamer import (
    is_contract_or_minutes_doc,
    is_technical_dossier_doc,
)
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.summary_service import format_list_for_display
from pdf_doc_manager.constants import (
    DOC_DIRECTIONS,
    REPLY_STATUS_NO_ACTION,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_PENDING,
    REPLY_STATUS_REPLIED,
    REPLY_STATUSES,
    URGENCY_LEVELS,
)
from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, FieldTrace, Project
from pdf_doc_manager.infrastructure.extraction.date_parser import (
    format_date_ddmmyyyy,
    parse_user_date_input,
)
from pdf_doc_manager.infrastructure.extraction.reference_linker import (
    RELATION_LABELS_VI,
    ReferenceChainSummary,
    ReferenceLinker,
    format_decree30_citation_clauses,
)
from pdf_doc_manager.ui.external_ai_transfer import (
    build_ai_prompt_context,
    copy_file_paths_to_clipboard,
    copy_files_to_clipboard,
    open_external_ai_with_files,
)
from pdf_doc_manager.ui.labels_vi import (
    DOSSIER_GROUPS_VI,
    FIELD_LABELS_VI,
    TEXT_SOURCE_LABELS,
    WARNING_LABELS_VI,
    label_review_status,
    label_warning,
)
from pdf_doc_manager.ui.widgets.pdf_viewer import LruPdfPageImageCache, PdfViewerWidget
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)

REPLY_BADGE_COLORS: dict[str, tuple[str, str]] = {
    REPLY_STATUS_REPLIED: ("#DCFCE7", "#166534"),
    REPLY_STATUS_PENDING: ("#FEF3C7", "#92400E"),
    REPLY_STATUS_OVERDUE: ("#FEE2E2", "#991B1B"),
    REPLY_STATUS_NO_ACTION: ("#F1F5F9", "#475569"),
}


class ReviewView(QWidget):
    """3-pane Review & Reference Chain workbench:
    Left: Document queue with Reply Status badges | Center: PDF + Metadata & Summary | Right: Reference Chain.
    """

    MAX_QUEUE_BATCH = MAX_UI_BATCH_ROWS

    review_updated = Signal()
    extract_requested = Signal(int)
    ai_extract_requested = Signal(list)
    high_dpi_ai_extract_requested = Signal(list)
    adhoc_rename_requested = Signal(list)
    summarize_requested = Signal(list)
    status_message = Signal(str)
    data_loaded = Signal()

    def __init__(
        self,
        doc_service: DocumentService,
        review_service: ReviewService,
        projects_provider: object,  # callable returning list[Project]
        parent: QWidget | None = None,
        *,
        page_cache: LruPdfPageImageCache | None = None,
        reference_linker: ReferenceLinker | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.review_service = review_service
        self.projects_provider = projects_provider
        self.reference_linker = reference_linker or ReferenceLinker(doc_service.db)
        self._queue_slot = UiTaskSlot(self)
        self._detail_slot = UiTaskSlot(self)
        self._scope_folder_id: int | None = None
        self._scope_folder_ids: list[int] = []
        self._page = 1
        self._page_size = self.MAX_QUEUE_BATCH
        self._total = 0
        self._queue: list[DocumentRecord] = []
        self._checked_doc_ids: set[int] = set()
        self._contract_minutes_ids: list[int] = []
        self._pinned_review_doc_id: int | None = None
        self._pinned_review_from_scan: bool = False
        self._cached_projects: list[Project] = []
        self._current_doc: DocumentRecord | None = None
        self._current_chain: ReferenceChainSummary | None = None
        self._field_editors: dict[str, QWidget] = {}
        self._field_boxes: dict[str, QFrame] = {}
        self._lock_buttons: dict[str, QPushButton] = {}
        self._raw_labels: dict[str, QLabel] = {}
        self._page_buttons: dict[str, QPushButton] = {}
        self._field_traces: dict[str, FieldTrace] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        lbl = QLabel("Review & Liên kết Văn bản (Hỏi – Trả lời & Căn cứ)")
        lbl.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        self.btn_send_to_ai = QPushButton("🤖 Copy / Gửi AI")
        self.btn_send_to_ai.setToolTip(
            "Copy file PDF hiện tại (hoặc các hồ sơ đã tích [✓]) vào Clipboard để Ctrl+V thẳng vào Gemini / ChatGPT / NotebookLM, hoặc mở tại nguồn"
        )
        self.send_ai_menu = QMenu(self.btn_send_to_ai)
        self.act_ai_copy_file = self.send_ai_menu.addAction(
            "📋 Copy file PDF (Ctrl+V vào Gemini / ChatGPT / Zalo)"
        )
        self.send_ai_menu.addSeparator()
        self.act_ai_open_gemini = self.send_ai_menu.addAction(
            "✨ Copy file + Mở Gemini (gemini.google.com)"
        )
        self.act_ai_open_chatgpt = self.send_ai_menu.addAction(
            "💬 Copy file + Mở ChatGPT (chatgpt.com)"
        )
        self.act_ai_open_notebooklm = self.send_ai_menu.addAction(
            "📓 Copy file + Mở NotebookLM"
        )
        self.act_ai_open_claude = self.send_ai_menu.addAction(
            "🧠 Copy file + Mở Claude (claude.ai)"
        )
        self.send_ai_menu.addSeparator()
        self.act_ai_copy_prompt = self.send_ai_menu.addAction(
            "📝 Copy thông tin & nội dung VB (Prompt hỏi AI)"
        )
        self.act_ai_copy_path = self.send_ai_menu.addAction(
            "🔗 Copy đường dẫn file gốc"
        )
        self.act_ai_open_source = self.send_ai_menu.addAction(
            "📂 Mở tại nguồn (Windows Explorer)"
        )
        self.btn_send_to_ai.setMenu(self.send_ai_menu)

        self.btn_relink_all = QPushButton("🔗 Quét && Liên kết chuỗi VB")
        self.btn_relink_all.setToolTip(
            "Trích xuất lại toàn bộ số văn bản viện dẫn (Căn cứ / Phúc đáp / Kèm theo) và tự đánh dấu Đã trả lời"
        )
        self.btn_refresh = QPushButton("Làm mới danh sách")
        hdr.addWidget(self.btn_send_to_ai)
        hdr.addWidget(self.btn_relink_all)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        # ------------------------------------------------------------------
        # LEFT PANE: Filterable document list with Reply Status badges
        # ------------------------------------------------------------------
        left_w = QWidget()
        left_l = QVBoxLayout(left_w)
        left_l.setContentsMargins(0, 0, 0, 0)
        left_l.setSpacing(6)

        self.txt_queue_search = QLineEdit()
        self.txt_queue_search.setPlaceholderText("Lọc nhanh số VB, trích yếu...")

        self.cmb_status_filter = QComboBox()
        self.cmb_status_filter.addItem("Tất cả cần rà soát", None)
        self.cmb_status_filter.addItem("Tất cả văn bản (Toàn CSDL)", "__ALL__")
        self.cmb_status_filter.addItem("Bắt buộc kiểm tra (REVIEW_REQUIRED)", "REVIEW_REQUIRED")
        self.cmb_status_filter.addItem("Cần rà soát (NEEDS_REVIEW)", "NEEDS_REVIEW")
        self.cmb_status_filter.addItem("Lỗi xử lý (ERROR)", "ERROR")

        self.cmb_reply_filter = QComboBox()
        self.cmb_reply_filter.addItem("Tất cả trạng thái trả lời", None)
        for rs in REPLY_STATUSES:
            self.cmb_reply_filter.addItem(f"Trạng thái: {rs}", rs)

        self.cmb_warning_filter = QComboBox()
        self.cmb_warning_filter.addItem("Tất cả cảnh báo", None)
        for code, wlabel in WARNING_LABELS_VI.items():
            self.cmb_warning_filter.addItem(wlabel, code)
        for c in (self.cmb_status_filter, self.cmb_reply_filter, self.cmb_warning_filter):
            c.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            c.setMinimumContentsLength(12)
            c.setMinimumWidth(0)

        self.lbl_queue_count = QLabel("0 hồ sơ cần rà soát")
        self.lbl_queue_count.setStyleSheet("font-weight: 600; color: #B06000;")
        self.btn_queue_quick_select = QPushButton("Chọn [✓]")
        self.btn_queue_quick_select.setStyleSheet("QPushButton { padding: 2px 8px; font-size: 8.5pt; }")
        self.btn_queue_quick_select.setToolTip(
            "Tích chọn nhanh nhiều văn bản (1 trang hoặc toàn bộ tất cả các trang) để Duyệt đạt, Trích xuất AI hoặc Scan nét Tr.1 hàng loạt"
        )
        self.queue_select_menu = QMenu(self.btn_queue_quick_select)
        self.act_qsel_all_pages = self.queue_select_menu.addAction(
            "✓ Chọn toàn bộ (tất cả trang)"
        )
        self.act_qsel_all = self.queue_select_menu.addAction("✓ Chọn tất cả (trang này)")
        self.act_qsel_review_req = self.queue_select_menu.addAction(
            "⚠ Chọn nhóm Bắt buộc kiểm tra (mọi trang)"
        )
        self.act_qsel_needs_rev = self.queue_select_menu.addAction(
            "⏳ Chọn nhóm Cần rà soát / 0% (mọi trang)"
        )
        self.act_qsel_contracts = self.queue_select_menu.addAction(
            "📋 Chọn HĐ / PLHĐ / Biên bản (mọi trang)"
        )
        self.act_qsel_technical = self.queue_select_menu.addAction(
            "📐 Chọn Hồ sơ kỹ thuật / BCNCKT / BCKS (mọi trang)"
        )
        self.queue_select_menu.addSeparator()
        self.act_qsel_none = self.queue_select_menu.addAction("✗ Bỏ chọn tất cả")
        self.btn_queue_quick_select.setMenu(self.queue_select_menu)

        qcnt_row = QHBoxLayout()
        qcnt_row.setContentsMargins(0, 0, 0, 0)
        qcnt_row.setSpacing(6)
        qcnt_row.addWidget(self.lbl_queue_count, 1)
        qcnt_row.addWidget(self.btn_queue_quick_select)

        self.list_queue = QListWidget()
        self.list_queue.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_ai_reextract_batch = QPushButton("Trích xuất AI nhóm Bắt buộc kiểm tra")
        self.btn_ai_reextract_batch.setToolTip(
            "Khi đã tích [✓]: chạy AI trên các văn bản đã chọn. Khi chưa tích: tự chạy nhóm Bắt buộc kiểm tra / Cần rà soát trang này."
        )
        self.btn_ai_reextract_batch.setEnabled(False)
        self.btn_ai_rescan_contracts_minutes = QPushButton("🔬 Quét lại HĐ / PLHĐ / Biên bản")
        self.btn_ai_rescan_contracts_minutes.setToolTip(
            "Khi đã tích [✓]: quét nét nguyên Trang 1 (220 DPI) cho các văn bản đã chọn.\n"
            "Khi chưa tích: tự quét toàn bộ Hợp đồng, Phụ lục HĐ, Biên bản trong phạm vi hiện tại."
        )
        self.btn_ai_rescan_contracts_minutes.setEnabled(False)

        left_l.addWidget(self.txt_queue_search)
        left_l.addWidget(self.cmb_status_filter)
        left_l.addWidget(self.cmb_reply_filter)
        left_l.addWidget(self.cmb_warning_filter)
        left_l.addLayout(qcnt_row)
        left_l.addWidget(self.list_queue, 1)

        # Fast 100 items/page pagination bar for Review queue
        qpag = QHBoxLayout()
        qpag.setContentsMargins(0, 0, 0, 0)
        qpag.setSpacing(4)
        self.btn_prev_page = QPushButton("◀")
        self.btn_prev_page.setFixedWidth(34)
        self.btn_prev_page.setToolTip("Trang trước (100 hồ sơ/trang)")
        self.lbl_page = QLabel("Trang 1 / 1")
        self.lbl_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.btn_next_page = QPushButton("▶")
        self.btn_next_page.setFixedWidth(34)
        self.btn_next_page.setToolTip("Trang sau (100 hồ sơ/trang)")
        qpag.addWidget(self.btn_prev_page)
        qpag.addWidget(self.lbl_page, 1)
        qpag.addWidget(self.btn_next_page)
        left_l.addLayout(qpag)

        left_l.addWidget(self.btn_ai_reextract_batch)
        left_l.addWidget(self.btn_ai_rescan_contracts_minutes)
        splitter.addWidget(left_w)

        # ------------------------------------------------------------------
        # CENTER PANE: Full-Height High-Res PDF Viewer (>= 340px, ~540px+ at 1280x720)
        # ------------------------------------------------------------------
        self.pdf_viewer = PdfViewerWidget(self.doc_service, page_cache=page_cache)
        self.pdf_viewer.setMinimumHeight(340)
        self.pdf_viewer.setMinimumWidth(360)
        splitter.addWidget(self.pdf_viewer)

        # ------------------------------------------------------------------
        # RIGHT PANE: Full-Height Workbench (Metadata & Field Locks | Reference Chain | AI Summary)
        # ------------------------------------------------------------------
        self.right_pane = QWidget()
        self.right_pane.setMinimumWidth(320)
        self.center_editor_pane = self.right_pane
        right_l = QVBoxLayout(self.right_pane)
        right_l.setContentsMargins(2, 0, 0, 0)
        right_l.setSpacing(6)

        self.lbl_doc_info = QLabel("Chọn một văn bản bên trái để rà soát và xem chuỗi liên kết.")
        self.lbl_doc_info.setWordWrap(True)
        self.lbl_doc_info.setStyleSheet("font-weight: 600; color: #1B3A5C; padding: 3px 4px;")
        right_l.addWidget(self.lbl_doc_info)

        # Post-scan verification card (keeps freshly scanned document pinned so user can inspect results first!)
        self.scan_result_card = QFrame()
        self.scan_result_card.setStyleSheet(
            "QFrame { background-color: #ECFDF5; border: 1px solid #6EE7B7; border-radius: 5px; }"
        )
        src_l = QVBoxLayout(self.scan_result_card)
        src_l.setContentsMargins(8, 6, 8, 6)
        src_l.setSpacing(4)
        self.lbl_scan_result = QLabel("")
        self.lbl_scan_result.setWordWrap(True)
        self.lbl_scan_result.setStyleSheet("color: #065F46; font-size: 8.8pt; border: none;")
        src_btn_row = QHBoxLayout()
        src_btn_row.setContentsMargins(0, 0, 0, 0)
        src_btn_row.addStretch(1)
        self.btn_next_after_scan = QPushButton("➡ Sang hồ sơ tiếp theo")
        self.btn_next_after_scan.setStyleSheet("QPushButton { padding: 3px 8px; font-size: 8.5pt; }")
        src_btn_row.addWidget(self.btn_next_after_scan)
        src_l.addWidget(self.lbl_scan_result)
        src_l.addLayout(src_btn_row)
        self.scan_result_card.hide()
        right_l.addWidget(self.scan_result_card)

        self.lbl_warnings = QLabel("")
        self.lbl_warnings.setWordWrap(True)
        self.lbl_warnings.setStyleSheet(
            "background-color: #FEF7E0; color: #92400E; border: 1px solid #FDE68A; "
            "border-radius: 4px; padding: 5px 6px;"
        )
        self.lbl_warnings.hide()
        right_l.addWidget(self.lbl_warnings)

        self.center_tabs = QTabWidget()
        self.center_tabs.setUsesScrollButtons(False)
        self.center_tabs.setStyleSheet(
            "QTabBar::tab { padding: 5px 9px; font-size: 9pt; }"
        )

        # Tab 0: Editable Metadata + Field Locking (full vertical height, never crushed!)
        meta_tab = QWidget()
        mt_l = QVBoxLayout(meta_tab)
        mt_l.setContentsMargins(4, 4, 4, 4)
        mt_l.setSpacing(4)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(240)
        self.form_scroll_area = scroll
        self.form_container = QWidget()
        self.form_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.form_container.setMinimumWidth(0)
        self.form_layout = QVBoxLayout(self.form_container)
        self.form_layout.setContentsMargins(4, 4, 4, 4)
        self.form_layout.setSpacing(8)
        scroll.setWidget(self.form_container)
        mt_l.addWidget(scroll, 1)
        self._build_field_rows()
        self.center_tabs.addTab(meta_tab, "Metadata")

        # Tab 1: Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời) inside full-height scroll area
        chain_scroll = QScrollArea()
        chain_scroll.setWidgetResizable(True)
        chain_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        chain_scroll.setFrameShape(QFrame.Shape.NoFrame)
        chain_tab = QWidget()
        chain_l = QVBoxLayout(chain_tab)
        chain_l.setContentsMargins(6, 6, 6, 6)
        chain_l.setSpacing(8)

        # Quick Response Status & Direction Tracker card
        gb_track = QGroupBox("Theo dõi phản hồi && Phân loại chiều VB")
        gt_l = QGridLayout(gb_track)
        gt_l.setSpacing(6)
        self.cmb_reply_status = QComboBox()
        self.cmb_reply_status.addItems(list(REPLY_STATUSES))
        self.cmb_direction = QComboBox()
        self.cmb_direction.addItem("(Chưa phân loại)", "")
        for d_lbl in DOC_DIRECTIONS:
            self.cmb_direction.addItem(d_lbl, d_lbl)
        self.cmb_urgency = QComboBox()
        self.cmb_urgency.addItem("(Chưa phân loại)", "")
        for u_lbl in URGENCY_LEVELS:
            self.cmb_urgency.addItem(u_lbl, u_lbl)
        self.btn_save_reply_status = QPushButton("Cập nhật trạng thái")
        gt_l.addWidget(QLabel("Trạng thái:"), 0, 0)
        gt_l.addWidget(self.cmb_reply_status, 0, 1)
        gt_l.addWidget(QLabel("Chiều VB:"), 1, 0)
        gt_l.addWidget(self.cmb_direction, 1, 1)
        gt_l.addWidget(QLabel("Độ khẩn:"), 2, 0)
        gt_l.addWidget(self.cmb_urgency, 2, 1)
        gt_l.addWidget(self.btn_save_reply_status, 3, 0, 1, 2)
        chain_l.addWidget(gb_track)

        # Quick Reply-Drafting & Chain Copy Actions (1-click copy Decree-30 citations or all linked PDFs)
        chain_act_row = QHBoxLayout()
        chain_act_row.setSpacing(6)
        self.btn_copy_citations = QPushButton("📋 Copy 'Căn cứ...' (soạn trả lời)")
        self.btn_copy_citations.setToolTip(
            "Copy sẵn các dòng '- Căn cứ ...;' theo thể thức NĐ 30 của văn bản hiện tại và toàn bộ chuỗi liên kết để dán thẳng vào Word"
        )
        self.btn_copy_chain_pdfs = QPushButton("📦 Copy cả chuỗi PDF gửi AI")
        self.btn_copy_chain_pdfs.setToolTip(
            "Copy file PDF hiện tại kèm tất cả file PDF gốc/phúc đáp đã liên kết vào Clipboard để Ctrl+V sang Gemini / ChatGPT dự thảo trả lời"
        )
        chain_act_row.addWidget(self.btn_copy_citations)
        chain_act_row.addWidget(self.btn_copy_chain_pdfs)
        chain_l.addLayout(chain_act_row)

        # Parent References (Căn cứ / Được trả lời)
        self.lbl_parents_hdr = QLabel("⬆ Văn bản gốc / Căn cứ / Được phúc đáp (0)")
        self.lbl_parents_hdr.setStyleSheet("font-weight: 600; color: #0F4C75;")
        self.list_parent_refs = QListWidget()
        self.list_parent_refs.setMinimumHeight(88)
        self.list_parent_refs.setToolTip("Bấm vào văn bản để nhảy nhanh sang văn bản gốc / căn cứ")
        chain_l.addWidget(self.lbl_parents_hdr)
        chain_l.addWidget(self.list_parent_refs, 1)

        # Child Replies (Văn bản phúc đáp / Dẫn chiếu đến)
        self.lbl_children_hdr = QLabel("⬇ Văn bản phúc đáp / Dẫn chiếu tới VB này (0)")
        self.lbl_children_hdr.setStyleSheet("font-weight: 600; color: #166534;")
        self.list_child_replies = QListWidget()
        self.list_child_replies.setMinimumHeight(88)
        self.list_child_replies.setToolTip("Bấm vào văn bản để nhảy nhanh sang văn bản trả lời / liên quan")
        chain_l.addWidget(self.lbl_children_hdr)
        chain_l.addWidget(self.list_child_replies, 1)

        # Unresolved Citations
        self.lbl_unresolved_hdr = QLabel("⚠ Số hiệu viện dẫn chưa có trong CSDL (0)")
        self.lbl_unresolved_hdr.setStyleSheet("font-weight: 600; color: #92400E;")
        self.list_unresolved_refs = QListWidget()
        self.list_unresolved_refs.setMinimumHeight(72)
        self.list_unresolved_refs.setMaximumHeight(120)
        chain_l.addWidget(self.lbl_unresolved_hdr)
        chain_l.addWidget(self.list_unresolved_refs)
        chain_scroll.setWidget(chain_tab)
        self._chain_tab_index = self.center_tabs.addTab(chain_scroll, "Liên kết (0)")

        # Tab 2: Executive Summary Card
        summary_tab = QWidget()
        st_l = QVBoxLayout(summary_tab)
        st_l.setContentsMargins(8, 8, 8, 8)
        st_l.setSpacing(8)

        badge_row = QHBoxLayout()
        self.lbl_exec_urgency = QLabel("Độ khẩn: —")
        self.lbl_exec_urgency.setStyleSheet(
            "padding: 3px 8px; border-radius: 4px; background: #F1F5F9; font-weight: 600;"
        )
        self.lbl_exec_direction = QLabel("Chiều VB: —")
        self.lbl_exec_direction.setStyleSheet(
            "padding: 3px 8px; border-radius: 4px; background: #EFF6FF; color: #1E40AF; font-weight: 600;"
        )
        self.btn_summarize_current = QPushButton("✨ Tổng hợp ý chính (AI)")
        self.btn_summarize_current.setProperty("primary", True)
        badge_row.addWidget(self.lbl_exec_urgency)
        badge_row.addWidget(self.lbl_exec_direction)
        badge_row.addStretch(1)
        st_l.addLayout(badge_row)
        st_l.addWidget(self.btn_summarize_current)

        self.txt_exec_summary = QPlainTextEdit()
        self.txt_exec_summary.setReadOnly(True)
        self.txt_exec_summary.setPlaceholderText(
            "Chưa có tóm tắt điều hành. Bấm '✨ Tổng hợp ý chính (AI)' để trích xuất ý chính, yêu cầu & thời hạn."
        )
        self.txt_exec_summary.setMinimumHeight(96)
        st_l.addWidget(QLabel("<b>Tóm tắt ý chính cho Lãnh đạo Ban QLDA:</b>"))
        st_l.addWidget(self.txt_exec_summary)

        self.lbl_exec_requests = QLabel("<b>Yêu cầu / Quyết định chính:</b> —")
        self.lbl_exec_requests.setWordWrap(True)
        self.lbl_exec_deadlines = QLabel("<b>Thời hạn / Đơn vị thực hiện:</b> —")
        self.lbl_exec_deadlines.setWordWrap(True)
        st_l.addWidget(self.lbl_exec_requests)
        st_l.addWidget(self.lbl_exec_deadlines)
        st_l.addStretch(1)
        self.center_tabs.addTab(summary_tab, "✨ Tóm tắt AI")

        right_l.addWidget(self.center_tabs, 1)

        # Compact 2-row action buttons grid directly inside right_pane (zero horizontal clipping at 1280x720)
        act_bar = QGridLayout()
        act_bar.setContentsMargins(0, 0, 0, 0)
        act_bar.setSpacing(4)
        self.btn_save = QPushButton("Lưu chỉnh sửa")
        self.btn_verify = QPushButton("✓ Duyệt đạt")
        self.btn_verify.setProperty("primary", True)
        self.btn_verify.setToolTip(
            "Khi đã tích [✓] bên trái: duyệt đạt hàng loạt tất cả hồ sơ đã chọn (hỗ trợ nhiều trang).\n"
            "Khi chưa tích: duyệt đạt hồ sơ đang mở."
        )
        self.btn_needs_review = QPushButton("Rà soát tiếp")
        self.btn_reextract = QPushButton("Trích xuất lại")
        self.btn_ai_reextract = QPushButton("Trích xuất AI")
        self.btn_ai_reextract.setToolTip(
            "Gửi vùng Header Trang 1 + Chữ ký Trang cuối tới Vision AI (giữ nguyên các trường đã khóa LOCK)"
        )
        self.btn_ai_fullpage_reextract = QPushButton("🔬 Scan nét Tr.1")
        self.btn_ai_fullpage_reextract.setToolTip(
            "Quét nét nguyên Trang 1 (220 DPI) bằng Vision AI — phù hợp Hợp đồng, Phụ lục HĐ, Biên bản làm việc hoặc tài liệu không theo mẫu văn bản NĐ 30"
        )
        act_bar.addWidget(self.btn_save, 0, 0)
        act_bar.addWidget(self.btn_verify, 0, 1)
        act_bar.addWidget(self.btn_needs_review, 0, 2)
        act_bar.addWidget(self.btn_reextract, 1, 0)
        act_bar.addWidget(self.btn_ai_reextract, 1, 1)
        act_bar.addWidget(self.btn_ai_fullpage_reextract, 1, 2)
        right_l.addLayout(act_bar)

        splitter.addWidget(self.right_pane)
        splitter.setStretchFactor(0, 22)
        splitter.setStretchFactor(1, 43)
        splitter.setStretchFactor(2, 35)
        splitter.setSizes([235, 455, 370])

        # Signals
        self.act_ai_copy_file.triggered.connect(self._copy_current_files_for_ai)
        self.act_ai_open_gemini.triggered.connect(lambda: self._send_current_to_external_ai("gemini"))
        self.act_ai_open_chatgpt.triggered.connect(lambda: self._send_current_to_external_ai("chatgpt"))
        self.act_ai_open_notebooklm.triggered.connect(lambda: self._send_current_to_external_ai("notebooklm"))
        self.act_ai_open_claude.triggered.connect(lambda: self._send_current_to_external_ai("claude"))
        self.act_ai_copy_prompt.triggered.connect(self._copy_current_prompt_for_ai)
        self.act_ai_copy_path.triggered.connect(self._copy_current_paths_for_ai)
        self.act_ai_open_source.triggered.connect(self._open_current_source_folder)
        self.btn_refresh.clicked.connect(self.reload)
        self.btn_relink_all.clicked.connect(self._relink_all_chains)
        self.btn_prev_page.clicked.connect(self._prev_page)
        self.btn_next_page.clicked.connect(self._next_page)
        self.txt_queue_search.returnPressed.connect(self._reset_page_and_reload)
        self.cmb_status_filter.currentIndexChanged.connect(self._reset_page_and_reload)
        self.cmb_reply_filter.currentIndexChanged.connect(self._reset_page_and_reload)
        self.cmb_warning_filter.currentIndexChanged.connect(self._reset_page_and_reload)
        self.list_queue.currentRowChanged.connect(self._on_queue_row_changed)
        self.list_queue.itemChanged.connect(self._on_queue_item_changed)
        self.list_queue.customContextMenuRequested.connect(self._show_queue_context_menu)
        self.act_qsel_all_pages.triggered.connect(lambda: self._check_queue_items("ALL_PAGES"))
        self.act_qsel_all.triggered.connect(lambda: self._check_queue_items("ALL"))
        self.act_qsel_review_req.triggered.connect(lambda: self._check_queue_items("REVIEW_REQUIRED"))
        self.act_qsel_needs_rev.triggered.connect(lambda: self._check_queue_items("NEEDS_REVIEW"))
        self.act_qsel_contracts.triggered.connect(lambda: self._check_queue_items("CONTRACTS_MINUTES"))
        self.act_qsel_technical.triggered.connect(lambda: self._check_queue_items("TECHNICAL_DOSSIERS"))
        self.act_qsel_none.triggered.connect(lambda: self._check_queue_items("NONE"))
        self.btn_next_after_scan.clicked.connect(self._advance_to_next_queue_doc)
        self.btn_save.clicked.connect(self._save_edits)
        self.btn_verify.clicked.connect(lambda _checked=False: self._mark_verified())
        self.btn_needs_review.clicked.connect(self._mark_needs_review)
        self.btn_reextract.clicked.connect(self._reextract_current)
        self.btn_ai_reextract.clicked.connect(self._reextract_current_ai)
        self.btn_ai_fullpage_reextract.clicked.connect(self._reextract_current_ai_fullpage)
        self.btn_ai_reextract_batch.clicked.connect(self._reextract_review_required_ai)
        self.btn_ai_rescan_contracts_minutes.clicked.connect(self._rescan_contracts_and_minutes_ai)
        self.btn_summarize_current.clicked.connect(self._summarize_current)
        self.btn_save_reply_status.clicked.connect(self._save_reply_tracking)
        self.btn_copy_citations.clicked.connect(self.copy_current_citations_for_reply)
        self.btn_copy_chain_pdfs.clicked.connect(self.copy_current_chain_pdfs_to_clipboard)
        self.list_parent_refs.itemClicked.connect(self._on_reference_item_clicked)
        self.list_child_replies.itemClicked.connect(self._on_reference_item_clicked)

        self._set_editor_enabled(False)
        install_wheel_guard(self)

    def is_loading(self) -> bool:
        return (
            self._queue_slot.is_loading()
            or self._detail_slot.is_loading()
            or self.pdf_viewer.is_rendering()
        )

    def shutdown_async(self) -> None:
        self._queue_slot.shutdown()
        self._detail_slot.shutdown()
        self.pdf_viewer.shutdown_async()

    def _build_field_rows(self) -> None:
        field_specs = [
            ("doc_number", "line"),
            ("issue_date", "line"),
            ("doc_type", "doc_type_combo"),
            ("issuer_name", "line"),
            ("signer_name", "line"),
            ("summary", "text"),
            ("recipients_to", "text"),
            ("project", "project_combo"),
            ("document_group", "group_combo"),
        ]
        for fname, kind in field_specs:
            box = QFrame()
            box.setFrameShape(QFrame.Shape.StyledPanel)
            box.setStyleSheet(
                "QFrame { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 5px; }"
            )
            bl = QVBoxLayout(box)
            bl.setContentsMargins(8, 6, 8, 6)
            bl.setSpacing(4)

            top_row = QHBoxLayout()
            lbl_name = QLabel(f"<b>{FIELD_LABELS_VI.get(fname, fname)}</b>")
            lbl_name.setWordWrap(True)
            lbl_name.setMinimumWidth(0)
            lbl_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            lbl_raw = QLabel("Gốc: —")
            lbl_raw.setStyleSheet("color: #64748B; font-size: 8.5pt;")
            lbl_raw.setWordWrap(True)
            lbl_raw.setMinimumWidth(0)
            lbl_raw.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

            mini_btn_style = "QPushButton { padding: 3px 6px; font-size: 8.5pt; }"
            btn_page = QPushButton("Tr.1")
            btn_page.setMinimumWidth(38)
            btn_page.setStyleSheet(mini_btn_style)
            btn_page.setToolTip("Mở đúng trang PDF nguồn")
            btn_lock = QPushButton("🔓 Khóa")
            btn_lock.setCheckable(True)
            btn_lock.setStyleSheet(mini_btn_style)
            btn_lock.setToolTip("Khóa/mở khóa trường để không bị ghi đè khi chạy lại OCR/Trích xuất")
            btn_restore = QPushButton("↩ Gốc")
            btn_restore.setMinimumWidth(46)
            btn_restore.setStyleSheet(mini_btn_style)
            btn_restore.setToolTip("Khôi phục giá trị trích xuất ban đầu")

            top_row.addWidget(lbl_name, 1)
            top_row.addWidget(btn_page)
            top_row.addWidget(btn_lock)
            top_row.addWidget(btn_restore)
            bl.addLayout(top_row)

            if kind == "line":
                editor: QWidget = QLineEdit()
            elif kind == "text":
                ed = QPlainTextEdit()
                ed.setFixedHeight(56)
                editor = ed
            elif kind == "doc_type_combo":
                cmb = QComboBox()
                cmb.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                cmb.setMinimumContentsLength(10)
                cmb.setMinimumWidth(0)
                cmb.setEditable(True)
                cmb.addItems(
                    [
                        "",
                        "Quyết định",
                        "Công văn",
                        "Tờ trình",
                        "Báo cáo",
                        "Thông báo",
                        "Biên bản",
                        "Biên bản nghiệm thu",
                        "Hợp đồng",
                        "Phụ lục hợp đồng",
                        "Hồ sơ thiết kế",
                        "Bảng biểu",
                        "Bảng tiến độ",
                        "Bản vẽ",
                        "Tiêu chuẩn",
                        "Quy chuẩn",
                        "Chỉ dẫn kỹ thuật",
                        "Dự toán / Bảng giá",
                        "Hồ sơ mời thầu",
                        "Hồ sơ dự thầu",
                        "Báo cáo khảo sát",
                        "Báo cáo thẩm tra",
                        "Chứng chỉ / CO-CQ",
                        "Kế hoạch",
                        "Nghị quyết",
                        "Chỉ thị",
                        "Hướng dẫn",
                        "Giấy mời",
                    ]
                )
                editor = cmb
            elif kind == "project_combo":
                cmb = QComboBox()
                cmb.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                cmb.setMinimumContentsLength(10)
                cmb.setMinimumWidth(0)
                editor = cmb
            else:
                cmb = QComboBox()
                cmb.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                cmb.setMinimumContentsLength(10)
                cmb.setMinimumWidth(0)
                cmb.addItem("", "")
                cmb.addItems(DOSSIER_GROUPS_VI)
                editor = cmb

            bl.addWidget(editor)
            bl.addWidget(lbl_raw)
            self.form_layout.addWidget(box)

            self._field_editors[fname] = editor
            self._field_boxes[fname] = box
            self._lock_buttons[fname] = btn_lock
            self._raw_labels[fname] = lbl_raw
            self._page_buttons[fname] = btn_page

            btn_lock.clicked.connect(lambda checked, fn=fname: self._toggle_lock(fn, checked))
            btn_restore.clicked.connect(lambda _=False, fn=fname: self._restore_field(fn))
            btn_page.clicked.connect(lambda _=False, fn=fname: self._jump_to_field_page(fn))

    def _set_editor_enabled(self, enabled: bool) -> None:
        for w in self._field_editors.values():
            w.setEnabled(enabled)
        for b in self._lock_buttons.values():
            b.setEnabled(enabled)
        self.btn_save.setEnabled(enabled)
        self.btn_verify.setEnabled(enabled or bool(self._checked_doc_ids))
        self.btn_needs_review.setEnabled(enabled)
        self.btn_reextract.setEnabled(enabled)
        self.btn_ai_reextract.setEnabled(enabled)
        self.btn_ai_fullpage_reextract.setEnabled(enabled)
        self.btn_summarize_current.setEnabled(enabled)
        self.cmb_reply_status.setEnabled(enabled)
        self.cmb_direction.setEnabled(enabled)
        self.cmb_urgency.setEnabled(enabled)
        self.btn_save_reply_status.setEnabled(enabled)
        self.btn_copy_citations.setEnabled(enabled)
        self.btn_copy_chain_pdfs.setEnabled(enabled)

    def _apply_project_combo(self, projects: list[Project]) -> None:
        self._cached_projects = list(projects)
        cmb = self._field_editors["project"]
        assert isinstance(cmb, QComboBox)
        cur = cmb.currentData()
        cmb.blockSignals(True)
        cmb.clear()
        cmb.addItem("(Chưa gán dự án)", None)
        for p in projects:
            cmb.addItem(f"{p.code} — {p.name}", p.id)
        idx = cmb.findData(cur)
        cmb.setCurrentIndex(idx if idx >= 0 else 0)
        cmb.blockSignals(False)

    def _refresh_project_combo(self) -> None:
        projects: list[Project] = self.projects_provider()  # type: ignore[operator]
        self._apply_project_combo(projects)

    def _reset_page_and_reload(self) -> None:
        self._page = 1
        self._checked_doc_ids.clear()
        self.reload()

    def _prev_page(self) -> None:
        if self._page > 1:
            self._page -= 1
            self.reload()

    def _next_page(self) -> None:
        total_pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page < total_pages:
            self._page += 1
            self.reload()

    def _on_queue_item_changed(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        did = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(did, int):
            if item.checkState() == Qt.CheckState.Checked:
                self._checked_doc_ids.add(did)
            else:
                self._checked_doc_ids.discard(did)
        self._update_left_batch_buttons()

    def checked_document_ids(self) -> list[int]:
        """Return ALL document IDs explicitly checked `[✓]` in the left Review queue (across every page)."""
        ordered: list[int] = []
        seen: set[int] = set()
        for i in range(self.list_queue.count()):
            it = self.list_queue.item(i)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                did = it.data(Qt.ItemDataRole.UserRole)
                if isinstance(did, int) and did not in seen:
                    seen.add(did)
                    ordered.append(did)
        for did in sorted(self._checked_doc_ids):
            if did not in seen:
                seen.add(did)
                ordered.append(did)
        return ordered

    def set_scope_folder_ids(self, folder_ids: list[int] | tuple[int, ...] | None) -> None:
        """Scope Review & Reference Chain queue to multiple consolidated project folders (or all when empty)."""
        clean = [int(fid) for fid in dict.fromkeys(folder_ids or []) if fid is not None]
        self._scope_folder_ids = clean
        self._scope_folder_id = clean[0] if len(clean) == 1 else None
        self._page = 1
        self._checked_doc_ids.clear()

    def set_scope_folder_id(self, folder_id: int | None) -> None:
        """Scope Review & Reference Chain queue strictly to `folder_id` (or all when None)."""
        self.set_scope_folder_ids([int(folder_id)] if folder_id is not None else None)

    def apply_notification_filter(
        self,
        *,
        folder_id: int | None = None,
        folder_ids: list[int] | tuple[int, ...] | None = None,
        reply_status: str | None = None,
        show_all_docs: bool = True,
    ) -> None:
        """Filter Review queue directly when clicking a Project Notification."""
        if folder_ids:
            self.set_scope_folder_ids(folder_ids)
        else:
            self.set_scope_folder_id(folder_id)
        self.cmb_status_filter.blockSignals(True)
        if show_all_docs:
            idx_all = self.cmb_status_filter.findData("__ALL__")
            if idx_all >= 0:
                self.cmb_status_filter.setCurrentIndex(idx_all)
        else:
            self.cmb_status_filter.setCurrentIndex(0)
        self.cmb_status_filter.blockSignals(False)

        self.cmb_reply_filter.blockSignals(True)
        if reply_status:
            idx_r = self.cmb_reply_filter.findData(reply_status)
            self.cmb_reply_filter.setCurrentIndex(idx_r if idx_r >= 0 else 0)
        else:
            self.cmb_reply_filter.setCurrentIndex(0)
        self.cmb_reply_filter.blockSignals(False)
        self.reload()

    def reload(self) -> None:
        """Load review/correspondence queue (<= 100 rows) + selected document & reference chain asynchronously."""
        prev_doc_id = self._current_doc.id if self._current_doc else None
        st = self.cmb_status_filter.currentData()
        reply_st = self.cmb_reply_filter.currentData()
        wc = self.cmb_warning_filter.currentData()
        qtxt = self.txt_queue_search.text().strip() or None
        scope_fid = self._scope_folder_id
        scope_fids = list(self._scope_folder_ids)
        req_page = max(1, int(self._page))
        page_size = max(1, min(self.MAX_QUEUE_BATCH, int(self._page_size or self.MAX_QUEUE_BATCH)))
        pinned_id = self._pinned_review_doc_id
        self._detail_slot.cancel_pending()

        def _work() -> tuple[
            list[Project],
            list[DocumentRecord],
            int,
            int,
            int,
            DocumentDetailBundle | None,
            ReferenceChainSummary | None,
        ]:
            projects: list[Project] = self.projects_provider()  # type: ignore[operator]
            if st == "__ALL__" or reply_st is not None or qtxt is not None:
                doc_filter = DocumentFilter(
                    review_status=(None if st in (None, "__ALL__") else str(st)),
                    reply_status=str(reply_st) if reply_st else None,
                    warning_code=str(wc) if wc else None,
                    folder_id=scope_fid if not scope_fids else None,
                    folder_ids=scope_fids,
                    quick_search=qtxt,
                )
                docs, total, _ = self.doc_service.list_documents(
                    doc_filter,
                    page=req_page,
                    page_size=page_size,
                    sort_by="first_seen_at",
                    sort_desc=True,
                )
                total_pages = max(1, (total + page_size - 1) // page_size)
                final_page = min(req_page, total_pages)
                if final_page != req_page:
                    docs, total, _ = self.doc_service.list_documents(
                        doc_filter,
                        page=final_page,
                        page_size=page_size,
                        sort_by="first_seen_at",
                        sort_desc=True,
                    )
            else:
                docs, total, _ = self.review_service.list_review_queue(
                    status_filter=st,
                    warning_code=wc,
                    folder_id=scope_fid if not scope_fids else None,
                    folder_ids=scope_fids,
                    page=req_page,
                    page_size=page_size,
                )
                total_pages = max(1, (total + page_size - 1) // page_size)
                final_page = min(req_page, total_pages)
                if final_page != req_page:
                    docs, total, _ = self.review_service.list_review_queue(
                        status_filter=st,
                        warning_code=wc,
                        folder_id=scope_fid if not scope_fids else None,
                        folder_ids=scope_fids,
                        page=final_page,
                        page_size=page_size,
                    )
            docs = docs[:page_size]
            restore_row = 0 if docs else -1
            preferred_id = pinned_id if pinned_id is not None else prev_doc_id
            found_in_queue = False
            if preferred_id is not None:
                for idx, d in enumerate(docs):
                    if d.id == preferred_id:
                        restore_row = idx
                        found_in_queue = True
                        break
            selected_bundle: DocumentDetailBundle | None = None
            selected_chain: ReferenceChainSummary | None = None
            if pinned_id is not None:
                # Keep freshly re-extracted doc visible so user can inspect results even if status became AUTO_VERIFIED!
                selected_bundle = self.doc_service.get_document_detail(int(pinned_id))
                selected_chain = self.reference_linker.get_reference_chain(int(pinned_id))
                if not found_in_queue:
                    restore_row = -1
            elif restore_row >= 0 and docs[restore_row].id is not None:
                target_id = int(docs[restore_row].id)
                selected_bundle = self.doc_service.get_document_detail(target_id)
                selected_chain = self.reference_linker.get_reference_chain(target_id)
            cm_ids = self.doc_service.doc_repo.list_contract_and_minutes_ids(
                folder_id=scope_fid if not scope_fids else None,
                folder_ids=scope_fids or None,
                include_non_admin=False,
            )
            return (
                projects,
                docs,
                total,
                final_page,
                restore_row,
                selected_bundle,
                selected_chain,
                cm_ids,
            )

        def _on_done(
            payload: tuple[
                list[Project],
                list[DocumentRecord],
                int,
                int,
                int,
                DocumentDetailBundle | None,
                ReferenceChainSummary | None,
                list[int],
            ],
        ) -> None:
            (
                projects,
                docs,
                total,
                final_page,
                restore_row,
                selected_bundle,
                selected_chain,
                cm_ids,
            ) = payload
            with suspend_widget_updates(self.list_queue, self.center_editor_pane, self.right_pane):
                self._apply_project_combo(projects)
                self._queue = docs
                self._contract_minutes_ids = list(cm_ids)
                self._total = total
                self._page = final_page
                total_pages = max(1, (total + page_size - 1) // page_size)
                self.lbl_page.setText(f"Trang {final_page} / {total_pages}")
                self.btn_prev_page.setEnabled(final_page > 1)
                self.btn_next_page.setEnabled(final_page < total_pages)
                if total > len(docs):
                    self.lbl_queue_count.setText(
                        f"{total} hồ sơ (trang {final_page}/{total_pages})"
                    )
                else:
                    self.lbl_queue_count.setText(f"{total} hồ sơ")
                self.act_qsel_all_pages.setText(
                    f"✓ Chọn toàn bộ — tất cả trang ({total} hồ sơ)"
                    if total > 0
                    else "✓ Chọn toàn bộ (tất cả trang)"
                )

                self.list_queue.blockSignals(True)
                self.list_queue.clear()
                for d in docs:
                    pct = int(round(d.overall_confidence * 100))
                    r_badge = d.reply_status or REPLY_STATUS_PENDING
                    urg_prefix = (
                        f"[{d.urgency_level.upper()}] "
                        if d.urgency_level in ("Hỏa tốc", "Thượng khẩn", "Khẩn")
                        else ""
                    )
                    txt = (
                        f"{urg_prefix}{d.doc_number or '(Chưa có số)'} • [{r_badge}]\n"
                        f"{label_review_status(d.review_status.value)} {pct}% | {d.file_name}"
                    )
                    item = QListWidgetItem(txt)
                    item.setData(Qt.ItemDataRole.UserRole, d.id)
                    item.setFlags(
                        item.flags() | Qt.ItemFlag.ItemIsUserCheckable
                    )
                    is_chk = d.id is not None and int(d.id) in self._checked_doc_ids
                    item.setCheckState(
                        Qt.CheckState.Checked if is_chk else Qt.CheckState.Unchecked
                    )
                    bg_hex, fg_hex = REPLY_BADGE_COLORS.get(r_badge, ("#FFFFFF", "#1E293B"))
                    if r_badge in (REPLY_STATUS_REPLIED, REPLY_STATUS_OVERDUE):
                        item.setBackground(QBrush(QColor(bg_hex)))
                        item.setForeground(QBrush(QColor(fg_hex)))
                    self.list_queue.addItem(item)
                if restore_row >= 0:
                    self.list_queue.setCurrentRow(restore_row)
                self.list_queue.blockSignals(False)
                self._update_left_batch_buttons()

                if selected_bundle is not None:
                    self._load_document(
                        selected_bundle.document,
                        chain=selected_chain,
                        refresh_projects=False,
                        show_post_scan_card=(
                            self._pinned_review_from_scan
                            and self._pinned_review_doc_id == selected_bundle.document.id
                        ),
                    )
                else:
                    self._current_doc = None
                    self._current_chain = None
                    self.lbl_doc_info.setText("Không có văn bản nào khớp bộ lọc.")
                    self.scan_result_card.hide()
                    self.lbl_warnings.hide()
                    self.pdf_viewer.clear_view("Không có văn bản để hiển thị.")
                    self._render_reference_chain(None)
                    self._set_editor_enabled(False)
            self.data_loaded.emit()

        self._queue_slot.submit(_work, _on_done)

    def open_document_by_id(self, document_id: int) -> None:
        """Jump directly to `document_id` (used when clicking a linked parent/reply document)."""
        bundle = self.doc_service.get_document_detail(document_id)
        if bundle is None:
            QMessageBox.warning(self, "Không tìm thấy", f"Không tìm thấy văn bản #{document_id}.")
            return
        chain = self.reference_linker.get_reference_chain(document_id)
        # Highlight in left queue if present
        for idx, d in enumerate(self._queue):
            if d.id == document_id:
                self.list_queue.blockSignals(True)
                self.list_queue.setCurrentRow(idx)
                self.list_queue.blockSignals(False)
                break
        self._load_document(bundle.document, chain=chain, refresh_projects=False)

    def _on_queue_row_changed(self, row: int) -> None:
        if not (0 <= row < len(self._queue)):
            return
        doc_id = self._queue[row].id
        if doc_id is None:
            return
        # User explicitly selected another row -> release single-scan pin
        if self._pinned_review_doc_id is not None and int(doc_id) != self._pinned_review_doc_id:
            self._pinned_review_doc_id = None
            self._pinned_review_from_scan = False
            self.scan_result_card.hide()

        def _work() -> tuple[DocumentDetailBundle | None, ReferenceChainSummary]:
            return (
                self.doc_service.get_document_detail(doc_id),
                self.reference_linker.get_reference_chain(doc_id),
            )

        def _on_done(payload: tuple[DocumentDetailBundle | None, ReferenceChainSummary]) -> None:
            bundle, chain = payload
            if bundle is None:
                return
            self._load_document(bundle.document, chain=chain, refresh_projects=False)
            self.data_loaded.emit()

        self._detail_slot.submit(_work, _on_done)

    def _render_reference_chain(self, chain: ReferenceChainSummary | None) -> None:
        self.list_parent_refs.clear()
        self.list_child_replies.clear()
        self.list_unresolved_refs.clear()
        if chain is None:
            self.lbl_parents_hdr.setText("⬆ Văn bản gốc / Căn cứ / Được phúc đáp (0)")
            self.lbl_children_hdr.setText("⬇ Văn bản phúc đáp / Dẫn chiếu tới VB này (0)")
            self.lbl_unresolved_hdr.setText("⚠ Số hiệu viện dẫn chưa có trong CSDL (0)")
            return

        self.lbl_parents_hdr.setText(
            f"⬆ Văn bản gốc / Căn cứ / Được phúc đáp ({len(chain.parent_references)})"
        )
        for entry in chain.parent_references:
            rel_lbl = RELATION_LABELS_VI.get(entry.relation_type, entry.relation_type)
            label = (
                f"[{rel_lbl}] {entry.linked_doc_number or entry.cited_doc_number}"
                f" ({entry.linked_issue_date or '—'})\n"
                f"{(entry.linked_summary or '')[:100]}"
            )
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, entry.linked_doc_id)
            it.setToolTip(entry.context or label)
            self.list_parent_refs.addItem(it)

        self.lbl_children_hdr.setText(
            f"⬇ Văn bản phúc đáp / Dẫn chiếu tới VB này ({len(chain.child_replies)})"
        )
        for entry in chain.child_replies:
            rel_lbl = RELATION_LABELS_VI.get(entry.relation_type, entry.relation_type)
            label = (
                f"[{rel_lbl}] {entry.linked_doc_number or '(Chưa có số)'}"
                f" ({entry.linked_issue_date or '—'})\n"
                f"{(entry.linked_summary or '')[:100]}"
            )
            it = QListWidgetItem(label)
            it.setData(Qt.ItemDataRole.UserRole, entry.linked_doc_id)
            it.setToolTip(entry.context or label)
            it.setBackground(QBrush(QColor("#F0FDF4")))
            self.list_child_replies.addItem(it)

        self.lbl_unresolved_hdr.setText(
            f"⚠ Số hiệu viện dẫn chưa có trong CSDL ({len(chain.unresolved_citations)})"
        )
        total_refs = (
            len(chain.parent_references)
            + len(chain.child_replies)
            + len(chain.unresolved_citations)
        )
        if hasattr(self, "_chain_tab_index"):
            self.center_tabs.setTabText(self._chain_tab_index, f"Liên kết ({total_refs})")
        for entry in chain.unresolved_citations:
            rel_lbl = RELATION_LABELS_VI.get(entry.relation_type, entry.relation_type)
            it = QListWidgetItem(f"[{rel_lbl}] {entry.cited_doc_number}\n{entry.context[:90]}")
            it.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.list_unresolved_refs.addItem(it)

    def _on_reference_item_clicked(self, item: QListWidgetItem) -> None:
        target_id = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(target_id, int):
            self.open_document_by_id(target_id)

    def copy_current_citations_for_reply(self) -> str:
        """Copy ready-to-paste Decree-30 'Căn cứ ...;' clauses for current doc + linked chain."""
        if self._current_doc is None:
            return ""
        text = format_decree30_citation_clauses(self._current_doc, self._current_chain)
        if not text:
            self.status_message.emit("Chưa có dữ liệu căn cứ để copy.")
            return ""
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        line_cnt = len(text.splitlines())
        self.status_message.emit(
            f"Đã copy {line_cnt} dòng 'Căn cứ ...;' vào Clipboard — bấm Ctrl+V vào Word để soạn trả lời!"
        )
        return text

    def copy_current_chain_pdfs_to_clipboard(self) -> int:
        """Copy current PDF + all resolved linked parent/child PDFs to Clipboard for AI reply drafting."""
        if self._current_doc is None or self._current_doc.id is None:
            return 0
        chain_ids: list[int] = [int(self._current_doc.id)]
        if self._current_chain is not None:
            for entry in (*self._current_chain.parent_references, *self._current_chain.child_replies):
                if entry.linked_doc_id is not None and int(entry.linked_doc_id) not in chain_ids:
                    chain_ids.append(int(entry.linked_doc_id))
        docs = self.doc_service.get_documents_by_ids(chain_ids)
        paths = [d.file_path for d in docs if d.file_path]
        if not paths:
            self.status_message.emit("Không tìm thấy đường dẫn PDF hợp lệ trong chuỗi liên kết.")
            return 0
        ok, msg, count = copy_files_to_clipboard(paths)
        self.status_message.emit(msg)
        return count if ok else 0

    def _load_document(
        self,
        doc: DocumentRecord,
        *,
        chain: ReferenceChainSummary | None = None,
        refresh_projects: bool = True,
        show_post_scan_card: bool = False,
    ) -> None:
        with suspend_widget_updates(self.center_editor_pane, self.form_container, self.right_pane):
            self._current_doc = doc
            self._current_chain = chain
            self._set_editor_enabled(True)
            if refresh_projects:
                self._refresh_project_combo()

            pct = int(round(doc.overall_confidence * 100))
            r_badge = doc.reply_status or REPLY_STATUS_PENDING
            self.lbl_doc_info.setText(
                f"#{doc.id} | {doc.file_name} | {label_review_status(doc.review_status.value)} ({pct}%) | [{r_badge}]"
            )
            if show_post_scan_card:
                dt_disp = format_date_ddmmyyyy(doc.issue_date) or "(Chưa có ngày)"
                sum_short = (doc.summary or "(Chưa có trích yếu)").strip()
                if len(sum_short) > 120:
                    sum_short = sum_short[:117] + "..."
                self.lbl_scan_result.setText(
                    f"<b>✅ Đã quét xong #{doc.id} ({label_review_status(doc.review_status.value)} • {pct}%)</b><br>"
                    f"• <b>Số VB:</b> {doc.doc_number or '—'} &nbsp;|&nbsp; <b>Ngày:</b> {dt_disp} &nbsp;|&nbsp; <b>Loại:</b> {doc.doc_type or '—'}<br>"
                    f"• <b>Cơ quan / Các bên:</b> {doc.issuer_name or '—'}<br>"
                    f"• <b>Trích yếu:</b> {sum_short}<br>"
                    f"<i>Kiểm tra lại thông tin bên dưới, rồi bấm '✓ Duyệt đạt' hoặc '➡ Sang hồ sơ tiếp theo'.</i>"
                )
                self.scan_result_card.show()
            else:
                self.scan_result_card.hide()
            suggest_fullpage = (
                is_contract_or_minutes_doc(
                    doc.doc_type,
                    doc.file_name,
                    include_non_admin=True,
                    review_status=doc.review_status,
                )
                or not doc.issue_date
                or not doc.summary
                or str(doc.file_name or "").startswith("0000-00-00")
            )
            banner_parts: list[str] = []
            if doc.review_reasons:
                warns = "; ".join(label_warning(w) for w in doc.review_reasons)
                banner_parts.append(f"⚠ Cảnh báo: {warns}")
            if suggest_fullpage and doc.review_status != ReviewStatus.HUMAN_VERIFIED:
                banner_parts.append(
                    "💡 Gợi ý: Bấm '🔬 Scan nét Tr.1' để quét rõ nguyên trang 1 (trích xuất đủ ngày biên bản/ngày ký, các bên A-B và tiêu đề phù hợp)."
                )
            if banner_parts:
                self.lbl_warnings.setText("\n".join(banner_parts))
                self.lbl_warnings.show()
            else:
                self.lbl_warnings.hide()

            # Executive summary card
            self.lbl_exec_urgency.setText(f"Độ khẩn: {doc.urgency_level or 'Chưa phân loại'}")
            self.lbl_exec_direction.setText(f"Chiều VB: {doc.direction or 'Chưa phân loại'}")
            self.txt_exec_summary.setPlainText(doc.executive_summary or "")
            reqs_txt = format_list_for_display(doc.key_requests_or_decisions) or "—"
            dls_txt = format_list_for_display(doc.deadlines_or_assignees) or "—"
            self.lbl_exec_requests.setText(f"<b>Yêu cầu / Quyết định chính:</b><br>{reqs_txt.replace(chr(10), '<br>')}")
            self.lbl_exec_deadlines.setText(f"<b>Thời hạn / Đơn vị thực hiện:</b><br>{dls_txt.replace(chr(10), '<br>')}")

            # Right pane tracker combos
            idx_rs = self.cmb_reply_status.findText(r_badge)
            self.cmb_reply_status.setCurrentIndex(max(0, idx_rs))
            idx_dir = self.cmb_direction.findData(doc.direction or "")
            self.cmb_direction.setCurrentIndex(max(0, idx_dir))
            idx_urg = self.cmb_urgency.findData(doc.urgency_level or "")
            self.cmb_urgency.setCurrentIndex(max(0, idx_urg))

            if chain is None and doc.id is not None:
                chain = self.reference_linker.get_reference_chain(doc.id)
                self._current_chain = chain
            self._render_reference_chain(chain)

            locked_set = set(doc.locked_fields)
            for fname, tr in doc.field_traces.items():
                if tr.is_locked:
                    locked_set.add(fname)

            scalar_values: dict[str, str | None] = {
                "doc_number": doc.doc_number,
                "issue_date": doc.issue_date,
                "doc_type": doc.doc_type,
                "issuer_name": doc.issuer_name,
                "signer_name": doc.signer_name,
                "summary": doc.summary,
                "recipients_to": doc.recipients_to,
                "document_group": doc.document_group,
            }

            for fname, ed in self._field_editors.items():
                if fname == "project":
                    assert isinstance(ed, QComboBox)
                    idx = ed.findData(doc.project_id)
                    ed.setCurrentIndex(idx if idx >= 0 else 0)
                elif isinstance(ed, QLineEdit):
                    if fname == "issue_date":
                        ed.setPlaceholderText("dd/mm/yyyy hoặc yyyy-mm-dd")
                        ed.setText(format_date_ddmmyyyy(scalar_values.get(fname)) or "")
                    else:
                        ed.setText(scalar_values.get(fname) or "")
                elif isinstance(ed, QPlainTextEdit):
                    ed.setPlainText(scalar_values.get(fname) or "")
                elif isinstance(ed, QComboBox):
                    val = scalar_values.get(fname) or ""
                    idx = ed.findText(val)
                    if idx >= 0:
                        ed.setCurrentIndex(idx)
                    elif ed.isEditable():
                        ed.setCurrentText(val)
                    else:
                        ed.setCurrentIndex(0)

                trace: FieldTrace | None = doc.field_traces.get(fname)
                if trace is not None:
                    self._field_traces[fname] = trace
                else:
                    self._field_traces.pop(fname, None)

                raw_val = trace.raw_extracted_value if trace else None
                src_page = (trace.source_page or 1) if trace else 1
                conf_txt = f"{int(round(trace.confidence_score * 100))}%" if trace else "—"
                src_txt = (
                    TEXT_SOURCE_LABELS.get(trace.text_source.value, trace.text_source.value)
                    if trace
                    else "—"
                )
                status_txt = (
                    label_review_status(trace.review_status.value)
                    if trace
                    else "Chưa rõ"
                )
                extra_parts = [f"Trạng thái: {status_txt}", f"Tin cậy: {conf_txt}", f"Nguồn: {src_txt}"]
                if trace and trace.preprocessing_profile:
                    extra_parts.append(f"Profile: {trace.preprocessing_profile}")
                if trace and len(trace.candidates) > 1:
                    cands_txt = ", ".join(
                        f"{c.get('value')} ({c.get('count', 1)})" for c in trace.candidates[:3]
                    )
                    extra_parts.append(f"Ứng viên: {cands_txt}")

                self._raw_labels[fname].setText(
                    f"Gốc: {raw_val or '—'} | " + " | ".join(extra_parts)
                )
                self._page_buttons[fname].setText(f"Tr.{src_page}")
                self._page_buttons[fname].setProperty("source_page", src_page)

                box = self._field_boxes.get(fname)
                if box is not None:
                    if trace is not None and trace.review_status == ReviewStatus.REVIEW_REQUIRED and not (fname in locked_set):
                        box.setStyleSheet(
                            "QFrame { background-color: #FFF8F8; border: 1.5px solid #F28B82; border-radius: 5px; }"
                        )
                    elif trace is not None and trace.review_status == ReviewStatus.NEEDS_REVIEW and not (fname in locked_set):
                        box.setStyleSheet(
                            "QFrame { background-color: #FFFDF5; border: 1.5px solid #FDE68A; border-radius: 5px; }"
                        )
                    else:
                        box.setStyleSheet(
                            "QFrame { background-color: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 5px; }"
                        )

                is_locked = fname in locked_set
                btn_lock = self._lock_buttons[fname]
                btn_lock.setChecked(is_locked)
                btn_lock.setText("🔒 Đang khóa" if is_locked else "🔓 Chưa khóa")

        self.pdf_viewer.load_document(doc.id or 0, doc.file_path, doc.page_count, page=1)

    def _save_reply_tracking(self) -> None:
        if self._current_doc is None or self._current_doc.id is None:
            return
        doc_id = self._current_doc.id
        new_rs = self.cmb_reply_status.currentText().strip() or REPLY_STATUS_PENDING
        new_dir = str(self.cmb_direction.currentData() or "").strip() or None
        new_urg = str(self.cmb_urgency.currentData() or "").strip() or None
        self.doc_service.doc_repo.update_reply_status(
            doc_id,
            new_rs,
            direction=new_dir,
            urgency_level=new_urg,
        )
        self.review_updated.emit()
        self.reload()

    def relink_on_demand(
        self,
        doc_ids: list[int] | None = None,
        *,
        silent: bool = False,
    ) -> dict[str, int]:
        """Explicit on-demand batch reference linking for selected `[✓]` rows or all scoped project docs."""
        selected_ids = doc_ids if doc_ids is not None else self.checked_document_ids()
        if selected_ids:
            stats = self.reference_linker.relink_documents(selected_ids)
            scope_desc = f"{len(selected_ids)} văn bản đã tích chọn [✓]"
        else:
            scope_fids = list(self._scope_folder_ids) or None
            stats = self.reference_linker.relink_all_documents(folder_ids=scope_fids)
            scope_desc = (
                "toàn bộ văn bản của Dự án đang chọn"
                if scope_fids
                else "toàn bộ văn bản trong CSDL"
            )
        self.review_updated.emit()
        self.reload()
        if not silent:
            QMessageBox.information(
                self,
                "Hoàn tất liên kết chuỗi văn bản",
                f"Đã quét {stats['documents_scanned']} văn bản ({scope_desc}):\n"
                f"• Trích xuất {stats['citations_extracted']} lượt viện dẫn (Căn cứ / Phúc đáp / Kèm theo)\n"
                f"• Khớp liên kết thành công: {stats['links_resolved']} liên kết\n"
                f"• Tự động đánh dấu 'Đã trả lời': {stats['marked_replied']} văn bản\n"
                f"• Đánh dấu 'Quá hạn': {stats['marked_overdue']} văn bản",
            )
        return stats

    def _relink_all_chains(self) -> None:
        self.relink_on_demand()

    def _summarize_current(self) -> None:
        if self._current_doc is not None and self._current_doc.id is not None:
            self.summarize_requested.emit([self._current_doc.id])

    def _jump_to_field_page(self, fname: str) -> None:
        btn = self._page_buttons.get(fname)
        trace = self._field_traces.get(fname)
        if btn is not None:
            pg = btn.property("source_page")
            if isinstance(pg, int):
                self.pdf_viewer.go_to_page(
                    pg,
                    highlight_bbox=trace.bbox if trace else None,
                    text_source=trace.text_source if trace else None,
                )

    def _toggle_lock(self, fname: str, checked: bool) -> None:
        if self._current_doc is None or self._current_doc.id is None:
            return
        if checked:
            self.review_service.lock_field(self._current_doc.id, fname)
            self._lock_buttons[fname].setText("🔒 Đang khóa")
        else:
            self.review_service.unlock_field(self._current_doc.id, fname)
            self._lock_buttons[fname].setText("🔓 Chưa khóa")
        self.review_updated.emit()

    def _restore_field(self, fname: str) -> None:
        if self._current_doc is None or self._current_doc.id is None:
            return
        if fname == "project":
            QMessageBox.information(
                self, "Thông báo", "Vui lòng chọn lại dự án trong danh sách thả xuống."
            )
            return
        try:
            doc_id = self._current_doc.id
            self.review_service.restore_original(doc_id, fname, unlock=False)
            bundle = self.doc_service.get_document_detail(doc_id)
            if bundle:
                self._load_document(bundle.document, refresh_projects=False)
            self.review_updated.emit()
        except Exception as exc:
            QMessageBox.warning(self, "Không thể khôi phục", str(exc))

    def _read_editor_value(self, fname: str) -> str | None:
        ed = self._field_editors[fname]
        if isinstance(ed, QLineEdit):
            val = ed.text().strip()
            if fname == "issue_date" and val:
                parsed_iso = parse_user_date_input(val)
                return parsed_iso or val
            return val or None
        if isinstance(ed, QPlainTextEdit):
            val = ed.toPlainText().strip()
            return val or None
        if isinstance(ed, QComboBox):
            val = ed.currentText().strip()
            return val or None
        return None

    def _save_edits(self) -> bool:
        if self._current_doc is None or self._current_doc.id is None:
            return False
        doc = self._current_doc
        doc_id = doc.id
        assert doc_id is not None

        current_scalars: dict[str, str | None] = {
            "doc_number": doc.doc_number,
            "issue_date": doc.issue_date,
            "doc_type": doc.doc_type,
            "issuer_name": doc.issuer_name,
            "signer_name": doc.signer_name,
            "summary": doc.summary,
            "recipients_to": doc.recipients_to,
            "document_group": doc.document_group,
        }
        changed = False
        for fname, old_val in current_scalars.items():
            new_val = self._read_editor_value(fname)
            if (new_val or "") != (old_val or ""):
                self.review_service.edit_field(doc_id, fname, new_val, lock=True)
                changed = True

        cmb_proj = self._field_editors["project"]
        assert isinstance(cmb_proj, QComboBox)
        new_proj_id = cmb_proj.currentData()
        if new_proj_id != doc.project_id:
            self.review_service.edit_project(doc_id, new_proj_id, lock=True)
            changed = True

        if changed:
            self.reference_linker.index_document_references(doc_id)
            bundle = self.doc_service.get_document_detail(doc_id)
            if bundle:
                self._load_document(bundle.document, refresh_projects=False)
            self.review_updated.emit()
        return True

    def _mark_verified(self, *, silent: bool = False) -> int:
        checked = self.checked_document_ids()
        if checked:
            if len(checked) > 1 and not silent:
                ans = QMessageBox.question(
                    self,
                    "Xác nhận Duyệt đạt hàng loạt",
                    f"Bạn sắp duyệt đạt (HUMAN_VERIFIED) cho {len(checked)} hồ sơ đã tích chọn [✓] bên trái "
                    "(khóa các trường chính để không bị ghi đè khi quét lại).\n\n"
                    "Tiếp tục?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return 0
            if self._current_doc is not None and self._current_doc.id in checked:
                self._save_edits()
            approved = self.review_service.mark_verified_batch(
                checked,
                lock_fields=["doc_number", "issue_date", "doc_type", "summary", "recipients_to"],
            )
            self._checked_doc_ids.clear()
            self._pinned_review_doc_id = None
            self._pinned_review_from_scan = False
            self.scan_result_card.hide()
            self.status_message.emit(f"✓ Đã duyệt đạt {approved} hồ sơ.")
            self.review_updated.emit()
            self.reload()
            return approved

        if self._current_doc is None or self._current_doc.id is None:
            return 0
        self._save_edits()
        self.review_service.mark_verified(
            self._current_doc.id,
            lock_fields=["doc_number", "issue_date", "doc_type", "summary", "recipients_to"],
        )
        self._pinned_review_doc_id = None
        self._pinned_review_from_scan = False
        self.scan_result_card.hide()
        self.review_updated.emit()
        self.reload()
        return 1

    def _mark_needs_review(self) -> None:
        if self._current_doc is None or self._current_doc.id is None:
            return
        self._save_edits()
        self.review_service.mark_needs_review(self._current_doc.id)
        self._pinned_review_doc_id = None
        self._pinned_review_from_scan = False
        self.scan_result_card.hide()
        self.review_updated.emit()
        self.reload()

    def _active_transfer_documents(self) -> list[DocumentRecord]:
        checked_ids = self.checked_document_ids()
        if checked_ids:
            by_id = {int(d.id): d for d in self._queue if d.id is not None}
            docs: list[DocumentRecord] = []
            for did in checked_ids:
                d = by_id.get(did) or self.doc_service.doc_repo.get_by_id(did)
                if d is not None:
                    docs.append(d)
            if docs:
                return docs
        return [self._current_doc] if self._current_doc is not None else []

    def _copy_current_files_for_ai(self) -> tuple[bool, int, str]:
        docs = self._active_transfer_documents()
        if not docs:
            msg = "Chưa chọn văn bản nào để copy file PDF."
            self.status_message.emit(msg)
            return False, 0, msg
        ok, count, msg = copy_files_to_clipboard([d.file_path for d in docs])
        self.status_message.emit(msg)
        return ok, count, msg

    def _send_current_to_external_ai(self, target: str) -> tuple[bool, int, str]:
        docs = self._active_transfer_documents()
        if not docs:
            msg = "Chưa chọn văn bản nào để chuyển sang AI."
            self.status_message.emit(msg)
            return False, 0, msg
        ok, count, msg = open_external_ai_with_files(target, [d.file_path for d in docs])
        self.status_message.emit(msg)
        return ok, count, msg

    def _copy_current_paths_for_ai(self) -> tuple[bool, int, str]:
        docs = self._active_transfer_documents()
        if not docs:
            msg = "Chưa chọn văn bản nào để copy đường dẫn."
            self.status_message.emit(msg)
            return False, 0, msg
        ok, count, msg = copy_file_paths_to_clipboard([d.file_path for d in docs])
        self.status_message.emit(msg)
        return ok, count, msg

    def _copy_current_prompt_for_ai(self) -> tuple[bool, str]:
        docs = self._active_transfer_documents()
        if not docs:
            msg = "Chưa chọn văn bản nào để tạo prompt AI."
            self.status_message.emit(msg)
            return False, msg
        page_texts: dict[int, str] = {}
        for d in docs[:5]:
            if d.id is not None:
                pages = self.doc_service.doc_repo.get_pages(int(d.id))
                txt = "\n".join((p.raw_text or "").strip() for p in pages[:3] if p.raw_text)
                if txt:
                    page_texts[int(d.id)] = txt
        prompt = build_ai_prompt_context(docs, page_texts_by_doc=page_texts)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt)
        msg = f"✅ Đã copy Prompt + thông tin của {len(docs)} văn bản — dán vào Gemini / ChatGPT ngay!"
        self.status_message.emit(msg)
        return True, msg

    def _open_current_source_folder(self) -> None:
        docs = self._active_transfer_documents()
        if not docs:
            self.status_message.emit("Chưa chọn văn bản nào để mở tại nguồn.")
            return
        ok, msg = self.doc_service.open_containing_folder(docs[0].file_path)
        self.status_message.emit(f"📂 Đã mở tại nguồn: {docs[0].file_name}" if ok else msg)

    def _advance_to_next_queue_doc(self) -> None:
        """Release post-scan pin and jump to the next item waiting in the Review queue."""
        self._pinned_review_doc_id = None
        self._pinned_review_from_scan = False
        self.scan_result_card.hide()
        if self._queue:
            cur = self.list_queue.currentRow()
            nxt = cur + 1 if (0 <= cur < len(self._queue) - 1) else 0
            self.list_queue.setCurrentRow(nxt)
        else:
            self.reload()

    def _fetch_all_filtered_queue_records(self) -> list[DocumentRecord]:
        """Return ALL documents matching the current left-pane filter across every page."""
        if self._total <= len(self._queue):
            return list(self._queue)
        st = self.cmb_status_filter.currentData()
        reply_st = self.cmb_reply_filter.currentData()
        wc = self.cmb_warning_filter.currentData()
        qtxt = self.txt_queue_search.text().strip() or None
        scope_fid = self._scope_folder_id
        scope_fids = list(self._scope_folder_ids)
        collected: list[DocumentRecord] = []
        batch = 500
        page = 1
        while True:
            if st == "__ALL__" or reply_st is not None or qtxt is not None:
                doc_filter = DocumentFilter(
                    review_status=(None if st in (None, "__ALL__") else str(st)),
                    reply_status=str(reply_st) if reply_st else None,
                    warning_code=str(wc) if wc else None,
                    folder_id=scope_fid if not scope_fids else None,
                    folder_ids=scope_fids,
                    quick_search=qtxt,
                )
                rows, total, _ = self.doc_service.list_documents(
                    doc_filter,
                    page=page,
                    page_size=batch,
                    sort_by="first_seen_at",
                    sort_desc=True,
                )
            else:
                rows, total, _ = self.review_service.list_review_queue(
                    status_filter=st,
                    warning_code=wc,
                    folder_id=scope_fid if not scope_fids else None,
                    folder_ids=scope_fids,
                    page=page,
                    page_size=batch,
                )
            collected.extend(rows)
            if not rows or len(collected) >= int(total) or len(rows) < batch:
                break
            page += 1
        return collected

    def _matches_queue_selection_mode(self, d: DocumentRecord, mode: str) -> bool:
        if mode in ("ALL", "ALL_PAGES"):
            return True
        if mode == "REVIEW_REQUIRED":
            return d.review_status == ReviewStatus.REVIEW_REQUIRED
        if mode == "NEEDS_REVIEW":
            return d.review_status in (
                ReviewStatus.NEEDS_REVIEW,
                ReviewStatus.REVIEW_REQUIRED,
            ) or float(d.overall_confidence or 0.0) <= 0.01
        if mode == "CONTRACTS_MINUTES":
            return is_contract_or_minutes_doc(
                d.doc_type,
                d.file_name,
                include_non_admin=False,
                review_status=d.review_status,
            )
        if mode == "TECHNICAL_DOSSIERS":
            return is_technical_dossier_doc(d.doc_type, d.file_name)
        return False

    def _check_queue_items(self, mode: str) -> int:
        """Batch-check/uncheck items in the left Review queue (`ALL` = current page; `ALL_PAGES`/groups = all pages)."""
        if mode == "NONE":
            self._checked_doc_ids.clear()
        elif mode == "ALL":
            self._checked_doc_ids = {int(d.id) for d in self._queue if d.id is not None}
        else:
            all_docs = self._fetch_all_filtered_queue_records()
            self._checked_doc_ids = {
                int(d.id)
                for d in all_docs
                if d.id is not None and self._matches_queue_selection_mode(d, mode)
            }

        self.list_queue.blockSignals(True)
        for i in range(self.list_queue.count()):
            it = self.list_queue.item(i)
            if it is None:
                continue
            did = it.data(Qt.ItemDataRole.UserRole)
            want = isinstance(did, int) and did in self._checked_doc_ids
            it.setCheckState(Qt.CheckState.Checked if want else Qt.CheckState.Unchecked)
        self.list_queue.blockSignals(False)
        self._update_left_batch_buttons()
        return len(self._checked_doc_ids)

    def _update_left_batch_buttons(self) -> None:
        """Sync quick-select badge, bottom-left AI batch buttons, and `✓ Duyệt đạt` with checked `[✓]` selection."""
        checked = self.checked_document_ids()
        n_checked = len(checked)
        self.btn_queue_quick_select.setText(
            f"Chọn [✓] ({n_checked})" if n_checked > 0 else "Chọn [✓]"
        )
        if n_checked > 0:
            self.btn_verify.setEnabled(True)
            self.btn_verify.setText(f"✓ Duyệt đạt ({n_checked})")
            self.btn_ai_reextract_batch.setEnabled(True)
            self.btn_ai_reextract_batch.setText(f"✨ Trích xuất AI đã chọn ({n_checked})")
            self.btn_ai_rescan_contracts_minutes.setEnabled(True)
            self.btn_ai_rescan_contracts_minutes.setText(
                f"🔬 Scan nét Tr.1 đã chọn ({n_checked})"
            )
            return

        self.btn_verify.setEnabled(self._current_doc is not None)
        self.btn_verify.setText("✓ Duyệt đạt")

        req_count = sum(
            1
            for d in self._queue
            if d.review_status == ReviewStatus.REVIEW_REQUIRED and d.id is not None
        )
        page_review_count = sum(
            1
            for d in self._queue
            if d.id is not None
            and d.review_status in (ReviewStatus.REVIEW_REQUIRED, ReviewStatus.NEEDS_REVIEW, ReviewStatus.ERROR)
        )
        if req_count > 0:
            self.btn_ai_reextract_batch.setEnabled(True)
            self.btn_ai_reextract_batch.setText(
                f"Trích xuất AI nhóm Bắt buộc kiểm tra ({req_count})"
            )
        elif page_review_count > 0:
            self.btn_ai_reextract_batch.setEnabled(True)
            self.btn_ai_reextract_batch.setText(
                f"Trích xuất AI trang này ({page_review_count})"
            )
        else:
            self.btn_ai_reextract_batch.setEnabled(False)
            self.btn_ai_reextract_batch.setText("Trích xuất AI nhóm Bắt buộc kiểm tra")

        cm_count = len(self._contract_minutes_ids)
        self.btn_ai_rescan_contracts_minutes.setEnabled(cm_count > 0)
        self.btn_ai_rescan_contracts_minutes.setText(
            f"🔬 Quét lại HĐ / PLHĐ / Biên bản ({cm_count})"
            if cm_count > 0
            else "🔬 Quét lại HĐ / PLHĐ / Biên bản"
        )

    def _reextract_current(self) -> None:
        if self._current_doc is not None and self._current_doc.id is not None:
            self._pinned_review_doc_id = int(self._current_doc.id)
            self._pinned_review_from_scan = True
            self.extract_requested.emit(self._current_doc.id)

    def _reextract_current_ai(self) -> None:
        if self._current_doc is not None and self._current_doc.id is not None:
            self._pinned_review_doc_id = int(self._current_doc.id)
            self._pinned_review_from_scan = True
            self.ai_extract_requested.emit([self._current_doc.id])

    def _reextract_current_ai_fullpage(self) -> None:
        if self._current_doc is not None and self._current_doc.id is not None:
            self._pinned_review_doc_id = int(self._current_doc.id)
            self._pinned_review_from_scan = True
            self.high_dpi_ai_extract_requested.emit([self._current_doc.id])

    def _reextract_review_required_ai(self, *, silent: bool = False) -> list[int]:
        checked = self.checked_document_ids()
        if checked:
            self._pinned_review_doc_id = checked[0] if len(checked) == 1 else None
            self._pinned_review_from_scan = len(checked) == 1
            self.ai_extract_requested.emit(checked)
            return checked
        ids = [
            int(d.id)
            for d in self._queue
            if d.id is not None and d.review_status == ReviewStatus.REVIEW_REQUIRED
        ]
        if not ids:
            ids = [
                int(d.id)
                for d in self._queue
                if d.id is not None
                and d.review_status in (ReviewStatus.NEEDS_REVIEW, ReviewStatus.ERROR)
            ]
            if ids and not silent:
                ans = QMessageBox.question(
                    self,
                    "Trích xuất AI hàng loạt",
                    f"Bạn chưa tích chọn [✓] hồ sơ cụ thể nào.\n"
                    f"Bạn muốn chạy Trích xuất AI cho toàn bộ {len(ids)} hồ sơ cần rà soát trên trang này không?\n\n"
                    "(Mẹo: Bấm 'Chọn [✓]' hoặc tích trực tiếp vào ô vuông ở danh sách bên trái để chỉ chạy các hồ sơ mong muốn.)",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return []
        if ids:
            self.ai_extract_requested.emit(ids)
        return ids

    def _rescan_contracts_and_minutes_ai(self, *, silent: bool = False) -> list[int]:
        """When docs are checked [✓], high-DPI scan ONLY checked docs; otherwise scan ALL HĐ/PLHĐ/Biên bản in scope."""
        checked = self.checked_document_ids()
        if checked:
            self._pinned_review_doc_id = checked[0] if len(checked) == 1 else None
            self._pinned_review_from_scan = len(checked) == 1
            self.high_dpi_ai_extract_requested.emit(checked)
            return checked
        ids = list(self._contract_minutes_ids)
        if not ids:
            ids = self.doc_service.doc_repo.list_contract_and_minutes_ids(
                folder_id=self._scope_folder_id if not self._scope_folder_ids else None,
                folder_ids=self._scope_folder_ids or None,
                include_non_admin=False,
            )
        if not ids:
            if not silent:
                QMessageBox.information(
                    self,
                    "Không có hồ sơ phù hợp",
                    "Không tìm thấy Hợp đồng, Phụ lục hợp đồng hoặc Biên bản nào trong phạm vi hiện tại.",
                )
            return []
        if not silent:
            ans = QMessageBox.question(
                self,
                "Quét lại Hợp đồng / Phụ lục HĐ / Biên bản",
                f"Tìm thấy {len(ids)} hồ sơ dạng Hợp đồng, Phụ lục hợp đồng hoặc Biên bản trong phạm vi hiện tại.\n\n"
                "Hệ thống sẽ quét nét nguyên Trang 1 (220 DPI) bằng AI để:\n"
                "• Hợp đồng / Phụ lục HĐ: trích xuất đủ Bên A - Bên B, nội dung và đặt tên dạng PLHD / HD rõ ràng.\n"
                "• Biên bản làm việc / Nghiệm thu: trích xuất chính xác ngày lập biên bản, các bên (Ban - VPB - Nhà thầu...) và tóm tắt.\n"
                "• Giữ nguyên các trường bạn đã bấm Khóa (LOCK).\n\n"
                "Sau khi quét xong, bạn có thể sang mục 'Đổi tên & Lưu trữ' → 'Chọn nhanh [✓]' → 'HĐ / PLHĐ / Biên bản' để điều chỉnh lại tên tệp hàng loạt.\n\n"
                "Bạn muốn bắt đầu quét ngay không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return []
        self.high_dpi_ai_extract_requested.emit(ids)
        return ids

    # ------------------------------------------------------------------
    # Queue right-click context menu
    # ------------------------------------------------------------------
    def _context_target_docs(self, row: int) -> list[DocumentRecord]:
        """Return checked documents across all pages, or the right-clicked queue item."""
        checked = self.checked_document_ids()
        if checked:
            by_id = {int(d.id): d for d in self._queue if d.id is not None}
            docs: list[DocumentRecord] = []
            for did in checked:
                rec = by_id.get(int(did))
                if rec is None:
                    rec = self.doc_service.doc_repo.get_by_id(int(did))
                if rec is not None:
                    docs.append(rec)
            if docs:
                return docs
        if 0 <= row < len(self._queue):
            return [self._queue[row]]
        return []

    def _show_queue_context_menu(self, pos: object) -> None:
        item = self.list_queue.itemAt(pos)  # type: ignore[arg-type]
        if item is None:
            return
        row = self.list_queue.row(item)
        if not (0 <= row < len(self._queue)):
            return
        doc = self._queue[row]
        targets = self._context_target_docs(row)
        target_ids = [int(d.id) for d in targets if d.id is not None]
        target_paths = [d.file_path for d in targets if d.file_path]
        n_sel = len(targets)

        menu = QMenu(self)
        act_adhoc = menu.addAction(
            f"✨ Rà soát, trích xuất lại & Đề xuất đổi tên ({n_sel} tệp)..."
        )
        act_ai = menu.addAction(f"🤖 Trích xuất lại AI ({n_sel} hồ sơ)")
        act_high_dpi = menu.addAction(f"🔬 Scan nét Tr.1 AI ({n_sel} hồ sơ)")
        act_verify = menu.addAction(f"✓ Duyệt đạt ({n_sel} hồ sơ)")
        menu.addSeparator()
        is_chk = item.checkState() == Qt.CheckState.Checked
        act_toggle = menu.addAction("☐ Bỏ tích hồ sơ này" if is_chk else "☑ Tích chọn hồ sơ này")
        menu.addSeparator()
        act_open_dir = menu.addAction("📂 Mở tại nguồn (Windows Explorer)")
        act_open_pdf = menu.addAction("📄 Mở file PDF")

        chosen = menu.exec(self.list_queue.viewport().mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen is None:
            return
        if chosen == act_adhoc and target_paths:
            self.adhoc_rename_requested.emit(target_paths)
        elif chosen == act_ai and target_ids:
            self.ai_extract_requested.emit(target_ids)
        elif chosen == act_high_dpi and target_ids:
            self.high_dpi_ai_extract_requested.emit(target_ids)
        elif chosen == act_verify and target_ids:
            if self.checked_document_ids():
                self._mark_verified()
            else:
                self.review_service.mark_verified_batch(target_ids)
                self.status_message.emit(f"✓ Đã duyệt đạt {len(target_ids)} hồ sơ.")
                self.review_updated.emit()
                self.reload()
        elif chosen == act_toggle:
            item.setCheckState(
                Qt.CheckState.Unchecked if is_chk else Qt.CheckState.Checked
            )
        elif chosen == act_open_dir:
            ok, msg = self.doc_service.open_containing_folder(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở thư mục", msg)
        elif chosen == act_open_pdf:
            ok, msg = self.doc_service.open_pdf_external(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở PDF", msg)
