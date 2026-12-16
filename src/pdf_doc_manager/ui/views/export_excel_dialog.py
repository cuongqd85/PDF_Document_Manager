"""Modal dialog for configuring and executing offline Excel catalog export."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentFilter
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportResult,
    ExcelExportService,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.infrastructure.export.excel_exporter import (
    AUDIT_EXPORT_COLUMN_KEYS,
    COLUMN_SPEC_BY_KEY,
    DEFAULT_EXPORT_COLUMNS,
    ExcelExportError,
)
from pdf_doc_manager.ui.workers.export_worker import ExcelExportWorker


class ExcelExportDialog(QDialog):
    """Configures scope, columns, destination, and runs async OpenPyXL export."""

    def __init__(
        self,
        export_service: ExcelExportService,
        settings_service: SettingsService,
        current_filter: DocumentFilter,
        *,
        sort_by: str = "issue_date",
        sort_desc: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.export_service = export_service
        self.settings_service = settings_service
        self.current_filter = current_filter
        self.sort_by = sort_by
        self.sort_desc = sort_desc
        self._worker: ExcelExportWorker | None = None
        self._last_result: ExcelExportResult | None = None

        self.setWindowTitle("Xuất danh mục tài liệu ra Excel (.xlsx)")
        self.resize(620, 640)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # 1. Scope selection with real counts (independent of Catalog pagination)
        self.filtered_count = self.export_service.count_matching(
            self.current_filter, export_all=False
        )
        self.total_count = self.export_service.count_matching(export_all=True)

        gb_scope = QGroupBox("Phạm vi dữ liệu xuất")
        vs = QVBoxLayout(gb_scope)
        self.rad_filtered = QRadioButton(
            f"Xuất theo bộ lọc hiện tại ({self.filtered_count} văn bản — toàn bộ kết quả lọc)"
        )
        self.rad_all = QRadioButton(
            f"Xuất toàn bộ danh mục trong cơ sở dữ liệu ({self.total_count} văn bản)"
        )
        if self.filtered_count < self.total_count:
            self.rad_filtered.setChecked(True)
        else:
            self.rad_all.setChecked(True)
        vs.addWidget(self.rad_filtered)
        vs.addWidget(self.rad_all)
        root.addWidget(gb_scope)

        # 2. Column selection & ordering
        gb_cols = QGroupBox("Chọn và sắp xếp cột xuất Excel")
        vc = QVBoxLayout(gb_cols)
        col_btn_row = QHBoxLayout()
        self.btn_col_all = QPushButton("Chọn tất cả")
        self.btn_col_none = QPushButton("Bỏ chọn tất cả")
        self.btn_col_default = QPushButton(f"Mặc định ({len(DEFAULT_EXPORT_COLUMNS)} cột)")
        self.btn_col_audit = QPushButton("📋 Cột Kiểm kê (Thanh tra)")
        self.btn_col_audit.setToolTip(
            "Chọn nhanh 12 cột chuẩn Thanh tra / Kiểm toán, tự bật Link tương đối (copy sang USB không gãy link) & Sheet Tổng hợp kiểm kê"
        )
        self.btn_col_up = QPushButton("▲ Lên")
        self.btn_col_down = QPushButton("▼ Xuống")
        for b in (
            self.btn_col_all,
            self.btn_col_none,
            self.btn_col_default,
            self.btn_col_audit,
            self.btn_col_up,
            self.btn_col_down,
        ):
            col_btn_row.addWidget(b)
        col_btn_row.addStretch(1)
        vc.addLayout(col_btn_row)

        self.list_columns = QListWidget()
        self.list_columns.setMinimumHeight(210)
        vc.addWidget(self.list_columns)
        root.addWidget(gb_cols, 1)

        # 3. Output path & hyperlink options
        gb_out = QGroupBox("Tệp Excel đầu ra")
        vo = QVBoxLayout(gb_out)

        dir_row = QHBoxLayout()
        dir_row.addWidget(QLabel("Thư mục:"))
        default_dir = self._resolve_initial_dir()
        self.txt_dir = QLineEdit(str(default_dir))
        self.btn_browse_dir = QPushButton("Chọn thư mục...")
        dir_row.addWidget(self.txt_dir, 1)
        dir_row.addWidget(self.btn_browse_dir)
        vo.addLayout(dir_row)

        file_row = QHBoxLayout()
        file_row.addWidget(QLabel("Tên file:"))
        self.txt_filename = QLineEdit(ExcelExportService.default_filename())
        file_row.addWidget(self.txt_filename, 1)
        vo.addLayout(file_row)

        self.chk_relative_links = QCheckBox(
            "Sử dụng đường dẫn tương đối cho Link PDF (copy sang USB nộp kiểm toán không gãy link)"
        )
        self.chk_audit_summary = QCheckBox(
            "📋 Kèm Sheet 'Tổng hợp kiểm kê' (Thống kê theo Nhóm / Loại VB / Thư mục / Năm)"
        )
        self.chk_audit_summary.setChecked(True)
        vo.addWidget(self.chk_relative_links)
        vo.addWidget(self.chk_audit_summary)
        root.addWidget(gb_out)

        # 4. Progress & actions
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        root.addWidget(self.progress)
        root.addWidget(self.lbl_status)

        act_row = QHBoxLayout()
        self.btn_open_xlsx = QPushButton("Mở file Excel")
        self.btn_open_xlsx.hide()
        self.btn_open_folder = QPushButton("Mở thư mục")
        self.btn_open_folder.hide()
        act_row.addWidget(self.btn_open_xlsx)
        act_row.addWidget(self.btn_open_folder)
        act_row.addStretch(1)

        self.btn_export = QPushButton("Xuất Excel")
        self.btn_export.setProperty("primary", True)
        self.btn_cancel = QPushButton("Đóng")
        act_row.addWidget(self.btn_export)
        act_row.addWidget(self.btn_cancel)
        root.addLayout(act_row)

        # Signals
        self.btn_col_all.clicked.connect(lambda: self._set_all_columns(True))
        self.btn_col_none.clicked.connect(lambda: self._set_all_columns(False))
        self.btn_col_default.clicked.connect(self._reset_default_columns)
        self.btn_col_audit.clicked.connect(self.apply_audit_preset)
        self.btn_col_up.clicked.connect(lambda: self._move_column(-1))
        self.btn_col_down.clicked.connect(lambda: self._move_column(1))
        self.btn_browse_dir.clicked.connect(self._browse_dir)
        self.btn_export.clicked.connect(self.start_export)
        self.btn_cancel.clicked.connect(self._on_cancel_or_close)
        self.btn_open_xlsx.clicked.connect(self._open_exported_file)
        self.btn_open_folder.clicked.connect(self._open_exported_dir)

        self._load_columns()

    def _resolve_initial_dir(self) -> Path:
        saved = self.settings_service.get_ui_setting("excel_export_last_dir")
        if isinstance(saved, str) and saved.strip():
            p = Path(saved)
            if p.exists() and p.is_dir():
                return p
        docs_dir = Path.home() / "Documents"
        if docs_dir.exists() and docs_dir.is_dir():
            return docs_dir
        return Path.home()

    def _load_columns(self) -> None:
        saved = self.settings_service.get_ui_setting("excel_export_columns")
        self.list_columns.clear()
        if isinstance(saved, list) and saved:
            selected_set = [str(k) for k in saved if str(k) in COLUMN_SPEC_BY_KEY]
            ordered_keys = list(selected_set)
            for spec in DEFAULT_EXPORT_COLUMNS:
                if spec.key not in ordered_keys:
                    ordered_keys.append(spec.key)
            for key in ordered_keys:
                spec = COLUMN_SPEC_BY_KEY[key]
                self._add_column_item(spec.key, spec.header, checked=(key in selected_set))
        else:
            for spec in DEFAULT_EXPORT_COLUMNS:
                self._add_column_item(spec.key, spec.header, checked=True)

    def _add_column_item(self, key: str, header: str, *, checked: bool) -> None:
        item = QListWidgetItem(header)
        item.setData(Qt.ItemDataRole.UserRole, key)
        item.setFlags(
            item.flags() | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable
        )
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.list_columns.addItem(item)

    def _set_all_columns(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.list_columns.count()):
            item = self.list_columns.item(i)
            if item is not None:
                item.setCheckState(state)

    def _reset_default_columns(self) -> None:
        self.list_columns.clear()
        for spec in DEFAULT_EXPORT_COLUMNS:
            self._add_column_item(spec.key, spec.header, checked=True)

    def apply_audit_preset(self) -> None:
        """One-click preset for Audit / Inspection dossier inventory (12 clean columns + relative links + summary sheet)."""
        self.list_columns.clear()
        audit_set = set(AUDIT_EXPORT_COLUMN_KEYS)
        for key in AUDIT_EXPORT_COLUMN_KEYS:
            spec = COLUMN_SPEC_BY_KEY.get(key)
            if spec is not None:
                self._add_column_item(spec.key, spec.header, checked=True)
        for spec in DEFAULT_EXPORT_COLUMNS:
            if spec.key not in audit_set:
                self._add_column_item(spec.key, spec.header, checked=False)
        self.chk_relative_links.setChecked(True)
        self.chk_audit_summary.setChecked(True)

    def _move_column(self, delta: int) -> None:
        row = self.list_columns.currentRow()
        if row < 0:
            return
        new_row = row + delta
        if not (0 <= new_row < self.list_columns.count()):
            return
        item = self.list_columns.takeItem(row)
        if item is not None:
            self.list_columns.insertItem(new_row, item)
            self.list_columns.setCurrentRow(new_row)

    def selected_column_keys(self) -> list[str]:
        keys: list[str] = []
        for i in range(self.list_columns.count()):
            item = self.list_columns.item(i)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                k = item.data(Qt.ItemDataRole.UserRole)
                if isinstance(k, str):
                    keys.append(k)
        return keys

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục lưu file Excel", self.txt_dir.text().strip()
        )
        if chosen:
            self.txt_dir.setText(chosen)

    def build_output_path(self) -> Path:
        folder = Path(self.txt_dir.text().strip() or str(Path.home()))
        fname = self.txt_filename.text().strip()
        return folder / fname

    def start_export(self, *, confirm_overwrite: bool = True) -> bool:
        cols = self.selected_column_keys()
        if not cols:
            QMessageBox.warning(
                self, "Thiếu cột xuất", "Vui lòng chọn ít nhất một cột để xuất Excel."
            )
            return False

        raw_path = self.build_output_path()
        try:
            target_path = self.export_service.validate_output_path(raw_path)
        except ExcelExportError as exc:
            QMessageBox.warning(self, "Đường dẫn không hợp lệ", str(exc))
            return False

        export_all = self.rad_all.isChecked()
        matching = self.export_service.count_matching(
            self.current_filter, export_all=export_all
        )
        if matching == 0:
            QMessageBox.warning(
                self,
                "Không có dữ liệu",
                "Không có dữ liệu phù hợp trong phạm vi đã chọn để xuất Excel.",
            )
            return False

        if confirm_overwrite and target_path.exists():
            ans = QMessageBox.question(
                self,
                "Xác nhận ghi đè",
                f"Tệp '{target_path.name}' đã tồn tại.\nBạn có muốn ghi đè không?",
            )
            if ans != QMessageBox.StandardButton.Yes:
                return False

        # Persist user column & folder preferences
        self.settings_service.set_ui_setting("excel_export_columns", cols)
        self.settings_service.set_ui_setting(
            "excel_export_last_dir", str(target_path.parent)
        )

        req = ExcelExportRequest(
            output_path=target_path,
            export_all=export_all,
            doc_filter=self.current_filter,
            sort_by=self.sort_by,
            sort_desc=self.sort_desc,
            selected_columns=cols,
            use_relative_links=self.chk_relative_links.isChecked(),
            include_audit_summary_sheet=self.chk_audit_summary.isChecked(),
        )

        self.btn_export.setEnabled(False)
        self.btn_cancel.setText("Hủy xuất")
        self.progress.setValue(0)
        self.progress.show()
        self.lbl_status.setStyleSheet("color: #1B3A5C;")
        self.lbl_status.setText(f"Đang xuất {matching} văn bản ra Excel...")

        worker = ExcelExportWorker(self.export_service.db, req, parent=self)
        worker.progress_changed.connect(self._on_progress)
        worker.finished_ok.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        worker.cancelled.connect(self._on_cancelled)
        self._worker = worker
        worker.start()
        return True

    def _on_progress(self, done: int, total: int) -> None:
        pct = int((done / max(1, total)) * 100)
        self.progress.setValue(pct)
        self.lbl_status.setText(f"Đang ghi dữ liệu Excel: {done}/{total}...")

    def _on_finished(self, result: object) -> None:
        self._cleanup_worker()
        assert isinstance(result, ExcelExportResult)
        self._last_result = result
        self.progress.setValue(100)
        self.lbl_status.setStyleSheet("color: #137333; font-weight: 600;")
        self.lbl_status.setText(
            f"Xuất thành công {result.exported_count} văn bản ({result.column_count} cột) "
            f"tới: {result.output_path}"
        )
        self.btn_export.setEnabled(True)
        self.btn_cancel.setText("Đóng")
        self.btn_open_xlsx.show()
        self.btn_open_folder.show()

    def _on_failed(self, err_msg: str) -> None:
        self._cleanup_worker()
        self.progress.hide()
        self.lbl_status.setStyleSheet("color: #C5221F; font-weight: 600;")
        self.lbl_status.setText(err_msg)
        self.btn_export.setEnabled(True)
        self.btn_cancel.setText("Đóng")
        QMessageBox.critical(self, "Lỗi xuất Excel", err_msg)

    def _on_cancelled(self) -> None:
        self._cleanup_worker()
        self.progress.hide()
        self.lbl_status.setStyleSheet("color: #B06000;")
        self.lbl_status.setText("Đã hủy xuất Excel.")
        self.btn_export.setEnabled(True)
        self.btn_cancel.setText("Đóng")

    def _cleanup_worker(self) -> None:
        if self._worker is not None:
            self._worker.wait(5000)
            self._worker.deleteLater()
            self._worker = None

    def _on_cancel_or_close(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
        else:
            self.accept()

    def _open_exported_file(self) -> None:
        if self._last_result and self._last_result.output_path.exists():
            if hasattr(os, "startfile"):
                os.startfile(str(self._last_result.output_path))  # type: ignore[attr-defined]

    def _open_exported_dir(self) -> None:
        if self._last_result and self._last_result.output_path.parent.exists():
            if hasattr(os, "startfile"):
                os.startfile(str(self._last_result.output_path.parent))  # type: ignore[attr-defined]

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self._worker.wait(5000)
        super().closeEvent(event)
