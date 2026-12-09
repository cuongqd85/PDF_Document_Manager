"""Configuration management supporting LocalAppData and Portable modes on Windows."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from pdf_doc_manager.infrastructure.security.crypto_store import (
    DpapiBlobCache,
    is_allowed_provider_base_url,
    is_dpapi_token,
    load_secret_list,
    persist_secret_list,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import (
    register_runtime_secrets,
    scrub_secret_text,
)

from pdf_doc_manager.constants import (
    ALL_RENAME_TOKENS,
    APP_SLUG,
    APP_VERSION,
    AUTO_MODEL_ROUTING_MODE,
    DATA_DIR_ENV_VAR,
    DEFAULT_APP_LOG_FILENAME,
    DEFAULT_CONFIG_FILENAME,
    DEFAULT_DB_FILENAME,
    DEFAULT_DEBOUNCE_SECONDS,
    DEFAULT_ERROR_LOG_FILENAME,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_LOG_BACKUP_COUNT,
    DEFAULT_LOG_MAX_BYTES,
    DEFAULT_NETWORK_POLL_INTERVAL_SECONDS,
    DEFAULT_PDF_ENGINE,
    DEFAULT_PROXY_URL,
    DEFAULT_READINESS_DELAY_SECONDS,
    DEFAULT_READINESS_RETRIES,
    DEFAULT_RENAME_TOKENS,
    DEFAULT_REVIEW_CONFIDENCE_THRESHOLD,
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    LOCAL_APPDATA_APP_DIR_NAME,
    MANUAL_MODEL_ROUTING_MODE,
    OFFLINE_POLICY_DEFER_AI,
    PORTABLE_ENV_VAR,
    PORTABLE_FLAG_FILENAME,
    RENAME_DATE_FMT_YYMMDD,
    SAVE_MODE_IN_PLACE,
    STORAGE_PREFERENCE_FILENAME,
    SUPPORTED_GEMINI_MODELS,
    SUPPORTED_OFFLINE_POLICIES,
    SUPPORTED_PDF_ENGINES,
    SUPPORTED_RENAME_DATE_FORMATS,
    SUPPORTED_RENAME_SEPARATORS,
    SUPPORTED_SAVE_MODES,
)

SUPPORTED_OCR_ENGINES = ("auto", "winrt", "tesseract")
SUPPORTED_OCR_MODES = ("AUTO", "SCANNED_ONLY", "LOW_QUALITY_ONLY", "FORCE_ALL")

RENAME_MODE_OFF = "OFF"
RENAME_MODE_MANUAL = "MANUAL_ONLY"
RENAME_MODE_AUTO = "AUTO"
SUPPORTED_RENAME_MODES = (RENAME_MODE_OFF, RENAME_MODE_MANUAL, RENAME_MODE_AUTO)
DEFAULT_POLLING_FALLBACK_SECONDS = 180.0
SUPPORTED_PROXY_CONSENT_STATES = ("unset", "accepted", "declined")
_CONFIG_SAVE_LOCK = threading.RLock()


def _is_local_provider_url(url: str | None) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    parsed = urllib.parse.urlsplit(raw)
    host = (parsed.hostname or "").lower().rstrip(".")
    return host in {"localhost", "127.0.0.1", "::1"}


def parse_api_keys(raw: str | list[str] | None) -> list[str]:
    """Parse newline/comma/semicolon-separated API keys, deduplicating while preserving order."""
    if raw is None:
        return []
    tokens: list[str] = []
    items = raw if isinstance(raw, list) else [raw]
    for item in items:
        for part in str(item).replace(",", "\n").replace(";", "\n").splitlines():
            key = part.strip()
            if key and key not in tokens:
                tokens.append(key)
    return tokens


def detect_project_root() -> Path:
    """Resolve the repository/application root directory (supports frozen PyInstaller builds)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def detect_resource_root() -> Path:
    """Resolve the bundled resources directory in both source and frozen builds."""
    app_resources = detect_project_root() / "resources"
    if app_resources.is_dir():
        return app_resources
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        meipass_resources = Path(meipass).resolve() / "resources"
        if meipass_resources.is_dir():
            return meipass_resources
    return app_resources


def detect_assets_root() -> Path:
    """Resolve the bundled assets directory (e.g. donate_qr.png) in source and frozen builds."""
    app_assets = detect_project_root() / "assets"
    if app_assets.is_dir():
        return app_assets
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        meipass_assets = Path(meipass).resolve() / "assets"
        if meipass_assets.is_dir():
            return meipass_assets
    return app_assets


def is_portable_mode(app_root: Path | None = None) -> bool:
    """Determine whether Portable Mode is enabled via env var or portable.flag."""
    env_val = os.environ.get(PORTABLE_ENV_VAR, "").strip().lower()
    if env_val in {"1", "true", "yes", "on"}:
        return True
    root = app_root or detect_project_root()
    return (root / PORTABLE_FLAG_FILENAME).exists()


def resolve_local_appdata_data_dir() -> Path:
    """Resolve the persistent user-data directory under `%LOCALAPPDATA%\\PDF_Document_Manager`."""
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return (Path(local_app_data) / LOCAL_APPDATA_APP_DIR_NAME).resolve()
    return (Path.home() / f".{LOCAL_APPDATA_APP_DIR_NAME.lower()}").resolve()


def read_storage_preference_mode() -> str | None:
    """Read optional user storage preference ('localappdata' | 'portable') stored outside the app folder."""
    pref_path = resolve_local_appdata_data_dir() / STORAGE_PREFERENCE_FILENAME
    if not pref_path.is_file():
        return None
    try:
        raw = json.loads(pref_path.read_text(encoding="utf-8"))
        mode = str(raw.get("storage_mode") or "").strip().lower()
        return mode if mode in ("localappdata", "portable") else None
    except Exception:
        return None


def write_storage_preference_mode(mode: str) -> Path:
    """Persist user storage preference ('localappdata' | 'portable') under `%LOCALAPPDATA%\\PDF_Document_Manager`."""
    norm = mode.strip().lower()
    if norm not in ("localappdata", "portable"):
        raise ValueError(f"Unsupported storage mode: {mode!r}")
    target_dir = resolve_local_appdata_data_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    pref_path = target_dir / STORAGE_PREFERENCE_FILENAME
    pref_path.write_text(
        json.dumps({"storage_mode": norm}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return pref_path


def resolve_default_base_dir(
    portable: bool | None = None,
    app_root: Path | None = None,
) -> tuple[Path, bool]:
    """Resolve the base storage directory for DB, logs, cache, backups, and config."""
    root = app_root or detect_project_root()

    env_data_dir = os.environ.get(DATA_DIR_ENV_VAR, "").strip()
    if env_data_dir:
        return Path(env_data_dir).expanduser().resolve(), bool(portable)

    # Respect persistent %LOCALAPPDATA%\PDF_Document_Manager preference even after replacing a Portable app folder
    if portable is None:
        env_portable = os.environ.get(PORTABLE_ENV_VAR, "").strip().lower()
        if env_portable not in {"1", "true", "yes", "on"}:
            if read_storage_preference_mode() == "localappdata":
                return resolve_local_appdata_data_dir(), False

    use_portable = is_portable_mode(root) if portable is None else portable
    if use_portable:
        return (root / "portable_data").resolve(), True

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return (Path(local_app_data) / APP_SLUG).resolve(), False

    return (Path.home() / f".{APP_SLUG.lower()}").resolve(), False


@dataclass(slots=True)
class StoragePaths:
    """Resolved directories and file paths used by the application."""

    base_dir: Path
    data_dir: Path
    logs_dir: Path
    cache_dir: Path
    ocr_cache_dir: Path
    backups_dir: Path
    db_path: Path
    config_path: Path
    app_log_path: Path
    error_log_path: Path

    @classmethod
    def from_base_dir(cls, base_dir: Path) -> StoragePaths:
        resolved = base_dir.expanduser().resolve()
        data_dir = resolved / "data"
        logs_dir = resolved / "logs"
        cache_dir = resolved / "cache"
        ocr_cache_dir = cache_dir / "ocr"
        backups_dir = resolved / "backups"
        return cls(
            base_dir=resolved,
            data_dir=data_dir,
            logs_dir=logs_dir,
            cache_dir=cache_dir,
            ocr_cache_dir=ocr_cache_dir,
            backups_dir=backups_dir,
            db_path=data_dir / DEFAULT_DB_FILENAME,
            config_path=resolved / DEFAULT_CONFIG_FILENAME,
            app_log_path=logs_dir / DEFAULT_APP_LOG_FILENAME,
            error_log_path=logs_dir / DEFAULT_ERROR_LOG_FILENAME,
        )


@dataclass(slots=True)
class DatabaseConfig:
    """SQLite database runtime settings."""

    journal_mode: str = "WAL"
    synchronous: str = "NORMAL"
    foreign_keys: bool = True
    busy_timeout_ms: int = 5000


@dataclass(slots=True)
class LoggingConfig:
    """Logging level and rotating file configuration."""

    level: str = "INFO"
    max_bytes: int = DEFAULT_LOG_MAX_BYTES
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT
    console_output: bool = True


@dataclass(slots=True)
class WatcherConfig:
    """Google Drive and local directory monitoring settings."""

    debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS
    readiness_retries: int = DEFAULT_READINESS_RETRIES
    readiness_delay_seconds: float = DEFAULT_READINESS_DELAY_SECONDS
    skip_online_only_files: bool = True
    suggest_rename_on_new: bool = True
    # v1.4.9: open a preview window (info + PDF preview + rename proposal) when new files arrive
    popup_on_new_docs: bool = True
    # v1.4.9: also watch active folders from "Thư mục quét" (not only Settings project dirs)
    watch_scan_folders: bool = True


@dataclass(slots=True)
class PdfEngineConfig:
    """PDF engine selection (pypdfium2 default, pymupdf optional)."""

    preferred_engine: str = DEFAULT_PDF_ENGINE
    fallback_engine: str | None = None


@dataclass(slots=True)
class OcrConfig:
    """Offline OCR pipeline, preprocessing, retry, and cache configuration."""

    engine: str = "auto"
    mode: str = "AUTO"
    language: str = "vie+eng"
    fallback_language: str = "vie"
    default_dpi: int = 200
    retry_dpi: int = 400
    max_retries: int = 2
    max_image_pixels: int = 25_000_000
    max_workers: int = 3
    timeout_seconds: int = 15
    tesseract_cmd: str | None = None
    tessdata_dir: str | None = None
    enable_preprocessing: bool = True
    enable_red_stamp_suppression: bool = True
    enable_cache: bool = True
    smart_early_stop_ocr: bool = True
    smart_early_stop_min_pages: int = 4
    max_ocr_pages_per_doc: int = 8
    max_boundary_prefix_pages: int = 25


@dataclass(slots=True)
class AiProviderEntry:
    """Configuration for one external OpenAI-Compatible AI provider in the Multi-Provider Fallback Pool."""

    id: str
    name: str
    provider_type: str = "openai_compatible"
    enabled: bool = True
    priority: int = 10
    base_url: str = ""
    model: str = ""
    api_keys: list[str] = field(default_factory=list, repr=False)
    supports_vision: bool = True
    requires_api_key: bool = True

    def __post_init__(self) -> None:
        self.id = (self.id or "custom").strip().lower()
        self.name = (self.name or self.id).strip()
        self.provider_type = (self.provider_type or "openai_compatible").strip().lower()
        self.enabled = bool(self.enabled)
        self.priority = max(1, int(self.priority if self.priority is not None else 10))
        self.base_url = (self.base_url or "").strip().rstrip("/")
        self.model = (self.model or "").strip()
        self.api_keys = parse_api_keys(self.api_keys)
        self.supports_vision = bool(self.supports_vision)
        self.requires_api_key = bool(self.requires_api_key)

    def is_ready(self) -> bool:
        if not self.enabled or not self.base_url or not self.model:
            return False
        if self.requires_api_key and not self.api_keys:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "provider_type": self.provider_type,
            "enabled": self.enabled,
            "priority": self.priority,
            "base_url": self.base_url,
            "model": self.model,
            "api_keys": list(self.api_keys),
            "supports_vision": self.supports_vision,
            "requires_api_key": self.requires_api_key,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AiProviderEntry:
        return cls(
            id=str(raw.get("id") or "custom"),
            name=str(raw.get("name") or raw.get("id") or "Custom Provider"),
            provider_type=str(raw.get("provider_type") or "openai_compatible"),
            enabled=bool(raw.get("enabled", True)),
            priority=int(raw.get("priority", 10) or 10),
            base_url=str(raw.get("base_url") or ""),
            model=str(raw.get("model") or ""),
            api_keys=parse_api_keys(raw.get("api_keys", [])),
            supports_vision=bool(raw.get("supports_vision", True)),
            requires_api_key=bool(raw.get("requires_api_key", True)),
        )


@dataclass(slots=True)
class AiConfig:
    """Universal Multi-Provider AI Hub configuration (Gemini primary + OpenAI-compatible fallback pool)."""

    enabled: bool = True
    api_keys: list[str] = field(default_factory=list, repr=False)
    model: str = DEFAULT_GEMINI_MODEL
    model_routing_mode: str = AUTO_MODEL_ROUTING_MODE
    gemini_priority: int = 1
    providers: list[dict[str, Any]] = field(default_factory=list, repr=False)
    timeout_seconds: int = 30
    request_delay_seconds: float = 2.0
    multi_key_delay_seconds: float = 0.8
    header_crop_ratio: float = 0.35
    footer_crop_ratio: float = 0.28
    render_dpi: int = 140
    max_width_px: int = 1280
    jpeg_quality: int = 78
    ai_first_bypass: bool = True
    route_non_admin_text_to_vision: bool = False
    max_parallel_workers: int = 8
    offline_policy: str = OFFLINE_POLICY_DEFER_AI
    network_poll_interval_seconds: float = DEFAULT_NETWORK_POLL_INTERVAL_SECONDS
    use_community_free_proxy: bool = True
    proxy_consent_status: str = "unset"
    proxy_url: str = ""
    strict_local_only: bool = False
    stage2_header_zoom_enabled: bool = True
    routing_strategy: str = "weighted_striping"
    client_install_id: str = ""
    _foreign_api_key_blobs: list[str] = field(default_factory=list, repr=False)
    _foreign_provider_key_blobs: dict[str, list[str]] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        """Serialize public AI configuration fields (excluding internal foreign-blob containers)."""
        return {
            "enabled": bool(self.enabled),
            "api_keys": list(self.api_keys),
            "model": self.model,
            "model_routing_mode": self.model_routing_mode,
            "gemini_priority": int(self.gemini_priority),
            "providers": [dict(p) for p in self.providers],
            "timeout_seconds": int(self.timeout_seconds),
            "request_delay_seconds": float(self.request_delay_seconds),
            "multi_key_delay_seconds": float(self.multi_key_delay_seconds),
            "header_crop_ratio": float(self.header_crop_ratio),
            "footer_crop_ratio": float(self.footer_crop_ratio),
            "render_dpi": int(self.render_dpi),
            "max_width_px": int(self.max_width_px),
            "jpeg_quality": int(self.jpeg_quality),
            "ai_first_bypass": bool(self.ai_first_bypass),
            "route_non_admin_text_to_vision": bool(self.route_non_admin_text_to_vision),
            "max_parallel_workers": int(self.max_parallel_workers),
            "offline_policy": self.offline_policy,
            "network_poll_interval_seconds": float(self.network_poll_interval_seconds),
            "use_community_free_proxy": bool(self.use_community_free_proxy),
            "proxy_consent_status": self.proxy_consent_status,
            "proxy_url": self.proxy_url,
            "strict_local_only": bool(self.strict_local_only),
            "stage2_header_zoom_enabled": bool(self.stage2_header_zoom_enabled),
            "routing_strategy": self.routing_strategy,
            "client_install_id": self.client_install_id,
        }

    def __post_init__(self) -> None:
        rm = (self.model_routing_mode or AUTO_MODEL_ROUTING_MODE).strip().lower()
        if rm not in (AUTO_MODEL_ROUTING_MODE, MANUAL_MODEL_ROUTING_MODE):
            rm = AUTO_MODEL_ROUTING_MODE
        self.model_routing_mode = rm
        self.gemini_priority = max(1, int(self.gemini_priority or 1))
        normalized_providers: list[dict[str, Any]] = []
        for item in self.providers or []:
            if isinstance(item, AiProviderEntry):
                normalized_providers.append(item.to_dict())
            elif isinstance(item, dict):
                normalized_providers.append(AiProviderEntry.from_dict(item).to_dict())
        self.providers = normalized_providers
        pol = (self.offline_policy or OFFLINE_POLICY_DEFER_AI).strip().upper()
        if pol not in SUPPORTED_OFFLINE_POLICIES:
            pol = OFFLINE_POLICY_DEFER_AI
        self.offline_policy = pol
        self.network_poll_interval_seconds = max(
            1.0, float(self.network_poll_interval_seconds or DEFAULT_NETWORK_POLL_INTERVAL_SECONDS)
        )
        consent = (self.proxy_consent_status or "unset").strip().lower()
        self.proxy_consent_status = (
            consent if consent in SUPPORTED_PROXY_CONSENT_STATES else "unset"
        )
        self.proxy_url = (self.proxy_url or "").strip().rstrip("/")
        self.use_community_free_proxy = bool(self.use_community_free_proxy)
        self.strict_local_only = bool(self.strict_local_only)
        self.stage2_header_zoom_enabled = bool(self.stage2_header_zoom_enabled)
        self.routing_strategy = (self.routing_strategy or "weighted_striping").strip().lower()
        self.client_install_id = (self.client_install_id or "").strip()

    def ensure_client_install_id(self) -> str:
        """Return persistent per-installation anonymous X-Client-ID (16-64 safe chars)."""
        cleaned = (self.client_install_id or "").strip()
        if len(cleaned) < 16:
            cleaned = uuid.uuid4().hex
            self.client_install_id = cleaned
        return cleaned

    def effective_proxy_url(self) -> str:
        """Resolve validated HTTPS community proxy URL (explicit -> env -> DEFAULT_PROXY_URL)."""
        candidate = (
            self.proxy_url
            or os.environ.get("PDM_PROXY_URL", "").strip()
            or DEFAULT_PROXY_URL
        ).strip().rstrip("/")
        if candidate and is_allowed_provider_base_url(candidate):
            return candidate
        return ""

    def get_provider_entries(self) -> list[AiProviderEntry]:
        """Return typed external provider entries sorted by priority."""
        entries = [AiProviderEntry.from_dict(p) for p in self.providers if isinstance(p, dict)]
        entries.sort(key=lambda e: (e.priority, e.name.lower()))
        return entries

    def set_provider_entries(self, entries: list[AiProviderEntry]) -> None:
        self.providers = [e.to_dict() for e in entries]

    def has_personal_or_local_provider(self) -> bool:
        """Return True if Gemini BYOK keys or any enabled external/local provider is ready."""
        if not self.enabled:
            return False
        if self.strict_local_only:
            return any(
                e.is_ready() and _is_local_provider_url(e.base_url)
                for e in self.get_provider_entries()
            )
        if self.api_keys:
            return True
        return any(e.is_ready() for e in self.get_provider_entries())

    def has_proxy_ready(self) -> bool:
        """Return True when Zero-Key Community Free Proxy is allowed, consented, and valid HTTPS."""
        return bool(
            self.enabled
            and not self.strict_local_only
            and self.use_community_free_proxy
            and self.proxy_consent_status == "accepted"
            and bool(self.effective_proxy_url())
        )

    def has_any_active_provider(self) -> bool:
        """Return True if local/personal AI OR consented community free proxy is ready."""
        if not self.enabled:
            return False
        return self.has_personal_or_local_provider() or self.has_proxy_ready()

    def recommended_workers(self) -> int:
        """Scale parallel AI workers as `min(8, max(4, total_active_slots * 3))` (1 when no provider)."""
        n = len(self.api_keys)
        for entry in self.get_provider_entries():
            if entry.is_ready():
                n += max(1, len(entry.api_keys))
        if n <= 0:
            return 1
        cap = max(1, int(self.max_parallel_workers or 8))
        return min(cap, max(4, n * 3))


@dataclass(slots=True)
class AutoRenameConfig:
    """Standard file renaming & Ban QLDA archive filing configuration (OFF by default).

    Modes:
    - ``OFF`` (default): Renaming disabled; original filenames strictly preserved.
    - ``MANUAL_ONLY``: Only rename when explicitly triggered via the UI tab/button.
    - ``AUTO``: Automatically rename during folder scan/extraction and background folder watching.
    """

    enabled: bool = False
    mode: str = RENAME_MODE_OFF
    max_summary_words: int = 14
    max_name_length: int = 120
    tokens: list[str] = field(default_factory=lambda: list(DEFAULT_RENAME_TOKENS))
    date_format: str = RENAME_DATE_FMT_YYMMDD
    field_separator: str = "_"
    summary_separator: str = " "
    dedupe_doc_type: bool = True
    omit_empty_placeholders: bool = True
    custom_template: str = ""
    save_mode: str = SAVE_MODE_IN_PLACE
    archive_action: str = "COPY"  # "COPY" or "MOVE"
    target_dir: str | None = None
    naming_schema_version: int = 3

    def __post_init__(self) -> None:
        norm_mode = (self.mode or "").strip().upper()
        if not norm_mode:
            norm_mode = RENAME_MODE_AUTO if self.enabled else RENAME_MODE_OFF
        elif norm_mode == RENAME_MODE_OFF and self.enabled:
            norm_mode = RENAME_MODE_AUTO
        self.mode = norm_mode
        self.enabled = self.mode == RENAME_MODE_AUTO
        self.max_summary_words = max(3, min(25, int(self.max_summary_words or 14)))
        self.max_name_length = max(45, min(200, int(self.max_name_length or 120)))
        cleaned_tokens = [
            t for t in (self.tokens or list(DEFAULT_RENAME_TOKENS)) if t in ALL_RENAME_TOKENS
        ]
        self.tokens = cleaned_tokens or list(DEFAULT_RENAME_TOKENS)
        df = (self.date_format or RENAME_DATE_FMT_YYMMDD).strip().upper()
        self.date_format = df if df in SUPPORTED_RENAME_DATE_FORMATS else RENAME_DATE_FMT_YYMMDD
        fsep = self.field_separator if self.field_separator in SUPPORTED_RENAME_SEPARATORS else "_"
        self.field_separator = fsep
        ssep = self.summary_separator if self.summary_separator in SUPPORTED_RENAME_SEPARATORS else " "
        self.summary_separator = ssep
        self.naming_schema_version = max(1, int(self.naming_schema_version or 3))
        self.dedupe_doc_type = bool(self.dedupe_doc_type)
        self.omit_empty_placeholders = bool(self.omit_empty_placeholders)
        self.custom_template = str(self.custom_template or "").strip()
        sm = (self.save_mode or SAVE_MODE_IN_PLACE).strip().upper()
        self.save_mode = sm if sm in SUPPORTED_SAVE_MODES else SAVE_MODE_IN_PLACE
        aa = (self.archive_action or "COPY").strip().upper()
        self.archive_action = aa if aa in ("COPY", "MOVE") else "COPY"

    def set_mode(self, mode: str) -> None:
        norm = (mode or RENAME_MODE_OFF).strip().upper()
        if norm not in SUPPORTED_RENAME_MODES:
            raise ValueError(f"Unsupported rename mode: {mode!r}")
        self.mode = norm
        self.enabled = norm == RENAME_MODE_AUTO

    def allows_auto(self) -> bool:
        return self.mode == RENAME_MODE_AUTO or bool(self.enabled)

    def allows_manual(self) -> bool:
        return self.mode in (RENAME_MODE_MANUAL, RENAME_MODE_AUTO)


@dataclass(slots=True)
class AutomationConfig:
    """Folder watching (watchdog OS events + configurable 180s fallback poll) for Inbox and Project folders + Excel auto-append."""

    watch_enabled: bool = False
    inbox_dir: str | None = None
    project_dirs: list[str] = field(default_factory=list)
    project_rules: list[dict[str, Any]] = field(default_factory=list)
    excel_filename: str = "Danh_muc_van_ban.xlsx"
    pending_retry_seconds: float = 10.0
    stable_wait_seconds: float = 2.0
    polling_interval_seconds: float = DEFAULT_POLLING_FALLBACK_SECONDS
    watched_extensions: list[str] = field(default_factory=lambda: [".pdf", ".docx"])


@dataclass(slots=True)
class SmartFilingConfig:
    """v1.3.0 Smart Project Folder Architecture & Auto-Filing settings."""

    auto_filing_enabled: bool = False
    confidence_threshold: float = DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD
    route_low_confidence_to_inbox: bool = True

    def __post_init__(self) -> None:
        self.auto_filing_enabled = bool(self.auto_filing_enabled)
        thr = float(self.confidence_threshold if self.confidence_threshold is not None else DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD)
        self.confidence_threshold = max(0.0, min(1.0, thr))
        self.route_low_confidence_to_inbox = bool(self.route_low_confidence_to_inbox)


@dataclass(slots=True)
class TrayConfig:
    """Windows System Tray behavior (QSystemTrayIcon) and completion chime."""

    enabled: bool = True
    minimize_to_tray: bool = True
    show_notifications: bool = True
    sound_enabled: bool = True


@dataclass(slots=True)
class AppConfig:
    """Top-level application configuration."""

    app_version: str = APP_VERSION
    portable_mode: bool = False
    offline_only: bool = True
    review_confidence_threshold: float = DEFAULT_REVIEW_CONFIDENCE_THRESHOLD
    auto_link_references_on_scan: bool = False
    paths: StoragePaths = field(
        default_factory=lambda: StoragePaths.from_base_dir(
            resolve_default_base_dir()[0]
        )
    )
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    watcher: WatcherConfig = field(default_factory=WatcherConfig)
    pdf_engine: PdfEngineConfig = field(default_factory=PdfEngineConfig)
    ocr: OcrConfig = field(default_factory=OcrConfig)
    ai: AiConfig = field(default_factory=AiConfig)
    auto_rename: AutoRenameConfig = field(default_factory=AutoRenameConfig)
    smart_filing: SmartFilingConfig = field(default_factory=SmartFilingConfig)
    automation: AutomationConfig = field(default_factory=AutomationConfig)
    tray: TrayConfig = field(default_factory=TrayConfig)
    custom_classification_rules: list[dict[str, Any]] = field(default_factory=list)
    config_schema_version: int = 2
    needs_dpapi_migration: bool = field(default=False, repr=False)
    recovered_from_backup: bool = field(default=False, repr=False)
    load_error: str | None = field(default=None, repr=False)
    _dpapi_cache: DpapiBlobCache = field(default_factory=DpapiBlobCache, repr=False)

    @property
    def undecryptable_key_count(self) -> int:
        """Number of foreign-machine DPAPI API key blobs preserved verbatim on disk."""
        total = len(self.ai._foreign_api_key_blobs)
        for blobs in self.ai._foreign_provider_key_blobs.values():
            total += len(blobs)
        return total

    def clear_foreign_secret_blobs(self) -> None:
        """Discard preserved foreign-machine DPAPI blobs (only on explicit user overwrite)."""
        self.ai._foreign_api_key_blobs.clear()
        self.ai._foreign_provider_key_blobs.clear()

    @classmethod
    def create(
        cls,
        base_dir: Path | None = None,
        portable: bool | None = None,
        app_root: Path | None = None,
    ) -> AppConfig:
        """Create an AppConfig using explicit base_dir or Windows/Portable defaults."""
        if base_dir is not None:
            resolved_base = base_dir.expanduser().resolve()
            use_portable = bool(portable)
        else:
            resolved_base, use_portable = resolve_default_base_dir(
                portable=portable,
                app_root=app_root,
            )

        return cls(
            portable_mode=use_portable,
            paths=StoragePaths.from_base_dir(resolved_base),
        )

    def ensure_directories(self) -> None:
        """Create required application storage directories if missing."""
        for directory in (
            self.paths.base_dir,
            self.paths.data_dir,
            self.paths.logs_dir,
            self.paths.cache_dir,
            self.paths.ocr_cache_dir,
            self.paths.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        """Validate configuration invariants."""
        if self.pdf_engine.preferred_engine not in SUPPORTED_PDF_ENGINES:
            raise ValueError(
                f"Unsupported PDF engine: {self.pdf_engine.preferred_engine!r}. "
                f"Supported: {SUPPORTED_PDF_ENGINES}"
            )
        if self.ocr.engine not in SUPPORTED_OCR_ENGINES:
            raise ValueError(
                f"Unsupported OCR engine: {self.ocr.engine!r}. "
                f"Supported: {SUPPORTED_OCR_ENGINES}"
            )
        if self.ocr.mode not in SUPPORTED_OCR_MODES:
            raise ValueError(
                f"Unsupported OCR mode: {self.ocr.mode!r}. "
                f"Supported: {SUPPORTED_OCR_MODES}"
            )
        if self.ocr.default_dpi < 72 or self.ocr.retry_dpi < 72:
            raise ValueError("OCR DPI must be >= 72")
        if self.ocr.max_retries < 0:
            raise ValueError("OCR max_retries must be >= 0")
        if self.ocr.max_workers < 1:
            raise ValueError("OCR max_workers must be >= 1")
        if self.ocr.smart_early_stop_min_pages < 2:
            raise ValueError("OCR smart_early_stop_min_pages must be >= 2")
        if self.ocr.max_ocr_pages_per_doc < 2:
            raise ValueError("OCR max_ocr_pages_per_doc must be >= 2")
        if self.ocr.max_boundary_prefix_pages < 5:
            raise ValueError("OCR max_boundary_prefix_pages must be >= 5")
        if not (0.0 <= self.review_confidence_threshold <= 1.0):
            raise ValueError("review_confidence_threshold must be between 0.0 and 1.0")
        if self.watcher.debounce_seconds < 0:
            raise ValueError("debounce_seconds must be >= 0")
        if self.database.busy_timeout_ms < 0:
            raise ValueError("busy_timeout_ms must be >= 0")
        if self.ai.timeout_seconds < 5:
            raise ValueError("AI timeout_seconds must be >= 5")
        if self.ai.request_delay_seconds < 0:
            raise ValueError("AI request_delay_seconds must be >= 0")
        if self.ai.multi_key_delay_seconds < 0:
            raise ValueError("AI multi_key_delay_seconds must be >= 0")
        if not (0.15 <= self.ai.header_crop_ratio <= 0.70):
            raise ValueError("AI header_crop_ratio must be between 0.15 and 0.70")
        if not (0.15 <= self.ai.footer_crop_ratio <= 0.70):
            raise ValueError("AI footer_crop_ratio must be between 0.15 and 0.70")
        if self.ai.render_dpi < 100:
            raise ValueError("AI render_dpi must be >= 100")
        if not (30 <= self.ai.jpeg_quality <= 100):
            raise ValueError("AI jpeg_quality must be between 30 and 100")
        if self.ai.max_parallel_workers < 1:
            raise ValueError("AI max_parallel_workers must be >= 1")
        if self.auto_rename.mode not in SUPPORTED_RENAME_MODES:
            raise ValueError(
                f"Unsupported auto_rename.mode: {self.auto_rename.mode!r}. "
                f"Supported: {SUPPORTED_RENAME_MODES}"
            )
        if self.automation.pending_retry_seconds < 1:
            raise ValueError("automation.pending_retry_seconds must be >= 1")
        if self.automation.polling_interval_seconds <= 0:
            raise ValueError("automation.polling_interval_seconds must be > 0")

    def to_dict(self) -> dict[str, Any]:
        """Serialize in-memory configuration to a JSON-compatible dictionary."""
        return {
            "app_version": self.app_version,
            "config_schema_version": int(self.config_schema_version),
            "portable_mode": self.portable_mode,
            "offline_only": self.offline_only,
            "review_confidence_threshold": self.review_confidence_threshold,
            "auto_link_references_on_scan": self.auto_link_references_on_scan,
            "database": asdict(self.database),
            "logging": asdict(self.logging),
            "watcher": asdict(self.watcher),
            "pdf_engine": asdict(self.pdf_engine),
            "ocr": asdict(self.ocr),
            "ai": self.ai.to_dict(),
            "auto_rename": asdict(self.auto_rename),
            "smart_filing": asdict(self.smart_filing),
            "automation": asdict(self.automation),
            "tray": asdict(self.tray),
            "custom_classification_rules": list(self.custom_classification_rules),
        }

    def to_persisted_dict(self) -> dict[str, Any]:
        """Serialize configuration for disk storage, protecting all API keys via Windows DPAPI
        and preserving both in-list and orphaned foreign-machine DPAPI blobs verbatim (P2.1-A / C1)."""
        with _CONFIG_SAVE_LOCK:
            data = self.to_dict()
            ai_data = dict(data["ai"])
            if sys.platform == "win32":
                ai_data["api_keys"] = persist_secret_list(
                    self.ai.api_keys,
                    self.ai._foreign_api_key_blobs,
                    self._dpapi_cache,
                )
                protected_providers: list[dict[str, Any]] = []
                present_pids: set[str] = set()
                for p_item in ai_data.get("providers") or []:
                    if not isinstance(p_item, dict):
                        continue
                    p_copy = dict(p_item)
                    pid = str(p_copy.get("id") or "custom").strip().lower()
                    present_pids.add(pid)
                    foreign_p_blobs = self.ai._foreign_provider_key_blobs.get(pid, [])
                    p_copy["api_keys"] = persist_secret_list(
                        parse_api_keys(p_copy.get("api_keys", [])),
                        foreign_p_blobs,
                        self._dpapi_cache,
                    )
                    protected_providers.append(p_copy)
                ai_data["providers"] = protected_providers
                orphans: dict[str, list[str]] = {}
                for pid, blobs in self.ai._foreign_provider_key_blobs.items():
                    if pid not in present_pids and blobs:
                        valid = [b for b in blobs if isinstance(b, str) and is_dpapi_token(b)]
                        if valid:
                            orphans[pid] = valid
                if orphans:
                    ai_data["orphan_provider_key_blobs"] = orphans
            else:
                orphans = {
                    pid: [b for b in blobs if isinstance(b, str) and is_dpapi_token(b)]
                    for pid, blobs in self.ai._foreign_provider_key_blobs.items()
                    if blobs
                }
                if orphans:
                    ai_data["orphan_provider_key_blobs"] = orphans
            data["ai"] = ai_data
            return data

    def register_secrets_for_redaction(self) -> None:
        """Register all decrypted runtime API keys with the global SecretScrubber."""
        secrets_list: list[str] = list(self.ai.api_keys)
        for ent in self.ai.get_provider_entries():
            secrets_list.extend(ent.api_keys)
        register_runtime_secrets(secrets_list)

    def save(self, path: Path | None = None) -> Path:
        """Persist configuration atomically to JSON with last-known-good .bak & DPAPI secrets."""
        with _CONFIG_SAVE_LOCK:
            self.validate()
            self.ensure_directories()
            self.register_secrets_for_redaction()
            target = path or self.paths.config_path
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                with contextlib.suppress(OSError, ValueError):
                    existing = json.loads(target.read_text(encoding="utf-8"))
                    if isinstance(existing, dict):
                        shutil.copy2(target, target.with_name(target.name + ".bak"))
            payload = json.dumps(self.to_persisted_dict(), indent=2, ensure_ascii=False)
            fd, tmp_name = tempfile.mkstemp(
                prefix=target.name + ".",
                suffix=".tmp",
                dir=str(target.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_name, target)
                self.needs_dpapi_migration = False
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp_name)
            return target

    def apply_persisted_dict(self, raw: dict[str, Any]) -> None:
        """Apply persisted JSON configuration fields without altering resolved storage paths."""
        self.offline_only = bool(raw.get("offline_only", self.offline_only))
        self.review_confidence_threshold = float(
            raw.get("review_confidence_threshold", self.review_confidence_threshold)
        )
        self.auto_link_references_on_scan = bool(
            raw.get("auto_link_references_on_scan", self.auto_link_references_on_scan)
        )
        if isinstance(raw.get("database"), dict):
            db_raw = raw["database"]
            self.database = DatabaseConfig(
                journal_mode=str(db_raw.get("journal_mode", self.database.journal_mode)),
                synchronous=str(db_raw.get("synchronous", self.database.synchronous)),
                foreign_keys=bool(db_raw.get("foreign_keys", self.database.foreign_keys)),
                busy_timeout_ms=int(
                    db_raw.get("busy_timeout_ms", self.database.busy_timeout_ms)
                ),
            )
        if isinstance(raw.get("logging"), dict):
            log_raw = raw["logging"]
            self.logging = LoggingConfig(
                level=str(log_raw.get("level", self.logging.level)),
                max_bytes=int(log_raw.get("max_bytes", self.logging.max_bytes)),
                backup_count=int(log_raw.get("backup_count", self.logging.backup_count)),
                console_output=bool(
                    log_raw.get("console_output", self.logging.console_output)
                ),
            )
        if isinstance(raw.get("watcher"), dict):
            w_raw = raw["watcher"]
            self.watcher = WatcherConfig(
                debounce_seconds=float(
                    w_raw.get("debounce_seconds", self.watcher.debounce_seconds)
                ),
                readiness_retries=int(
                    w_raw.get("readiness_retries", self.watcher.readiness_retries)
                ),
                readiness_delay_seconds=float(
                    w_raw.get(
                        "readiness_delay_seconds", self.watcher.readiness_delay_seconds
                    )
                ),
                skip_online_only_files=bool(
                    w_raw.get(
                        "skip_online_only_files", self.watcher.skip_online_only_files
                    )
                ),
                suggest_rename_on_new=bool(
                    w_raw.get(
                        "suggest_rename_on_new", self.watcher.suggest_rename_on_new
                    )
                ),
                popup_on_new_docs=bool(
                    w_raw.get("popup_on_new_docs", self.watcher.popup_on_new_docs)
                ),
                watch_scan_folders=bool(
                    w_raw.get("watch_scan_folders", self.watcher.watch_scan_folders)
                ),
            )
        if isinstance(raw.get("pdf_engine"), dict):
            p_raw = raw["pdf_engine"]
            self.pdf_engine = PdfEngineConfig(
                preferred_engine=str(
                    p_raw.get("preferred_engine", self.pdf_engine.preferred_engine)
                ),
                fallback_engine=p_raw.get(
                    "fallback_engine", self.pdf_engine.fallback_engine
                ),
            )
        if isinstance(raw.get("ocr"), dict):
            o_raw = raw["ocr"]
            self.ocr = OcrConfig(
                engine=str(o_raw.get("engine", self.ocr.engine)),
                mode=str(o_raw.get("mode", self.ocr.mode)),
                language=str(o_raw.get("language", self.ocr.language)),
                fallback_language=str(
                    o_raw.get("fallback_language", self.ocr.fallback_language)
                ),
                default_dpi=int(o_raw.get("default_dpi", self.ocr.default_dpi)),
                retry_dpi=int(o_raw.get("retry_dpi", self.ocr.retry_dpi)),
                max_retries=int(o_raw.get("max_retries", self.ocr.max_retries)),
                max_image_pixels=int(
                    o_raw.get("max_image_pixels", self.ocr.max_image_pixels)
                ),
                max_workers=int(o_raw.get("max_workers", self.ocr.max_workers)),
                timeout_seconds=int(
                    o_raw.get("timeout_seconds", self.ocr.timeout_seconds)
                ),
                tesseract_cmd=o_raw.get("tesseract_cmd", self.ocr.tesseract_cmd),
                tessdata_dir=o_raw.get("tessdata_dir", self.ocr.tessdata_dir),
                enable_preprocessing=bool(
                    o_raw.get("enable_preprocessing", self.ocr.enable_preprocessing)
                ),
                enable_red_stamp_suppression=bool(
                    o_raw.get(
                        "enable_red_stamp_suppression",
                        self.ocr.enable_red_stamp_suppression,
                    )
                ),
                enable_cache=bool(o_raw.get("enable_cache", self.ocr.enable_cache)),
                smart_early_stop_ocr=bool(
                    o_raw.get("smart_early_stop_ocr", self.ocr.smart_early_stop_ocr)
                ),
                smart_early_stop_min_pages=int(
                    o_raw.get(
                        "smart_early_stop_min_pages",
                        self.ocr.smart_early_stop_min_pages,
                    )
                ),
                max_ocr_pages_per_doc=int(
                    o_raw.get(
                        "max_ocr_pages_per_doc",
                        self.ocr.max_ocr_pages_per_doc,
                    )
                ),
                max_boundary_prefix_pages=int(
                    o_raw.get(
                        "max_boundary_prefix_pages",
                        self.ocr.max_boundary_prefix_pages,
                    )
                ),
            )
        if isinstance(raw.get("ai"), dict):
            a_raw = raw["ai"]
            raw_keys_in = a_raw.get("api_keys", self.ai.api_keys)
            parsed_raw_keys = (
                list(raw_keys_in)
                if isinstance(raw_keys_in, list)
                else parse_api_keys(raw_keys_in)
            )
            had_plaintext_on_disk = False
            if sys.platform == "win32":
                secret_list, had_plain_main = load_secret_list(
                    parsed_raw_keys, cache=self._dpapi_cache
                )
                decoded_keys = secret_list.plaintext
                foreign_main = secret_list.foreign_blobs
                had_plaintext_on_disk = had_plaintext_on_disk or had_plain_main
            else:
                decoded_keys = parse_api_keys(parsed_raw_keys)
                foreign_main = []

            raw_providers = a_raw.get("providers", self.ai.providers)
            decoded_providers: list[dict[str, Any]] = []
            foreign_prov_blobs: dict[str, list[str]] = {}
            if isinstance(raw_providers, list):
                for p_item in raw_providers:
                    if not isinstance(p_item, dict):
                        continue
                    p_copy = dict(p_item)
                    pid = str(p_copy.get("id") or "custom").strip().lower()
                    p_raw_keys = p_copy.get("api_keys", [])
                    p_list = (
                        list(p_raw_keys)
                        if isinstance(p_raw_keys, list)
                        else parse_api_keys(p_raw_keys)
                    )
                    if sys.platform == "win32":
                        p_sec, had_plain_p = load_secret_list(
                            p_list, cache=self._dpapi_cache
                        )
                        p_copy["api_keys"] = p_sec.plaintext
                        if p_sec.foreign_blobs:
                            foreign_prov_blobs[pid] = p_sec.foreign_blobs
                        had_plaintext_on_disk = had_plaintext_on_disk or had_plain_p
                    else:
                        p_copy["api_keys"] = parse_api_keys(p_list)
                    # Migrate legacy paid OpenRouter slug -> free vision router (v1.4.0)
                    if pid == "openrouter" and str(p_copy.get("model") or "").strip() == "google/gemini-2.5-flash-lite":
                        p_copy["model"] = "openrouter/free"
                    decoded_providers.append(p_copy)
            else:
                decoded_providers = list(self.ai.providers)
                foreign_prov_blobs = dict(self.ai._foreign_provider_key_blobs)

            raw_orphans = a_raw.get("orphan_provider_key_blobs")
            if isinstance(raw_orphans, dict):
                for opid, oblobs in raw_orphans.items():
                    if not isinstance(oblobs, list):
                        continue
                    norm_opid = str(opid or "custom").strip().lower()
                    bucket = foreign_prov_blobs.setdefault(norm_opid, [])
                    for blob in oblobs:
                        if isinstance(blob, str) and is_dpapi_token(blob) and blob not in bucket:
                            bucket.append(blob)

            self.needs_dpapi_migration = had_plaintext_on_disk
            self.ai = AiConfig(
                enabled=bool(a_raw.get("enabled", self.ai.enabled)),
                api_keys=decoded_keys,
                model=str(a_raw.get("model", self.ai.model) or DEFAULT_GEMINI_MODEL).strip(),
                model_routing_mode=str(
                    a_raw.get("model_routing_mode", self.ai.model_routing_mode)
                    or AUTO_MODEL_ROUTING_MODE
                ).strip(),
                gemini_priority=int(a_raw.get("gemini_priority", self.ai.gemini_priority) or 1),
                providers=decoded_providers,
                timeout_seconds=int(
                    a_raw.get("timeout_seconds", self.ai.timeout_seconds)
                ),
                request_delay_seconds=float(
                    a_raw.get("request_delay_seconds", self.ai.request_delay_seconds)
                ),
                multi_key_delay_seconds=float(
                    a_raw.get("multi_key_delay_seconds", self.ai.multi_key_delay_seconds)
                ),
                header_crop_ratio=float(
                    a_raw.get("header_crop_ratio", self.ai.header_crop_ratio)
                ),
                footer_crop_ratio=float(
                    a_raw.get("footer_crop_ratio", self.ai.footer_crop_ratio)
                ),
                render_dpi=int(a_raw.get("render_dpi", self.ai.render_dpi)),
                max_width_px=int(a_raw.get("max_width_px", self.ai.max_width_px)),
                jpeg_quality=int(a_raw.get("jpeg_quality", self.ai.jpeg_quality)),
                ai_first_bypass=bool(a_raw.get("ai_first_bypass", self.ai.ai_first_bypass)),
                route_non_admin_text_to_vision=bool(
                    a_raw.get(
                        "route_non_admin_text_to_vision",
                        self.ai.route_non_admin_text_to_vision,
                    )
                ),
                max_parallel_workers=int(
                    a_raw.get("max_parallel_workers", self.ai.max_parallel_workers)
                ),
                offline_policy=str(
                    a_raw.get("offline_policy", self.ai.offline_policy) or OFFLINE_POLICY_DEFER_AI
                ),
                network_poll_interval_seconds=float(
                    a_raw.get(
                        "network_poll_interval_seconds",
                        self.ai.network_poll_interval_seconds,
                    )
                ),
                use_community_free_proxy=bool(
                    a_raw.get("use_community_free_proxy", self.ai.use_community_free_proxy)
                ),
                proxy_consent_status=str(
                    a_raw.get("proxy_consent_status", self.ai.proxy_consent_status) or "unset"
                ),
                proxy_url=str(a_raw.get("proxy_url", self.ai.proxy_url) or ""),
                strict_local_only=bool(
                    a_raw.get("strict_local_only", self.ai.strict_local_only)
                ),
                stage2_header_zoom_enabled=bool(
                    a_raw.get("stage2_header_zoom_enabled", self.ai.stage2_header_zoom_enabled)
                ),
                routing_strategy=str(
                    a_raw.get("routing_strategy", self.ai.routing_strategy) or "weighted_striping"
                ),
                client_install_id=str(
                    a_raw.get("client_install_id", self.ai.client_install_id) or ""
                ),
                _foreign_api_key_blobs=foreign_main,
                _foreign_provider_key_blobs=foreign_prov_blobs,
            )
        if isinstance(raw.get("auto_rename"), dict):
            r_raw = raw["auto_rename"]
            raw_enabled = bool(r_raw.get("enabled", self.auto_rename.enabled))
            if "mode" in r_raw and r_raw.get("mode"):
                raw_mode = str(r_raw["mode"]).strip().upper()
                raw_enabled = raw_mode == RENAME_MODE_AUTO
            else:
                raw_mode = RENAME_MODE_AUTO if raw_enabled else RENAME_MODE_OFF
            raw_tokens = r_raw.get("tokens", self.auto_rename.tokens)
            raw_schema_ver = int(r_raw.get("naming_schema_version", 1) or 1)
            raw_ssep = str(r_raw.get("summary_separator", self.auto_rename.summary_separator))
            raw_max_words = int(
                r_raw.get("max_summary_words", self.auto_rename.max_summary_words)
            )
            raw_custom_tpl = str(
                r_raw.get("custom_template", self.auto_rename.custom_template) or ""
            )
            # v1.4.26/v1.4.27 one-time upgrade:
            # - v1 -> v2: migrate legacy default hyphen summary separator ("-") -> space (" ")
            # - v1/v2 -> v3: expand default max_summary_words (8 or 10 -> 14) so summaries stay complete
            if not raw_custom_tpl.strip():
                if raw_schema_ver < 2 and raw_ssep == "-":
                    raw_ssep = " "
                if raw_schema_ver < 3 and raw_max_words in (8, 10):
                    raw_max_words = 14
            self.auto_rename = AutoRenameConfig(
                enabled=raw_enabled,
                mode=raw_mode,
                max_summary_words=raw_max_words,
                max_name_length=int(
                    r_raw.get("max_name_length", self.auto_rename.max_name_length)
                ),
                tokens=list(raw_tokens) if isinstance(raw_tokens, list) else list(self.auto_rename.tokens),
                date_format=str(
                    r_raw.get("date_format", self.auto_rename.date_format) or RENAME_DATE_FMT_YYMMDD
                ),
                field_separator=str(
                    r_raw.get("field_separator", self.auto_rename.field_separator)
                ),
                summary_separator=raw_ssep,
                dedupe_doc_type=bool(
                    r_raw.get("dedupe_doc_type", self.auto_rename.dedupe_doc_type)
                ),
                omit_empty_placeholders=bool(
                    r_raw.get(
                        "omit_empty_placeholders",
                        self.auto_rename.omit_empty_placeholders,
                    )
                ),
                custom_template=raw_custom_tpl,
                save_mode=str(r_raw.get("save_mode", self.auto_rename.save_mode) or SAVE_MODE_IN_PLACE),
                archive_action=str(r_raw.get("archive_action", self.auto_rename.archive_action) or "COPY"),
                target_dir=(str(r_raw["target_dir"]) if r_raw.get("target_dir") else None),
                naming_schema_version=3,
            )
        if isinstance(raw.get("smart_filing"), dict):
            sf_raw = raw["smart_filing"]
            self.smart_filing = SmartFilingConfig(
                auto_filing_enabled=bool(
                    sf_raw.get("auto_filing_enabled", self.smart_filing.auto_filing_enabled)
                ),
                confidence_threshold=float(
                    sf_raw.get("confidence_threshold", self.smart_filing.confidence_threshold)
                ),
                route_low_confidence_to_inbox=bool(
                    sf_raw.get(
                        "route_low_confidence_to_inbox",
                        self.smart_filing.route_low_confidence_to_inbox,
                    )
                ),
            )
        if isinstance(raw.get("automation"), dict):
            m_raw = raw["automation"]
            cur = self.automation
            rules = m_raw.get("project_rules", cur.project_rules)
            exts = m_raw.get("watched_extensions", cur.watched_extensions)
            self.automation = AutomationConfig(
                watch_enabled=bool(m_raw.get("watch_enabled", cur.watch_enabled)),
                inbox_dir=(str(m_raw["inbox_dir"]) if m_raw.get("inbox_dir") else None),
                project_dirs=[str(p) for p in (m_raw.get("project_dirs") or []) if str(p).strip()],
                project_rules=[dict(r) for r in rules if isinstance(r, dict)] if isinstance(rules, list) else [],
                excel_filename=str(m_raw.get("excel_filename", cur.excel_filename) or cur.excel_filename),
                pending_retry_seconds=float(
                    m_raw.get("pending_retry_seconds", cur.pending_retry_seconds)
                ),
                stable_wait_seconds=float(
                    m_raw.get("stable_wait_seconds", cur.stable_wait_seconds)
                ),
                polling_interval_seconds=float(
                    m_raw.get("polling_interval_seconds", cur.polling_interval_seconds)
                ),
                watched_extensions=[str(e).lower() for e in exts] if isinstance(exts, list) else list(cur.watched_extensions),
            )
        if isinstance(raw.get("tray"), dict):
            t_raw = raw["tray"]
            self.tray = TrayConfig(
                enabled=bool(t_raw.get("enabled", self.tray.enabled)),
                minimize_to_tray=bool(t_raw.get("minimize_to_tray", self.tray.minimize_to_tray)),
                show_notifications=bool(
                    t_raw.get("show_notifications", self.tray.show_notifications)
                ),
                sound_enabled=bool(
                    t_raw.get("sound_enabled", self.tray.sound_enabled)
                ),
            )
        if isinstance(raw.get("custom_classification_rules"), list):
            self.custom_classification_rules = [
                dict(r) for r in raw["custom_classification_rules"] if isinstance(r, dict)
            ]
        self.validate()
        self.register_secrets_for_redaction()

    @classmethod
    def load(
        cls,
        base_dir: Path | None = None,
        portable: bool | None = None,
        app_root: Path | None = None,
    ) -> AppConfig:
        """Load persisted JSON configuration, quarantining corrupt files and recovering from .bak (C3)."""
        cfg = cls.create(base_dir=base_dir, portable=portable, app_root=app_root)
        path = cfg.paths.config_path
        bak = path.with_name(path.name + ".bak")
        for candidate in (path, bak):
            if not candidate.exists():
                continue
            try:
                raw = json.loads(candidate.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("Cấu trúc gốc config.json không phải JSON object.")
                cfg.apply_persisted_dict(raw)
                cfg.recovered_from_backup = candidate is bak
                return cfg
            except (OSError, ValueError) as exc:
                if candidate is path:
                    quarantine = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
                    with contextlib.suppress(OSError):
                        os.replace(path, quarantine)
                cfg.load_error = scrub_secret_text(str(exc))[:300]
        return cfg
