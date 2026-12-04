"""Settings screen for OCR, AI Dynamic Model Routing, Automated Multi-Project Key Wizard, Projects & Backup."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.backup_service import BackupError, BackupService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import (
    DEFAULT_GEMINI_MODEL,
    SUPPORTED_GEMINI_MODELS,
    detect_project_root,
    parse_api_keys,
    read_storage_preference_mode,
    resolve_local_appdata_data_dir,
)
from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    migrate_user_data_storage,
)
from pdf_doc_manager.constants import (
    AUTO_MODEL_ROUTING_LABEL,
    AUTO_MODEL_ROUTING_MODE,
    CUSTOM_SELECTABLE_GEMINI_MODELS,
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    MANUAL_MODEL_ROUTING_LABEL,
    MANUAL_MODEL_ROUTING_MODE,
    OFFLINE_POLICY_DEFER_AI,
    OFFLINE_POLICY_IMMEDIATE_OCR,
    OFFLINE_POLICY_LABELS_VI,
)
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.ui.widgets.project_tree_manager import ProjectTreeWizardDialog
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_TIMEOUT_SECONDS,
    GeminiConnectionStatus,
    build_vertex_key_guidance_vi,
    is_vertex_ai_api_key,
)
from pdf_doc_manager.infrastructure.ai.key_provisioner import (
    AI_STUDIO_APIKEY_URL,
    ApiKeyProvisioner,
    KeyProvisionConfig,
    ProvisionedKeyResult,
)
from pdf_doc_manager.ui.labels_vi import DOSSIER_GROUPS_VI
from pdf_doc_manager.ui.theme import apply_app_theme
from pdf_doc_manager.ui.views.about_view import (
    AboutDonateWidget,
    AppUpdateDialog,
    create_about_donate_widget,
)
from pdf_doc_manager.ui.workers.async_runner import UiTaskSlot

API_KEY_STUDIO_URL = AI_STUDIO_APIKEY_URL


class _KeyProvisionWorker(QThread):
    """Background worker executing Playwright multi-project API key provisioning."""

    status_changed = Signal(str)
    log_appended = Signal(str)
    progress_changed = Signal(int, int)
    finished_result = Signal(object)

    def __init__(
        self,
        provisioner: ApiKeyProvisioner,
        app_config: object,
        prov_config: KeyProvisionConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._provisioner = provisioner
        self._app_config = app_config
        self._prov_config = prov_config
        self.cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            res = self._provisioner.provision_and_save(
                self._app_config,  # type: ignore[arg-type]
                self._prov_config,
                status_cb=self.status_changed.emit,
                log_cb=self.log_appended.emit,
                progress_cb=self.progress_changed.emit,
                cancel_event=self.cancel_event,
            )
        except Exception as exc:
            err_detail = f"{type(exc).__name__}: {exc}"
            self.log_appended.emit(f"✗ Lỗi không mong đợi trong luồng tạo API Key: {err_detail}")
            res = ProvisionedKeyResult(
                ok=False,
                errors=[err_detail],
                logs=[err_detail],
            )
        self.finished_result.emit(res)


class AutoKeyProvisionWizardDialog(QDialog):
    """Wizard: 'Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng)' using Playwright + live ping."""

    keys_provisioned = Signal(list)

    def __init__(
        self,
        settings_service: SettingsService,
        *,
        provisioner: ApiKeyProvisioner | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self.provisioner = provisioner or ApiKeyProvisioner()
        self._worker: _KeyProvisionWorker | None = None
        self.last_result: ProvisionedKeyResult | None = None

        self.setWindowTitle("Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng)")
        self.resize(660, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        lbl_head = QLabel("Trình tự động tạo Gemini API Key đa Project (Nhân 3–5× hạn mức Free Tier)")
        lbl_head.setStyleSheet("font-size: 11.5pt; font-weight: 700; color: #1B3A5C;")
        lbl_head.setWordWrap(True)
        root.addWidget(lbl_head)

        lbl_desc = QLabel(
            "Trình duyệt sẽ mở <b>aistudio.google.com/apikey</b> bằng hồ sơ bền vững (Chrome/Edge), "
            "tự tạm dừng nếu cần bạn đăng nhập Google / xác thực 2FA, sau đó lặp <b>N lần</b> tạo "
            "<i>Create API key → Create API key in new project</i>, lọc trùng, kiểm tra ping live và lưu thẳng vào cấu hình."
        )
        lbl_desc.setWordWrap(True)
        lbl_desc.setTextFormat(Qt.TextFormat.RichText)
        lbl_desc.setStyleSheet("color: #334155;")
        root.addWidget(lbl_desc)

        form = QFormLayout()
        self.spin_key_count = QSpinBox()
        self.spin_key_count.setRange(1, 20)
        self.spin_key_count.setValue(5)
        self.spin_key_count.setSuffix(" API Key (Project riêng)")

        self.lbl_key_recommendation = QLabel(
            "Khuyến nghị tối ưu: Tạo 3–5 API Key / 1 tài khoản Google (mỗi key 1 Project riêng để tránh "
            "giới hạn tạo Project miễn phí). Để đạt 10–15 Key, hãy chạy từng đợt 3–5 Key trên 2–3 tài khoản "
            "Google khác nhau — hệ thống sẽ tự động cộng dồn và lọc trùng."
        )
        self.lbl_key_recommendation.setWordWrap(True)
        self.lbl_key_recommendation.setStyleSheet(
            "color: #475569; font-size: 9pt; padding-bottom: 4px;"
        )

        self.cmb_browser_channel = QComboBox()
        self.cmb_browser_channel.addItem("Tự động (Ưu tiên CDP 9222 nếu đang mở, hoặc Edge / Chrome trên máy)", "auto")
        self.cmb_browser_channel.addItem("Kết nối Chrome/Edge thật qua CDP (127.0.0.1:9222 — Vượt chặn OAuth)", "cdp")
        self.cmb_browser_channel.addItem("Microsoft Edge (msedge)", "msedge")
        self.cmb_browser_channel.addItem("Google Chrome (chrome)", "chrome")
        self.cmb_browser_channel.addItem("Playwright Chromium", "chromium")

        self.chk_validate_live = QCheckBox("Kiểm tra live API ping trước khi lưu vào cấu hình")
        self.chk_validate_live.setChecked(True)

        self.chk_logout_before_start = QCheckBox(
            "Đăng xuất tài khoản Google hiện tại trước khi bắt đầu (xoay tua tài khoản khác)"
        )
        self.chk_logout_before_start.setChecked(False)

        self.chk_keep_browser_open = QCheckBox(
            "Giữ mở trình duyệt nếu Google yêu cầu tạo Project thủ công (Google Cloud Console)"
        )
        self.chk_keep_browser_open.setChecked(True)

        form.addRow("Số lượng API Key mục tiêu:", self.spin_key_count)
        form.addRow("", self.lbl_key_recommendation)
        form.addRow("Trình duyệt tự động:", self.cmb_browser_channel)
        form.addRow("", self.chk_validate_live)
        form.addRow("", self.chk_logout_before_start)
        form.addRow("", self.chk_keep_browser_open)
        root.addLayout(form)

        self.lbl_status = QLabel("Sẵn sàng. Chọn số lượng key (1–20) và bấm Bắt đầu.")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-weight: 600; color: #1B5E9E;")
        root.addWidget(self.lbl_status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        self.txt_logs = QPlainTextEdit()
        self.txt_logs.setReadOnly(True)
        self.txt_logs.setPlaceholderText("Nhật ký tiến trình tạo API Key tự động sẽ hiển thị tại đây...")
        root.addWidget(self.txt_logs, 1)

        btn_row = QHBoxLayout()
        self.btn_open_studio = QPushButton("Mở AI Studio thủ công")
        self.btn_start = QPushButton("⚡ Bắt đầu tạo tự động")
        self.btn_start.setProperty("primary", True)
        self.btn_cancel = QPushButton("Đóng")
        btn_row.addWidget(self.btn_open_studio)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_start)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

        self.btn_open_studio.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(API_KEY_STUDIO_URL))
        )
        self.btn_start.clicked.connect(self.start_provisioning)
        self.btn_cancel.clicked.connect(self._on_cancel_or_close)

    def start_provisioning(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.txt_logs.clear()
        self.progress.setValue(0)
        self.btn_start.setEnabled(False)
        self.btn_cancel.setText("Dừng / Hủy")

        prov_cfg = KeyProvisionConfig(
            target_count=self.spin_key_count.value(),
            browser_channel=str(self.cmb_browser_channel.currentData() or "auto"),
            validate_live=self.chk_validate_live.isChecked(),
            logout_before_start=self.chk_logout_before_start.isChecked(),
            keep_browser_open_on_error=self.chk_keep_browser_open.isChecked(),
            allow_existing_project=True,
        )
        worker = _KeyProvisionWorker(
            self.provisioner,
            self.settings_service.get_config(),
            prov_cfg,
            parent=self,
        )
        worker.status_changed.connect(self.lbl_status.setText)
        worker.log_appended.connect(self.txt_logs.appendPlainText)
        worker.progress_changed.connect(self._on_progress)
        worker.finished_result.connect(self._on_finished)
        self._worker = worker
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        pct = int((done / max(1, total)) * 100)
        self.progress.setValue(max(0, min(100, pct)))

    def _on_finished(self, result: object) -> None:
        if self._worker is not None:
            self._worker.wait(3000)
            self._worker.deleteLater()
            self._worker = None
        assert isinstance(result, ProvisionedKeyResult)
        self.last_result = result
        self.btn_start.setEnabled(True)
        self.btn_cancel.setText("Đóng")

        if result.ok and result.added_keys:
            self.progress.setValue(100)
            self.lbl_status.setStyleSheet("font-weight: 600; color: #137333;")
            self.lbl_status.setText(
                f"✓ Đã tạo & lưu thành công {len(result.added_keys)} API Key mới vào cấu hình!"
            )
            self.keys_provisioned.emit(list(result.added_keys))
        elif result.manual_intervention_needed:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #B06000;")
            if result.browser_kept_open:
                self.lbl_status.setText(
                    "Trình duyệt đã được GIỮ MỞ — hãy bấm 'Google Cloud Console' để tạo Project mới hoặc chọn Project sẵn có rồi tạo API Key."
                )
            else:
                err_tail = result.errors[-1] if result.errors else "Cần tạo Project trên Google Cloud Console."
                self.lbl_status.setText(f"Cần thao tác thủ công: {err_tail}")
        elif result.used_fallback:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #B06000;")
            self.lbl_status.setText(
                "Chưa có trình duyệt tự động Playwright — xem hướng dẫn dự phòng bên dưới."
            )
            self.txt_logs.appendPlainText("\n--- HƯỚNG DẪN DỰ PHÒNG ---\n" + result.fallback_instructions)
        else:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #C5221F;")
            err_tail = result.errors[-1] if result.errors else "Chưa thu thập được API Key mới."
            self.lbl_status.setText(f"Không hoàn tất: {err_tail}")

    def _on_cancel_or_close(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_cancel()
            self.lbl_status.setText("Đang dừng phiên trình duyệt...")
        else:
            self.accept()


class ApiKeyGuideDialog(QDialog):
    """Multi-Key onboarding & guide dialog for creating 3-5 free Gemini API keys in separate Projects."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        show_go_to_settings: bool = False,
    ) -> None:
        super().__init__(parent)
        self.go_to_settings_requested = False
        self.setWindowTitle(
            "Hướng dẫn tạo 3–5 Gemini API Key miễn phí (Nhân 3–5× hạn mức)"
        )
        self.setMinimumWidth(580)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        lbl_head = QLabel(
            "Hướng dẫn tạo 3–5 Gemini API Key miễn phí tại Google AI Studio"
        )
        lbl_head.setStyleSheet("font-size: 11.5pt; font-weight: 700; color: #1B3A5C;")
        layout.addWidget(lbl_head)

        lbl_steps = QLabel(
            f"<b>Bước 1:</b> Mở <a href='{API_KEY_STUDIO_URL}'>{API_KEY_STUDIO_URL}</a> "
            "và đăng nhập bằng tài khoản Google / Gmail cá nhân.<br>"
            "<b>Bước 2:</b> Bấm <b>Create API key</b> → chọn <b>Create API key in new project</b> "
            "(tạo API Key trong <b>Project mới</b>).<br>"
            "<b>Bước 3 (Mẹo nhân 3–5× hạn mức miễn phí):</b> Hạn mức Free Tier được tính "
            "<b>riêng theo từng Google Cloud Project</b>. Lặp lại thao tác tạo ở <b>3–5 Project khác nhau</b> "
            "để có 3–5 API Key (<code>AIzaSy...</code>) — hoặc dùng nút <b>Tự động tạo nhiều API Key</b> ngay trong tab CÀI ĐẶT.<br>"
            "<b>Bước 4:</b> Dán toàn bộ các key vào ô <b>Gemini API Key(s)</b> "
            "(<b>mỗi dòng 1 key</b>) trong tab <b>CÀI ĐẶT</b> → bấm <b>Kiểm tra kết nối API</b> → "
            "bấm <b>Lưu cài đặt</b>.<br><br>"
            "<b>Tối ưu AI Hybrid v1.1.0:</b> Tự động điều phối model theo tính chất công việc "
            "(<code>gemini-3.8-flash</code> cho quét nhanh, <code>gemini-4-hydrogen / gemini-4-neon</code> cho tổng hợp ý chính &amp; chuỗi liên kết), "
            "xoay vòng Round-Robin song song tới <b>8 luồng AI</b>. Khi chưa nhập key, ứng dụng vẫn chạy "
            "<b>100% Offline</b> an toàn bằng Windows OCR / Tesseract 5.<br><br>"
            "<b>Lưu ý bảo mật:</b> Không chia sẻ API Key công khai; key chỉ lưu cục bộ trên máy của bạn."
        )
        lbl_steps.setWordWrap(True)
        lbl_steps.setTextFormat(Qt.TextFormat.RichText)
        lbl_steps.setOpenExternalLinks(True)
        lbl_steps.setStyleSheet("color: #1E293B; line-height: 1.4;")
        layout.addWidget(lbl_steps)

        btn_row = QHBoxLayout()
        self.btn_open_studio = QPushButton("Mở Google AI Studio")
        self.btn_copy_link = QPushButton("Copy link Google AI Studio")
        if not show_go_to_settings:
            self.btn_copy_link.setProperty("primary", True)
        self.lbl_copied = QLabel("")
        self.lbl_copied.setStyleSheet("color: #137333; font-weight: 600;")
        self.btn_go_to_settings: QPushButton | None = None
        if show_go_to_settings:
            self.btn_go_to_settings = QPushButton("Mở Cài đặt & Dán API Key")
            self.btn_go_to_settings.setProperty("primary", True)
            self.btn_go_to_settings.clicked.connect(self._request_go_to_settings)
        self.btn_close = QPushButton(
            "Để sau (Chạy Offline)" if show_go_to_settings else "Đóng"
        )
        btn_row.addWidget(self.btn_open_studio)
        btn_row.addWidget(self.btn_copy_link)
        btn_row.addWidget(self.lbl_copied, 1)
        if self.btn_go_to_settings is not None:
            btn_row.addWidget(self.btn_go_to_settings)
        btn_row.addWidget(self.btn_close)
        layout.addLayout(btn_row)

        self.btn_open_studio.clicked.connect(self._open_studio_url)
        self.btn_copy_link.clicked.connect(self._copy_studio_url)
        self.btn_close.clicked.connect(self.accept)

    def _open_studio_url(self) -> None:
        QDesktopServices.openUrl(QUrl(API_KEY_STUDIO_URL))

    def _copy_studio_url(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(API_KEY_STUDIO_URL)
        self.lbl_copied.setText("Đã sao chép link!")

    def _request_go_to_settings(self) -> None:
        self.go_to_settings_requested = True
        self.accept()


class MultiKeyOnboardingDialog(ApiKeyGuideDialog):
    """First-run / missing-key onboarding dialog guiding users to set up 3-5 free Gemini API keys."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, show_go_to_settings=True)


class SettingsView(QWidget):
    """System configuration, OCR runtime check, AI Router & Key Wizard, Custom Rules, Backup/Restore & Projects."""

    settings_saved = Signal()
    projects_changed = Signal()
    database_restored = Signal()
    ai_check_finished = Signal(object)
    open_rename_tab_requested = Signal()
    restart_for_update_requested = Signal()

    def __init__(
        self,
        settings_service: SettingsService,
        backup_service: BackupService | None = None,
        is_busy_provider: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self.backup_service = backup_service or BackupService(
            settings_service.db, settings_service.config
        )
        self._is_busy_provider = is_busy_provider
        self._ai_check_slot = UiTaskSlot(self)
        self._discover_slot = UiTaskSlot(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        self.scroll_area = scroll

        container = QWidget()
        container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        container.setMinimumWidth(0)
        scroll.setWidget(container)
        self.content_widget = container
        root = QVBoxLayout(container)
        root.setContentsMargins(16, 14, 16, 16)
        root.setSpacing(12)

        def _configure_form(fl: QFormLayout) -> None:
            fl.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            fl.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
            fl.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        def _make_responsive_combo(cmb: QComboBox, min_chars: int = 16) -> QComboBox:
            cmb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            cmb.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            cmb.setMinimumContentsLength(min_chars)
            cmb.setMinimumWidth(0)
            return cmb

        def _make_wrapped_hint(text: str) -> QLabel:
            hint = QLabel(text)
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #475569; font-size: 8.5pt;")
            return hint

        lbl = QLabel("Cài đặt hệ thống & Dự án")
        lbl.setStyleSheet("font-size: 14pt; font-weight: 700; color: #1B3A5C;")
        lbl.setWordWrap(True)
        root.addWidget(lbl)

        # Group 1: Storage, Safe Data Persistence & Built-in GitHub Updater
        gb_sys = QGroupBox("Lưu trữ dữ liệu an toàn & Cập nhật phần mềm (v1.3.0)")
        fs = QFormLayout(gb_sys)
        _configure_form(fs)
        self.lbl_data_dir = QLabel()
        self.lbl_db_path = QLabel()
        self.lbl_portable = QLabel()
        for w in (self.lbl_data_dir, self.lbl_db_path, self.lbl_portable):
            w.setWordWrap(True)
            w.setMinimumWidth(0)
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        storage_action_col = QVBoxLayout()
        storage_action_col.setSpacing(4)
        self.chk_use_local_appdata = QCheckBox(
            "Lưu dữ liệu tại %LOCALAPPDATA%\\PDF_Document_Manager"
        )
        lbl_storage_hint = _make_wrapped_hint(
            "Tự động di chuyển DB, config.json & playwright_profile — thay thế thư mục app không bao giờ mất dữ liệu."
        )
        storage_btn_row = QHBoxLayout()
        self.btn_migrate_storage = QPushButton("Áp dụng & Di chuyển dữ liệu")
        storage_btn_row.addWidget(self.btn_migrate_storage, 0)
        storage_btn_row.addStretch(1)
        storage_action_col.addWidget(self.chk_use_local_appdata)
        storage_action_col.addWidget(lbl_storage_hint)
        storage_action_col.addLayout(storage_btn_row)

        update_row = QVBoxLayout()
        update_row.setSpacing(4)
        update_btn_row = QHBoxLayout()
        self.btn_check_update = QPushButton("Kiểm tra & Cập nhật phiên bản mới")
        self.btn_check_update.setProperty("primary", True)
        self.btn_check_update.setToolTip(
            "Truy vấn GitHub Releases (cuongqd85/PDF_Document_Manager), tải bản mới & giải nén bỏ qua portable_data/"
        )
        update_btn_row.addWidget(self.btn_check_update, 0)
        update_btn_row.addStretch(1)
        self.lbl_pre_mig_backup = _make_wrapped_hint(
            "Tự động sao lưu CSDL trước mọi migration vào backups/documents_pre_v*.db (giữ 5 bản gần nhất)."
        )
        update_row.addLayout(update_btn_row)
        update_row.addWidget(self.lbl_pre_mig_backup)

        fs.addRow("Thư mục dữ liệu:", self.lbl_data_dir)
        fs.addRow("Tệp cơ sở dữ liệu:", self.lbl_db_path)
        fs.addRow("Chế độ lưu trữ:", self.lbl_portable)
        fs.addRow("Bảo vệ dữ liệu:", storage_action_col)
        fs.addRow("Cập nhật GitHub:", update_row)
        root.addWidget(gb_sys)

        # Group 2: OCR Engine (Windows Native OCR / Tesseract 5)
        gb_ocr = QGroupBox("Cấu hình OCR Offline (Windows OCR / Tesseract 5)")
        fo = QFormLayout(gb_ocr)
        _configure_form(fo)
        self.cmb_ocr_engine = _make_responsive_combo(QComboBox())
        self.cmb_ocr_engine.addItem("Tự động: Ưu tiên Windows OCR", "auto")
        self.cmb_ocr_engine.addItem("Windows OCR", "winrt")
        self.cmb_ocr_engine.addItem("Tesseract 5", "tesseract")
        self.cmb_ocr_engine.setToolTip(
            "Chế độ Tự động ưu tiên Windows OCR (nhanh trong bộ nhớ); "
            "nếu Windows chưa cài gói tiếng Việt hoặc gặp lỗi sẽ tự động fallback sang Tesseract 5."
        )
        self.txt_tess_cmd = QLineEdit()
        self.txt_tess_cmd.setMinimumWidth(0)
        self.txt_tess_cmd.setPlaceholderText("Để trống để tự dò Tesseract trên Windows")
        self.txt_tessdata = QLineEdit()
        self.txt_tessdata.setMinimumWidth(0)
        self.txt_tessdata.setPlaceholderText("Để trống dùng tessdata mặc định")
        self.cmb_ocr_lang = _make_responsive_combo(QComboBox(), 10)
        self.cmb_ocr_lang.setEditable(True)
        self.cmb_ocr_lang.addItems(["vie+eng", "vie", "eng"])
        self.spin_ocr_workers = QSpinBox()
        self.spin_ocr_workers.setRange(1, 8)
        self.spin_ocr_dpi = QSpinBox()
        self.spin_ocr_dpi.setRange(150, 450)
        self.spin_ocr_dpi.setSingleStep(50)
        self.chk_red_stamp = QCheckBox("Bật lọc dấu đỏ trước OCR (OpenCV HSV)")
        self.chk_smart_early_stop = QCheckBox(
            "Quét thông minh: Trang đầu + Trang cuối (PDF >= 4 trang)"
        )

        check_row = QHBoxLayout()
        self.btn_check_tess = QPushButton("Kiểm tra OCR")
        self.lbl_tess_status = QLabel("Chưa kiểm tra.")
        self.lbl_tess_status.setWordWrap(True)
        self.lbl_tess_status.setMinimumWidth(0)
        self.lbl_tess_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        check_row.addWidget(self.btn_check_tess)
        check_row.addWidget(self.lbl_tess_status, 1)

        fo.addRow("Engine OCR:", self.cmb_ocr_engine)
        fo.addRow("Đường dẫn tesseract.exe:", self.txt_tess_cmd)
        fo.addRow("Thư mục tessdata:", self.txt_tessdata)
        fo.addRow("Ngôn ngữ OCR:", self.cmb_ocr_lang)
        fo.addRow("Số luồng OCR:", self.spin_ocr_workers)
        fo.addRow("DPI mặc định:", self.spin_ocr_dpi)
        fo.addRow(self.chk_red_stamp)
        fo.addRow(self.chk_smart_early_stop)
        fo.addRow("Chẩn đoán:", check_row)
        root.addWidget(gb_ocr)

        # Group 2B: Gemini Vision API (Task-Aware Dynamic Router + Offline Deferred Queue + Multi-Key Wizard)
        gb_ai = QGroupBox(
            "Cấu hình AI (Gemini Dynamic Router v1.3.0 — Hàng đợi Chờ AI khi mất mạng)"
        )
        fa = QFormLayout(gb_ai)
        _configure_form(fa)
        self.chk_ai_enabled = QCheckBox("Bật trích xuất AI thông minh khi có mạng (ưu tiên AI)")
        self.chk_ai_first_bypass = QCheckBox(
            "AI-First Bypass: Bỏ qua Tesseract cho PDF scan (140 DPI JPEG)"
        )

        # v1.3.0 Offline handling policy selector
        self.cmb_offline_policy = _make_responsive_combo(QComboBox())
        self.cmb_offline_policy.addItem(
            OFFLINE_POLICY_LABELS_VI[OFFLINE_POLICY_DEFER_AI],
            OFFLINE_POLICY_DEFER_AI,
        )
        self.cmb_offline_policy.addItem(
            OFFLINE_POLICY_LABELS_VI[OFFLINE_POLICY_IMMEDIATE_OCR],
            OFFLINE_POLICY_IMMEDIATE_OCR,
        )
        self.cmb_offline_policy.setToolTip(
            "Tùy chọn 1 (Khuyên dùng): Khi mất mạng / lỗi API, lập chỉ mục nhẹ vào SQLite (PENDING_AI), "
            "HOÃN đổi tên & xếp thư mục cho đến khi có mạng trở lại để đảm bảo độ chính xác AI tuyệt đối.\n"
            "Tùy chọn 2: Chạy ngay bằng Offline OCR dự phòng (WinRT / Tesseract)."
        )

        # Task-Aware Model Routing selector
        self.cmb_ai_routing_mode = _make_responsive_combo(QComboBox())
        self.cmb_ai_routing_mode.addItem(AUTO_MODEL_ROUTING_LABEL, AUTO_MODEL_ROUTING_MODE)
        self.cmb_ai_routing_mode.addItem(MANUAL_MODEL_ROUTING_LABEL, MANUAL_MODEL_ROUTING_MODE)
        self.cmb_ai_routing_mode.setToolTip(
            "Chế độ Tự động chọn gemini-3.8-flash / gemini-3.5-flash-lite cho quét nhanh & phân loại, "
            "và chọn gemini-4-hydrogen / gemini-4-neon (dự phòng gemini-3.8-flash) cho Tổng hợp ý chính & Chuỗi liên kết."
        )

        model_row = QHBoxLayout()
        self.cmb_ai_model = _make_responsive_combo(QComboBox())
        self.cmb_ai_model.setEditable(True)
        self.cmb_ai_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_ai_model.addItems(list(CUSTOM_SELECTABLE_GEMINI_MODELS))
        if self.cmb_ai_model.lineEdit() is not None:
            self.cmb_ai_model.lineEdit().setPlaceholderText(
                "Chọn hoặc tự gõ model (VD: gemini-2.5-flash-lite, flash-lite, gemini-3-flash-preview)"
            )
        self.btn_discover_models = QPushButton("Cập nhật Model (Live)")
        self.btn_discover_models.setToolTip(
            "Truy vấn danh sách model Gemini đang hoạt động trực tiếp qua API."
        )
        model_row.addWidget(self.cmb_ai_model, 1)
        model_row.addWidget(self.btn_discover_models)

        self.spin_ai_delay = QDoubleSpinBox()
        self.spin_ai_delay.setRange(0.0, 15.0)
        self.spin_ai_delay.setSingleStep(0.5)
        self.spin_ai_delay.setDecimals(1)
        self.spin_ai_delay.setSuffix(" giây")
        self.spin_ai_delay.setToolTip(
            "Giãn cách giữa các lượt gọi Gemini Vision (mặc định 2.0 giây để tránh HTTP 429 Free Tier)."
        )
        self.txt_ai_keys = QPlainTextEdit()
        self.txt_ai_keys.setMinimumWidth(0)
        self.txt_ai_keys.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.txt_ai_keys.setPlaceholderText(
            "Nhập 1 hoặc nhiều API Key (AIzaSy... hoặc Vertex Express AQ....), mỗi dòng 1 key.\n"
            "Hệ thống tự động xoay vòng key nếu gặp giới hạn tốc độ (HTTP 429)."
        )
        self.txt_ai_keys.setFixedHeight(78)

        # Stack action buttons cleanly underneath txt_ai_keys in responsive rows so right edge NEVER clips
        key_btn_row1 = QHBoxLayout()
        key_btn_row1.setSpacing(8)
        self.btn_auto_provision_keys = QPushButton(
            "⚡ Tự động tạo nhiều API Key (Đa Project)"
        )
        self.btn_auto_provision_keys.setProperty("primary", True)
        self.btn_auto_provision_keys.setToolTip(
            "Mở trình hướng dẫn Playwright tự động tạo 1–20 API Key trong từng Google Cloud Project riêng, "
            "hỗ trợ xoay tua nhiều tài khoản Google và giữ mở trình duyệt khi cần tạo Project thủ công."
        )
        key_btn_row1.addWidget(self.btn_auto_provision_keys, 0)
        key_btn_row1.addStretch(1)

        key_btn_row2 = QHBoxLayout()
        key_btn_row2.setSpacing(8)
        self.btn_api_key_guide = QPushButton("Hướng dẫn lấy API Key (Miễn phí)")
        self.btn_api_key_guide.setToolTip(
            "Xem hướng dẫn 3 bước lấy Gemini API Key miễn phí tại Google AI Studio và mẹo xoay vòng 3-5 key."
        )
        key_btn_row2.addWidget(self.btn_api_key_guide, 0)
        key_btn_row2.addStretch(1)

        ai_keys_col = QVBoxLayout()
        ai_keys_col.setSpacing(6)
        ai_keys_col.addWidget(self.txt_ai_keys)
        ai_keys_col.addLayout(key_btn_row1)
        ai_keys_col.addLayout(key_btn_row2)

        ai_check_row = QHBoxLayout()
        self.btn_check_ai = QPushButton("Kiểm tra kết nối API")
        self.lbl_ai_status = QLabel("Chưa kiểm tra.")
        self.lbl_ai_status.setWordWrap(True)
        self.lbl_ai_status.setMinimumWidth(0)
        self.lbl_ai_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ai_check_row.addWidget(self.btn_check_ai)
        ai_check_row.addWidget(self.lbl_ai_status, 1)

        fa.addRow(self.chk_ai_enabled)
        fa.addRow(self.chk_ai_first_bypass)
        fa.addRow("Khi mất mạng / lỗi:", self.cmb_offline_policy)
        fa.addRow("Chế độ chọn Model:", self.cmb_ai_routing_mode)
        fa.addRow("Model Gemini:", model_row)
        fa.addRow("Giãn cách API:", self.spin_ai_delay)
        fa.addRow("Gemini API Key(s):", ai_keys_col)
        fa.addRow("Kiểm tra AI:", ai_check_row)
        root.addWidget(gb_ai)

        # Group 3: Logging, Scan & UI Font
        gb_ui = QGroupBox("Giao diện, Nhật ký & Quét thư mục")
        fu = QFormLayout(gb_ui)
        _configure_form(fu)
        self.cmb_log_level = _make_responsive_combo(QComboBox(), 8)
        self.cmb_log_level.addItems(["INFO", "DEBUG", "WARNING", "ERROR"])
        self.spin_font_size = QSpinBox()
        self.spin_font_size.setRange(8, 14)
        self.chk_skip_online_only = QCheckBox(
            "Bỏ qua file Google Drive ONLINE_ONLY (không tải hàng loạt)"
        )
        fu.addRow("Mức log:", self.cmb_log_level)
        fu.addRow("Cỡ chữ giao diện (pt):", self.spin_font_size)
        fu.addRow(self.chk_skip_online_only)
        root.addWidget(gb_ui)

        # Group 3B: Watchdog + 30s Polling Folder Automation & System Tray
        gb_auto = QGroupBox("Tự động Giám sát Thư mục (Watchdog + Quét nền 30s) & Khay hệ thống")
        fw = QFormLayout(gb_auto)
        _configure_form(fw)
        self.chk_watch_enabled = QCheckBox(
            "Bật giám sát thư mục nền (Watchdog + quét 30s)"
        )
        self.chk_watch_enabled.setToolTip(
            "Theo dõi thư mục Local, Google Drive Stream và ổ đĩa ánh xạ subst mỗi 30 giây."
        )
        inbox_row = QHBoxLayout()
        self.txt_inbox_dir = QLineEdit()
        self.txt_inbox_dir.setMinimumWidth(0)
        self.txt_inbox_dir.setPlaceholderText("Thư mục Hộp thư đến (VD: D:\\Kho_DuAn_Mau\\Inbox)")
        self.btn_browse_inbox = QPushButton("Chọn...")
        inbox_row.addWidget(self.txt_inbox_dir, 1)
        inbox_row.addWidget(self.btn_browse_inbox)

        self.txt_project_dirs = QPlainTextEdit()
        self.txt_project_dirs.setMinimumWidth(0)
        self.txt_project_dirs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.txt_project_dirs.setPlaceholderText(
            "Mỗi dòng 1 đường dẫn thư mục dự án (Local / Google Drive / subst) cần giám sát..."
        )
        self.txt_project_dirs.setFixedHeight(64)

        rename_note_row = QVBoxLayout()
        rename_note_row.setSpacing(4)
        lbl_rename_moved = QLabel(
            "💡 Cấu hình đổi tên file, tùy chỉnh thành phần tên & lưu trữ đã được chuyển sang tab riêng "
            "<b>Đổi tên &amp; Lưu trữ</b>."
        )
        lbl_rename_moved.setWordWrap(True)
        lbl_rename_moved.setStyleSheet("color: #0F4C75;")
        rename_btn_row = QHBoxLayout()
        self.btn_open_rename_tab = QPushButton("Mở tab Đổi tên & Lưu trữ")
        rename_btn_row.addWidget(self.btn_open_rename_tab, 0)
        rename_btn_row.addStretch(1)
        rename_note_row.addWidget(lbl_rename_moved)
        rename_note_row.addLayout(rename_btn_row)

        self.chk_minimize_to_tray = QCheckBox(
            "Thu nhỏ xuống khay hệ thống (System Tray) khi đóng cửa sổ"
        )
        self.chk_tray_notify = QCheckBox(
            "Hiện thông báo góc màn hình khi có văn bản mới / hết quota"
        )
        self.chk_tray_sound = QCheckBox(
            "Phát âm báo nhẹ khi hoàn tất quét / xử lý văn bản mới"
        )
        fw.addRow(self.chk_watch_enabled)
        fw.addRow("Hộp thư đến (Downloads):", inbox_row)
        fw.addRow("Thư mục dự án giám sát:", self.txt_project_dirs)
        fw.addRow("Đổi tên & Lưu trữ:", rename_note_row)
        fw.addRow(self.chk_minimize_to_tray)
        fw.addRow(self.chk_tray_notify)
        fw.addRow(self.chk_tray_sound)

        # v1.3.0 Smart Project Folder Architecture & Auto-Filing quick controls (compact responsive rows)
        smart_col = QVBoxLayout()
        smart_col.setSpacing(6)
        self.chk_smart_auto_filing = QCheckBox("Tự động đổi tên & xếp thư mục khi có file mới")
        smart_row1 = QHBoxLayout()
        self.lbl_smart_threshold = QLabel("Ngưỡng tin cậy: 0.80")
        self.slider_smart_confidence = QSlider(Qt.Orientation.Horizontal)
        self.slider_smart_confidence.setRange(50, 100)
        self.slider_smart_confidence.setSingleStep(5)
        self.slider_smart_confidence.setFixedWidth(120)
        smart_row1.addWidget(self.lbl_smart_threshold)
        smart_row1.addWidget(self.slider_smart_confidence)
        smart_row1.addStretch(1)

        smart_row2 = QHBoxLayout()
        self.btn_open_project_tree_wizard = QPushButton(
            "🗂️ Khởi tạo Hệ thống Thư mục Dự án Chuẩn..."
        )
        self.btn_open_project_tree_wizard.setProperty("primary", True)
        smart_row2.addWidget(self.btn_open_project_tree_wizard, 0)
        smart_row2.addStretch(1)
        smart_col.addWidget(self.chk_smart_auto_filing)
        smart_col.addLayout(smart_row1)
        smart_col.addLayout(smart_row2)
        fw.addRow("Cây Thư mục & Phân loại:", smart_col)
        root.addWidget(gb_auto)

        # Group 3C: Custom Engineering Document Classification Rules (2 compact responsive rows)
        gb_rules = QGroupBox("Quy tắc phân loại hồ sơ kỹ thuật tùy chỉnh (Custom Rules)")
        vr = QVBoxLayout(gb_rules)
        rule_row1 = QHBoxLayout()
        self.txt_rule_code = QLineEdit()
        self.txt_rule_code.setPlaceholderText("Mã (VD: HSNL)")
        self.txt_rule_code.setFixedWidth(95)
        self.txt_rule_name = QLineEdit()
        self.txt_rule_name.setMinimumWidth(0)
        self.txt_rule_name.setPlaceholderText("Tên loại hồ sơ (VD: Hồ sơ năng lực)")
        self.cmb_rule_group = _make_responsive_combo(QComboBox(), 14)
        self.cmb_rule_group.addItems(DOSSIER_GROUPS_VI)
        rule_row1.addWidget(self.txt_rule_code)
        rule_row1.addWidget(self.txt_rule_name, 1)
        rule_row1.addWidget(self.cmb_rule_group, 1)
        vr.addLayout(rule_row1)

        rule_row2 = QHBoxLayout()
        self.txt_rule_keywords = QLineEdit()
        self.txt_rule_keywords.setMinimumWidth(0)
        self.txt_rule_keywords.setPlaceholderText("Từ khóa cách nhau dấu phẩy (VD: năng lực nhà thầu, kinh nghiệm)")
        self.btn_add_rule = QPushButton("+ Thêm quy tắc")
        self.btn_del_rule = QPushButton("Xóa quy tắc")
        rule_row2.addWidget(self.txt_rule_keywords, 1)
        rule_row2.addWidget(self.btn_add_rule)
        rule_row2.addWidget(self.btn_del_rule)
        vr.addLayout(rule_row2)

        self.list_custom_rules = QListWidget()
        self.list_custom_rules.setMaximumHeight(95)
        vr.addWidget(self.list_custom_rules)
        root.addWidget(gb_rules)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.btn_save_cfg = QPushButton("Lưu cài đặt")
        self.btn_save_cfg.setProperty("primary", True)
        save_row.addWidget(self.btn_save_cfg)
        root.addLayout(save_row)

        # Group 4: Projects & Aliases management
        gb_proj = QGroupBox("Danh mục Dự án & Từ khóa nhận diện (Aliases)")
        vp = QVBoxLayout(gb_proj)
        add_proj_row = QHBoxLayout()
        self.txt_proj_code = QLineEdit()
        self.txt_proj_code.setPlaceholderText("Mã dự án (VD: DA-CAU-SH)")
        self.txt_proj_code.setFixedWidth(145)
        self.txt_proj_name = QLineEdit()
        self.txt_proj_name.setMinimumWidth(0)
        self.txt_proj_name.setPlaceholderText("Tên dự án đầy đủ...")
        self.btn_add_proj = QPushButton("+ Thêm / Cập nhật")
        self.btn_del_proj = QPushButton("Xóa dự án")
        add_proj_row.addWidget(self.txt_proj_code)
        add_proj_row.addWidget(self.txt_proj_name, 1)
        add_proj_row.addWidget(self.btn_add_proj)
        add_proj_row.addWidget(self.btn_del_proj)
        vp.addLayout(add_proj_row)

        self.list_projects = QListWidget()
        self.list_projects.setMinimumHeight(110)
        vp.addWidget(self.list_projects)

        alias_row = QHBoxLayout()
        self.txt_alias = QLineEdit()
        self.txt_alias.setMinimumWidth(0)
        self.txt_alias.setPlaceholderText("Từ khóa / bí danh nhận diện cho dự án đang chọn...")
        self.btn_add_alias = QPushButton("+ Thêm từ khóa")
        alias_row.addWidget(self.txt_alias, 1)
        alias_row.addWidget(self.btn_add_alias)
        vp.addLayout(alias_row)

        self.lbl_aliases = QLabel("Từ khóa của dự án: —")
        self.lbl_aliases.setWordWrap(True)
        self.lbl_aliases.setMinimumWidth(0)
        self.lbl_aliases.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        vp.addWidget(self.lbl_aliases)
        root.addWidget(gb_proj)

        # Group 5: Backup & Restore (WAL-safe)
        gb_bkp = QGroupBox("Sao lưu && Khôi phục dữ liệu (Backup / Restore)")
        vb = QVBoxLayout(gb_bkp)
        lbl_bkp_note = QLabel(
            "• Dữ liệu được sao lưu: Cơ sở dữ liệu SQLite (metadata văn bản, OCR cache, "
            "chỉnh sửa người dùng, khóa trường, AuditLog, chuỗi liên kết, danh mục dự án, thư mục quét) và tệp config.json.\n"
            "• Không bao gồm: Các file PDF gốc trên ổ đĩa (chương trình luôn chỉ đọc PDF gốc).\n"
            "• Khi khôi phục, phần mềm kiểm tra toàn vẹn tệp ZIP trước và tự động tạo 1 bản sao lưu an toàn "
            "của dữ liệu hiện tại trước khi ghi đè."
        )
        lbl_bkp_note.setWordWrap(True)
        lbl_bkp_note.setMinimumWidth(0)
        lbl_bkp_note.setStyleSheet("color: #334155;")
        vb.addWidget(lbl_bkp_note)

        self.lbl_last_backup = QLabel("Bản sao lưu gần nhất: Chưa có.")
        self.lbl_last_backup.setWordWrap(True)
        self.lbl_last_backup.setMinimumWidth(0)
        self.lbl_last_backup.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.lbl_last_backup.setStyleSheet("font-weight: 600; color: #1B3A5C;")
        vb.addWidget(self.lbl_last_backup)

        bkp_row = QHBoxLayout()
        self.btn_create_backup = QPushButton("Sao lưu (Backup)...")
        self.btn_create_backup.setProperty("primary", True)
        self.btn_verify_backup = QPushButton("Kiểm tra sao lưu...")
        self.btn_restore_backup = QPushButton("Khôi phục (Restore)...")
        bkp_row.addWidget(self.btn_create_backup)
        bkp_row.addWidget(self.btn_verify_backup)
        bkp_row.addWidget(self.btn_restore_backup)
        bkp_row.addStretch(1)
        vb.addLayout(bkp_row)
        root.addWidget(gb_bkp)

        # Group 6: Author Copyright & Optional Donate QR (260x260 + Copy STK)
        gb_about = QGroupBox("Giới thiệu, Bản quyền & Ủng hộ tác giả")
        va = QVBoxLayout(gb_about)
        self.about_donate_widget: AboutDonateWidget
        self.about_donate_widget, self.lbl_donate_qr = create_about_donate_widget(gb_about)
        self.btn_copy_stk = self.about_donate_widget.btn_copy_stk
        va.addWidget(self.about_donate_widget)
        root.addWidget(gb_about)

        # Signals
        self.btn_migrate_storage.clicked.connect(self._on_migrate_storage_clicked)
        self.btn_check_update.clicked.connect(self._open_update_dialog)
        self.about_donate_widget.restart_for_update_requested.connect(
            self.restart_for_update_requested.emit
        )
        self.btn_check_tess.clicked.connect(self._check_tesseract)
        self.btn_auto_provision_keys.clicked.connect(self._open_auto_key_wizard)
        self.btn_api_key_guide.clicked.connect(self._show_api_key_guide)
        self.btn_check_ai.clicked.connect(self._check_gemini_api)
        self.btn_discover_models.clicked.connect(self._discover_live_models)
        self.cmb_ai_routing_mode.currentIndexChanged.connect(self._sync_model_routing_ui)
        self.btn_browse_inbox.clicked.connect(self._browse_inbox_dir)
        self.btn_open_rename_tab.clicked.connect(self.open_rename_tab_requested.emit)
        self.slider_smart_confidence.valueChanged.connect(
            lambda val: self.lbl_smart_threshold.setText(f"Ngưỡng tin cậy: {val / 100.0:.2f}")
        )
        self.btn_open_project_tree_wizard.clicked.connect(self._open_project_tree_wizard)
        self.btn_add_rule.clicked.connect(self._add_custom_rule)
        self.btn_del_rule.clicked.connect(self._delete_custom_rule)
        self.btn_save_cfg.clicked.connect(self._save_settings)
        self.btn_add_proj.clicked.connect(self._add_project)
        self.btn_del_proj.clicked.connect(self._delete_project)
        self.btn_add_alias.clicked.connect(self._add_alias)
        self.list_projects.currentItemChanged.connect(self._on_project_selected)
        self.btn_create_backup.clicked.connect(self._create_backup)
        self.btn_verify_backup.clicked.connect(self._verify_backup)
        self.btn_restore_backup.clicked.connect(self._restore_backup)

        self.reload()

    def reload(self) -> None:
        cfg = self.settings_service.get_config()
        self.lbl_data_dir.setText(str(cfg.paths.base_dir))
        self.lbl_db_path.setText(str(cfg.paths.db_path))
        self.lbl_portable.setText("Bật (Portable)" if cfg.portable_mode else "Tắt (LocalAppData)")
        local_dir = resolve_local_appdata_data_dir()
        using_local_appdata = (
            read_storage_preference_mode() == "localappdata"
            or cfg.paths.base_dir.resolve() == local_dir
        )
        self.chk_use_local_appdata.blockSignals(True)
        self.chk_use_local_appdata.setChecked(using_local_appdata)
        self.chk_use_local_appdata.blockSignals(False)

        idx_eng = self.cmb_ocr_engine.findData((cfg.ocr.engine or "auto").strip().lower())
        self.cmb_ocr_engine.setCurrentIndex(max(0, idx_eng))
        self.txt_tess_cmd.setText(cfg.ocr.tesseract_cmd or "")
        self.txt_tessdata.setText(cfg.ocr.tessdata_dir or "")
        self.cmb_ocr_lang.setCurrentText(cfg.ocr.language)
        self.spin_ocr_workers.setValue(cfg.ocr.max_workers)
        self.spin_ocr_dpi.setValue(cfg.ocr.default_dpi)
        self.chk_red_stamp.setChecked(cfg.ocr.enable_red_stamp_suppression)
        self.chk_smart_early_stop.setChecked(cfg.ocr.smart_early_stop_ocr)

        self.chk_ai_enabled.setChecked(cfg.ai.enabled)
        self.chk_ai_first_bypass.setChecked(bool(getattr(cfg.ai, "ai_first_bypass", True)))
        idx_off = self.cmb_offline_policy.findData(
            getattr(cfg.ai, "offline_policy", OFFLINE_POLICY_DEFER_AI)
        )
        self.cmb_offline_policy.setCurrentIndex(max(0, idx_off))
        idx_rm = self.cmb_ai_routing_mode.findData(
            getattr(cfg.ai, "model_routing_mode", AUTO_MODEL_ROUTING_MODE)
        )
        self.cmb_ai_routing_mode.setCurrentIndex(max(0, idx_rm))
        self.cmb_ai_model.setCurrentText(cfg.ai.model or DEFAULT_GEMINI_MODEL)
        self._sync_model_routing_ui()
        self.spin_ai_delay.setValue(float(getattr(cfg.ai, "request_delay_seconds", 2.0)))
        self.txt_ai_keys.setPlainText("\n".join(cfg.ai.api_keys))

        self.chk_watch_enabled.setChecked(cfg.automation.watch_enabled)
        self.txt_inbox_dir.setText(cfg.automation.inbox_dir or "")
        self.txt_project_dirs.setPlainText("\n".join(cfg.automation.project_dirs))
        self.chk_minimize_to_tray.setChecked(cfg.tray.minimize_to_tray)
        self.chk_tray_notify.setChecked(cfg.tray.show_notifications)
        self.chk_tray_sound.setChecked(cfg.tray.sound_enabled)
        self.chk_smart_auto_filing.setChecked(bool(cfg.smart_filing.auto_filing_enabled))
        thr_pct = int(
            round(
                float(
                    cfg.smart_filing.confidence_threshold
                    or DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD
                )
                * 100
            )
        )
        self.slider_smart_confidence.setValue(max(50, min(100, thr_pct)))
        self.lbl_smart_threshold.setText(f"Ngưỡng tin cậy: {self.slider_smart_confidence.value() / 100.0:.2f}")

        idx_lvl = self.cmb_log_level.findText(cfg.logging.level)
        self.cmb_log_level.setCurrentIndex(max(0, idx_lvl))
        font_pt = int(self.settings_service.get_ui_setting("font_size_pt", 10) or 10)
        self.spin_font_size.setValue(font_pt)
        self.chk_skip_online_only.setChecked(cfg.watcher.skip_online_only_files)

        self._reload_custom_rules()
        self._reload_projects()
        self._reload_backup_info()

    def _open_project_tree_wizard(self) -> None:
        organizer = ProjectOrganizerService(self.settings_service.db)
        dlg = ProjectTreeWizardDialog(organizer, parent=self)
        dlg.project_saved.connect(lambda _pid: self._reload_projects())
        dlg.project_saved.connect(lambda _pid: self.projects_changed.emit())
        dlg.exec()

    def _open_update_dialog(self) -> None:
        dlg = AppUpdateDialog(updater=GitHubUpdater(), parent=self)
        dlg.restart_requested.connect(self.restart_for_update_requested.emit)
        dlg.exec()

    def _on_migrate_storage_clicked(self) -> None:
        if self._is_busy_provider is not None and self._is_busy_provider():
            QMessageBox.warning(
                self,
                "Đang có tác vụ nền",
                "Vui lòng đợi hoặc hủy tác vụ quét/OCR đang chạy trước khi di chuyển thư mục dữ liệu.",
            )
            return
        to_local = self.chk_use_local_appdata.isChecked()
        target_label = (
            str(resolve_local_appdata_data_dir())
            if to_local
            else str((detect_project_root() / "portable_data").resolve())
        )
        reply = QMessageBox.question(
            self,
            "Xác nhận di chuyển dữ liệu người dùng",
            f"Sao chép an toàn CSDL SQLite, config.json (API Key) và playwright_profile sang:\n"
            f"{target_label}\n\n"
            "Dữ liệu gốc vẫn được giữ làm dự phòng. Tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        res = migrate_user_data_storage(
            self.settings_service.get_config(),
            to_local_appdata=to_local,
            db=self.settings_service.db,
            app_root=detect_project_root(),
        )
        if res.ok:
            QMessageBox.information(self, "Di chuyển dữ liệu thành công", res.message)
        else:
            QMessageBox.critical(self, "Lỗi di chuyển dữ liệu", res.message)

    def _sync_model_routing_ui(self) -> None:
        # Keep model combobox enabled & editable so users can always select/type custom models (e.g. Vertex AQ....)
        self.cmb_ai_model.setEnabled(True)
        self.cmb_ai_model.setEditable(True)

    def _open_auto_key_wizard(self) -> None:
        dlg = AutoKeyProvisionWizardDialog(self.settings_service, parent=self)
        dlg.keys_provisioned.connect(self._on_wizard_keys_provisioned)
        dlg.exec()

    def _on_wizard_keys_provisioned(self, new_keys: list[str]) -> None:
        cfg = self.settings_service.get_config()
        merged = parse_api_keys(
            [*cfg.ai.api_keys, *parse_api_keys(self.txt_ai_keys.toPlainText()), *new_keys]
        )
        cfg.ai.api_keys = merged
        self.settings_service.save_config()
        self.txt_ai_keys.setPlainText("\n".join(merged))
        self.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
        self.lbl_ai_status.setText(
            f"Đã tự động nạp & xác thực {len(new_keys)} API Key mới (Tổng cộng: {len(merged)} key)."
        )
        self.settings_saved.emit()

    def _discover_live_models(self) -> None:
        keys = parse_api_keys(self.txt_ai_keys.toPlainText())
        self.btn_discover_models.setEnabled(False)
        self.btn_discover_models.setText("Đang dò...")

        def _work() -> list[str]:
            return self.settings_service.discover_gemini_models(api_keys=keys)

        def _on_done(models: list[str]) -> None:
            self.btn_discover_models.setEnabled(True)
            self.btn_discover_models.setText("Cập nhật Model (Live)")
            cur = self.cmb_ai_model.currentText().strip()
            merged = list(
                dict.fromkeys(
                    [*(models or list(SUPPORTED_GEMINI_MODELS)), *CUSTOM_SELECTABLE_GEMINI_MODELS]
                )
            )
            self.cmb_ai_model.clear()
            self.cmb_ai_model.addItems(merged)
            if cur:
                self.cmb_ai_model.setCurrentText(cur)
            self.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
            self.lbl_ai_status.setText(
                f"Đã cập nhật {len(models)} model Gemini đang hoạt động: {', '.join(models[:4])}"
            )

        def _on_err(err_msg: str) -> None:
            self.btn_discover_models.setEnabled(True)
            self.btn_discover_models.setText("Cập nhật Model (Live)")
            self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_ai_status.setText(f"Không thể dò model live: {err_msg}")

        self._discover_slot.submit(_work, _on_done, _on_err)

    def _reload_custom_rules(self) -> None:
        self.list_custom_rules.clear()
        rules = self.settings_service.get_config().custom_classification_rules
        for idx, r in enumerate(rules):
            kws = ", ".join(r.get("keywords") or [])
            item = QListWidgetItem(
                f"[{r.get('code', '')}] {r.get('name', '')} → {r.get('dossier_group', 'Khác')} | Từ khóa: {kws}"
            )
            item.setData(Qt.ItemDataRole.UserRole, idx)
            self.list_custom_rules.addItem(item)

    def _add_custom_rule(self) -> None:
        code = self.txt_rule_code.text().strip().upper()
        name = self.txt_rule_name.text().strip()
        kws = [k.strip() for k in self.txt_rule_keywords.text().split(",") if k.strip()]
        grp = self.cmb_rule_group.currentText().strip() or "Khác"
        if not name or not kws:
            QMessageBox.warning(
                self, "Thiếu thông tin", "Vui lòng nhập Tên loại hồ sơ và ít nhất 1 từ khóa nhận diện."
            )
            return
        cfg = self.settings_service.get_config()
        cfg.custom_classification_rules.append(
            {
                "code": code or name[:6].upper(),
                "name": name,
                "keywords": kws,
                "filename_patterns": [code] if code else [],
                "dossier_group": grp,
                "priority": 20,
            }
        )
        self.settings_service.save_config()
        self.txt_rule_code.clear()
        self.txt_rule_name.clear()
        self.txt_rule_keywords.clear()
        self._reload_custom_rules()

    def _delete_custom_rule(self) -> None:
        row = self.list_custom_rules.currentRow()
        cfg = self.settings_service.get_config()
        if 0 <= row < len(cfg.custom_classification_rules):
            cfg.custom_classification_rules.pop(row)
            self.settings_service.save_config()
            self._reload_custom_rules()

    def _reload_backup_info(self) -> None:
        info = self.backup_service.get_last_backup_info()
        if not info:
            self.lbl_last_backup.setText("Bản sao lưu gần nhất: Chưa có.")
            return
        size_kb = max(1, int(info.get("size_bytes", 0)) // 1024)
        self.lbl_last_backup.setText(
            f"Bản sao lưu gần nhất: {info.get('created_at', '')} | "
            f"{info.get('documents_count', 0)} văn bản | {size_kb} KB | {info.get('zip_path', '')}"
        )

    def _create_backup(self) -> None:
        default_dir = self.backup_service.default_backup_dir()
        default_dir.mkdir(parents=True, exist_ok=True)
        suggested = default_dir / self.backup_service.suggest_backup_filename()
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Chọn nơi lưu tệp sao lưu (ZIP)",
            str(suggested),
            "Tệp sao lưu ZIP (*.zip)",
        )
        if not dest_str:
            return
        try:
            res = self.backup_service.create_backup(Path(dest_str))
        except BackupError as exc:
            QMessageBox.critical(self, "Lỗi sao lưu", str(exc))
            return
        self._reload_backup_info()
        size_kb = max(1, res.size_bytes // 1024)
        QMessageBox.information(
            self,
            "Sao lưu thành công",
            f"Đã tạo bản sao lưu an toàn:\n{res.zip_path}\n\n"
            f"• Dung lượng: {size_kb} KB\n"
            f"• Số văn bản trong CSDL: {res.manifest.counts.get('documents', 0)}\n"
            f"• Schema: {res.manifest.highest_schema_version}\n"
            f"• Lưu ý: File PDF gốc không nằm trong gói ZIP.",
        )

    def _verify_backup(self) -> None:
        src_str, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn tệp sao lưu ZIP để kiểm tra",
            str(self.backup_service.default_backup_dir()),
            "Tệp sao lưu ZIP (*.zip)",
        )
        if not src_str:
            return
        ver = self.backup_service.verify_backup(Path(src_str))
        if ver.is_valid and ver.manifest is not None:
            m = ver.manifest
            QMessageBox.information(
                self,
                "Tệp sao lưu hợp lệ",
                f"Tệp sao lưu đạt kiểm tra toàn vẹn (integrity_check = ok).\n\n"
                f"• Ứng dụng: {m.app_name} v{m.app_version}\n"
                f"• Thời điểm tạo: {m.created_at}\n"
                f"• Số văn bản: {m.counts.get('documents', 0)} | "
                f"OCR cache: {m.counts.get('ocr_cache', 0)} trang\n"
                f"• Schema: {m.highest_schema_version}",
            )
        else:
            QMessageBox.warning(
                self,
                "Tệp sao lưu không hợp lệ",
                ver.error_message or "Không thể xác nhận tệp sao lưu.",
            )

    def _restore_backup(self) -> None:
        if self._is_busy_provider is not None and self._is_busy_provider():
            QMessageBox.warning(
                self,
                "Đang có tác vụ nền",
                "Vui lòng đợi hoặc hủy tác vụ quét/OCR/trích xuất đang chạy trước khi khôi phục dữ liệu.",
            )
            return

        src_str, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn tệp sao lưu ZIP để khôi phục",
            str(self.backup_service.default_backup_dir()),
            "Tệp sao lưu ZIP (*.zip)",
        )
        if not src_str:
            return

        src_path = Path(src_str)
        ver = self.backup_service.verify_backup(src_path)
        if not ver.is_valid or ver.manifest is None:
            QMessageBox.critical(
                self,
                "Không thể khôi phục",
                ver.error_message or "Tệp sao lưu không hợp lệ hoặc bị hỏng.",
            )
            return

        m = ver.manifest
        reply = QMessageBox.warning(
            self,
            "Xác nhận khôi phục dữ liệu",
            f"Bạn sắp khôi phục cơ sở dữ liệu và cấu hình từ bản sao lưu:\n"
            f"{src_path}\n\n"
            f"• Thời điểm tạo: {m.created_at}\n"
            f"• Số văn bản: {m.counts.get('documents', 0)} | "
            f"OCR cache: {m.counts.get('ocr_cache', 0)} trang\n\n"
            f"CẢNH BÁO: Dữ liệu hiện tại trong SQLite sẽ bị thay thế bởi bản sao lưu này. "
            f"Phần mềm sẽ tự động tạo 1 bản sao lưu an toàn (pre_restore_*.zip) trước khi khôi phục.\n"
            f"Các file PDF gốc trên ổ đĩa KHÔNG bị thay đổi.\n\n"
            f"Bạn có chắc chắn muốn tiếp tục?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            rres = self.backup_service.restore_backup(src_path)
        except BackupError as exc:
            QMessageBox.critical(self, "Lỗi khôi phục dữ liệu", str(exc))
            return

        self.reload()
        self.database_restored.emit()
        QMessageBox.information(
            self,
            "Khôi phục thành công",
            f"Đã khôi phục dữ liệu thành công!\n\n"
            f"• Bản sao lưu an toàn trước đó: {rres.pre_restore_backup_path}\n"
            f"• Kiểm tra toàn vẹn CSDL: {'Đạt' if rres.integrity_ok else 'Lỗi'}\n"
            f"• FTS5: {'Sẵn sàng' if rres.fts5_ok else 'Lỗi'}",
        )

    def _reload_projects(self) -> None:
        self.list_projects.clear()
        for p in self.settings_service.list_projects():
            item = QListWidgetItem(f"[{p.code}] {p.name}")
            item.setData(Qt.ItemDataRole.UserRole, p.id)
            self.list_projects.addItem(item)
        if self.list_projects.count() > 0:
            self.list_projects.setCurrentRow(0)
        else:
            self.lbl_aliases.setText("Chưa có dự án nào.")

    def _on_project_selected(self, item: QListWidgetItem | None) -> None:
        if item is None:
            self.lbl_aliases.setText("Từ khóa của dự án: —")
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(pid, int):
            aliases = self.settings_service.list_project_aliases(pid)
            txt = ", ".join(a.alias_text for a in aliases) if aliases else "Chưa có từ khóa."
            self.lbl_aliases.setText(f"Từ khóa của dự án: {txt}")

    def _check_tesseract(self) -> None:
        selected_eng = str(self.cmb_ocr_engine.currentData() or "auto")
        st = self.settings_service.check_tesseract(engine=selected_eng)
        if st.is_ready:
            self.lbl_tess_status.setStyleSheet("color: #137333; font-weight: 600;")
            self.lbl_tess_status.setText(
                f"Sẵn sàng ({st.engine_name}) | {st.version} | Ngôn ngữ: {', '.join(st.available_languages)}"
            )
        else:
            self.lbl_tess_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_tess_status.setText(st.error_message or "OCR Engine chưa sẵn sàng.")

    def is_checking_ai(self) -> bool:
        return self._ai_check_slot.is_loading() or self._discover_slot.is_loading()

    def shutdown_async(self) -> None:
        self._ai_check_slot.shutdown()
        self._discover_slot.shutdown()

    def _show_api_key_guide(self) -> None:
        dlg = ApiKeyGuideDialog(self)
        dlg.exec()

    def focus_api_keys_input(self) -> None:
        """Focus and highlight the Gemini API Keys text area for immediate pasting."""
        self.txt_ai_keys.setFocus()
        self.txt_ai_keys.selectAll()

    def _check_gemini_api(self) -> None:
        """Run Gemini API connectivity test asynchronously on QThreadPool (30s timeout, non-blocking UI)."""
        keys = parse_api_keys(self.txt_ai_keys.toPlainText())
        has_vertex_key = any(is_vertex_ai_api_key(k) for k in keys)
        model = self.cmb_ai_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        routing_mode = str(self.cmb_ai_routing_mode.currentData() or AUTO_MODEL_ROUTING_MODE)
        self.btn_check_ai.setEnabled(False)
        self.btn_check_ai.setText("Đang kiểm tra...")
        self.lbl_ai_status.setStyleSheet("color: #1B5E9E; font-weight: 600;")
        if has_vertex_key:
            self.lbl_ai_status.setText(
                f"Đang kiểm tra kết nối Gemini API (tối đa {API_TEST_TIMEOUT_SECONDS}s)... "
                "Phát hiện key 'AQ....' (Vertex AI) — đang thử định tuyến Vertex AI Express Mode "
                "(khuyến nghị dùng key 'AIzaSy...' từ aistudio.google.com/apikey)."
            )
        else:
            self.lbl_ai_status.setText(
                f"Đang kiểm tra kết nối Gemini API (tối đa {API_TEST_TIMEOUT_SECONDS}s, tự động dò model hoạt động)..."
            )

        def _work() -> GeminiConnectionStatus:
            return self.settings_service.check_gemini_api(
                api_keys=keys,
                model=model,
                model_routing_mode=routing_mode,
                timeout_seconds=API_TEST_TIMEOUT_SECONDS,
            )

        def _on_done(st: GeminiConnectionStatus) -> None:
            self.btn_check_ai.setEnabled(True)
            self.btn_check_ai.setText("Kiểm tra kết nối API")
            msg = st.message
            if st.ok:
                self.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
                if st.model and self.cmb_ai_model.findText(st.model) < 0:
                    self.cmb_ai_model.addItem(st.model)
            else:
                self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
                if has_vertex_key and "aistudio.google.com/apikey" not in msg:
                    msg = f"{msg} — {build_vertex_key_guidance_vi()}"
            self.lbl_ai_status.setText(msg)
            self.ai_check_finished.emit(st)

        def _on_err(err_msg: str) -> None:
            self.btn_check_ai.setEnabled(True)
            self.btn_check_ai.setText("Kiểm tra kết nối API")
            self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            if has_vertex_key and "aistudio.google.com/apikey" not in err_msg:
                err_msg = f"{err_msg} — {build_vertex_key_guidance_vi()}"
            self.lbl_ai_status.setText(f"Lỗi kiểm tra API: {err_msg}")

        self._ai_check_slot.submit(_work, _on_done, _on_err)

    def _browse_inbox_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn thư mục Hộp thư đến (Downloads)",
            self.txt_inbox_dir.text().strip() or str(Path.home()),
        )
        if chosen:
            self.txt_inbox_dir.setText(chosen)

    def _save_settings(self) -> None:
        cfg = self.settings_service.get_config()
        cfg.ocr.engine = str(self.cmb_ocr_engine.currentData() or "auto")
        cfg.ocr.tesseract_cmd = self.txt_tess_cmd.text().strip() or None
        cfg.ocr.tessdata_dir = self.txt_tessdata.text().strip() or None
        cfg.ocr.language = self.cmb_ocr_lang.currentText().strip() or "vie+eng"
        cfg.ocr.max_workers = self.spin_ocr_workers.value()
        cfg.ocr.default_dpi = self.spin_ocr_dpi.value()
        cfg.ocr.enable_red_stamp_suppression = self.chk_red_stamp.isChecked()
        cfg.ocr.smart_early_stop_ocr = self.chk_smart_early_stop.isChecked()
        cfg.ai.enabled = self.chk_ai_enabled.isChecked()
        cfg.ai.ai_first_bypass = self.chk_ai_first_bypass.isChecked()
        cfg.ai.offline_policy = str(
            self.cmb_offline_policy.currentData() or OFFLINE_POLICY_DEFER_AI
        )
        cfg.ai.model_routing_mode = str(
            self.cmb_ai_routing_mode.currentData() or AUTO_MODEL_ROUTING_MODE
        )
        cfg.ai.model = self.cmb_ai_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        cfg.ai.request_delay_seconds = float(self.spin_ai_delay.value())
        cfg.ai.api_keys = parse_api_keys(self.txt_ai_keys.toPlainText())
        if any(is_vertex_ai_api_key(k) for k in cfg.ai.api_keys):
            self.lbl_ai_status.setStyleSheet("color: #B06000; font-weight: 600;")
            self.lbl_ai_status.setText(build_vertex_key_guidance_vi())
        cfg.automation.watch_enabled = self.chk_watch_enabled.isChecked()
        cfg.automation.inbox_dir = self.txt_inbox_dir.text().strip() or None
        cfg.automation.project_dirs = [
            ln.strip() for ln in self.txt_project_dirs.toPlainText().splitlines() if ln.strip()
        ]
        cfg.tray.minimize_to_tray = self.chk_minimize_to_tray.isChecked()
        cfg.tray.show_notifications = self.chk_tray_notify.isChecked()
        cfg.tray.sound_enabled = self.chk_tray_sound.isChecked()
        cfg.smart_filing.auto_filing_enabled = self.chk_smart_auto_filing.isChecked()
        cfg.smart_filing.confidence_threshold = round(
            self.slider_smart_confidence.value() / 100.0, 2
        )
        cfg.logging.level = self.cmb_log_level.currentText()
        cfg.watcher.skip_online_only_files = self.chk_skip_online_only.isChecked()
        self.settings_service.save_config()

        font_pt = self.spin_font_size.value()
        self.settings_service.set_ui_setting("font_size_pt", font_pt)
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_app_theme(app, font_size_pt=font_pt)

        QMessageBox.information(self, "Đã lưu", "Đã lưu cấu hình hệ thống thành công.")
        self.settings_saved.emit()

    def _add_project(self) -> None:
        code = self.txt_proj_code.text().strip()
        name = self.txt_proj_name.text().strip()
        if not code or not name:
            QMessageBox.warning(self, "Thiếu thông tin", "Vui lòng nhập đủ Mã dự án và Tên dự án.")
            return
        self.settings_service.upsert_project(code, name)
        self.txt_proj_code.clear()
        self.txt_proj_name.clear()
        self._reload_projects()
        self.projects_changed.emit()

    def _delete_project(self) -> None:
        item = self.list_projects.currentItem()
        if item is None:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(pid, int):
            self.settings_service.delete_project(pid)
            self._reload_projects()
            self.projects_changed.emit()

    def _add_alias(self) -> None:
        item = self.list_projects.currentItem()
        alias = self.txt_alias.text().strip()
        if item is None or not alias:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(pid, int):
            self.settings_service.add_project_alias(pid, alias)
            self.txt_alias.clear()
            self._on_project_selected(item)
            self.projects_changed.emit()
