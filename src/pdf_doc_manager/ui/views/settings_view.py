"""Settings screen for OCR, Universal Multi-Provider AI Hub, Clipboard Bulk Key Import, Projects & Backup."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QUrl, Signal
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
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.backup_service import BackupError, BackupService
from pdf_doc_manager.application.settings_service import (
    OverwriteConfirmationRequired,
    SettingsService,
)
from pdf_doc_manager.config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_POLLING_FALLBACK_SECONDS,
    SUPPORTED_GEMINI_MODELS,
    AiProviderEntry,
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
    AI_STUDIO_APIKEY_URL,
    AUTO_MODEL_ROUTING_LABEL,
    AUTO_MODEL_ROUTING_MODE,
    CUSTOM_SELECTABLE_GEMINI_MODELS,
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    GROQ_APIKEY_URL,
    MANUAL_MODEL_ROUTING_LABEL,
    MANUAL_MODEL_ROUTING_MODE,
    OFFLINE_POLICY_DEFER_AI,
    OFFLINE_POLICY_IMMEDIATE_OCR,
    OFFLINE_POLICY_LABELS_VI,
    OPENAI_COMPATIBLE_PRESETS,
    OPENROUTER_APIKEY_URL,
)
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.infrastructure.watcher.win_context_menu import (
    install_windows_context_menu,
    is_windows_autostart_enabled,
    is_windows_context_menu_installed,
    set_windows_autostart,
    uninstall_windows_context_menu,
)
from pdf_doc_manager.ui.widgets.collapsible_box import CollapsibleBox
from pdf_doc_manager.ui.widgets.flow_layout import FlowLayout
from pdf_doc_manager.ui.widgets.project_tree_manager import ProjectTreeWizardDialog
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_TIMEOUT_SECONDS,
    GeminiConnectionStatus,
    build_vertex_key_guidance_vi,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    BulkKeyImportResult,
    ProviderConnectionStatus,
    make_provider_from_preset,
)
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    STATUS_BILLING_REQUIRED,
    STATUS_CHECKING,
    STATUS_ERROR,
    STATUS_PROXY_READY,
    STATUS_RATE_LIMITED,
    STATUS_READY,
    STATUS_READY_TEXT_ONLY,
    STATUS_READY_VISION,
    KeyQuotaEntry,
    get_quota_tracker,
)
from pdf_doc_manager.ui.labels_vi import DOSSIER_GROUPS_VI
from pdf_doc_manager.ui.theme import apply_app_theme
from pdf_doc_manager.ui.views.about_view import (
    AboutDonateWidget,
    AppUpdateDialog,
    create_about_donate_widget,
)
from pdf_doc_manager.ui.workers.api_key_check_worker import (
    ApiKeyCheckWorker,
    KeyCheckFn,
    KeyCheckOutcome,
    build_key_check_targets,
)
from pdf_doc_manager.ui.workers.async_runner import UiTaskSlot

API_KEY_STUDIO_URL = AI_STUDIO_APIKEY_URL


class ProviderEditorDialog(QDialog):
    """Dialog to add or edit an OpenAI-Compatible AI Provider (Groq, OpenRouter, Mistral, DeepSeek, Qwen, Ollama, Custom)."""

    def __init__(
        self,
        entry: AiProviderEntry,
        settings_service: SettingsService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self._original_id = entry.id
        self._test_slot = UiTaskSlot(self)
        self.setWindowTitle(f"Cấu hình AI Provider: {entry.name}")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.txt_name = QLineEdit(entry.name)
        self.txt_base_url = QLineEdit(entry.base_url)
        self.txt_base_url.setPlaceholderText("VD: https://api.groq.com/openai/v1 hoặc http://localhost:11434/v1")
        self.txt_model = QLineEdit(entry.model)
        self.txt_model.setPlaceholderText("VD: qwen/qwen3.8-27b, qwen2.5vl:7b")
        self.spin_priority = QSpinBox()
        self.spin_priority.setRange(1, 99)
        self.spin_priority.setValue(int(entry.priority))
        self.chk_enabled = QCheckBox("Kích hoạt Provider này trong chuỗi dự phòng (Failover Pool)")
        self.chk_enabled.setChecked(bool(entry.enabled))
        self.chk_vision = QCheckBox("Hỗ trợ đọc ảnh tài liệu (Vision / Multimodal)")
        self.chk_vision.setChecked(bool(entry.supports_vision))
        self.chk_requires_key = QCheckBox("Yêu cầu API Key (tắt nếu dùng Ollama Local)")
        self.chk_requires_key.setChecked(bool(entry.requires_api_key))

        self.txt_keys = QPlainTextEdit("\n".join(entry.api_keys))
        self.txt_keys.setPlaceholderText("Mỗi dòng 1 API Key (VD: gsk_... / sk-or-... / sk-...)")
        self.txt_keys.setFixedHeight(78)

        form.addRow("Tên hiển thị:", self.txt_name)
        form.addRow("Base URL:", self.txt_base_url)
        form.addRow("Model ID:", self.txt_model)
        form.addRow("Thứ tự ưu tiên:", self.spin_priority)
        form.addRow("API Key(s):", self.txt_keys)
        form.addRow("", self.chk_enabled)
        form.addRow("", self.chk_vision)
        form.addRow("", self.chk_requires_key)
        root.addLayout(form)

        test_row = QHBoxLayout()
        self.btn_test = QPushButton("Kiểm tra kết nối API")
        self.lbl_test_status = QLabel("Chưa kiểm tra.")
        self.lbl_test_status.setWordWrap(True)
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.lbl_test_status, 1)
        root.addLayout(test_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_save = QPushButton("Lưu Provider")
        self.btn_save.setProperty("primary", True)
        self.btn_cancel = QPushButton("Hủy")
        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_cancel)
        root.addLayout(btn_row)

        self.btn_test.clicked.connect(self._on_test_clicked)
        self.btn_save.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        install_wheel_guard(self)

    def build_entry(self) -> AiProviderEntry:
        return AiProviderEntry(
            id=self._original_id,
            name=self.txt_name.text().strip() or self._original_id,
            provider_type="openai_compatible",
            enabled=self.chk_enabled.isChecked(),
            priority=self.spin_priority.value(),
            base_url=self.txt_base_url.text().strip(),
            model=self.txt_model.text().strip(),
            api_keys=parse_api_keys(self.txt_keys.toPlainText()),
            supports_vision=self.chk_vision.isChecked(),
            requires_api_key=self.chk_requires_key.isChecked(),
        )

    def _on_test_clicked(self) -> None:
        entry = self.build_entry()
        self.btn_test.setEnabled(False)
        self.btn_test.setText("Đang kiểm tra...")
        self.lbl_test_status.setStyleSheet("color: #1B5E9E; font-weight: 600;")
        self.lbl_test_status.setText(f"Đang kiểm tra kết nối tới {entry.name} ({entry.model})...")

        def _work() -> ProviderConnectionStatus:
            return self.settings_service.check_provider_api(entry, timeout_seconds=15)

        def _on_done(st: ProviderConnectionStatus) -> None:
            self.btn_test.setEnabled(True)
            self.btn_test.setText("Kiểm tra kết nối API")
            color = "#137333" if st.ok else "#C5221F"
            self.lbl_test_status.setStyleSheet(f"color: {color}; font-weight: 600;")
            self.lbl_test_status.setText(st.message)

        def _on_err(err: str) -> None:
            self.btn_test.setEnabled(True)
            self.btn_test.setText("Kiểm tra kết nối API")
            self.lbl_test_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_test_status.setText(f"Lỗi kiểm tra API: {err}")

        self._test_slot.submit(_work, _on_done, _on_err)

    def done(self, result: int) -> None:
        self._test_slot.shutdown()
        super().done(result)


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
            "để có 3–5 API Key (<code>AQ....</code> hoặc <code>AIzaSy...</code>), hoặc kết hợp thêm Key miễn phí từ "
            "<b>Groq</b> (<code>gsk_...</code>) / <b>OpenRouter</b> (<code>sk-or-...</code>).<br>"
            "<b>Bước 4:</b> Copy toàn bộ các key rồi bấm <b>Dán &amp; Kiểm tra hàng loạt từ Clipboard</b> "
            "trong tab <b>CÀI ĐẶT</b> — phần mềm tự nhận diện loại key, lọc trùng, kiểm tra kết nối live và lưu tự động.<br><br>"
            "<b>Tối ưu AI Hub v1.3.1:</b> Mặc định dùng <code>gemini-flash-lite-latest</code> (tự dự phòng sang "
            "<code>gemini-2.5-flash-lite</code> / <code>gemini-flash-latest</code> và chuỗi Provider OpenAI-Compatible khi gặp 429/403/timeout). "
            "Khi chưa nhập key, ứng dụng vẫn chạy <b>100% Offline</b> an toàn bằng Windows OCR / Tesseract 5.<br><br>"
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
            self.btn_go_to_settings = QPushButton("Mở Cài đặt && Dán API Key")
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


class MasterPasswordDialog(QDialog):
    """Master Password prompt for portable `.pdmcfg` export/import (NFC-safe, no auto-strip)."""

    MIN_PASSWORD_LEN = 8

    def __init__(
        self,
        *,
        mode: str,  # "export" | "import"
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mode = mode
        is_export = mode == "export"
        self.setWindowTitle(
            "Xuất cấu hình mã hóa USB (.pdmcfg)"
            if is_export
            else "Nhập cấu hình mã hóa USB (.pdmcfg)"
        )
        self.setMinimumWidth(420)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        desc = QLabel(
            "Đặt Master Password (tối thiểu 8 ký tự) để mã hóa API Key và cấu hình AI "
            "bằng AES-256-GCM khi sao chép bản Portable sang máy khác qua USB."
            if is_export
            else "Nhập Master Password đã đặt lúc xuất tệp `.pdmcfg`. "
            "Các API Key giải mã sẽ tự động mã hóa lại bằng Windows DPAPI cho máy tính này."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #334155;")
        root.addWidget(desc)

        form = QFormLayout()
        self.txt_password = QLineEdit()
        self.txt_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_password.setPlaceholderText("Nhập Master Password...")
        form.addRow("Master Password:", self.txt_password)

        self.txt_confirm: QLineEdit | None = None
        if is_export:
            self.txt_confirm = QLineEdit()
            self.txt_confirm.setEchoMode(QLineEdit.EchoMode.Password)
            self.txt_confirm.setPlaceholderText("Nhập lại Master Password để xác nhận...")
            form.addRow("Xác nhận lại:", self.txt_confirm)
        root.addLayout(form)

        self.chk_show_pw = QCheckBox("Hiện mật khẩu")
        self.chk_show_pw.toggled.connect(self._toggle_password_visibility)
        root.addWidget(self.chk_show_pw)

        self.lbl_whitespace_warn = QLabel(
            "⚠ Lưu ý: Mật khẩu đang có khoảng trắng ở đầu hoặc cuối (hệ thống giữ nguyên không tự cắt)."
        )
        self.lbl_whitespace_warn.setWordWrap(True)
        self.lbl_whitespace_warn.setStyleSheet("color: #B45309; font-size: 8.5pt;")
        self.lbl_whitespace_warn.setVisible(False)
        root.addWidget(self.lbl_whitespace_warn)
        self.txt_password.textChanged.connect(self._check_whitespace_hint)

        self.rad_merge: QRadioButton | None = None
        self.rad_overwrite: QRadioButton | None = None
        if not is_export:
            mode_box = QGroupBox("Chế độ áp dụng cấu hình")
            mv = QVBoxLayout(mode_box)
            self.rad_merge = QRadioButton(
                "Gộp thêm API Key & Provider không trùng (Khuyên dùng — giữ key hiện tại)"
            )
            self.rad_merge.setChecked(True)
            self.rad_overwrite = QRadioButton(
                "Ghi đè toàn bộ cấu hình AI (xóa cả key cũ chưa giải mã được)"
            )
            mv.addWidget(self.rad_merge)
            mv.addWidget(self.rad_overwrite)
            root.addWidget(mode_box)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton("Hủy")
        self.btn_ok = QPushButton("Xuất tệp mã hóa" if is_export else "Giải mã && Nhập")
        self.btn_ok.setProperty("primary", True)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_ok)
        root.addLayout(btn_row)

        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok.clicked.connect(self._on_accept)

    def _toggle_password_visibility(self, checked: bool) -> None:
        echo = QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        self.txt_password.setEchoMode(echo)
        if self.txt_confirm is not None:
            self.txt_confirm.setEchoMode(echo)

    def _check_whitespace_hint(self, text: str) -> None:
        self.lbl_whitespace_warn.setVisible(bool(text) and text != text.strip())

    def _on_accept(self) -> None:
        pw = self.txt_password.text()
        if not pw:
            QMessageBox.warning(self, "Thiếu mật khẩu", "Vui lòng nhập Master Password.")
            return
        if self._mode == "export":
            if len(pw) < self.MIN_PASSWORD_LEN:
                QMessageBox.warning(
                    self,
                    "Mật khẩu quá ngắn",
                    f"Master Password cần dài tối thiểu {self.MIN_PASSWORD_LEN} ký tự.",
                )
                return
            if self.txt_confirm is not None and pw != self.txt_confirm.text():
                QMessageBox.warning(
                    self,
                    "Mật khẩu không khớp",
                    "Hai ô Master Password không trùng khớp. Vui lòng nhập lại.",
                )
                return
        self.accept()

    def password(self) -> str:
        return self.txt_password.text()

    def overwrite_mode(self) -> bool:
        return bool(self.rad_overwrite is not None and self.rad_overwrite.isChecked())


class FreeProxyConsentDialog(QDialog):
    """One-time transparency & consent prompt before using Zero-Key Community Free Proxy (E1)."""

    CHOICE_ACCEPT = "accept"
    CHOICE_BYOK = "byok"
    CHOICE_OFFLINE = "offline"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice: str = self.CHOICE_OFFLINE
        self.setWindowTitle("Chế độ Quét Nhanh Miễn Phí (Free Vision Proxy)")
        self.setMinimumWidth(520)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        title = QLabel("Chạy ngay với Free Proxy hay nhập API Key riêng?")
        title.setStyleSheet("font-size: 11pt; font-weight: 700; color: #1B3A5C;")
        root.addWidget(title)

        body = QLabel(
            "Bạn chưa nhập API Key cá nhân và máy hiện chưa bật Ollama cục bộ.<br><br>"
            "• <b>Đồng ý tiếp tục (Free Proxy):</b> Ứng dụng gửi ảnh vùng đầu/cuối trang của file PDF scan "
            "(tối đa 50 lượt/ngày cho mỗi bản cài đặt, 300 lượt/ngày theo IP cơ quan) tới máy chủ Proxy trung gian "
            "để trích xuất ngay với độ chính xác AI cao.<br>"
            "• <b>Lưu ý bảo mật (Quan trọng):</b> Gói Free dùng chung <b>KHÔNG phù hợp</b> cho tài liệu đóng dấu "
            "<i>Mật / Tối mật / Tuyệt mật</i>. Với hồ sơ mật, vui lòng chọn <b>Chỉ chạy Offline</b> hoặc dùng Ollama nội bộ.<br>"
            "• Bạn cũng có thể bấm <b>Nhập API Key riêng</b> (miễn phí 1.000+ lượt/ngày tại Groq / Google AI Studio)."
        )
        body.setWordWrap(True)
        body.setTextFormat(Qt.TextFormat.RichText)
        body.setStyleSheet("color: #1E293B; line-height: 1.4;")
        root.addWidget(body)

        btn_row = QHBoxLayout()
        self.btn_offline = QPushButton("Chỉ chạy Offline")
        self.btn_byok = QPushButton("Nhập API Key riêng")
        self.btn_accept = QPushButton("Đồng ý tiếp tục (Free Proxy)")
        self.btn_accept.setProperty("primary", True)
        btn_row.addWidget(self.btn_offline)
        btn_row.addWidget(self.btn_byok)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_accept)
        root.addLayout(btn_row)

        self.btn_accept.clicked.connect(self._on_accept)
        self.btn_byok.clicked.connect(self._on_byok)
        self.btn_offline.clicked.connect(self._on_offline)

    def _on_accept(self) -> None:
        self.choice = self.CHOICE_ACCEPT
        self.accept()

    def _on_byok(self) -> None:
        self.choice = self.CHOICE_BYOK
        self.accept()

    def _on_offline(self) -> None:
        self.choice = self.CHOICE_OFFLINE
        self.reject()


class SettingsView(QWidget):
    """System configuration, OCR runtime check, AI Router & Key Wizard, Custom Rules, Backup/Restore & Projects."""

    settings_saved = Signal()
    projects_changed = Signal()
    database_restored = Signal()
    ai_check_finished = Signal(object)
    all_keys_checked = Signal(list)
    open_rename_tab_requested = Signal()
    restart_for_update_requested = Signal()

    def __init__(
        self,
        settings_service: SettingsService,
        backup_service: BackupService | None = None,
        is_busy_provider: Callable[[], bool] | None = None,
        before_restore_hook: Callable[[], bool] | None = None,
        after_restore_hook: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings_service = settings_service
        self.backup_service = backup_service or BackupService(
            settings_service.db, settings_service.config
        )
        self._is_busy_provider = is_busy_provider
        self._before_restore_hook = before_restore_hook
        self._after_restore_hook = after_restore_hook
        self._ai_check_slot = UiTaskSlot(self)
        self._discover_slot = UiTaskSlot(self)
        self._bulk_import_slot = UiTaskSlot(self)
        self._provider_test_slot = UiTaskSlot(self)
        self._crypto_slot = UiTaskSlot(self)
        self._key_check_worker: ApiKeyCheckWorker | None = None
        self._provider_entries: list[AiProviderEntry] = []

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
        gb_sys = QGroupBox("Lưu trữ dữ liệu an toàn && Cập nhật phần mềm")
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
            "Tự động di chuyển DB, config.json & cấu hình AI — thay thế thư mục app không bao giờ mất dữ liệu."
        )
        storage_btn_row = QHBoxLayout()
        self.btn_migrate_storage = QPushButton("Áp dụng && Di chuyển dữ liệu")
        storage_btn_row.addWidget(self.btn_migrate_storage, 0)
        storage_btn_row.addStretch(1)
        storage_action_col.addWidget(self.chk_use_local_appdata)
        storage_action_col.addWidget(lbl_storage_hint)
        storage_action_col.addLayout(storage_btn_row)

        update_row = QVBoxLayout()
        update_row.setSpacing(4)
        update_btn_row = QHBoxLayout()
        self.btn_check_update = QPushButton("Kiểm tra && Cập nhật phiên bản mới")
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
        fo.addRow("Ngôn ngữ OCR:", self.cmb_ocr_lang)
        fo.addRow("Số luồng OCR:", self.spin_ocr_workers)
        fo.addRow("DPI mặc định:", self.spin_ocr_dpi)
        fo.addRow(self.chk_red_stamp)
        fo.addRow(self.chk_smart_early_stop)

        # Collapsible secondary OCR Diagnostics & Paths panel (collapsed by default)
        self.box_ocr_diagnostics = CollapsibleBox(
            "Chẩn đoán OCR & Đường dẫn nâng cao (Tesseract / Tessdata)",
            collapsed=True,
        )
        ocr_diag_form = QFormLayout()
        _configure_form(ocr_diag_form)
        ocr_diag_form.addRow("Đường dẫn tesseract.exe:", self.txt_tess_cmd)
        ocr_diag_form.addRow("Thư mục tessdata:", self.txt_tessdata)
        ocr_diag_form.addRow("Chẩn đoán:", check_row)
        self.box_ocr_diagnostics.set_content_layout(ocr_diag_form)
        fo.addRow(self.box_ocr_diagnostics)
        root.addWidget(gb_ocr)

        # Group 2B: Universal Multi-Provider AI Hub (v1.4.0 Zero-Key Proxy + Weighted Striping + DPAPI)
        gb_ai = QGroupBox("Cấu hình AI Hub (v1.4.1 — Free Proxy && Multi-Cloud Vision Mesh)")
        fa = QFormLayout(gb_ai)
        _configure_form(fa)
        self.chk_ai_enabled = QCheckBox("Bật trích xuất AI thông minh khi có mạng (ưu tiên AI)")
        self.chk_ai_first_bypass = QCheckBox(
            "AI-First Bypass: Bỏ qua Tesseract cho PDF scan (140 DPI JPEG)"
        )
        self.chk_route_non_admin_vision = QCheckBox(
            "Gửi văn bản phi hành chính có text sạch sang Vision AI"
        )
        self.chk_route_non_admin_vision.setToolTip(
            "Tắt (khuyên dùng): giữ bản vẽ CAD / thuyết minh kỹ thuật có text sạch ở luồng native "
            "để tiết kiệm quota AI và xử lý nhanh khi offline.\n"
            "Bật: gửi cả nhóm này sang Vision AI để phân loại/trích yếu, tốn thêm quota."
        )
        self.chk_use_free_proxy = QCheckBox(
            "Cho phép dùng Free Proxy cộng đồng khi chưa có Key cá nhân (50 lượt/ngày)"
        )
        self.chk_use_free_proxy.setToolTip(
            "Mặc định bật (sau khi xác nhận lần đầu): giúp file scan chạy được ngay mà chưa cần tạo API Key. "
            "Tự động nhường quyền 100% khi bạn đã nhập API Key cá nhân hoặc bật Ollama Local."
        )
        self.chk_strict_local_only = QCheckBox(
            "Chế độ Hồ sơ Mật — Khóa Cloud API (chỉ Offline & Ollama)"
        )
        self.chk_strict_local_only.setToolTip(
            "Khi bật: chặn tuyệt đối mọi kết nối ra Internet (cả Key cá nhân lẫn Free Proxy). "
            "Chỉ sử dụng OCR Offline và Ollama Localhost (127.0.0.1)."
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
            "Chế độ Tự động ưu tiên gemini-flash-lite-latest (dự phòng gemini-2.5-flash-lite / gemini-flash-latest) "
            "và tự chuyển sang Multi-Provider Fallback Pool (Groq / OpenRouter / Mistral / Ollama...) nếu 429/403/timeout."
        )

        model_row = QHBoxLayout()
        self.cmb_ai_model = _make_responsive_combo(QComboBox())
        self.cmb_ai_model.setEditable(True)
        self.cmb_ai_model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.cmb_ai_model.addItems(list(CUSTOM_SELECTABLE_GEMINI_MODELS))
        if self.cmb_ai_model.lineEdit() is not None:
            self.cmb_ai_model.lineEdit().setPlaceholderText(
                "Chọn hoặc tự gõ model (Mặc định: gemini-flash-lite-latest)"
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
            "Giãn cách giữa các lượt gọi AI Vision (mặc định 2.0 giây để tránh HTTP 429 Free Tier)."
        )
        self.txt_ai_keys = QPlainTextEdit()
        self.txt_ai_keys.setMinimumWidth(0)
        self.txt_ai_keys.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.txt_ai_keys.setPlaceholderText(
            "Nhập 1 hoặc nhiều Gemini API Key (hỗ trợ cả AQ.... và AIzaSy... từ aistudio.google.com/apikey), mỗi dòng 1 key.\n"
            "Hệ thống tự động xoay vòng key và chuyển dự phòng sang Provider ngoài nếu gặp HTTP 429 / 403 / timeout."
        )
        self.txt_ai_keys.setFixedHeight(74)

        # Clean "Lấy & Nhập nhanh nhiều API Key" workflow (zero Playwright, real browser portals + Clipboard Bulk Import)
        quick_keys_box = QGroupBox("Lấy && Nhập nhanh nhiều API Key")
        qk_v = QVBoxLayout(quick_keys_box)
        qk_v.setContentsMargins(10, 8, 10, 8)
        qk_v.setSpacing(6)

        portal_wrap = QWidget()
        portal_flow = FlowLayout(portal_wrap, margin=0, h_spacing=6, v_spacing=6)
        self.btn_open_aistudio = QPushButton("🌐 Mở Google AI Studio (Gemini)")
        self.btn_open_aistudio.setToolTip(f"Mở {AI_STUDIO_APIKEY_URL} trên trình duyệt mặc định")
        self.btn_open_groq_keys = QPushButton("🌐 Mở Groq Console (gsk_)")
        self.btn_open_groq_keys.setToolTip(f"Mở {GROQ_APIKEY_URL} trên trình duyệt mặc định")
        self.btn_open_openrouter_keys = QPushButton("🌐 Mở OpenRouter Keys (sk-or-)")
        self.btn_open_openrouter_keys.setToolTip(f"Mở {OPENROUTER_APIKEY_URL} trên trình duyệt mặc định")
        self.btn_api_key_guide = QPushButton("Hướng dẫn lấy API Key (Miễn phí)")
        for b in (
            self.btn_open_aistudio,
            self.btn_open_groq_keys,
            self.btn_open_openrouter_keys,
            self.btn_api_key_guide,
        ):
            portal_flow.addWidget(b)
        qk_v.addWidget(portal_wrap)

        bulk_wrap = QWidget()
        bulk_flow = FlowLayout(bulk_wrap, margin=0, h_spacing=6, v_spacing=6)
        self.btn_paste_bulk_keys = QPushButton("📋 Dán && Kiểm tra hàng loạt từ Clipboard")
        self.btn_paste_bulk_keys.setProperty("primary", True)
        self.btn_paste_bulk_keys.setToolTip(
            "Tự động tách & lọc trùng toàn bộ API Key (AQ...., AIzaSy..., gsk_..., sk-or-...) trong Clipboard, "
            "kiểm tra kết nối trực tiếp và lưu ngay các key đang hoạt động."
        )
        self.btn_export_encrypted_cfg = QPushButton("🔐 Xuất cấu hình USB (Master Password)...")
        self.btn_export_encrypted_cfg.setToolTip(
            "Mã hóa toàn bộ API Key & cấu hình AI bằng AES-256-GCM (Master Password) ra tệp .pdmcfg "
            "để mang bản Portable sang máy tính khác an toàn."
        )
        self.btn_import_encrypted_cfg = QPushButton("🔓 Nhập cấu hình USB (Master Password)...")
        self.btn_import_encrypted_cfg.setToolTip(
            "Giải mã tệp .pdmcfg bằng Master Password và tự động mã hóa lại API Key gắn với máy tính này bằng Windows DPAPI."
        )
        for b in (
            self.btn_paste_bulk_keys,
            self.btn_export_encrypted_cfg,
            self.btn_import_encrypted_cfg,
        ):
            bulk_flow.addWidget(b)
        qk_v.addWidget(bulk_wrap)

        self.lbl_dpapi_foreign_warning = QLabel("")
        self.lbl_dpapi_foreign_warning.setWordWrap(True)
        self.lbl_dpapi_foreign_warning.setMinimumWidth(0)
        self.lbl_dpapi_foreign_warning.setStyleSheet(
            "background: #FFFBEB; color: #92400E; border: 1px solid #FDE68A; "
            "border-radius: 5px; padding: 6px 8px; font-size: 8.5pt;"
        )
        self.lbl_dpapi_foreign_warning.setVisible(False)
        self.btn_clear_foreign_keys = QPushButton("🗑 Xóa key máy khác")
        self.btn_clear_foreign_keys.setVisible(False)
        self.btn_clear_foreign_keys.setToolTip(
            "Chỉ dùng khi muốn xóa vĩnh viễn các key được mã hóa DPAPI từ máy tính cũ trong config.json."
        )
        foreign_warn_row = QHBoxLayout()
        foreign_warn_row.setContentsMargins(0, 0, 0, 0)
        foreign_warn_row.setSpacing(6)
        foreign_warn_row.addWidget(self.lbl_dpapi_foreign_warning, 1)
        foreign_warn_row.addWidget(self.btn_clear_foreign_keys, 0)

        ai_keys_col = QVBoxLayout()
        ai_keys_col.setSpacing(6)
        ai_keys_col.addLayout(foreign_warn_row)
        ai_keys_col.addWidget(self.txt_ai_keys)
        ai_keys_col.addWidget(quick_keys_box)

        ai_check_row = QHBoxLayout()
        self.btn_check_ai = QPushButton("Kiểm tra kết nối API")
        self.lbl_ai_status = QLabel("Chưa kiểm tra.")
        self.lbl_ai_status.setWordWrap(True)
        self.lbl_ai_status.setMinimumWidth(0)
        self.lbl_ai_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ai_check_row.addWidget(self.btn_check_ai)
        ai_check_row.addWidget(self.lbl_ai_status, 1)

        # Dedicated Per-Key Quota & Status Monitor Table directly below API Keys box
        gb_quota = QGroupBox("Bảng theo dõi Quota && Trạng thái từng API Key")
        vq = QVBoxLayout(gb_quota)
        vq.setContentsMargins(10, 8, 10, 8)
        vq.setSpacing(6)

        quota_bar_wrap = QWidget()
        quota_flow = FlowLayout(quota_bar_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.btn_check_all_keys = QPushButton("🔍 Kiểm tra toàn bộ Key")
        self.btn_check_all_keys.setProperty("primary", True)
        self.btn_check_all_keys.setToolTip(
            "Kiểm tra không chặn 100% toàn bộ API Key đã dán (chạy nền 4 luồng, không đơ giao diện)"
        )
        self.btn_reset_quota = QPushButton("↺ Đặt lại bộ đếm Quota")
        self.btn_reset_quota.setToolTip(
            "Đặt lại bộ đếm lượt gọi hôm nay và xóa cờ lỗi 429 cho toàn bộ API Key"
        )
        self.lbl_quota_progress = QLabel("Sẵn sàng theo dõi từng API Key.")
        self.lbl_quota_progress.setStyleSheet("color: #475569; font-size: 8.5pt; font-weight: 600;")
        quota_flow.addWidget(self.btn_check_all_keys)
        quota_flow.addWidget(self.btn_reset_quota)
        quota_flow.addWidget(self.lbl_quota_progress)
        vq.addWidget(quota_bar_wrap)

        self.tbl_key_quota = QTableWidget(0, 6)
        self.tbl_key_quota.setMinimumWidth(0)
        self.tbl_key_quota.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tbl_key_quota.setHorizontalHeaderLabels(
            [
                "STT / Key (ẩn bớt)",
                "Nhà cung cấp",
                "Trạng thái",
                "Đã gọi hôm nay",
                "Quota còn lại / Giới hạn",
                "Lần lỗi gần nhất",
            ]
        )
        self.tbl_key_quota.setAlternatingRowColors(True)
        self.tbl_key_quota.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_key_quota.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_key_quota.verticalHeader().setVisible(False)
        self.tbl_key_quota.setMinimumHeight(130)
        self.tbl_key_quota.setMaximumHeight(220)
        qhdr = self.tbl_key_quota.horizontalHeader()
        qhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        qhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        qhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        qhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        qhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        qhdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        vq.addWidget(self.tbl_key_quota)

        # Multi-Provider Fallback Pool (Groq, OpenRouter, Mistral, DeepSeek, Qwen/DashScope, Ollama Local, Custom)
        gb_pool = QGroupBox("Chuỗi Dự phòng Đa Nhà cung cấp (Fallback Pool)")
        vp_pool = QVBoxLayout(gb_pool)
        vp_pool.setContentsMargins(10, 8, 10, 8)
        vp_pool.setSpacing(6)

        preset_row = QHBoxLayout()
        self.cmb_provider_preset = _make_responsive_combo(QComboBox(), 16)
        for pid, pdata in OPENAI_COMPATIBLE_PRESETS.items():
            self.cmb_provider_preset.addItem(
                f"{pdata['name']} ({pdata['model']})",
                pid,
            )
        self.btn_add_provider_preset = QPushButton("+ Thêm Provider (1-click)")
        self.btn_add_provider_preset.setProperty("primary", True)
        preset_row.addWidget(self.cmb_provider_preset, 1)
        preset_row.addWidget(self.btn_add_provider_preset)
        vp_pool.addLayout(preset_row)

        self.tbl_providers = QTableWidget(0, 6)
        self.tbl_providers.setMinimumWidth(0)
        self.tbl_providers.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tbl_providers.setHorizontalHeaderLabels(
            ["Ưu tiên", "Nhà cung cấp", "Model", "Base URL", "Số Key", "Trạng thái"]
        )
        self.tbl_providers.setAlternatingRowColors(True)
        self.tbl_providers.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_providers.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl_providers.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_providers.verticalHeader().setVisible(False)
        self.tbl_providers.setMinimumHeight(115)
        self.tbl_providers.setMaximumHeight(180)
        phdr = self.tbl_providers.horizontalHeader()
        phdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        phdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        phdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_providers.setColumnWidth(2, 180)
        vp_pool.addWidget(self.tbl_providers)

        pool_btns_wrap = QWidget()
        pool_flow = FlowLayout(pool_btns_wrap, margin=0, h_spacing=6, v_spacing=6)
        self.btn_edit_provider = QPushButton("✏️ Sửa Provider")
        self.btn_test_selected_provider = QPushButton("🔌 Kiểm tra kết nối API")
        self.btn_provider_up = QPushButton("⬆ Tăng ưu tiên")
        self.btn_provider_down = QPushButton("⬇ Giảm ưu tiên")
        self.btn_delete_provider = QPushButton("Xóa Provider")
        for b in (
            self.btn_edit_provider,
            self.btn_test_selected_provider,
            self.btn_provider_up,
            self.btn_provider_down,
            self.btn_delete_provider,
        ):
            pool_flow.addWidget(b)
        vp_pool.addWidget(pool_btns_wrap)

        self.lbl_provider_status = QLabel("Chọn Provider ngoài để kiểm tra kết nối hoặc thay đổi thứ tự dự phòng.")
        self.lbl_provider_status.setWordWrap(True)
        self.lbl_provider_status.setStyleSheet("color: #475569; font-size: 8.5pt;")
        vp_pool.addWidget(self.lbl_provider_status)

        fa.addRow(self.chk_ai_enabled)
        fa.addRow(self.chk_ai_first_bypass)
        fa.addRow(self.chk_route_non_admin_vision)
        fa.addRow(self.chk_use_free_proxy)
        fa.addRow(self.chk_strict_local_only)
        fa.addRow("Khi mất mạng / lỗi:", self.cmb_offline_policy)
        fa.addRow("Chế độ chọn Model:", self.cmb_ai_routing_mode)
        fa.addRow("Model Gemini chính:", model_row)
        fa.addRow("Giãn cách API:", self.spin_ai_delay)
        fa.addRow("Gemini API Key(s):", ai_keys_col)
        fa.addRow("Kiểm tra Gemini:", ai_check_row)
        root.addWidget(gb_ai)
        root.addWidget(gb_quota)
        root.addWidget(gb_pool)

        # Group 3: Logging, Scan & UI Font
        gb_ui = QGroupBox("Giao diện, Quét thư mục && Liên kết văn bản")
        fu = QFormLayout(gb_ui)
        _configure_form(fu)
        self.cmb_log_level = _make_responsive_combo(QComboBox(), 8)
        self.cmb_log_level.addItems(["INFO", "DEBUG", "WARNING", "ERROR"])
        self.spin_font_size = QSpinBox()
        self.spin_font_size.setRange(8, 14)
        self.chk_auto_link_references = QCheckBox(
            "Tự động liên kết chuỗi văn bản ngay khi quét"
        )
        self.chk_auto_link_references.setToolTip(
            "Mặc định TẮT để tiết kiệm thời gian & quota AI khi quét lần đầu. "
            "Bạn luôn có thể bấm 'Quét & Liên kết chuỗi VB' trong tab Review & Liên kết VB theo nhu cầu."
        )
        self.chk_skip_online_only = QCheckBox(
            "Bỏ qua file Google Drive ONLINE_ONLY (không tải hàng loạt)"
        )
        fu.addRow("Cỡ chữ giao diện (pt):", self.spin_font_size)
        fu.addRow(self.chk_auto_link_references)
        fu.addRow(self.chk_skip_online_only)

        # Collapsible Log Level secondary panel (collapsed by default)
        self.box_log_level = CollapsibleBox("Mức ghi nhật ký hệ thống (Log Level)", collapsed=True)
        log_form = QFormLayout()
        _configure_form(log_form)
        log_form.addRow("Mức log:", self.cmb_log_level)
        self.box_log_level.set_content_layout(log_form)
        fu.addRow(self.box_log_level)
        root.addWidget(gb_ui)

        # Group 3B: Watchdog + 180s Fallback Polling Folder Automation & System Tray
        gb_auto = QGroupBox("Tự động Giám sát Thư mục (Watchdog + Dự phòng 180s) & Khay hệ thống")
        fw = QFormLayout(gb_auto)
        _configure_form(fw)
        self.chk_watch_enabled = QCheckBox(
            "Bật giám sát thư mục nền (OS Watchdog + quét dự phòng nhẹ)"
        )
        self.chk_watch_enabled.setToolTip(
            "Ưu tiên sự kiện hệ điều hành (OS filesystem events) kết hợp chu kỳ quét dự phòng nhẹ (mặc định 180 giây)."
        )
        self.spin_watch_poll_seconds = QSpinBox()
        self.spin_watch_poll_seconds.setRange(15, 3600)
        self.spin_watch_poll_seconds.setSingleStep(30)
        self.spin_watch_poll_seconds.setSuffix(" giây")
        self.spin_watch_poll_seconds.setValue(int(DEFAULT_POLLING_FALLBACK_SECONDS))
        self.spin_watch_poll_seconds.setToolTip(
            "Chu kỳ quét dự phòng cho Google Drive Stream / ổ subst khi OS event bị bỏ sót (mặc định 180s)."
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
        self.btn_open_rename_tab = QPushButton("Mở tab Đổi tên && Lưu trữ")
        rename_btn_row.addWidget(self.btn_open_rename_tab, 0)
        rename_btn_row.addStretch(1)
        rename_note_row.addWidget(lbl_rename_moved)
        rename_note_row.addLayout(rename_btn_row)

        self.chk_minimize_to_tray = QCheckBox(
            "Thu nhỏ xuống khay hệ thống (System Tray) khi đóng cửa sổ"
        )
        self.chk_minimize_to_tray.setToolTip(
            "Khi đóng cửa sổ chính sẽ thu nhỏ im lặng xuống khay hệ thống, không hiện popup gây phiền."
        )
        self.chk_auto_start_windows = QCheckBox(
            "Tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống)"
        )
        self.chk_auto_start_windows.setToolTip(
            "Ghi tự khởi động vào HKCU\\...\\Run (không cần quyền Admin, hỗ trợ cả bản Portable và bản cài .exe) "
            "và tự thu nhỏ xuống khay hệ thống khi mở máy."
        )
        self.chk_watch_scan_folders = QCheckBox(
            "Giám sát luôn các thư mục đang bật theo dõi trong tab Thư mục quét"
        )
        self.chk_watch_scan_folders.setToolTip(
            "Ngoài Hộp thư đến & Thư mục dự án ở trên, tự động phát hiện file mới trong mọi thư mục đang 'Theo dõi: Đang bật'."
        )
        self.chk_popup_new_docs = QCheckBox(
            "Tự hiện cửa sổ xem trước văn bản mới (thông tin + PDF + đề xuất đổi tên)"
        )
        self.chk_tray_notify = QCheckBox(
            "Hiện thông báo góc màn hình khi có văn bản mới / hết quota"
        )
        self.chk_tray_sound = QCheckBox(
            "Phát âm báo nhẹ khi hoàn tất quét / xử lý văn bản mới"
        )
        fw.addRow(self.chk_watch_enabled)
        fw.addRow("Chu kỳ quét dự phòng:", self.spin_watch_poll_seconds)
        fw.addRow("Hộp thư đến (Downloads):", inbox_row)
        fw.addRow("Thư mục dự án giám sát:", self.txt_project_dirs)
        fw.addRow(self.chk_watch_scan_folders)
        fw.addRow(self.chk_popup_new_docs)
        fw.addRow("Đổi tên & Lưu trữ:", rename_note_row)
        fw.addRow(self.chk_minimize_to_tray)
        fw.addRow(self.chk_auto_start_windows)
        fw.addRow(self.chk_tray_notify)
        fw.addRow(self.chk_tray_sound)

        # v1.3.0 Smart Project Folder Architecture & Auto-Filing quick controls (compact responsive rows)
        smart_col = QVBoxLayout()
        smart_col.setSpacing(6)
        self.chk_smart_auto_filing = QCheckBox("Tự động đổi tên && xếp thư mục khi có file mới")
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

        # v1.4.23 Windows Explorer right-click integration (HKCU — zero Admin)
        ctx_col = QVBoxLayout()
        ctx_col.setSpacing(4)
        ctx_btn_row = QHBoxLayout()
        self.btn_toggle_win_context_menu = QPushButton("🖱️ Gắn vào menu chuột phải Windows Explorer")
        self.btn_toggle_win_context_menu.setToolTip(
            "Cho phép chuột phải vào bất kỳ thư mục hoặc chọn nhiều file PDF trong Windows Explorer "
            "→ mở nhanh hộp thoại Trích xuất lại & Đề xuất đổi tên (không cần quyền Admin)."
        )
        ctx_btn_row.addWidget(self.btn_toggle_win_context_menu, 0)
        ctx_btn_row.addStretch(1)
        self.lbl_win_context_menu_status = QLabel("")
        self.lbl_win_context_menu_status.setWordWrap(True)
        self.lbl_win_context_menu_status.setMinimumWidth(0)
        self.lbl_win_context_menu_status.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.lbl_win_context_menu_status.setStyleSheet("color: #475569; font-size: 8.5pt;")
        ctx_col.addLayout(ctx_btn_row)
        ctx_col.addWidget(self.lbl_win_context_menu_status)
        fw.addRow("Menu chuột phải Windows:", ctx_col)
        root.addWidget(gb_auto)

        # Group 3C: Custom Engineering Document Classification Rules (folded in CollapsibleBox by default)
        self.box_custom_rules = CollapsibleBox(
            "Quy tắc phân loại hồ sơ kỹ thuật tùy chỉnh (Custom Rules)",
            collapsed=True,
        )
        gb_rules = QWidget()
        vr = QVBoxLayout(gb_rules)
        vr.setContentsMargins(0, 0, 0, 0)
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
        self.box_custom_rules.set_content_widget(gb_rules)
        root.addWidget(self.box_custom_rules)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.btn_save_cfg = QPushButton("Lưu cài đặt")
        self.btn_save_cfg.setProperty("primary", True)
        save_row.addWidget(self.btn_save_cfg)
        root.addLayout(save_row)

        # Group 4: Projects & Aliases management
        gb_proj = QGroupBox("Danh mục Dự án && Từ khóa nhận diện (Aliases)")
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

        bkp_wrap = QWidget()
        bkp_row = FlowLayout(bkp_wrap, margin=0, h_spacing=8, v_spacing=6)
        self.btn_create_backup = QPushButton("Sao lưu (Backup)...")
        self.btn_create_backup.setProperty("primary", True)
        self.btn_verify_backup = QPushButton("Kiểm tra sao lưu...")
        self.btn_restore_backup = QPushButton("Khôi phục (Restore)...")
        self.btn_compact_db = QPushButton("🧹 Nén gọn CSDL (VACUUM)")
        self.btn_compact_db.setToolTip(
            "Thu hồi dung lượng thừa trong tệp SQLite (VACUUM + WAL checkpoint + giải phóng RAM) "
            "sau khi xóa nhiều văn bản hoặc dọn trùng lặp."
        )
        for b in (
            self.btn_create_backup,
            self.btn_verify_backup,
            self.btn_restore_backup,
            self.btn_compact_db,
        ):
            bkp_row.addWidget(b)
        vb.addWidget(bkp_wrap)
        root.addWidget(gb_bkp)

        # Group 6: Author Copyright & Optional Donate QR (260x260 + Copy STK)
        gb_about = QGroupBox("Giới thiệu, Bản quyền && Ủng hộ tác giả")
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
        self.btn_open_aistudio.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(AI_STUDIO_APIKEY_URL))
        )
        self.btn_open_groq_keys.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(GROQ_APIKEY_URL))
        )
        self.btn_open_openrouter_keys.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(OPENROUTER_APIKEY_URL))
        )
        self.btn_paste_bulk_keys.clicked.connect(self._paste_and_validate_clipboard_keys)
        self.btn_export_encrypted_cfg.clicked.connect(self._export_encrypted_config_bundle)
        self.btn_import_encrypted_cfg.clicked.connect(self._import_encrypted_config_bundle)
        self.btn_clear_foreign_keys.clicked.connect(self._clear_foreign_dpapi_keys)
        self.btn_api_key_guide.clicked.connect(self._show_api_key_guide)
        self.btn_check_ai.clicked.connect(self._check_gemini_api)
        self.btn_check_all_keys.clicked.connect(lambda: self.start_check_all_keys())
        self.btn_reset_quota.clicked.connect(self._reset_quota_counters)
        self.txt_ai_keys.textChanged.connect(self._refresh_key_quota_table)
        self.btn_discover_models.clicked.connect(self._discover_live_models)
        self.btn_add_provider_preset.clicked.connect(self._add_provider_from_preset)
        self.btn_edit_provider.clicked.connect(self._edit_selected_provider)
        self.tbl_providers.doubleClicked.connect(lambda _idx: self._edit_selected_provider())
        self.btn_test_selected_provider.clicked.connect(self._test_selected_provider)
        self.btn_provider_up.clicked.connect(lambda: self._move_selected_provider(-1))
        self.btn_provider_down.clicked.connect(lambda: self._move_selected_provider(1))
        self.btn_delete_provider.clicked.connect(self._delete_selected_provider)
        self.cmb_ai_routing_mode.currentIndexChanged.connect(self._sync_model_routing_ui)
        self.btn_browse_inbox.clicked.connect(self._browse_inbox_dir)
        self.btn_open_rename_tab.clicked.connect(self.open_rename_tab_requested.emit)
        self.slider_smart_confidence.valueChanged.connect(
            lambda val: self.lbl_smart_threshold.setText(f"Ngưỡng tin cậy: {val / 100.0:.2f}")
        )
        self.btn_open_project_tree_wizard.clicked.connect(self._open_project_tree_wizard)
        self.chk_auto_start_windows.toggled.connect(self._on_auto_start_windows_toggled)
        self.btn_toggle_win_context_menu.clicked.connect(
            lambda _=False: self._toggle_windows_context_menu()
        )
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
        self.btn_compact_db.clicked.connect(self.compact_database)

        install_wheel_guard(self)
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
        self.chk_auto_start_windows.blockSignals(True)
        self.chk_auto_start_windows.setChecked(is_windows_autostart_enabled())
        self.chk_auto_start_windows.blockSignals(False)
        self._sync_windows_context_menu_ui()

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
        self.chk_route_non_admin_vision.setChecked(
            bool(getattr(cfg.ai, "route_non_admin_text_to_vision", False))
        )
        self.chk_use_free_proxy.setChecked(
            bool(getattr(cfg.ai, "use_community_free_proxy", True))
        )
        self.chk_strict_local_only.setChecked(
            bool(getattr(cfg.ai, "strict_local_only", False))
        )
        foreign_cnt = int(getattr(cfg, "undecryptable_key_count", 0) or 0)
        if foreign_cnt > 0:
            self.lbl_dpapi_foreign_warning.setText(
                f"⚠ Phát hiện {foreign_cnt} API Key được mã hóa DPAPI từ máy tính khác "
                "(đang được giữ nguyên vẹn trong config.json). "
                "Hãy bấm '🔓 Nhập cấu hình USB (Master Password)...' hoặc dán thêm Key cho máy này."
            )
            self.lbl_dpapi_foreign_warning.setVisible(True)
            self.btn_clear_foreign_keys.setText(f"🗑 Xóa {foreign_cnt} key máy khác")
            self.btn_clear_foreign_keys.setVisible(True)
        else:
            self.lbl_dpapi_foreign_warning.setVisible(False)
            self.btn_clear_foreign_keys.setVisible(False)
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
        self.txt_ai_keys.blockSignals(True)
        self.txt_ai_keys.setPlainText("\n".join(cfg.ai.api_keys))
        self.txt_ai_keys.blockSignals(False)
        self._provider_entries = cfg.ai.get_provider_entries()
        self._reload_providers_table()
        self._refresh_key_quota_table()

        self.chk_watch_enabled.setChecked(cfg.automation.watch_enabled)
        self.chk_watch_scan_folders.setChecked(bool(cfg.watcher.watch_scan_folders))
        self.chk_popup_new_docs.setChecked(bool(cfg.watcher.popup_on_new_docs))
        self.spin_watch_poll_seconds.setValue(
            max(15, int(round(float(cfg.automation.polling_interval_seconds or DEFAULT_POLLING_FALLBACK_SECONDS))))
        )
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
        self.chk_auto_link_references.setChecked(
            bool(getattr(cfg, "auto_link_references_on_scan", False))
        )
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
            f"Sao chép an toàn CSDL SQLite và config.json (API Key & cấu hình AI) sang:\n"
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
        # Keep model combobox enabled & editable so users can always select/type custom models
        self.cmb_ai_model.setEnabled(True)
        self.cmb_ai_model.setEditable(True)

    def _reload_providers_table(self) -> None:
        self._provider_entries.sort(key=lambda e: (e.priority, e.name.lower()))
        self.tbl_providers.setRowCount(len(self._provider_entries))
        for r, ent in enumerate(self._provider_entries):
            key_lbl = f"{len(ent.api_keys)} key" if ent.requires_api_key else "Local (Không cần Key)"
            status_lbl = "Đang bật" if ent.enabled else "Tạm tắt"
            vals = [
                f"#{ent.priority}",
                ent.name,
                ent.model,
                ent.base_url,
                key_lbl,
                status_lbl,
            ]
            for c, val in enumerate(vals):
                it = QTableWidgetItem(val)
                it.setToolTip(val)
                self.tbl_providers.setItem(r, c, it)
        if self._provider_entries and self.tbl_providers.currentRow() < 0:
            self.tbl_providers.selectRow(0)
        if hasattr(self, "tbl_key_quota"):
            self._refresh_key_quota_table()

    def _persist_providers_to_config(self) -> None:
        cfg = self.settings_service.get_config()
        cfg.ai.set_provider_entries(self._provider_entries)
        self.settings_service.save_config()

    def _add_provider_from_preset(self) -> None:
        preset_id = str(self.cmb_provider_preset.currentData() or "custom")
        next_prio = max((e.priority for e in self._provider_entries), default=1) + 1
        existing_ids = {e.id for e in self._provider_entries}
        entry = make_provider_from_preset(preset_id, priority=next_prio)
        if entry.id in existing_ids:
            suffix = 2
            while f"{preset_id}_{suffix}" in existing_ids:
                suffix += 1
            entry.id = f"{preset_id}_{suffix}"
            entry.name = f"{entry.name} #{suffix}"
        dlg = ProviderEditorDialog(entry, self.settings_service, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._provider_entries.append(dlg.build_entry())
            self._persist_providers_to_config()
            self._reload_providers_table()
            self.lbl_provider_status.setStyleSheet("color: #137333; font-weight: 600;")
            self.lbl_provider_status.setText(f"Đã thêm Provider '{entry.name}' vào chuỗi dự phòng.")
            self.settings_saved.emit()

    def _edit_selected_provider(self) -> None:
        row = self.tbl_providers.currentRow()
        if not (0 <= row < len(self._provider_entries)):
            return
        entry = self._provider_entries[row]
        dlg = ProviderEditorDialog(entry, self.settings_service, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._provider_entries[row] = dlg.build_entry()
            self._persist_providers_to_config()
            self._reload_providers_table()
            self.tbl_providers.selectRow(row)
            self.settings_saved.emit()

    def _move_selected_provider(self, delta: int) -> None:
        row = self.tbl_providers.currentRow()
        target = row + delta
        if not (0 <= row < len(self._provider_entries) and 0 <= target < len(self._provider_entries)):
            return
        self._provider_entries[row], self._provider_entries[target] = (
            self._provider_entries[target],
            self._provider_entries[row],
        )
        for idx, ent in enumerate(self._provider_entries, start=2):
            ent.priority = idx
        self._persist_providers_to_config()
        self._reload_providers_table()
        self.tbl_providers.selectRow(target)
        self.settings_saved.emit()

    def _delete_selected_provider(self) -> None:
        row = self.tbl_providers.currentRow()
        if not (0 <= row < len(self._provider_entries)):
            return
        target_ent = self._provider_entries[row]
        cfg = self.settings_service.get_config()
        foreign_for_pid = list(cfg.ai._foreign_provider_key_blobs.get(target_ent.id, []))
        drop_foreign = False
        if foreign_for_pid:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("Provider có key của máy tính khác")
            box.setText(
                f"Provider '{target_ent.name}' đang chứa {len(foreign_for_pid)} API Key "
                "được mã hóa DPAPI từ máy tính khác.\n\n"
                "Bạn muốn giữ lại các key máy cũ trong config.json (khuyên dùng cho USB Portable) "
                "hay xóa vĩnh viễn?"
            )
            btn_keep = box.addButton("Giữ lại cho máy khác (Mặc định)", QMessageBox.ButtonRole.AcceptRole)
            btn_purge = box.addButton("Xóa vĩnh viễn", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("Hủy", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(btn_keep)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_cancel:
                return
            drop_foreign = clicked is btn_purge

        removed = self._provider_entries.pop(row)
        if drop_foreign:
            cfg.ai._foreign_provider_key_blobs.pop(removed.id, None)
        self._persist_providers_to_config()
        self._reload_providers_table()
        self.lbl_provider_status.setStyleSheet("color: #475569;")
        self.lbl_provider_status.setText(f"Đã gỡ Provider '{removed.name}' khỏi chuỗi dự phòng.")
        self.settings_saved.emit()

    def _clear_foreign_dpapi_keys(self) -> None:
        cfg = self.settings_service.get_config()
        cnt = cfg.undecryptable_key_count
        if cnt <= 0:
            return
        reply = QMessageBox.warning(
            self,
            "Xác nhận xóa key của máy khác",
            f"Bạn có chắc muốn xóa vĩnh viễn {cnt} API Key được mã hóa DPAPI từ máy tính cũ?\n"
            "Khi cắm USB về lại máy cũ, các key này sẽ không còn tự khôi phục nữa.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        cfg.clear_foreign_secret_blobs()
        self.settings_service.save_config()
        self.reload()
        self.settings_saved.emit()

    def _test_selected_provider(self) -> None:
        row = self.tbl_providers.currentRow()
        if not (0 <= row < len(self._provider_entries)):
            self.lbl_provider_status.setStyleSheet("color: #B06000; font-weight: 600;")
            self.lbl_provider_status.setText("Vui lòng chọn 1 Provider trong danh sách để kiểm tra kết nối.")
            return
        entry = self._provider_entries[row]
        self.btn_test_selected_provider.setEnabled(False)
        self.btn_test_selected_provider.setText("Đang kiểm tra...")
        self.lbl_provider_status.setStyleSheet("color: #1B5E9E; font-weight: 600;")
        self.lbl_provider_status.setText(f"Đang kiểm tra kết nối {entry.name} ({entry.model})...")

        def _work() -> ProviderConnectionStatus:
            return self.settings_service.check_provider_api(entry, timeout_seconds=15)

        def _on_done(st: ProviderConnectionStatus) -> None:
            self.btn_test_selected_provider.setEnabled(True)
            self.btn_test_selected_provider.setText("🔌 Kiểm tra kết nối API")
            color = "#137333" if st.ok else "#C5221F"
            self.lbl_provider_status.setStyleSheet(f"color: {color}; font-weight: 600;")
            self.lbl_provider_status.setText(st.message)

        def _on_err(err: str) -> None:
            self.btn_test_selected_provider.setEnabled(True)
            self.btn_test_selected_provider.setText("🔌 Kiểm tra kết nối API")
            self.lbl_provider_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_provider_status.setText(f"Lỗi kiểm tra Provider: {err}")

        self._provider_test_slot.submit(_work, _on_done, _on_err)

    def _paste_and_validate_clipboard_keys(self) -> None:
        cb = QApplication.clipboard()
        raw_text = cb.text() if cb is not None else ""
        if not raw_text.strip():
            self.lbl_ai_status.setStyleSheet("color: #B06000; font-weight: 600;")
            self.lbl_ai_status.setText(
                "Clipboard đang trống. Hãy sao chép các API Key (AQ...., AIzaSy..., gsk_..., sk-or-...) rồi bấm lại."
            )
            return
        # Sync any unsaved Gemini keys from textbox before importing
        cfg = self.settings_service.get_config()
        cfg.ai.api_keys = parse_api_keys([*cfg.ai.api_keys, *parse_api_keys(self.txt_ai_keys.toPlainText())])
        cfg.ai.set_provider_entries(self._provider_entries)

        self.btn_paste_bulk_keys.setEnabled(False)
        self.btn_paste_bulk_keys.setText("Đang kiểm tra Clipboard...")
        self.lbl_ai_status.setStyleSheet("color: #1B5E9E; font-weight: 600;")
        self.lbl_ai_status.setText("Đang tách key & kiểm tra kết nối trực tiếp từ Clipboard...")

        # C4: only validate keys in background (save=False, apply_to_config=False); mutate & save strictly on UI thread
        def _work() -> BulkKeyImportResult:
            return self.settings_service.bulk_import_clipboard_keys(
                raw_text, validate_live=True, save=False, apply_to_config=False, timeout_seconds=15
            )

        def _on_done(res: BulkKeyImportResult) -> None:
            self.btn_paste_bulk_keys.setEnabled(True)
            self.btn_paste_bulk_keys.setText("📋 Dán && Kiểm tra hàng loạt từ Clipboard")
            cfg_now = self.settings_service.get_config()
            if res.total_added > 0:
                entries_now = cfg_now.ai.get_provider_entries()
                by_id = {e.id: e for e in entries_now}
                for pid, keys in res.added_by_provider.items():
                    if not keys:
                        continue
                    if pid == "gemini":
                        cfg_now.ai.api_keys = parse_api_keys([*cfg_now.ai.api_keys, *keys])
                    else:
                        if pid in by_id:
                            ent = by_id[pid]
                            ent.api_keys = parse_api_keys([*ent.api_keys, *keys])
                            ent.enabled = True
                        else:
                            ent = make_provider_from_preset(pid, api_keys=list(keys), enabled=True)
                            by_id[pid] = ent
                            entries_now.append(ent)
                cfg_now.ai.enabled = True
                cfg_now.ai.set_provider_entries(entries_now)
                self.settings_service.save_config()
                res.saved = True
            self.txt_ai_keys.setPlainText("\n".join(cfg_now.ai.api_keys))
            self._provider_entries = cfg_now.ai.get_provider_entries()
            self._reload_providers_table()
            color = "#137333" if res.total_added > 0 else "#B06000"
            self.lbl_ai_status.setStyleSheet(f"color: {color}; font-weight: 600;")
            self.lbl_ai_status.setText(res.format_summary_vi())
            if res.total_added > 0:
                self.settings_saved.emit()

        def _on_err(err: str) -> None:
            self.btn_paste_bulk_keys.setEnabled(True)
            self.btn_paste_bulk_keys.setText("📋 Dán && Kiểm tra hàng loạt từ Clipboard")
            self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_ai_status.setText(f"Lỗi nhập hàng loạt từ Clipboard: {err}")

        self._bulk_import_slot.submit(_work, _on_done, _on_err)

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

        if self._before_restore_hook is not None:
            if not self._before_restore_hook():
                if self._after_restore_hook is not None:
                    self._after_restore_hook()
                QMessageBox.warning(
                    self,
                    "Tác vụ nền chưa dừng hẳn",
                    "Vẫn còn luồng nền đang xử lý. Vui lòng thử lại sau vài giây.",
                )
                return

        try:
            rres = self.backup_service.restore_backup(src_path)
        except Exception as exc:
            if self._after_restore_hook is not None:
                self._after_restore_hook()
            QMessageBox.critical(self, "Lỗi khôi phục dữ liệu", str(exc))
            return

        if self._after_restore_hook is not None:
            self._after_restore_hook()
        install_wheel_guard(self)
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

    def compact_database(self, *, silent: bool = False) -> tuple[int, int] | None:
        """Run WAL checkpoint + SQLite VACUUM safely to reclaim unused DB disk space."""
        import gc

        if self._is_busy_provider is not None and self._is_busy_provider():
            if not silent:
                QMessageBox.warning(
                    self,
                    "Đang có tác vụ nền",
                    "Vui lòng đợi tác vụ Quét / OCR / Trích xuất kết thúc trước khi nén gọn CSDL.",
                )
            return None
        try:
            before_b, after_b = self.backup_service.db.compact_database()
            gc.collect()
        except Exception as exc:
            if not silent:
                QMessageBox.warning(
                    self,
                    "Không thể nén gọn CSDL",
                    f"Lỗi khi tối ưu cơ sở dữ liệu: {exc}",
                )
            return None
        if not silent:
            before_mb = before_b / (1024 * 1024)
            after_mb = after_b / (1024 * 1024)
            saved_mb = max(0.0, before_mb - after_mb)
            QMessageBox.information(
                self,
                "Đã nén gọn & tối ưu CSDL",
                f"Đã hoàn tất thu hồi dung lượng thừa trong SQLite (VACUUM + WAL checkpoint):\n\n"
                f"• Trước khi nén: {before_mb:.2f} MB\n"
                f"• Sau khi nén: {after_mb:.2f} MB\n"
                f"• Đã giải phóng: {saved_mb:.2f} MB",
            )
        return before_b, after_b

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
        worker_running = self._key_check_worker is not None and self._key_check_worker.isRunning()
        return (
            worker_running
            or self._ai_check_slot.is_loading()
            or self._discover_slot.is_loading()
            or self._bulk_import_slot.is_loading()
            or self._provider_test_slot.is_loading()
        )

    def shutdown_async(self) -> None:
        if self._key_check_worker is not None:
            self._key_check_worker.request_cancel()
            if self._key_check_worker.isRunning():
                self._key_check_worker.wait(3000)
            self._key_check_worker = None
        self._ai_check_slot.shutdown()
        self._discover_slot.shutdown()
        self._bulk_import_slot.shutdown()
        self._provider_test_slot.shutdown()
        self._crypto_slot.shutdown()

    def _export_encrypted_config_bundle(self) -> None:
        """Export portable `.pdmcfg` encrypted with Master Password off the UI thread."""
        dlg = MasterPasswordDialog(mode="export", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        password = dlg.password()
        suggested = self.settings_service.get_config().paths.base_dir / "pdm_config_portable.pdmcfg"
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Chọn nơi lưu tệp cấu hình mã hóa (.pdmcfg)",
            str(suggested),
            "Tệp cấu hình mã hóa PDM (*.pdmcfg);;JSON (*.json)",
        )
        if not dest_str:
            return
        dest_path = Path(dest_str)
        self.btn_export_encrypted_cfg.setEnabled(False)
        self.btn_import_encrypted_cfg.setEnabled(False)

        foreign_cnt = int(self.settings_service.get_config().undecryptable_key_count)

        def _work() -> Path:
            return self.settings_service.export_encrypted_config(dest_path, password)

        def _on_done(saved_path: Path) -> None:
            self.btn_export_encrypted_cfg.setEnabled(True)
            self.btn_import_encrypted_cfg.setEnabled(True)
            warn_note = (
                f"\n\n⚠ Lưu ý: Có {foreign_cnt} key DPAPI thuộc máy tính khác không thể giải mã "
                "trên máy này nên không nằm trong tệp xuất (hãy xuất từ máy gốc)."
                if foreign_cnt > 0
                else ""
            )
            QMessageBox.information(
                self,
                "Xuất cấu hình mã hóa thành công",
                f"Đã mã hóa AES-256-GCM và xuất cấu hình tại:\n{saved_path}\n\n"
                "Bạn có thể chép tệp này sang máy tính khác và nhập lại bằng Master Password."
                + warn_note,
            )

        def _on_err(err_msg: str) -> None:
            self.btn_export_encrypted_cfg.setEnabled(True)
            self.btn_import_encrypted_cfg.setEnabled(True)
            QMessageBox.critical(self, "Lỗi xuất cấu hình mã hóa", err_msg)

        self._crypto_slot.submit(_work, _on_done, _on_err)

    def _import_encrypted_config_bundle(self) -> None:
        """Import `.pdmcfg` off the UI thread and re-encrypt keys under local Windows DPAPI."""
        src_str, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn tệp cấu hình mã hóa (.pdmcfg) để nhập",
            str(self.settings_service.get_config().paths.base_dir),
            "Tệp cấu hình mã hóa PDM (*.pdmcfg *.json)",
        )
        if not src_str:
            return
        dlg = MasterPasswordDialog(mode="import", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        password = dlg.password()
        overwrite = dlg.overwrite_mode()
        confirmed_destroy = False
        if overwrite:
            cfg_cur = self.settings_service.get_config()
            local_n = len(cfg_cur.ai.api_keys) + sum(
                len(p.api_keys) for p in cfg_cur.ai.get_provider_entries()
            )
            foreign_n = int(cfg_cur.undecryptable_key_count)
            if local_n > 0 or foreign_n > 0:
                reply = QMessageBox.warning(
                    self,
                    "Xác nhận ghi đè cấu hình AI",
                    f"Chế độ Ghi đè sẽ xóa {local_n} key cục bộ và {foreign_n} key của máy khác "
                    "trên máy này trước khi nạp tệp mới.\n\nBạn có chắc muốn tiếp tục?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
                confirmed_destroy = True

        src_path = Path(src_str)
        self.btn_export_encrypted_cfg.setEnabled(False)
        self.btn_import_encrypted_cfg.setEnabled(False)

        def _work() -> dict[str, int]:
            return self.settings_service.import_encrypted_config(
                src_path,
                password,
                overwrite=overwrite,
                confirmed_destroy=confirmed_destroy,
            )

        def _on_done(summary: dict[str, int]) -> None:
            self.btn_export_encrypted_cfg.setEnabled(True)
            self.btn_import_encrypted_cfg.setEnabled(True)
            self.reload()
            self.settings_saved.emit()
            QMessageBox.information(
                self,
                "Nhập cấu hình thành công",
                f"Đã giải mã và gắn lại API Key theo Windows DPAPI cho máy tính này!\n\n"
                f"• API Key đã nạp: +{summary.get('added_keys', 0)} (tổng {summary.get('total_keys', 0)} Gemini keys)\n"
                f"• Provider ngoài: +{summary.get('added_providers', 0)} (tổng {summary.get('total_providers', 0)} providers)",
            )

        def _on_err(err_msg: str) -> None:
            self.btn_export_encrypted_cfg.setEnabled(True)
            self.btn_import_encrypted_cfg.setEnabled(True)
            QMessageBox.critical(self, "Lỗi nhập cấu hình mã hóa", err_msg)

        self._crypto_slot.submit(_work, _on_done, _on_err)

    def _refresh_key_quota_table(self) -> None:
        """Populate Per-Key Quota & Status table for 100% of pasted Gemini keys + configured external provider keys."""
        tracker = get_quota_tracker()
        gemini_keys = parse_api_keys(self.txt_ai_keys.toPlainText())
        cfg_preview = self.settings_service.get_config().ai
        entries: list[KeyQuotaEntry] = []
        for k in gemini_keys:
            entries.append(tracker.get_snapshot("gemini", "Google Gemini", k))
        for p_ent in self._provider_entries:
            if not p_ent.requires_api_key and not p_ent.api_keys:
                entries.append(tracker.get_snapshot(p_ent.id, p_ent.name, ""))
            else:
                for k in parse_api_keys(p_ent.api_keys):
                    entries.append(tracker.get_snapshot(p_ent.id, p_ent.name, k))
        del cfg_preview

        self.tbl_key_quota.setUpdatesEnabled(False)
        try:
            self.tbl_key_quota.setRowCount(len(entries))
            for r, ent in enumerate(entries):
                self._set_quota_table_row(r, ent)
        finally:
            self.tbl_key_quota.setUpdatesEnabled(True)

    def _set_quota_table_row(self, row: int, ent: KeyQuotaEntry) -> None:
        if row < 0 or row >= self.tbl_key_quota.rowCount():
            return
        vals = [
            f"#{row + 1} | {ent.masked_key}",
            ent.provider_name,
            ent.status,
            str(ent.calls_today),
            ent.format_quota_remaining(),
            ent.last_error or "—",
        ]
        for c, val in enumerate(vals):
            it = self.tbl_key_quota.item(row, c)
            if it is None:
                it = QTableWidgetItem(val)
                self.tbl_key_quota.setItem(row, c, it)
            elif it.text() != val:
                it.setText(val)
            it.setToolTip(val)
            if c == 2:
                if ent.status in (STATUS_READY, STATUS_READY_VISION, STATUS_PROXY_READY):
                    it.setForeground(Qt.GlobalColor.darkGreen)
                elif ent.status in (STATUS_RATE_LIMITED, STATUS_READY_TEXT_ONLY):
                    it.setForeground(Qt.GlobalColor.darkYellow)
                elif ent.status in (STATUS_ERROR, STATUS_BILLING_REQUIRED):
                    it.setForeground(Qt.GlobalColor.red)

    def _reset_quota_counters(self) -> None:
        get_quota_tracker().reset_daily_counters()
        self._refresh_key_quota_table()
        self.lbl_quota_progress.setStyleSheet("color: #137333; font-size: 8.5pt; font-weight: 600;")
        self.lbl_quota_progress.setText("Đã đặt lại bộ đếm Quota & trạng thái lỗi về 0.")

    def start_check_all_keys(
        self,
        *,
        check_fn: KeyCheckFn | None = None,
        timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    ) -> ApiKeyCheckWorker | None:
        """Validate 100% of pasted Gemini & external provider keys in background QThread (4 workers, non-blocking)."""
        if self._key_check_worker is not None and self._key_check_worker.isRunning():
            self._key_check_worker.request_cancel()
            self._key_check_worker.wait(2000)

        targets = build_key_check_targets(
            self.txt_ai_keys.toPlainText(),
            self._provider_entries,
        )
        if self.tbl_key_quota.rowCount() != len(targets):
            self._refresh_key_quota_table()
        if not targets:
            self.lbl_quota_progress.setStyleSheet("color: #B06000; font-size: 8.5pt; font-weight: 600;")
            self.lbl_quota_progress.setText("Chưa có API Key nào để kiểm tra.")
            self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            self.lbl_ai_status.setText("Chưa nhập API Key nào.")
            return None

        total = len(targets)
        self.tbl_key_quota.setUpdatesEnabled(False)
        try:
            for r in range(min(total, self.tbl_key_quota.rowCount())):
                st_item = self.tbl_key_quota.item(r, 2)
                if st_item is not None:
                    st_item.setText(STATUS_CHECKING)
        finally:
            self.tbl_key_quota.setUpdatesEnabled(True)

        self.btn_check_all_keys.setEnabled(False)
        self.btn_check_all_keys.setText(f"Đang kiểm tra 0/{total}...")
        self.btn_check_ai.setEnabled(False)
        self.lbl_quota_progress.setStyleSheet("color: #1B5E9E; font-size: 8.5pt; font-weight: 600;")
        self.lbl_quota_progress.setText(f"Đang kiểm tra song song {total} API Key (4 luồng nền)...")

        model = self.cmb_ai_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        routing_mode = str(self.cmb_ai_routing_mode.currentData() or AUTO_MODEL_ROUTING_MODE)
        worker = ApiKeyCheckWorker(
            targets,
            gemini_model=model,
            model_routing_mode=routing_mode,
            timeout_seconds=timeout_seconds,
            max_workers=4,
            check_fn=check_fn,
            parent=self,
        )
        self._key_check_worker = worker
        done_counter = {"n": 0, "ok": 0}

        def _on_key_checked(outcome: KeyCheckOutcome) -> None:
            done_counter["n"] += 1
            if outcome.ok:
                done_counter["ok"] += 1
            ent = get_quota_tracker().get_snapshot(
                outcome.provider_id, outcome.provider_name, outcome.api_key
            )
            self._set_quota_table_row(outcome.row_index, ent)
            self.btn_check_all_keys.setText(f"Đang kiểm tra {done_counter['n']}/{total}...")
            self.lbl_quota_progress.setText(
                f"Đã kiểm tra {done_counter['n']}/{total} key ({done_counter['ok']} sẵn sàng)..."
            )

        def _on_summary(outcomes: list[KeyCheckOutcome]) -> None:
            self.btn_check_all_keys.setEnabled(True)
            self.btn_check_all_keys.setText("🔍 Kiểm tra toàn bộ Key")
            self.btn_check_ai.setEnabled(True)
            self.btn_check_ai.setText("Kiểm tra kết nối API")
            ok_cnt = sum(1 for o in outcomes if o.ok)
            rl_cnt = sum(1 for o in outcomes if o.status_label == STATUS_RATE_LIMITED)
            err_cnt = len(outcomes) - ok_cnt - rl_cnt
            color = "#137333" if ok_cnt > 0 else "#C5221F"
            self.lbl_quota_progress.setStyleSheet(f"color: {color}; font-size: 8.5pt; font-weight: 600;")
            self.lbl_quota_progress.setText(
                f"Hoàn tất {len(outcomes)} key: {ok_cnt} Sẵn sàng | {rl_cnt} Hết quota (429) | {err_cnt} Lỗi."
            )
            first_ok = next((o for o in outcomes if o.ok), None)
            if first_ok is not None:
                self.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
                self.lbl_ai_status.setText(
                    f"Sẵn sàng {ok_cnt}/{len(outcomes)} API Key ({first_ok.provider_name} — {first_ok.model or model})."
                )
                self.ai_check_finished.emit(
                    GeminiConnectionStatus(
                        ok=True,
                        message=first_ok.message,
                        model=first_ok.model or model,
                        keys_tested=len(outcomes),
                        working_key_index=first_ok.row_index + 1,
                    )
                )
            else:
                first_err = outcomes[0].message if outcomes else "Không kết nối được API Key nào."
                self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
                self.lbl_ai_status.setText(first_err)
                self.ai_check_finished.emit(
                    GeminiConnectionStatus(
                        ok=False,
                        message=first_err,
                        model=model,
                        keys_tested=len(outcomes),
                    )
                )
            self.all_keys_checked.emit(outcomes)

        worker.key_checked.connect(_on_key_checked)
        worker.summary_ready.connect(_on_summary)
        worker.start()
        return worker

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
        model = self.cmb_ai_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        routing_mode = str(self.cmb_ai_routing_mode.currentData() or AUTO_MODEL_ROUTING_MODE)
        self.btn_check_ai.setEnabled(False)
        self.btn_check_ai.setText("Đang kiểm tra...")
        self.lbl_ai_status.setStyleSheet("color: #1B5E9E; font-weight: 600;")
        self.lbl_ai_status.setText(
            f"Đang kiểm tra kết nối Google AI Studio với {model} (tối đa {API_TEST_TIMEOUT_SECONDS}s, "
            "tự động dự phòng nếu model bị hạn chế)..."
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
                if "aistudio.google.com/apikey" not in msg:
                    msg = f"{msg} — {build_vertex_key_guidance_vi()}"
            self.lbl_ai_status.setText(msg)
            self.ai_check_finished.emit(st)

        def _on_err(err_msg: str) -> None:
            self.btn_check_ai.setEnabled(True)
            self.btn_check_ai.setText("Kiểm tra kết nối API")
            self.lbl_ai_status.setStyleSheet("color: #C5221F; font-weight: 600;")
            if "aistudio.google.com/apikey" not in err_msg:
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
        cfg.ai.route_non_admin_text_to_vision = self.chk_route_non_admin_vision.isChecked()
        cfg.ai.use_community_free_proxy = self.chk_use_free_proxy.isChecked()
        cfg.ai.strict_local_only = self.chk_strict_local_only.isChecked()
        cfg.ai.offline_policy = str(
            self.cmb_offline_policy.currentData() or OFFLINE_POLICY_DEFER_AI
        )
        cfg.ai.model_routing_mode = str(
            self.cmb_ai_routing_mode.currentData() or AUTO_MODEL_ROUTING_MODE
        )
        cfg.ai.model = self.cmb_ai_model.currentText().strip() or DEFAULT_GEMINI_MODEL
        cfg.ai.request_delay_seconds = float(self.spin_ai_delay.value())
        cfg.ai.api_keys = parse_api_keys(self.txt_ai_keys.toPlainText())
        cfg.ai.set_provider_entries(self._provider_entries)
        cfg.automation.watch_enabled = self.chk_watch_enabled.isChecked()
        cfg.watcher.watch_scan_folders = self.chk_watch_scan_folders.isChecked()
        cfg.watcher.popup_on_new_docs = self.chk_popup_new_docs.isChecked()
        cfg.automation.polling_interval_seconds = float(self.spin_watch_poll_seconds.value())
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
        cfg.auto_link_references_on_scan = self.chk_auto_link_references.isChecked()
        cfg.watcher.skip_online_only_files = self.chk_skip_online_only.isChecked()
        self.settings_service.save_config()
        self._refresh_key_quota_table()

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

    def _on_auto_start_windows_toggled(self, checked: bool) -> None:
        ok, msg = set_windows_autostart(bool(checked), start_minimized=True)
        if not ok:
            self.chk_auto_start_windows.blockSignals(True)
            self.chk_auto_start_windows.setChecked(is_windows_autostart_enabled())
            self.chk_auto_start_windows.blockSignals(False)
            QMessageBox.warning(self, "Tự khởi động cùng Windows", msg)

    def _sync_windows_context_menu_ui(self) -> None:
        installed = is_windows_context_menu_installed()
        if installed:
            self.btn_toggle_win_context_menu.setText("✓ Gỡ khỏi menu chuột phải Windows Explorer")
            self.lbl_win_context_menu_status.setText(
                "Đang bật: chuột phải vào thư mục hoặc chọn nhiều file PDF trong Windows Explorer "
                "→ chọn 'PDF Document Manager — Trích xuất lại & Đề xuất đổi tên...'."
            )
            self.lbl_win_context_menu_status.setStyleSheet("color: #166534; font-size: 8.5pt;")
        else:
            self.btn_toggle_win_context_menu.setText("🖱️ Gắn vào menu chuột phải Windows Explorer")
            self.lbl_win_context_menu_status.setText(
                "Chưa bật (không cần quyền Admin — chỉ ghi cho người dùng hiện tại HKCU)."
            )
            self.lbl_win_context_menu_status.setStyleSheet("color: #475569; font-size: 8.5pt;")

    def _toggle_windows_context_menu(self) -> None:
        if is_windows_context_menu_installed():
            ok, msg = uninstall_windows_context_menu()
            if ok:
                self.settings_service.set_ui_setting("win_context_menu_opt_out", True)
        else:
            ok, msg = install_windows_context_menu()
            if ok:
                self.settings_service.set_ui_setting("win_context_menu_opt_out", False)
        self._sync_windows_context_menu_ui()
        if ok:
            QMessageBox.information(self, "Menu chuột phải Windows Explorer", msg)
        else:
            QMessageBox.warning(self, "Menu chuột phải Windows Explorer", msg)
