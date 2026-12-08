"""v1.4.9: Pop-up shown when new documents arrive in a watched folder.

For each new document it shows: what the document is (type, number, date, issuer, signer,
summary, project/folder), a live PDF preview, and — when the filename is not yet standardized —
an editable proposed filename with a one-click "Đổi tên theo đề xuất" action.
Nothing is renamed unless the user clicks the button.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.file_renamer import (
    fit_filename_to_path_limit,
    is_standardized_filename,
)
from pdf_doc_manager.application.notification_service import (
    describe_document_for_notification,
)
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.ui.widgets.pdf_viewer import PdfViewerWidget

_REVIEW_LABELS = {
    "AUTO_VERIFIED": "Tự động đạt",
    "NEEDS_REVIEW": "Cần rà soát",
    "REVIEW_REQUIRED": "Bắt buộc kiểm tra",
    "HUMAN_VERIFIED": "Đã duyệt",
    "SKIPPED_NON_TEXT": "Không phải văn bản hành chính",
    "ERROR": "Lỗi",
}


def _fmt_date(iso: str | None) -> str:
    raw = (iso or "").strip()[:10]
    if len(raw) == 10 and raw[4] == "-" and not raw.startswith("0000"):
        return f"{raw[8:10]}/{raw[5:7]}/{raw[0:4]}"
    return "—"


class NewDocumentArrivalDialog(QDialog):
    """Non-modal window listing newly detected documents with preview + rename proposal."""

    open_in_catalog_requested = Signal(int)
    document_renamed = Signal(int)
    document_handled = Signal(int)

    def __init__(
        self,
        doc_service: DocumentService,
        *,
        rename_config: Any | None = None,
        suppress_cb: Callable[[Path], None] | None = None,
        on_disable_popup: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.rename_config = rename_config
        self._suppress_cb = suppress_cb
        self._on_disable_popup = on_disable_popup
        self._doc_ids: list[int] = []
        self._current_id: int | None = None
        self._handled: set[int] = set()

        self.setWindowTitle("📥 Văn bản mới vừa được phát hiện")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.setModal(False)
        self.resize(1180, 720)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        self.lbl_header = QLabel("")
        self.lbl_header.setStyleSheet("font-size: 13pt; font-weight: 700; color: #1B3A5C;")
        root.addWidget(self.lbl_header)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left: list of new documents
        self.list_docs = QListWidget()
        self.list_docs.setMinimumWidth(240)
        self.list_docs.setWordWrap(True)
        splitter.addWidget(self.list_docs)

        # Middle: PDF preview
        self.pdf_viewer = PdfViewerWidget(doc_service)
        splitter.addWidget(self.pdf_viewer)

        # Right: document info + rename proposal
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(6, 0, 0, 0)
        rv.setSpacing(8)

        info_box = QFrame()
        info_box.setObjectName("NewDocInfoBox")
        info_box.setStyleSheet(
            "QFrame#NewDocInfoBox { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; }"
        )
        form = QFormLayout(info_box)
        form.setContentsMargins(10, 8, 10, 8)
        form.setSpacing(5)
        self._info_labels: dict[str, QLabel] = {}
        for key, caption in (
            ("project", "Dự án / Thư mục:"),
            ("file_name", "Tên file hiện tại:"),
            ("doc_type", "Loại văn bản:"),
            ("doc_number", "Số hiệu:"),
            ("issue_date", "Ngày ban hành:"),
            ("issuer", "Cơ quan ban hành:"),
            ("signer", "Người ký:"),
            ("summary", "Trích yếu:"),
            ("status", "Trạng thái:"),
        ):
            lbl = QLabel("—")
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._info_labels[key] = lbl
            form.addRow(f"<b>{caption}</b>", lbl)
        rv.addWidget(info_box)

        self.rename_box = QFrame()
        self.rename_box.setObjectName("NewDocRenameBox")
        self.rename_box.setStyleSheet(
            "QFrame#NewDocRenameBox { background: #FFFBEB; border: 1px solid #F59E0B; border-radius: 6px; }"
        )
        rb = QVBoxLayout(self.rename_box)
        rb.setContentsMargins(10, 8, 10, 8)
        rb.setSpacing(6)
        self.lbl_rename_title = QLabel("✏ <b>Đề xuất đổi tên (tên file chưa đúng mẫu)</b>")
        self.txt_proposed = QLineEdit()
        self.txt_proposed.setToolTip("Có thể sửa trực tiếp trước khi đổi tên")
        self.btn_rename = QPushButton("✏ Đổi tên theo đề xuất")
        self.btn_rename.setProperty("primary", True)
        self.btn_keep = QPushButton("Giữ tên gốc")
        row_btn = QHBoxLayout()
        row_btn.addWidget(self.btn_rename)
        row_btn.addWidget(self.btn_keep)
        row_btn.addStretch(1)
        rb.addWidget(self.lbl_rename_title)
        rb.addWidget(self.txt_proposed)
        rb.addLayout(row_btn)
        rv.addWidget(self.rename_box)

        self.lbl_rename_state = QLabel("")
        self.lbl_rename_state.setWordWrap(True)
        rv.addWidget(self.lbl_rename_state)
        rv.addStretch(1)

        act_row = QHBoxLayout()
        self.btn_open_file = QPushButton("Mở file PDF")
        self.btn_open_folder = QPushButton("Mở thư mục")
        self.btn_open_catalog = QPushButton("Xem trong Danh mục")
        for b in (self.btn_open_file, self.btn_open_folder, self.btn_open_catalog):
            act_row.addWidget(b)
        act_row.addStretch(1)
        rv.addLayout(act_row)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 5)
        splitter.setStretchFactor(2, 4)
        root.addWidget(splitter, 1)

        footer = QHBoxLayout()
        self.chk_dont_popup = QCheckBox("Không tự hiện cửa sổ này nữa (bật lại trong Cài đặt)")
        self.btn_prev = QPushButton("◀ Văn bản trước")
        self.btn_next = QPushButton("Văn bản sau ▶")
        self.btn_close = QPushButton("Đóng")
        footer.addWidget(self.chk_dont_popup)
        footer.addStretch(1)
        footer.addWidget(self.btn_prev)
        footer.addWidget(self.btn_next)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

        self.list_docs.currentRowChanged.connect(self._on_row_changed)
        self.btn_rename.clicked.connect(self.rename_current)
        self.btn_keep.clicked.connect(self._keep_current)
        self.btn_open_file.clicked.connect(self._open_file)
        self.btn_open_folder.clicked.connect(self._open_folder)
        self.btn_open_catalog.clicked.connect(self._open_catalog)
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        self.btn_next.clicked.connect(lambda: self._step(1))
        self.btn_close.clicked.connect(self.close)

    # ------------------------------------------------------------------
    def document_ids(self) -> list[int]:
        return list(self._doc_ids)

    def current_document_id(self) -> int | None:
        return self._current_id

    def add_documents(self, doc_ids: list[int]) -> int:
        """Append newly detected documents (deduplicated). Returns how many were added."""
        added = 0
        for did in doc_ids:
            if did is None or int(did) in self._doc_ids:
                continue
            doc = self.doc_service.doc_repo.get_by_id(int(did))
            if doc is None:
                continue
            self._doc_ids.append(int(did))
            item = QListWidgetItem(self._list_label(doc))
            item.setData(Qt.ItemDataRole.UserRole, int(did))
            item.setToolTip(doc.file_path)
            self._style_list_item(item, doc)
            self.list_docs.addItem(item)
            added += 1
        self._update_header()
        if self.list_docs.currentRow() < 0 and self.list_docs.count() > 0:
            self.list_docs.setCurrentRow(0)
        elif added:
            # Jump to the first newly-added item so the user sees the latest arrival
            self.list_docs.setCurrentRow(self.list_docs.count() - added)
        return added

    def _list_label(self, doc: DocumentRecord) -> str:
        headline, proposal = describe_document_for_notification(doc, self.rename_config)
        is_handled = doc.id is not None and int(doc.id) in self._handled
        mark = "✏ " if (proposal and not is_handled) else "✔ "
        return f"{mark}{headline}\n{doc.file_name}"

    def _style_list_item(self, item: QListWidgetItem, doc: DocumentRecord) -> None:
        """Bold + royal blue highlight for pending/unrenamed items; calm regular style once handled or standard."""
        _, proposal = describe_document_for_notification(doc, self.rename_config)
        is_handled = doc.id is not None and int(doc.id) in self._handled
        already_std = is_standardized_filename(doc.file_name)
        is_pending = (not is_handled) and (not already_std)
        font = QFont(item.font())
        font.setBold(is_pending)
        item.setFont(font)
        if is_pending:
            item.setForeground(QBrush(QColor("#1D4ED8" if proposal else "#9A3412")))
            item.setBackground(QBrush(QColor("#EFF6FF" if proposal else "#FFF7ED")))
        else:
            item.setForeground(QBrush(QColor("#15803D" if already_std else "#64748B")))
            item.setBackground(QBrush())

    def _update_header(self) -> None:
        n = len(self._doc_ids)
        pending = sum(1 for d in self._doc_ids if d not in self._handled)
        self.lbl_header.setText(
            f"📥 Phát hiện {n} văn bản mới trong thư mục giám sát"
            + (f" — {pending} chưa xử lý" if pending and pending != n else "")
        )
        row = self.list_docs.currentRow()
        self.btn_prev.setEnabled(row > 0)
        self.btn_next.setEnabled(0 <= row < self.list_docs.count() - 1)

    def _step(self, delta: int) -> None:
        row = self.list_docs.currentRow() + delta
        if 0 <= row < self.list_docs.count():
            self.list_docs.setCurrentRow(row)

    def _on_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._doc_ids):
            self._current_id = None
            return
        self._current_id = self._doc_ids[row]
        self._show_document(self._current_id)
        self._update_header()

    def _show_document(self, doc_id: int) -> None:
        doc = self.doc_service.doc_repo.get_by_id(doc_id)
        if doc is None:
            return
        folder = self.doc_service.folder_repo.get_by_id(doc.folder_id)
        proj_txt = folder.effective_project_label if folder is not None else ""
        self._info_labels["project"].setText(
            f"{proj_txt}\n{Path(doc.file_path).parent}" if proj_txt else str(Path(doc.file_path).parent)
        )
        self._info_labels["file_name"].setText(doc.file_name)
        self._info_labels["doc_type"].setText(doc.doc_type or "—")
        self._info_labels["doc_number"].setText(doc.doc_number or "—")
        self._info_labels["issue_date"].setText(_fmt_date(doc.issue_date))
        self._info_labels["issuer"].setText(doc.issuer_name or "—")
        signer = " — ".join(x for x in (doc.signer_name, doc.signer_title) if x)
        self._info_labels["signer"].setText(signer or "—")
        self._info_labels["summary"].setText(doc.summary or "—")
        st = _REVIEW_LABELS.get(doc.review_status.value, doc.review_status.value)
        self._info_labels["status"].setText(st)

        if Path(doc.file_path).is_file():
            self.pdf_viewer.load_document(doc_id, doc.file_path, int(doc.page_count or 1))
        else:
            self.pdf_viewer.clear_view("Không tìm thấy tệp trên ổ đĩa.")

        _, proposal = describe_document_for_notification(doc, self.rename_config)
        if proposal:
            proposal = fit_filename_to_path_limit(Path(doc.file_path).parent, proposal)
        already = is_standardized_filename(doc.file_name)
        show_rename = bool(proposal) and doc_id not in self._handled
        self.rename_box.setVisible(show_rename)
        if show_rename:
            self.txt_proposed.setText(proposal or "")
            self.lbl_rename_state.setText("")
        elif already:
            self.lbl_rename_state.setText("✔ Tên file đã đúng mẫu đặt tên — không cần đổi.")
            self.lbl_rename_state.setStyleSheet("color: #166534; font-weight: 600;")
        elif doc_id in self._handled:
            self.lbl_rename_state.setText("✔ Đã xử lý văn bản này.")
            self.lbl_rename_state.setStyleSheet("color: #166534; font-weight: 600;")
        else:
            self.lbl_rename_state.setText(
                "ℹ Chưa đủ thông tin (ngày + số hiệu/trích yếu) để đề xuất tên — hãy kiểm tra/rà soát văn bản."
            )
            self.lbl_rename_state.setStyleSheet("color: #92400E;")

    # ------------------------------------------------------------------
    def rename_current(self, *, confirm: bool = False) -> bool:
        did = self._current_id
        if did is None:
            return False
        new_name = self.txt_proposed.text().strip()
        if not new_name:
            return False
        if confirm:
            reply = QMessageBox.question(
                self, "Xác nhận đổi tên", f"Đổi tên tệp thành:\n{new_name}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
        ok, msg, _ = self.doc_service.rename_document_to(did, new_name, suppress_cb=self._suppress_cb)
        if not ok:
            self.lbl_rename_state.setText(f"✗ {msg}")
            self.lbl_rename_state.setStyleSheet("color: #B91C1C; font-weight: 600;")
            return False
        self._handled.add(did)
        self._refresh_current_item()
        self._show_document(did)
        self.lbl_rename_state.setText(f"✔ Đã đổi tên: {msg}  (có thể Hoàn tác trong tab Đổi tên & Lưu trữ)")
        self.lbl_rename_state.setStyleSheet("color: #166534; font-weight: 600;")
        self.document_renamed.emit(did)
        self.document_handled.emit(did)
        self._update_header()
        return True

    def _keep_current(self) -> None:
        if self._current_id is None:
            return
        handled_id = int(self._current_id)
        self._handled.add(handled_id)
        self._refresh_current_item()
        self._show_document(handled_id)
        self.document_handled.emit(handled_id)
        self._update_header()
        self._step(1)

    def _refresh_current_item(self) -> None:
        row = self.list_docs.currentRow()
        item = self.list_docs.item(row)
        if item is None or self._current_id is None:
            return
        doc = self.doc_service.doc_repo.get_by_id(self._current_id)
        if doc is not None:
            item.setText(self._list_label(doc))
            item.setToolTip(doc.file_path)
            self._style_list_item(item, doc)

    def _open_file(self) -> None:
        doc = self.doc_service.doc_repo.get_by_id(self._current_id) if self._current_id else None
        if doc is not None:
            self.doc_service.open_pdf_external(doc.file_path)

    def _open_folder(self) -> None:
        doc = self.doc_service.doc_repo.get_by_id(self._current_id) if self._current_id else None
        if doc is not None:
            self.doc_service.open_containing_folder(doc.file_path)

    def _open_catalog(self) -> None:
        if self._current_id is not None:
            self.open_in_catalog_requested.emit(self._current_id)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt override
        if self.chk_dont_popup.isChecked() and self._on_disable_popup is not None:
            try:
                self._on_disable_popup()
            except Exception:
                pass
        self.pdf_viewer.shutdown_async()
        super().closeEvent(event)
