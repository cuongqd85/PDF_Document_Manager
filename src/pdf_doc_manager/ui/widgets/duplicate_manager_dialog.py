"""Interactive Duplicate File Finder & Safe Cleanup dialog (v1.4.4).

Presents two tiers of duplicates:
  - Tab 1: Exact 100% SHA-256 duplicates (pre-checks redundant copies while keeping the
    recommended best copy unchecked & highlighted).
  - Tab 2: Same Doc Number + Issue Date with distinct SHA-256 (all unchecked by default
    so the user can visually compare PDFs in the embedded viewer before deleting).

Enforces safety invariants:
  - Always protects at least 1 copy per group (live warning + backend guard).
  - Default mode sends redundant files to Windows Recycle Bin (recoverable).
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.duplicate_service import (
    ACTION_DB_ONLY,
    ACTION_QUARANTINE,
    ACTION_RECYCLE_BIN,
    DuplicateCandidateItem,
    DuplicateCleanupResult,
    DuplicateGroup,
    DuplicateScanSummary,
    DuplicateService,
    format_bytes_human,
)
from pdf_doc_manager.ui.labels_vi import PDF_TYPE_LABELS, REVIEW_STATUS_LABELS
from pdf_doc_manager.ui.widgets.pdf_viewer import LruPdfPageImageCache, PdfViewerWidget
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard

_ROLE_DOC_ID = Qt.ItemDataRole.UserRole
_ROLE_CANDIDATE = Qt.ItemDataRole.UserRole + 1
_ROLE_GROUP_KEY = Qt.ItemDataRole.UserRole + 2

_TREE_COLUMNS = [
    "File / Nhóm trùng lặp",
    "Đề xuất",
    "Dung lượng",
    "Trạng thái duyệt",
    "Thư mục tương đối",
]


class DuplicateManagerDialog(QDialog):
    """Modal dialog for inspecting duplicate PDFs and safely removing redundant copies."""

    cleanup_completed = Signal(object)  # DuplicateCleanupResult

    def __init__(
        self,
        doc_service: DocumentService,
        duplicate_service: DuplicateService,
        *,
        folder_ids: Sequence[int] | None = None,
        page_cache: LruPdfPageImageCache | None = None,
        suppress_cb: Callable[[Path], None] | None = None,
        recycle_fn: Callable[[Path], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.duplicate_service = duplicate_service
        self.folder_ids = [int(f) for f in (folder_ids or []) if f is not None] or None
        self.suppress_cb = suppress_cb
        self.recycle_fn = recycle_fn
        self._summary = DuplicateScanSummary()
        self._current_preview_item: DuplicateCandidateItem | None = None
        self._populating = False
        self._item_lookup: dict[int, DuplicateCandidateItem] = {}

        self.setWindowTitle("Phát hiện tệp trùng lặp & Dọn dẹp an toàn")
        self.resize(1180, 680)
        self.setMinimumSize(940, 540)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # --- Top summary banner ---
        self.summary_banner = QFrame()
        self.summary_banner.setObjectName("DuplicateSummaryBanner")
        self.summary_banner.setStyleSheet(
            "QFrame#DuplicateSummaryBanner {"
            "  background-color: #F0F9FF; border: 1px solid #BAE6FD; border-radius: 6px;"
            "}"
        )
        sb_layout = QVBoxLayout(self.summary_banner)
        sb_layout.setContentsMargins(12, 8, 12, 8)
        sb_layout.setSpacing(4)
        self.lbl_summary_title = QLabel("Đang kiểm tra tệp trùng lặp...")
        self.lbl_summary_title.setStyleSheet("font-size: 11pt; font-weight: 700; color: #0C4A6E;")
        self.lbl_summary_title.setWordWrap(True)
        self.lbl_safety_note = QLabel(
            "🔒 Nguyên tắc an toàn: Hệ thống luôn bảo vệ tối thiểu 1 bản gốc trong mỗi nhóm; "
            "mặc định đưa tệp dư thừa vào Thùng rác Windows (có thể khôi phục bất cứ lúc nào)."
        )
        self.lbl_safety_note.setStyleSheet("color: #334155; font-size: 9.5pt;")
        self.lbl_safety_note.setWordWrap(True)
        sb_layout.addWidget(self.lbl_summary_title)
        sb_layout.addWidget(self.lbl_safety_note)
        root.addWidget(self.summary_banner)

        # --- Inline last-copy guard warning banner (hidden until needed) ---
        self.guard_banner = QFrame()
        self.guard_banner.setObjectName("DuplicateGuardBanner")
        self.guard_banner.setStyleSheet(
            "QFrame#DuplicateGuardBanner {"
            "  background-color: #FFFBEB; border: 1px solid #F59E0B; border-radius: 6px;"
            "}"
        )
        gb_layout = QHBoxLayout(self.guard_banner)
        gb_layout.setContentsMargins(10, 6, 10, 6)
        self.lbl_guard_warning = QLabel("")
        self.lbl_guard_warning.setStyleSheet("color: #92400E; font-weight: 600;")
        self.lbl_guard_warning.setWordWrap(True)
        gb_layout.addWidget(self.lbl_guard_warning, 1)
        self.guard_banner.setVisible(False)
        root.addWidget(self.guard_banner)

        # --- Main splitter: Left (2-tier duplicate trees) | Right (PDF viewer + file details) ---
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        left_wrap = QWidget()
        left_lay = QVBoxLayout(left_wrap)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(6)

        self.tabs = QTabWidget()
        self.tree_exact = self._create_duplicate_tree()
        self.tree_similar = self._create_duplicate_tree()
        self.tabs.addTab(self.tree_exact, "🔴 Trùng y hệt 100% (SHA-256)")
        self.tabs.addTab(self.tree_similar, "🟡 Nghi trùng văn bản (Số VB && Ngày)")
        left_lay.addWidget(self.tabs, 1)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(8)
        self.btn_select_recommended = QPushButton("Chọn lại theo đề xuất")
        self.btn_uncheck_all = QPushButton("Bỏ chọn tất cả")
        self.btn_rescan = QPushButton("Quét lại")
        quick_row.addWidget(self.btn_select_recommended)
        quick_row.addWidget(self.btn_uncheck_all)
        quick_row.addWidget(self.btn_rescan)
        quick_row.addStretch(1)
        left_lay.addLayout(quick_row)

        # Right preview pane
        right_wrap = QWidget()
        right_lay = QVBoxLayout(right_wrap)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(6)

        detail_hdr = QHBoxLayout()
        detail_hdr.setSpacing(6)
        self.lbl_preview_info = QLabel("Chọn một tệp bên trái để xem trước nội dung PDF và đối chiếu.")
        self.lbl_preview_info.setWordWrap(True)
        self.lbl_preview_info.setStyleSheet(
            "background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 5px; "
            "padding: 6px 8px; color: #1E293B; font-size: 9.5pt;"
        )
        self.btn_open_folder = QPushButton("Mở thư mục")
        self.btn_open_folder.setEnabled(False)
        detail_hdr.addWidget(self.lbl_preview_info, 1)
        detail_hdr.addWidget(self.btn_open_folder)
        right_lay.addLayout(detail_hdr)

        self.pdf_viewer = PdfViewerWidget(self.doc_service, page_cache=page_cache)
        self.pdf_viewer.setMinimumHeight(340)
        right_lay.addWidget(self.pdf_viewer, 1)

        self.splitter.addWidget(left_wrap)
        self.splitter.addWidget(right_wrap)
        self.splitter.setSizes([660, 480])
        self.splitter.setStretchFactor(0, 6)
        self.splitter.setStretchFactor(1, 5)
        root.addWidget(self.splitter, 1)

        # --- Bottom action bar ---
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        lbl_mode = QLabel("Chế độ xử lý:")
        lbl_mode.setStyleSheet("font-weight: 600;")
        self.cmb_action_mode = QComboBox()
        self.cmb_action_mode.addItem(
            "🗑 Đưa vào Thùng rác Windows (Khuyên dùng — có thể khôi phục)",
            ACTION_RECYCLE_BIN,
        )
        self.cmb_action_mode.addItem(
            "📦 Chuyển vào thư mục cách ly (_TrungLap_ChoXoa/)",
            ACTION_QUARANTINE,
        )
        self.cmb_action_mode.addItem(
            "🗃 Chỉ xóa khỏi CSDL phần mềm (giữ nguyên file trên ổ cứng)",
            ACTION_DB_ONLY,
        )
        self.cmb_action_mode.setMinimumWidth(340)

        self.btn_execute = QPushButton("🗑 Thực thi dọn dẹp (0 tệp)")
        self.btn_execute.setProperty("danger", True)
        self.btn_execute.setEnabled(False)
        self.btn_close = QPushButton("Đóng")

        bottom_row.addWidget(lbl_mode)
        bottom_row.addWidget(self.cmb_action_mode, 1)
        bottom_row.addSpacing(12)
        bottom_row.addWidget(self.btn_execute)
        bottom_row.addWidget(self.btn_close)
        root.addLayout(bottom_row)

        # Signals
        self.tree_exact.itemChanged.connect(self._on_tree_item_changed)
        self.tree_similar.itemChanged.connect(self._on_tree_item_changed)
        self.tree_exact.currentItemChanged.connect(self._on_current_item_changed)
        self.tree_similar.currentItemChanged.connect(self._on_current_item_changed)
        self.btn_select_recommended.clicked.connect(self.apply_recommended_selection)
        self.btn_uncheck_all.clicked.connect(self.uncheck_all)
        self.btn_rescan.clicked.connect(self.reload_duplicates)
        self.btn_open_folder.clicked.connect(self._on_open_folder_clicked)
        self.btn_execute.clicked.connect(self._on_execute_clicked)
        self.btn_close.clicked.connect(self.accept)

        install_wheel_guard(self)
        self.reload_duplicates()

    def _create_duplicate_tree(self) -> QTreeWidget:
        tree = QTreeWidget()
        tree.setColumnCount(len(_TREE_COLUMNS))
        tree.setHeaderLabels(_TREE_COLUMNS)
        tree.setAlternatingRowColors(True)
        tree.setUniformRowHeights(True)
        tree.setRootIsDecorated(True)
        hdr = tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        tree.setColumnWidth(0, 260)
        return tree

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.pdf_viewer.shutdown_async()
        super().closeEvent(event)

    def reload_duplicates(self) -> DuplicateScanSummary:
        """Re-scan duplicate groups from SQLite and populate both tabs."""
        self._summary = self.duplicate_service.find_duplicates(self.folder_ids)
        self._item_lookup.clear()
        for grp in self._summary.all_groups():
            for it in grp.items:
                self._item_lookup[it.doc_id] = it

        self._populating = True
        try:
            self._populate_tree(
                self.tree_exact,
                self._summary.exact_groups,
                auto_check_redundant=True,
            )
            self._populate_tree(
                self.tree_similar,
                self._summary.similar_groups,
                auto_check_redundant=False,
            )
        finally:
            self._populating = False

        exact_g = len(self._summary.exact_groups)
        exact_dup = self._summary.exact_redundant_count
        reclaim_txt = format_bytes_human(self._summary.exact_reclaimable_bytes)
        sim_g = self._summary.similar_group_count

        self.tabs.setTabText(
            0,
            f"🔴 Trùng y hệt 100% (SHA-256) ({exact_g} nhóm / {exact_dup} dư)",
        )
        self.tabs.setTabText(
            1,
            f"🟡 Nghi trùng văn bản (Số VB && Ngày) ({sim_g} nhóm)",
        )

        if exact_g == 0 and sim_g == 0:
            self.lbl_summary_title.setText(
                "✅ Tuyệt vời! Không phát hiện tệp trùng lặp nào trong phạm vi dự án hiện tại."
            )
        else:
            self.lbl_summary_title.setText(
                f"Phát hiện {exact_g} nhóm trùng y hệt 100% ({exact_dup} tệp dư thừa — "
                f"có thể giải phóng {reclaim_txt}) và {sim_g} nhóm nghi trùng văn bản (cùng Số VB + Ngày)."
            )

        # If exact tab is empty but similar tab has items, switch focus to similar tab
        if exact_g == 0 and sim_g > 0:
            self.tabs.setCurrentIndex(1)

        self._update_selection_summary()
        return self._summary

    def _populate_tree(
        self,
        tree: QTreeWidget,
        groups: list[DuplicateGroup],
        *,
        auto_check_redundant: bool,
    ) -> None:
        tree.clear()
        bold_font = QFont()
        bold_font.setBold(True)
        group_bg = QBrush(QColor("#EFF6FF"))
        keep_bg = QBrush(QColor("#ECFDF5"))
        keep_fg = QBrush(QColor("#065F46"))
        dup_fg = QBrush(QColor("#991B1B"))

        if not groups:
            empty_node = QTreeWidgetItem(tree, ["Không có nhóm trùng lặp nào ở mục này.", "", "", "", ""])
            empty_node.setFlags(Qt.ItemFlag.ItemIsEnabled)
            return

        for idx, grp in enumerate(groups, start=1):
            reclaim_str = format_bytes_human(grp.reclaimable_bytes)
            grp_title = (
                f"Nhóm #{idx}: {grp.label} ({len(grp.items)} bản sao — dư {reclaim_str})"
            )
            parent_item = QTreeWidgetItem(tree, [grp_title, "", reclaim_str, "", ""])
            parent_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            parent_item.setData(0, _ROLE_GROUP_KEY, grp.group_key)
            for c in range(len(_TREE_COLUMNS)):
                parent_item.setFont(c, bold_font)
                parent_item.setBackground(c, group_bg)

            for cand in grp.items:
                status_badge = (
                    "✅ GIỮ BẢN GỐC"
                    if cand.recommended_keep
                    else ("🗑 Đề xuất xóa" if auto_check_redundant else "🔍 Cần đối chiếu")
                )
                review_lbl = REVIEW_STATUS_LABELS.get(cand.review_status, cand.review_status or "—")
                rel_dir = str(Path(cand.relative_path).parent) if cand.relative_path else "."
                if rel_dir in (".", ""):
                    rel_dir = "(Thư mục gốc)"

                child = QTreeWidgetItem(
                    parent_item,
                    [
                        cand.file_name,
                        status_badge,
                        format_bytes_human(cand.file_size),
                        review_lbl,
                        rel_dir,
                    ],
                )
                child.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsUserCheckable
                )
                should_check = auto_check_redundant and (not cand.recommended_keep)
                child.setCheckState(
                    0,
                    Qt.CheckState.Checked if should_check else Qt.CheckState.Unchecked,
                )
                child.setData(0, _ROLE_DOC_ID, cand.doc_id)
                child.setData(0, _ROLE_CANDIDATE, cand)
                child.setData(0, _ROLE_GROUP_KEY, grp.group_key)

                tooltip = (
                    f"{cand.file_path}\n"
                    f"Lý do: {cand.recommend_reason}\n"
                    f"Loại PDF: {PDF_TYPE_LABELS.get(cand.pdf_type, cand.pdf_type or '—')}"
                )
                for c in range(len(_TREE_COLUMNS)):
                    child.setToolTip(c, tooltip)
                if cand.recommended_keep:
                    for c in range(len(_TREE_COLUMNS)):
                        child.setBackground(c, keep_bg)
                    child.setForeground(1, keep_fg)
                    child.setFont(1, bold_font)
                elif auto_check_redundant:
                    child.setForeground(1, dup_fg)

            parent_item.setExpanded(True)

    def _iter_child_items(self, tree: QTreeWidget) -> list[QTreeWidgetItem]:
        out: list[QTreeWidgetItem] = []
        for i in range(tree.topLevelItemCount()):
            grp_item = tree.topLevelItem(i)
            if grp_item is None:
                continue
            for j in range(grp_item.childCount()):
                ch = grp_item.child(j)
                if ch is not None and ch.data(0, _ROLE_DOC_ID) is not None:
                    out.append(ch)
        return out

    def checked_doc_ids(self) -> list[int]:
        """Return all document IDs currently checked across both Exact and Similar tabs."""
        ids: list[int] = []
        seen: set[int] = set()
        for tree in (self.tree_exact, self.tree_similar):
            for ch in self._iter_child_items(tree):
                if ch.checkState(0) == Qt.CheckState.Checked:
                    did = int(ch.data(0, _ROLE_DOC_ID))
                    if did not in seen:
                        seen.add(did)
                        ids.append(did)
        return ids

    def apply_recommended_selection(self) -> None:
        """Reset checkboxes: check redundant Exact copies, uncheck all Keep & Similar copies."""
        self._populating = True
        try:
            for ch in self._iter_child_items(self.tree_exact):
                cand = ch.data(0, _ROLE_CANDIDATE)
                checked = isinstance(cand, DuplicateCandidateItem) and (not cand.recommended_keep)
                ch.setCheckState(
                    0,
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                )
            for ch in self._iter_child_items(self.tree_similar):
                ch.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self._populating = False
        self._update_selection_summary()

    def uncheck_all(self) -> None:
        self._populating = True
        try:
            for tree in (self.tree_exact, self.tree_similar):
                for ch in self._iter_child_items(tree):
                    ch.setCheckState(0, Qt.CheckState.Unchecked)
        finally:
            self._populating = False
        self._update_selection_summary()

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._populating or column != 0:
            return
        if item.data(0, _ROLE_DOC_ID) is None:
            return
        self._update_selection_summary()

    def _update_selection_summary(self) -> None:
        checked_ids = self.checked_doc_ids()
        checked_set = set(checked_ids)

        # Detect any group where user checked ALL members
        all_checked_groups = 0
        for grp in self._summary.all_groups():
            mids = [it.doc_id for it in grp.items]
            if mids and all(mid in checked_set for mid in mids):
                all_checked_groups += 1

        if all_checked_groups > 0:
            self.lbl_guard_warning.setText(
                f"⚠️ Bạn đang tích chọn toàn bộ bản sao của {all_checked_groups} nhóm — "
                "khi thực thi, hệ thống sẽ tự động giữ lại bản gốc đề xuất để tránh mất dữ liệu."
            )
            self.guard_banner.setVisible(True)
        else:
            self.guard_banner.setVisible(False)

        total_bytes = sum(
            max(0, self._item_lookup[did].file_size)
            for did in checked_ids
            if did in self._item_lookup
        )
        if checked_ids:
            self.btn_execute.setText(
                f"🗑 Thực thi dọn dẹp ({len(checked_ids)} tệp — {format_bytes_human(total_bytes)})"
            )
            self.btn_execute.setEnabled(True)
        else:
            self.btn_execute.setText("🗑 Thực thi dọn dẹp (0 tệp)")
            self.btn_execute.setEnabled(False)

    def _on_current_item_changed(
        self,
        current: QTreeWidgetItem | None,
        _previous: QTreeWidgetItem | None,
    ) -> None:
        if current is None:
            return
        cand = current.data(0, _ROLE_CANDIDATE)
        if not isinstance(cand, DuplicateCandidateItem):
            return
        self._current_preview_item = cand
        self.btn_open_folder.setEnabled(bool(cand.file_path))

        pdf_lbl = PDF_TYPE_LABELS.get(cand.pdf_type, cand.pdf_type or "—")
        rev_lbl = REVIEW_STATUS_LABELS.get(cand.review_status, cand.review_status or "—")
        self.lbl_preview_info.setText(
            f"<b>{cand.file_name}</b> ({format_bytes_human(cand.file_size)} | {pdf_lbl} | {rev_lbl})<br>"
            f"Số VB: {cand.doc_number or '—'} | Ngày: {cand.issue_date or '—'} | "
            f"Thư mục: {cand.relative_path or cand.file_path}<br>"
            f"<i>{cand.recommend_reason}</i>"
        )
        self.pdf_viewer.load_document(
            cand.doc_id,
            cand.file_path,
            cand.page_count,
            page=1,
        )

    def _on_open_folder_clicked(self) -> None:
        if self._current_preview_item is None or not self._current_preview_item.file_path:
            return
        ok, msg = self.doc_service.open_containing_folder(self._current_preview_item.file_path)
        if not ok:
            QMessageBox.warning(self, "Không thể mở thư mục", msg)

    def execute_selected_cleanup(self, *, confirm: bool = True) -> DuplicateCleanupResult | None:
        """Execute cleanup for currently checked items (injectable `confirm=False` for unit tests)."""
        selected_ids = self.checked_doc_ids()
        if not selected_ids:
            return None

        action = str(self.cmb_action_mode.currentData() or ACTION_RECYCLE_BIN)
        total_bytes = sum(
            max(0, self._item_lookup[did].file_size)
            for did in selected_ids
            if did in self._item_lookup
        )
        mode_desc = {
            ACTION_RECYCLE_BIN: "chuyển vào Thùng rác Windows (có thể khôi phục)",
            ACTION_QUARANTINE: "di chuyển vào thư mục cách ly _TrungLap_ChoXoa/",
            ACTION_DB_ONLY: "xóa khỏi CSDL phần mềm (giữ nguyên file trên ổ cứng)",
        }.get(action, action)

        if confirm:
            ans = QMessageBox.question(
                self,
                "Xác nhận dọn dẹp tệp trùng lặp",
                f"Bạn có chắc chắn muốn {mode_desc} cho {len(selected_ids)} tệp đã chọn "
                f"({format_bytes_human(total_bytes)})?\n\n"
                "Hệ thống vẫn tự động bảo vệ ít nhất 1 bản gốc trong mỗi nhóm trùng lặp.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return None

        result = self.duplicate_service.cleanup_duplicates(
            selected_ids,
            self._summary,
            action=action,
            suppress_cb=self.suppress_cb,
            recycle_fn=self.recycle_fn,
        )
        self.reload_duplicates()
        self.cleanup_completed.emit(result)

        if confirm:
            lines = [
                f"Đã dọn dẹp thành công: {result.removed_count} tệp.",
            ]
            if result.reclaimed_bytes > 0 and action != ACTION_DB_ONLY:
                lines.append(f"Dung lượng giải phóng: {format_bytes_human(result.reclaimed_bytes)}.")
            if result.skipped_last_copy_ids:
                lines.append(
                    f"🔒 Đã tự động bảo vệ {len(result.skipped_last_copy_ids)} bản gốc cuối cùng "
                    "để tránh xóa sạch dữ liệu."
                )
            if result.failed_items:
                lines.append(f"⚠️ Có {len(result.failed_items)} tệp lỗi không xử lý được:")
                for _, err in result.failed_items[:5]:
                    lines.append(f"  - {err}")
            QMessageBox.information(self, "Hoàn tất dọn dẹp trùng lặp", "\n".join(lines))

        return result

    def _on_execute_clicked(self) -> None:
        self.execute_selected_cleanup(confirm=True)
