"""Smart Project Folder Tree Wizard & Live Auto-Filing / Undo Move Panel (v1.3.0)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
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
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.constants import (
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    SMART_PROJECT_SUBFOLDER_LABELS,
    SMART_PROJECT_SUBFOLDERS,
)
from pdf_doc_manager.core.project_organizer import (
    GENERIC_PROJECT_PRESETS,
    ProjectOrganizerService,
    ProjectSamplePreset,
    SubfolderRoutingRule,
    parse_comma_or_newline_tokens,
)
from pdf_doc_manager.domain.models import Project
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard


class ProjectTreeWizardDialog(QDialog):
    """Wizard/Manager: 'Khởi tạo Hệ thống Thư mục Dự án Chuẩn' (9 standard folders + editable routing rules)."""

    project_saved = Signal(int)

    def __init__(
        self,
        organizer: ProjectOrganizerService,
        *,
        initial_project_id: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.organizer = organizer
        self._current_project_id: int | None = initial_project_id

        self.setWindowTitle("Khởi tạo Hệ thống Thư mục Dự án Chuẩn (v1.3.0)")
        self.resize(920, 680)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        lbl_head = QLabel("Khởi tạo Hệ thống Thư mục Dự án Chuẩn (9 thư mục hạ tầng & Quy tắc phân loại)")
        lbl_head.setStyleSheet("font-size: 12.5pt; font-weight: 700; color: #1B3A5C;")
        root.addWidget(lbl_head)

        # Sample presets row (strictly fictional generic presets)
        preset_row = QHBoxLayout()
        preset_row.addWidget(QLabel("Mẫu dự án nhanh:"))
        self.preset_buttons: dict[str, QPushButton] = {}
        for preset in GENERIC_PROJECT_PRESETS:
            btn = QPushButton(f"📋 {preset.code} — {preset.name}")
            btn.setToolTip(f"Điền mẫu thông tin giả lập cho {preset.name}")
            btn.clicked.connect(lambda _checked=False, p=preset: self.apply_preset(p))
            preset_row.addWidget(btn)
            self.preset_buttons[preset.code] = btn
        preset_row.addStretch(1)
        root.addLayout(preset_row)

        # Project info form
        gb_proj = QGroupBox("1. Thông tin Dự án && Thư mục gốc Kho lưu trữ")
        form = QFormLayout(gb_proj)

        sel_row = QHBoxLayout()
        self.cmb_existing_project = QComboBox()
        self.cmb_existing_project.addItem("➕ Tạo dự án mới...", None)
        sel_row.addWidget(self.cmb_existing_project, 1)
        form.addRow("Chọn dự án hiện có:", sel_row)

        self.txt_code = QLineEdit()
        self.txt_code.setPlaceholderText("VD: DA-CAU-SH, CT-BAC-NAM, KDT-MOI")
        self.txt_name = QLineEdit()
        self.txt_name.setPlaceholderText("VD: Dự án Cầu Sông Hồng")
        self.txt_keywords = QLineEdit()
        self.txt_keywords.setPlaceholderText("Từ khóa cách nhau dấu phẩy (VD: Cầu Sông Hồng, DA-CAU-SH)")
        self.txt_prefixes = QLineEdit()
        self.txt_prefixes.setPlaceholderText("Tiền tố hợp đồng / gói thầu (VD: XL-01, TV-01, SH-)")

        dir_row = QHBoxLayout()
        self.txt_root_dir = QLineEdit()
        self.txt_root_dir.setPlaceholderText("Chọn thư mục gốc để tạo 9 thư mục con chuẩn...")
        self.btn_browse_root = QPushButton("Chọn thư mục...")
        dir_row.addWidget(self.txt_root_dir, 1)
        dir_row.addWidget(self.btn_browse_root)

        self.chk_auto_filing = QCheckBox("Bật tự động xếp thư mục cho dự án này")

        form.addRow("Mã dự án (*):", self.txt_code)
        form.addRow("Tên dự án (*):", self.txt_name)
        form.addRow("Từ khóa nhận diện:", self.txt_keywords)
        form.addRow("Tiền tố Hợp đồng / Gói thầu:", self.txt_prefixes)
        form.addRow("Thư mục gốc Kho lưu trữ (*):", dir_row)
        form.addRow("", self.chk_auto_filing)
        root.addWidget(gb_proj)

        # Editable 9-Subfolder Routing Rules Table
        gb_rules = QGroupBox("2. Cây 9 Thư mục Chuẩn && Quy tắc Định tuyến (Có thể chỉnh sửa trực tiếp)")
        vr = QVBoxLayout(gb_rules)
        self.tbl_rules = QTableWidget(0, 5)
        self.tbl_rules.setHorizontalHeaderLabels(
            [
                "Thư mục con chuẩn",
                "Mô tả",
                "Loại văn bản (phẩy)",
                "Nhóm hồ sơ (phẩy)",
                "Từ khóa định tuyến (phẩy)",
            ]
        )
        self.tbl_rules.setAlternatingRowColors(True)
        self.tbl_rules.verticalHeader().setVisible(False)
        hdr = self.tbl_rules.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        vr.addWidget(self.tbl_rules, 1)

        rule_btn_row = QHBoxLayout()
        self.btn_reset_rules = QPushButton("Khôi phục quy tắc mặc định")
        self.lbl_tree_status = QLabel("Sẵn sàng khởi tạo 9 thư mục chuẩn.")
        self.lbl_tree_status.setStyleSheet("color: #0F4C75; font-weight: 600;")
        rule_btn_row.addWidget(self.btn_reset_rules)
        rule_btn_row.addSpacing(10)
        rule_btn_row.addWidget(self.lbl_tree_status, 1)
        vr.addLayout(rule_btn_row)
        root.addWidget(gb_rules, 1)

        # Footer action buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_generate_tree = QPushButton("🚀 Lưu Dự án && Khởi tạo 9 Thư mục Chuẩn")
        self.btn_generate_tree.setProperty("primary", True)
        self.btn_close = QPushButton("Đóng")
        btn_row.addWidget(self.btn_generate_tree)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

        # Signals
        self.cmb_existing_project.currentIndexChanged.connect(self._on_existing_project_changed)
        self.btn_browse_root.clicked.connect(self._browse_root)
        self.btn_reset_rules.clicked.connect(self._reset_rules_table)
        self.btn_generate_tree.clicked.connect(self.save_and_generate_tree)
        self.btn_close.clicked.connect(self.accept)

        self._reload_existing_projects()
        if initial_project_id is not None:
            idx = self.cmb_existing_project.findData(initial_project_id)
            if idx >= 0:
                self.cmb_existing_project.setCurrentIndex(idx)
        else:
            self._populate_rules_table(self.organizer.list_routing_rules(None))
        install_wheel_guard(self)

    def _reload_existing_projects(self) -> None:
        self.cmb_existing_project.blockSignals(True)
        self.cmb_existing_project.clear()
        self.cmb_existing_project.addItem("➕ Tạo dự án mới...", None)
        for p in self.organizer.list_project_profiles():
            self.cmb_existing_project.addItem(f"[{p.code}] {p.name}", p.id)
        self.cmb_existing_project.blockSignals(False)

    def _on_existing_project_changed(self) -> None:
        pid = self.cmb_existing_project.currentData()
        self._current_project_id = int(pid) if isinstance(pid, int) else None
        if self._current_project_id is None:
            self.txt_code.clear()
            self.txt_name.clear()
            self.txt_keywords.clear()
            self.txt_prefixes.clear()
            self.txt_root_dir.clear()
            self.chk_auto_filing.setChecked(False)
            self._populate_rules_table(self.organizer.list_routing_rules(None))
            return

        proj = self.organizer.project_repo.get_by_id(self._current_project_id)
        if proj is not None:
            self.txt_code.setText(proj.code)
            self.txt_name.setText(proj.name)
            self.txt_keywords.setText(", ".join(proj.keywords))
            self.txt_prefixes.setText(", ".join(proj.contract_prefixes))
            self.txt_root_dir.setText(proj.root_archive_folder or "")
            self.chk_auto_filing.setChecked(bool(proj.auto_filing_enabled))
            self._populate_rules_table(self.organizer.list_routing_rules(proj.id))

    def apply_preset(self, preset: ProjectSamplePreset) -> None:
        """Populate form fields with a neutral generic infrastructure preset."""
        self.cmb_existing_project.blockSignals(True)
        self.cmb_existing_project.setCurrentIndex(0)
        self.cmb_existing_project.blockSignals(False)
        self._current_project_id = None
        self.txt_code.setText(preset.code)
        self.txt_name.setText(preset.name)
        self.txt_keywords.setText(", ".join(preset.keywords))
        self.txt_prefixes.setText(", ".join(preset.contract_prefixes))
        self.chk_auto_filing.setChecked(True)
        self._populate_rules_table(self.organizer.list_routing_rules(None))
        self.lbl_tree_status.setText(f"Đã nạp mẫu '{preset.code}' — chọn Thư mục gốc kho lưu trữ để khởi tạo.")

    def _populate_rules_table(self, rules: list[SubfolderRoutingRule]) -> None:
        self.tbl_rules.setRowCount(len(rules))
        for r, rule in enumerate(rules):
            it_sub = QTableWidgetItem(rule.subfolder_name)
            it_sub.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            it_sub.setData(Qt.ItemDataRole.UserRole, rule.priority)
            it_lbl = QTableWidgetItem(rule.display_label)
            it_dt = QTableWidgetItem(", ".join(rule.doc_types))
            it_grp = QTableWidgetItem(", ".join(rule.dossier_groups))
            it_kw = QTableWidgetItem(", ".join(rule.keywords))
            self.tbl_rules.setItem(r, 0, it_sub)
            self.tbl_rules.setItem(r, 1, it_lbl)
            self.tbl_rules.setItem(r, 2, it_dt)
            self.tbl_rules.setItem(r, 3, it_grp)
            self.tbl_rules.setItem(r, 4, it_kw)

    def _reset_rules_table(self) -> None:
        rules = self.organizer.reset_default_routing_rules(self._current_project_id)
        self._populate_rules_table(rules)
        self.lbl_tree_status.setText("Đã khôi phục 9 quy tắc định tuyến mặc định.")

    def _browse_root(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn Thư mục gốc Kho lưu trữ Dự án",
            self.txt_root_dir.text().strip() or str(Path.home()),
        )
        if chosen:
            self.txt_root_dir.setText(chosen)

    def save_and_generate_tree(self, *, silent: bool = False) -> Project | None:
        """Persist project profile, editable subfolder rules, and generate all 9 standard subfolders on disk."""
        code = self.txt_code.text().strip().upper()
        name = self.txt_name.text().strip()
        root_dir_txt = self.txt_root_dir.text().strip()
        if not code or not name:
            if not silent:
                QMessageBox.warning(self, "Thiếu thông tin", "Vui lòng nhập đầy đủ Mã dự án và Tên dự án.")
            return None
        if not root_dir_txt:
            if not silent:
                QMessageBox.warning(
                    self,
                    "Thiếu Thư mục gốc",
                    "Vui lòng chọn Thư mục gốc Kho lưu trữ để khởi tạo 9 thư mục chuẩn.",
                )
            return None

        proj = self.organizer.setup_project_profile(
            code=code,
            name=name,
            root_archive_folder=root_dir_txt,
            keywords=self.txt_keywords.text(),
            contract_prefixes=self.txt_prefixes.text(),
            auto_filing_enabled=self.chk_auto_filing.isChecked(),
            create_folders=True,
        )
        assert proj.id is not None
        self._current_project_id = proj.id

        # Persist edited routing rules from table
        for r in range(self.tbl_rules.rowCount()):
            sub_item = self.tbl_rules.item(r, 0)
            if sub_item is None:
                continue
            sub_name = sub_item.text().strip()
            prio = int(sub_item.data(Qt.ItemDataRole.UserRole) or (r + 1) * 10)
            lbl = (self.tbl_rules.item(r, 1).text().strip() if self.tbl_rules.item(r, 1) else sub_name)
            dts = parse_comma_or_newline_tokens(
                self.tbl_rules.item(r, 2).text() if self.tbl_rules.item(r, 2) else ""
            )
            grps = parse_comma_or_newline_tokens(
                self.tbl_rules.item(r, 3).text() if self.tbl_rules.item(r, 3) else ""
            )
            kws = parse_comma_or_newline_tokens(
                self.tbl_rules.item(r, 4).text() if self.tbl_rules.item(r, 4) else ""
            )
            self.organizer.save_routing_rule(
                SubfolderRoutingRule(
                    project_id=proj.id,
                    subfolder_name=sub_name,
                    display_label=lbl,
                    doc_types=dts,
                    dossier_groups=grps,
                    keywords=kws,
                    priority=prio,
                    is_active=True,
                )
            )

        self._reload_existing_projects()
        idx = self.cmb_existing_project.findData(proj.id)
        if idx >= 0:
            self.cmb_existing_project.blockSignals(True)
            self.cmb_existing_project.setCurrentIndex(idx)
            self.cmb_existing_project.blockSignals(False)

        self.lbl_tree_status.setStyleSheet("color: #137333; font-weight: 600;")
        self.lbl_tree_status.setText(
            f"✓ Đã khởi tạo 9 thư mục chuẩn & lưu quy tắc cho [{proj.code}] tại {proj.root_archive_folder}"
        )
        self.project_saved.emit(proj.id)
        if not silent:
            QMessageBox.information(
                self,
                "Khởi tạo thành công",
                f"Đã khởi tạo thành công 9 thư mục chuẩn cho dự án [{proj.code}] {proj.name} tại:\n"
                f"{proj.root_archive_folder}",
            )
        return proj


class SmartProjectFilingPanel(QGroupBox):
    """'Cây Thư mục & Tự động Phân loại' panel with live subfolder counts, confidence slider & Undo Move."""

    config_changed = Signal()
    files_changed = Signal()

    def __init__(
        self,
        organizer: ProjectOrganizerService,
        settings_service: SettingsService,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("Cây Thư mục && Tự động Phân loại (Smart Project Filing)", parent)
        self.setMinimumHeight(340)
        self.organizer = organizer
        self.settings_service = settings_service
        self._suppress_cb = suppress_cb

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # Top control rows (2 compact responsive rows to prevent overflow at 1280x720)
        top_row1 = QHBoxLayout()
        self.chk_auto_filing = QCheckBox("Tự động đổi tên && xếp thư mục khi có file mới")
        self.chk_auto_filing.setStyleSheet("font-weight: 600; color: #1B3A5C;")

        self.lbl_threshold = QLabel("Ngưỡng tin cậy: 0.80")
        self.lbl_threshold.setMinimumWidth(120)
        self.slider_confidence = QSlider(Qt.Orientation.Horizontal)
        self.slider_confidence.setRange(50, 100)
        self.slider_confidence.setSingleStep(5)
        self.slider_confidence.setPageStep(5)
        self.slider_confidence.setFixedWidth(130)
        self.slider_confidence.setToolTip(
            "Chỉ tự động xếp vào thư mục chuyên môn khi độ tin cậy >= ngưỡng này (mặc định 0.80); "
            "thấp hơn sẽ chuyển về 00_Inbox_Cho_phan_loai."
        )

        top_row1.addWidget(self.chk_auto_filing)
        top_row1.addSpacing(8)
        top_row1.addWidget(self.lbl_threshold)
        top_row1.addWidget(self.slider_confidence)
        top_row1.addStretch(1)
        root.addLayout(top_row1)

        top_row2 = QHBoxLayout()
        self.btn_open_wizard = QPushButton("🗂️ Khởi tạo Hệ thống Thư mục Dự án Chuẩn...")
        self.btn_open_wizard.setProperty("primary", True)
        top_row2.addWidget(self.btn_open_wizard)
        top_row2.addStretch(1)
        root.addLayout(top_row2)

        # Split bottom: Left = Live 9-subfolder counts | Right = Undo Move History Log
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left side
        left_w = QWidget()
        lv = QVBoxLayout(left_w)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)

        proj_row = QHBoxLayout()
        proj_row.addWidget(QLabel("Dự án:"))
        self.cmb_project = QComboBox()
        self.cmb_project.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_project.setMinimumContentsLength(14)
        self.cmb_project.setMinimumWidth(0)
        self.btn_refresh_counts = QPushButton("Làm mới số lượng")
        proj_row.addWidget(self.cmb_project, 1)
        proj_row.addWidget(self.btn_refresh_counts)
        lv.addLayout(proj_row)

        self.lbl_project_root = QLabel("Thư mục gốc: Chưa cấu hình")
        self.lbl_project_root.setStyleSheet("color: #475569; font-size: 9pt;")
        self.lbl_project_root.setWordWrap(True)
        lv.addWidget(self.lbl_project_root)

        self.tbl_folder_tree = QTableWidget(0, 3)
        self.tbl_folder_tree.setHorizontalHeaderLabels(["Thư mục chuẩn", "Nhóm hồ sơ", "Số tệp"])
        self.tbl_folder_tree.setAlternatingRowColors(True)
        self.tbl_folder_tree.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_folder_tree.verticalHeader().setVisible(False)
        self.tbl_folder_tree.setMinimumHeight(175)
        self.tbl_folder_tree.setMaximumHeight(240)
        h_left = self.tbl_folder_tree.horizontalHeader()
        h_left.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        h_left.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        h_left.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        lv.addWidget(self.tbl_folder_tree)
        splitter.addWidget(left_w)

        # Right side: Undo Move history log folded in CollapsibleBox (collapsed by default)
        self.undo_history_collapsible = CollapsibleBox(
            "Lịch sử Tự động Phân loại & Hoàn tác (Undo History)",
            collapsed=True,
        )
        right_w = QWidget()
        rv = QVBoxLayout(right_w)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)

        hist_hdr = QHBoxLayout()
        lbl_hist = QLabel("Lịch sử Tự động Phân loại & Hoàn tác (Undo Move)")
        lbl_hist.setStyleSheet("font-weight: 600; color: #1B3A5C;")
        self.btn_undo_move = QPushButton("↩ Hoàn tác (Undo Move)")
        self.btn_undo_move.setEnabled(False)
        hist_hdr.addWidget(lbl_hist, 1)
        hist_hdr.addWidget(self.btn_undo_move)
        rv.addLayout(hist_hdr)

        self.tbl_history = QTableWidget(0, 4)
        self.tbl_history.setHorizontalHeaderLabels(
            ["Dự án / Thư mục", "File gốc → File đích", "Tin cậy", "Trạng thái"]
        )
        self.tbl_history.setAlternatingRowColors(True)
        self.tbl_history.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_history.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_history.verticalHeader().setVisible(False)
        self.tbl_history.setMinimumHeight(150)
        self.tbl_history.setMaximumHeight(240)
        h_right = self.tbl_history.horizontalHeader()
        h_right.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        h_right.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        h_right.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        h_right.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        rv.addWidget(self.tbl_history)
        self.undo_history_collapsible.set_content_widget(right_w)
        splitter.addWidget(self.undo_history_collapsible)

        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 5)
        root.addWidget(splitter)

        # Signals
        self.chk_auto_filing.toggled.connect(self._on_auto_filing_toggled)
        self.slider_confidence.valueChanged.connect(self._on_slider_changed)
        self.btn_open_wizard.clicked.connect(self.open_wizard)
        self.cmb_project.currentIndexChanged.connect(self.refresh_folder_counts)
        self.btn_refresh_counts.clicked.connect(self.reload)
        self.tbl_history.itemSelectionChanged.connect(self._sync_undo_button)
        self.btn_undo_move.clicked.connect(self.undo_selected_move)

        install_wheel_guard(self)
        self.reload()

    def _on_auto_filing_toggled(self, checked: bool) -> None:
        cfg = self.settings_service.get_config()
        cfg.smart_filing.auto_filing_enabled = bool(checked)
        self.settings_service.save_config()
        self.config_changed.emit()

    def _on_slider_changed(self, value: int) -> None:
        thr = round(value / 100.0, 2)
        self.lbl_threshold.setText(f"Ngưỡng tin cậy: {thr:.2f}")
        cfg = self.settings_service.get_config()
        cfg.smart_filing.confidence_threshold = thr
        self.settings_service.save_config()
        self.config_changed.emit()

    def open_wizard(self) -> None:
        pid = self.cmb_project.currentData()
        dlg = ProjectTreeWizardDialog(
            self.organizer,
            initial_project_id=pid if isinstance(pid, int) else None,
            parent=self,
        )
        dlg.project_saved.connect(lambda _pid: self.reload())
        dlg.exec()
        self.reload()

    def reload(self) -> None:
        cfg = self.settings_service.get_config()
        self.chk_auto_filing.blockSignals(True)
        self.chk_auto_filing.setChecked(bool(cfg.smart_filing.auto_filing_enabled))
        self.chk_auto_filing.blockSignals(False)

        thr_pct = int(
            round(
                float(
                    cfg.smart_filing.confidence_threshold
                    or DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD
                )
                * 100
            )
        )
        thr_pct = max(50, min(100, thr_pct))
        self.slider_confidence.blockSignals(True)
        self.slider_confidence.setValue(thr_pct)
        self.slider_confidence.blockSignals(False)
        self.lbl_threshold.setText(f"Ngưỡng tin cậy: {thr_pct / 100.0:.2f}")

        cur_pid = self.cmb_project.currentData()
        projects = self.organizer.list_project_profiles()
        self.cmb_project.blockSignals(True)
        self.cmb_project.clear()
        if not projects:
            self.cmb_project.addItem("(Chưa có dự án — bấm Khởi tạo Hệ thống Thư mục...)", None)
        else:
            for p in projects:
                self.cmb_project.addItem(f"[{p.code}] {p.name}", p.id)
            if cur_pid is not None:
                idx = self.cmb_project.findData(cur_pid)
                if idx >= 0:
                    self.cmb_project.setCurrentIndex(idx)
        self.cmb_project.blockSignals(False)

        self.refresh_folder_counts()
        self.refresh_history()

    def refresh_folder_counts(self) -> None:
        pid = self.cmb_project.currentData()
        proj = self.organizer.project_repo.get_by_id(int(pid)) if isinstance(pid, int) else None
        if proj is not None and proj.root_archive_folder:
            self.lbl_project_root.setText(f"Kho lưu trữ: {proj.root_archive_folder}")
            counts = self.organizer.get_project_subfolder_counts(proj.root_archive_folder)
        else:
            self.lbl_project_root.setText("Kho lưu trữ: Chưa cấu hình thư mục gốc")
            counts = {sub: 0 for sub in SMART_PROJECT_SUBFOLDERS}

        self.tbl_folder_tree.setRowCount(len(SMART_PROJECT_SUBFOLDERS))
        for r, sub in enumerate(SMART_PROJECT_SUBFOLDERS):
            full_lbl = SMART_PROJECT_SUBFOLDER_LABELS.get(sub, sub)
            desc = full_lbl.split("—", 1)[1].strip() if "—" in full_lbl else full_lbl
            cnt = counts.get(sub, 0)
            self.tbl_folder_tree.setItem(r, 0, QTableWidgetItem(sub))
            self.tbl_folder_tree.setItem(r, 1, QTableWidgetItem(desc))
            cnt_item = QTableWidgetItem(str(cnt))
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.tbl_folder_tree.setItem(r, 2, cnt_item)

    def refresh_history(self) -> None:
        entries = self.organizer.list_filing_history(limit=30, include_undone=True)
        self.tbl_history.setRowCount(len(entries))
        for r, ent in enumerate(entries):
            proj_txt = f"[{ent.project_code or ''}]/{ent.subfolder_name}"
            it_proj = QTableWidgetItem(proj_txt)
            it_proj.setData(Qt.ItemDataRole.UserRole, ent.id)
            it_proj.setData(Qt.ItemDataRole.UserRole + 1, ent.is_undone)
            it_files = QTableWidgetItem(f"{ent.source_file_name} → {ent.dest_file_name}")
            it_files.setToolTip(f"Từ: {ent.source_path}\nĐến: {ent.dest_path}")
            it_conf = QTableWidgetItem(f"{int(round(ent.match_confidence * 100))}%")
            it_conf.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it_st = QTableWidgetItem("Đã hoàn tác" if ent.is_undone else "Đã xếp")
            self.tbl_history.setItem(r, 0, it_proj)
            self.tbl_history.setItem(r, 1, it_files)
            self.tbl_history.setItem(r, 2, it_conf)
            self.tbl_history.setItem(r, 3, it_st)
        self._sync_undo_button()

    def _sync_undo_button(self) -> None:
        row = self.tbl_history.currentRow()
        if row < 0:
            self.btn_undo_move.setEnabled(False)
            return
        it = self.tbl_history.item(row, 0)
        is_undone = bool(it.data(Qt.ItemDataRole.UserRole + 1)) if it is not None else True
        self.btn_undo_move.setEnabled(not is_undone)

    def undo_selected_move(self, *, silent: bool = False) -> bool:
        row = self.tbl_history.currentRow()
        if row < 0:
            return False
        it = self.tbl_history.item(row, 0)
        if it is None:
            return False
        hist_id = it.data(Qt.ItemDataRole.UserRole)
        if not isinstance(hist_id, int):
            return False
        res = self.organizer.undo_move(hist_id, suppress_cb=self._suppress_cb)
        self.refresh_folder_counts()
        self.refresh_history()
        if res.ok:
            self.files_changed.emit()
            if not silent:
                QMessageBox.information(self, "Hoàn tác thành công", res.message)
            return True
        if not silent:
            QMessageBox.warning(self, "Không thể hoàn tác", res.message)
        return False
