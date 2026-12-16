"""Dedicated 'Đổi tên & Lưu trữ' tab with customizable naming tokens, editable targets & Ban QLDA Archive Filing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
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
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.file_renamer import (
    FileOperationPlanItem,
    _is_file_safe,
    _stat_safe,
    build_standardized_filename,
    execute_file_operation,
    fit_filename_to_path_limit,
    is_contract_or_minutes_doc,
    is_design_or_survey_dossier_doc,
    is_document_renamed,
    is_document_unextracted,
    is_standard_doc,
    is_standardized_filename,
    is_table_doc,
    resolve_ban_qlda_archive_subfolder,
    resolve_live_source_path,
)
from pdf_doc_manager.application.rename_history_service import (
    RenameHistoryService,
    new_rename_batch_id,
    tag_reason_with_batch,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import (
    RENAME_MODE_AUTO,
    RENAME_MODE_MANUAL,
    RENAME_MODE_OFF,
    AutoRenameConfig,
)
from pdf_doc_manager.constants import (
    BAN_QLDA_ARCHIVE_FOLDERS,
    RENAME_DATE_FMT_DOT,
    RENAME_DATE_FMT_ISO,
    RENAME_DATE_FMT_YYMMDD,
    RENAME_DATE_FMT_YYYYMMDD,
    RENAME_NAMING_PRESETS,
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
from pdf_doc_manager.ui.widgets.pdf_viewer import LruPdfPageImageCache, PdfViewerWidget
from pdf_doc_manager.ui.widgets.project_tree_manager import SmartProjectFilingPanel
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    MAX_UI_BATCH_ROWS,
    UiTaskSlot,
    suspend_widget_updates,
)


_DATE_FORMAT_CHOICES: tuple[tuple[str, str], ...] = (
    (RENAME_DATE_FMT_YYMMDD, "YYMMDD (260722)"),
    (RENAME_DATE_FMT_YYYYMMDD, "YYYYMMDD (20260722)"),
    (RENAME_DATE_FMT_ISO, "YYYY-MM-DD (2026-07-22)"),
    (RENAME_DATE_FMT_DOT, "YY.MM.DD (26.07.22)"),
)
_SEPARATOR_CHOICES: tuple[tuple[str, str], ...] = (
    ("_", "Gạch dưới (_)"),
    ("-", "Gạch ngang (-)"),
    (" ", "Khoảng trắng ( )"),
)


class CustomNamingBuilderDialog(QDialog):
    """Interactive personal filename builder (Option A defaults + arbitrary custom template & live 3-doc preview)."""

    def __init__(
        self,
        initial_config: AutoRenameConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tùy biến Quy tắc Đặt tên File Cá nhân")
        self.setMinimumSize(680, 520)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        lbl_intro = QLabel(
            "Chọn mẫu có sẵn (mặc định Phương án A gọn chuẩn Ban QLDA) hoặc tự xây dựng mẫu riêng theo ý cá nhân "
            "bằng các biến như <code>{date}</code>, <code>{doc_type}</code>, <code>{doc_number}</code>, "
            "<code>{issuer}</code>, <code>{summary}</code>."
        )
        lbl_intro.setWordWrap(True)
        lbl_intro.setStyleSheet("color: #334155;")
        root.addWidget(lbl_intro)

        # Preset row
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("<b>Áp dụng nhanh mẫu gợi ý:</b>"))
        self.cmb_preset = QComboBox()
        self.cmb_preset.addItem("— Chọn mẫu gợi ý —", "")
        for pid, pdata in RENAME_NAMING_PRESETS.items():
            self.cmb_preset.addItem(str(pdata["label"]), pid)
        preset_row.addWidget(self.cmb_preset, 1)
        root.addLayout(preset_row)

        # Format options group
        gb_opts = QGroupBox("1. Định dạng Ngày, Dấu nối && Tối ưu gọn tên")
        form = QFormLayout(gb_opts)
        form.setSpacing(6)

        self.cmb_date_format = QComboBox()
        for code, lbl in _DATE_FORMAT_CHOICES:
            self.cmb_date_format.addItem(lbl, code)
        form.addRow("Định dạng ngày:", self.cmb_date_format)

        sep_row = QHBoxLayout()
        self.cmb_field_sep = QComboBox()
        for code, lbl in _SEPARATOR_CHOICES:
            self.cmb_field_sep.addItem(lbl, code)
        self.cmb_summary_sep = QComboBox()
        for code, lbl in _SEPARATOR_CHOICES:
            self.cmb_summary_sep.addItem(lbl, code)
        sep_row.addWidget(QLabel("Ngăn cách trường:"))
        sep_row.addWidget(self.cmb_field_sep, 1)
        sep_row.addWidget(QLabel("Nối từ trích yếu:"))
        sep_row.addWidget(self.cmb_summary_sep, 1)
        form.addRow("Dấu phân cách:", sep_row)

        lim_row = QHBoxLayout()
        self.spn_max_words = QSpinBox()
        self.spn_max_words.setRange(3, 25)
        self.spn_max_len = QSpinBox()
        self.spn_max_len.setRange(55, 180)
        lim_row.addWidget(QLabel("Số từ trích yếu:"))
        lim_row.addWidget(self.spn_max_words)
        lim_row.addSpacing(12)
        lim_row.addWidget(QLabel("Độ dài tối đa (ký tự):"))
        lim_row.addWidget(self.spn_max_len)
        lim_row.addStretch(1)
        form.addRow("Giới hạn độ dài:", lim_row)

        self.chk_dedupe_type = QCheckBox(
            "Tự chống lặp Loại VB khi Số hiệu đã có sẵn (VD: 125-QD-UBND bỏ tiền tố QD_)"
        )
        self.chk_omit_empty = QCheckBox(
            "Ẩn mục trống (không chèn KhongSo / 000000 khi hồ sơ không có số hoặc ngày)"
        )
        form.addRow("", self.chk_dedupe_type)
        form.addRow("", self.chk_omit_empty)
        root.addWidget(gb_opts)

        # Custom template builder group
        gb_tpl = QGroupBox("2. Mẫu tự do theo ý cá nhân (tùy chọn — để trống để dùng các ô tích chọn)")
        vt = QVBoxLayout(gb_tpl)
        vt.setSpacing(6)

        tpl_row = QHBoxLayout()
        self.txt_custom_template = QLineEdit()
        self.txt_custom_template.setPlaceholderText(
            "VD: {date}_{doc_type}_{doc_number}_{summary}  hoặc  [DA1] {date}_{issuer}_{so}_{trich_yeu}"
        )
        self.btn_clear_template = QPushButton("Xóa mẫu tự do")
        tpl_row.addWidget(self.txt_custom_template, 1)
        tpl_row.addWidget(self.btn_clear_template)
        vt.addLayout(tpl_row)

        chips_wrap = QWidget()
        chips_flow = FlowLayout(chips_wrap, margin=0, h_spacing=6, v_spacing=4)
        for token_str, tip in (
            ("{date}", "Ngày theo định dạng đã chọn"),
            ("{doc_type}", "Mã loại VB (CV, QD, HSTK, BTD...)"),
            ("{doc_number}", "Số hiệu văn bản"),
            ("{issuer}", "Cơ quan / Ngân hàng ban hành viết tắt"),
            ("{summary}", "Trích yếu rút gọn"),
            ("{yyyy}", "Năm 4 số"),
            ("{yy}", "Năm 2 số"),
            ("{mm}", "Tháng 2 số"),
            ("{dd}", "Ngày 2 số"),
        ):
            chip = QPushButton(f"+ {token_str}")
            chip.setToolTip(tip)
            chip.setStyleSheet("QPushButton { padding: 2px 7px; font-size: 8.5pt; }")
            chip.clicked.connect(lambda _=False, t=token_str: self._insert_token(t))
            chips_flow.addWidget(chip)
        vt.addWidget(chips_wrap)
        root.addWidget(gb_tpl)

        # Live 4-sample preview
        gb_prev = QGroupBox("3. Xem trước trực tiếp trên 4 loại hồ sơ mẫu")
        vp = QVBoxLayout(gb_prev)
        self.lbl_preview = QLabel("")
        self.lbl_preview.setWordWrap(True)
        self.lbl_preview.setStyleSheet(
            "color: #0F4C75; background-color: #EFF6FF; padding: 8px; "
            "border-radius: 5px; font-family: Consolas, monospace; font-size: 9pt;"
        )
        vp.addWidget(self.lbl_preview)
        root.addWidget(gb_prev)

        # Dialog action buttons
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_cancel = QPushButton("Hủy")
        self.btn_ok = QPushButton("✓ Lưu && Áp dụng quy tắc")
        self.btn_ok.setProperty("primary", True)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_ok)
        root.addLayout(btns)

        self._tokens = list(initial_config.tokens)
        self._load_values(initial_config)

        # Signals
        self.cmb_preset.currentIndexChanged.connect(self._on_preset_selected)
        self.cmb_date_format.currentIndexChanged.connect(self._refresh_preview)
        self.cmb_field_sep.currentIndexChanged.connect(self._refresh_preview)
        self.cmb_summary_sep.currentIndexChanged.connect(self._refresh_preview)
        self.spn_max_words.valueChanged.connect(self._refresh_preview)
        self.spn_max_len.valueChanged.connect(self._refresh_preview)
        self.chk_dedupe_type.toggled.connect(self._refresh_preview)
        self.chk_omit_empty.toggled.connect(self._refresh_preview)
        self.txt_custom_template.textChanged.connect(self._refresh_preview)
        self.btn_clear_template.clicked.connect(self.txt_custom_template.clear)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self.accept)

        self._refresh_preview()
        install_wheel_guard(self)

    def _load_values(self, cfg: AutoRenameConfig) -> None:
        self.cmb_date_format.setCurrentIndex(max(0, self.cmb_date_format.findData(cfg.date_format)))
        self.cmb_field_sep.setCurrentIndex(max(0, self.cmb_field_sep.findData(cfg.field_separator)))
        self.cmb_summary_sep.setCurrentIndex(max(0, self.cmb_summary_sep.findData(cfg.summary_separator)))
        self.spn_max_words.setValue(int(cfg.max_summary_words))
        self.spn_max_len.setValue(int(cfg.max_name_length))
        self.chk_dedupe_type.setChecked(bool(cfg.dedupe_doc_type))
        self.chk_omit_empty.setChecked(bool(cfg.omit_empty_placeholders))
        self.txt_custom_template.setText(cfg.custom_template or "")

    def _on_preset_selected(self) -> None:
        pid = str(self.cmb_preset.currentData() or "")
        spec = RENAME_NAMING_PRESETS.get(pid)
        if not spec:
            return
        self._tokens = list(spec["tokens"])  # type: ignore[arg-type]
        self.cmb_date_format.setCurrentIndex(max(0, self.cmb_date_format.findData(spec["date_format"])))
        self.cmb_field_sep.setCurrentIndex(max(0, self.cmb_field_sep.findData(spec["field_separator"])))
        self.cmb_summary_sep.setCurrentIndex(max(0, self.cmb_summary_sep.findData(spec["summary_separator"])))
        self.spn_max_words.setValue(int(spec["max_summary_words"]))  # type: ignore[arg-type]
        self.chk_dedupe_type.setChecked(bool(spec["dedupe_doc_type"]))
        self.chk_omit_empty.setChecked(bool(spec["omit_empty_placeholders"]))
        self.txt_custom_template.setText(str(spec.get("custom_template") or ""))
        self._refresh_preview()

    def _insert_token(self, token_str: str) -> None:
        cur = self.txt_custom_template.text()
        sep = str(self.cmb_field_sep.currentData() or "_")
        if cur and not cur.endswith(("_", "-", " ", "/", "]")):
            self.txt_custom_template.insert(sep + token_str)
        else:
            self.txt_custom_template.insert(token_str)
        self.txt_custom_template.setFocus()

    def build_config(self) -> AutoRenameConfig:
        return AutoRenameConfig(
            tokens=list(self._tokens),
            date_format=str(self.cmb_date_format.currentData() or RENAME_DATE_FMT_YYMMDD),
            field_separator=str(self.cmb_field_sep.currentData() or "_"),
            summary_separator=str(self.cmb_summary_sep.currentData() or " "),
            max_summary_words=int(self.spn_max_words.value()),
            max_name_length=int(self.spn_max_len.value()),
            dedupe_doc_type=self.chk_dedupe_type.isChecked(),
            omit_empty_placeholders=self.chk_omit_empty.isChecked(),
            custom_template=self.txt_custom_template.text().strip(),
        )

    def _refresh_preview(self) -> None:
        cfg = self.build_config()
        s1 = build_standardized_filename(
            "scan1.pdf",
            issue_date="2026-07-22",
            doc_type="Công văn",
            doc_number="2591/BQLDA-DA5",
            issuer_name="BAN QUẢN LÝ DỰ ÁN",
            summary="V/v tình hình GPMB bồi thường hỗ trợ tái định cư cầu Sông Hồng",
            rename_config=cfg,
        )
        s2 = build_standardized_filename(
            "scan2.pdf",
            issue_date="2026-05-18",
            doc_type="Quyết định",
            doc_number="125/QĐ-UBND",
            issuer_name="ỦY BAN NHÂN DÂN TỈNH MẪU",
            summary="Phê duyệt hồ sơ thiết kế bản vẽ thi công gói thầu XL-01",
            rename_config=cfg,
        )
        s3 = build_standardized_filename(
            "scan3.pdf",
            issue_date="2026-01-02",
            doc_type="Bảng tiến độ",
            doc_number=None,
            issuer_name="Nhà thầu Mẫu",
            summary="Bảng tiến độ thi công tổng thể dự án cầu Sông Hồng",
            rename_config=cfg,
        )
        s4 = build_standardized_filename(
            "241105_HSTK_24-HECO-045-H.C_Quyen-ii-1-ban-ve-cau-vuot-song.pdf",
            issue_date="2024-11-05",
            doc_type="Thiết kế kỹ thuật",
            doc_number="24-HECO-045-H.C",
            issuer_name="Tư vấn thiết kế",
            summary="Quyển II.1: Bản vẽ thiết kế cầu vượt sông (Bước thiết kế kỹ thuật)",
            rename_config=cfg,
        )
        self.lbl_preview.setText(
            f"1. Công văn:     {s1}\n"
            f"2. Quyết định:   {s2}\n"
            f"3. Bảng tiến độ: {s3}\n"
            f"4. Hồ sơ TK:     {s4}"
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
        self.setWindowTitle("Danh sách Đổi tên & Lưu trữ — trang hiện tại (Toàn màn hình)")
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
            if src_orig is not None:
                it_orig.setFont(src_orig.font())
                it_orig.setForeground(src_orig.foreground())
                it_orig.setBackground(src_orig.background())
            self.tbl_full.setItem(r, 1, it_orig)

            src_tgt = source_table.item(r, 2)
            it_tgt = QTableWidgetItem(src_tgt.text() if src_tgt else "")
            it_tgt.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEditable
            )
            if src_tgt is not None:
                it_tgt.setFont(src_tgt.font())
                it_tgt.setForeground(src_tgt.foreground())
                it_tgt.setBackground(src_tgt.background())
            self.tbl_full.setItem(r, 2, it_tgt)

            src_cmb = source_table.cellWidget(r, 3)
            sub_txt = src_cmb.currentText() if isinstance(src_cmb, QComboBox) else ""
            it_sub = QTableWidgetItem(sub_txt)
            it_sub.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.tbl_full.setItem(r, 3, it_sub)

            src_st = source_table.item(r, 4)
            it_st = QTableWidgetItem(src_st.text() if src_st else "")
            it_st.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            if src_st is not None:
                it_st.setFont(src_st.font())
                it_st.setForeground(src_st.foreground())
                it_st.setBackground(src_st.background())
            self.tbl_full.setItem(r, 4, it_st)

        root.addWidget(self.tbl_full, 1)

        footer = QHBoxLayout()
        self.lbl_count = QLabel(f"Trang hiện tại: {source_table.rowCount()} tệp")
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


def _is_recently_discovered(doc: DocumentRecord, hours: float = 24.0) -> bool:
    """Return True when `doc.first_seen_at` falls within the most recent `hours` window."""
    raw = (getattr(doc, "first_seen_at", None) or "").strip()
    if not raw:
        return False
    try:
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        cutoff = datetime.now(timezone.utc) - timedelta(hours=float(hours))
        return ts >= cutoff
    except Exception:
        return False


class RenameView(QWidget):
    """Dedicated workspace for batch file renaming, copy-renaming, and Ban QLDA 6-folder archive filing."""

    files_updated = Signal()
    rescan_names_requested = Signal(list, str)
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
        page_cache: LruPdfPageImageCache | None = None,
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
        self._all_documents: list[DocumentRecord] = []
        self._documents: list[DocumentRecord] = []
        self._page_index: int = 0
        self._page_size: int = MAX_UI_BATCH_ROWS
        self._check_state: dict[int, bool] = {}
        self._archive_choice: dict[int, str] = {}
        self._custom_targets: dict[int, str] = {}
        self._renamed_ids: set[int] = set()
        self._renamed_cache: dict[tuple[int | None, str], bool] = {}
        self._last_previewed_doc_id: int | None = None
        self.history_service = RenameHistoryService(doc_service.db)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        self._page_scroll = QScrollArea(self)
        self._page_scroll.setWidgetResizable(True)
        self._page_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._page_body = QWidget()
        self._page_body.setMinimumWidth(0)
        self._page_scroll.setWidget(self._page_body)
        outer_layout.addWidget(self._page_scroll)

        root = QVBoxLayout(self._page_body)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)

        # Header
        hdr = QHBoxLayout()
        lbl_title = QLabel("Đổi tên chuẩn & Lưu trữ hồ sơ Ban QLDA")
        lbl_title.setStyleSheet("font-size: 13.5pt; font-weight: 700; color: #1B3A5C;")
        hdr.addWidget(lbl_title)
        hdr.addStretch(1)
        self.cmb_rename_filter = QComboBox()
        self.cmb_rename_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.cmb_rename_filter.addItem("Tất cả (mới vào lên đầu)", "ALL")
        self.cmb_rename_filter.addItem("● Chỉ file chưa đổi tên", "UNRENAMED")
        self.cmb_rename_filter.addItem("⏳ Chỉ file chưa trích xuất / chờ AI", "UNEXTRACTED")
        self.cmb_rename_filter.addItem("✔ Chỉ file đã đổi tên chuẩn", "RENAMED")
        self.cmb_rename_filter.setToolTip(
            "Văn bản mới phát hiện vào thư mục và file chưa đổi tên được đưa lên đầu bảng; file đã đổi tên hiển thị chữ thường dịu."
        )
        self.cmb_sort_order = QComboBox()
        self.cmb_sort_order.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.cmb_sort_order.addItem("Sắp xếp: Mới phát hiện lên đầu", "FIRST_SEEN")
        self.cmb_sort_order.addItem("Sắp xếp: Ngày ban hành mới nhất", "ISSUE_DATE")
        self.cmb_sort_order.addItem("Sắp xếp: Tên file A → Z", "FILE_NAME")
        self.cmb_sort_order.setToolTip(
            "Chọn thứ tự hiển thị danh sách: mặc định đưa văn bản vừa mới đưa vào thư mục lên trên cùng."
        )
        self.btn_refresh = QPushButton("Làm mới danh sách")
        hdr.addWidget(self.cmb_rename_filter)
        hdr.addWidget(self.cmb_sort_order)
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # Visible background auto-rename policy (v1.4.6) so automatic renames are never hidden
        auto_wrap = QWidget()
        auto_flow = FlowLayout(auto_wrap, margin=0, h_spacing=8, v_spacing=4)
        lbl_auto = QLabel("<b>Đổi tên tự động chạy nền:</b>")
        self.cmb_auto_mode = QComboBox()
        self.cmb_auto_mode.addItem("Tắt — giữ tên gốc", RENAME_MODE_OFF)
        self.cmb_auto_mode.addItem("Chỉ khi bấm nút", RENAME_MODE_MANUAL)
        self.cmb_auto_mode.addItem("Tự động (sau quét & file mới)", RENAME_MODE_AUTO)
        self.cmb_auto_mode.setToolTip(
            "Tắt / Thủ công: phần mềm KHÔNG BAO GIỜ tự đổi tên file trên ổ đĩa.\n"
            "Tự động: đổi tên hàng loạt sau mỗi lần Quét & Trích xuất, khi giám sát thư mục và sau khi AI xử lý bù."
        )
        self.lbl_auto_warning = QLabel("")
        self.lbl_auto_warning.setWordWrap(True)
        self.btn_undo_rename = QPushButton("↶ Hoàn tác đổi tên...")
        self.btn_undo_rename.setToolTip(
            "Khôi phục tên cũ cho một lần đổi tên hàng loạt trước đó (theo nhật ký, không ghi đè file)"
        )
        self.btn_adhoc_rename = QPushButton("📂 Chọn thư mục / file bất kỳ...")
        self.btn_adhoc_rename.setToolTip(
            "Mở bất kỳ thư mục hoặc file PDF nào trên máy để chạy lại trích xuất AI/OCR, đề xuất và đổi tên trực tiếp (có Hoàn tác)"
        )
        for w in (
            lbl_auto,
            self.cmb_auto_mode,
            self.btn_adhoc_rename,
            self.btn_undo_rename,
            self.lbl_auto_warning,
        ):
            auto_flow.addWidget(w)
        root.addWidget(auto_wrap)

        # Compact side-by-side row for Naming Tokens & Save Modes (keeps tbl_files >= 260px even at 1280x720!)
        top_cfg_row = QHBoxLayout()
        top_cfg_row.setSpacing(8)

        # 1. Naming Rule Builder (Option A default + 1-click Preset, Date Format & Personal Custom Builder)
        gb_tokens = QGroupBox("1. Quy tắc đặt tên file (Phương án A && Tùy biến cá nhân)")
        vt = QVBoxLayout(gb_tokens)
        vt.setContentsMargins(8, 6, 8, 6)
        vt.setSpacing(4)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        self.cmb_naming_preset = QComboBox()
        self.cmb_naming_preset.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_naming_preset.setMinimumContentsLength(14)
        for pid, pdata in RENAME_NAMING_PRESETS.items():
            self.cmb_naming_preset.addItem(str(pdata["label"]), pid)
        self.cmb_naming_preset.addItem("✨ Tùy biến theo ý cá nhân", "__custom__")

        self.cmb_date_format = QComboBox()
        self.cmb_date_format.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_date_format.setMinimumContentsLength(9)
        for code, lbl in _DATE_FORMAT_CHOICES:
            self.cmb_date_format.addItem(code, code)
        self.cmb_date_format.setToolTip(
            "Định dạng ngày gọn: YYMMDD (260722) | YYYYMMDD (20260722) | YYYY-MM-DD | YY.MM.DD"
        )

        self.btn_custom_builder = QPushButton("⚙ Tùy biến sâu...")
        self.btn_custom_builder.setToolTip(
            "Tự xây dựng mẫu đặt tên cá nhân: mẫu tự do {date}_{issuer}_{doc_number}_{summary}, dấu nối, số từ, chống lặp"
        )
        preset_row.addWidget(self.cmb_naming_preset, 3)
        preset_row.addWidget(self.cmb_date_format, 1)
        preset_row.addWidget(self.btn_custom_builder)
        vt.addLayout(preset_row)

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
        top_cfg_row.addWidget(gb_tokens, 5)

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
        top_cfg_row.addWidget(gb_mode, 5)
        root.addLayout(top_cfg_row)

        # 3. Editable Preview Table with responsive FlowLayout action toolbar + Fullscreen pop-out
        bar_wrap = QWidget()
        self.bar_sel_layout = FlowLayout(bar_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.btn_select_all = QPushButton("Chọn nhanh [✓]")
        self.btn_select_all.setToolTip(
            "Tích chọn nhanh trên MỌI trang: chưa đổi tên, chưa trích xuất / chờ AI, hoặc tất cả tệp"
        )
        self.quick_select_menu = QMenu(self.btn_select_all)
        self.act_select_unrenamed = self.quick_select_menu.addAction(
            "● Chọn tất cả VB chưa đổi tên (mọi trang)"
        )
        self.act_select_unextracted = self.quick_select_menu.addAction(
            "⏳ Chọn các VB chưa trích xuất / chờ AI (mọi trang)"
        )
        self.act_select_contracts_minutes = self.quick_select_menu.addAction(
            "📋 Chọn HĐ / PLHĐ / Biên bản (mọi trang)"
        )
        self.act_select_design_dossiers = self.quick_select_menu.addAction(
            "📐 Chọn Hồ sơ Thiết kế & Khảo sát — HSTKKT / TKBVTC / BCKS (mọi trang)"
        )
        self.act_select_bad_names = self.quick_select_menu.addAction(
            "⚠ Chọn các VB tên lỗi / 'Van ban' / thiếu số-ngày (mọi trang)"
        )
        self.act_select_standards = self.quick_select_menu.addAction(
            "📘 Chọn các Tiêu chuẩn / Quy phạm (mọi trang)"
        )
        self.act_select_tables = self.quick_select_menu.addAction(
            "📊 Chọn các Bảng biểu / Bảng tổng hợp (mọi trang)"
        )
        self.act_select_recent = self.quick_select_menu.addAction(
            "🆕 Chọn các VB mới phát hiện 24h gần nhất (mọi trang)"
        )
        self.quick_select_menu.addSeparator()
        self.act_select_all_pages = self.quick_select_menu.addAction(
            "✓ Chọn tất cả (mọi trang)"
        )
        self.act_select_none_pages = self.quick_select_menu.addAction(
            "✗ Bỏ chọn tất cả"
        )
        self.btn_select_all.setMenu(self.quick_select_menu)
        self.btn_select_none = QPushButton("Bỏ chọn tất cả")
        self.lbl_summary = QLabel("0 tệp sẵn sàng")
        self.lbl_summary.setStyleSheet("font-weight: 600; color: #1B3A5C; padding: 0 6px;")
        self.btn_prev_page = QPushButton("◀")
        self.btn_prev_page.setToolTip("Trang trước")
        self.lbl_page = QLabel("Trang 1/1")
        self.lbl_page.setStyleSheet("color: #334155; padding: 0 4px;")
        self.btn_next_page = QPushButton("▶")
        self.btn_next_page.setToolTip("Trang sau")
        self.chk_allow_restandardize = QCheckBox("Đổi lại cả file đã chuẩn")
        self.chk_allow_restandardize.setToolTip(
            "Mặc định TẮT: file đã có tên chuẩn (VD 2026-12-02_CV_... hoặc 261202_CV_...) sẽ được bảo vệ,\n"
            "không bị đổi tên lại khi Thực thi ở Chế độ 1 (đổi tên trực tiếp)."
        )
        self.btn_toggle_preview = QPushButton("👁 Xem trước PDF")
        self.btn_toggle_preview.setCheckable(True)
        self.btn_toggle_preview.setChecked(True)
        self.btn_toggle_preview.setToolTip(
            "Bật/tắt khung xem trước PDF ngay cạnh bảng (bấm hoặc tích [✓] vào văn bản để xem nội dung và sửa tên đích)"
        )
        self.btn_open_fullscreen = QPushButton("🖥️ Toàn màn hình")
        self.btn_open_fullscreen.setToolTip(
            "Mở bảng xem trước đổi tên của trang hiện tại trong cửa sổ riêng rộng toàn màn hình để dễ rà soát & chỉnh sửa"
        )
        self.btn_rescan_names = QPushButton("🔄 Quét lại tên")
        self.btn_rescan_names.setToolTip(
            "Quét lại metadata & dựng lại tên đích chuẩn cho các văn bản đang tích chọn [✓] (chọn chế độ Rule Offline, AI chuẩn hoặc AI Scan nét Tr.1)"
        )
        self.rescan_menu = QMenu(self.btn_rescan_names)
        self.act_rescan_rule = self.rescan_menu.addAction(
            "⚡ Quét lại nhanh (Quy tắc Offline + Annotation ký số)"
        )
        self.act_rescan_ai = self.rescan_menu.addAction(
            "✨ Quét lại bằng AI (Tiêu chuẩn — Header + Footer)"
        )
        self.act_rescan_ai_hd = self.rescan_menu.addAction(
            "🔬 Quét lại chuyên sâu AI — Scan nét Trang 1 (Ký số / Bảng biểu A3 / Tiêu chuẩn)"
        )
        self.btn_rescan_names.setMenu(self.rescan_menu)
        self.btn_smart_file_selected = QPushButton("🗂️ Xếp thư mục Dự án thông minh")
        self.btn_smart_file_selected.setToolTip(
            "Tự động đổi tên & xếp các tệp đã tích chọn vào 9 thư mục chuẩn của Dự án (có thể Hoàn tác)"
        )
        self.btn_execute = QPushButton("Thực thi Đổi tên && Lưu trữ")
        self.btn_execute.setProperty("primary", True)
        self.btn_execute.setAutoDefault(False)
        self.btn_execute.setDefault(False)
        for w in (
            self.btn_select_all,
            self.btn_select_none,
            self.lbl_summary,
            self.btn_prev_page,
            self.lbl_page,
            self.btn_next_page,
            self.chk_allow_restandardize,
            self.btn_toggle_preview,
            self.btn_open_fullscreen,
            self.btn_rescan_names,
            self.btn_smart_file_selected,
            self.btn_execute,
        ):
            self.bar_sel_layout.addWidget(w)
        root.addWidget(bar_wrap)

        self.table_preview_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.table_preview_splitter.setMinimumWidth(0)
        self.tbl_files = QTableWidget(0, 5)
        self.tbl_files.setMinimumWidth(0)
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
        self.tbl_files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_files.verticalHeader().setVisible(False)
        hdr_tbl = self.tbl_files.horizontalHeader()
        hdr_tbl.setMinimumSectionSize(56)
        hdr_tbl.setSectionResizeMode(self.COL_CHECK, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(self.COL_ORIGINAL, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(self.COL_TARGET, QHeaderView.ResizeMode.Stretch)
        hdr_tbl.setSectionResizeMode(self.COL_ARCHIVE_DIR, QHeaderView.ResizeMode.ResizeToContents)
        hdr_tbl.setSectionResizeMode(self.COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        self.table_preview_splitter.addWidget(self.tbl_files)

        self.pdf_viewer = PdfViewerWidget(self.doc_service, page_cache=page_cache)
        self.pdf_viewer.setMinimumHeight(260)
        self.pdf_viewer.setMinimumWidth(340)
        self.table_preview_splitter.addWidget(self.pdf_viewer)
        self.table_preview_splitter.setStretchFactor(0, 58)
        self.table_preview_splitter.setStretchFactor(1, 42)
        self.table_preview_splitter.setSizes([580, 420])
        root.addWidget(self.table_preview_splitter, 1)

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
        self.cmb_naming_preset.currentIndexChanged.connect(self._on_preset_changed)
        self.cmb_date_format.currentIndexChanged.connect(self._on_date_format_changed)
        self.btn_custom_builder.clicked.connect(self.open_custom_naming_builder)
        for _, cb in self._token_checkboxes:
            cb.toggled.connect(self._on_token_changed)
        self.btn_rebuild_names.clicked.connect(self._rebuild_target_filenames)
        self.rad_in_place.toggled.connect(self._sync_mode_controls)
        self.rad_copy_folder.toggled.connect(self._sync_mode_controls)
        self.rad_archive_qlda.toggled.connect(self._sync_mode_controls)
        self.btn_browse_target.clicked.connect(self._browse_target_dir)
        self.act_select_unrenamed.triggered.connect(self.select_unrenamed_all_pages)
        self.act_select_unextracted.triggered.connect(self.select_unextracted_all_pages)
        self.act_select_contracts_minutes.triggered.connect(
            self.select_contracts_and_minutes_all_pages
        )
        self.act_select_design_dossiers.triggered.connect(
            self.select_design_dossiers_all_pages
        )
        self.act_select_bad_names.triggered.connect(self.select_problematic_names_all_pages)
        self.act_select_standards.triggered.connect(self.select_standards_all_pages)
        self.act_select_tables.triggered.connect(self.select_tables_all_pages)
        self.act_select_recent.triggered.connect(self.select_recent_discovered_all_pages)
        self.act_select_all_pages.triggered.connect(lambda: self._set_all_checked(True))
        self.act_select_none_pages.triggered.connect(lambda: self._set_all_checked(False))
        self.btn_select_none.clicked.connect(lambda: self._set_all_checked(False))
        self.btn_prev_page.clicked.connect(lambda: self.go_to_page(self._page_index - 1))
        self.btn_next_page.clicked.connect(lambda: self.go_to_page(self._page_index + 1))
        self.chk_allow_restandardize.toggled.connect(self._update_selected_counter)
        self.cmb_auto_mode.activated.connect(self._on_auto_mode_changed)
        self.btn_undo_rename.clicked.connect(self.open_undo_dialog)
        self.btn_adhoc_rename.clicked.connect(lambda _=False: self.open_adhoc_rename_dialog())
        self.btn_toggle_preview.toggled.connect(self._on_toggle_preview)
        self.btn_open_fullscreen.clicked.connect(self.open_fullscreen_dialog)
        self.act_rescan_rule.triggered.connect(lambda: self.request_rescan_selected("RULE"))
        self.act_rescan_ai.triggered.connect(lambda: self.request_rescan_selected("AI"))
        self.act_rescan_ai_hd.triggered.connect(lambda: self.request_rescan_selected("AI_HIGH_DPI"))
        self.btn_refresh.clicked.connect(self.reload)
        self.cmb_rename_filter.currentIndexChanged.connect(self.reload)
        self.cmb_sort_order.currentIndexChanged.connect(self.reload)
        self.btn_smart_file_selected.clicked.connect(self.smart_file_selected)
        self.btn_execute.clicked.connect(self.execute_selected)
        self.tbl_files.itemChanged.connect(self._on_table_item_changed)
        self.tbl_files.cellClicked.connect(lambda r, _c: self._preview_row(r))
        self.tbl_files.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._preview_row(r))
        self.tbl_files.customContextMenuRequested.connect(self._show_table_context_menu)
        self.smart_filing_collapsible.toggled.connect(self._on_smart_filing_toggled)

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
                        self._check_state[doc_id] = chk.checkState() == Qt.CheckState.Checked
            self._update_selected_counter()
        return accepted

    def is_loading(self) -> bool:
        return self._task_slot.is_loading() or self.pdf_viewer.is_rendering()

    def shutdown_async(self) -> None:
        self._task_slot.shutdown()
        self.pdf_viewer.shutdown_async()

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        vp_w = self._page_scroll.viewport().width()
        if vp_w > 200:
            self._page_body.setMaximumWidth(vp_w)

    def showEvent(self, event: object) -> None:
        super().showEvent(event)  # type: ignore[arg-type]
        vp_w = self._page_scroll.viewport().width()
        if vp_w > 200:
            self._page_body.setMaximumWidth(vp_w)

    def _on_smart_filing_toggled(self, expanded: bool) -> None:
        if expanded:
            QTimer.singleShot(
                0,
                lambda: self._page_scroll.ensureWidgetVisible(self.smart_filing_collapsible, 0, 24),
            )

    def _on_toggle_preview(self, visible: bool) -> None:
        self.pdf_viewer.setVisible(bool(visible))
        if visible:
            row = self.tbl_files.currentRow()
            if row < 0 and self._documents:
                row = 0
            if row >= 0:
                self._preview_row(row, force=True)

    def _preview_row(self, row: int, *, force: bool = False) -> None:
        if not self.btn_toggle_preview.isChecked():
            return
        if not (0 <= row < len(self._documents)):
            return
        doc = self._documents[row]
        if doc.id is None:
            return
        if not force and self._last_previewed_doc_id == int(doc.id):
            return
        self._last_previewed_doc_id = int(doc.id)
        self.pdf_viewer.load_document(int(doc.id), doc.file_path, doc.page_count, page=1)

    def _load_config_into_controls(self) -> None:
        rcfg = self.settings_service.get_config().auto_rename
        active = set(rcfg.tokens)
        for tok, cb in self._token_checkboxes:
            cb.blockSignals(True)
            cb.setChecked(tok in active)
            cb.blockSignals(False)

        self.cmb_date_format.blockSignals(True)
        idx_df = self.cmb_date_format.findData(rcfg.date_format)
        self.cmb_date_format.setCurrentIndex(max(0, idx_df))
        self.cmb_date_format.blockSignals(False)
        self._sync_preset_selector_from_config(rcfg)

        if rcfg.save_mode == SAVE_MODE_COPY_TO_FOLDER:
            self.rad_copy_folder.setChecked(True)
        elif rcfg.save_mode == SAVE_MODE_ARCHIVE_BAN_QLDA:
            self.rad_archive_qlda.setChecked(True)
        else:
            self.rad_in_place.setChecked(True)

        self.txt_target_dir.setText(rcfg.target_dir or "")
        idx_act = self.cmb_archive_action.findData(rcfg.archive_action)
        self.cmb_archive_action.setCurrentIndex(max(0, idx_act))
        self._sync_auto_mode_controls()
        self._update_pattern_preview()
        self._sync_mode_controls()

    def _sync_auto_mode_controls(self) -> None:
        """Reflect the persisted background auto-rename policy + Smart Filing state visibly."""
        cfg = self.settings_service.get_config()
        mode = cfg.auto_rename.mode or RENAME_MODE_OFF
        self.cmb_auto_mode.blockSignals(True)
        self.cmb_auto_mode.setCurrentIndex(max(0, self.cmb_auto_mode.findData(mode)))
        self.cmb_auto_mode.blockSignals(False)
        warnings: list[str] = []
        if cfg.auto_rename.allows_auto():
            warnings.append("⚠ ĐANG BẬT tự đổi tên hàng loạt sau Quét/Trích xuất & khi có file mới.")
        if bool(getattr(cfg.smart_filing, "auto_filing_enabled", False)):
            warnings.append("⚠ 'Tự động đổi tên & xếp thư mục' (Cài đặt) đang BẬT.")
        if warnings:
            self.lbl_auto_warning.setText(" ".join(warnings))
            self.lbl_auto_warning.setStyleSheet("color: #B91C1C; font-weight: 600;")
        else:
            self.lbl_auto_warning.setText(
                "✔ Không tự đổi tên file — chỉ đổi khi bạn bấm Thực thi & xác nhận."
            )
            self.lbl_auto_warning.setStyleSheet("color: #166534;")

    def _on_auto_mode_changed(self, _index: int = 0) -> None:
        new_mode = str(self.cmb_auto_mode.currentData() or RENAME_MODE_OFF)
        cfg = self.settings_service.get_config()
        if new_mode == cfg.auto_rename.mode:
            return
        if new_mode == RENAME_MODE_AUTO:
            reply = QMessageBox.warning(
                self,
                "Bật tự động đổi tên hàng loạt?",
                "Khi BẬT, phần mềm sẽ TỰ ĐỘNG đổi tên file trên ổ đĩa (không hỏi lại):\n"
                "• sau mỗi lần Quét & Trích xuất thư mục (toàn bộ file trong thư mục),\n"
                "• khi giám sát thư mục phát hiện file mới,\n"
                "• sau khi AI xử lý bù hàng đợi.\n\n"
                "Bạn vẫn có thể Hoàn tác từng lô. Bạn chắc chắn muốn bật?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self._sync_auto_mode_controls()
                return
        self.set_auto_rename_mode(new_mode)

    def set_auto_rename_mode(self, mode: str) -> None:
        """Persist the background auto-rename policy (OFF / MANUAL_ONLY / AUTO)."""
        cfg = self.settings_service.get_config()
        cfg.auto_rename.set_mode(mode)
        self.settings_service.save_config()
        self._sync_auto_mode_controls()

    def _sync_preset_selector_from_config(self, rcfg: AutoRenameConfig) -> None:
        matched_pid = "__custom__"
        if not rcfg.custom_template:
            for pid, spec in RENAME_NAMING_PRESETS.items():
                if (
                    rcfg.date_format == spec["date_format"]
                    and rcfg.field_separator == spec["field_separator"]
                    and rcfg.summary_separator == spec["summary_separator"]
                    and int(rcfg.max_summary_words) == int(spec["max_summary_words"])  # type: ignore[arg-type]
                    and bool(rcfg.dedupe_doc_type) == bool(spec["dedupe_doc_type"])
                    and bool(rcfg.omit_empty_placeholders) == bool(spec["omit_empty_placeholders"])
                    and list(rcfg.tokens) == list(spec["tokens"])  # type: ignore[arg-type]
                ):
                    matched_pid = pid
                    break
        self.cmb_naming_preset.blockSignals(True)
        idx_p = self.cmb_naming_preset.findData(matched_pid)
        self.cmb_naming_preset.setCurrentIndex(max(0, idx_p))
        self.cmb_naming_preset.blockSignals(False)

    def _active_rename_config(self) -> AutoRenameConfig:
        rcfg = self.settings_service.get_config().auto_rename
        return AutoRenameConfig(
            enabled=rcfg.enabled,
            mode=rcfg.mode,
            max_summary_words=rcfg.max_summary_words,
            max_name_length=rcfg.max_name_length,
            tokens=self.selected_tokens(),
            date_format=str(self.cmb_date_format.currentData() or rcfg.date_format),
            field_separator=rcfg.field_separator,
            summary_separator=rcfg.summary_separator,
            dedupe_doc_type=rcfg.dedupe_doc_type,
            omit_empty_placeholders=rcfg.omit_empty_placeholders,
            custom_template=rcfg.custom_template,
            save_mode=self.current_save_mode(),
            archive_action=str(self.cmb_archive_action.currentData() or rcfg.archive_action),
            target_dir=self.txt_target_dir.text().strip() or None,
        )

    def _on_preset_changed(self) -> None:
        pid = str(self.cmb_naming_preset.currentData() or "")
        spec = RENAME_NAMING_PRESETS.get(pid)
        if not spec:
            return
        cfg = self.settings_service.get_config()
        rcfg = cfg.auto_rename
        rcfg.date_format = str(spec["date_format"])
        rcfg.field_separator = str(spec["field_separator"])
        rcfg.summary_separator = str(spec["summary_separator"])
        rcfg.max_summary_words = int(spec["max_summary_words"])  # type: ignore[arg-type]
        rcfg.dedupe_doc_type = bool(spec["dedupe_doc_type"])
        rcfg.omit_empty_placeholders = bool(spec["omit_empty_placeholders"])
        rcfg.tokens = list(spec["tokens"])  # type: ignore[arg-type]
        rcfg.custom_template = str(spec.get("custom_template") or "")
        self.settings_service.save_config()

        active = set(rcfg.tokens)
        for tok, cb in self._token_checkboxes:
            cb.blockSignals(True)
            cb.setChecked(tok in active)
            cb.blockSignals(False)
        self.cmb_date_format.blockSignals(True)
        self.cmb_date_format.setCurrentIndex(max(0, self.cmb_date_format.findData(rcfg.date_format)))
        self.cmb_date_format.blockSignals(False)
        self._update_pattern_preview()
        self._rebuild_target_filenames()

    def _on_date_format_changed(self) -> None:
        cfg = self.settings_service.get_config()
        cfg.auto_rename.date_format = str(
            self.cmb_date_format.currentData() or RENAME_DATE_FMT_YYMMDD
        )
        self.settings_service.save_config()
        self._sync_preset_selector_from_config(cfg.auto_rename)
        self._update_pattern_preview()
        self._rebuild_target_filenames()

    def open_custom_naming_builder(self) -> bool:
        """Open `CustomNamingBuilderDialog` so user can craft any personal naming template & rules."""
        cur_rcfg = self._active_rename_config()
        dlg = CustomNamingBuilderDialog(cur_rcfg, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return False
        new_cfg = dlg.build_config()
        cfg = self.settings_service.get_config()
        rcfg = cfg.auto_rename
        rcfg.tokens = list(new_cfg.tokens)
        rcfg.date_format = new_cfg.date_format
        rcfg.field_separator = new_cfg.field_separator
        rcfg.summary_separator = new_cfg.summary_separator
        rcfg.max_summary_words = new_cfg.max_summary_words
        rcfg.max_name_length = new_cfg.max_name_length
        rcfg.dedupe_doc_type = new_cfg.dedupe_doc_type
        rcfg.omit_empty_placeholders = new_cfg.omit_empty_placeholders
        rcfg.custom_template = new_cfg.custom_template
        self.settings_service.save_config()

        active = set(rcfg.tokens)
        for tok, cb in self._token_checkboxes:
            cb.blockSignals(True)
            cb.setChecked(tok in active)
            cb.blockSignals(False)
        self.cmb_date_format.blockSignals(True)
        self.cmb_date_format.setCurrentIndex(max(0, self.cmb_date_format.findData(rcfg.date_format)))
        self.cmb_date_format.blockSignals(False)
        self._sync_preset_selector_from_config(rcfg)
        self._update_pattern_preview()
        self._rebuild_target_filenames()
        return True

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
        rcfg = self._active_rename_config()
        sample = build_standardized_filename(
            "scan.pdf",
            issue_date="2026-05-18",
            doc_type="Công văn",
            doc_number="128/BQLDA-KT",
            issuer_name="BAN QUẢN LÝ DỰ ÁN",
            summary="V/v thẩm định hồ sơ thiết kế bản vẽ thi công",
            rename_config=rcfg,
        )
        prefix = f"Mẫu tự do [{rcfg.custom_template}] → " if rcfg.custom_template else "Ví dụ tên đích: "
        self.lbl_pattern_preview.setText(f"{prefix}{sample}")

    def _sync_mode_controls(self) -> None:
        mode = self.current_save_mode()
        needs_target = mode in (SAVE_MODE_COPY_TO_FOLDER, SAVE_MODE_ARCHIVE_BAN_QLDA)
        self.txt_target_dir.setEnabled(needs_target)
        self.btn_browse_target.setEnabled(needs_target)
        self.cmb_archive_action.setEnabled(mode == SAVE_MODE_ARCHIVE_BAN_QLDA)
        self.tbl_files.setColumnHidden(
            self.COL_ARCHIVE_DIR, mode != SAVE_MODE_ARCHIVE_BAN_QLDA
        )
        self.chk_allow_restandardize.setEnabled(mode == SAVE_MODE_IN_PLACE)
        # Switching save mode resets selections to safe per-mode defaults (prevents a stale
        # "all checked" state from Copy/Archive mode silently carrying over into In-place rename).
        prev_mode = getattr(self, "_last_save_mode", None)
        self._last_save_mode = mode
        if prev_mode is not None and prev_mode != mode and self._all_documents:
            self._check_state.clear()
            self._populate_table()

    def _on_token_changed(self) -> None:
        cfg = self.settings_service.get_config()
        cfg.auto_rename.tokens = self.selected_tokens()
        cfg.auto_rename.custom_template = ""
        self._sync_preset_selector_from_config(cfg.auto_rename)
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
        active = self._active_rename_config()
        cfg.auto_rename.tokens = list(active.tokens)
        cfg.auto_rename.date_format = active.date_format
        cfg.auto_rename.field_separator = active.field_separator
        cfg.auto_rename.summary_separator = active.summary_separator
        cfg.auto_rename.max_summary_words = active.max_summary_words
        cfg.auto_rename.max_name_length = active.max_name_length
        cfg.auto_rename.dedupe_doc_type = active.dedupe_doc_type
        cfg.auto_rename.omit_empty_placeholders = active.omit_empty_placeholders
        cfg.auto_rename.custom_template = active.custom_template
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

    # ------------------------------------------------------------------
    # Data loading & pagination (v1.4.6: no more hard 100-file cap)
    # ------------------------------------------------------------------
    def reload(self) -> None:
        """Load ALL matching indexed documents asynchronously, keeping newly discovered files at the top."""
        filter_mode = str(self.cmb_rename_filter.currentData() or "ALL")
        sort_mode = str(self.cmb_sort_order.currentData() or "FIRST_SEEN")
        scope_fid = self._scope_folder_id
        scope_fids = list(self._scope_folder_ids)

        if sort_mode == "ISSUE_DATE":
            req_sort_by, req_sort_desc = "issue_date", True
        elif sort_mode == "FILE_NAME":
            req_sort_by, req_sort_desc = "file_name", False
        else:
            req_sort_by, req_sort_desc = "first_seen_at", True

        def _work() -> tuple[list[DocumentRecord], set[int]]:
            collected: list[DocumentRecord] = []
            page = 1
            batch = 1000
            while True:
                rows, total, _ = self.doc_service.list_documents(
                    DocumentFilter(
                        file_sync_state=FileSyncState.READY.value,
                        folder_id=scope_fid if not scope_fids else None,
                        folder_ids=scope_fids,
                    ),
                    page=page,
                    page_size=batch,
                    sort_by=req_sort_by,
                    sort_desc=req_sort_desc,
                )
                collected.extend(rows)
                if not rows or len(collected) >= int(total) or len(rows) < batch:
                    break
                page += 1
            renamed_ids = self.doc_service.list_renamed_document_ids(
                [int(r.id) for r in collected if r.id is not None]
            )
            if filter_mode == "UNRENAMED":
                collected = [
                    r
                    for r in collected
                    if not is_document_renamed(r.file_name, doc_id=r.id, renamed_doc_ids=renamed_ids)
                ]
            elif filter_mode == "UNEXTRACTED":
                collected = [r for r in collected if is_document_unextracted(r)]
            elif filter_mode == "RENAMED":
                collected = [
                    r
                    for r in collected
                    if is_document_renamed(r.file_name, doc_id=r.id, renamed_doc_ids=renamed_ids)
                ]
            else:
                # Stable 3-tier sort preserving newest-discovered order inside each tier:
                # 0: unrenamed files, 1: newly discovered (<24h) even if pre-standardized, 2: older renamed files
                def _tier(rec: DocumentRecord) -> int:
                    if not is_document_renamed(rec.file_name, doc_id=rec.id, renamed_doc_ids=renamed_ids):
                        return 0
                    if sort_mode == "FIRST_SEEN" and _is_recently_discovered(rec):
                        return 1
                    return 2

                collected.sort(key=_tier)
            return collected, renamed_ids

        def _on_done(payload: tuple[list[DocumentRecord], set[int]]) -> None:
            rows, renamed_ids = payload
            self._all_documents = list(rows)
            self._renamed_ids = set(renamed_ids)
            self._renamed_cache.clear()
            valid_ids = {int(d.id) for d in self._all_documents if d.id is not None}
            for store in (self._check_state, self._archive_choice, self._custom_targets):
                for stale in [k for k in store if k not in valid_ids]:
                    store.pop(stale, None)
            self._page_index = min(self._page_index, max(0, self.page_count() - 1))
            self._apply_page()
            self._sync_auto_mode_controls()
            self.smart_filing_panel.reload()
            self.data_loaded.emit()

        self._task_slot.submit(_work, _on_done)

    def total_count(self) -> int:
        return len(self._all_documents)

    def page_count(self) -> int:
        n = len(self._all_documents)
        return max(1, (n + self._page_size - 1) // self._page_size)

    def go_to_page(self, page_index: int) -> None:
        target = max(0, min(int(page_index), self.page_count() - 1))
        if target == self._page_index and self._documents:
            return
        self._page_index = target
        self._apply_page()

    def _apply_page(self) -> None:
        start = self._page_index * self._page_size
        self._documents = self._all_documents[start : start + self._page_size]
        self._populate_table()
        self.lbl_page.setText(f"Trang {self._page_index + 1}/{self.page_count()}")
        self.btn_prev_page.setEnabled(self._page_index > 0)
        if self._documents and self.btn_toggle_preview.isChecked():
            self._preview_row(0)
        self.btn_next_page.setEnabled(self._page_index < self.page_count() - 1)

    # ------------------------------------------------------------------
    # Per-document selection state (persists across pages)
    # ------------------------------------------------------------------
    def _is_already_renamed(self, doc: DocumentRecord) -> bool:
        key = (doc.id, doc.file_name)
        cached = self._renamed_cache.get(key)
        if cached is not None:
            return cached
        val = is_document_renamed(
            doc.file_name, doc_id=doc.id, renamed_doc_ids=self._renamed_ids
        )
        self._renamed_cache[key] = val
        return val

    def _default_checked(self, doc: DocumentRecord) -> bool:
        if doc.file_sync_state == FileSyncState.MISSING:
            return False
        if self.current_save_mode() == SAVE_MODE_IN_PLACE and self._is_already_renamed(doc):
            return False
        return True

    def _is_checked(self, doc: DocumentRecord) -> bool:
        if doc.id is None:
            return False
        return self._check_state.get(int(doc.id), self._default_checked(doc))

    def _generated_target(self, doc: DocumentRecord, rcfg: AutoRenameConfig) -> str:
        name = build_standardized_filename(
            doc.file_name,
            issue_date=doc.issue_date,
            doc_type=doc.doc_type,
            doc_number=doc.doc_number,
            issuer_name=doc.issuer_name,
            summary=doc.summary,
            rename_config=rcfg,
        )
        if self.current_save_mode() == SAVE_MODE_IN_PLACE:
            # Preview the exact name that will fit within Windows' 260-char path limit
            name = fit_filename_to_path_limit(Path(doc.file_path).parent, name)
        return name

    def _target_for(self, doc: DocumentRecord, rcfg: AutoRenameConfig) -> str:
        doc_id = int(doc.id or 0)
        custom = (self._custom_targets.get(doc_id) or "").strip()
        return custom or self._generated_target(doc, rcfg)

    def _archive_for(self, doc: DocumentRecord) -> str:
        doc_id = int(doc.id or 0)
        if doc_id in self._archive_choice:
            return self._archive_choice[doc_id]
        return resolve_ban_qlda_archive_subfolder(
            doc_type=doc.doc_type,
            document_group=doc.document_group,
            summary=doc.summary,
        )

    def _is_protected(self, doc: DocumentRecord) -> bool:
        """Already-renamed/standardized files are protected from re-renaming in In-place mode by default."""
        return (
            self.current_save_mode() == SAVE_MODE_IN_PLACE
            and not self.chk_allow_restandardize.isChecked()
            and self._is_already_renamed(doc)
        )

    def _populate_table(self) -> None:
        rcfg = self._active_rename_config()
        bold_font = QFont()
        bold_font.setBold(True)
        pending_bg = QBrush(QColor("#EFF6FF"))
        pending_orig_fg = QBrush(QColor("#1D4ED8"))
        pending_tgt_fg = QBrush(QColor("#0F766E"))
        unextracted_bg = QBrush(QColor("#FFF7ED"))
        unextracted_fg = QBrush(QColor("#9A3412"))
        done_muted_fg = QBrush(QColor("#64748B"))
        done_status_bg = QBrush(QColor("#F0FDF4"))
        done_status_fg = QBrush(QColor("#15803D"))

        self.tbl_files.blockSignals(True)
        with suspend_widget_updates(self.tbl_files):
            self.tbl_files.setRowCount(len(self._documents))
            for r, doc in enumerate(self._documents):
                doc_id = int(doc.id or 0)
                already_renamed = self._is_already_renamed(doc)
                unextracted = is_document_unextracted(doc)
                target_name = self._target_for(doc, rcfg)

                # Col 0: checkbox
                chk_item = QTableWidgetItem()
                chk_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsSelectable
                )
                chk_item.setData(Qt.ItemDataRole.UserRole, doc_id)
                chk_item.setCheckState(
                    Qt.CheckState.Checked if self._is_checked(doc) else Qt.CheckState.Unchecked
                )
                if not already_renamed:
                    chk_item.setBackground(unextracted_bg if unextracted else pending_bg)
                self.tbl_files.setItem(r, self.COL_CHECK, chk_item)

                # Col 1: original filename (read-only)
                orig_item = QTableWidgetItem(doc.file_name)
                orig_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                orig_item.setToolTip(doc.file_path)
                if not already_renamed:
                    orig_item.setFont(bold_font)
                    orig_item.setBackground(unextracted_bg if unextracted else pending_bg)
                    orig_item.setForeground(unextracted_fg if unextracted else pending_orig_fg)
                else:
                    orig_item.setForeground(done_muted_fg)
                self.tbl_files.setItem(r, self.COL_ORIGINAL, orig_item)

                # Col 2: editable target filename
                tgt_item = QTableWidgetItem(target_name)
                tgt_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
                tgt_item.setToolTip("Nhấp đúp để chỉnh sửa tên file đích theo ý muốn")
                if not already_renamed:
                    tgt_item.setFont(bold_font)
                    tgt_item.setBackground(unextracted_bg if unextracted else pending_bg)
                    tgt_item.setForeground(unextracted_fg if unextracted else pending_tgt_fg)
                else:
                    tgt_item.setForeground(done_muted_fg)
                self.tbl_files.setItem(r, self.COL_TARGET, tgt_item)

                # Col 3: Ban QLDA archive subfolder selector
                cmb_sub = QComboBox()
                for folder_name in BAN_QLDA_ARCHIVE_FOLDERS:
                    cmb_sub.addItem(folder_name, folder_name)
                idx_s = cmb_sub.findData(self._archive_for(doc))
                cmb_sub.setCurrentIndex(max(0, idx_s))
                cmb_sub.currentIndexChanged.connect(
                    lambda _i, did=doc_id, cmb=cmb_sub: self._archive_choice.__setitem__(
                        did, str(cmb.currentData() or BAN_QLDA_ARCHIVE_FOLDERS[0])
                    )
                )
                self.tbl_files.setCellWidget(r, self.COL_ARCHIVE_DIR, cmb_sub)

                # Col 4: status (highlight newly discovered files within last 24h)
                is_recent = _is_recently_discovered(doc)
                if already_renamed:
                    status_txt = (
                        "🆕 Mới vào · ✔ Đã đổi tên (được bảo vệ)"
                        if is_recent
                        else "✔ Đã đổi tên (được bảo vệ)"
                    )
                    st_item = QTableWidgetItem(status_txt)
                    st_item.setForeground(done_status_fg)
                    st_item.setBackground(done_status_bg)
                elif unextracted:
                    status_txt = (
                        "🆕 Mới vào · ⏳ Chờ trích xuất"
                        if is_recent
                        else "⏳ Chưa trích xuất xong"
                    )
                    st_item = QTableWidgetItem(status_txt)
                    st_item.setFont(bold_font)
                    st_item.setForeground(unextracted_fg)
                    st_item.setBackground(unextracted_bg)
                else:
                    status_txt = (
                        "🆕 Mới vào — chưa đổi tên"
                        if is_recent
                        else "● Mới — chưa đổi tên"
                    )
                    st_item = QTableWidgetItem(status_txt)
                    st_item.setFont(bold_font)
                    st_item.setForeground(pending_orig_fg)
                    st_item.setBackground(pending_bg)
                st_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.tbl_files.setItem(r, self.COL_STATUS, st_item)

        self.tbl_files.blockSignals(False)
        install_wheel_guard(self.tbl_files)
        self._sync_mode_controls()
        self._update_selected_counter()

    def _rebuild_target_filenames(self) -> None:
        self._custom_targets.clear()
        rcfg = self._active_rename_config()
        self.tbl_files.blockSignals(True)
        for r, doc in enumerate(self._documents):
            if r >= self.tbl_files.rowCount():
                break
            item = self.tbl_files.item(r, self.COL_TARGET)
            if item is not None:
                item.setText(self._generated_target(doc, rcfg))
        self.tbl_files.blockSignals(False)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        chk = self.tbl_files.item(item.row(), self.COL_CHECK)
        doc_id = chk.data(Qt.ItemDataRole.UserRole) if chk is not None else None
        if not isinstance(doc_id, int):
            return
        if item.column() == self.COL_TARGET:
            self._custom_targets[doc_id] = item.text().strip()
        elif item.column() == self.COL_CHECK:
            self._check_state[doc_id] = item.checkState() == Qt.CheckState.Checked
            self._update_selected_counter()
            if item.checkState() == Qt.CheckState.Checked:
                self._preview_row(item.row())

    def _set_all_checked(self, checked: bool) -> None:
        """Select / deselect EVERY document in the current list (all pages)."""
        for doc in self._all_documents:
            if doc.id is not None:
                self._check_state[int(doc.id)] = checked
        self._sync_visible_checkboxes()
        self._update_selected_counter()

    def _sync_visible_checkboxes(self) -> None:
        self.tbl_files.blockSignals(True)
        for r in range(self.tbl_files.rowCount()):
            it = self.tbl_files.item(r, self.COL_CHECK)
            if it is None:
                continue
            doc_id = it.data(Qt.ItemDataRole.UserRole)
            if isinstance(doc_id, int):
                it.setCheckState(
                    Qt.CheckState.Checked
                    if self._check_state.get(doc_id, False)
                    else Qt.CheckState.Unchecked
                )
        self.tbl_files.blockSignals(False)

    def select_unrenamed_all_pages(self) -> int:
        """Select ONLY documents not yet renamed/standardized across ALL pages."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = not self._is_already_renamed(doc)
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_unextracted_all_pages(self) -> int:
        """Select ONLY documents not yet extracted / awaiting AI across ALL pages."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = is_document_unextracted(doc)
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_contracts_and_minutes_all_pages(self) -> int:
        """Select ALL Hợp đồng, Phụ lục hợp đồng, and Biên bản across ALL pages for easy rename review."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = is_contract_or_minutes_doc(
                doc.doc_type,
                doc.file_name,
                include_non_admin=False,
                review_status=doc.review_status,
            )
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_design_dossiers_all_pages(self) -> int:
        """Select ALL Hồ sơ thiết kế & Khảo sát (HSTKKT, TKBVTC, TKCS, BCKS, BCNCKT, Bản vẽ, CDKT, Bảng tính...) across ALL pages."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = is_design_or_survey_dossier_doc(
                doc.doc_type,
                doc.summary,
                doc.file_name,
            )
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_problematic_names_all_pages(self) -> int:
        """Select ALL documents whose proposed target filename is generic ('Van ban'), unextracted, or needs review."""
        rcfg = self._active_rename_config()
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            target_low = self._target_for(doc, rcfg).lower()
            has_van_ban = any(tok in target_low for tok in ("van ban", "van_ban", "van-ban"))
            needs_check = (
                has_van_ban
                or is_document_unextracted(doc)
                or doc.review_status.value in ("REVIEW_REQUIRED", "ERROR")
            )
            self._check_state[int(doc.id)] = needs_check
            if needs_check:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_standards_all_pages(self) -> int:
        """Select ALL Technical Standards & Norms (TB, GB, TCVN, QCVN, ISO...) across ALL pages."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = is_standard_doc(doc.doc_type, doc.doc_number, doc.summary, doc.file_name)
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_tables_all_pages(self) -> int:
        """Select ALL Tables / Summary Schedules (Bảng biểu / Bảng tổng hợp) across ALL pages."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = is_table_doc(doc.doc_type, doc.doc_number, doc.summary, doc.file_name)
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def select_recent_discovered_all_pages(self, hours: float = 24.0) -> int:
        """Select ALL documents newly discovered in watched folders within the last `hours`."""
        count = 0
        for doc in self._all_documents:
            if doc.id is None:
                continue
            want = _is_recently_discovered(doc, hours=hours)
            self._check_state[int(doc.id)] = want
            if want:
                count += 1
        self._sync_visible_checkboxes()
        self._update_selected_counter()
        return count

    def request_rescan_selected(
        self,
        mode: str = "AI",
        *,
        docs: list[DocumentRecord] | None = None,
    ) -> int:
        """Emit `rescan_names_requested` for checked (or specified) docs and clear stale custom targets."""
        targets = list(docs) if docs is not None else self.selected_documents_all_pages()
        doc_ids = [int(d.id) for d in targets if d.id is not None]
        if not doc_ids:
            QMessageBox.information(
                self,
                "Chưa chọn văn bản",
                "Vui lòng tích chọn [✓] ít nhất 1 văn bản để quét lại tên.",
            )
            return 0
        for did in doc_ids:
            self._custom_targets.pop(did, None)
        self.rescan_names_requested.emit(doc_ids, (mode or "AI").strip().upper())
        return len(doc_ids)

    def selected_documents_all_pages(self) -> list[DocumentRecord]:
        return [d for d in self._all_documents if d.id is not None and self._is_checked(d)]

    def _update_selected_counter(self) -> None:
        selected = self.selected_documents_all_pages()
        protected = sum(1 for d in selected if self._is_protected(d))
        actionable = len(selected) - protected
        total = len(self._all_documents)
        unrenamed_total = sum(1 for d in self._all_documents if not self._is_already_renamed(d))
        renamed_total = total - unrenamed_total
        prot_txt = f" · {protected} đã chuẩn được bảo vệ" if protected else ""
        self.lbl_summary.setText(
            f"Đã chọn {len(selected)} / {total} tệp (● {unrenamed_total} chưa đổi tên · ✔ {renamed_total} đã chuẩn{prot_txt})"
        )
        self.btn_select_all.setText(f"Chọn nhanh [✓] ({total})")
        self.btn_rescan_names.setText(f"🔄 Quét lại tên ({len(selected)})")
        self.btn_rescan_names.setEnabled(len(selected) > 0)
        self.btn_execute.setText(f"Thực thi Đổi tên && Lưu trữ ({actionable} tệp)")
        self.btn_execute.setEnabled(actionable > 0)
        self.btn_smart_file_selected.setEnabled(len(selected) > 0)

    def _on_smart_filing_files_changed(self) -> None:
        self.files_updated.emit()
        self.reload()

    def smart_file_selected(self, *, silent: bool = False) -> tuple[int, int, list[str]]:
        """Auto-rename & file checked documents into configured 9-folder standard project trees."""
        plan = self.build_plan_items(include_protected=True)
        if not plan:
            if not silent:
                QMessageBox.information(
                    self, "Chưa chọn tệp", "Vui lòng tích chọn ít nhất 1 tệp để phân loại tự động."
                )
            return 0, 0, []
        if not silent:
            reply = QMessageBox.question(
                self,
                "Xác nhận xếp thư mục Dự án",
                f"Sẽ ĐỔI TÊN và DI CHUYỂN {len(plan)} tệp vào cây thư mục Dự án chuẩn.\n"
                "Có thể hoàn tác trong mục 'Cây Thư mục Dự án Chuẩn & Lịch sử Hoàn tác'.\n\n"
                "Tiếp tục?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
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

    def build_plan_items(
        self,
        *,
        include_protected: bool = False,
        docs: list[DocumentRecord] | None = None,
    ) -> list[FileOperationPlanItem]:
        """Collect ALL checked documents (every page) or explicit `docs` with edited names & archive folders.

        Already-standardized files are excluded in In-place mode unless the user explicitly
        enabled 'Cho phép đổi lại tên file đã đúng chuẩn' (or `include_protected=True`).
        """
        rcfg = self._active_rename_config()
        source_docs = self.selected_documents_all_pages() if docs is None else docs
        items: list[FileOperationPlanItem] = []
        for doc in source_docs:
            if doc.id is None:
                continue
            if not include_protected and self._is_protected(doc):
                continue
            items.append(
                FileOperationPlanItem(
                    doc_id=int(doc.id),
                    source_path=Path(doc.file_path),
                    target_filename=self._target_for(doc, rcfg),
                    archive_subfolder=self._archive_for(doc),
                    selected=True,
                )
            )
        return items

    def _confirm_execution(self, plan: list[FileOperationPlanItem], mode: str) -> bool:
        mode_label = {
            SAVE_MODE_IN_PLACE: "ĐỔI TÊN TRỰC TIẾP file gốc trên ổ đĩa",
            SAVE_MODE_COPY_TO_FOLDER: "SAO CHÉP & đổi tên sang thư mục đích (file gốc giữ nguyên)",
            SAVE_MODE_ARCHIVE_BAN_QLDA: (
                "DI CHUYỂN vào kho Ban QLDA"
                if str(self.cmb_archive_action.currentData() or "COPY") == "MOVE"
                else "SAO CHÉP vào kho Ban QLDA (file gốc giữ nguyên)"
            ),
        }.get(mode, mode)
        samples = "\n".join(
            f"  • {it.source_path.name}\n      → {it.target_filename}" for it in plan[:5]
        )
        more = f"\n  … và {len(plan) - 5} tệp khác" if len(plan) > 5 else ""
        protected = sum(1 for d in self.selected_documents_all_pages() if self._is_protected(d))
        prot_txt = (
            f"\n\n({protected} tệp đã đúng chuẩn được bảo vệ, sẽ KHÔNG bị đổi tên.)" if protected else ""
        )
        reply = QMessageBox.question(
            self,
            "Xác nhận Thực thi Đổi tên & Lưu trữ",
            f"Bạn sắp {mode_label} cho {len(plan)} tệp:\n\n{samples}{more}{prot_txt}\n\n"
            "Có thể khôi phục bằng nút '↶ Hoàn tác đổi tên...'. Tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def execute_selected(
        self,
        *,
        silent: bool = False,
        confirm: bool | None = None,
        docs: list[DocumentRecord] | None = None,
        include_protected: bool = False,
    ) -> tuple[int, int, list[str]]:
        """Run selected rename / copy / Ban QLDA archive operations across ALL pages (or explicit `docs`).

        Always asks for explicit confirmation in interactive mode, shows progress for large
        batches, and tags every audit row with a batch id so the run can be undone.
        """
        plan = self.build_plan_items(include_protected=include_protected, docs=docs)
        if not plan:
            if not silent:
                QMessageBox.information(
                    self,
                    "Chưa có tệp cần xử lý",
                    "Vui lòng tích chọn ít nhất 1 tệp chưa đúng chuẩn để thực thi.\n"
                    "(File đã đúng chuẩn được bảo vệ — bật 'Cho phép đổi lại tên file đã đúng chuẩn' nếu thật sự muốn.)",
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

        need_confirm = (not silent) if confirm is None else bool(confirm)
        if need_confirm and not self._confirm_execution(plan, mode):
            return 0, 0, []

        self._persist_rename_preferences()

        # Auto-safety DB checkpoint before bulk rename/move (>= 20 files) so user always has instant rollback
        if len(plan) >= 20:
            try:
                from pdf_doc_manager.application.backup_service import BackupService

                BackupService(
                    self.doc_service.db, self.settings_service.config
                ).create_auto_safety_checkpoint(f"pre_bulk_rename_{len(plan)}")
            except Exception:
                pass

        succeeded = 0
        skipped = 0
        errors: list[str] = []
        doc_by_id = {d.id: d for d in self._all_documents if d.id is not None}
        batch_id = new_rename_batch_id()

        progress: QProgressDialog | None = None
        if not silent and len(plan) > 20:
            progress = QProgressDialog(
                "Đang thực thi Đổi tên & Lưu trữ...", "Dừng", 0, len(plan), self
            )
            progress.setWindowTitle("Đổi tên & Lưu trữ")
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)

        all_known_paths = {d.file_path for d in self._all_documents if d.file_path}

        for idx, item in enumerate(plan):
            if progress is not None:
                if progress.wasCanceled():
                    errors.append(f"Người dùng đã dừng sau {idx}/{len(plan)} tệp.")
                    break
                progress.setValue(idx)
                progress.setLabelText(f"({idx + 1}/{len(plan)}) {item.source_path.name}")
                QApplication.processEvents()

            # Re-verify live path from DB & sibling SHA-256 recovery so stale UI cache / external rename never fails needlessly
            live_doc = self.doc_service.doc_repo.get_by_id(item.doc_id) or doc_by_id.get(item.doc_id)
            if live_doc is not None and live_doc.file_path:
                db_src = Path(live_doc.file_path)
                if db_src != item.source_path and _is_file_safe(db_src):
                    item.source_path = db_src
            if not _is_file_safe(item.source_path) and live_doc is not None:
                other_paths = {
                    p for p in all_known_paths if p != live_doc.file_path
                }
                recovered = resolve_live_source_path(
                    item.source_path,
                    expected_sha256=live_doc.sha256,
                    expected_size=live_doc.file_size,
                    excluded_paths=other_paths,
                )
                if recovered is not None:
                    item.source_path = recovered
                    # Sync recovered path to DB even if rename ends up SKIPPED (e.g. already at target name)
                    st_rec = _stat_safe(recovered)
                    folder_root = Path(live_doc.folder_path)
                    try:
                        rec_rel = recovered.relative_to(folder_root).as_posix()
                    except ValueError:
                        rec_rel = recovered.name
                    self.doc_service.doc_repo.mark_moved(
                        item.doc_id,
                        new_folder_id=live_doc.folder_id,
                        new_file_path=str(recovered),
                        new_folder_path=live_doc.folder_path,
                        new_relative_path=rec_rel,
                        new_file_name=recovered.name,
                        file_size=int(st_rec.st_size),
                        mtime_ns=int(st_rec.st_mtime_ns),
                    )
                    self.doc_service.doc_repo.sync_fts_document(item.doc_id)
                    all_known_paths.add(str(recovered))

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
                doc = live_doc or doc_by_id.get(item.doc_id)
                if outcome.db_path_changed and outcome.dest_path is not None and doc is not None:
                    st = _stat_safe(outcome.dest_path)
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
                            field_name="file_name" if outcome.db_path_changed else "file_copy",
                            action_type=AuditActionType.EDIT,
                            old_value=item.source_path.name,
                            new_value=outcome.dest_path.name,
                            changed_by="USER",
                            reason=tag_reason_with_batch(
                                f"Đổi tên & Lưu trữ ({mode}/{outcome.action})", batch_id
                            ),
                        )
                    )

        if progress is not None:
            progress.setValue(len(plan))
            progress.close()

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

    def _context_target_documents(self, row: int) -> list[DocumentRecord]:
        """Return checked documents across all pages, or selected rows, or the right-clicked row."""
        checked = [d for d in self._all_documents if self._is_checked(d)]
        if checked:
            return checked
        sel_model = self.tbl_files.selectionModel()
        if sel_model is not None:
            sel_rows = sorted({idx.row() for idx in sel_model.selectedRows()})
            picked = [self._documents[r] for r in sel_rows if 0 <= r < len(self._documents)]
            if picked:
                return picked
        if 0 <= row < len(self._documents):
            return [self._documents[row]]
        return []

    def _show_table_context_menu(self, pos: object) -> None:
        row = self.tbl_files.rowAt(pos.y())  # type: ignore[attr-defined]
        if not (0 <= row < len(self._documents)):
            return
        doc = self._documents[row]
        targets = self._context_target_documents(row)
        n_sel = len(targets)

        menu = QMenu(self)
        rescan_sub = menu.addMenu(f"🔄 Quét lại tên ({n_sel} tệp)")
        act_ctx_rule = rescan_sub.addAction("⚡ Quét lại nhanh (Quy tắc Offline + Annotation ký số)")
        act_ctx_ai = rescan_sub.addAction("✨ Quét lại bằng AI (Tiêu chuẩn)")
        act_ctx_ai_hd = rescan_sub.addAction("🔬 Quét lại chuyên sâu AI — Scan nét Trang 1")
        act_adhoc = menu.addAction(
            f"✨ Rà soát, trích xuất lại & Đề xuất đổi tên ({n_sel} tệp)..."
        )
        act_execute = menu.addAction(f"✓ Đổi tên ngay {n_sel} tệp này")
        act_execute.setEnabled(bool(targets))
        menu.addSeparator()
        is_chk = self._is_checked(doc)
        act_toggle = menu.addAction("☐ Bỏ tích dòng này" if is_chk else "☑ Tích chọn dòng này")
        menu.addSeparator()
        act_open_dir = menu.addAction("📂 Mở tại nguồn (Windows Explorer)")
        act_open_pdf = menu.addAction("📄 Mở file PDF")

        chosen = menu.exec(self.tbl_files.viewport().mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen is None:
            return
        if chosen == act_ctx_rule:
            self.request_rescan_selected("RULE", docs=targets)
        elif chosen == act_ctx_ai:
            self.request_rescan_selected("AI", docs=targets)
        elif chosen == act_ctx_ai_hd:
            self.request_rescan_selected("AI_HIGH_DPI", docs=targets)
        elif chosen == act_adhoc:
            paths = [d.file_path for d in targets if d.file_path]
            self.open_adhoc_rename_dialog(initial_paths=paths, auto_extract=True)
        elif chosen == act_execute:
            self.execute_selected(docs=targets, include_protected=True)
        elif chosen == act_toggle and doc.id is not None:
            new_state = not is_chk
            self._check_state[int(doc.id)] = new_state
            self.tbl_files.blockSignals(True)
            chk = self.tbl_files.item(row, self.COL_CHECK)
            if chk is not None:
                chk.setCheckState(
                    Qt.CheckState.Checked if new_state else Qt.CheckState.Unchecked
                )
            self.tbl_files.blockSignals(False)
            self._update_selected_counter()
        elif chosen == act_open_dir:
            ok, msg = self.doc_service.open_containing_folder(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở thư mục", msg)
        elif chosen == act_open_pdf:
            ok, msg = self.doc_service.open_pdf_external(doc.file_path)
            if not ok:
                QMessageBox.warning(self, "Không thể mở PDF", msg)

    def open_adhoc_rename_dialog(
        self,
        *,
        initial_paths: list[Path | str] | None = None,
        auto_extract: bool = False,
    ) -> None:
        """Open interactive dialog to browse ANY local folder/PDF files, re-extract proposals, and rename safely."""
        from pdf_doc_manager.ui.widgets.adhoc_rename_dialog import AdHocRenameDialog

        dlg = AdHocRenameDialog(
            self.doc_service,
            self.settings_service,
            suppress_cb=self._suppress_cb,
            parent=self,
        )
        if initial_paths:
            dlg.load_mixed_paths(initial_paths, append=True)
            if auto_extract:
                dlg.schedule_auto_extract(delay_ms=120)
        dlg.files_renamed.connect(self._on_smart_filing_files_changed)
        dlg.exec()

    # ------------------------------------------------------------------
    # Undo
    # ------------------------------------------------------------------
    def open_undo_dialog(self) -> bool:
        """Let the user pick a previous rename batch and restore original filenames."""
        batches = [b for b in self.history_service.list_batches(max_batches=15) if b.undoable_count > 0]
        if not batches:
            QMessageBox.information(
                self,
                "Hoàn tác đổi tên",
                "Không có lần đổi tên nào có thể hoàn tác (hoặc các tệp đã được đổi tên khác sau đó).",
            )
            return False
        labels = [b.label() for b in batches]
        chosen, ok = QInputDialog.getItem(
            self, "Hoàn tác đổi tên", "Chọn lần đổi tên cần khôi phục tên cũ:", labels, 0, False
        )
        if not ok or not chosen:
            return False
        batch = batches[labels.index(chosen)]
        reply = QMessageBox.question(
            self,
            "Xác nhận hoàn tác",
            f"Khôi phục tên cũ cho {batch.undoable_count} tệp của lần đổi tên này?\n"
            "(Không ghi đè: tệp nào bị trùng tên sẽ được bỏ qua.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return False
        outcome = self.history_service.undo_batch(batch, suppress_cb=self._suppress_cb)
        self.files_updated.emit()
        self.reload()
        msg = f"Đã khôi phục tên cũ cho {outcome.restored} tệp (bỏ qua: {outcome.skipped}, lỗi: {len(outcome.errors)})."
        details = outcome.errors[:6] + outcome.skipped_details[:6]
        if details:
            QMessageBox.warning(self, "Hoàn tác đổi tên", msg + "\n\n" + "\n".join(details))
        else:
            QMessageBox.information(self, "Hoàn tác đổi tên", msg)
        return outcome.restored > 0
