"""Document Detail Dialog with 4 tabs (Metadata, Text, Trace & Confidence, AuditLog) + Read-only PDF Viewer."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentDetailBundle, DocumentService
from pdf_doc_manager.ui.labels_vi import (
    FIELD_LABELS_VI,
    TEXT_SOURCE_LABELS,
    label_pdf_type,
    label_review_status,
    label_sync_state,
    label_warning,
)
from pdf_doc_manager.ui.widgets.pdf_viewer import LruPdfPageImageCache, PdfViewerWidget
from pdf_doc_manager.ui.workers.async_runner import suspend_widget_updates


class DocumentDetailDialog(QDialog):
    """Comprehensive read-only inspection dialog for a single cataloged PDF document."""

    ocr_requested = Signal(int)
    extract_requested = Signal(int)
    delete_requested = Signal(int)

    def __init__(
        self,
        doc_service: DocumentService,
        document_id: int,
        *,
        initial_page: int = 1,
        page_cache: LruPdfPageImageCache | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.document_id = document_id
        self.setWindowTitle(f"Chi tiết văn bản #{document_id}")
        self.resize(1220, 780)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # Top action bar
        top = QHBoxLayout()
        self.lbl_header = QLabel("Đang tải thông tin...")
        self.lbl_header.setStyleSheet("font-size: 11.5pt; font-weight: 700; color: #1B3A5C;")
        top.addWidget(self.lbl_header, 1)

        self.btn_open_folder = QPushButton("Mở thư mục chứa")
        self.btn_ocr = QPushButton("OCR toàn bộ trang")
        self.btn_extract = QPushButton("Trích xuất lại")
        self.btn_delete = QPushButton("Xóa khỏi CSDL")
        self.btn_delete.setProperty("danger", True)
        self.btn_close = QPushButton("Đóng")
        for b in (
            self.btn_open_folder,
            self.btn_ocr,
            self.btn_extract,
            self.btn_delete,
            self.btn_close,
        ):
            top.addWidget(b)
        root.addLayout(top)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        root.addWidget(splitter, 1)

        # Left: 4 Tabs
        self.tabs = QTabWidget()

        # Tab 1: Metadata
        self.tab_meta = QWidget()
        self.meta_form = QFormLayout(self.tab_meta)
        self.meta_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.meta_labels: dict[str, QLabel] = {}
        meta_keys = [
            ("doc_number", "Số văn bản"),
            ("issue_date", "Ngày ban hành"),
            ("doc_type", "Loại văn bản"),
            ("issuer_name", "Cơ quan ban hành"),
            ("signer", "Người ký / Chức vụ"),
            ("summary", "Trích yếu"),
            ("recipients_to", "Kính gửi"),
            ("project_name", "Dự án"),
            ("document_group", "Nhóm hồ sơ"),
            ("page_count", "Số trang"),
            ("file_name", "Tên file"),
            ("file_path", "Đường dẫn"),
            ("sha256", "SHA-256"),
            ("sync_pdf_state", "Trạng thái file / PDF"),
            ("review_status", "Trạng thái rà soát"),
            ("warnings", "Cảnh báo"),
        ]
        for key, title in meta_keys:
            val_lbl = QLabel("—")
            val_lbl.setWordWrap(True)
            val_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.meta_labels[key] = val_lbl
            self.meta_form.addRow(f"<b>{title}:</b>", val_lbl)
        self.tabs.addTab(self.tab_meta, "Thông tin văn bản")

        # Tab 2: Content text (PDF/OCR)
        self.tab_content = QWidget()
        vc = QVBoxLayout(self.tab_content)
        self.txt_content = QPlainTextEdit()
        self.txt_content.setReadOnly(True)
        vc.addWidget(self.txt_content)
        self.tabs.addTab(self.tab_content, "Nội dung PDF/OCR")

        # Tab 3: Field Trace & Confidence
        self.tab_trace = QWidget()
        vt = QVBoxLayout(self.tab_trace)
        vt.addWidget(QLabel("Bấm vào một dòng để nhảy khung PDF sang trang nguồn:"))
        self.tbl_traces = QTableWidget(0, 11)
        self.tbl_traces.setHorizontalHeaderLabels(
            [
                "Trường",
                "Giá trị gốc",
                "Chuẩn hóa",
                "Sửa tay",
                "Phương pháp",
                "Nguồn",
                "Tin cậy",
                "Rule",
                "Trang",
                "Trạng thái",
                "Profile / Ứng viên",
            ]
        )
        self.tbl_traces.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_traces.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_traces.verticalHeader().setVisible(False)
        self.tbl_traces.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        vt.addWidget(self.tbl_traces)
        self.tabs.addTab(self.tab_trace, "Trace && Confidence")

        # Tab 4: Audit Log
        self.tab_audit = QWidget()
        va = QVBoxLayout(self.tab_audit)
        self.tbl_audit = QTableWidget(0, 6)
        self.tbl_audit.setHorizontalHeaderLabels(
            ["Thời gian", "Trường", "Hành động", "Giá trị cũ", "Giá trị mới", "Ghi chú"]
        )
        self.tbl_audit.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_audit.verticalHeader().setVisible(False)
        self.tbl_audit.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        va.addWidget(self.tbl_audit)
        self.tabs.addTab(self.tab_audit, "Lịch sử AuditLog")

        splitter.addWidget(self.tabs)

        # Right: Read-only PDF Viewer (shares 15-page LRU cache)
        self.pdf_viewer = PdfViewerWidget(self.doc_service, page_cache=page_cache)
        splitter.addWidget(self.pdf_viewer)
        splitter.setSizes([600, 600])

        self._bundle: DocumentDetailBundle | None = None
        self.btn_close.clicked.connect(self.accept)
        self.btn_open_folder.clicked.connect(self._open_folder)
        self.btn_ocr.clicked.connect(lambda: self.ocr_requested.emit(self.document_id))
        self.btn_extract.clicked.connect(lambda: self.extract_requested.emit(self.document_id))
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        self.tbl_traces.cellClicked.connect(self._on_trace_clicked)

        self.load_detail(initial_page=initial_page)

    def load_detail(self, *, initial_page: int = 1) -> None:
        bundle = self.doc_service.get_document_detail(self.document_id)
        if bundle is None:
            self.lbl_header.setText(f"Không tìm thấy văn bản #{self.document_id}")
            return
        self._bundle = bundle
        d = bundle.document
        self.lbl_header.setText(f"{d.doc_number or d.file_name} — {d.doc_type or 'Văn bản'}")

        self.meta_labels["doc_number"].setText(d.doc_number or "—")
        self.meta_labels["issue_date"].setText(d.issue_date or "—")
        self.meta_labels["doc_type"].setText(d.doc_type or "—")
        self.meta_labels["issuer_name"].setText(d.issuer_name or "—")
        signer_txt = d.signer_name or "—"
        if d.signer_title:
            signer_txt = f"{signer_txt} ({d.signer_title})"
        self.meta_labels["signer"].setText(signer_txt)
        self.meta_labels["summary"].setText(d.summary or "—")
        self.meta_labels["recipients_to"].setText(d.recipients_to or "—")
        self.meta_labels["project_name"].setText(bundle.project_name or "Chưa gán dự án")
        self.meta_labels["document_group"].setText(d.document_group or "—")
        self.meta_labels["page_count"].setText(str(d.page_count))
        self.meta_labels["file_name"].setText(d.file_name)
        self.meta_labels["file_path"].setText(d.file_path)
        self.meta_labels["sha256"].setText(d.sha256)
        self.meta_labels["sync_pdf_state"].setText(
            f"{label_sync_state(d.file_sync_state.value)} | {label_pdf_type(d.pdf_type.value)}"
        )
        self.meta_labels["review_status"].setText(
            f"{label_review_status(d.review_status.value)} ({int(round(d.overall_confidence * 100))}%)"
        )
        warn_str = ", ".join(label_warning(w) for w in d.review_reasons) if d.review_reasons else "Không có"
        self.meta_labels["warnings"].setText(warn_str)

        # Tab 2: Page contents
        if bundle.pages:
            chunks = []
            for p in bundle.pages:
                src_vi = TEXT_SOURCE_LABELS.get(p.text_source.value, p.text_source.value)
                chunks.append(f"===== TRANG {p.page_number} ({src_vi}) =====\n{p.raw_text}")
            self.txt_content.setPlainText("\n\n".join(chunks))
        else:
            self.txt_content.setPlainText("Chưa có nội dung text/OCR cho văn bản này.")

        # Tab 3: Field traces
        traces = list(d.field_traces.values())
        with suspend_widget_updates(self.tbl_traces, self.tbl_audit):
            self.tbl_traces.setRowCount(len(traces))
            for r, tr in enumerate(traces):
                cand_txt = ", ".join(
                    f"{c.get('value')}({c.get('count', 1)})" for c in tr.candidates[:3]
                )
                prof_cand = " | ".join(
                    p for p in (tr.preprocessing_profile or "", cand_txt) if p
                )
                row_vals = [
                    FIELD_LABELS_VI.get(tr.field_name, tr.field_name),
                    tr.raw_extracted_value or "",
                    tr.normalized_value or "",
                    tr.user_edited_value or "",
                    tr.extraction_method.value,
                    TEXT_SOURCE_LABELS.get(tr.text_source.value, tr.text_source.value),
                    f"{tr.confidence_score:.2f}",
                    tr.extraction_rule or "",
                    str(tr.source_page or 1),
                    label_review_status(tr.review_status.value),
                    prof_cand,
                ]
                for c, val in enumerate(row_vals):
                    it = QTableWidgetItem(val)
                    it.setData(Qt.ItemDataRole.UserRole, tr.source_page or 1)
                    it.setData(Qt.ItemDataRole.UserRole + 1, tr)
                    self.tbl_traces.setItem(r, c, it)

            # Tab 4: Audit log
            audits = bundle.audit_logs
            self.tbl_audit.setRowCount(len(audits))
            for r, au in enumerate(audits):
                row_vals = [
                    au.created_at[:19].replace("T", " "),
                    FIELD_LABELS_VI.get(au.field_name, au.field_name),
                    au.action_type.value,
                    au.old_value or "",
                    au.new_value or "",
                    au.reason or "",
                ]
                for c, val in enumerate(row_vals):
                    self.tbl_audit.setItem(r, c, QTableWidgetItem(val))

        self.pdf_viewer.load_document(
            self.document_id, d.file_path, d.page_count, page=initial_page
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        self.pdf_viewer.shutdown_async()
        super().closeEvent(event)

    def _on_trace_clicked(self, row: int, col: int) -> None:
        del col
        item = self.tbl_traces.item(row, 8)
        if item is not None:
            pg = item.data(Qt.ItemDataRole.UserRole)
            tr = item.data(Qt.ItemDataRole.UserRole + 1)
            if isinstance(pg, int):
                self.pdf_viewer.go_to_page(
                    pg,
                    highlight_bbox=getattr(tr, "bbox", None),
                    text_source=getattr(tr, "text_source", None),
                )

    def _open_folder(self) -> None:
        if self._bundle:
            ok, msg = self.doc_service.open_containing_folder(self._bundle.document.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở thư mục", msg)

    def _on_delete_clicked(self) -> None:
        self.delete_requested.emit(self.document_id)
        self.accept()
