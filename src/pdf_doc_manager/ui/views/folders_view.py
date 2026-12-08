"""Watched Folder management screen with 2-row responsive FlowLayout toolbars, Multi-Folder Project Consolidation & Google Drive 6 sync states."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.folder_service import (
    ConsolidatedProjectSummary,
    FolderService,
    FolderSummary,
    RedundantSubfolderCandidate,
)
from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import (
    WatchedFolder,
    compute_job_duration_ms,
    format_scan_duration,
    format_scan_timestamp,
)
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox
from pdf_doc_manager.ui.widgets.flow_layout import FlowLayout
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class FolderProjectConfigDialog(QDialog):
    """Dialog to assign a folder to an existing Unified Project or create a new Project + notification toggles."""

    def __init__(
        self,
        folder: WatchedFolder,
        parent: QWidget | None = None,
        *,
        existing_projects: list[tuple[str, str | None]] | None = None,
        title: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder = folder
        self._existing_projects: list[tuple[str, str | None]] = list(existing_projects or [])
        self.setWindowTitle(title or "Cấu hình Dự án & Thông báo riêng cho thư mục")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        lbl_path = QLabel(f"<b>Thư mục:</b> {folder.path}")
        lbl_path.setWordWrap(True)
        root.addWidget(lbl_path)

        # Unified Project assignment mode: Existing Project vs New Project
        gb_mode = QGroupBox("Gộp Dự án đa thư mục (Local / Google Drive)")
        vm = QVBoxLayout(gb_mode)
        vm.setSpacing(6)
        self.mode_group = QButtonGroup(self)
        self.rad_existing_project = QRadioButton("Gán vào Dự án có sẵn (gộp chung dữ liệu, KPI && thông báo)")
        self.rad_new_project = QRadioButton("Tạo Dự án mới / Đặt tên Dự án riêng")
        self.mode_group.addButton(self.rad_existing_project, 0)
        self.mode_group.addButton(self.rad_new_project, 1)

        self.cmb_existing_project = QComboBox()
        self.cmb_existing_project.setEditable(True)
        self.cmb_existing_project.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_existing_project.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_existing_project.setMinimumContentsLength(20)
        for pname, pcode in self._existing_projects:
            label = f"[{pcode}] {pname}" if pcode and pcode.lower() not in pname.lower() else pname
            self.cmb_existing_project.addItem(label, (pname, pcode))

        vm.addWidget(self.rad_existing_project)
        vm.addWidget(self.cmb_existing_project)
        vm.addWidget(self.rad_new_project)
        root.addWidget(gb_mode)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.txt_project_name = QLineEdit(folder.effective_project_name)
        self.txt_project_name.setPlaceholderText("VD: Dự án Cầu Sông Hồng")
        self.txt_project_code = QLineEdit(folder.project_code or "")
        self.txt_project_code.setPlaceholderText("VD: DA-CAU-SH (tùy chọn)")
        form.addRow("Tên Dự án:", self.txt_project_name)
        form.addRow("Mã Dự án:", self.txt_project_code)
        root.addLayout(form)

        # Pre-select mode cleanly
        matched_idx = -1
        cur_key = folder.unified_project_key
        for idx, (pname, _pcode) in enumerate(self._existing_projects):
            if " ".join(pname.split()).casefold() == cur_key:
                matched_idx = idx
                break
        if self._existing_projects and matched_idx >= 0:
            self.rad_existing_project.setChecked(True)
            self.cmb_existing_project.setCurrentIndex(matched_idx)
        elif self._existing_projects and folder.id is None:
            self.rad_new_project.setChecked(True)
        else:
            self.rad_new_project.setChecked(True)
            if not self._existing_projects:
                self.rad_existing_project.setEnabled(False)
                self.cmb_existing_project.setEnabled(False)

        gb_notify = QGroupBox("Bật/tắt thông báo riêng cho dự án này")
        vn = QVBoxLayout(gb_notify)
        self.chk_notify_new = QCheckBox("Thông báo khi có văn bản mới (notify_new_docs)")
        self.chk_notify_new.setChecked(bool(folder.notify_new_docs))
        self.chk_notify_urgent = QCheckBox("Thông báo văn bản Hỏa tốc / Thượng khẩn / Khẩn (notify_urgent)")
        self.chk_notify_urgent.setChecked(bool(folder.notify_urgent))
        self.chk_notify_overdue = QCheckBox("Cảnh báo văn bản quá hạn / sắp đến hạn SLA (notify_overdue_sla)")
        self.chk_notify_overdue.setChecked(bool(folder.notify_overdue_sla))
        vn.addWidget(self.chk_notify_new)
        vn.addWidget(self.chk_notify_urgent)
        vn.addWidget(self.chk_notify_overdue)
        root.addWidget(gb_notify)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_save = QPushButton("Lưu cấu hình dự án")
        self.btn_save.setProperty("primary", True)
        self.btn_cancel = QPushButton("Hủy")
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

        self.rad_existing_project.toggled.connect(self._sync_project_mode)
        self.cmb_existing_project.currentIndexChanged.connect(self._on_existing_project_picked)
        self.btn_save.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        self._sync_project_mode()
        install_wheel_guard(self)

    def _sync_project_mode(self) -> None:
        use_existing = self.rad_existing_project.isChecked() and self.cmb_existing_project.count() > 0
        self.cmb_existing_project.setEnabled(use_existing)
        if use_existing:
            self._on_existing_project_picked(self.cmb_existing_project.currentIndex())

    def _on_existing_project_picked(self, index: int) -> None:
        if not self.rad_existing_project.isChecked() or index < 0:
            return
        data = self.cmb_existing_project.itemData(index)
        if isinstance(data, tuple) and len(data) == 2:
            pname, pcode = data
            self.txt_project_name.setText(str(pname or ""))
            self.txt_project_code.setText(str(pcode or ""))

    def resolved_project_name(self) -> str:
        return self.txt_project_name.text().strip() or self.folder.effective_project_name

    def resolved_project_code(self) -> str | None:
        return self.txt_project_code.text().strip() or None


class FoldersView(QWidget):
    """Manages watched directories, Multi-Folder Project Consolidation, Google Drive sync visibility, and scan/extract triggers."""

    scan_folder_requested = Signal(int, bool)  # (folder_id, force_rescan)
    extract_folder_requested = Signal(int, bool)  # (folder_id, auto_ocr_main)
    retry_failed_requested = Signal(int)
    folders_changed = Signal()
    data_loaded = Signal()

    def __init__(
        self,
        folder_service: FolderService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder_service = folder_service
        self._task_slot = UiTaskSlot(self)
        self._summaries: list[FolderSummary] = []
        self._consolidated: list[ConsolidatedProjectSummary] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)

        hdr = QHBoxLayout()
        lbl = QLabel("Quản lý thư mục quét & Google Drive")
        lbl.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        self.btn_refresh = QPushButton("Làm mới")
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        note = QLabel(
            "Lưu ý Google Drive Desktop & Gộp Dự án: Bạn có thể gán nhiều thư mục (Local + Google Drive) vào "
            "cùng 1 Dự án để tổng hợp văn bản, KPI và thông báo. File ONLINE_ONLY không bị tải hàng loạt."
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background-color: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 4px; padding: 5px 10px;"
        )
        root.addWidget(note)

        # Responsive 2-row grouped FlowLayout toolbar (ZERO button truncation at 1280x720 / 1366x768)
        toolbar_frame = QFrame()
        toolbar_frame.setObjectName("FoldersToolbarFrame")
        toolbar_frame.setStyleSheet(
            "QFrame#FoldersToolbarFrame { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; }"
        )
        tb_v = QVBoxLayout(toolbar_frame)
        tb_v.setContentsMargins(10, 8, 10, 8)
        tb_v.setSpacing(6)

        # Row 1: Quản lý Thư mục & Dự án
        row1_box = QWidget()
        row1_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.toolbar_row1_layout = FlowLayout(row1_box, margin=0, h_spacing=8, v_spacing=6)
        lbl_row1 = QLabel("Quản lý Thư mục & Dự án:")
        lbl_row1.setStyleSheet("font-weight: 700; color: #334155; padding-right: 4px;")
        self.btn_add = QPushButton("+ Thêm thư mục")
        self.btn_add.setProperty("primary", True)
        self.btn_edit_project = QPushButton("✏️ Dự án && Thông báo")
        self.btn_edit_project.setToolTip(
            "Gán thư mục vào Dự án có sẵn hoặc tạo Dự án mới & bật/tắt thông báo Mới / Hỏa tốc / Quá hạn SLA"
        )
        self.btn_toggle_active = QPushButton("Bật/tắt theo dõi")
        self.btn_merge_subfolders = QPushButton("🔗 Gộp thư mục con")
        self.btn_merge_subfolders.setToolTip(
            "Gộp các thư mục con nằm bên trong thư mục mẹ đã quét vào thư mục mẹ (không quét lại, không mất dữ liệu).\n"
            "Giữ nguyên các thư mục con nếu anh đang quét riêng mà không thêm thư mục mẹ."
        )
        self.btn_remove = QPushButton("Xóa khỏi theo dõi")
        for w in (
            lbl_row1,
            self.btn_add,
            self.btn_edit_project,
            self.btn_toggle_active,
            self.btn_merge_subfolders,
            self.btn_remove,
        ):
            self.toolbar_row1_layout.addWidget(w)
        tb_v.addWidget(row1_box)

        # Row 2: Thao tác Quét & Trích xuất AI
        row2_box = QWidget()
        row2_box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.toolbar_row2_layout = FlowLayout(row2_box, margin=0, h_spacing=8, v_spacing=6)
        lbl_row2 = QLabel("Thao tác Quét & Trích xuất AI:")
        lbl_row2.setStyleSheet("font-weight: 700; color: #1B5E9E; padding-right: 4px;")
        self.btn_scan_inc = QPushButton("Quét ngay (Incremental)")
        self.btn_scan_full = QPushButton("Quét lại toàn bộ")
        self.btn_extract_ocr = QPushButton("Trích xuất + OCR văn bản chính")
        self.btn_retry_err = QPushButton("Thử lại file lỗi / chưa OCR")
        for w in (
            lbl_row2,
            self.btn_scan_inc,
            self.btn_scan_full,
            self.btn_extract_ocr,
            self.btn_retry_err,
        ):
            self.toolbar_row2_layout.addWidget(w)
        tb_v.addWidget(row2_box)

        self.toolbar_frame = toolbar_frame
        self._action_buttons: tuple[QPushButton, ...] = (
            self.btn_add,
            self.btn_edit_project,
            self.btn_toggle_active,
            self.btn_merge_subfolders,
            self.btn_remove,
            self.btn_scan_inc,
            self.btn_scan_full,
            self.btn_extract_ocr,
            self.btn_retry_err,
        )
        root.addWidget(toolbar_frame)

        # Consolidated Project Summary table (multi-folder totals)
        grp_proj = QGroupBox("Tổng hợp theo Dự án (Gộp đa thư mục Local / Google Drive)")
        vp = QVBoxLayout(grp_proj)
        vp.setContentsMargins(8, 6, 8, 6)
        self.tbl_project_summary = QTableWidget(0, 7)
        self.tbl_project_summary.setHorizontalHeaderLabels(
            [
                "Dự án hợp nhất / Mã DA",
                "Số thư mục",
                "Tổng file (Gộp)",
                "READY",
                "ONLINE_ONLY",
                "Lỗi",
                "Các đường dẫn thư mục nguồn",
            ]
        )
        self.tbl_project_summary.setAlternatingRowColors(True)
        self.tbl_project_summary.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_project_summary.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_project_summary.verticalHeader().setVisible(False)
        self.tbl_project_summary.setMaximumHeight(125)
        ps_hdr = self.tbl_project_summary.horizontalHeader()
        ps_hdr.setMinimumSectionSize(64)
        ps_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        ps_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        ps_hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        self.tbl_project_summary.setColumnWidth(0, 220)
        vp.addWidget(self.tbl_project_summary)
        root.addWidget(grp_proj)

        # Per-folder Folders Table
        self.tbl_folders = QTableWidget(0, 14)
        self.tbl_folders.setHorizontalHeaderLabels(
            [
                "ID",
                "Dự án / Mã DA",
                "Đường dẫn thư mục",
                "Thông báo (Mới/Khẩn/SLA)",
                "Google Drive",
                "Theo dõi",
                "Tổng file",
                FileSyncState.READY.value,
                FileSyncState.SYNCING.value,
                FileSyncState.ONLINE_ONLY.value,
                FileSyncState.LOCKED.value,
                FileSyncState.ERROR.value,
                FileSyncState.MISSING.value,
                "Quét gần nhất",
            ]
        )
        self.tbl_folders.setAlternatingRowColors(True)
        self.tbl_folders.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_folders.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl_folders.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_folders.verticalHeader().setVisible(False)
        fhdr = self.tbl_folders.horizontalHeader()
        fhdr.setMinimumSectionSize(52)
        for c in (0, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
            fhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        fhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        fhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.tbl_folders.setColumnWidth(1, 210)
        self.tbl_folders.setColumnWidth(2, 280)
        self.tbl_folders.setMinimumHeight(180)
        root.addWidget(self.tbl_folders, 2)

        # Recent scan jobs history (folded inside CollapsibleBox so main folders table has spacious height and rows never clip)
        self.jobs_collapsible = CollapsibleBox(
            "Lịch sử quét gần đây (độc lập theo từng thư mục)",
            collapsed=True,
        )
        self.tbl_jobs = QTableWidget(0, 12)
        self.tbl_jobs.setHorizontalHeaderLabels(
            [
                "Job #",
                "Trạng thái",
                "Thời gian quét (Bắt đầu)",
                "Thời gian cập nhật (Hoàn tất)",
                "Tổng thời gian quét",
                "Thành công / Lỗi",
                "Tổng file",
                "Mới",
                "Cập nhật",
                "Bỏ qua",
                "ONLINE_ONLY",
                "Lỗi",
            ]
        )
        self.tbl_jobs.setAlternatingRowColors(True)
        self.tbl_jobs.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_jobs.verticalHeader().setVisible(False)
        self.tbl_jobs.setMinimumHeight(140)
        jhdr = self.tbl_jobs.horizontalHeader()
        jhdr.setMinimumSectionSize(56)
        for c in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11):
            jhdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.jobs_collapsible.set_content_widget(self.tbl_jobs)
        root.addWidget(self.jobs_collapsible)

        # Connections
        self.btn_refresh.clicked.connect(self.reload)
        self.btn_add.clicked.connect(self.prompt_add_folder)
        self.btn_edit_project.clicked.connect(self.edit_selected_folder_project)
        self.tbl_folders.doubleClicked.connect(lambda _idx: self.edit_selected_folder_project())
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_toggle_active.clicked.connect(self._toggle_selected)
        self.btn_merge_subfolders.clicked.connect(self.prompt_merge_redundant_subfolders)
        self.btn_scan_inc.clicked.connect(lambda: self._emit_scan(False))
        self.btn_scan_full.clicked.connect(lambda: self._emit_scan(True))
        self.btn_extract_ocr.clicked.connect(self._emit_extract_ocr)
        self.btn_retry_err.clicked.connect(self._emit_retry_failed)
        install_wheel_guard(self)

    def is_loading(self) -> bool:
        return self._task_slot.is_loading()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()

    def _selected_summary(self) -> FolderSummary | None:
        row = self.tbl_folders.currentRow()
        if 0 <= row < len(self._summaries):
            return self._summaries[row]
        return None

    def selected_folder_id(self) -> int | None:
        sm = self._selected_summary()
        return sm.folder.id if sm else None

    def add_folder_path(
        self,
        folder_path: Path,
        *,
        project_name: str | None = None,
        project_code: str | None = None,
        notify_new_docs: bool = True,
        notify_urgent: bool = True,
        notify_overdue_sla: bool = True,
    ) -> int | None:
        fld = self.folder_service.add_folder(
            folder_path,
            project_name=project_name,
            project_code=project_code,
            notify_new_docs=notify_new_docs,
            notify_urgent=notify_urgent,
            notify_overdue_sla=notify_overdue_sla,
        )
        self.reload()
        self.folders_changed.emit()
        return fld.id

    def prompt_add_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa hồ sơ PDF")
        if not chosen:
            return
        folder_path = Path(chosen).expanduser().resolve()
        draft = WatchedFolder(
            path=str(folder_path),
            display_name=folder_path.name or str(folder_path),
            project_name=folder_path.name or str(folder_path),
        )
        existing_choices = self.folder_service.list_unified_project_choices()
        dlg = FolderProjectConfigDialog(
            draft,
            parent=self,
            existing_projects=existing_choices,
            title="Thêm thư mục & Gán vào Dự án",
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_fid = self.add_folder_path(
            folder_path,
            project_name=dlg.resolved_project_name(),
            project_code=dlg.resolved_project_code(),
            notify_new_docs=dlg.chk_notify_new.isChecked(),
            notify_urgent=dlg.chk_notify_urgent.isChecked(),
            notify_overdue_sla=dlg.chk_notify_overdue.isChecked(),
        )
        if new_fid is not None:
            covered = self.folder_service.find_redundant_subfolders(
                parent_folder_id=new_fid, include_different_project=False
            )
            if covered:
                self.prompt_merge_redundant_subfolders(candidates=covered)

    def prompt_merge_redundant_subfolders(
        self,
        *,
        candidates: list[RedundantSubfolderCandidate] | None = None,
        silent: bool = False,
    ) -> tuple[int, int]:
        """Confirm and merge redundant watched subfolders into their owning active parent folders."""
        items = (
            list(candidates)
            if candidates is not None
            else self.folder_service.find_redundant_subfolders(include_different_project=True)
        )
        if not items:
            if not silent:
                QMessageBox.information(
                    self,
                    "Không có thư mục con trùng lặp",
                    "Hiện không có thư mục con nào nằm bên trong thư mục mẹ đang bật.\n"
                    "(Nếu anh chỉ thêm riêng từng thư mục con mà không thêm thư mục mẹ, phần mềm luôn giữ nguyên.)",
                )
            return 0, 0
        if not silent:
            lines = [
                f"• [{c.child.id}] {c.child.path} ({c.child_doc_count} tệp)\n"
                f"    → gộp vào [{c.parent.id}] {c.parent.path}"
                for c in items
            ]
            reply = QMessageBox.question(
                self,
                "Gộp thư mục con vào thư mục mẹ",
                f"Phát hiện {len(items)} thư mục con nằm trong thư mục chính đang theo dõi:\n\n"
                + "\n".join(lines)
                + "\n\nChuyển toàn bộ hồ sơ về thư mục chính và xóa dòng thư mục con dư thừa?\n"
                "(Không quét lại, không mất dữ liệu hay chỉnh sửa.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return 0, 0
        merged = 0
        moved = 0
        for c in items:
            if c.child.id is None or c.parent.id is None:
                continue
            moved += self.folder_service.merge_subfolder_into_parent(int(c.child.id), int(c.parent.id))
            merged += 1
        self.reload()
        self.folders_changed.emit()
        if not silent:
            QMessageBox.information(
                self,
                "Đã gộp thư mục con",
                f"Đã gộp {merged} thư mục con vào thư mục chính (chuyển {moved} hồ sơ, không cần quét lại).",
            )
        return merged, moved

    def edit_selected_folder_project(self) -> bool:
        """Open dialog to assign folder to an existing Unified Project or edit Project Name/Code & notifications."""
        sm = self._selected_summary()
        if sm is None or sm.folder.id is None:
            return False
        existing_choices = self.folder_service.list_unified_project_choices()
        dlg = FolderProjectConfigDialog(
            sm.folder,
            parent=self,
            existing_projects=existing_choices,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        self.folder_service.update_folder_project_settings(
            sm.folder.id,
            project_name=dlg.resolved_project_name(),
            project_code=dlg.resolved_project_code(),
            notify_new_docs=dlg.chk_notify_new.isChecked(),
            notify_urgent=dlg.chk_notify_urgent.isChecked(),
            notify_overdue_sla=dlg.chk_notify_overdue.isChecked(),
        )
        self.reload()
        self.folders_changed.emit()
        return True

    def _remove_selected(self) -> None:
        sm = self._selected_summary()
        if sm is None or sm.folder.id is None:
            return
        reply = QMessageBox.question(
            self,
            "Xác nhận gỡ thư mục",
            f"Gỡ thư mục '{sm.folder.path}' khỏi danh sách theo dõi?\n"
            "(Không xóa file PDF gốc trên ổ cứng.)",
        )
        if reply == QMessageBox.StandardButton.Yes:
            outcome = self.folder_service.remove_folder(sm.folder.id)
            self.reload()
            self.folders_changed.emit()
            if outcome == "DEACTIVATED":
                QMessageBox.information(
                    self,
                    "Đã ngừng theo dõi",
                    "Thư mục đã được chuyển sang trạng thái Tạm dừng (ngừng quét/theo dõi) "
                    "để bảo toàn dữ liệu văn bản đã trích xuất và lịch sử kiểm duyệt.",
                )

    def _toggle_selected(self) -> None:
        sm = self._selected_summary()
        if sm is None or sm.folder.id is None:
            return
        self.folder_service.set_folder_active(sm.folder.id, not sm.folder.is_active)
        self.reload()
        self.folders_changed.emit()

    def _emit_scan(self, force_rescan: bool) -> None:
        fid = self.selected_folder_id()
        if fid is None and self._summaries:
            fid = self._summaries[0].folder.id
        if fid is not None:
            self.scan_folder_requested.emit(fid, force_rescan)

    def _emit_extract_ocr(self) -> None:
        fid = self.selected_folder_id()
        if fid is None and self._summaries:
            fid = self._summaries[0].folder.id
        if fid is not None:
            self.extract_folder_requested.emit(fid, True)

    def _emit_retry_failed(self) -> None:
        fid = self.selected_folder_id()
        if fid is None and self._summaries:
            fid = self._summaries[0].folder.id
        if fid is not None:
            self.retry_failed_requested.emit(fid)

    def reload(self) -> None:
        def _work() -> tuple[
            list[FolderSummary],
            list[ConsolidatedProjectSummary],
            list[Any],
            int,
        ]:
            summaries = self.folder_service.list_folders_with_stats()[:MAX_UI_BATCH_ROWS]
            consolidated = self.folder_service.list_consolidated_projects(summaries)
            jobs = self.folder_service.list_recent_jobs(limit=20)
            redundant_cnt = len(
                self.folder_service.find_redundant_subfolders(include_different_project=True)
            )
            return summaries, consolidated, jobs, redundant_cnt

        def _on_done(
            payload: tuple[
                list[FolderSummary],
                list[ConsolidatedProjectSummary],
                list[Any],
                int,
            ]
        ) -> None:
            summaries, consolidated, jobs, redundant_cnt = payload
            self.btn_merge_subfolders.setText(
                f"🔗 Gộp thư mục con ({redundant_cnt})" if redundant_cnt > 0 else "🔗 Gộp thư mục con"
            )
            self.btn_merge_subfolders.setEnabled(redundant_cnt > 0)
            with suspend_widget_updates(
                self.tbl_project_summary, self.tbl_folders, self.tbl_jobs
            ):
                self._summaries = summaries
                self._consolidated = consolidated

                # Populate Consolidated Project summary table
                self.tbl_project_summary.setRowCount(len(self._consolidated))
                for r, proj in enumerate(self._consolidated):
                    paths_joined = " | ".join(proj.folder_paths)
                    pvals = [
                        proj.effective_project_label,
                        f"{proj.folder_count} thư mục",
                        str(proj.total_files),
                        str(proj.ready_files),
                        str(proj.online_only_files),
                        str(proj.error_files),
                        paths_joined,
                    ]
                    for c, v in enumerate(pvals):
                        it = QTableWidgetItem(v)
                        it.setToolTip(v)
                        self.tbl_project_summary.setItem(r, c, it)

                # Populate Per-Folder table
                self.tbl_folders.setRowCount(len(self._summaries))
                for r, sm in enumerate(self._summaries):
                    f = sm.folder
                    notify_flags = "/".join(
                        flag
                        for flag, on in (
                            ("Mới", f.notify_new_docs),
                            ("Khẩn", f.notify_urgent),
                            ("SLA", f.notify_overdue_sla),
                        )
                        if on
                    ) or "Tắt"
                    vals = [
                        str(f.id or ""),
                        f.effective_project_label,
                        f.path,
                        notify_flags,
                        f"Có ({f.google_drive_mode})" if f.is_google_drive else "Local",
                        "Đang bật" if f.is_active else "Tạm dừng",
                        str(sm.total_files),
                        str(sm.ready_files),
                        str(sm.syncing_files),
                        str(sm.online_only_files),
                        str(sm.locked_files),
                        str(sm.error_files),
                        str(sm.missing_files),
                        (f.last_scanned_at or "Chưa quét")[:19].replace("T", " "),
                    ]
                    for c, v in enumerate(vals):
                        item = QTableWidgetItem(v)
                        item.setToolTip(v)
                        self.tbl_folders.setItem(r, c, item)
                if self._summaries and self.tbl_folders.currentRow() < 0:
                    self.tbl_folders.selectRow(0)

                # Populate recent scan jobs history
                self.tbl_jobs.setRowCount(len(jobs))
                for r, j in enumerate(jobs):
                    st_code = j.status.value if hasattr(j.status, "value") else str(j.status)
                    dur_ms = compute_job_duration_ms(j)
                    denom = j.processed_files or j.total_files
                    ok_cnt = max(0, int(j.processed_files) - int(j.error_files))
                    vals = [
                        str(j.id or ""),
                        st_code,
                        format_scan_timestamp(j.started_at),
                        format_scan_timestamp(
                            j.finished_at,
                            fallback="Đang chạy..." if st_code == "RUNNING" else "—",
                        ),
                        format_scan_duration(
                            dur_ms,
                            file_count=denom,
                            running_label="Đang chạy..." if st_code == "RUNNING" else "—",
                        ),
                        f"{ok_cnt}/{j.error_files}",
                        str(j.total_files),
                        str(j.new_files),
                        str(j.updated_files),
                        str(j.skipped_files),
                        str(j.online_only_files),
                        str(j.error_files),
                    ]
                    for c, v in enumerate(vals):
                        cell = QTableWidgetItem(v)
                        cell.setToolTip(v)
                        self.tbl_jobs.setItem(r, c, cell)
            self.data_loaded.emit()

        self._task_slot.submit(_work, _on_done)
