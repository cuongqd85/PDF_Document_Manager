"""Main Application Window coordinating all 7 Vietnamese UI screens, QThreadPool async tab loading, and 300ms progress coalescing."""

from __future__ import annotations

import ctypes
import gc
import sys
import threading
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QFont,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QStatusBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.document_service import (
    DocumentService,
    RenamePreviewItem,
)
from pdf_doc_manager.application.excel_export_service import ExcelExportService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.folder_watcher_service import (
    FolderWatcherService,
    WatchedFileEventResult,
)
from pdf_doc_manager.application.network_watcher import (
    NetworkQueueStatusSnapshot,
    NetworkRecoveryWatcher,
    QueueDrainResult,
)
from pdf_doc_manager.application.notification_service import (
    CompletionAlertPayload,
    NotificationService,
    ProjectNotificationItem,
    describe_document_for_notification,
    QuotaExhaustedPayload,
    QuotaKeySwitchPayload,
    build_project_notifications,
    get_default_notification_service,
    scan_overdue_sla_notifications,
)
from pdf_doc_manager.application.duplicate_service import (
    DuplicateCleanupResult,
    DuplicateService,
    format_bytes_human,
)
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.search_service import SearchService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.application.stats_service import DashboardStats, StatsService
from pdf_doc_manager.config import RENAME_MODE_MANUAL, AiProviderEntry, AppConfig, detect_project_root
from pdf_doc_manager.constants import (
    APP_NAME,
    APP_VERSION,
    REPLY_STATUS_OVERDUE,
)
from pdf_doc_manager.core.updater import cleanup_stale_update_artifacts
from pdf_doc_manager.infrastructure.ai.ollama_discovery import (
    discover_local_ollama_vision_model,
)
from pdf_doc_manager.infrastructure.concurrency import (
    SharedWorkerPoolManager,
    get_default_pool_manager,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.ui.views.dashboard_view import DashboardView
from pdf_doc_manager.ui.widgets.job_progress_panel import JobProgressPanel
from pdf_doc_manager.ui.widgets.notification_drawer import (
    ProjectNotificationCenterDrawer,
)
from pdf_doc_manager.ui.widgets.pdf_viewer import (
    MAX_PDF_PAGE_CACHE_SIZE,
    LruPdfPageImageCache,
)
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import (
    UiTaskSlot,
    wait_ui_thread_pool_done,
)
from pdf_doc_manager.ui.workers.job_manager import (
    JobProgressSnapshot,
    JobRequest,
    JobType,
    UiJobManager,
)

PROGRESS_COALESCE_INTERVAL_MS = 300


def build_app_tray_icon() -> QIcon:
    """Create a crisp 32x32 programmatic badge icon for window titlebar and Windows System Tray."""
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(QColor("#1B3A5C"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(1, 1, 30, 30, 7, 7)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI", 8, QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "PDF")
    painter.end()
    return QIcon(pix)


class _OllamaDiscoveryBridge(QObject):
    """QApplication-parented bridge ensuring background Ollama probes never touch deleted QObjects (D5)."""

    discovered = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)


class MainWindow(QMainWindow):
    """Primary Windows Desktop window for PDF Document Manager (100% Vietnamese)."""

    _watched_file_signal = Signal(object)
    watcher_batch_completed = Signal(list)
    _completion_alert_signal = Signal(object)
    _quota_key_switch_signal = Signal(object)
    _quota_exhausted_signal = Signal(object)
    _project_notifications_signal = Signal(list)
    _ai_queue_status_signal = Signal(object)
    _ai_queue_drained_signal = Signal(object)

    IDX_DASHBOARD = 0
    IDX_DOCUMENTS = 1
    IDX_SEARCH = 1  # Merged into Danh mục văn bản (unified FTS5 + metadata filter bar)
    IDX_REVIEW = 2
    IDX_RENAME = 3
    IDX_FOLDERS = 4
    IDX_STATS = 5
    IDX_SETTINGS = 6

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        *,
        notification_service: NotificationService | None = None,
        pool_manager: SharedWorkerPoolManager | None = None,
        close_db_on_exit: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.config = config
        self.pool_manager = pool_manager or get_default_pool_manager()
        self._close_db_on_exit = bool(close_db_on_exit)
        self._bg_shutdown_done = False
        self.notification_service = (
            notification_service
            if notification_service is not None
            else get_default_notification_service()
        )
        self._multi_key_onboarding_shown = False
        self._last_tray_alert_kind = "completion"
        self._last_tray_project_alert: ProjectNotificationItem | None = None
        self._tray_toast_history: list[tuple[str, str]] = []
        self._active_folder_scope_id: int | None = None
        self._active_folder_scope_ids: list[int] = []
        self._active_project_scope_label: str | None = None
        self._job_started_perf: float | None = None

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self._app_icon = build_app_tray_icon()
        self.setWindowIcon(self._app_icon)
        self._force_quit = False
        self._tray_enabled_active = False
        self._kpi_slot = UiTaskSlot(self)
        self._dirty_tabs: set[int] = {
            self.IDX_DASHBOARD,
            self.IDX_DOCUMENTS,
            self.IDX_REVIEW,
            self.IDX_RENAME,
            self.IDX_FOLDERS,
            self.IDX_STATS,
            self.IDX_SETTINGS,
        }
        self._pending_progress_snap: JobProgressSnapshot | None = None
        self._pending_log_lines: list[str] = []
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(PROGRESS_COALESCE_INTERVAL_MS)
        self._progress_timer.timeout.connect(self._flush_job_progress)

        self.resize(1366, 768)
        self.setMinimumSize(1100, 680)

        # Application Services
        self.doc_service = DocumentService(db)
        self.duplicate_service = DuplicateService(db)
        self.review_service = ReviewService(db)
        self.reference_linker = ReferenceLinker(db)
        self.search_service = SearchService(db)
        self.stats_service = StatsService(db)
        self.folder_service = FolderService(db)
        self.settings_service = SettingsService(db, config)
        self.backup_service = BackupService(db, config)
        self.excel_export_service = ExcelExportService(db)
        self.job_manager = UiJobManager(db, config, parent=self)
        self.folder_watcher = FolderWatcherService(
            db,
            config,
            notification_service=self.notification_service,
        )
        self.network_watcher = NetworkRecoveryWatcher(
            db,
            config,
            notification_service=self.notification_service,
            suppress_cb=self.folder_watcher._suppress_path,
        )
        self.folder_watcher.network_watcher = self.network_watcher
        self._ai_drain_slot = UiTaskSlot(self)
        self.folder_watcher.add_listener(self._watched_file_signal.emit)
        self.folder_watcher.watcher_batch_completed.connect(
            self.watcher_batch_completed.emit
        )
        self.network_watcher.status_changed.connect(self._ai_queue_status_signal.emit)
        self.network_watcher.queue_drained.connect(self._ai_queue_drained_signal.emit)
        self.notification_service.completion_notified.connect(
            self._completion_alert_signal.emit
        )
        self.notification_service.api_key_rotated.connect(
            self._quota_key_switch_signal.emit
        )
        self.notification_service.all_api_keys_exhausted.connect(
            self._quota_exhausted_signal.emit
        )
        self.notification_service.project_notifications_emitted.connect(
            self._project_notifications_signal.emit
        )
        self.pdf_page_cache = LruPdfPageImageCache(MAX_PDF_PAGE_CACHE_SIZE)
        self._pending_rename_recommendations: list[RenamePreviewItem] = []
        self.auto_popup_rename_on_new: bool = False
        self._ollama_probe_bridge = _OllamaDiscoveryBridge(QApplication.instance())
        self._ollama_probe_bridge.discovered.connect(self._on_ollama_vision_discovered)
        self._ollama_probed_once = False
        self._ollama_probe_timer = QTimer(self)
        self._ollama_probe_timer.setSingleShot(True)
        self._ollama_probe_timer.setInterval(150)

        # Central layout: TopHeader -> Body (Sidebar + Stacked) -> JobProgressPanel
        central = QWidget()
        self.setCentralWidget(central)
        main_v = QVBoxLayout(central)
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.setSpacing(0)

        # 1. Header bar (with prominent Project / Folder Filter Selector & Notification Center Bell)
        header = QFrame()
        header.setObjectName("TopHeader")
        header.setFixedHeight(52)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(14, 6, 14, 6)
        hl.setSpacing(10)

        lbl_app = QLabel("PDF DOCUMENT MANAGER")
        lbl_app.setObjectName("AppTitle")

        lbl_scope = QLabel("Dự án:")
        lbl_scope.setStyleSheet("color: #CBD5E1; font-weight: 600;")
        self.cmb_project_scope = QComboBox()
        self.cmb_project_scope.setObjectName("ProjectScopeSelector")
        self.cmb_project_scope.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cmb_project_scope.setMinimumContentsLength(12)
        self.cmb_project_scope.setMinimumWidth(140)
        self.cmb_project_scope.setMaximumWidth(190)
        self.cmb_project_scope.setToolTip(
            "Lọc nhanh toàn bộ Dashboard, Danh mục, Review & Đổi tên theo Dự án / Thư mục (không cần quét lại file)"
        )
        self.cmb_project_scope.addItem("📁 Tất cả dự án", None)

        self.txt_global_search = QLineEdit()
        self.txt_global_search.setClearButtonEnabled(True)
        self.txt_global_search.setPlaceholderText("Tìm Số VB / Nội dung (Ctrl+K)...")
        self.txt_global_search.setMinimumWidth(145)
        self.txt_global_search.setMaximumWidth(200)

        self.btn_notification_center = QPushButton("🔔 Thông báo (0)")
        self.btn_notification_center.setObjectName("NotificationCenterButton")
        self.btn_notification_center.setToolTip(
            "Mở Trung tâm Thông báo theo Dự án (nhóm riêng từng dự án / thư mục)"
        )
        self.btn_notification_center.setStyleSheet(
            "QPushButton#NotificationCenterButton {"
            "  background-color: #1E4E79; color: #FFFFFF; border: 1px solid #3B82F6; "
            "  border-radius: 5px; padding: 4px 10px; font-weight: 600;"
            "}"
            "QPushButton#NotificationCenterButton:hover { background-color: #2563EB; }"
        )

        self.lbl_header_status = QLabel("Offline | Sẵn sàng")
        self.lbl_header_status.setObjectName("HeaderStatus")

        # v1.3.0 Live Offline AI Deferred Queue Status Pill + Manual Drain Button
        self.lbl_ai_queue_pill = QLabel("")
        self.lbl_ai_queue_pill.setObjectName("AiQueueStatusPill")
        self.lbl_ai_queue_pill.setStyleSheet(
            "QLabel#AiQueueStatusPill {"
            "  background-color: #FEF3C7; color: #92400E; border: 1px solid #F59E0B;"
            "  border-radius: 10px; padding: 3px 10px; font-weight: 700; font-size: 9pt;"
            "}"
        )
        self.lbl_ai_queue_pill.setVisible(False)

        self.btn_drain_ai_queue = QPushButton("⚡ Xử lý hàng đợi AI ngay")
        self.btn_drain_ai_queue.setObjectName("DrainAiQueueButton")
        self.btn_drain_ai_queue.setToolTip(
            "Kiểm tra mạng và xử lý ngay toàn bộ văn bản đang chờ AI trong hàng đợi"
        )
        self.btn_drain_ai_queue.setStyleSheet(
            "QPushButton#DrainAiQueueButton {"
            "  background-color: #D97706; color: #FFFFFF; border: none;"
            "  border-radius: 5px; padding: 4px 10px; font-weight: 600;"
            "}"
            "QPushButton#DrainAiQueueButton:hover { background-color: #B45309; }"
        )
        self.btn_drain_ai_queue.setVisible(False)

        hl.addWidget(lbl_app)
        hl.addSpacing(8)
        hl.addWidget(lbl_scope)
        hl.addWidget(self.cmb_project_scope)
        hl.addStretch(1)
        hl.addWidget(self.lbl_ai_queue_pill)
        hl.addWidget(self.btn_drain_ai_queue)
        hl.addWidget(self.txt_global_search)
        hl.addWidget(self.btn_notification_center)
        hl.addWidget(self.lbl_header_status)
        main_v.addWidget(header)

        # 1A. Global Quota Exhausted Alert Banner (shown when all Gemini API keys hit HTTP 429)
        self.quota_alert_banner = QFrame()
        self.quota_alert_banner.setObjectName("QuotaAlertBanner")
        self.quota_alert_banner.setStyleSheet(
            "QFrame#QuotaAlertBanner {"
            "  background-color: #FEF2F2; border-bottom: 1px solid #DC2626;"
            "}"
        )
        qb_l = QHBoxLayout(self.quota_alert_banner)
        qb_l.setContentsMargins(14, 6, 14, 6)
        qb_l.setSpacing(10)
        self.lbl_quota_alert = QLabel("")
        self.lbl_quota_alert.setWordWrap(True)
        self.lbl_quota_alert.setStyleSheet("color: #991B1B; font-weight: 600;")
        self.btn_add_api_keys = QPushButton("Nạp thêm API Key")
        self.btn_add_api_keys.setProperty("primary", True)
        self.btn_quota_guide = QPushButton("Hướng dẫn Multi-Key")
        self.btn_dismiss_quota_alert = QPushButton("Đóng")
        qb_l.addWidget(self.lbl_quota_alert, 1)
        qb_l.addWidget(self.btn_add_api_keys)
        qb_l.addWidget(self.btn_quota_guide)
        qb_l.addWidget(self.btn_dismiss_quota_alert)
        self.quota_alert_banner.setVisible(False)
        main_v.addWidget(self.quota_alert_banner)

        # 1B. Global 1-click Rename Recommendation Banner (shown when new non-standard files arrive)
        self.watcher_recommend_banner = QFrame()
        self.watcher_recommend_banner.setObjectName("WatcherRecommendBanner")
        self.watcher_recommend_banner.setStyleSheet(
            "QFrame#WatcherRecommendBanner {"
            "  background-color: #FFFBEB; border-bottom: 1px solid #F59E0B;"
            "}"
        )
        wb_l = QHBoxLayout(self.watcher_recommend_banner)
        wb_l.setContentsMargins(14, 6, 14, 6)
        wb_l.setSpacing(10)
        self.lbl_watcher_recommend = QLabel("")
        self.lbl_watcher_recommend.setWordWrap(True)
        self.lbl_watcher_recommend.setStyleSheet("color: #92400E; font-weight: 600;")
        self.btn_open_rename_recommend = QPushButton("Kiến nghị đổi tên ngay")
        self.btn_open_rename_recommend.setProperty("primary", True)
        self.btn_dismiss_rename_recommend = QPushButton("Bỏ qua")
        wb_l.addWidget(self.lbl_watcher_recommend, 1)
        wb_l.addWidget(self.btn_open_rename_recommend)
        wb_l.addWidget(self.btn_dismiss_rename_recommend)
        self.watcher_recommend_banner.setVisible(False)
        main_v.addWidget(self.watcher_recommend_banner)

        # 2. Body: Sidebar + Stack
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(196)
        sl = QVBoxLayout(sidebar)
        sl.setContentsMargins(0, 10, 0, 10)
        sl.setSpacing(4)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        nav_defs = [
            (self.IDX_DASHBOARD, "DASHBOARD"),
            (self.IDX_DOCUMENTS, "DANH MỤC VĂN BẢN"),
            (self.IDX_REVIEW, "REVIEW && LIÊN KẾT VB"),
            (self.IDX_RENAME, "ĐỔI TÊN && LƯU TRỮ"),
            (self.IDX_FOLDERS, "THƯ MỤC QUÉT"),
            (self.IDX_STATS, "THỐNG KÊ"),
            (self.IDX_SETTINGS, "CÀI ĐẶT"),
        ]
        self.nav_buttons: dict[int, QPushButton] = {}
        for idx, text in nav_defs:
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setProperty("navItem", True)
            self.nav_group.addButton(btn, idx)
            sl.addWidget(btn)
            self.nav_buttons[idx] = btn
        sl.addStretch(1)
        self.btn_about = QPushButton("GIỚI THIỆU / BẢN QUYỀN")
        self.btn_about.setProperty("navItem", True)
        self.btn_about.clicked.connect(self.show_about_dialog)
        sl.addWidget(self.btn_about)
        body.addWidget(sidebar)

        # Lazy View Instantiation: construct ONLY DashboardView at startup; build other tabs on first click!
        self.stack = QStackedWidget()
        self.dashboard_view = DashboardView(self.stats_service)
        self._instantiated_views: dict[int, QWidget] = {
            self.IDX_DASHBOARD: self.dashboard_view,
        }
        self._lazy_placeholders: dict[int, QWidget] = {}
        self.stack.addWidget(self.dashboard_view)
        for lazy_idx in (
            self.IDX_DOCUMENTS,
            self.IDX_REVIEW,
            self.IDX_RENAME,
            self.IDX_FOLDERS,
            self.IDX_STATS,
            self.IDX_SETTINGS,
        ):
            ph = QWidget()
            self._lazy_placeholders[lazy_idx] = ph
            self.stack.addWidget(ph)

        body.addWidget(self.stack, 1)

        # Collapsible right-side Project Notification Center Drawer
        self.notification_drawer = ProjectNotificationCenterDrawer(self)
        self.notification_drawer.setVisible(False)
        body.addWidget(self.notification_drawer)

        main_v.addLayout(body, 1)

        # 3. Bottom Job Progress Panel
        self.job_panel = JobProgressPanel()
        main_v.addWidget(self.job_panel)

        # 4. Status Bar
        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.lbl_status_summary = QLabel("Tổng số văn bản: 0 | OCR: 0 | Cần rà soát: 0 | Trạng thái: Sẵn sàng")
        self.status_bar.addWidget(self.lbl_status_summary, 1)

        # Ctrl+K shortcut for global search
        self.shortcut_search = QShortcut(QKeySequence("Ctrl+K"), self)
        self.shortcut_search.activated.connect(self.txt_global_search.setFocus)

        self._init_system_tray()
        self._wire_signals()
        install_wheel_guard(self)
        try:
            repaired_cnt = self.doc_service.doc_repo.repair_orphaned_metadata_from_traces()
            if repaired_cnt > 0:
                self.statusBar().showMessage(
                    f"✅ Đã tự động khôi phục dữ liệu trích xuất cho {repaired_cnt} văn bản từ nhật ký AI.",
                    8000,
                )
        except Exception:
            pass
        self.refresh_project_scope_options()
        self._load_persisted_notifications()
        self.apply_ai_queue_status(self.network_watcher.get_status_snapshot())
        self.stack.setCurrentIndex(self.IDX_DASHBOARD)
        self.nav_buttons[self.IDX_DASHBOARD].setChecked(True)
        self.refresh_all_data()
        if self.config.automation.watch_enabled:
            self.folder_watcher.start()
        self.network_watcher.start()
        app_inst = QApplication.instance()
        if app_inst is not None:
            app_inst.aboutToQuit.connect(self._shutdown_background)
        self._schedule_post_startup_maintenance()
        QTimer.singleShot(600, self._sync_windows_context_menu_startup)

    def _sync_windows_context_menu_startup(self) -> None:
        """Auto-register or refresh HKCU Explorer right-click menu & autostart path in frozen builds."""
        try:
            from pdf_doc_manager.infrastructure.watcher.win_context_menu import (
                sync_windows_autostart_path_if_enabled,
                sync_windows_context_menu_if_needed,
            )

            opted_out = bool(
                self.settings_service.get_ui_setting("win_context_menu_opt_out", False)
            )
            sync_windows_context_menu_if_needed(opted_out=opted_out)
            sync_windows_autostart_path_if_enabled()
        except Exception:
            pass

    def _replace_stack_placeholder(self, index: int, widget: QWidget) -> None:
        old = self.stack.widget(index)
        if old is not None:
            self.stack.removeWidget(old)
            old.deleteLater()
        self.stack.insertWidget(index, widget)
        self._lazy_placeholders.pop(index, None)
        self._instantiated_views[index] = widget

    def _ensure_view(self, index: int) -> QWidget:
        """Lazily instantiate a tab view on first navigation or property access."""
        existing = self._instantiated_views.get(index)
        if existing is not None:
            return existing

        scope_fids = list(self._active_folder_scope_ids) or None
        if index == self.IDX_DOCUMENTS:
            from pdf_doc_manager.ui.views.documents_view import DocumentsView

            view = DocumentsView(
                self.doc_service,
                page_cache=self.pdf_page_cache,
                duplicate_service=self.duplicate_service,
            )
            view.document_activated.connect(lambda did: self.open_document_detail(did, 1))
            view.ocr_requested.connect(self._enqueue_ocr_batch)
            view.extract_requested.connect(self._enqueue_extract_batch)
            view.high_dpi_ai_extract_requested.connect(
                lambda ids: self._enqueue_ai_extract_batch(ids, high_dpi_full_page=True)
            )
            view.adhoc_rename_requested.connect(self.open_adhoc_rename_for_paths)
            view.delete_requested.connect(self._delete_documents)
            view.rename_requested.connect(self._on_rename_documents_requested)
            view.summarize_requested.connect(self._enqueue_summarize_batch)
            view.requeue_ai_requested.connect(self._on_requeue_documents_for_ai)
            view.open_rename_recommendation_requested.connect(
                self.open_rename_recommendation_dialog
            )
            view.dismiss_rename_recommendation_requested.connect(
                self.dismiss_rename_recommendations
            )
            view.export_excel_requested.connect(self._open_export_excel_dialog)
            view.open_duplicates_requested.connect(self.open_duplicate_manager_dialog)
            view.status_message.connect(lambda msg: self.statusBar().showMessage(msg, 5000))
            view.set_scope_folder_ids(scope_fids)
            if self._pending_rename_recommendations:
                view.set_rename_recommendations(self._pending_rename_recommendations)
            self._replace_stack_placeholder(index, view)
            return view

        if index == self.IDX_REVIEW:
            from pdf_doc_manager.ui.views.review_view import ReviewView

            view = ReviewView(
                self.doc_service,
                self.review_service,
                self.settings_service.list_projects,
                page_cache=self.pdf_page_cache,
                reference_linker=self.reference_linker,
            )
            view.review_updated.connect(self._on_data_mutated)
            view.extract_requested.connect(lambda did: self._enqueue_extract_batch([did]))
            view.ai_extract_requested.connect(self._enqueue_ai_extract_batch)
            view.high_dpi_ai_extract_requested.connect(
                lambda ids: self._enqueue_ai_extract_batch(ids, high_dpi_full_page=True)
            )
            view.adhoc_rename_requested.connect(self.open_adhoc_rename_for_paths)
            view.summarize_requested.connect(self._enqueue_summarize_batch)
            view.status_message.connect(lambda msg: self.statusBar().showMessage(msg, 5000))
            view.set_scope_folder_ids(scope_fids)
            self._replace_stack_placeholder(index, view)
            return view

        if index == self.IDX_RENAME:
            from pdf_doc_manager.ui.views.rename_view import RenameView

            view = RenameView(
                self.doc_service,
                self.settings_service,
                suppress_cb=self.folder_watcher._suppress_path,
                page_cache=self.pdf_page_cache,
            )
            view.files_updated.connect(self._on_data_mutated)
            view.rescan_names_requested.connect(self._on_rename_rescan_requested)
            view.set_scope_folder_ids(scope_fids)
            self._replace_stack_placeholder(index, view)
            return view

        if index == self.IDX_FOLDERS:
            from pdf_doc_manager.ui.views.folders_view import FoldersView

            view = FoldersView(self.folder_service)
            view.scan_folder_requested.connect(self._enqueue_scan_folder)
            view.extract_folder_requested.connect(self._enqueue_extract_folder)
            view.retry_failed_requested.connect(self._enqueue_retry_failed)
            view.folders_changed.connect(self._on_data_mutated)
            self._replace_stack_placeholder(index, view)
            return view

        if index == self.IDX_STATS:
            from pdf_doc_manager.ui.views.statistics_view import StatisticsView

            view = StatisticsView(self.stats_service)
            view.stats_loaded.connect(self._apply_status_bar_stats)
            view.drill_down_requested.connect(self._open_catalog_with_preset)
            view.set_scope_folder_ids(scope_fids)
            self._replace_stack_placeholder(index, view)
            return view

        if index == self.IDX_SETTINGS:
            from pdf_doc_manager.ui.views.settings_view import SettingsView

            view = SettingsView(
                self.settings_service,
                backup_service=self.backup_service,
                is_busy_provider=self.job_manager.is_busy,
                before_restore_hook=self._prepare_for_database_restore,
                after_restore_hook=self._resume_after_database_restore,
            )
            view.settings_saved.connect(self._on_settings_saved)
            view.projects_changed.connect(self._on_data_mutated)
            view.database_restored.connect(self._on_database_restored)
            view.open_rename_tab_requested.connect(
                lambda: self.navigate_to(self.IDX_RENAME)
            )
            view.restart_for_update_requested.connect(self.quit_application)
            self._replace_stack_placeholder(index, view)
            return view

        return self.dashboard_view

    @property
    def documents_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_DOCUMENTS)

    @property
    def search_view(self):  # type: ignore[no-untyped-def]
        """Backward-compatible alias pointing to unified Danh mục văn bản (FTS5 + metadata)."""
        return self._ensure_view(self.IDX_DOCUMENTS)

    @property
    def review_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_REVIEW)

    @property
    def rename_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_RENAME)

    @property
    def folders_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_FOLDERS)

    @property
    def statistics_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_STATS)

    @property
    def settings_view(self):  # type: ignore[no-untyped-def]
        return self._ensure_view(self.IDX_SETTINGS)

    def is_ui_loading(self) -> bool:
        """Return True while any instantiated QThreadPool tab query, API check, or PDF render is in flight."""
        if self._kpi_slot.is_loading() or self._ai_drain_slot.is_loading():
            return True
        for idx, view in self._instantiated_views.items():
            if idx == self.IDX_SETTINGS:
                if getattr(view, "is_checking_ai", lambda: False)():
                    return True
            elif getattr(view, "is_loading", lambda: False)():
                return True
        return False

    def _wire_signals(self) -> None:
        self.nav_group.idClicked.connect(self.navigate_to)
        self.txt_global_search.returnPressed.connect(self._on_global_search)
        self.cmb_project_scope.currentIndexChanged.connect(self._on_project_scope_changed)
        self.btn_notification_center.clicked.connect(self.toggle_notification_drawer)
        self.notification_drawer.close_requested.connect(
            lambda: self.notification_drawer.setVisible(False)
        )
        self.notification_drawer.notification_selected.connect(self.open_project_notification)
        self.notification_drawer.mark_all_read_requested.connect(self.mark_all_project_notifications_read)
        self.notification_drawer.scan_sla_requested.connect(self.scan_and_notify_overdue_sla)

        # Dashboard KPI sync & quick actions (DashboardView is the only eager view at startup)
        self.dashboard_view.stats_loaded.connect(self._apply_status_bar_stats)
        self.dashboard_view.add_folder_requested.connect(self._quick_add_folder)
        self.dashboard_view.scan_requested.connect(self._quick_scan_first_or_prompt)
        self.dashboard_view.open_search_requested.connect(
            lambda: self.navigate_to(self.IDX_DOCUMENTS)
        )
        self.dashboard_view.open_review_requested.connect(
            lambda: self.navigate_to(self.IDX_REVIEW)
        )
        self.dashboard_view.open_catalog_requested.connect(self._open_catalog_with_preset)
        self.dashboard_view.open_document_requested.connect(
            lambda did: self.open_document_detail(did, 1)
        )

        # Header banners & AI deferred queue
        self.btn_drain_ai_queue.clicked.connect(self.trigger_drain_ai_queue_async)
        self._ai_queue_status_signal.connect(self.apply_ai_queue_status)
        self._ai_queue_drained_signal.connect(self._on_ai_queue_drained)
        self.btn_open_rename_recommend.clicked.connect(
            self.open_rename_recommendation_dialog
        )
        self.btn_dismiss_rename_recommend.clicked.connect(
            self.dismiss_rename_recommendations
        )
        self.btn_add_api_keys.clicked.connect(self.open_settings_api_keys)
        self.btn_quota_guide.clicked.connect(
            lambda: self.show_multi_key_onboarding_dialog(force=True)
        )
        self.btn_dismiss_quota_alert.clicked.connect(
            lambda: self.quota_alert_banner.setVisible(False)
        )

        self._watched_file_signal.connect(self._on_watched_file_processed)
        self.watcher_batch_completed.connect(self._on_watcher_batch_completed)
        self._completion_alert_signal.connect(self._on_completion_notified)
        self._quota_key_switch_signal.connect(self._on_quota_key_rotated)
        self._quota_exhausted_signal.connect(self._on_quota_exhausted)
        self._project_notifications_signal.connect(self._on_project_notifications_emitted)

        # JobManager signals (coalesced at 300ms via self._progress_timer)
        self.job_panel.pause_toggled.connect(self._on_pause_toggled)
        self.job_panel.cancel_requested.connect(self.job_manager.cancel_current)
        self.job_manager.job_started.connect(self._on_job_started)
        self.job_manager.job_progress.connect(self._on_job_progress)
        self.job_manager.job_log.connect(self._on_job_log)
        self.job_manager.job_finished.connect(self._on_job_finished)
        self.job_manager.queue_changed.connect(self.dashboard_view.set_active_jobs_count)

    def _apply_status_bar_stats(self, stats: DashboardStats) -> None:
        review_btn = self.nav_buttons[self.IDX_REVIEW]
        review_btn.setText(f"REVIEW && LIÊN KẾT ({stats.needs_review_count})")
        busy_txt = "Đang xử lý" if self.job_manager.is_busy() else "Sẵn sàng"
        mode_tag = (
            "AI + Offline" if self.config.ai.has_any_active_provider() else "Offline"
        )
        self.lbl_header_status.setText(f"{mode_tag} | {busy_txt}")
        self.lbl_status_summary.setText(
            f"Tổng số văn bản: {stats.total_docs} | OCR: {stats.ocr_done_docs} | "
            f"Cần rà soát: {stats.needs_review_count} | Trạng thái: {busy_txt}"
        )

    def _reload_tab_async(self, index: int) -> None:
        self._dirty_tabs.discard(index)
        view = self._ensure_view(index)
        if index == self.IDX_DASHBOARD:
            view.refresh()  # type: ignore[attr-defined]
        elif index == self.IDX_DOCUMENTS:
            view.reload()  # type: ignore[attr-defined]
        elif index == self.IDX_REVIEW:
            view.reload()  # type: ignore[attr-defined]
        elif index == self.IDX_RENAME:
            view.reload()  # type: ignore[attr-defined]
        elif index == self.IDX_FOLDERS:
            view.reload()  # type: ignore[attr-defined]
        elif index == self.IDX_STATS:
            view.refresh()  # type: ignore[attr-defined]
        elif index == self.IDX_SETTINGS:
            view.reload()  # type: ignore[attr-defined]

    def navigate_to(self, index: int) -> None:
        self._ensure_view(index)
        self.stack.setCurrentIndex(index)
        btn = self.nav_buttons.get(index)
        if btn:
            btn.setChecked(True)
        self._reload_tab_async(index)

    def refresh_project_scope_options(self) -> None:
        """Reload top-bar Unified Project scope selector (consolidating multi-folder projects)."""
        consolidated = self.folder_service.list_consolidated_projects()
        cur_fids = tuple(self._active_folder_scope_ids)
        self.cmb_project_scope.blockSignals(True)
        self.cmb_project_scope.clear()
        self.cmb_project_scope.addItem("📁 Tất cả dự án", None)
        matched_idx = 0
        for proj in consolidated:
            if not proj.folder_ids:
                continue
            fids_tuple = tuple(proj.folder_ids)
            item_data: int | tuple[int, ...] = (
                int(fids_tuple[0]) if len(fids_tuple) == 1 else fids_tuple
            )
            self.cmb_project_scope.addItem(f"📂 {proj.scope_label}", item_data)
            if cur_fids and (
                fids_tuple == cur_fids
                or (len(cur_fids) == 1 and cur_fids[0] in fids_tuple)
            ):
                matched_idx = self.cmb_project_scope.count() - 1
        self.cmb_project_scope.setCurrentIndex(matched_idx)
        if matched_idx == 0:
            self._active_folder_scope_id = None
            self._active_folder_scope_ids = []
            self._active_project_scope_label = None
        else:
            matched_data = self.cmb_project_scope.itemData(matched_idx)
            if isinstance(matched_data, tuple):
                self._active_folder_scope_ids = [int(x) for x in matched_data]
            elif isinstance(matched_data, int):
                self._active_folder_scope_ids = [matched_data]
            self._active_folder_scope_id = (
                self._active_folder_scope_ids[0]
                if self._active_folder_scope_ids
                else None
            )
        self.cmb_project_scope.blockSignals(False)

    def active_folder_scope_id(self) -> int | None:
        return self._active_folder_scope_id

    def active_folder_scope_ids(self) -> list[int]:
        return list(self._active_folder_scope_ids)

    def set_project_scope(
        self,
        folder_id: int | list[int] | tuple[int, ...] | None,
        *,
        reload_active: bool = True,
    ) -> None:
        """Dynamically switch Unified Project scope (1 or multiple folders) across Dashboard, Documents, Review, Rename & Statistics."""
        self.refresh_project_scope_options()
        target_fids: list[int] = []
        if isinstance(folder_id, (list, tuple)):
            target_fids = [int(x) for x in dict.fromkeys(folder_id) if x is not None]
        elif isinstance(folder_id, int):
            target_fids, _ = self.folder_service.resolve_unified_folder_ids(folder_id)

        matched_idx = 0
        if target_fids:
            target_set = set(target_fids)
            for i in range(1, self.cmb_project_scope.count()):
                data = self.cmb_project_scope.itemData(i)
                item_fids = (
                    [int(x) for x in data]
                    if isinstance(data, tuple)
                    else ([int(data)] if isinstance(data, int) else [])
                )
                if item_fids and (set(item_fids) & target_set):
                    matched_idx = i
                    target_fids = item_fids
                    break
            else:
                target_fids = []

        self.cmb_project_scope.blockSignals(True)
        self.cmb_project_scope.setCurrentIndex(matched_idx)
        self.cmb_project_scope.blockSignals(False)
        self._apply_project_scope(target_fids or None, reload_active=reload_active)

    def _on_project_scope_changed(self, _index: int) -> None:
        chosen = self.cmb_project_scope.currentData()
        if isinstance(chosen, (list, tuple)):
            fids = [int(x) for x in chosen if x is not None]
            self._apply_project_scope(fids or None, reload_active=True)
        elif isinstance(chosen, int):
            self._apply_project_scope([chosen], reload_active=True)
        else:
            self._apply_project_scope(None, reload_active=True)

    def _apply_project_scope(
        self,
        folder_ids: int | list[int] | tuple[int, ...] | None,
        *,
        reload_active: bool = True,
    ) -> None:
        if isinstance(folder_ids, int):
            clean_fids = [folder_ids]
        elif isinstance(folder_ids, (list, tuple)):
            clean_fids = [int(x) for x in dict.fromkeys(folder_ids) if x is not None]
        else:
            clean_fids = []

        self._active_folder_scope_ids = clean_fids
        self._active_folder_scope_id = clean_fids[0] if clean_fids else None
        project_label: str | None = None
        if clean_fids:
            _, project_label = self.folder_service.resolve_unified_folder_ids(clean_fids[0])
        self._active_project_scope_label = project_label

        self.dashboard_view.set_scope_folder_ids(clean_fids or None, project_label=project_label)
        for idx_sc in (self.IDX_DOCUMENTS, self.IDX_REVIEW, self.IDX_RENAME, self.IDX_STATS):
            v_sc = self._instantiated_views.get(idx_sc)
            if v_sc is not None:
                v_sc.set_scope_folder_ids(clean_fids or None)  # type: ignore[attr-defined]

        self._dirty_tabs.update(
            {
                self.IDX_DASHBOARD,
                self.IDX_DOCUMENTS,
                self.IDX_REVIEW,
                self.IDX_RENAME,
                self.IDX_STATS,
            }
        )
        if reload_active:
            cur = self.stack.currentIndex()
            self._reload_tab_async(cur)
            if cur not in (self.IDX_DASHBOARD, self.IDX_STATS):
                scope_fids = list(self._active_folder_scope_ids)
                self._kpi_slot.submit(
                    lambda: self.stats_service.get_dashboard_stats(
                        folder_ids=scope_fids or None
                    ),
                    self._apply_status_bar_stats,
                )

    def _load_persisted_notifications(self) -> None:
        persisted = self.notification_service.load_persisted_project_notifications(
            self.db, limit=50, rename_config=self.config.auto_rename
        )
        self.notification_drawer.set_notifications(persisted)
        self._update_notification_badge()

    def _update_notification_badge(self) -> None:
        unread = self.notification_drawer.unread_count()
        self.btn_notification_center.setText(f"🔔 Thông báo ({unread})")
        if unread > 0:
            self.btn_notification_center.setStyleSheet(
                "QPushButton#NotificationCenterButton {"
                "  background-color: #DC2626; color: #FFFFFF; border: 1px solid #FCA5A5; "
                "  border-radius: 5px; padding: 4px 10px; font-weight: 700;"
                "}"
                "QPushButton#NotificationCenterButton:hover { background-color: #B91C1C; }"
            )
        else:
            self.btn_notification_center.setStyleSheet(
                "QPushButton#NotificationCenterButton {"
                "  background-color: #1E4E79; color: #FFFFFF; border: 1px solid #3B82F6; "
                "  border-radius: 5px; padding: 4px 10px; font-weight: 600;"
                "}"
                "QPushButton#NotificationCenterButton:hover { background-color: #2563EB; }"
            )

    def toggle_notification_drawer(self) -> None:
        self.notification_drawer.setVisible(not self.notification_drawer.isVisible())

    def mark_all_project_notifications_read(self) -> None:
        self.notification_service.mark_all_notifications_read(self.db)
        self.notification_drawer.mark_all_read()
        self._update_notification_badge()

    def scan_and_notify_overdue_sla(self) -> list[ProjectNotificationItem]:
        alerts = scan_overdue_sla_notifications(self.db)
        if alerts:
            self.notification_service.notify_project_alerts(alerts, db=self.db)
        return alerts

    def _on_project_notifications_emitted(self, items: list[object]) -> None:
        valid = [it for it in items if isinstance(it, ProjectNotificationItem)]
        if not valid:
            return
        self.notification_drawer.add_notifications(valid)
        self._update_notification_badge()
        # Emit separate Windows System Tray toast notifications strictly per Project / Folder
        for it in valid:
            self._last_tray_alert_kind = "project_notification"
            self._last_tray_project_alert = it
            self.notify_tray(it.format_toast_title(), it.format_toast_body(), 7000)

    def open_project_notification(self, item: object) -> None:
        """Restore window, switch Project scope to `item.folder_id`, and filter directly to new/urgent/overdue items."""
        if not isinstance(item, ProjectNotificationItem):
            return
        self.restore_from_tray()
        if item.notification_id is not None:
            self.notification_service.mark_notification_read(self.db, item.notification_id)
        self.notification_drawer.mark_item_read(item)
        self._update_notification_badge()

        # Scope top-bar selector directly to this consolidated project (all folders in the project)
        notif_fids = list(item.folder_ids) if getattr(item, "folder_ids", None) else (
            [item.folder_id] if item.folder_id is not None else []
        )
        self.set_project_scope(notif_fids or item.folder_id, reload_active=False)

        preset: dict[str, object] = {}
        eff_fids = self.active_folder_scope_ids() or notif_fids
        if len(eff_fids) > 1:
            preset["folder_ids"] = eff_fids
        elif len(eff_fids) == 1:
            preset["folder_id"] = eff_fids[0]
        if item.overdue_count > 0 and item.new_docs_count == 0:
            # Open Review & Correspondence view filtered directly to this project's overdue docs
            rv = self._ensure_view(self.IDX_REVIEW)
            self.stack.setCurrentIndex(self.IDX_REVIEW)
            btn = self.nav_buttons.get(self.IDX_REVIEW)
            if btn:
                btn.setChecked(True)
            self._dirty_tabs.discard(self.IDX_REVIEW)
            rv.apply_notification_filter(  # type: ignore[attr-defined]
                folder_id=item.folder_id,
                folder_ids=eff_fids or None,
                reply_status=REPLY_STATUS_OVERDUE,
                show_all_docs=True,
            )
            return

        if item.urgent_count > 0 and item.new_docs_count == 0:
            preset["urgency_level"] = "Hỏa tốc" if item.hoa_toc_count > 0 else "Khẩn"
        self._open_catalog_with_preset(preset)

    def refresh_all_data(self) -> None:
        """Mark background tabs dirty and reload only the active tab + KPI summary on QThreadPool."""
        self.refresh_project_scope_options()
        if self.IDX_DOCUMENTS in self._instantiated_views:
            self._instantiated_views[self.IDX_DOCUMENTS].mark_filter_options_dirty()  # type: ignore[attr-defined]
        self._dirty_tabs.update(
            {
                self.IDX_DASHBOARD,
                self.IDX_DOCUMENTS,
                self.IDX_REVIEW,
                self.IDX_RENAME,
                self.IDX_FOLDERS,
                self.IDX_STATS,
            }
        )
        cur = self.stack.currentIndex()
        self._reload_tab_async(cur)
        if cur not in (self.IDX_DASHBOARD, self.IDX_STATS):
            scope_fids = list(self._active_folder_scope_ids)
            self._kpi_slot.submit(
                lambda: self.stats_service.get_dashboard_stats(
                    folder_ids=scope_fids or None
                ),
                self._apply_status_bar_stats,
            )

    def _on_data_mutated(self) -> None:
        self.refresh_project_scope_options()
        if self.IDX_DOCUMENTS in self._instantiated_views:
            self._instantiated_views[self.IDX_DOCUMENTS].mark_filter_options_dirty()  # type: ignore[attr-defined]
        self._dirty_tabs.update(
            {
                self.IDX_DASHBOARD,
                self.IDX_DOCUMENTS,
                self.IDX_RENAME,
                self.IDX_FOLDERS,
                self.IDX_STATS,
            }
        )
        cur = self.stack.currentIndex()
        if cur in self._dirty_tabs:
            self._reload_tab_async(cur)
        if cur not in (self.IDX_DASHBOARD, self.IDX_STATS):
            scope_fids = list(self._active_folder_scope_ids)
            self._kpi_slot.submit(
                lambda: self.stats_service.get_dashboard_stats(
                    folder_ids=scope_fids or None
                ),
                self._apply_status_bar_stats,
            )

    def _on_database_restored(self) -> None:
        self.pdf_page_cache.clear()
        if self.IDX_SETTINGS in self._instantiated_views:
            self._instantiated_views[self.IDX_SETTINGS].reload()  # type: ignore[attr-defined]
        self.refresh_all_data()

    def _on_global_search(self) -> None:
        q = self.txt_global_search.text().strip()
        dv = self._ensure_view(self.IDX_DOCUMENTS)
        self.stack.setCurrentIndex(self.IDX_DOCUMENTS)
        btn = self.nav_buttons.get(self.IDX_DOCUMENTS)
        if btn:
            btn.setChecked(True)
        self._dirty_tabs.discard(self.IDX_DOCUMENTS)
        dv.run_fts_query(q)  # type: ignore[attr-defined]

    def _open_catalog_with_preset(self, preset: dict[str, object]) -> None:
        dv = self._ensure_view(self.IDX_DOCUMENTS)
        self.stack.setCurrentIndex(self.IDX_DOCUMENTS)
        btn = self.nav_buttons.get(self.IDX_DOCUMENTS)
        if btn:
            btn.setChecked(True)
        self._dirty_tabs.discard(self.IDX_DOCUMENTS)
        dv.apply_preset_filter(preset)  # type: ignore[attr-defined]

    def open_document_detail(self, document_id: int, page: int = 1) -> None:
        from pdf_doc_manager.ui.views.document_detail_dialog import DocumentDetailDialog

        dlg = DocumentDetailDialog(
            self.doc_service,
            document_id,
            initial_page=page,
            page_cache=self.pdf_page_cache,
            parent=self,
        )
        dlg.ocr_requested.connect(lambda did: self._enqueue_ocr_batch([did]))
        dlg.extract_requested.connect(lambda did: self._enqueue_extract_batch([did]))
        dlg.delete_requested.connect(lambda did: self._delete_documents([did]))
        dlg.exec()

    # ------------------------------------------------------------------
    # v1.4.9: New-document arrival window (info + PDF preview + rename proposal)
    # ------------------------------------------------------------------
    def show_new_documents_dialog(self, doc_ids: list[int], *, activate: bool = True) -> object | None:
        """Open (or append to) the non-modal arrival window for newly detected documents."""
        from pdf_doc_manager.ui.widgets.new_document_dialog import NewDocumentArrivalDialog

        ids = [int(d) for d in dict.fromkeys(doc_ids or []) if d is not None]
        if not ids:
            return None
        dlg = getattr(self, "_new_docs_dialog", None)
        try:
            import shiboken6

            if dlg is not None and (not shiboken6.isValid(dlg) or not dlg.isVisible()):
                dlg = None
        except Exception:
            dlg = None
        if dlg is None:
            dlg = NewDocumentArrivalDialog(
                self.doc_service,
                rename_config=self.config.auto_rename,
                suppress_cb=self.folder_watcher._suppress_path,
                on_disable_popup=self._disable_new_docs_popup,
                parent=self,
            )
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            dlg.open_in_catalog_requested.connect(self._open_new_doc_in_catalog)
            dlg.document_handled.connect(self._on_new_doc_handled_in_popup)
            self._new_docs_dialog = dlg
        dlg.add_documents(ids)
        dlg.show()
        if activate:
            dlg.raise_()
            dlg.activateWindow()
        return dlg

    def _on_new_doc_handled_in_popup(self, doc_id: int) -> None:
        """Auto-dismiss main-window banners & unread notifications once a new doc is renamed/handled in popup."""
        self.dismiss_notifications_for_documents([int(doc_id)])
        self.refresh_all_data()

    def dismiss_notifications_for_documents(self, doc_ids: list[int] | set[int]) -> None:
        """Remove handled/renamed documents from main recommendation banners and Notification Center."""
        handled = {int(d) for d in (doc_ids or ()) if d is not None}
        if not handled:
            return
        if self._pending_rename_recommendations:
            self._pending_rename_recommendations = [
                it for it in self._pending_rename_recommendations if int(it.doc_id) not in handled
            ]
            self._sync_rename_recommendation_banners()
        if getattr(self, "_last_new_doc_ids", None):
            self._last_new_doc_ids = [
                int(d) for d in self._last_new_doc_ids if int(d) not in handled
            ]
        persisted_ids = self.notification_drawer.dismiss_document_ids(handled)
        for nid in persisted_ids:
            self.notification_service.mark_notification_read(self.db, nid)
        self._update_notification_badge()

    def _disable_new_docs_popup(self) -> None:
        self.config.watcher.popup_on_new_docs = False
        self.settings_service.save_config()

    def _open_new_doc_in_catalog(self, doc_id: int) -> None:
        self.restore_from_tray()
        doc = self.doc_service.doc_repo.get_by_id(int(doc_id))
        preset: dict[str, object] = {}
        if doc is not None:
            preset["folder_id"] = doc.folder_id
            preset["quick_search"] = doc.doc_number or doc.file_name.rsplit(".", 1)[0]
        self._open_catalog_with_preset(preset)

    def _open_export_excel_dialog(self) -> None:
        from pdf_doc_manager.ui.views.export_excel_dialog import ExcelExportDialog

        sort_by, sort_desc = self.documents_view.current_sort()
        dlg = ExcelExportDialog(
            self.excel_export_service,
            self.settings_service,
            self.documents_view.current_filter(),
            sort_by=sort_by,
            sort_desc=sort_desc,
            parent=self,
        )
        dlg.exec()

    def _quick_add_folder(self) -> None:
        self.navigate_to(self.IDX_FOLDERS)
        self.folders_view.prompt_add_folder()

    def ensure_proxy_consent_if_needed(self) -> bool:
        """Prompt once before first Zero-Key Community Free Proxy call; returns True if caller may proceed (E1)."""
        ai_cfg = self.config.ai
        if (
            not ai_cfg.enabled
            or getattr(ai_cfg, "strict_local_only", False)
            or not getattr(ai_cfg, "use_community_free_proxy", True)
            or ai_cfg.has_personal_or_local_provider()
            or getattr(ai_cfg, "proxy_consent_status", "unset") != "unset"
        ):
            return True

        from pdf_doc_manager.ui.views.settings_view import FreeProxyConsentDialog

        dlg = FreeProxyConsentDialog(self)
        dlg.exec()
        if dlg.choice == FreeProxyConsentDialog.CHOICE_ACCEPT:
            ai_cfg.proxy_consent_status = "accepted"
            ai_cfg.ensure_client_install_id()
            self.settings_service.save_config()
            if self.IDX_SETTINGS in self._instantiated_views:
                self._instantiated_views[self.IDX_SETTINGS].reload()  # type: ignore[attr-defined]
            return True
        if dlg.choice == FreeProxyConsentDialog.CHOICE_BYOK:
            self.open_settings_api_keys()
            return False
        ai_cfg.proxy_consent_status = "declined"
        ai_cfg.use_community_free_proxy = False
        self.settings_service.save_config()
        if self.IDX_SETTINGS in self._instantiated_views:
            self._instantiated_views[self.IDX_SETTINGS].reload()  # type: ignore[attr-defined]
        return True

    def _quick_scan_first_or_prompt(self) -> None:
        if not self.ensure_proxy_consent_if_needed():
            return
        summaries = self.folder_service.list_folders_with_stats()
        if not summaries:
            self.navigate_to(self.IDX_FOLDERS)
            self.folders_view.prompt_add_folder()
            summaries = self.folder_service.list_folders_with_stats()
        for sm in summaries:
            if sm.folder.id is not None and sm.folder.is_active:
                self.job_manager.enqueue(
                    JobRequest(
                        job_type=JobType.SCAN_AND_EXTRACT_FOLDER,
                        title=f"Quét & trích xuất: {sm.folder.display_name or sm.folder.path}",
                        folder_id=sm.folder.id,
                        auto_ocr_main=True,
                    )
                )

    def _enqueue_scan_folder(self, folder_id: int, force_rescan: bool) -> None:
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.SCAN_FOLDER,
                title=f"Quét thư mục #{folder_id}",
                folder_id=folder_id,
                force_rescan=force_rescan,
            )
        )

    def _enqueue_extract_folder(self, folder_id: int, auto_ocr_main: bool) -> None:
        if not self.ensure_proxy_consent_if_needed():
            return
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.EXTRACT_FOLDER,
                title=f"Trích xuất văn bản chính thư mục #{folder_id}",
                folder_id=folder_id,
                auto_ocr_main=auto_ocr_main,
            )
        )

    def _enqueue_retry_failed(self, folder_id: int) -> None:
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.RETRY_FAILED,
                title=f"Thử lại hồ sơ lỗi / cần kiểm tra (thư mục #{folder_id})",
                folder_id=folder_id,
                auto_ocr_main=True,
            )
        )

    def _enqueue_ocr_batch(self, doc_ids: list[int]) -> None:
        if not doc_ids:
            return
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.OCR_BATCH,
                title=f"OCR toàn bộ trang ({len(doc_ids)} văn bản)",
                document_ids=list(doc_ids),
            )
        )

    def _on_pause_toggled(self, paused: bool) -> None:
        if paused:
            self.job_manager.pause_current()
        else:
            self.job_manager.resume_current()

    def apply_ai_queue_status(self, snapshot: object) -> None:
        """Update the live header status pill ('Mất mạng — Đang chờ AI: N văn bản') and drain button."""
        if not isinstance(snapshot, NetworkQueueStatusSnapshot):
            return
        pill_txt = snapshot.format_pill_text()
        has_pending = snapshot.pending_count > 0
        self.lbl_ai_queue_pill.setText(pill_txt)
        self.lbl_ai_queue_pill.setVisible(has_pending)
        self.btn_drain_ai_queue.setVisible(has_pending)
        self.btn_drain_ai_queue.setEnabled(has_pending and not snapshot.is_draining)
        if snapshot.is_draining:
            self.btn_drain_ai_queue.setText("⏳ Đang xử lý hàng đợi AI...")
        else:
            self.btn_drain_ai_queue.setText("⚡ Xử lý hàng đợi AI ngay")

    def _on_requeue_documents_for_ai(self, doc_ids: list[int]) -> None:
        """Push selected OCR-only / failed documents into `ai_pending_queue` (`Đẩy vào hàng đợi chạy lại AI`)."""
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        enqueued = self.network_watcher.queue_manager.enqueue_documents_for_ai_retry(
            unique_ids,
            defer_auto_rename=self.config.auto_rename.allows_auto(),
            defer_auto_filing=self.config.smart_filing.auto_filing_enabled,
        )
        snap = self.network_watcher.notify_queue_updated(
            detail=f"Đã đẩy {enqueued} văn bản vào hàng đợi chạy lại AI."
        )
        self.apply_ai_queue_status(snap)
        self.refresh_all_data()
        self.lbl_status_summary.setText(
            f"Đã đẩy {enqueued} văn bản vào hàng đợi Chờ AI (tổng đang chờ: {snap.pending_count})."
        )

    def trigger_drain_ai_queue_async(self) -> None:
        """Manually drain `ai_pending_queue` off the UI thread when user clicks 'Xử lý hàng đợi AI ngay'."""
        if self._ai_drain_slot.is_loading():
            return
        if not self.config.ai.has_personal_or_local_provider():
            if not self.ensure_proxy_consent_if_needed():
                return
            if not self.config.ai.has_any_active_provider():
                self.show_multi_key_onboarding_dialog(force=True)
                return
        self.btn_drain_ai_queue.setEnabled(False)
        self.btn_drain_ai_queue.setText("⏳ Đang xử lý hàng đợi AI...")

        def _work() -> QueueDrainResult:
            return self.network_watcher.drain_queue_now(force=True)

        def _on_done(res: QueueDrainResult) -> None:
            self.apply_ai_queue_status(self.network_watcher.get_status_snapshot())
            self.refresh_all_data()
            if res.message:
                self.lbl_status_summary.setText(res.message)

        def _on_err(err_msg: str) -> None:
            self.apply_ai_queue_status(self.network_watcher.get_status_snapshot())
            self.lbl_status_summary.setText(f"Lỗi xử lý hàng đợi AI: {err_msg}")

        self._ai_drain_slot.submit(_work, _on_done, _on_err)

    def _on_ai_queue_drained(self, res: object) -> None:
        if not isinstance(res, QueueDrainResult):
            return
        self.apply_ai_queue_status(self.network_watcher.get_status_snapshot())
        self.refresh_all_data()
        if res.message:
            self.lbl_status_summary.setText(res.message)

    def open_adhoc_rename_for_paths(self, paths: list[str]) -> None:
        """Open `AdHocRenameDialog` pre-loaded with selected PDF file paths / folders and auto-propose names."""
        from pdf_doc_manager.ui.widgets.adhoc_rename_dialog import AdHocRenameDialog

        dlg = AdHocRenameDialog(
            self.doc_service,
            self.settings_service,
            suppress_cb=self.folder_watcher._suppress_path,
            parent=self,
        )
        if paths:
            dlg.load_mixed_paths(paths, append=True)
            dlg.schedule_auto_extract(delay_ms=120)
        dlg.files_renamed.connect(self._on_data_mutated)
        dlg.exec()

    def _on_rename_documents_requested(self, doc_ids: list[int]) -> None:
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        if not self.config.auto_rename.allows_manual():
            reply = QMessageBox.question(
                self,
                "Bật chế độ Đổi tên thủ công",
                "Chế độ đổi tên chuẩn hiện đang Tắt (bảo toàn tên file gốc).\n\n"
                "Bạn có muốn chuyển sang chế độ 'Chỉ đổi tên thủ công bằng nút bấm' "
                "và xem trước danh sách Tên cũ -> Tên mới không?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            self.config.auto_rename.set_mode(RENAME_MODE_MANUAL)
            self.settings_service.save_config()
            if self.IDX_SETTINGS in self._instantiated_views:
                self._instantiated_views[self.IDX_SETTINGS].reload()  # type: ignore[attr-defined]

        previews = self.doc_service.preview_standardized_renames(
            unique_ids,
            self.config.auto_rename,
        )
        if not previews:
            return
        from pdf_doc_manager.ui.views.documents_view import RenamePreviewDialog

        dlg = RenamePreviewDialog(previews, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        renamed_cnt, skipped_cnt, errors = self.doc_service.apply_standardized_renames(
            unique_ids,
            self.config.auto_rename,
            suppress_cb=self.folder_watcher._suppress_path,
        )
        if renamed_cnt > 0:
            self.dismiss_notifications_for_documents(unique_ids)
        self.refresh_all_data()
        summary_msg = (
            f"Đã đổi tên chuẩn {renamed_cnt} tệp (giữ nguyên/đã đúng chuẩn: {skipped_cnt} tệp)."
        )
        self.lbl_status_summary.setText(summary_msg)
        if errors:
            QMessageBox.warning(
                self,
                "Hoàn tất đổi tên (có cảnh báo)",
                f"{summary_msg}\n\nLỗi ({len(errors)}):\n" + "\n".join(errors[:8]),
            )
        else:
            QMessageBox.information(self, "Đổi tên thành công", summary_msg)

    def _delete_documents(self, doc_ids: list[int]) -> None:
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        reply = QMessageBox.question(
            self,
            "Xác nhận xóa tài liệu khỏi CSDL",
            f"Bạn có chắc chắn muốn xóa {len(unique_ids)} tài liệu khỏi cơ sở dữ liệu?\n\n"
            f"Lưu ý: Chỉ xóa dữ liệu quản lý (metadata, văn bản trích xuất, FTS5). "
            f"Các tệp PDF gốc trên ổ đĩa KHÔNG bị xóa.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.doc_service.delete_documents(
                unique_ids,
                cancel_jobs_cb=self.job_manager.cancel_jobs_for_documents,
            )
            self.refresh_all_data()
            self.lbl_status_summary.setText(
                f"Đã xóa {deleted} tài liệu khỏi CSDL (file PDF gốc được giữ nguyên)."
            )
        except Exception as exc:
            QMessageBox.critical(self, "Lỗi xóa tài liệu", f"Không thể xóa tài liệu: {exc}")

    def _on_rename_rescan_requested(self, doc_ids: list[int], mode: str) -> None:
        """Re-scan metadata & regenerate target filenames for selected docs directly from RenameView."""
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        # Clear cached rendered page images so updated form/signature annotations render fresh immediately
        try:
            self.pdf_page_cache.clear()
        except Exception:
            pass
        eff_mode = (mode or "AI").strip().upper()
        if eff_mode == "RULE":
            self._enqueue_extract_batch(unique_ids)
        elif eff_mode == "AI_HIGH_DPI":
            self._enqueue_ai_extract_batch(unique_ids, high_dpi_full_page=True)
        else:
            self._enqueue_ai_extract_batch(unique_ids, high_dpi_full_page=False)

    def _enqueue_extract_batch(self, doc_ids: list[int]) -> None:
        if not doc_ids:
            return
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.EXTRACT_DOCUMENT,
                title=f"Trích xuất văn bản chính ({len(doc_ids)} văn bản)",
                document_ids=list(doc_ids),
                auto_ocr_main=False,
            )
        )

    def _enqueue_summarize_batch(self, doc_ids: list[int]) -> None:
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.EXECUTIVE_SUMMARY_BATCH,
                title=f"Tổng hợp ý chính AI ({len(unique_ids)} văn bản)",
                document_ids=unique_ids,
                auto_ocr_main=False,
            )
        )

    def _enqueue_ai_extract_batch(
        self,
        doc_ids: list[int],
        *,
        high_dpi_full_page: bool = False,
    ) -> None:
        unique_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        if not unique_ids:
            return
        if not self.config.ai.has_personal_or_local_provider():
            if not self.ensure_proxy_consent_if_needed():
                return
            if not self.config.ai.has_any_active_provider():
                self.show_multi_key_onboarding_dialog(force=True)
                return
        title = (
            f"Quét nét nguyên Trang 1 AI ({len(unique_ids)} hồ sơ)"
            if high_dpi_full_page
            else f"Trích xuất bằng Gemini Vision AI ({len(unique_ids)} văn bản)"
        )
        self.job_manager.enqueue(
            JobRequest(
                job_type=JobType.AI_EXTRACT_BATCH,
                title=title,
                document_ids=unique_ids,
                auto_ocr_main=False,
                high_dpi_full_page=high_dpi_full_page,
            )
        )

    def _on_job_started(self, title: str) -> None:
        self._job_started_perf = time.perf_counter()
        self._pending_progress_snap = None
        self.job_panel.on_job_started(title)
        if not self._progress_timer.isActive():
            self._progress_timer.start()

    def _on_job_progress(self, snap: JobProgressSnapshot) -> None:
        self._pending_progress_snap = snap
        if snap.finished or snap.cancelled:
            self._progress_timer.stop()
            self._flush_job_progress()
            return
        if not self._progress_timer.isActive():
            self._progress_timer.start()

    def _on_job_log(self, line: str) -> None:
        self._pending_log_lines.append(line)
        if not self._progress_timer.isActive():
            self._progress_timer.start()

    def _flush_job_progress(self) -> None:
        snap = self._pending_progress_snap
        self._pending_progress_snap = None
        if snap is not None:
            self.job_panel.on_progress(snap)
            mode_tag = (
                "AI + Offline"
                if (self.config.ai.enabled and self.config.ai.api_keys)
                else "Offline"
            )
            self.lbl_header_status.setText(
                f"{mode_tag} | {snap.status_text or 'Đang chạy...'}"
            )
        if self._pending_log_lines:
            lines = self._pending_log_lines
            self._pending_log_lines = []
            self.job_panel.append_logs_batch(lines)
        if snap is None and not self._pending_log_lines and not self.job_manager.is_busy():
            self._progress_timer.stop()
        self._ollama_probe_timer.stop()

    def _on_job_finished(self, snap: JobProgressSnapshot) -> None:
        self._progress_timer.stop()
        self._ollama_probe_timer.stop()
        self._pending_progress_snap = snap
        self._flush_job_progress()
        self.apply_ai_queue_status(self.network_watcher.get_status_snapshot())
        self.refresh_all_data()
        started = self._job_started_perf
        self._job_started_perf = None
        if not snap.cancelled:
            duration_ms = (
                max(0, int((time.perf_counter() - started) * 1000))
                if started is not None
                else 0
            )
            try:
                needs_rev = self.stats_service.get_dashboard_stats().needs_review_count
            except Exception:
                needs_rev = 0
            self.notification_service.notify_completion(
                CompletionAlertPayload(
                    source="manual_scan",
                    title=f"Hoàn tất: {snap.title}",
                    succeeded_count=max(0, int(snap.succeeded)),
                    needs_review_count=max(0, int(needs_rev)),
                    failed_count=max(0, int(snap.failed)),
                    duration_ms=duration_ms,
                )
            )

    def build_about_dialog(self) -> QDialog:
        """Create the About & Copyright modal dialog with embedded donation QR."""
        from pdf_doc_manager.ui.views.about_view import create_about_donate_widget

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Giới thiệu & Bản quyền — {APP_NAME} v{APP_VERSION}")
        dlg.setMinimumWidth(620)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(14, 14, 14, 14)
        v.setSpacing(10)
        about_widget, _ = create_about_donate_widget(dlg)
        about_widget.restart_for_update_requested.connect(dlg.accept)
        about_widget.restart_for_update_requested.connect(self.quit_application)
        v.addWidget(about_widget)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_close = QPushButton("Đóng")
        btn_close.setProperty("primary", True)
        btn_close.clicked.connect(dlg.accept)
        btn_row.addWidget(btn_close)
        v.addLayout(btn_row)
        return dlg

    def show_about_dialog(self) -> None:
        dlg = self.build_about_dialog()
        dlg.exec()

    def _init_system_tray(self) -> None:
        self.tray_icon = QSystemTrayIcon(self._app_icon, self)
        self.tray_icon.setToolTip(f"{APP_NAME} v{APP_VERSION}")
        menu = QMenu(self)
        self.act_tray_open = QAction("Mở giao diện chính", self)
        self.act_tray_toggle_watch = QAction("Tạm dừng / Tiếp tục giám sát tự động", self)
        self.act_tray_quit = QAction("Thoát hoàn toàn", self)
        self.act_tray_open.triggered.connect(self.restore_from_tray)
        self.act_tray_toggle_watch.triggered.connect(self._toggle_watcher_from_tray)
        self.act_tray_quit.triggered.connect(self.quit_application)
        menu.addAction(self.act_tray_open)
        menu.addAction(self.act_tray_toggle_watch)
        menu.addSeparator()
        menu.addAction(self.act_tray_quit)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.messageClicked.connect(self._on_tray_message_clicked)

    def enable_system_tray(self, active: bool = True) -> None:
        """Activate System Tray icon & close-to-tray behavior for live GUI sessions."""
        self._tray_enabled_active = bool(active)
        if active and self.config.tray.enabled and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()
        else:
            self.tray_icon.hide()

    def restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    def _toggle_watcher_from_tray(self) -> None:
        if self.folder_watcher.is_running():
            self.folder_watcher.stop()
            self.notify_tray("Tạm dừng giám sát", "Đã tạm dừng giám sát thư mục tự động.")
        else:
            started = self.folder_watcher.start()
            msg = (
                "Đã bật lại giám sát thư mục tự động."
                if started
                else "Chưa cấu hình thư mục Hộp thư đến / Dự án hợp lệ trong Cài đặt."
            )
            self.notify_tray("Giám sát thư mục", msg)
        self.refresh_all_data()

    def notify_tray(self, title: str, message: str, duration_ms: int = 4000) -> None:
        self._tray_toast_history.append((title, message))
        if len(self._tray_toast_history) > 50:
            self._tray_toast_history = self._tray_toast_history[-50:]
        if self.config.tray.enabled and self.config.tray.show_notifications and self.tray_icon.isVisible():
            self.tray_icon.showMessage(
                title,
                message,
                QSystemTrayIcon.MessageIcon.Information,
                duration_ms,
            )

    def open_duplicate_manager_dialog(self) -> None:
        """Open the interactive Duplicate File Finder & Safe Cleanup dialog scoped to active project."""
        from pdf_doc_manager.ui.widgets.duplicate_manager_dialog import DuplicateManagerDialog

        dlg = DuplicateManagerDialog(
            self.doc_service,
            self.duplicate_service,
            folder_ids=list(self._active_folder_scope_ids) or None,
            page_cache=self.pdf_page_cache,
            suppress_cb=self.folder_watcher._suppress_path,
            parent=self,
        )
        dlg.cleanup_completed.connect(self._on_duplicates_cleaned)
        dlg.exec()

    def _on_duplicates_cleaned(self, result: object) -> None:
        if isinstance(result, DuplicateCleanupResult) and result.removed_count > 0:
            reclaim = format_bytes_human(result.reclaimed_bytes)
            self.lbl_status_summary.setText(
                f"Đã dọn dẹp {result.removed_count} tệp trùng lặp (giải phóng {reclaim})."
            )
        if self.IDX_DOCUMENTS in self._instantiated_views:
            self._instantiated_views[self.IDX_DOCUMENTS].mark_filter_options_dirty()  # type: ignore[attr-defined]
        self.refresh_all_data()

    def open_settings_api_keys(self) -> None:
        """Navigate directly to Settings tab and focus the Gemini API Keys input box."""
        self.navigate_to(self.IDX_SETTINGS)
        self.settings_view.focus_api_keys_input()

    def should_prompt_multi_key_onboarding(self) -> bool:
        """Return True when AI Hybrid is enabled by default without any configured API keys yet."""
        return bool(
            self.config.ai.enabled
            and not self.config.ai.api_keys
            and not self._multi_key_onboarding_shown
        )

    def build_multi_key_onboarding_dialog(self) -> object:
        """Create the Multi-Key onboarding dialog with 3-5 Project API Key instructions."""
        from pdf_doc_manager.ui.views.settings_view import MultiKeyOnboardingDialog

        return MultiKeyOnboardingDialog(self)

    def show_multi_key_onboarding_dialog(self, *, force: bool = False) -> bool:
        """Show Multi-Key onboarding dialog; returns True if user chose to open Settings to paste keys."""
        if not force and not self.should_prompt_multi_key_onboarding():
            return False
        self._multi_key_onboarding_shown = True
        dlg = self.build_multi_key_onboarding_dialog()
        dlg.exec()
        if dlg.go_to_settings_requested:
            self.open_settings_api_keys()
            return True
        return False

    def maybe_show_multi_key_onboarding(self) -> bool:
        """Show Multi-Key onboarding once on startup when `ai.enabled=True` and `api_keys=[]`."""
        return self.show_multi_key_onboarding_dialog(force=False)

    def _on_completion_notified(self, payload: object) -> None:
        if not isinstance(payload, CompletionAlertPayload):
            return
        msg = payload.format_message()
        self.lbl_status_summary.setText(f"{payload.title} — {msg}")
        self.notification_service.ring_completion_chime(
            enabled=self.config.tray.sound_enabled
        )
        # Watcher batches already emit a rich tray notification via `_on_watcher_batch_completed`
        if payload.source != "watcher":
            self._last_tray_alert_kind = "completion"
            self.notify_tray(payload.title, msg)

    def _on_quota_key_rotated(self, payload: object) -> None:
        if not isinstance(payload, QuotaKeySwitchPayload):
            return
        status_txt = payload.format_status_text()
        self.lbl_header_status.setText(f"AI + Offline | {status_txt}")
        self.lbl_status_summary.setText(status_txt)

    def _on_quota_exhausted(self, payload: object) -> None:
        if not isinstance(payload, QuotaExhaustedPayload):
            return
        banner_txt = payload.format_banner_text()
        self.lbl_quota_alert.setText(banner_txt)
        self.quota_alert_banner.setVisible(True)
        self.lbl_status_summary.setText(banner_txt)
        self._last_tray_alert_kind = "quota"
        self.notify_tray(
            "Hết hạn mức Gemini API",
            payload.format_tray_message(),
            7000,
        )

    def _on_settings_saved(self) -> None:
        self.folder_watcher.reload()
        if self.config.ai.api_keys:
            self.quota_alert_banner.setVisible(False)
        if not self.config.watcher.suggest_rename_on_new or self.config.auto_rename.allows_auto():
            self.dismiss_rename_recommendations()
        if self._tray_enabled_active:
            self.enable_system_tray(True)
        self.refresh_all_data()

    def _sync_rename_recommendation_banners(self) -> None:
        actionable = [it for it in self._pending_rename_recommendations if it.will_rename]
        self._pending_rename_recommendations = actionable
        if self.IDX_DOCUMENTS in self._instantiated_views:
            self._instantiated_views[self.IDX_DOCUMENTS].set_rename_recommendations(actionable)  # type: ignore[attr-defined]
        if not actionable:
            self.watcher_recommend_banner.setVisible(False)
            self.lbl_watcher_recommend.clear()
            return
        sample = actionable[0]
        lines = [f"💡 Phát hiện {len(actionable)} văn bản mới chưa đạt chuẩn tên file — đề xuất đổi tên:"]
        for it in actionable[:3]:
            lines.append(f"   • {it.old_name}  →  {it.new_name}")
        if len(actionable) > 3:
            lines.append(f"   … và {len(actionable) - 3} tệp khác")
        self.lbl_watcher_recommend.setText("\n".join(lines))
        self.lbl_watcher_recommend.setToolTip(
            "\n".join(f"{it.old_name} → {it.new_name}" for it in actionable[:30])
        )
        del sample
        self.btn_open_rename_recommend.setText(
            f"Kiến nghị đổi tên ({len(actionable)} tệp)"
        )
        self.watcher_recommend_banner.setVisible(True)

    def dismiss_rename_recommendations(self) -> None:
        """Clear pending new-file rename recommendations and hide recommendation banners."""
        self._pending_rename_recommendations = []
        self._sync_rename_recommendation_banners()

    def open_rename_recommendation_dialog(self) -> bool:
        """Open `RenamePreviewDialog` (`Tên gốc -> Tên đề xuất chuẩn`) for newly arrived documents."""
        pending_ids = [
            it.doc_id
            for it in self._pending_rename_recommendations
            if it.doc_id is not None
        ]
        if not pending_ids:
            self.dismiss_rename_recommendations()
            return False

        fresh_recs = self.doc_service.build_rename_recommendations(
            pending_ids,
            self.config.auto_rename,
        )
        if not fresh_recs:
            self.dismiss_rename_recommendations()
            return False

        self._pending_rename_recommendations = fresh_recs
        self._sync_rename_recommendation_banners()

        from pdf_doc_manager.ui.views.documents_view import RenamePreviewDialog

        dlg = RenamePreviewDialog(fresh_recs, parent=self, is_recommendation=True)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self.dismiss_rename_recommendations()
            return False

        target_ids = [it.doc_id for it in fresh_recs]
        renamed_cnt, skipped_cnt, errors = self.doc_service.apply_standardized_renames(
            target_ids,
            self.config.auto_rename,
            suppress_cb=self.folder_watcher._suppress_path,
        )
        self.dismiss_notifications_for_documents(target_ids)
        self.dismiss_rename_recommendations()
        if self.IDX_DOCUMENTS in self._instantiated_views:
            self._instantiated_views[self.IDX_DOCUMENTS].mark_filter_options_dirty()  # type: ignore[attr-defined]
            self._instantiated_views[self.IDX_DOCUMENTS].reload(refresh_filters=True)  # type: ignore[attr-defined]
        self.refresh_all_data()
        summary_msg = (
            f"Đã duyệt đổi tên chuẩn {renamed_cnt} tệp (bỏ qua an toàn: {skipped_cnt} tệp)."
        )
        self.lbl_status_summary.setText(summary_msg)
        if errors:
            QMessageBox.warning(
                self,
                "Hoàn tất đổi tên (có cảnh báo)",
                f"{summary_msg}\n\nLỗi ({len(errors)}):\n" + "\n".join(errors[:8]),
            )
        return renamed_cnt > 0

    def _on_tray_message_clicked(self) -> None:
        self.restore_from_tray()
        if self._last_tray_alert_kind == "quota":
            self._last_tray_alert_kind = "completion"
            self.open_settings_api_keys()
            return
        if (
            self._last_tray_alert_kind == "project_notification"
            and self._last_tray_project_alert is not None
        ):
            alert = self._last_tray_project_alert
            self._last_tray_alert_kind = "completion"
            if alert.new_docs_count > 0 and alert.document_ids:
                self.show_new_documents_dialog(list(alert.document_ids))
                return
            self.open_project_notification(alert)
            return
        if getattr(self, "_last_new_doc_ids", None):
            self.show_new_documents_dialog(list(self._last_new_doc_ids))
            return
        if self._pending_rename_recommendations:
            self.open_rename_recommendation_dialog()

    def _on_watched_file_processed(self, evt: object) -> None:
        if isinstance(evt, WatchedFileEventResult):
            # PDF files with SQLite document_id are handled as a batch in `_on_watcher_batch_completed`
            if evt.document_id is not None:
                return
            title = "Đã xử lý văn bản mới"
            proj_txt = f" → {evt.moved_to_project}" if evt.moved_to_project else ""
            num_txt = f" ({evt.doc_number})" if evt.doc_number else ""
            queue_txt = " [Chờ ghi Excel]" if evt.excel_queued else ""
            self.notify_tray(
                title,
                f"{evt.final_path.name}{num_txt}{proj_txt}{queue_txt}",
            )
        self.refresh_all_data()

    def _on_watcher_batch_completed(self, new_doc_ids: list[int]) -> None:
        """Auto-reload catalog UI, show SystemTray notification, and surface rename recommendations."""
        unique_ids = [int(d) for d in dict.fromkeys(new_doc_ids or []) if d is not None]
        if not unique_ids:
            return

        # Immediately refresh active tabs & instantiated DocumentsView without requiring manual "Làm mới"
        self.refresh_all_data()
        if (
            self.stack.currentIndex() != self.IDX_DOCUMENTS
            and self.IDX_DOCUMENTS in self._instantiated_views
        ):
            self._dirty_tabs.discard(self.IDX_DOCUMENTS)
            self._instantiated_views[self.IDX_DOCUMENTS].reload(refresh_filters=True)  # type: ignore[attr-defined]

        new_recs: list[RenamePreviewItem] = []
        if (
            self.config.watcher.suggest_rename_on_new
            and not self.config.auto_rename.allows_auto()
        ):
            new_recs = self.doc_service.build_rename_recommendations(
                unique_ids,
                self.config.auto_rename,
            )
            if new_recs:
                existing_by_id = {
                    it.doc_id: it for it in self._pending_rename_recommendations
                }
                for item in new_recs:
                    existing_by_id[item.doc_id] = item
                self._pending_rename_recommendations = list(existing_by_id.values())
                self._sync_rename_recommendation_banners()

        # Build per-project grouped notifications (avoiding a merged global count across projects)
        # Note: FolderWatcherService may have already emitted via `project_notifications_emitted`;
        # if triggered directly via signal in UI/tests without prior emission, dispatch per-project alerts now.
        project_alerts = build_project_notifications(
            self.db, unique_ids, rename_config=self.config.auto_rename
        )
        if project_alerts:
            recent_pool = (
                self.notification_drawer.get_notifications()[: len(project_alerts) + 4]
                + self.notification_service.project_notification_history[: len(project_alerts) + 4]
            )
            recent_sigs = {
                (it.folder_id, tuple(it.document_ids))
                for it in recent_pool
            }
            fresh_alerts = [
                it
                for it in project_alerts
                if (it.folder_id, tuple(it.document_ids)) not in recent_sigs
            ]
            if fresh_alerts:
                self.notification_service.notify_project_alerts(fresh_alerts, db=self.db)
        else:
            rec_suffix = (
                f" • Kiến nghị đổi tên {len(new_recs)} tệp" if new_recs else ""
            )
            if len(unique_ids) == 1:
                detail = self.doc_service.get_document_detail(unique_ids[0])
                if detail is not None:
                    headline, proposal = describe_document_for_notification(
                        detail.document, self.config.auto_rename
                    )
                    prop_txt = f"\n✏ Đề xuất tên: {proposal}" if proposal else ""
                    self.notify_tray(
                        "Đã tự động nạp văn bản mới",
                        f"📄 {headline}{prop_txt}",
                    )
                else:
                    self.notify_tray(
                        "Đã tự động nạp văn bản mới",
                        f"1 văn bản mới đã được cập nhật vào danh mục{rec_suffix}",
                    )
            else:
                self.notify_tray(
                    "Đã tự động nạp văn bản mới",
                    f"Đã nạp {len(unique_ids)} văn bản mới vào danh mục{rec_suffix}",
                )

        if new_recs and self.auto_popup_rename_on_new:
            QTimer.singleShot(0, self.open_rename_recommendation_dialog)

        self._last_new_doc_ids = list(unique_ids)
        if bool(getattr(self.config.watcher, "popup_on_new_docs", True)):
            ids_snapshot = list(unique_ids)
            QTimer.singleShot(
                0, lambda: self.show_new_documents_dialog(ids_snapshot, activate=False)
            )

    def _on_ollama_vision_discovered(self, model_name: str) -> None:
        """Apply discovered local Ollama Vision model safely on UI thread (D5)."""
        try:
            import shiboken6

            if not shiboken6.isValid(self):
                return
        except Exception:
            pass
        cleaned = (model_name or "").strip()
        if not cleaned or self._bg_shutdown_done:
            return
        entries = self.config.ai.get_provider_entries()
        by_id = {e.id: e for e in entries}
        if "ollama" in by_id:
            if by_id["ollama"].enabled:
                return
            by_id["ollama"].enabled = True
            by_id["ollama"].model = cleaned
            by_id["ollama"].supports_vision = True
        else:
            entries.append(
                AiProviderEntry(
                    id="ollama",
                    name="Ollama Local",
                    provider_type="openai_compatible",
                    enabled=True,
                    priority=2,
                    base_url="http://127.0.0.1:11434/v1",
                    model=cleaned,
                    api_keys=[],
                    supports_vision=True,
                    requires_api_key=False,
                )
            )
        self.config.ai.set_provider_entries(entries)
        self.lbl_status_summary.setText(
            f"Đã phát hiện Ollama Local Vision ({cleaned}) — sẵn sàng chạy AI nội bộ miễn phí."
        )
        if self.IDX_SETTINGS in self._instantiated_views:
            self._instantiated_views[self.IDX_SETTINGS].reload()  # type: ignore[attr-defined]

    def _schedule_post_startup_maintenance(self) -> None:
        """Schedule non-blocking startup sweep, Ollama 250ms probe (D3/D5), and legacy DPAPI migration."""
        if not self._ollama_probed_once and not self.config.ai.has_personal_or_local_provider():
            self._ollama_probed_once = True
            bridge = self._ollama_probe_bridge

            def _probe_ollama_bg() -> None:
                found = discover_local_ollama_vision_model(
                    tags_deadline_s=0.25, show_deadline_s=2.0
                )
                if found:
                    bridge.discovered.emit(found)

            def _kickoff_ollama_probe() -> None:
                if not self._bg_shutdown_done and not self.pool_manager._stopping.is_set():
                    self.pool_manager.submit_doc(_probe_ollama_bg, category="general")

            self._ollama_probe_timer.timeout.connect(_kickoff_ollama_probe)
            self._ollama_probe_timer.start()

        def _run_update_sweep() -> None:
            threading.Thread(
                target=cleanup_stale_update_artifacts,
                args=(detect_project_root(),),
                name="pdm-update-sweep",
                daemon=True,
            ).start()

        QTimer.singleShot(30_000, _run_update_sweep)

        if getattr(self.config, "needs_dpapi_migration", False):
            def _run_dpapi_upgrade() -> None:
                try:
                    self.config.save()
                except OSError:
                    pass

            QTimer.singleShot(
                4_000,
                lambda: threading.Thread(
                    target=_run_dpapi_upgrade,
                    name="pdm-dpapi-migrate",
                    daemon=True,
                ).start(),
            )

    def _prepare_for_database_restore(self) -> bool:
        """UI precondition before SQLite Restore: pause watchers and wait for worker pools idle."""
        self.network_watcher.stop()
        self.folder_watcher.stop()
        self._ai_drain_slot.shutdown()
        self._kpi_slot.shutdown()
        wait_ui_thread_pool_done(2000)
        return self.pool_manager.wait_idle(timeout_s=5.0)

    def _resume_after_database_restore(self) -> None:
        """Resume watchers & invalidate RAM caches after Restore completes or rolls back."""
        self.pdf_page_cache.clear()
        if self.config.automation.watch_enabled:
            self.folder_watcher.start()
        self.network_watcher.start()

    def _shutdown_background(self, *, close_db: bool | None = None) -> None:
        """Idempotent reverse-topological background shutdown wired to closeEvent and aboutToQuit."""
        if self._bg_shutdown_done:
            return
        self._bg_shutdown_done = True

        try:
            nd = getattr(self, "_new_docs_dialog", None)
            if nd is not None:
                import shiboken6

                if shiboken6.isValid(nd):
                    nd.close()
            self._new_docs_dialog = None
        except Exception:
            pass

        self._progress_timer.stop()
        self._ollama_probe_timer.stop()
        for sig, slot in (
            (self.notification_service.completion_notified, self._completion_alert_signal.emit),
            (self.notification_service.api_key_rotated, self._quota_key_switch_signal.emit),
            (self.notification_service.all_api_keys_exhausted, self._quota_exhausted_signal.emit),
            (self.notification_service.project_notifications_emitted, self._project_notifications_signal.emit),
            (self.network_watcher.status_changed, self._ai_queue_status_signal.emit),
            (self.network_watcher.queue_drained, self._ai_queue_drained_signal.emit),
        ):
            try:
                sig.disconnect(slot)
            except Exception:
                pass

        # 0) Stop all producers first
        self.network_watcher.stop()
        self.folder_watcher.stop()
        self.tray_icon.hide()
        self._ai_drain_slot.shutdown()
        self._kpi_slot.shutdown()
        for view in list(self._instantiated_views.values()):
            shutdown_fn = getattr(view, "shutdown_async", None)
            if callable(shutdown_fn):
                shutdown_fn()

        # 1) Stop shared pool admissions and cancel active QThread job producers
        self.pool_manager.request_stop()
        self.job_manager.shutdown(timeout_ms=5000)
        try:
            from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine

            kill_all = getattr(TesseractOcrEngine, "kill_all_active_processes", None)
            if callable(kill_all):
                kill_all()
        except Exception:
            pass

        # 2) Drain Tier-A -> Tier-B -> Tier-C with bounded deadline
        self.pool_manager.shutdown(timeout_s=6.0)
        wait_ui_thread_pool_done(2000)

        # 3) Terminal DB close last when MainWindow owns DB lifecycle
        should_close_db = self._close_db_on_exit if close_db is None else bool(close_db)
        if should_close_db:
            self.db.close(final=True)

    def quit_application(self) -> None:
        """Cleanly stop background watcher/jobs, hide tray icon, and exit window."""
        self._force_quit = True
        self._shutdown_background()
        self.close()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            app.quit()

    def trim_background_memory(self) -> dict[str, int]:
        """Release PDF preview image cache, SQLite idle page cache, and OS working set when hiding to tray."""
        cleared_pages = self.pdf_page_cache.size()
        self.pdf_page_cache.clear()
        try:
            self.db.shrink_memory()
        except Exception:
            pass
        collected = gc.collect()
        if sys.platform == "win32":
            try:
                ctypes.windll.kernel32.SetProcessWorkingSetSize(-1, -1, -1)
            except Exception:
                pass
        return {"cleared_pages": cleared_pages, "gc_collected": collected}

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.trim_background_memory()

    def closeEvent(self, event: QCloseEvent) -> None:
        if (
            not self._force_quit
            and self._tray_enabled_active
            and self.config.tray.enabled
            and self.config.tray.minimize_to_tray
        ):
            self.hide()
            self.trim_background_memory()
            event.ignore()
            return
        self._shutdown_background()
        super().closeEvent(event)
