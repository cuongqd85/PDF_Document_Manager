"""Application-wide constants for PDF Document Manager v1.4.30."""

from __future__ import annotations

APP_NAME = "PDF Document Manager"
APP_SLUG = "PDFDocumentManager"
APP_VERSION = "1.4.30"
APP_AUTHOR = "Nguyễn Hoàng Cường"
APP_COPYRIGHT = "Copyright © 2026 Nguyễn Hoàng Cường"
APP_COPYRIGHT_FULL = "Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved."

DONATE_ACCOUNT_OWNER = "NGUYỄN HOÀNG CƯỜNG"
DONATE_ACCOUNT_NUMBER = "PSP2632619700000020"
DONATE_CHANNEL = "Ví MoMo hoặc Quét mã VietQR qua mọi ứng dụng ngân hàng"
DONATE_SUGGESTED_NOTE = "Ung ho PDF Document Manager"

EXTRACTION_PIPELINE_VERSION = "3.10.0"

# v1.3.1 Universal Multi-Provider AI Hub & Gemini flash-lite-latest Default Routing
AUTO_MODEL_ROUTING_MODE = "auto"
MANUAL_MODEL_ROUTING_MODE = "manual"
AUTO_MODEL_ROUTING_LABEL = "Tự động theo tính chất công việc (Khuyên dùng)"
MANUAL_MODEL_ROUTING_LABEL = "Chọn thủ công 1 model cố định"

DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
# Default Zero-Key Community Free Proxy (Cloudflare Worker Free Tier; overridable via PDM_PROXY_URL / AiConfig.proxy_url)
DEFAULT_PROXY_URL = "https://pdm-free-vision-proxy.cuongqd.workers.dev/v1"
# Public free multimodal bucket in Google AI Studio with independent RPD/RPM limits
GEMMA_FREE_VISION_MODEL = "gemma-3-27b-it"
FAST_SCAN_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-3.8-flash-lite",
    "gemini-3.5-flash-lite",
    "gemma-3-27b-it",
)
REASONING_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
)
SUPPORTED_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-3.8-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
    "gemma-3-27b-it",
)
CUSTOM_SELECTABLE_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-3-flash-preview",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-3.8-flash-lite",
    "gemini-4-hydrogen",
    "gemini-4-neon",
)
CONNECTION_TEST_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-3.8-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
)
VERTEX_EXPRESS_FALLBACK_MODELS: tuple[str, ...] = CONNECTION_TEST_FALLBACK_MODELS
DEPRECATED_GEMINI_MODEL_PREFIXES: tuple[str, ...] = (
    "gemini-2.0-",
    "gemini-1.5-",
    "gemini-1.0-",
)

# Direct browser key-creation portals (zero Playwright overhead)
AI_STUDIO_APIKEY_URL = "https://aistudio.google.com/apikey"
GROQ_APIKEY_URL = "https://console.groq.com/keys"
OPENROUTER_APIKEY_URL = "https://openrouter.ai/keys"
MISTRAL_APIKEY_URL = "https://console.mistral.ai/api-keys/"

# Built-in 1-click OpenAI-Compatible AI Provider Presets
OPENAI_COMPATIBLE_PRESETS: dict[str, dict[str, object]] = {
    "groq": {
        "id": "groq",
        "name": "Groq",
        "provider_type": "openai_compatible",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "qwen/qwen3.8-27b",
        "supports_vision": True,
        "requires_api_key": True,
        "key_prefix": "gsk_",
        "keys_url": GROQ_APIKEY_URL,
        "priority": 2,
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter (Free Router)",
        "provider_type": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openrouter/free",
        "supports_vision": True,
        "requires_api_key": True,
        "key_prefix": "sk-or-",
        "keys_url": OPENROUTER_APIKEY_URL,
        "priority": 3,
    },
    "mistral": {
        "id": "mistral",
        "name": "Mistral AI",
        "provider_type": "openai_compatible",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-small-latest",
        "supports_vision": True,
        "requires_api_key": True,
        "key_prefix": "",
        "keys_url": MISTRAL_APIKEY_URL,
        "priority": 4,
    },
    "deepseek": {
        "id": "deepseek",
        "name": "DeepSeek",
        "provider_type": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "supports_vision": False,
        "requires_api_key": True,
        "key_prefix": "sk-",
        "keys_url": "https://platform.deepseek.com/api_keys",
        "priority": 5,
    },
    "qwen": {
        "id": "qwen",
        "name": "Qwen / DashScope",
        "provider_type": "openai_compatible",
        "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-plus",
        "supports_vision": True,
        "requires_api_key": True,
        "key_prefix": "sk-",
        "keys_url": "https://dashscope.console.aliyun.com/apiKey",
        "priority": 6,
    },
    "ollama": {
        "id": "ollama",
        "name": "Ollama Local",
        "provider_type": "openai_compatible",
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5vl:7b",
        "supports_vision": True,
        "requires_api_key": False,
        "key_prefix": "",
        "keys_url": "https://ollama.com",
        "priority": 7,
    },
    "custom": {
        "id": "custom",
        "name": "Custom OpenAI-Compatible",
        "provider_type": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "supports_vision": True,
        "requires_api_key": True,
        "key_prefix": "",
        "keys_url": "",
        "priority": 8,
    },
}

# v1.1.0 Ban QLDA Standard Archive Folder Tree
BAN_QLDA_ARCHIVE_FOLDERS: tuple[str, ...] = (
    "01_Phap_ly",
    "02_Thiet_ke_Du_toan",
    "03_Dau_thau_Hop_dong",
    "04_Thi_cong_QLCL",
    "05_Thanh_quyet_toan",
    "06_GPMB",
)

BAN_QLDA_ARCHIVE_FOLDER_LABELS: dict[str, str] = {
    "01_Phap_ly": "01_Phap_ly — Pháp lý & Quản lý dự án",
    "02_Thiet_ke_Du_toan": "02_Thiet_ke_Du_toan — Khảo sát, Thiết kế, Bản vẽ, Dự toán",
    "03_Dau_thau_Hop_dong": "03_Dau_thau_Hop_dong — HSMT/HSDT, Đấu thầu, Hợp đồng & PLHĐ",
    "04_Thi_cong_QLCL": "04_Thi_cong_QLCL — Thi công, Nghiệm thu, QLCL, CO-CQ",
    "05_Thanh_quyet_toan": "05_Thanh_quyet_toan — Tài chính, Thanh toán, Quyết toán",
    "06_GPMB": "06_GPMB — Giải phóng mặt bằng, Bồi thường, Tái định cư",
}

# v1.3.0 Standard 9-Folder Infrastructure Project Architecture
SMART_PROJECT_SUBFOLDERS: tuple[str, ...] = (
    "00_Inbox_Cho_phan_loai",
    "01_Phap_ly_Chu_truong_Dau_tu",
    "02_Thiet_ke_Du_toan_Tham_dinh",
    "03_Dau_thau_Hop_dong",
    "04_Giai_phong_Mat_bang_Tai_dinh_cu",
    "05_Quan_ly_Chat_luong_Thi_cong",
    "06_Tien_do_Bao_cao_Giao_ban",
    "07_Thanh_quyet_toan_Giai_ngan",
    "08_Van_ban_Den_Di_Chung",
)

SMART_PROJECT_SUBFOLDER_LABELS: dict[str, str] = {
    "00_Inbox_Cho_phan_loai": "00_Inbox_Cho_phan_loai — Hộp thư đến / Chờ phân loại",
    "01_Phap_ly_Chu_truong_Dau_tu": "01_Phap_ly_Chu_truong_Dau_tu — Pháp lý & Chủ trương đầu tư",
    "02_Thiet_ke_Du_toan_Tham_dinh": "02_Thiet_ke_Du_toan_Tham_dinh — Khảo sát, Thiết kế, Dự toán & Thẩm định",
    "03_Dau_thau_Hop_dong": "03_Dau_thau_Hop_dong — Đấu thầu, HSMT/HSDT & Hợp đồng",
    "04_Giai_phong_Mat_bang_Tai_dinh_cu": "04_Giai_phong_Mat_bang_Tai_dinh_cu — GPMB, Bồi thường & Tái định cư",
    "05_Quan_ly_Chat_luong_Thi_cong": "05_Quan_ly_Chat_luong_Thi_cong — Quản lý chất lượng, Thi công & Nghiệm thu",
    "06_Tien_do_Bao_cao_Giao_ban": "06_Tien_do_Bao_cao_Giao_ban — Tiến độ, Báo cáo & Họp giao ban",
    "07_Thanh_quyet_toan_Giai_ngan": "07_Thanh_quyet_toan_Giai_ngan — Thanh quyết toán & Giải ngân",
    "08_Van_ban_Den_Di_Chung": "08_Van_ban_Den_Di_Chung — Văn bản Đến / Đi chung",
}

DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD = 0.80

# v1.3.0 Offline AI Deferred Queue Policy & AI Status constants
OFFLINE_POLICY_DEFER_AI = "DEFER_AI"
OFFLINE_POLICY_IMMEDIATE_OCR = "IMMEDIATE_OCR"
SUPPORTED_OFFLINE_POLICIES: tuple[str, ...] = (
    OFFLINE_POLICY_DEFER_AI,
    OFFLINE_POLICY_IMMEDIATE_OCR,
)
OFFLINE_POLICY_LABELS_VI: dict[str, str] = {
    OFFLINE_POLICY_DEFER_AI: "Đưa vào Hàng đợi Chờ AI (Chờ AI khi có mạng — Khuyên dùng)",
    OFFLINE_POLICY_IMMEDIATE_OCR: "Chạy ngay bằng Offline OCR dự phòng",
}

AI_STATUS_PENDING = "PENDING_AI"
AI_STATUS_PROCESSING = "PROCESSING_AI"
AI_STATUS_COMPLETED = "COMPLETED"
AI_STATUS_OCR_FALLBACK = "OCR_FALLBACK"
AI_STATUS_FAILED = "FAILED_AI"
SUPPORTED_AI_STATUSES: tuple[str, ...] = (
    AI_STATUS_PENDING,
    AI_STATUS_PROCESSING,
    AI_STATUS_COMPLETED,
    AI_STATUS_OCR_FALLBACK,
    AI_STATUS_FAILED,
)
DEFAULT_NETWORK_POLL_INTERVAL_SECONDS = 30.0

# v1.1.0+ Non-Standard Engineering Document Types (Ban QLDA Construction Domain)
ENGINEERING_DOC_TYPES: tuple[tuple[str, str, str], ...] = (
    # (code, canonical_name, default_dossier_group)
    ("HĐ", "Hợp đồng", "Hợp đồng"),
    ("PLHĐ", "Phụ lục hợp đồng", "Hợp đồng"),
    ("HSTK", "Hồ sơ thiết kế", "Thiết kế"),
    ("BTD", "Bảng tiến độ", "Thi công"),
    ("BV", "Bản vẽ", "Thiết kế"),
    ("CDKT", "Chỉ dẫn kỹ thuật", "Thiết kế"),
    ("DT", "Dự toán / Bảng giá", "Thiết kế"),
    ("HSMT", "Hồ sơ mời thầu", "Đấu thầu"),
    ("HSDT", "Hồ sơ dự thầu", "Đấu thầu"),
    ("BCKS", "Báo cáo khảo sát", "Khảo sát"),
    ("BCTD", "Báo cáo thẩm định", "Thẩm tra/Thẩm định"),
    ("BCTT", "Báo cáo thẩm tra", "Thẩm tra/Thẩm định"),
    ("BBNT", "Biên bản nghiệm thu", "Chất lượng/Nghiệm thu"),
    ("CC", "Chứng chỉ / CO-CQ", "Chất lượng/Nghiệm thu"),
)

# v1.1.0 Executive Summary, Direction & Correspondence Tracking Constants
URGENCY_LEVELS: tuple[str, ...] = ("Hỏa tốc", "Thượng khẩn", "Khẩn", "Thường")
DOC_DIRECTIONS: tuple[str, ...] = ("Văn bản Đến", "Văn bản Đi", "Nội bộ")
REPLY_STATUS_REPLIED = "Đã trả lời"
REPLY_STATUS_PENDING = "Chờ xử lý"
REPLY_STATUS_OVERDUE = "Quá hạn"
REPLY_STATUS_NO_ACTION = "Không cần trả lời"
REPLY_STATUSES: tuple[str, ...] = (
    REPLY_STATUS_REPLIED,
    REPLY_STATUS_PENDING,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_NO_ACTION,
)

# Customizable file naming tokens
RENAME_TOKEN_DATE = "date"
RENAME_TOKEN_DOC_TYPE = "doc_type"
RENAME_TOKEN_DOC_NUMBER = "doc_number"
RENAME_TOKEN_ISSUER = "issuer"
RENAME_TOKEN_SUMMARY = "summary"
ALL_RENAME_TOKENS: tuple[str, ...] = (
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
)
DEFAULT_RENAME_TOKENS: tuple[str, ...] = (
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_SUMMARY,
)

# v1.4.2 Compact Option A & Personal Custom Naming Presets
RENAME_DATE_FMT_YYMMDD = "YYMMDD"
RENAME_DATE_FMT_YYYYMMDD = "YYYYMMDD"
RENAME_DATE_FMT_ISO = "YYYY-MM-DD"
RENAME_DATE_FMT_DOT = "YY.MM.DD"
SUPPORTED_RENAME_DATE_FORMATS: tuple[str, ...] = (
    RENAME_DATE_FMT_YYMMDD,
    RENAME_DATE_FMT_YYYYMMDD,
    RENAME_DATE_FMT_ISO,
    RENAME_DATE_FMT_DOT,
)
SUPPORTED_RENAME_SEPARATORS: tuple[str, ...] = ("_", " ", "-")

RENAME_NAMING_PRESETS: dict[str, dict[str, object]] = {
    "compact_ban_qlda": {
        "label": "Phương án A — Gọn chuẩn Ban QLDA (Khuyên dùng)",
        "date_format": RENAME_DATE_FMT_YYMMDD,
        "field_separator": "_",
        "summary_separator": " ",
        "max_summary_words": 14,
        "dedupe_doc_type": True,
        "omit_empty_placeholders": True,
        "tokens": [
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_DOC_TYPE,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_SUMMARY,
        ],
        "custom_template": "",
    },
    "readable_spaces": {
        "label": "Phương án B — Tối giản dễ đọc (khoảng trắng)",
        "date_format": RENAME_DATE_FMT_YYMMDD,
        "field_separator": " ",
        "summary_separator": " ",
        "max_summary_words": 14,
        "dedupe_doc_type": True,
        "omit_empty_placeholders": True,
        "tokens": [
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_DOC_TYPE,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_SUMMARY,
        ],
        "custom_template": "",
    },
    "with_issuer": {
        "label": "Phương án C — Kèm Cơ quan ban hành",
        "date_format": RENAME_DATE_FMT_YYMMDD,
        "field_separator": "_",
        "summary_separator": " ",
        "max_summary_words": 12,
        "dedupe_doc_type": True,
        "omit_empty_placeholders": True,
        "tokens": [
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_ISSUER,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_SUMMARY,
        ],
        "custom_template": "",
    },
    "iso_compact": {
        "label": "ISO gọn 8 số (YYYYMMDD)",
        "date_format": RENAME_DATE_FMT_YYYYMMDD,
        "field_separator": "_",
        "summary_separator": " ",
        "max_summary_words": 14,
        "dedupe_doc_type": True,
        "omit_empty_placeholders": True,
        "tokens": [
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_DOC_TYPE,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_SUMMARY,
        ],
        "custom_template": "",
    },
    "legacy_iso": {
        "label": "Chuẩn cũ (YYYY-MM-DD, giữ KhongSo)",
        "date_format": RENAME_DATE_FMT_ISO,
        "field_separator": "_",
        "summary_separator": "_",
        "max_summary_words": 12,
        "dedupe_doc_type": False,
        "omit_empty_placeholders": False,
        "tokens": [
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_DOC_TYPE,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_SUMMARY,
        ],
        "custom_template": "",
    },
}

SAVE_MODE_IN_PLACE = "IN_PLACE"
SAVE_MODE_COPY_TO_FOLDER = "COPY_TO_FOLDER"
SAVE_MODE_ARCHIVE_BAN_QLDA = "ARCHIVE_BAN_QLDA"
SUPPORTED_SAVE_MODES: tuple[str, ...] = (
    SAVE_MODE_IN_PLACE,
    SAVE_MODE_COPY_TO_FOLDER,
    SAVE_MODE_ARCHIVE_BAN_QLDA,
)

META_EXTRACTED_SHA256_KEY = "_extracted_sha256"
META_PIPELINE_VERSION_KEY = "_extraction_pipeline_version"
META_EXTRACTED_WITH_HEADER_OCR_KEY = "_extracted_with_header_ocr"
META_NEEDS_REEXTRACT_KEY = "_needs_reextract"

PORTABLE_FLAG_FILENAME = "portable.flag"
PORTABLE_ENV_VAR = "PDF_DOC_MANAGER_PORTABLE"
DATA_DIR_ENV_VAR = "PDF_DOC_MANAGER_DATA_DIR"
LOCAL_APPDATA_APP_DIR_NAME = "PDF_Document_Manager"
STORAGE_PREFERENCE_FILENAME = "storage_preference.json"
PRE_MIGRATION_BACKUP_RETENTION = 5

GITHUB_REPO_OWNER = "cuongqd85"
GITHUB_REPO_NAME = "PDF_Document_Manager"
GITHUB_LATEST_RELEASE_URL = (
    f"https://api.github.com/repos/{GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME}/releases/latest"
)

DEFAULT_DB_FILENAME = "pdf_doc_manager.db"
DEFAULT_CONFIG_FILENAME = "config.json"
DEFAULT_APP_LOG_FILENAME = "app.log"
DEFAULT_ERROR_LOG_FILENAME = "error.log"

DEFAULT_PDF_ENGINE = "pypdfium2"
SUPPORTED_PDF_ENGINES = ("pypdfium2", "pymupdf")

DEFAULT_DEBOUNCE_SECONDS = 4.0
DEFAULT_READINESS_RETRIES = 3
DEFAULT_READINESS_DELAY_SECONDS = 1.0

CONFIDENCE_HIGH_THRESHOLD = 0.85
CONFIDENCE_MEDIUM_THRESHOLD = 0.60
DEFAULT_REVIEW_CONFIDENCE_THRESHOLD = 0.75

DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024  # 5 MB
DEFAULT_LOG_BACKUP_COUNT = 5

TRACKED_FIELD_NAMES: tuple[str, ...] = (
    "doc_number",
    "issue_date",
    "doc_type",
    "issuer_name",
    "signer_name",
    "signer_title",
    "summary",
    "recipients_to",
    "project",
    "document_group",
    "keywords",
)

EXCEL_EXPORT_COLUMNS: tuple[str, ...] = (
    "STT",
    "Số văn bản",
    "Ngày văn bản",
    "Loại văn bản",
    "Cơ quan ban hành",
    "Người ký",
    "Trích yếu",
    "Kính gửi",
    "Dự án",
    "Nhóm hồ sơ",
    "Chiều văn bản",
    "Độ khẩn",
    "Trạng thái phản hồi",
    "Tổng hợp ý chính (AI)",
    "Yêu cầu / Quyết định chính",
    "Thời hạn / Đơn vị thực hiện",
    "Tên file",
    "Folder",
    "Số trang",
    "Trạng thái kiểm tra",
    "Link PDF",
)
