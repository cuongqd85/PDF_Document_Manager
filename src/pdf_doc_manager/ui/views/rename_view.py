"""Dedicated 'Đổi tên & Lưu trữ' tab with customizable naming tokens, editable targets & Ban QLDA Archive Filing."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.file_renamer import (
    FileOperationPlanItem,
    build_standardized_filename,
    execute_file_operation,
    is_standardized_filename,
    resolve_ban_qlda_archive_subfolder,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.constants import (
    BAN_QLDA_ARCHIVE_FOLDERS,
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
    SAVE_MODE_ARCHIVE_BAN_QLDA,
    SAVE_MODE_COPY_TO_FOLDER,
    SAVE_MODE_IN_PLACE,
)
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.domain.enums import AuditActionType, FileSyncState
from pdf_doc_manager.domain.models import AuditLogEntry, DocumentRecord
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox
from pdf_doc_manager.ui.widgets.flow_layout import FlowLayout
from pdf_doc_manager.ui.widgets.project_tree_manager import SmartProjectFilingPanel
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class RenameFullScreenDialog(QDialog):
    """Full-screen pop-out dialog showing the complete editable file rename preview table."""

    def __init__(
        self,
        source_table: QTableWidget,
        *,
        show_archive_col: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._source_table = source_table
        self.setWindowTitle("Xem toàn bộ danh sách Đổi tên & Lưu trữ (Toàn màn hình)")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.resize(1240, 720)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        lbl = QLabel("Danh sách đầy đủ Đổi tên chuẩn (Nhấp đúp cột Tên đích để chỉnh sửa)")
        lbl.setStyleSheet("font-size: 13pt; font-weight: 700; color: #1B3A5C;")
        self.txt_filter = QLineEdit()
        self.txt_filter.setPlaceholderText("Lọc nhanh tên file gốc / tên đích...")
        self.txt_filter.setMinimumWidth(240)
        self.btn_sel_all = QPushButton("Chọn tất cả [✓]")
        self.btn_sel_none = QPushButton("Bỏ chọn")
        top.addWidget(lbl)
        top.addStretch(1)
        top.addWidget(self.txt_filter)
        top.addWidget(self.btn_sel_all)
        top.addWidget(self.btn_sel_none)
        root.addLayout(top)

        self.tbl_full = QTableWidget(source_table.rowCount(), 5)
        self.tbl_full.setHorizontalHeaderLabels(
            [
                "Chọn",
                "Tên file gốc (Hiện tại)",
                "Tên file đích (Nhấp đúp để chỉnh sửa)",
                "Thư mục lưu trữ Ban QLDA",
                "Trạng thái",
            ]
        )
        self.tbl_full.setAlternatingRowColors(True)
        self.tbl_full.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_full.verticalHeader().setVisible(False)
        hdr = self.tbl_full.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_full.setColumnHidden(3, not show_archive_col)

        for r in range(source_table.rowCount()):
            src_chk = source_table.item(r, 0)
            chk = QTableWidgetItem()
            chk.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk.setCheckState(
                src_chk.checkState() if src_chk is not None else Qt.CheckState.Unchecked
            )
            chk.setData(Qt.ItemDataRole.UserRole, r)
            self.tbl_full.setItem(r, 0, chk)

            src_orig = source_table.item(r, 1)
            it_orig = QTableWidgetItem(src_orig.text() if src_orig else "")
            it_orig.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.tbl_full.setItem(r, 1, it_orig)

            src_tgt = source_table.item(r, 2)
            it_tgt = QTableWidgetItem(src_tgt.text() if src_tgt else "")
            it_tgt.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEditable
            )
            self.tbl_full.setItem(r, 2, it_tgt)

            src_cmb = source_table.cellWidget(r, 3)
            sub_txt = src_cmb.currentText() if isinstance(src_cmb, QComboBox) else ""
            it_sub = QTableWidgetItem(sub_txt)
            it_sub.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.tbl_full.setItem(r, 3, it_sub)

            src_st = source_table.item(r, 4)
            it_st = QTableWidgetItem(src_st.text() if src_st else "")
            it_st.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.tbl_full.setItem(r, 4, it_st)

        root.addWidget(self.tbl_full, 1)

        footer = QHBoxLayout()
        self.lbl_count = QLabel(f"Tổng: {source_table.rowCount()} tệp")
        self.btn_apply = QPushButton("✓ Áp dụng thay đổi && Đóng")
        self.btn_apply.setProperty("primary", True)
        self.btn_close = QPushButton("Đóng")
        footer.addWidget(self.lbl_count)
        footer.addStretch(1)
        footer.addWidget(self.btn_apply)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

        self.txt_filter.textChanged.connect(self._apply_filter)
        self.btn_sel_all.clicked.connect(lambda: self._set_visible_checked(True))
        self.btn_sel_none.clicked.connect(lambda: self._set_visible_checked(False))
        self.btn_apply.clicked.connect(self.apply_back_and_accept)
        self.btn_close.clicked.connect(self.reject)
        install_wheel_guard(self)

    def _apply_filter(self, text: str) -> None:
        q = (text or "").strip().lower()
        for r in range(self.tbl_full.rowCount()):
            o = (self.tbl_full.item(r, 1).text() if self.tbl_full.item(r, 1) else "").lower()
            t = (self.tbl_full.item(r, 2).text() if self.tbl_full.item(r, 2) else "").lower()
            self.tbl_full.setRowHidden(r, bool(q) and (q not in o and q not in t))

    def _set_visible_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for r in range(self.tbl_full.rowCount()):
            if not self.tbl_full.isRowHidden(r):
                it = self.tbl_full.item(r, 0)
                if it is not None:
                    it.setCheckState(state)

    def apply_back_and_accept(self) -> None:
        """Sync edited target filenames and checkbox states back to RenameView's main table."""
        self._source_table.blockSignals(True)
        for r in range(min(self.tbl_full.rowCount(), self._source_table.rowCount())):
            f_chk = self.tbl_full.item(r, 0)
            s_chk = self._source_table.item(r, 0)
            if f_chk is not None and s_chk is not None:
                s_chk.setCheckState(f_chk.checkState())
            f_tgt = self.tbl_full.item(r, 2)
            s_tgt = self._source_table.item(r, 2)
            if f_tgt is not None and s_tgt is not None:
                s_tgt.setText(f_tgt.text())
        self._source_table.blockSignals(False)
        self.accept()


class RenameView(QWidget):
    """Dedicated workspace for batch file renaming, copy-renaming, and Ban QLDA 6-folder archive filing."""

    files_updated = Signal()
    data_loaded = Signal()

    COL_CHECK = 0
    COL_ORIGINAL = 1
    COL_TARGET = 2
    COL_ARCHIVE_DIR = 3
    COL_STATUS = 4

    def __init__(
        self,
        doc_service: DocumentService,
        settings_service: SettingsService,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.settings_service = settings_service
        self.project_organizer = ProjectOrganizerService(doc_service.db)
        self._suppress_cb = suppress_cb
        self._task_slot = UiTaskSlot(self)
        self._scope_folder_id: int | None = None
        self._scope_folder_ids: list[int] = []
        self._documents: list[DocumentRecord] = []
        self._custom_targets: dict[int, str] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)

        # Header
        hdr = QHBoxLayout()
        lbl_title = QLabel("Đổi tên chuẩn & Lưu trữ hồ sơ Ban QLDA")
        lbl_title.setStyleSheet("font-size: 13.5pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl_title)
        hdr.addStretch(1)
        self.chk_only_unstandardized = QCheckBox("Chỉ hiện file chưa đúng chuẩn")
        self.btn_refresh = QPushButton("Làm mới danh sách")
        hdr.addWidget(self.chk_only_unstandardized)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # Compact side-by-side row for Naming Tokens & Save Modes (keeps tbl_files >= 260px even at 1280x720!)
        top_cfg_row = QHBoxLayout()
        top_cfg_row.setSpacing(8)

        # 1. Naming Token Builder (FlowLayout prevents button clipping at 1280px)
        gb_tokens = QGroupBox("1. Thành phần tên file")
        vt = QVBoxLayout(gb_tokens)
        vt.setContentsMargins(8, 6, 8, 6)
        vt.setSpacing(4)
        tok_wrap = QWidget()
        tok_flow = FlowLayout(tok_wrap, margin=0, h_spacing=6, v_spacing=4)
        self.chk_tok_date = QCheckBox("[Ngày]")
        self.chk_tok_type = QCheckBox("[Loại VB]")
        self.chk_tok_number = QCheckBox("[Số hiệu]")
        self.chk_tok_issuer = QCheckBox("[Cơ quan]")
        self.chk_tok_summary = QCheckBox("[Trích yếu]")

        self._token_checkboxes: list[tuple[str, QCheckBox]] = [
            (RENAME_TOKEN_DATE, self.chk_tok_date),
            (RENAME_TOKEN_DOC_TYPE, self.chk_tok_type),
            (RENAME_TOKEN_DOC_NUMBER, self.chk_tok_number),
            (RENAME_TOKEN_ISSUER, self.chk_tok_issuer),
            (RENAME_TOKEN_SUMMARY, self.chk_tok_summary),
        ]
        for _, cb in self._token_checkboxes:
            tok_flow.addWidget(cb)
        self.btn_rebuild_names = QPushButton("Áp dụng mẫu tên")
        tok_flow.addWidget(self.btn_rebuild_names)
        vt.addWidget(tok_wrap)

        self.lbl_pattern_preview = QLabel("")
        self.lbl_pattern_preview.setWordWrap(True)
        self.lbl_pattern_preview.setStyleSheet(
            "color: #0F4C75; background-color: #EFF6FF; padding: 4px 6px; "
            "border-radius: 4px; font-family: Consolas, monospace; font-size: 8.5pt;"
        )
        vt.addWidget(self.lbl_pattern_preview)
        top_cfg_row.addWidget(gb_tokens, 4)

        # 2. Save Modes & Ban QLDA Archive Filing
        gb_mode = QGroupBox("2. Chế độ lưu trữ && Kho Ban QLDA")
        vm = QVBoxLayout(gb_mode)
        vm.setContentsMargins(8, 6, 8, 6)
        vm.setSpacing(3)
        self.mode_group = QButtonGroup(self)
        self.rad_in_place = QRadioButton("Chế độ 1: Đổi tên trực tiếp (In-place)")
        self.rad_copy_folder = QRadioButton("Chế độ 2: Sao chép && đổi tên sang thư mục đích")
        self.rad_archive_qlda = QRadioButton("Chế độ 3: Lưu trữ cây Ban QLDA (01_Phap_ly → 06_GPMB)")
        self.mode_group.addButton(self.rad_in_place, 0)
        self.mode_group.addButton(self.rad_copy_folder, 1)
        self.mode_group.addButton(self.rad_archive_qlda, 2)
        vm.addWidget(self.rad_in_place)
        vm.addWidget(self.rad_copy_folder)
        vm.addWidget(self.rad_archive_qlda)

        target_row = QHBoxLayout()
        target_row.setSpacing(4)
        self.txt_target_dir = QLineEdit()
        self.txt_target_dir.setMinimumWidth(100)
        self.txt_target_dir.setPlaceholderText("Thư mục đích (Chế độ 2 / 3)...")
        self.btn_browse_target = QPushButton("Chọn...")
        self.cmb_archive_action = QComboBox()
        self.cmb_archive_action.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_archive_action.setMinimumContentsLength(10)
        self.cmb_archive_action.addItem("Sao chép (Copy)", "COPY")
        self.cmb_archive_action.addItem("Di chuyển (Move)", "MOVE")
        target_row.addWidget(self.txt_target_dir, 1)
        target_row.addWidget(self.btn_browse_target)
        target_row.addWidget(self.cmb_archive_action)
        vm.addLayout(target_row)
        top_cfg_row.addWidget(gb_mode, 6)
        root.addLayout(top_cfg_row)

        # 3. Editable Preview Table with responsive FlowLayout action toolbar + Fullscreen pop-out
        bar_wrap = QWidget()
        self.bar_sel_layout = FlowLayout(bar_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.btn_select_all = QPushButton("Chọn tất cả [✓]")
        self.btn_select_none = QPushButton("Bỏ chọn tất cả")
        self.lbl_summary = QLabel("0 tệp sẵn sàng")
        self.lbl_summary.setStyleSheet("font-weight: 600; color: #1B3A5C; padding: 0 6px;")
        self.btn_open_fullscreen = QPushButton("🖥️ Mở cửa sổ xem toàn bộ văn bản (Toàn màn hình)")
        self.btn_open_fullscreen.setToolTip(
            "Mở bảng xem trước đổi tên trong cửa sổ riêng rộng toàn màn hình để dễ rà soát & chỉnh sửa"
        )
        self.btn_smart_file_selected = QPushButton("🗂️ Xếp thư mục Dự án thông minh")
        self.btn_smart_file_selected.setToolTip(
            "Tự động đổi tên & xếp các tệp đã tích chọn vào 9 thư mục chuẩn của Dự án (có thể Hoàn tác)"
        )
        self.btn_execute = QPushButton("Thực thi Đổi tên && Lưu trữ")
        self.btn_execute.setProperty("primary", True)
        for w in (
            self.btn_select_all,
            self.btn_select_none,
            self.lbl_summary,
            self.btn_open_fullscreen,
            self.btn_smart_file_selected,
            self.btn_execute,
        ):
            self.bar_sel_layout.addWidget(w)
        root.addWidget(bar_wrap)

        self.tbl_files = QTableWidget(0, 5)
        self.tbl_files.setMinimumHeight(260)
        self.tbl_files.setHorizontalHeaderLabels(
            [
                "Chọn",
                "Tên file gốc (Hiện tại)",
                "Tên file đích (Nhấp đúp để chỉnh sửa)",
                "Thư mục lưu trữ Ban QLDA",
                "Trạng thái",
            ]
        )
        self.tbl_files.setAlternatingRowColors(True)
        self.tbl_files.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_files.verticalHeader().setVisible(False)
        hdr_tbl = self.tbl_files.horizontalHeader()
        hdr_tbl.setMinimumSectionSize(56)
        hdr_tbl.setSectionResizeMode(self.COL_CHECK, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(self.COL_ORIGINAL, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(self.COL_TARGET, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(self.COL_ARCHIVE_DIR, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.tbl_files, 1)

        # 4. Collapsible bottom Smart Project Filing & Undo History section (collapsed by default to preserve table space)
        self.smart_filing_collapsible = CollapsibleBox(
            "Cây Thư mục Dự án Chuẩn (Smart Project Filing) & Lịch sử Hoàn tác",
            collapsed=True,
        )
        self.smart_filing_panel = SmartProjectFilingPanel(
            self.project_organizer,
            self.settings_service,
            suppress_cb=self._suppress_cb,
            parent=self,
        )
        self.smart_filing_panel.files_changed.connect(self._on_smart_filing_files_changed)
        self.smart_filing_collapsible.set_content_widget(self.smart_filing_panel)
        root.addWidget(self.smart_filing_collapsible)

        # Signals
        for _, cb in self._token_checkboxes:
            cb.toggled.connect(self._on_token_changed)
        self.btn_rebuild_names.clicked.connect(self._rebuild_target_filenames)
        self.rad_in_place.toggled.connect(self._sync_mode_controls)
        self.rad_copy_folder.toggled.connect(self._sync_mode_controls)
        self.rad_archive_qlda.toggled.connect(self._sync_mode_controls)
        self.btn_browse_target.clicked.connect(self._browse_target_dir)
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        self.btn_select_none.clicked.connect(lambda: self._set_all_checked(False))
        self.btn_open_fullscreen.clicked.connect(self.open_fullscreen_dialog)
        self.btn_refresh.clicked.connect(self.reload)
        self.chk_only_unstandardized.toggled.connect(self.reload)
        self.btn_smart_file_selected.clicked.connect(self.smart_file_selected)
        self.btn_execute.clicked.connect(self.execute_selected)
        self.tbl_files.itemChanged.connect(self._on_table_item_changed)

        self._load_config_into_controls()
        install_wheel_guard(self)

    def build_fullscreen_dialog(self) -> RenameFullScreenDialog:
        """Create the pop-out full-screen Rename preview dialog."""
        return RenameFullScreenDialog(
            self.tbl_files,
            show_archive_col=(self.current_save_mode() == SAVE_MODE_ARCHIVE_BAN_QLDA),
            parent=self,
        )

    def open_fullscreen_dialog(self) -> bool:
        """Open `RenameFullScreenDialog` maximized and sync any edits/selections back."""
        dlg = self.build_fullscreen_dialog()
        dlg.showMaximized()
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        if accepted:
            for r in range(self.tbl_files.rowCount()):
                chk = self.tbl_files.item(r, self.COL_CHECK)
                tgt = self.tbl_files.item(r, self.COL_TARGET)
                if chk is not None and tgt is not None:
                    doc_id = chk.data(Qt.ItemDataRole.UserRole)
                    if isinstance(doc_id, int):
                        self._custom_targets[doc_id] = tgt.text().strip()
            self._update_selected_counter()
        return accepted

    def is_loading(self) -> bool:
        return self._task_slot.is_loading()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()

    def _load_config_into_controls(self) -> None:
        rcfg = self.settings_service.get_config().auto_rename
        active = set(rcfg.tokens)
        for tok, cb in self._token_checkboxes:
            cb.blockSignals(True)
            cb.setChecked(tok in active)
            cb.blockSignals(False)

        if rcfg.save_mode == SAVE_MODE_COPY_TO_FOLDER:
            self.rad_copy_folder.setChecked(True)
        elif rcfg.save_mode == SAVE_MODE_ARCHIVE_BAN_QLDA:
            self.rad_archive_qlda.setChecked(True)
        else:
            self.rad_in_place.setChecked(True)

        self.txt_target_dir.setText(rcfg.target_dir or "")
        idx_act = self.cmb_archive_action.findData(rcfg.archive_action)
        self.cmb_archive_action.setCurrentIndex(max(0, idx_act))
        self._update_pattern_preview()
        self._sync_mode_controls()

    def selected_tokens(self) -> list[str]:
        tokens = [tok for tok, cb in self._token_checkboxes if cb.isChecked()]
        return tokens or [RENAME_TOKEN_DATE, RENAME_TOKEN_DOC_TYPE, RENAME_TOKEN_DOC_NUMBER, RENAME_TOKEN_SUMMARY]

    def current_save_mode(self) -> str:
        if self.rad_copy_folder.isChecked():
            return SAVE_MODE_COPY_TO_FOLDER
        if self.rad_archive_qlda.isChecked():
            return SAVE_MODE_ARCHIVE_BAN_QLDA
        return SAVE_MODE_IN_PLACE

    def _update_pattern_preview(self) -> None:
        sample = build_standardized_filename(
            "scan.pdf",
            issue_date="2026-05-18",
            doc_type="Công văn",
            doc_number="128/BQLDA-KT",
            issuer_name="BAN QUẢN LÝ DỰ ÁN",
            summary="V/v thẩm định hồ sơ thiết kế bản vẽ thi công",
            tokens=self.selected_tokens(),
        )
        self.lbl_pattern_preview.setText(f"Ví dụ tên đích: {sample}")

    def _sync_mode_controls(self) -> None:
        mode = self.current_save_mode()
        needs_target = mode in (SAVE_MODE_COPY_TO_FOLDER, SAVE_MODE_ARCHIVE_BAN_QLDA)
        self.txt_target_dir.setEnabled(needs_target)
        self.btn_browse_target.setEnabled(needs_target)
        self.cmb_archive_action.setEnabled(mode == SAVE_MODE_ARCHIVE_BAN_QLDA)
        self.tbl_files.setColumnHidden(
            self.COL_ARCHIVE_DIR, mode != SAVE_MODE_ARCHIVE_BAN_QLDA
        )

    def _on_token_changed(self) -> None:
        self._update_pattern_preview()
        self._rebuild_target_filenames()

    def _browse_target_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn thư mục đích / Kho lưu trữ Ban QLDA",
            self.txt_target_dir.text().strip() or str(Path.home()),
        )
        if chosen:
            self.txt_target_dir.setText(chosen)

    def _persist_rename_preferences(self) -> None:
        cfg = self.settings_service.get_config()
        cfg.auto_rename.tokens = self.selected_tokens()
        cfg.auto_rename.save_mode = self.current_save_mode()
        cfg.auto_rename.archive_action = str(self.cmb_archive_action.currentData() or "COPY")
        cfg.auto_rename.target_dir = self.txt_target_dir.text().strip() or None
        self.settings_service.save_config()

    def set_scope_folder_ids(self, folder_ids: list[int] | tuple[int, ...] | None) -> None:
        """Filter Rename & Archive table strictly to consolidated project folders (or all when empty)."""
        clean = [int(fid) for fid in dict.fromkeys(folder_ids or []) if fid is not None]
        self._scope_folder_ids = clean
        self._scope_folder_id = clean[0] if len(clean) == 1 else None

    def set_scope_folder_id(self, folder_id: int | None) -> None:
        """Filter Rename & Archive table strictly to a monitored project folder (or all when None)."""
        self.set_scope_folder_ids([int(folder_id)] if folder_id is not None else None)

    def reload(self) -> None:
        """Load indexed documents asynchronously and populate the editable rename table."""
        only_unstd = self.chk_only_unstandardized.isChecked()
        scope_fid = self._scope_folder_id
        scope_fids = list(self._scope_folder_ids)

        def _work() -> list[DocumentRecord]:
            rows, _, _ = self.doc_service.list_documents(
                DocumentFilter(
                    file_sync_state=FileSyncState.READY.value,
                    folder_id=scope_fid if not scope_fids else None,
                    folder_ids=scope_fids,
                ),
                page=1,
                page_size=MAX_UI_BATCH_ROWS,
                sort_by="issue_date",
                sort_desc=True,
            )
            if only_unstd:
                rows = [r for r in rows if not is_standardized_filename(r.file_name)]
            return rows

        def _on_done(rows: list[DocumentRecord]) -> None:
            self._documents = list(rows)
            self._populate_table()
            self.smart_filing_panel.reload()
            self.data_loaded.emit()

        self._task_slot.submit(_work, _on_done)

    def _populate_table(self) -> None:
        tokens = self.selected_tokens()
        rcfg = self.settings_service.get_config().auto_rename
        self.tbl_files.blockSignals(True)
        with suspend_widget_updates(self.tbl_files):
            self.tbl_files.setRowCount(len(self._documents))
            for r, doc in enumerate(self._documents):
                doc_id = int(doc.id or 0)
                already_std = is_standardized_filename(doc.file_name)
                generated = build_standardized_filename(
                    doc.file_name,
                    issue_date=doc.issue_date,
                    doc_type=doc.doc_type,
                    doc_number=doc.doc_number,
                    issuer_name=doc.issuer_name,
                    summary=doc.summary,
                    tokens=tokens,
                    max_summary_words=rcfg.max_summary_words,
                    max_name_length=rcfg.max_name_length,
                )
                target_name = self._custom_targets.get(doc_id, generated)

                # Col 0: checkbox
                chk_item = QTableWidgetItem()
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, doc_id)
                chk_item.setCheckState(
                    Qt.CheckState.Unchecked
                    if (already_std and self.current_save_mode() == SAVE_MODE_IN_PLACE)
                    else Qt.CheckState.Checked
                )
                self.tbl_files.setItem(r, self.COL_CHECK, chk_item)

                # Col 1: original filename (read-only)
                orig_item = QTableWidgetItem(doc.file_name)
                orig_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                orig_item.setToolTip(doc.file_path)
                self.tbl_files.setItem(r, self.COL_ORIGINAL, orig_item)

                # Col 2: editable target filename
                tgt_item = QTableWidgetItem(target_name)
                tgt_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
                tgt_item.setToolTip("Nhấp đúp để chỉnh sửa tên file đích theo ý muốn")
                self.tbl_files.setItem(r, self.COL_TARGET, tgt_item)

                # Col 3: Ban QLDA archive subfolder selector
                default_sub = resolve_ban_qlda_archive_subfolder(
                    doc_type=doc.doc_type,
                    document_group=doc.document_group,
                    summary=doc.summary,
                )
                cmb_sub = QComboBox()
                for folder_name in BAN_QLDA_ARCHIVE_FOLDERS:
                    cmb_sub.addItem(folder_name, folder_name)
                idx_s = cmb_sub.findData(default_sub)
                cmb_sub.setCurrentIndex(max(0, idx_s))
                self.tbl_files.setCellWidget(r, self.COL_ARCHIVE_DIR, cmb_sub)

                # Col 4: status
                status_txt = "Đã đúng chuẩn" if already_std else "Sẵn sàng"
                st_item = QTableWidgetItem(status_txt)
                st_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.tbl_files.setItem(r, self.COL_STATUS, st_item)

        self.tbl_files.blockSignals(False)
        install_wheel_guard(self.tbl_files)
        self._sync_mode_controls()
        self._update_selected_counter()

    def _rebuild_target_filenames(self) -> None:
        self._custom_targets.clear()
        tokens = self.selected_tokens()
        rcfg = self.settings_service.get_config().auto_rename
        self.tbl_files.blockSignals(True)
        for r, doc in enumerate(self._documents):
            if r >= self.tbl_files.rowCount():
                break
            new_name = build_standardized_filename(
                doc.file_name,
                issue_date=doc.issue_date,
                doc_type=doc.doc_type,
                doc_number=doc.doc_number,
                issuer_name=doc.issuer_name,
                summary=doc.summary,
                tokens=tokens,
                max_summary_words=rcfg.max_summary_words,
                max_name_length=rcfg.max_name_length,
            )
            item = self.tbl_files.item(r, self.COL_TARGET)
            if item is not None:
                item.setText(new_name)
        self.tbl_files.blockSignals(False)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() == self.COL_TARGET:
            chk = self.tbl_files.item(item.row(), self.COL_CHECK)
            if chk is not None:
                doc_id = chk.data(Qt.ItemDataRole.UserRole)
                if isinstance(doc_id, int):
                    self._custom_targets[doc_id] = item.text().strip()
        elif item.column() == self.COL_CHECK:
            self._update_selected_counter()

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.tbl_files.blockSignals(True)
        for r in range(self.tbl_files.rowCount()):
            it = self.tbl_files.item(r, self.COL_CHECK)
            if it is not None:
                it.setCheckState(state)
        self.tbl_files.blockSignals(False)
        self._update_selected_counter()

    def _update_selected_counter(self) -> None:
        checked_cnt = 0
        for r in range(self.tbl_files.rowCount()):
            it = self.tbl_files.item(r, self.COL_CHECK)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                checked_cnt += 1
        self.lbl_summary.setText(
            f"Đã chọn {checked_cnt} / {self.tbl_files.rowCount()} tệp"
        )
        self.btn_execute.setText(f"Thực thi Đổi tên && Lưu trữ ({checked_cnt} tệp)")
        self.btn_execute.setEnabled(checked_cnt > 0)
        self.btn_smart_file_selected.setEnabled(checked_cnt > 0)

    def _on_smart_filing_files_changed(self) -> None:
        self.files_updated.emit()
        self.reload()

    def smart_file_selected(self, *, silent: bool = False) -> tuple[int, int, list[str]]:
        """Auto-rename & file checked documents into configured 9-folder standard project trees."""
        plan = self.build_plan_items()
        if not plan:
            if not silent:
                QMessageBox.information(
                    self, "Chưa chọn tệp", "Vui lòng tích chọn ít nhất 1 tệp để phân loại tự động."
                )
            return 0, 0, []
        cfg = self.settings_service.get_config()
        filed = 0
        skipped = 0
        errors: list[str] = []
        for item in plan:
            res = self.project_organizer.auto_file_document(
                item.doc_id,
                auto_rename=True,
                rename_config=cfg.auto_rename,
                confidence_threshold=cfg.smart_filing.confidence_threshold,
                route_low_confidence_to_inbox=cfg.smart_filing.route_low_confidence_to_inbox,
                suppress_cb=self._suppress_cb,
            )
            if res.status == "FILED":
                filed += 1
            elif res.status in ("SKIPPED_LOW_CONFIDENCE", "DEFERRED_PENDING_AI", "NO_PROJECT_ROOT"):
                skipped += 1
                errors.append(f"{item.source_path.name}: {res.message}")
            else:
                errors.append(f"{item.source_path.name}: {res.message}")

        self.smart_filing_panel.reload()
        self.files_updated.emit()
        self.reload()
        if not silent:
            msg = f"Đã tự động phân loại & xếp thư mục {filed} tệp (bỏ qua: {skipped})."
            if errors:
                QMessageBox.warning(self, "Hoàn tất phân loại thông minh", msg + "\n\n" + "\n".join(errors[:6]))
            else:
                QMessageBox.information(self, "Hoàn tất phân loại thông minh", msg)
        return filed, skipped, errors

    def build_plan_items(self) -> list[FileOperationPlanItem]:
        """Collect all checked rows with user-edited filenames and chosen Ban QLDA archive folders."""
        items: list[FileOperationPlanItem] = []
        for r, doc in enumerate(self._documents):
            if r >= self.tbl_files.rowCount() or doc.id is None:
                continue
            chk = self.tbl_files.item(r, self.COL_CHECK)
            if chk is None or chk.checkState() != Qt.CheckState.Checked:
                continue
            tgt_item = self.tbl_files.item(r, self.COL_TARGET)
            target_name = tgt_item.text().strip() if tgt_item is not None else doc.file_name
            cmb = self.tbl_files.cellWidget(r, self.COL_ARCHIVE_DIR)
            archive_sub = (
                str(cmb.currentData() or BAN_QLDA_ARCHIVE_FOLDERS[0])
                if isinstance(cmb, QComboBox)
                else BAN_QLDA_ARCHIVE_FOLDERS[0]
            )
            items.append(
                FileOperationPlanItem(
                    doc_id=doc.id,
                    source_path=Path(doc.file_path),
                    target_filename=target_name,
                    archive_subfolder=archive_sub,
                    selected=True,
                )
            )
        return items

    def execute_selected(self, *, silent: bool = False) -> tuple[int, int, list[str]]:
        """Run selected rename / copy / Ban QLDA archive operations and update SQLite when moved/renamed."""
        plan = self.build_plan_items()
        if not plan:
            if not silent:
                QMessageBox.information(
                    self, "Chưa chọn tệp", "Vui lòng tích chọn ít nhất 1 tệp để thực thi."
                )
            return 0, 0, []

        mode = self.current_save_mode()
        archive_action = str(self.cmb_archive_action.currentData() or "COPY")
        target_dir_txt = self.txt_target_dir.text().strip()
        target_root = Path(target_dir_txt) if target_dir_txt else None

        if mode in (SAVE_MODE_COPY_TO_FOLDER, SAVE_MODE_ARCHIVE_BAN_QLDA) and target_root is None:
            if not silent:
                QMessageBox.warning(
                    self,
                    "Thiếu thư mục đích",
                    "Vui lòng chọn thư mục đích / kho lưu trữ Ban QLDA trước khi thực thi.",
                )
            return 0, 0, ["Thiếu thư mục đích"]

        self._persist_rename_preferences()

        succeeded = 0
        skipped = 0
        errors: list[str] = []
        doc_by_id = {d.id: d for d in self._documents if d.id is not None}

        for item in plan:
            if self._suppress_cb is not None:
                self._suppress_cb(item.source_path)
            try:
                outcome = execute_file_operation(
                    item,
                    save_mode=mode,
                    target_root=target_root,
                    archive_action=archive_action,
                )
            except Exception as exc:
                errors.append(f"{item.source_path.name}: {exc}")
                continue

            if outcome.dest_path is not None and self._suppress_cb is not None:
                self._suppress_cb(outcome.dest_path)

            if outcome.action == "ERROR":
                errors.append(f"{item.source_path.name}: {outcome.message}")
            elif outcome.action == "SKIPPED":
                skipped += 1
            else:
                succeeded += 1
                doc = doc_by_id.get(item.doc_id)
                if outcome.db_path_changed and outcome.dest_path is not None and doc is not None:
                    st = outcome.dest_path.stat()
                    folder_root = Path(doc.folder_path)
                    try:
                        rel_path = outcome.dest_path.relative_to(folder_root).as_posix()
                    except ValueError:
                        rel_path = outcome.dest_path.name
                    self.doc_service.doc_repo.mark_moved(
                        item.doc_id,
                        new_folder_id=doc.folder_id,
                        new_file_path=str(outcome.dest_path),
                        new_folder_path=str(outcome.dest_path.parent)
                        if mode == SAVE_MODE_ARCHIVE_BAN_QLDA
                        else doc.folder_path,
                        new_relative_path=rel_path,
                        new_file_name=outcome.dest_path.name,
                        file_size=int(st.st_size),
                        mtime_ns=int(st.st_mtime_ns),
                    )
                    self.doc_service.doc_repo.sync_fts_document(item.doc_id)
                if outcome.dest_path is not None:
                    self.doc_service.audit_repo.record(
                        AuditLogEntry(
                            document_id=item.doc_id,
                            field_name="file_name",
                            action_type=AuditActionType.EDIT,
                            old_value=item.source_path.name,
                            new_value=outcome.dest_path.name,
                            changed_by="USER",
                            reason=f"Đổi tên & Lưu trữ ({mode}/{outcome.action})",
                        )
                    )

        self.files_updated.emit()
        self.reload()

        if not silent:
            msg = f"Đã xử lý thành công {succeeded} tệp (bỏ qua: {skipped}, lỗi: {len(errors)})."
            if errors:
                QMessageBox.warning(
                    self, "Hoàn tất (có cảnh báo)", msg + "\n\n" + "\n".join(errors[:8])
                )
            else:
                QMessageBox.information(self, "Hoàn tất Đổi tên & Lưu trữ", msg)

        return succeeded, skipped, errors
