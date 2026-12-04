"""Watched Folder management screen supporting Google Drive 6 sync states and async QThreadPool loading."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.folder_service import FolderService, FolderSummary
from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import (
    WatchedFolder,
    compute_job_duration_ms,
    format_scan_duration,
    format_scan_timestamp,
)
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


class FolderProjectConfigDialog(QDialog):
    """Dialog to edit a monitored folder's Project Name/Code and per-folder notification toggles."""

    def __init__(
        self,
        folder: WatchedFolder,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.folder = folder
        self.setWindowTitle("Cấu hình Dự án & Thông báo riêng cho thư mục")
        self.setMinimumWidth(480)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        lbl_path = QLabel(f"<b>Thư mục:</b> {folder.path}")
        lbl_path.setWordWrap(True)
        root.addWidget(lbl_path)

        form = QFormLayout()
        self.txt_project_name = QLineEdit(folder.effective_project_name)
        self.txt_project_name.setPlaceholderText("VD: Dự án Cầu Sông Hồng")
        self.txt_project_code = QLineEdit(folder.project_code or "")
        self.txt_project_code.setPlaceholderText("VD: DA-CAU-SH (tùy chọn)")
        form.addRow("Tên Dự án:", self.txt_project_name)
        form.addRow("Mã Dự án:", self.txt_project_code)
        root.addLayout(form)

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

        self.btn_save.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)


class FoldersView(QWidget):
    """Manages watched directories, Google Drive sync visibility, and scan/extract triggers."""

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

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        lbl = QLabel("Quản lý thư mục quét & Google Drive")
        lbl.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        self.btn_refresh = QPushButton("Làm mới")
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        note = QLabel(
            "Lưu ý Google Drive Desktop: file ở trạng thái ONLINE_ONLY (chỉ trên cloud) không bị coi là lỗi "
            "và hệ thống tuyệt đối không tự động tải hàng loạt hay thay đổi trạng thái đồng bộ của Google Drive."
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background-color: #EFF6FF; color: #1E3A8A; border: 1px solid #BFDBFE; "
            "border-radius: 4px; padding: 6px 10px;"
        )
        root.addWidget(note)

        # Toolbar
        tb = QHBoxLayout()
        self.btn_add = QPushButton("+ Thêm thư mục")
        self.btn_add.setProperty("primary", True)
        self.btn_edit_project = QPushButton("✏️ Dự án & Thông báo")
        self.btn_edit_project.setToolTip(
            "Gán Tên/Mã Dự án riêng và bật/tắt thông báo Mới / Hỏa tốc / Quá hạn SLA cho thư mục đang chọn"
        )
        self.btn_remove = QPushButton("Xóa khỏi theo dõi")
        self.btn_toggle_active = QPushButton("Bật/tắt theo dõi")
        self.btn_scan_inc = QPushButton("Quét ngay (Incremental)")
        self.btn_scan_full = QPushButton("Quét lại toàn bộ")
        self.btn_extract_ocr = QPushButton("Trích xuất + OCR văn bản chính")
        self.btn_retry_err = QPushButton("Thử lại file lỗi / chưa OCR")

        for b in (
            self.btn_add,
            self.btn_edit_project,
            self.btn_remove,
            self.btn_toggle_active,
            self.btn_scan_inc,
            self.btn_scan_full,
            self.btn_extract_ocr,
            self.btn_retry_err,
        ):
            tb.addWidget(b)
        tb.addStretch(1)
        root.addLayout(tb)

        # Folders Table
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
        self.tbl_folders.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_folders.setColumnWidth(0, 40)
        self.tbl_folders.setColumnWidth(1, 185)
        self.tbl_folders.setColumnWidth(2, 240)
        self.tbl_folders.setColumnWidth(3, 155)
        self.tbl_folders.setColumnWidth(13, 145)
        root.addWidget(self.tbl_folders, 2)

        # Recent scan jobs history
        grp_jobs = QGroupBox("Lịch sử quét gần đây")
        vj = QVBoxLayout(grp_jobs)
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
        self.tbl_jobs.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.tbl_jobs.setColumnWidth(0, 55)
        self.tbl_jobs.setColumnWidth(1, 95)
        self.tbl_jobs.setColumnWidth(2, 160)
        self.tbl_jobs.setColumnWidth(3, 175)
        self.tbl_jobs.setColumnWidth(4, 165)
        self.tbl_jobs.setColumnWidth(5, 140)
        vj.addWidget(self.tbl_jobs)
        root.addWidget(grp_jobs, 1)

        # Connections
        self.btn_refresh.clicked.connect(self.reload)
        self.btn_add.clicked.connect(self.prompt_add_folder)
        self.btn_edit_project.clicked.connect(self.edit_selected_folder_project)
        self.tbl_folders.doubleClicked.connect(lambda _idx: self.edit_selected_folder_project())
        self.btn_remove.clicked.connect(self._remove_selected)
        self.btn_toggle_active.clicked.connect(self._toggle_selected)
        self.btn_scan_inc.clicked.connect(lambda: self._emit_scan(False))
        self.btn_scan_full.clicked.connect(lambda: self._emit_scan(True))
        self.btn_extract_ocr.clicked.connect(self._emit_extract_ocr)
        self.btn_retry_err.clicked.connect(self._emit_retry_failed)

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

    def add_folder_path(self, folder_path: Path) -> int | None:
        fld = self.folder_service.add_folder(folder_path)
        self.reload()
        self.folders_changed.emit()
        return fld.id

    def prompt_add_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa hồ sơ PDF")
        if chosen:
            self.add_folder_path(Path(chosen))

    def edit_selected_folder_project(self) -> bool:
        """Open dialog to edit Project Name/Code and per-folder notification toggles."""
        sm = self._selected_summary()
        if sm is None or sm.folder.id is None:
            return False
        dlg = FolderProjectConfigDialog(sm.folder, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        self.folder_service.update_folder_project_settings(
            sm.folder.id,
            project_name=dlg.txt_project_name.text().strip() or sm.folder.effective_project_name,
            project_code=dlg.txt_project_code.text().strip() or None,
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
        def _work() -> tuple[list[FolderSummary], list[Any]]:
            summaries = self.folder_service.list_folders_with_stats()[:MAX_UI_BATCH_ROWS]
            jobs = self.folder_service.list_recent_jobs(limit=20)
            return summaries, jobs

        def _on_done(payload: tuple[list[FolderSummary], list[Any]]) -> None:
            summaries, jobs = payload
            with suspend_widget_updates(self.tbl_folders, self.tbl_jobs):
                self._summaries = summaries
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
