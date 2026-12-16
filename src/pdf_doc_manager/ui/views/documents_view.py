"""Document Catalog screen with 13 columns, async QThreadPool loading, 100-row cap, and pagination."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import (
    DocumentFilter,
    DocumentService,
    RenamePreviewItem,
)
from pdf_doc_manager.application.duplicate_service import DuplicateService
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.ui.external_ai_transfer import (
    build_ai_prompt_context,
    copy_file_paths_to_clipboard,
    copy_files_to_clipboard,
    open_external_ai_with_files,
)
from pdf_doc_manager.ui.labels_vi import (
    PDF_TYPE_LABELS,
    REVIEW_STATUS_LABELS,
    SYNC_STATE_LABELS,
)
from pdf_doc_manager.ui.models.document_table_model import DocumentTableModel
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox
from pdf_doc_manager.ui.widgets.flow_layout import FlowLayout
from pdf_doc_manager.ui.widgets.pdf_viewer import LruPdfPageImageCache, PdfViewerWidget
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class RenamePreviewDialog(QDialog):
    """Modal dialog previewing `Tên cũ/gốc -> Tên đề xuất chuẩn` before applying standardized file renames."""

    def __init__(
        self,
        preview_items: list[RenamePreviewItem],
        parent: QWidget | None = None,
        *,
        is_recommendation: bool = False,
    ) -> None:
        super().__init__(parent)
        self.preview_items = list(preview_items)
        self.is_recommendation = bool(is_recommendation)
        self.setWindowTitle(
            "Kiến nghị đổi tên file chuẩn"
            if self.is_recommendation
            else "Xem trước Đổi tên file chuẩn"
        )
        self.resize(900, 480)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        ready_cnt = sum(1 for it in self.preview_items if it.will_rename)
        skip_cnt = len(self.preview_items) - ready_cnt

        lead_line = (
            "<b>💡 Kiến nghị đổi tên file cho văn bản mới phát hiện:</b><br>"
            if self.is_recommendation
            else ""
        )
        lbl_info = QLabel(
            f"{lead_line}"
            f"<b>Quy ước chuẩn:</b> <code>[YYYY-MM-DD]_[LoaiVB]_[SoVB]_[TrichYeuKhongDau].[ext]</code><br>"
            f"• Sẵn sàng đổi tên: <b>{ready_cnt}</b> tệp &nbsp;|&nbsp; "
            f"Giữ nguyên / đã đúng chuẩn (chống trùng lặp): <b>{skip_cnt}</b> tệp."
        )
        lbl_info.setWordWrap(True)
        lbl_info.setTextFormat(Qt.TextFormat.RichText)
        lbl_info.setStyleSheet("color: #1E293B;")
        root.addWidget(lbl_info)

        self.tbl_preview = QTableWidget(len(self.preview_items), 3)
        self.tbl_preview.setHorizontalHeaderLabels(
            [
                "Tên gốc (Hiện tại)" if self.is_recommendation else "Tên cũ (Hiện tại)",
                "Tên đề xuất chuẩn" if self.is_recommendation else "Tên mới (Chuẩn hóa)",
                "Trạng thái / Ghi chú",
            ]
        )
        self.tbl_preview.setAlternatingRowColors(True)
        self.tbl_preview.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_preview.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_preview.verticalHeader().setVisible(False)
        hdr = self.tbl_preview.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)

        for r, item in enumerate(self.preview_items):
            arrow_new = f"→ {item.new_name}" if item.will_rename else item.new_name
            cells = [item.old_name, arrow_new, item.reason]
            for c, val in enumerate(cells):
                tw = QTableWidgetItem(val)
                tw.setToolTip(val)
                self.tbl_preview.setItem(r, c, tw)
        root.addWidget(self.tbl_preview, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        confirm_label = (
            f"Duyệt đổi tên ({ready_cnt} tệp)"
            if self.is_recommendation
            else f"Thực hiện đổi tên ({ready_cnt} tệp)"
        )
        cancel_label = "Bỏ qua" if self.is_recommendation else "Đóng / Hủy"
        self.btn_confirm = QPushButton(confirm_label)
        self.btn_confirm.setProperty("primary", True)
        self.btn_confirm.setEnabled(ready_cnt > 0)
        self.btn_cancel = QPushButton(cancel_label)
        btn_row.addWidget(self.btn_confirm)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

        self.btn_confirm.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)


class DocumentsView(QWidget):
    """Primary Document Catalog screen backed by non-blocking QThreadPool SQLite queries."""

    MAX_PAGE_SIZE = MAX_UI_BATCH_ROWS

    document_activated = Signal(int)
    ocr_requested = Signal(list)
    extract_requested = Signal(list)
    high_dpi_ai_extract_requested = Signal(list)
    adhoc_rename_requested = Signal(list)
    delete_requested = Signal(list)
    rename_requested = Signal(list)
    summarize_requested = Signal(list)
    requeue_ai_requested = Signal(list)
    open_rename_recommendation_requested = Signal()
    dismiss_rename_recommendation_requested = Signal()
    export_excel_requested = Signal()
    open_duplicates_requested = Signal()
    status_message = Signal(str)
    data_loaded = Signal()

    def __init__(
        self,
        doc_service: DocumentService,
        parent: QWidget | None = None,
        *,
        page_cache: LruPdfPageImageCache | None = None,
        duplicate_service: DuplicateService | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.duplicate_service = duplicate_service or DuplicateService(doc_service.db)
        self._task_slot = UiTaskSlot(self)
        self._page = 1
        self._page_size = self.MAX_PAGE_SIZE
        self._total = 0
        self._sort_by = "first_seen_at"
        self._sort_desc = True
        self._filter_options_dirty = True
        self._pending_preset: dict[str, object] | None = None
        self._scope_folder_id: int | None = None
        self._scope_folder_ids: list[int] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header + Unified FTS5 Full-Text & Metadata Search Bar
        hdr = QHBoxLayout()
        lbl_title = QLabel("Danh mục & Tìm kiếm FTS5")
        lbl_title.setStyleSheet("font-size: 13.5pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl_title)
        hdr.addSpacing(8)

        self.cmb_search_scope = QComboBox()
        self.cmb_search_scope.addItem("Số VB + Nội dung", "ALL")
        self.cmb_search_scope.addItem("Chỉ Số VB", "DOC_NUMBER")
        self.cmb_search_scope.addItem("Chỉ Nội dung", "CONTENT")
        self.cmb_search_scope.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.cmb_search_scope.setToolTip(
            "Chọn phạm vi tìm nhanh: cả Số VB + Nội dung toàn văn (FTS5), chỉ Số văn bản, hoặc chỉ Nội dung/Trích yếu"
        )

        self.txt_quick = QLineEdit()
        self.txt_quick.setClearButtonEnabled(True)
        self.txt_quick.setPlaceholderText(
            "Gõ Số VB (VD: 1508/PLHĐ) hoặc từ khóa nội dung để tìm tức thì..."
        )
        self.txt_quick.setMinimumWidth(180)
        self.btn_search_fts = QPushButton("🔍 Tìm")
        self.btn_search_fts.setProperty("primary", True)

        self.btn_columns = QToolButton()
        self.btn_columns.setText("Ẩn/hiện cột")
        self.btn_columns.setStyleSheet("QToolButton { padding-right: 18px; }")
        self.btn_columns.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.col_menu = QMenu(self.btn_columns)
        self.btn_columns.setMenu(self.col_menu)

        self.btn_refresh = QPushButton("Làm mới")

        hdr.addWidget(self.cmb_search_scope)
        hdr.addWidget(self.txt_quick, 1)
        hdr.addWidget(self.btn_search_fts)
        hdr.addWidget(self.btn_columns)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        action_wrap = QWidget()
        self.action_bar_layout = FlowLayout(action_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.btn_summarize_ai = QPushButton("✨ Tổng hợp ý chính (AI)")
        self.btn_summarize_ai.setProperty("primary", True)
        self.btn_summarize_ai.setToolTip(
            "Tổng hợp ý chính, yêu cầu/quyết định, thời hạn, độ khẩn và chiều văn bản cho các hồ sơ đã tích chọn [✓]"
        )
        self.btn_extract_selected = QPushButton("🔍 Trích xuất")
        self.btn_extract_selected.setToolTip(
            "Trích xuất lại thông tin (Số VB, Ngày, Loại, Cơ quan, Trích yếu) cho các văn bản đã tích chọn [✓]"
        )
        self.btn_requeue_ai = QPushButton("🔄 Chạy lại AI")
        self.btn_requeue_ai.setToolTip(
            "Đưa các văn bản chỉ mới OCR Offline hoặc bị lỗi API đã tích chọn [✓] vào hàng đợi Chờ AI xử lý lại khi có mạng"
        )
        self.btn_rename_std = QPushButton("Đổi tên file chuẩn")
        self.btn_rename_std.setToolTip(
            "Xem trước Tên cũ -> Tên mới và đổi tên tệp theo chuẩn [YYYY-MM-DD]_[LoaiVB]_[SoVB]_[TrichYeu]"
        )
        self.btn_open_source = QPushButton("📂 Mở nguồn")
        self.btn_open_source.setToolTip(
            "Mở thư mục chứa và bôi đen file PDF gốc trong Windows Explorer (Ctrl+Shift+O)"
        )
        self.btn_send_to_ai = QPushButton("🤖 Copy / Gửi AI")
        self.btn_send_to_ai.setToolTip(
            "Copy file PDF gốc vào Clipboard (Ctrl+Shift+C) để Ctrl+V thẳng vào Gemini, ChatGPT, Claude, NotebookLM, Zalo — hoặc kéo thả trực tiếp dòng từ bảng!"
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
            "📝 Copy thông tin & nội dung VB (Prompt dán hỏi AI)"
        )
        self.act_ai_copy_path = self.send_ai_menu.addAction(
            "🔗 Copy đường dẫn file gốc"
        )
        self.act_ai_open_source = self.send_ai_menu.addAction(
            "📂 Mở tại nguồn (Windows Explorer)"
        )
        self.btn_send_to_ai.setMenu(self.send_ai_menu)

        self.btn_export_excel = QPushButton("📊 Xuất Excel")
        self.btn_duplicates = QPushButton("🧹 Trùng lặp")
        self.btn_duplicates.setToolTip(
            "Phát hiện tệp trùng lặp 100% (SHA-256) và văn bản nghi trùng Số VB + Ngày để đối chiếu và dọn dẹp an toàn"
        )
        self.btn_delete = QPushButton("Xóa khỏi CSDL")
        self.btn_delete.setProperty("danger", True)

        self.cmb_rename_state = QComboBox()
        self.cmb_rename_state.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.cmb_rename_state.addItem("Trạng thái: Tất cả", None)
        self.cmb_rename_state.addItem("● Chưa đổi tên (Mới)", "UNRENAMED")
        self.cmb_rename_state.addItem("⏳ Chưa trích xuất / Chờ AI", "UNEXTRACTED")
        self.cmb_rename_state.addItem("✔ Đã đổi tên chuẩn", "RENAMED")
        self.cmb_rename_state.setToolTip(
            "Lọc nhanh văn bản mới chưa đổi tên (đậm xanh), chưa trích xuất/chờ AI (đậm cam), hoặc đã đổi tên chuẩn"
        )

        self.cmb_sort_order = QComboBox()
        self.cmb_sort_order.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        self.cmb_sort_order.addItem("Sắp xếp: Mới phát hiện ↑", ("first_seen_at", True))
        self.cmb_sort_order.addItem("Sắp xếp: Ngày ban hành ↓", ("issue_date", True))
        self.cmb_sort_order.addItem("Sắp xếp: Cập nhật gần nhất", ("updated_at", True))
        self.cmb_sort_order.addItem("Sắp xếp: Tên file A → Z", ("file_name", False))
        self.cmb_sort_order.setToolTip(
            "Mặc định đưa các văn bản vừa mới phát hiện vào thư mục lên trên cùng danh sách."
        )

        for b in (
            self.btn_send_to_ai,
            self.btn_open_source,
            self.btn_summarize_ai,
            self.btn_extract_selected,
            self.btn_requeue_ai,
            self.btn_rename_std,
            self.cmb_rename_state,
            self.cmb_sort_order,
            self.btn_export_excel,
            self.btn_duplicates,
            self.btn_delete,
        ):
            self.action_bar_layout.addWidget(b)
        root.addWidget(action_wrap)

        self.lbl_transfer_toast = QLabel("")
        self.lbl_transfer_toast.setWordWrap(True)
        self.lbl_transfer_toast.setStyleSheet(
            "background-color: #ECFDF5; color: #065F46; border: 1px solid #6EE7B7; "
            "border-radius: 5px; padding: 5px 10px; font-weight: 600;"
        )
        self.lbl_transfer_toast.setVisible(False)
        root.addWidget(self.lbl_transfer_toast)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(lambda: self.lbl_transfer_toast.setVisible(False))

        # Prominent 1-click Rename Recommendation Banner (shown when new non-standard files arrive)
        self._recommended_items: list[RenamePreviewItem] = []
        self.rename_recommend_banner = QFrame()
        self.rename_recommend_banner.setObjectName("RenameRecommendBanner")
        self.rename_recommend_banner.setStyleSheet(
            "QFrame#RenameRecommendBanner {"
            "  background-color: #FFFBEB; border: 1px solid #F59E0B; border-radius: 6px;"
            "}"
        )
        rb_layout = QHBoxLayout(self.rename_recommend_banner)
        rb_layout.setContentsMargins(12, 8, 12, 8)
        rb_layout.setSpacing(10)
        self.lbl_rename_recommend = QLabel("")
        self.lbl_rename_recommend.setWordWrap(True)
        self.lbl_rename_recommend.setStyleSheet("color: #92400E; font-weight: 600;")
        self.btn_review_rename_recommend = QPushButton("Kiến nghị đổi tên ngay")
        self.btn_review_rename_recommend.setProperty("primary", True)
        self.btn_skip_rename_recommend = QPushButton("Bỏ qua")
        rb_layout.addWidget(self.lbl_rename_recommend, 1)
        rb_layout.addWidget(self.btn_review_rename_recommend)
        rb_layout.addWidget(self.btn_skip_rename_recommend)
        self.rename_recommend_banner.setVisible(False)
        root.addWidget(self.rename_recommend_banner)

        self.btn_review_rename_recommend.clicked.connect(
            self.open_rename_recommendation_requested.emit
        )
        self.btn_skip_rename_recommend.clicked.connect(
            self.dismiss_rename_recommendation_requested.emit
        )

        # Multi-criteria Filter Box folded inside a CollapsibleBox (collapsed by default to maximize PDF preview + table height)
        self.filter_collapsible = CollapsibleBox(
            "Bộ lọc nâng cao (Dự án, Loại VB, Cơ quan, Người ký, Nhóm hồ sơ, Ngày, OCR/Drive)",
            collapsed=True,
        )
        self.filter_box = QWidget()
        fg = QGridLayout(self.filter_box)
        fg.setContentsMargins(0, 0, 0, 0)
        fg.setSpacing(6)

        self.cmb_project = QComboBox()
        self.cmb_doc_type = QComboBox()
        self.cmb_issuer = QComboBox()
        self.cmb_signer = QComboBox()
        self.cmb_group = QComboBox()
        self.cmb_review = QComboBox()
        self.cmb_pdf_type = QComboBox()
        self.cmb_ocr_state = QComboBox()
        self.cmb_folder = QComboBox()
        self.cmb_sync = QComboBox()
        self.txt_date_from = QLineEdit()
        self.txt_date_from.setPlaceholderText("Từ ngày (YYYY-MM-DD)")
        self.txt_date_to = QLineEdit()
        self.txt_date_to.setPlaceholderText("Đến ngày (YYYY-MM-DD)")

        for c in (
            self.cmb_project,
            self.cmb_doc_type,
            self.cmb_issuer,
            self.cmb_signer,
            self.cmb_group,
            self.cmb_review,
            self.cmb_pdf_type,
            self.cmb_ocr_state,
            self.cmb_folder,
            self.cmb_sync,
        ):
            c.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            c.setMinimumContentsLength(10)
            c.setMinimumWidth(85)
        self.txt_date_from.setMinimumWidth(80)
        self.txt_date_to.setMinimumWidth(80)

        fg.addWidget(QLabel("Dự án:"), 0, 0)
        fg.addWidget(self.cmb_project, 0, 1)
        fg.addWidget(QLabel("Loại VB:"), 0, 2)
        fg.addWidget(self.cmb_doc_type, 0, 3)
        fg.addWidget(QLabel("Cơ quan:"), 0, 4)
        fg.addWidget(self.cmb_issuer, 0, 5)
        fg.addWidget(QLabel("Người ký:"), 0, 6)
        fg.addWidget(self.cmb_signer, 0, 7)

        fg.addWidget(QLabel("Nhóm hồ sơ:"), 1, 0)
        fg.addWidget(self.cmb_group, 1, 1)
        fg.addWidget(QLabel("Rà soát:"), 1, 2)
        fg.addWidget(self.cmb_review, 1, 3)
        fg.addWidget(QLabel("Loại PDF:"), 1, 4)
        fg.addWidget(self.cmb_pdf_type, 1, 5)
        fg.addWidget(QLabel("Trạng thái OCR:"), 1, 6)
        fg.addWidget(self.cmb_ocr_state, 1, 7)

        fg.addWidget(QLabel("Thư mục:"), 2, 0)
        fg.addWidget(self.cmb_folder, 2, 1)
        fg.addWidget(QLabel("Google Drive:"), 2, 2)
        fg.addWidget(self.cmb_sync, 2, 3)
        fg.addWidget(QLabel("Ngày từ:"), 2, 4)
        fg.addWidget(self.txt_date_from, 2, 5)
        fg.addWidget(QLabel("Đến:"), 2, 6)
        fg.addWidget(self.txt_date_to, 2, 7)

        btn_box = QHBoxLayout()
        btn_box.addStretch(1)
        self.btn_apply_filter = QPushButton("Áp dụng")
        self.btn_apply_filter.setProperty("primary", True)
        self.btn_clear_filter = QPushButton("Xóa bộ lọc")
        btn_box.addWidget(self.btn_apply_filter)
        btn_box.addWidget(self.btn_clear_filter)
        fg.addLayout(btn_box, 3, 0, 1, 8)
        self.filter_collapsible.set_content_widget(self.filter_box)
        root.addWidget(self.filter_collapsible)

        # Balanced Horizontal QSplitter: Left (Catalog Table + 100-row Pagination) | Right (Generous PDF Preview >= 340px, >= 45% share)
        self.content_splitter = QSplitter(Qt.Orientation.Horizontal)
        left_pane = QWidget()
        left_v = QVBoxLayout(left_pane)
        left_v.setContentsMargins(0, 0, 0, 0)
        left_v.setSpacing(6)

        # Table View (17 columns)
        self.model = DocumentTableModel(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self.table.setDragEnabled(True)
        self.table.setDragDropMode(QTableView.DragDropMode.DragOnly)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(260)

        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setMinimumSectionSize(40)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for compact_col in (0, 1, 11, 12):
            header.setSectionResizeMode(compact_col, QHeaderView.ResizeMode.ResizeToContents)
        header.sectionClicked.connect(self._on_header_clicked)

        default_widths = {
            2: 130,
            3: 112,
            4: 120,
            5: 185,
            6: 135,
            7: 255,
            8: 190,
            9: 155,
            10: 135,
            13: 240,
            14: 155,
            15: 170,
            16: 240,
        }
        for col, w in default_widths.items():
            self.table.setColumnWidth(col, w)

        self._init_column_menu()
        self.lbl_color_legend = QLabel(
            "<span style='color:#1D4ED8;font-weight:700;'>● Đậm xanh</span>: Chưa đổi tên &nbsp;·&nbsp; "
            "<span style='color:#9A3412;font-weight:700;'>⏳ Đậm cam</span>: Chưa trích xuất/Chờ AI &nbsp;·&nbsp; "
            "<span style='color:#475569;'>Kéo thả dòng hoặc Ctrl+Shift+C để dán file PDF vào Gemini / ChatGPT</span>"
        )
        self.lbl_color_legend.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_color_legend.setWordWrap(True)
        self.lbl_color_legend.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_color_legend.setStyleSheet("font-size: 8.5pt; color: #475569; padding: 1px 2px;")
        left_v.addWidget(self.lbl_color_legend)
        left_v.addWidget(self.table, 1)

        self.content_splitter.addWidget(left_pane)

        # Right Pane: Generous Embedded PDF Preview (minimumHeight >= 340px, >= 45% splitter share)
        self.pdf_viewer = PdfViewerWidget(self.doc_service, page_cache=page_cache)
        self.pdf_viewer.setMinimumHeight(340)
        self.pdf_viewer.setMinimumWidth(340)
        self.content_splitter.addWidget(self.pdf_viewer)
        self.content_splitter.setStretchFactor(0, 53)
        self.content_splitter.setStretchFactor(1, 47)
        self.content_splitter.setSizes([570, 500])
        root.addWidget(self.content_splitter, 1)

        # Full-width single-row pagination bar (capped at 100 rows per batch, zero wrapping at 1280x720)
        pag_wrap = QWidget()
        pag = QHBoxLayout(pag_wrap)
        pag.setContentsMargins(0, 2, 0, 0)
        pag.setSpacing(6)
        self.btn_check_all = QPushButton("Chọn nhanh [✓]")
        self.btn_check_all.setToolTip(
            "Tích chọn nhanh văn bản chưa đổi tên, chưa trích xuất / chờ AI, hoặc toàn bộ trang hiện tại"
        )
        self.quick_select_menu = QMenu(self.btn_check_all)
        self.act_check_unrenamed = self.quick_select_menu.addAction(
            "● Chọn VB chưa đổi tên (trang này)"
        )
        self.act_check_unextracted = self.quick_select_menu.addAction(
            "⏳ Chọn VB chưa trích xuất / chờ AI (trang này)"
        )
        self.act_check_contracts_minutes = self.quick_select_menu.addAction(
            "📋 Chọn HĐ / PLHĐ / Biên bản (trang này)"
        )
        self.quick_select_menu.addSeparator()
        self.act_check_all_page = self.quick_select_menu.addAction(
            "✓ Chọn tất cả (trang này)"
        )
        self.act_uncheck_all_page = self.quick_select_menu.addAction("✗ Bỏ chọn tất cả")
        self.btn_check_all.setMenu(self.quick_select_menu)
        self.btn_uncheck_all = QPushButton("Bỏ chọn")
        self.lbl_count = QLabel("Tổng: 0 văn bản")
        self.cmb_page_size = QComboBox()
        for sz in (50, 100):
            self.cmb_page_size.addItem(str(sz), sz)
        self.cmb_page_size.setCurrentIndex(1)
        self.btn_prev_page = QPushButton("◀ Trước")
        self.lbl_page = QLabel("Trang 1 / 1")
        self.btn_next_page = QPushButton("Sau ▶")
        pag.addWidget(self.btn_check_all)
        pag.addWidget(self.btn_uncheck_all)
        pag.addSpacing(8)
        pag.addWidget(self.lbl_count)
        pag.addStretch(1)
        pag.addWidget(QLabel("Dòng/trang:"))
        pag.addWidget(self.cmb_page_size)
        pag.addWidget(self.btn_prev_page)
        pag.addWidget(self.lbl_page)
        pag.addWidget(self.btn_next_page)
        root.addWidget(pag_wrap)

        # Connect signals
        self.btn_search_fts.clicked.connect(self._on_apply_filters)
        self.btn_summarize_ai.clicked.connect(self._on_summarize_ai_clicked)
        self.btn_extract_selected.clicked.connect(self._on_extract_selected_clicked)
        self.btn_requeue_ai.clicked.connect(self._on_requeue_ai_clicked)
        self.act_check_unrenamed.triggered.connect(self.model.select_unrenamed)
        self.act_check_unextracted.triggered.connect(self.model.select_unextracted)
        self.act_check_contracts_minutes.triggered.connect(
            self.model.select_contracts_and_minutes
        )
        self.act_check_all_page.triggered.connect(lambda: self.model.set_all_checked(True))
        self.act_uncheck_all_page.triggered.connect(lambda: self.model.set_all_checked(False))
        self.btn_uncheck_all.clicked.connect(lambda: self.model.set_all_checked(False))
        self.model.checked_changed.connect(self._on_checked_count_changed)
        self.btn_rename_std.clicked.connect(self._on_rename_std_clicked)
        self.cmb_rename_state.currentIndexChanged.connect(self._on_apply_filters)
        self.cmb_sort_order.currentIndexChanged.connect(self._on_sort_combo_changed)
        self.btn_open_source.clicked.connect(self._on_open_source_clicked)
        self.act_ai_copy_file.triggered.connect(self.copy_selected_files_to_clipboard)
        self.act_ai_open_gemini.triggered.connect(lambda: self.send_selected_to_external_ai("gemini"))
        self.act_ai_open_chatgpt.triggered.connect(lambda: self.send_selected_to_external_ai("chatgpt"))
        self.act_ai_open_notebooklm.triggered.connect(lambda: self.send_selected_to_external_ai("notebooklm"))
        self.act_ai_open_claude.triggered.connect(lambda: self.send_selected_to_external_ai("claude"))
        self.act_ai_copy_prompt.triggered.connect(self.copy_selected_ai_prompt_to_clipboard)
        self.act_ai_copy_path.triggered.connect(self.copy_selected_paths_to_clipboard)
        self.act_ai_open_source.triggered.connect(self._on_open_source_clicked)

        self._shortcut_copy_files = QShortcut(QKeySequence("Ctrl+Shift+C"), self)
        self._shortcut_copy_files.activated.connect(self.copy_selected_files_to_clipboard)
        self._shortcut_open_source = QShortcut(QKeySequence("Ctrl+Shift+O"), self)
        self._shortcut_open_source.activated.connect(self._on_open_source_clicked)

        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(260)
        self._search_debounce.timeout.connect(self._on_apply_filters)
        self.txt_quick.textEdited.connect(lambda _txt: self._search_debounce.start())
        self.txt_quick.textChanged.connect(
            lambda txt: self._search_debounce.start() if txt == "" else None
        )
        self.cmb_search_scope.currentIndexChanged.connect(self._on_apply_filters)

        self.btn_export_excel.clicked.connect(self.export_excel_requested.emit)
        self.btn_duplicates.clicked.connect(self.open_duplicates_requested.emit)
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        self.btn_refresh.clicked.connect(self._on_manual_refresh)
        self.btn_apply_filter.clicked.connect(self._on_apply_filters)
        self.btn_clear_filter.clicked.connect(self.clear_filters)
        self.txt_quick.returnPressed.connect(self._on_apply_filters)
        self.cmb_page_size.currentIndexChanged.connect(self._on_page_size_changed)
        self.btn_prev_page.clicked.connect(self._prev_page)
        self.btn_next_page.clicked.connect(self._next_page)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.clicked.connect(self._on_row_clicked)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        self._populate_static_combos()
        install_wheel_guard(self)

    def is_loading(self) -> bool:
        return self._task_slot.is_loading() or self.pdf_viewer.is_rendering()

    def run_query(self, query: str) -> None:
        """Execute a unified FTS5 full-text + metadata search directly inside Danh mục văn bản."""
        self.txt_quick.setText((query or "").strip())
        self._pending_preset = None
        self._page = 1
        self.reload(refresh_filters=False)

    run_fts_query = run_query

    def _on_row_clicked(self, index: object) -> None:
        row = getattr(index, "row", lambda: -1)()
        doc = self.model.document_at(row)
        if doc is not None and doc.id is not None:
            self.pdf_viewer.load_document(doc.id, doc.file_path, doc.page_count, page=1)

    def mark_filter_options_dirty(self) -> None:
        self._filter_options_dirty = True

    def set_scope_folder_ids(self, folder_ids: list[int] | tuple[int, ...] | None) -> None:
        """Apply global top-bar Unified Project multi-folder scope dynamically without rescanning."""
        clean = [int(fid) for fid in dict.fromkeys(folder_ids or []) if fid is not None]
        self._scope_folder_ids = clean
        self._scope_folder_id = clean[0] if len(clean) == 1 else None
        if len(clean) == 1:
            idx = self.cmb_folder.findData(clean[0])
            if idx >= 0:
                self.cmb_folder.blockSignals(True)
                self.cmb_folder.setCurrentIndex(idx)
                self.cmb_folder.blockSignals(False)
        else:
            self.cmb_folder.blockSignals(True)
            self.cmb_folder.setCurrentIndex(0)
            self.cmb_folder.blockSignals(False)
        self._page = 1

    def set_scope_folder_id(self, folder_id: int | None) -> None:
        """Apply global top-bar Project/Folder scope dynamically without rescanning."""
        self.set_scope_folder_ids([int(folder_id)] if folder_id is not None else None)

    def set_rename_recommendations(self, items: list[RenamePreviewItem]) -> None:
        """Show or hide the 1-click rename recommendation banner for newly detected files."""
        actionable = [it for it in items if it.will_rename]
        self._recommended_items = actionable
        if not actionable:
            self.rename_recommend_banner.setVisible(False)
            self.lbl_rename_recommend.clear()
            return
        sample = actionable[0]
        preview_hint = f" (VD: {sample.old_name} → {sample.new_name})"
        self.lbl_rename_recommend.setText(
            f"💡 Phát hiện {len(actionable)} văn bản mới chưa đạt chuẩn tên file{preview_hint}."
        )
        self.btn_review_rename_recommend.setText(
            f"Kiến nghị đổi tên ({len(actionable)} tệp)"
        )
        self.rename_recommend_banner.setVisible(True)

    def clear_rename_recommendations(self) -> None:
        self.set_rename_recommendations([])

    def set_duplicate_badge_count(self, exact_redundant: int, similar_groups: int = 0) -> None:
        """Update the toolbar Duplicate Finder button badge with live counts."""
        exact_n = max(0, int(exact_redundant or 0))
        sim_n = max(0, int(similar_groups or 0))
        if exact_n > 0:
            self.btn_duplicates.setText(f"🧹 Trùng lặp ({exact_n})")
            self.btn_duplicates.setToolTip(
                f"Phát hiện {exact_n} tệp trùng y hệt 100% (SHA-256) và {sim_n} nhóm nghi trùng Số VB + Ngày. "
                "Bấm để đối chiếu PDF và dọn dẹp an toàn vào Thùng rác."
            )
        elif sim_n > 0:
            self.btn_duplicates.setText(f"🧹 Trùng lặp ({sim_n} nghi trùng)")
            self.btn_duplicates.setToolTip(
                f"Có {sim_n} nhóm văn bản cùng Số VB + Ngày nhưng khác file. Bấm để xem PDF đối chiếu."
            )
        else:
            self.btn_duplicates.setText("🧹 Trùng lặp")
            self.btn_duplicates.setToolTip(
                "Phát hiện tệp trùng lặp 100% (SHA-256) và văn bản nghi trùng Số VB + Ngày để đối chiếu và dọn dẹp an toàn"
            )

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()
        self.pdf_viewer.shutdown_async()

    def _init_column_menu(self) -> None:
        self.col_menu.clear()
        for idx, title in enumerate(DocumentTableModel.HEADERS):
            act = QAction(title, self.col_menu)
            act.setCheckable(True)
            act.setChecked(True)
            act.toggled.connect(lambda checked, c=idx: self.table.setColumnHidden(c, not checked))
            self.col_menu.addAction(act)

    def _populate_static_combos(self) -> None:
        self.cmb_review.clear()
        self.cmb_review.addItem("Tất cả trạng thái", None)
        for k, label in REVIEW_STATUS_LABELS.items():
            self.cmb_review.addItem(label, k)

        self.cmb_pdf_type.clear()
        self.cmb_pdf_type.addItem("Tất cả loại PDF", None)
        for k, label in PDF_TYPE_LABELS.items():
            self.cmb_pdf_type.addItem(label, k)

        self.cmb_ocr_state.clear()
        self.cmb_ocr_state.addItem("Tất cả OCR / AI", None)
        self.cmb_ocr_state.addItem("⏳ Chờ AI (Offline)", "PENDING_AI")
        self.cmb_ocr_state.addItem("Chỉ mới OCR Offline", "OCR_FALLBACK")
        self.cmb_ocr_state.addItem("Lỗi AI cần chạy lại", "FAILED_AI")
        self.cmb_ocr_state.addItem("Đã chạy OCR", "OCR_DONE")
        self.cmb_ocr_state.addItem("Cần chạy OCR", "NEEDS_OCR")
        self.cmb_ocr_state.addItem("Không cần OCR", "NO_OCR")

        self.cmb_sync.clear()
        self.cmb_sync.addItem("Tất cả trạng thái Drive", None)
        for k, label in SYNC_STATE_LABELS.items():
            self.cmb_sync.addItem(label, k)

    def _apply_filter_options_dict(self, opts: dict[str, Any]) -> None:
        def _refill(cmb: QComboBox, all_label: str, items: list[tuple[str, object]]) -> None:
            cur = cmb.currentData()
            cmb.blockSignals(True)
            cmb.clear()
            cmb.addItem(all_label, None)
            for label, data in items:
                cmb.addItem(label, data)
            idx = cmb.findData(cur)
            if idx >= 0:
                cmb.setCurrentIndex(idx)
            cmb.blockSignals(False)

        with suspend_widget_updates(self.filter_box):
            _refill(
                self.cmb_project,
                "Tất cả dự án",
                [("Chưa gán dự án", -1)]
                + [(f"{p.code} — {p.name}", p.id) for p in opts["projects"]],
            )
            _refill(
                self.cmb_doc_type,
                "Tất cả loại VB",
                [(v, v) for v in opts["doc_type"]],
            )
            _refill(
                self.cmb_issuer,
                "Tất cả cơ quan",
                [(v, v) for v in opts["issuer_name"]],
            )
            _refill(
                self.cmb_signer,
                "Tất cả người ký",
                [(v, v) for v in opts["signer_name"]],
            )
            _refill(
                self.cmb_group,
                "Tất cả nhóm hồ sơ",
                [(v, v) for v in opts["document_group"]],
            )
            _refill(
                self.cmb_folder,
                "Tất cả thư mục",
                [(f.effective_project_label, f.id) for f in opts["folders"]],
            )
            if self._scope_folder_id is not None:
                idx_sc = self.cmb_folder.findData(self._scope_folder_id)
                if idx_sc >= 0:
                    self.cmb_folder.blockSignals(True)
                    self.cmb_folder.setCurrentIndex(idx_sc)
                    self.cmb_folder.blockSignals(False)
        self._filter_options_dirty = False

    def refresh_filter_options(self) -> None:
        opts = self.doc_service.get_filter_options()
        self._apply_filter_options_dict(opts)

    def current_sort(self) -> tuple[str, bool]:
        return self._sort_by, self._sort_desc

    def current_filter(self) -> DocumentFilter:
        preset = self._pending_preset
        if preset is not None:
            preset_fids = preset.get("folder_ids")
            preset_fid = preset.get("folder_id")
            if isinstance(preset_fids, (list, tuple)) and preset_fids:
                eff_fids = [int(x) for x in preset_fids if x is not None]
                eff_fid = None
            elif preset_fid is not None:
                eff_fids = []
                eff_fid = int(preset_fid)  # type: ignore[arg-type]
            elif self._scope_folder_ids:
                eff_fids = list(self._scope_folder_ids)
                eff_fid = None
            else:
                eff_fids = []
                eff_fid = self._scope_folder_id
            return DocumentFilter(
                project_id=preset.get("project_id"),  # type: ignore[arg-type]
                doc_type=preset.get("doc_type"),  # type: ignore[arg-type]
                issuer_name=preset.get("issuer_name"),  # type: ignore[arg-type]
                signer_name=preset.get("signer_name"),  # type: ignore[arg-type]
                document_group=preset.get("document_group"),  # type: ignore[arg-type]
                review_status=preset.get("review_status"),  # type: ignore[arg-type]
                pdf_type=preset.get("pdf_type"),  # type: ignore[arg-type]
                ocr_state=preset.get("ocr_state"),  # type: ignore[arg-type]
                folder_id=eff_fid,
                folder_ids=eff_fids,
                file_sync_state=preset.get("file_sync_state"),  # type: ignore[arg-type]
                urgency_level=preset.get("urgency_level"),  # type: ignore[arg-type]
                reply_status=preset.get("reply_status"),  # type: ignore[arg-type]
                rename_status=preset.get("rename_status"),  # type: ignore[arg-type]
                date_from=self.txt_date_from.text().strip() or None,
                date_to=self.txt_date_to.text().strip() or None,
                quick_search=str(preset.get("quick_search") or "").strip() or None,
            )
        manual_fid = self.cmb_folder.currentData()
        if manual_fid is not None:
            eff_folder_id = int(manual_fid)
            eff_folder_ids: list[int] = []
        elif self._scope_folder_ids:
            eff_folder_id = None
            eff_folder_ids = list(self._scope_folder_ids)
        else:
            eff_folder_id = self._scope_folder_id
            eff_folder_ids = []
        return DocumentFilter(
            project_id=self.cmb_project.currentData(),
            doc_type=self.cmb_doc_type.currentData(),
            issuer_name=self.cmb_issuer.currentData(),
            signer_name=self.cmb_signer.currentData(),
            document_group=self.cmb_group.currentData(),
            review_status=self.cmb_review.currentData(),
            pdf_type=self.cmb_pdf_type.currentData(),
            ocr_state=self.cmb_ocr_state.currentData(),
            folder_id=eff_folder_id,
            folder_ids=eff_folder_ids,
            file_sync_state=self.cmb_sync.currentData(),
            rename_status=self.cmb_rename_state.currentData(),
            date_from=self.txt_date_from.text().strip() or None,
            date_to=self.txt_date_to.text().strip() or None,
            quick_search=self.txt_quick.text().strip() or None,
            quick_search_scope=str(self.cmb_search_scope.currentData() or "ALL"),
        )

    def clear_filters(self) -> None:
        self._pending_preset = None
        for cmb in (
            self.cmb_project,
            self.cmb_doc_type,
            self.cmb_issuer,
            self.cmb_signer,
            self.cmb_group,
            self.cmb_review,
            self.cmb_pdf_type,
            self.cmb_ocr_state,
            self.cmb_folder,
            self.cmb_sync,
            self.cmb_rename_state,
        ):
            cmb.blockSignals(True)
            cmb.setCurrentIndex(0)
            cmb.blockSignals(False)
        self.txt_date_from.clear()
        self.txt_date_to.clear()
        self.txt_quick.blockSignals(True)
        self.txt_quick.clear()
        self.txt_quick.blockSignals(False)
        self._search_debounce.stop()
        self.cmb_search_scope.blockSignals(True)
        self.cmb_search_scope.setCurrentIndex(0)
        self.cmb_search_scope.blockSignals(False)
        self._page = 1
        self.reload(refresh_filters=False)

    def _select_preset_on_combos(self, preset: dict[str, object]) -> None:
        def _select(cmb: QComboBox, val: object) -> None:
            if val is None:
                return
            idx = cmb.findData(val)
            if idx >= 0:
                cmb.blockSignals(True)
                cmb.setCurrentIndex(idx)
                cmb.blockSignals(False)

        _select(self.cmb_project, preset.get("project_id"))
        _select(self.cmb_doc_type, preset.get("doc_type"))
        _select(self.cmb_issuer, preset.get("issuer_name"))
        _select(self.cmb_group, preset.get("document_group"))
        _select(self.cmb_review, preset.get("review_status"))
        _select(self.cmb_pdf_type, preset.get("pdf_type"))
        _select(self.cmb_ocr_state, preset.get("ocr_state"))
        _select(self.cmb_folder, preset.get("folder_id"))
        _select(self.cmb_sync, preset.get("file_sync_state"))
        _select(self.cmb_rename_state, preset.get("rename_status"))

    def apply_preset_filter(self, preset: dict[str, object]) -> None:
        for cmb in (
            self.cmb_project,
            self.cmb_doc_type,
            self.cmb_issuer,
            self.cmb_signer,
            self.cmb_group,
            self.cmb_review,
            self.cmb_pdf_type,
            self.cmb_ocr_state,
            self.cmb_folder,
            self.cmb_sync,
            self.cmb_rename_state,
        ):
            cmb.blockSignals(True)
            cmb.setCurrentIndex(0)
            cmb.blockSignals(False)
        self.txt_quick.setText(str(preset.get("quick_search") or ""))
        self._pending_preset = dict(preset)
        self._select_preset_on_combos(preset)
        self._page = 1
        self.reload(refresh_filters=True)

    def _on_manual_refresh(self) -> None:
        self._filter_options_dirty = True
        self.reload(refresh_filters=True)

    def reload(self, *, refresh_filters: bool | None = None) -> None:
        """Load filter options and up to 100 catalog rows asynchronously on QThreadPool."""
        effective_page_size = max(1, min(self.MAX_PAGE_SIZE, int(self._page_size or self.MAX_PAGE_SIZE)))
        self._page_size = effective_page_size
        req_page = max(1, int(self._page))
        req_sort_by = self._sort_by
        req_sort_desc = self._sort_desc
        req_filter = self.current_filter()
        req_preset = dict(self._pending_preset) if self._pending_preset is not None else None
        need_opts = self._filter_options_dirty if refresh_filters is None else bool(refresh_filters)

        def _work() -> tuple[
            dict[str, Any] | None,
            list[DocumentRecord],
            int,
            dict[int, str],
            int,
            tuple[int, int],
            set[int],
        ]:
            opts = self.doc_service.get_filter_options() if need_opts else None
            rows, total, proj_map = self.doc_service.list_documents(
                req_filter,
                page=req_page,
                page_size=effective_page_size,
                sort_by=req_sort_by,
                sort_desc=req_sort_desc,
            )
            total_pages = max(1, (total + effective_page_size - 1) // effective_page_size)
            final_page = min(req_page, total_pages)
            if final_page != req_page:
                rows, total, proj_map = self.doc_service.list_documents(
                    req_filter,
                    page=final_page,
                    page_size=effective_page_size,
                    sort_by=req_sort_by,
                    sort_desc=req_sort_desc,
                )
            dup_scope = (
                list(req_filter.folder_ids)
                if req_filter.folder_ids
                else ([req_filter.folder_id] if req_filter.folder_id is not None else None)
            )
            dup_counts = self.duplicate_service.count_redundant_duplicates(dup_scope)
            renamed_ids = self.doc_service.list_renamed_document_ids(
                [int(r.id) for r in rows if r.id is not None]
            )
            return opts, rows, total, proj_map, final_page, dup_counts, renamed_ids

        def _on_done(
            payload: tuple[
                dict[str, Any] | None,
                list[DocumentRecord],
                int,
                dict[int, str],
                int,
                tuple[int, int],
                set[int],
            ],
        ) -> None:
            opts, rows, total, proj_map, final_page, dup_counts, renamed_ids = payload
            with suspend_widget_updates(self.table):
                if opts is not None:
                    self._apply_filter_options_dict(opts)
                if req_preset is not None:
                    self._select_preset_on_combos(req_preset)
                    self._pending_preset = None
                self._total = total
                self._page = final_page
                total_pages = max(1, (total + effective_page_size - 1) // effective_page_size)
                offset = (final_page - 1) * effective_page_size
                self.model.update_data(
                    rows[: self.MAX_PAGE_SIZE],
                    proj_map,
                    row_offset=offset,
                    renamed_doc_ids=renamed_ids,
                )
                self.lbl_count.setText(f"Tổng: {total} văn bản")
                self.lbl_page.setText(f"Trang {final_page} / {total_pages}")
                self.btn_prev_page.setEnabled(final_page > 1)
                self.btn_next_page.setEnabled(final_page < total_pages)
                self.set_duplicate_badge_count(dup_counts[0], dup_counts[1])
            self.data_loaded.emit()

        self._task_slot.submit(_work, _on_done)

    def _on_apply_filters(self) -> None:
        self._pending_preset = None
        self._page = 1
        self.reload(refresh_filters=False)

    def _on_page_size_changed(self) -> None:
        chosen = int(self.cmb_page_size.currentData() or self.MAX_PAGE_SIZE)
        self._page_size = max(1, min(self.MAX_PAGE_SIZE, chosen))
        self._page = 1
        self.reload(refresh_filters=False)

    def _prev_page(self) -> None:
        if self._page > 1:
            self._page -= 1
            self.reload(refresh_filters=False)

    def _next_page(self) -> None:
        total_pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page < total_pages:
            self._page += 1
            self.reload(refresh_filters=False)

    def _on_sort_combo_changed(self) -> None:
        data = self.cmb_sort_order.currentData()
        if isinstance(data, tuple) and len(data) == 2:
            self._sort_by = str(data[0])
            self._sort_desc = bool(data[1])
            self._page = 1
            self.reload(refresh_filters=False)

    def _on_header_clicked(self, logical_index: int) -> None:
        key = DocumentTableModel.COLUMN_SORT_KEYS.get(logical_index)
        if not key:
            return
        if self._sort_by == key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_by = key
            self._sort_desc = False
        self.table.horizontalHeader().setSortIndicator(
            logical_index,
            Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder,
        )
        self.reload(refresh_filters=False)

    def _on_double_click(self, index: object) -> None:
        row = getattr(index, "row", lambda: -1)()
        doc = self.model.document_at(row)
        if doc and doc.id is not None:
            self.document_activated.emit(doc.id)

    def selected_documents(self) -> list[int]:
        checked = self.model.checked_document_ids()
        if checked:
            return checked
        sel = self.table.selectionModel()
        if sel is None:
            return []
        doc_ids: list[int] = []
        for idx in sel.selectedRows():
            d = self.model.document_at(idx.row())
            if d and d.id is not None:
                doc_ids.append(d.id)
        return doc_ids

    def selected_document_records(self) -> list[DocumentRecord]:
        """Return currently checked `[✓]` DocumentRecords, or highlighted row(s) if none checked."""
        ids = self.selected_documents()
        if not ids:
            return []
        by_id: dict[int, DocumentRecord] = {}
        for r in range(self.model.rowCount()):
            d = self.model.document_at(r)
            if d is not None and d.id is not None:
                by_id[int(d.id)] = d
        return [by_id[i] for i in ids if i in by_id]

    def _show_transfer_feedback(self, message: str, *, ok: bool = True) -> None:
        if ok:
            self.lbl_transfer_toast.setStyleSheet(
                "background-color: #ECFDF5; color: #065F46; border: 1px solid #6EE7B7; "
                "border-radius: 5px; padding: 5px 10px; font-weight: 600;"
            )
        else:
            self.lbl_transfer_toast.setStyleSheet(
                "background-color: #FEF2F2; color: #991B1B; border: 1px solid #FCA5A5; "
                "border-radius: 5px; padding: 5px 10px; font-weight: 600;"
            )
        self.lbl_transfer_toast.setText(message)
        self.lbl_transfer_toast.setVisible(True)
        self._toast_timer.start(5000)
        self.status_message.emit(message)

    def copy_selected_files_to_clipboard(self, docs: list[DocumentRecord] | None = None) -> tuple[bool, int, str]:
        target_docs = docs if docs is not None else self.selected_document_records()
        if not target_docs:
            msg = "Vui lòng chọn hoặc tích [✓] ít nhất 1 văn bản để copy file PDF."
            self._show_transfer_feedback(msg, ok=False)
            return False, 0, msg
        ok, count, msg = copy_files_to_clipboard([d.file_path for d in target_docs])
        self._show_transfer_feedback(msg, ok=ok)
        return ok, count, msg

    def copy_selected_paths_to_clipboard(self, docs: list[DocumentRecord] | None = None) -> tuple[bool, int, str]:
        target_docs = docs if docs is not None else self.selected_document_records()
        if not target_docs:
            msg = "Vui lòng chọn hoặc tích [✓] ít nhất 1 văn bản để copy đường dẫn."
            self._show_transfer_feedback(msg, ok=False)
            return False, 0, msg
        ok, count, msg = copy_file_paths_to_clipboard([d.file_path for d in target_docs])
        self._show_transfer_feedback(msg, ok=ok)
        return ok, count, msg

    def send_selected_to_external_ai(
        self,
        target: str,
        docs: list[DocumentRecord] | None = None,
        *,
        url_opener: Any = None,
    ) -> tuple[bool, int, str]:
        target_docs = docs if docs is not None else self.selected_document_records()
        if not target_docs:
            msg = "Vui lòng chọn hoặc tích [✓] ít nhất 1 văn bản trước khi chuyển sang AI."
            self._show_transfer_feedback(msg, ok=False)
            return False, 0, msg
        ok, count, msg = open_external_ai_with_files(
            target,
            [d.file_path for d in target_docs],
            url_opener=url_opener,
        )
        self._show_transfer_feedback(msg, ok=ok)
        return ok, count, msg

    def copy_selected_ai_prompt_to_clipboard(self, docs: list[DocumentRecord] | None = None) -> tuple[bool, str]:
        target_docs = docs if docs is not None else self.selected_document_records()
        if not target_docs:
            msg = "Vui lòng chọn hoặc tích [✓] ít nhất 1 văn bản để tạo prompt gửi AI."
            self._show_transfer_feedback(msg, ok=False)
            return False, msg
        page_texts: dict[int, str] = {}
        for d in target_docs[:5]:
            if d.id is not None:
                pages = self.doc_service.doc_repo.get_pages(int(d.id))
                txt = "\n".join((p.raw_text or "").strip() for p in pages[:3] if p.raw_text)
                if txt:
                    page_texts[int(d.id)] = txt
        prompt = build_ai_prompt_context(target_docs, page_texts_by_doc=page_texts)
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(prompt)
        msg = f"✅ Đã copy Prompt + thông tin của {len(target_docs)} văn bản — dán vào Gemini / ChatGPT để phân tích ngay!"
        self._show_transfer_feedback(msg, ok=True)
        return True, msg

    def _on_open_source_clicked(self) -> None:
        target_docs = self.selected_document_records()
        if not target_docs:
            self._show_transfer_feedback("Vui lòng chọn một văn bản để mở thư mục chứa.", ok=False)
            return
        ok, msg = self.doc_service.open_containing_folder(target_docs[0].file_path)
        if not ok:
            self._show_transfer_feedback(msg, ok=False)
        else:
            self._show_transfer_feedback(f"📂 Đã mở tại nguồn: {target_docs[0].file_name}", ok=True)

    def _on_checked_count_changed(self, count: int) -> None:
        if count > 0:
            self.btn_send_to_ai.setText(f"🤖 Copy / Gửi AI ({count})")
            self.btn_summarize_ai.setText(f"✨ Tổng hợp ý chính (AI) ({count})")
            self.btn_extract_selected.setText(f"🔍 Trích xuất ({count})")
            self.btn_requeue_ai.setText(f"🔄 Chạy lại AI ({count})")
            self.btn_rename_std.setText(f"Đổi tên file chuẩn ({count})")
        else:
            self.btn_send_to_ai.setText("🤖 Copy / Gửi AI")
            self.btn_summarize_ai.setText("✨ Tổng hợp ý chính (AI)")
            self.btn_extract_selected.setText("🔍 Trích xuất")
            self.btn_requeue_ai.setText("🔄 Chạy lại AI")
            self.btn_rename_std.setText("Đổi tên file chuẩn")

    def _on_extract_selected_clicked(self) -> None:
        target_ids = self.selected_documents()
        if not target_ids:
            QMessageBox.information(
                self,
                "Chưa chọn văn bản",
                "Vui lòng tích chọn [✓] (hoặc dùng 'Chọn nhanh [✓]' → 'Chọn VB chưa trích xuất') trước khi trích xuất.",
            )
            return
        self.extract_requested.emit(target_ids)

    def _on_requeue_ai_clicked(self) -> None:
        target_ids = self.selected_documents()
        if not target_ids:
            QMessageBox.information(
                self,
                "Chưa chọn văn bản",
                "Vui lòng tích chọn [✓] (hoặc chọn dòng) các văn bản OCR-only / bị lỗi để đẩy vào hàng đợi chạy lại AI.",
            )
            return
        self.requeue_ai_requested.emit(target_ids)

    def _on_summarize_ai_clicked(self) -> None:
        target_ids = self.selected_documents()
        if not target_ids:
            QMessageBox.information(
                self,
                "Chưa chọn văn bản",
                "Vui lòng tích chọn [✓] (hoặc chọn dòng) ít nhất 1 văn bản để Tổng hợp ý chính (AI).",
            )
            return
        self.summarize_requested.emit(target_ids)

    def _show_context_menu(self, pos: object) -> None:
        idx = self.table.indexAt(pos)  # type: ignore[arg-type]
        if not idx.isValid():
            return
        doc = self.model.document_at(idx.row())
        if doc is None or doc.id is None:
            return
        selected_ids = self.selected_documents() or [doc.id]
        selected_records = self.selected_document_records() or [doc]
        n_sel = len(selected_records)

        menu = QMenu(self)
        act_copy_files = menu.addAction(
            f"📋 Copy file PDF ({n_sel} file — Ctrl+V vào Gemini / ChatGPT / Zalo)"
        )
        act_send_gemini = menu.addAction(f"✨ Copy file + Mở Gemini ({n_sel} file)")
        act_send_chatgpt = menu.addAction(f"💬 Copy file + Mở ChatGPT ({n_sel} file)")
        act_send_notebooklm = menu.addAction(f"📓 Copy file + Mở NotebookLM ({n_sel} file)")
        act_copy_prompt = menu.addAction(f"📝 Copy Prompt & nội dung hỏi AI ({n_sel} VB)")
        menu.addSeparator()
        act_open_dir = menu.addAction("📂 Mở tại nguồn (Windows Explorer)")
        act_open_pdf = menu.addAction("📄 Mở file PDF")
        act_copy_path = menu.addAction(f"🔗 Copy đường dẫn file ({n_sel} file)")
        act_detail = menu.addAction("Xem chi tiết văn bản")
        menu.addSeparator()
        act_copy_num = menu.addAction("Sao chép Số văn bản")
        act_copy_sum = menu.addAction("Sao chép Trích yếu")
        act_copy_rcpt = menu.addAction("Sao chép Kính gửi")
        menu.addSeparator()
        act_ocr = menu.addAction(f"OCR toàn bộ trang ({len(selected_ids)} văn bản)")
        act_extract = menu.addAction(f"Trích xuất lại metadata ({len(selected_ids)} văn bản)")
        act_high_dpi_ai = menu.addAction(f"🔬 Quét nét Tr.1 AI ({len(selected_ids)} văn bản)")
        act_requeue_ai = menu.addAction(
            f"🔄 Đẩy vào hàng đợi chạy lại AI ({len(selected_ids)} văn bản)"
        )
        act_summarize = menu.addAction(f"✨ Tổng hợp ý chính AI ({len(selected_ids)} văn bản)")
        act_adhoc_rename = menu.addAction(
            f"✏ Rà soát, trích xuất lại & Đề xuất đổi tên ({n_sel} tệp)..."
        )
        act_rename = menu.addAction(f"Đổi tên file chuẩn ({len(selected_ids)} văn bản)")
        menu.addSeparator()
        act_delete = menu.addAction(f"Xóa khỏi CSDL ({len(selected_ids)} văn bản)")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen is None:
            return
        if chosen == act_copy_files:
            self.copy_selected_files_to_clipboard(selected_records)
        elif chosen == act_send_gemini:
            self.send_selected_to_external_ai("gemini", selected_records)
        elif chosen == act_send_chatgpt:
            self.send_selected_to_external_ai("chatgpt", selected_records)
        elif chosen == act_send_notebooklm:
            self.send_selected_to_external_ai("notebooklm", selected_records)
        elif chosen == act_copy_prompt:
            self.copy_selected_ai_prompt_to_clipboard(selected_records)
        elif chosen == act_copy_path:
            self.copy_selected_paths_to_clipboard(selected_records)
        elif chosen == act_detail:
            self.document_activated.emit(doc.id)
        elif chosen == act_open_pdf:
            ok, msg = self.doc_service.open_pdf_external(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở PDF", msg)
        elif chosen == act_open_dir:
            ok, msg = self.doc_service.open_containing_folder(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở thư mục", msg)
            else:
                self._show_transfer_feedback(f"📂 Đã mở tại nguồn: {doc.file_name}", ok=True)
        elif chosen == act_copy_num:
            QApplication.clipboard().setText(doc.doc_number or "")
        elif chosen == act_copy_sum:
            QApplication.clipboard().setText(doc.summary or "")
        elif chosen == act_copy_rcpt:
            QApplication.clipboard().setText(doc.recipients_to or "")
        elif chosen == act_ocr:
            self.ocr_requested.emit(selected_ids)
        elif chosen == act_extract:
            self.extract_requested.emit(selected_ids)
        elif chosen == act_high_dpi_ai:
            self.high_dpi_ai_extract_requested.emit(selected_ids)
        elif chosen == act_requeue_ai:
            self.requeue_ai_requested.emit(selected_ids)
        elif chosen == act_summarize:
            self.summarize_requested.emit(selected_ids)
        elif chosen == act_adhoc_rename:
            paths = [r.file_path for r in selected_records if r.file_path]
            if paths:
                self.adhoc_rename_requested.emit(paths)
        elif chosen == act_rename:
            self.rename_requested.emit(selected_ids)
        elif chosen == act_delete:
            self.delete_requested.emit(selected_ids)

    def current_page_document_ids(self) -> list[int]:
        ids: list[int] = []
        for r in range(self.model.rowCount()):
            d = self.model.document_at(r)
            if d is not None and d.id is not None:
                ids.append(d.id)
        return ids

    def _on_rename_std_clicked(self) -> None:
        target_ids = self.selected_documents() or self.current_page_document_ids()
        if not target_ids:
            QMessageBox.information(
                self,
                "Chưa có tài liệu",
                "Vui lòng chọn ít nhất một tài liệu (hoặc tải danh sách tài liệu) để đổi tên chuẩn.",
            )
            return
        self.rename_requested.emit(target_ids)

    def _on_delete_clicked(self) -> None:
        selected_ids = self.selected_documents()
        if not selected_ids:
            QMessageBox.information(
                self,
                "Chưa chọn tài liệu",
                "Vui lòng chọn ít nhất một tài liệu trong danh sách để xóa khỏi CSDL.",
            )
            return
        self.delete_requested.emit(selected_ids)
