"""Qt Table Model for the Document Catalog view with [✓] selection checkboxes and v1.1.0 AI summary columns."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QMimeData, QModelIndex, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont

from pdf_doc_manager.application.file_renamer import (
    is_contract_or_minutes_doc,
    is_document_renamed,
    is_document_unextracted,
)
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.ui.external_ai_transfer import create_file_drag_mime_data
from pdf_doc_manager.ui.labels_vi import REVIEW_STATUS_COLORS, label_review_status

# Visual distinction between already-renamed documents and new/pending documents (v1.4.10)
ROW_PENDING_BG = "#EFF6FF"
ROW_PENDING_FG_STRONG = "#1D4ED8"
ROW_PENDING_FG = "#1E3A8A"
ROW_UNEXTRACTED_BG = "#FFF7ED"
ROW_UNEXTRACTED_FG = "#9A3412"
ROW_RENAMED_FG_MUTED = "#475569"

URGENCY_COLORS: dict[str, tuple[str, str]] = {
    "Hỏa tốc": ("#FEE2E2", "#991B1B"),
    "Thượng khẩn": ("#FFEDD5", "#9A3412"),
    "Khẩn": ("#FEF3C7", "#92400E"),
    "Thường": ("#F1F5F9", "#334155"),
}


class DocumentTableModel(QAbstractTableModel):
    """High-performance Qt table model representing a paginated slice of DocumentRecords."""

    checked_changed = Signal(int)

    COL_CHECK = 0
    COL_STT = 1
    COL_DOC_NUMBER = 2
    COL_ISSUE_DATE = 3
    COL_DOC_TYPE = 4
    COL_ISSUER = 5
    COL_SIGNER = 6
    COL_SUMMARY = 7
    COL_RECIPIENTS = 8
    COL_PROJECT = 9
    COL_GROUP = 10
    COL_URGENCY = 11
    COL_DIRECTION = 12
    COL_EXEC_SUMMARY = 13
    COL_REVIEW_STATUS = 14
    COL_FILE_NAME = 15
    COL_FILE_PATH = 16

    HEADERS: list[str] = [
        "✓",
        "STT",
        "Số văn bản",
        "Ngày ban hành",
        "Loại văn bản",
        "Cơ quan ban hành",
        "Người ký",
        "Trích yếu nội dung",
        "Kính gửi",
        "Dự án",
        "Nhóm hồ sơ",
        "Độ khẩn",
        "Chiều VB",
        "Tổng hợp ý chính (AI)",
        "Trạng thái rà soát",
        "Tên file",
        "Đường dẫn",
    ]

    COLUMN_SORT_KEYS: dict[int, str] = {
        2: "doc_number",
        3: "issue_date",
        4: "doc_type",
        5: "issuer_name",
        6: "signer_name",
        7: "summary",
        8: "recipients_to",
        9: "project_id",
        10: "document_group",
        11: "urgency_level",
        12: "direction",
        14: "review_status",
        15: "file_name",
        16: "file_path",
    }

    def __init__(self, parent: Any = None) -> None:
        super().__init__(parent)
        self._rows: list[DocumentRecord] = []
        self._project_names: dict[int, str] = {}
        self._row_offset: int = 0
        self._checked_ids: set[int] = set()
        self._renamed_ids: set[int] = set()
        self._bold_font = QFont()
        self._bold_font.setBold(True)

    def update_data(
        self,
        rows: list[DocumentRecord],
        project_names: dict[int, str],
        *,
        row_offset: int = 0,
        renamed_doc_ids: set[int] | frozenset[int] | None = None,
    ) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self._project_names = dict(project_names)
        self._row_offset = max(0, row_offset)
        self._renamed_ids = set(renamed_doc_ids or ())
        valid_ids = {int(r.id) for r in self._rows if r.id is not None}
        self._checked_ids &= valid_ids
        self.endResetModel()
        self.checked_changed.emit(len(self._checked_ids))

    def row_processing_state(self, doc: DocumentRecord) -> str:
        """Classify a document for visual emphasis: 'UNEXTRACTED' | 'PENDING_RENAME' | 'RENAMED'."""
        if is_document_unextracted(doc):
            return "UNEXTRACTED"
        if is_document_renamed(
            doc.file_name, doc_id=doc.id, renamed_doc_ids=self._renamed_ids
        ):
            return "RENAMED"
        return "PENDING_RENAME"

    def select_unrenamed(self) -> int:
        """Check every row on the current page that has NOT yet been renamed/standardized."""
        self._checked_ids = {
            int(r.id)
            for r in self._rows
            if r.id is not None
            and not is_document_renamed(
                r.file_name, doc_id=r.id, renamed_doc_ids=self._renamed_ids
            )
        }
        if self._rows:
            self.dataChanged.emit(
                self.index(0, self.COL_CHECK),
                self.index(len(self._rows) - 1, self.COL_CHECK),
                [Qt.ItemDataRole.CheckStateRole],
            )
        self.checked_changed.emit(len(self._checked_ids))
        return len(self._checked_ids)

    def select_unextracted(self) -> int:
        """Check every row on the current page that is not yet extracted or awaiting/failed AI."""
        self._checked_ids = {
            int(r.id)
            for r in self._rows
            if r.id is not None and is_document_unextracted(r)
        }
        if self._rows:
            self.dataChanged.emit(
                self.index(0, self.COL_CHECK),
                self.index(len(self._rows) - 1, self.COL_CHECK),
                [Qt.ItemDataRole.CheckStateRole],
            )
        self.checked_changed.emit(len(self._checked_ids))
        return len(self._checked_ids)

    def select_contracts_and_minutes(self) -> int:
        """Check every row on the current page matching Hợp đồng / Phụ lục HĐ / Biên bản."""
        self._checked_ids = {
            int(r.id)
            for r in self._rows
            if r.id is not None
            and is_contract_or_minutes_doc(
                r.doc_type,
                r.file_name,
                include_non_admin=False,
                review_status=r.review_status,
            )
        }
        if self._rows:
            self.dataChanged.emit(
                self.index(0, self.COL_CHECK),
                self.index(len(self._rows) - 1, self.COL_CHECK),
                [Qt.ItemDataRole.CheckStateRole],
            )
        self.checked_changed.emit(len(self._checked_ids))
        return len(self._checked_ids)

    def checked_document_ids(self) -> list[int]:
        """Return document IDs explicitly ticked via the [✓] checkbox column in display order."""
        return [
            int(r.id)
            for r in self._rows
            if r.id is not None and int(r.id) in self._checked_ids
        ]

    def set_document_checked(self, doc_id: int, checked: bool) -> None:
        if checked:
            self._checked_ids.add(int(doc_id))
        else:
            self._checked_ids.discard(int(doc_id))
        for row_idx, r in enumerate(self._rows):
            if r.id == doc_id:
                idx = self.index(row_idx, self.COL_CHECK)
                self.dataChanged.emit(idx, idx, [Qt.ItemDataRole.CheckStateRole])
                break
        self.checked_changed.emit(len(self._checked_ids))

    def set_all_checked(self, checked: bool) -> None:
        if checked:
            self._checked_ids = {int(r.id) for r in self._rows if r.id is not None}
        else:
            self._checked_ids.clear()
        if self._rows:
            self.dataChanged.emit(
                self.index(0, self.COL_CHECK),
                self.index(len(self._rows) - 1, self.COL_CHECK),
                [Qt.ItemDataRole.CheckStateRole],
            )
        self.checked_changed.emit(len(self._checked_ids))

    def document_at(self, row: int) -> DocumentRecord | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self.HEADERS)

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = (
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        if index.column() == self.COL_CHECK:
            return base | Qt.ItemFlag.ItemIsUserCheckable
        return base

    def mimeTypes(self) -> list[str]:
        return ["text/uri-list"]

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:
        """Build native file-URL drag payload (`CF_HDROP`) so rows can be dragged straight into Gemini/ChatGPT."""
        paths: list[str] = []
        if self._checked_ids:
            for r in self._rows:
                if r.id is not None and int(r.id) in self._checked_ids and r.file_path:
                    paths.append(r.file_path)
        if not paths:
            seen_rows: set[int] = set()
            for idx in indexes:
                if not idx.isValid() or idx.row() in seen_rows:
                    continue
                seen_rows.add(idx.row())
                doc = self.document_at(idx.row())
                if doc is not None and doc.file_path:
                    paths.append(doc.file_path)
        mime = create_file_drag_mime_data(paths)
        return mime if mime is not None else QMimeData()

    def setData(
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        if (
            index.isValid()
            and index.column() == self.COL_CHECK
            and role == Qt.ItemDataRole.CheckStateRole
            and 0 <= index.row() < len(self._rows)
        ):
            doc = self._rows[index.row()]
            if doc.id is None:
                return False
            checked = value == Qt.CheckState.Checked or value == int(Qt.CheckState.Checked)
            if checked:
                self._checked_ids.add(int(doc.id))
            else:
                self._checked_ids.discard(int(doc.id))
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
            self.checked_changed.emit(len(self._checked_ids))
            return True
        return False

    def headerData(
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(self.HEADERS):
                return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        doc = self._rows[index.row()]
        col = index.column()

        if col == self.COL_CHECK:
            if role == Qt.ItemDataRole.CheckStateRole:
                is_chk = doc.id is not None and int(doc.id) in self._checked_ids
                return Qt.CheckState.Checked if is_chk else Qt.CheckState.Unchecked
            if role == Qt.ItemDataRole.TextAlignmentRole:
                return int(Qt.AlignmentFlag.AlignCenter)
            if role == Qt.ItemDataRole.BackgroundRole:
                state = self.row_processing_state(doc)
                if state == "UNEXTRACTED":
                    return QBrush(QColor(ROW_UNEXTRACTED_BG))
                if state == "PENDING_RENAME":
                    return QBrush(QColor(ROW_PENDING_BG))
            return None

        state = self.row_processing_state(doc)

        if role == Qt.ItemDataRole.FontRole:
            if state in ("PENDING_RENAME", "UNEXTRACTED"):
                return self._bold_font
            return None

        if role == Qt.ItemDataRole.DisplayRole:
            if col == self.COL_STT:
                return str(self._row_offset + index.row() + 1)
            if col == self.COL_DOC_NUMBER:
                return doc.doc_number or ""
            if col == self.COL_ISSUE_DATE:
                return doc.issue_date or ""
            if col == self.COL_DOC_TYPE:
                return doc.doc_type or ""
            if col == self.COL_ISSUER:
                return doc.issuer_name or ""
            if col == self.COL_SIGNER:
                return doc.signer_name or ""
            if col == self.COL_SUMMARY:
                return (doc.summary or "").replace("\n", " ")
            if col == self.COL_RECIPIENTS:
                return (doc.recipients_to or "").replace("\n", "; ")
            if col == self.COL_PROJECT:
                return self._project_names.get(doc.project_id, "") if doc.project_id else ""
            if col == self.COL_GROUP:
                return doc.document_group or ""
            if col == self.COL_URGENCY:
                return doc.urgency_level or ""
            if col == self.COL_DIRECTION:
                return doc.direction or ""
            if col == self.COL_EXEC_SUMMARY:
                return (doc.executive_summary or "").replace("\n", " ")
            if col == self.COL_REVIEW_STATUS:
                if getattr(doc, "ai_status", "COMPLETED") == "PENDING_AI":
                    return "⏳ Chờ AI (Offline)"
                pct = int(round(doc.overall_confidence * 100))
                if getattr(doc, "ai_status", "COMPLETED") == "OCR_FALLBACK":
                    return f"{label_review_status(doc.review_status.value)} ({pct}% • OCR)"
                return f"{label_review_status(doc.review_status.value)} ({pct}%)"
            if col == self.COL_FILE_NAME:
                return doc.file_name
            if col == self.COL_FILE_NAME:
                if state == "UNEXTRACTED":
                    return f"{doc.file_name}\n⏳ Văn bản mới chưa trích xuất xong / chờ AI"
                if state == "PENDING_RENAME":
                    return f"{doc.file_name}\n● Văn bản mới — chưa đổi tên chuẩn"
                return f"{doc.file_name}\n✔ Đã quét và đã đổi tên chuẩn"
            if col == self.COL_FILE_PATH:
                return doc.file_path

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == self.COL_SUMMARY and doc.summary:
                return doc.summary
            if col == self.COL_RECIPIENTS and doc.recipients_to:
                return doc.recipients_to
            if col == self.COL_EXEC_SUMMARY and doc.executive_summary:
                return doc.executive_summary
            if col == self.COL_REVIEW_STATUS and doc.review_reasons:
                return ", ".join(doc.review_reasons)
            if col == self.COL_FILE_NAME:
                if state == "UNEXTRACTED":
                    return f"{doc.file_name}\n⏳ Văn bản mới chưa trích xuất xong / chờ AI"
                if state == "PENDING_RENAME":
                    return f"{doc.file_name}\n● Văn bản mới — chưa đổi tên chuẩn"
                return f"{doc.file_name}\n✔ Đã quét và đã đổi tên chuẩn"
            if col == self.COL_FILE_PATH:
                return doc.file_path

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if col in (self.COL_STT, self.COL_ISSUE_DATE, self.COL_URGENCY, self.COL_DIRECTION):
                return int(Qt.AlignmentFlag.AlignCenter)

        if col == self.COL_URGENCY and doc.urgency_level:
            bg_hex, fg_hex = URGENCY_COLORS.get(doc.urgency_level, ("#F1F5F9", "#334155"))
            if role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(QColor(bg_hex))
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(fg_hex))

        if col == self.COL_REVIEW_STATUS:
            if getattr(doc, "ai_status", "COMPLETED") == "PENDING_AI":
                bg_hex, fg_hex = ("#FEF3C7", "#92400E")
            else:
                bg_hex, fg_hex = REVIEW_STATUS_COLORS.get(
                    doc.review_status.value, ("#F1F3F4", "#1F2937")
                )
            if role == Qt.ItemDataRole.BackgroundRole:
                return QBrush(QColor(bg_hex))
            if role == Qt.ItemDataRole.ForegroundRole:
                return QBrush(QColor(fg_hex))

        if role == Qt.ItemDataRole.BackgroundRole:
            if state == "UNEXTRACTED":
                return QBrush(QColor(ROW_UNEXTRACTED_BG))
            if state == "PENDING_RENAME":
                return QBrush(QColor(ROW_PENDING_BG))
            return None

        if role == Qt.ItemDataRole.ForegroundRole:
            if state == "UNEXTRACTED":
                return QBrush(QColor(ROW_UNEXTRACTED_FG))
            if state == "PENDING_RENAME":
                fg = (
                    ROW_PENDING_FG_STRONG
                    if col in (self.COL_DOC_NUMBER, self.COL_SUMMARY, self.COL_FILE_NAME)
                    else ROW_PENDING_FG
                )
                return QBrush(QColor(fg))
            if col in (self.COL_FILE_NAME, self.COL_FILE_PATH):
                return QBrush(QColor(ROW_RENAMED_FG_MUTED))
            return None

        return None
