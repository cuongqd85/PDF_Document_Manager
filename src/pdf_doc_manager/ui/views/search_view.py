"""Full-text FTS5 Search screen (Vietnamese accented & unaccented + async QThreadPool execution)."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.search_service import SearchHit, SearchService
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class SearchView(QWidget):
    """Full-text search UI powered by SQLite FTS5 SearchService on QThreadPool."""

    MAX_SEARCH_ROWS = MAX_UI_BATCH_ROWS

    document_activated = Signal(int, int)  # (document_id, matched_page)
    search_completed = Signal(int)

    def __init__(
        self,
        search_service: SearchService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.search_service = search_service
        self._task_slot = UiTaskSlot(self)
        self._hits: list[SearchHit] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        lbl_title = QLabel("Tìm kiếm toàn văn (FTS5)")
        lbl_title.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        root.addWidget(lbl_title)

        bar = QHBoxLayout()
        self.txt_query = QLineEdit()
        self.txt_query.setPlaceholderText(
            "Nhập từ khóa có dấu hoặc không dấu (VD: 125/QD, bo xay dung, nghiem thu)..."
        )
        self.cmb_scope = QComboBox()
        self.cmb_scope.addItem("Tất cả các trường", "ALL")
        self.cmb_scope.addItem("Số văn bản", "doc_number")
        self.cmb_scope.addItem("Trích yếu nội dung", "summary")
        self.cmb_scope.addItem("Kính gửi", "recipients_to")
        self.cmb_scope.addItem("Cơ quan ban hành", "issuer_name")
        self.cmb_scope.addItem("Người ký", "signer_name")
        self.cmb_scope.addItem("Dự án", "project_name")
        self.cmb_scope.addItem("Nhóm hồ sơ", "document_group")

        self.btn_search = QPushButton("Tìm kiếm")
        self.btn_search.setProperty("primary", True)

        bar.addWidget(self.txt_query, 1)
        bar.addWidget(self.cmb_scope)
        bar.addWidget(self.btn_search)
        root.addLayout(bar)

        self.lbl_status = QLabel("Nhập từ khóa để tìm kiếm trong toàn bộ kho hồ sơ.")
        self.lbl_status.setStyleSheet("color: #475569;")
        root.addWidget(self.lbl_status)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(
            [
                "STT",
                "Số văn bản",
                "Ngày",
                "Trích yếu",
                "Cơ quan ban hành",
                "Dự án",
                "Trang khớp",
                "File",
                "Đoạn trích ngữ cảnh",
            ]
        )
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 45)
        self.table.setColumnWidth(1, 120)
        self.table.setColumnWidth(2, 95)
        self.table.setColumnWidth(3, 240)
        self.table.setColumnWidth(4, 170)
        self.table.setColumnWidth(5, 140)
        self.table.setColumnWidth(6, 80)
        self.table.setColumnWidth(7, 150)
        self.table.setColumnWidth(8, 300)
        root.addWidget(self.table, 1)

        self.btn_search.clicked.connect(self.run_search)
        self.txt_query.returnPressed.connect(self.run_search)
        self.table.doubleClicked.connect(self._on_row_double_clicked)

    def is_loading(self) -> bool:
        return self._task_slot.is_loading()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()

    def run_query(self, query_text: str) -> None:
        self.txt_query.setText(query_text)
        self.run_search()

    def run_search(self) -> None:
        query = self.txt_query.text().strip()
        if not query:
            self._task_slot.cancel_pending()
            self._hits = []
            with suspend_widget_updates(self.table):
                self.table.setRowCount(0)
            self.lbl_status.setText("Vui lòng nhập từ khóa tìm kiếm.")
            return

        scope = str(self.cmb_scope.currentData() or "ALL")
        self.lbl_status.setText(f"Đang tìm kiếm \"{query}\"...")

        def _work() -> list[SearchHit]:
            return self.search_service.search(
                query, field_scope=scope, limit=self.MAX_SEARCH_ROWS
            )[: self.MAX_SEARCH_ROWS]

        def _on_done(hits: list[SearchHit]) -> None:
            self._hits = hits
            with suspend_widget_updates(self.table):
                self.table.setRowCount(len(hits))
                for idx, hit in enumerate(hits):
                    d = hit.document
                    vals = [
                        str(idx + 1),
                        d.doc_number or "",
                        d.issue_date or "",
                        d.summary or "",
                        d.issuer_name or "",
                        hit.project_name or "",
                        f"Trang {hit.matched_page}",
                        d.file_name,
                        hit.snippet,
                    ]
                    for c, val in enumerate(vals):
                        item = QTableWidgetItem(val)
                        item.setToolTip(val)
                        self.table.setItem(idx, c, item)
            self.lbl_status.setText(
                f"Tìm thấy {len(hits)} kết quả phù hợp cho \"{query}\"."
            )
            self.search_completed.emit(len(hits))

        self._task_slot.submit(_work, _on_done)

    def _on_row_double_clicked(self, index: object) -> None:
        row = getattr(index, "row", lambda: -1)()
        if 0 <= row < len(self._hits):
            hit = self._hits[row]
            if hit.document.id is not None:
                self.document_activated.emit(hit.document.id, hit.matched_page)
