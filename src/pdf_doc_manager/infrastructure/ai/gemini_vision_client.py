"""Google Gemini Vision REST client, key rotator, and Header+Footer composite cropper."""

from __future__ import annotations

import base64
import http.client
import json
import queue
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.application.notification_service import (
    NotificationService,
    get_default_notification_service,
)
from pdf_doc_manager.config import DEFAULT_GEMINI_MODEL, AiConfig
from pdf_doc_manager.constants import (
    AUTO_MODEL_ROUTING_MODE,
    CONNECTION_TEST_FALLBACK_MODELS,
    FAST_SCAN_GEMINI_MODELS,
    MANUAL_MODEL_ROUTING_MODE,
    REASONING_GEMINI_MODELS,
)
from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.infrastructure.ai.model_router import (
    DiscoveredModel,
    DynamicModelRouter,
    TaskType,
    build_connection_test_model_chain,
    build_vertex_express_ping_chain,
    filter_usable_gemini_models,
    is_deprecated_gemini_model,
    normalize_model_id,
)
from pdf_doc_manager.infrastructure.ai.quota_tracker import get_quota_tracker
from pdf_doc_manager.domain.enums import (
    ExtractionMethod,
    ReviewStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.interfaces import IPdfEngine
from pdf_doc_manager.domain.models import (
    ExtractionResult,
    FieldTrace,
    PageContent,
    Project,
    ProjectAlias,
    WatchedFolder,
)
from pdf_doc_manager.domain.validation import (
    DocumentCrossValidator,
    is_technical_dossier_doc_type,
)
from pdf_doc_manager.infrastructure.extraction.date_parser import clean_issue_date_raw
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    compact_doc_number_separators,
    extract_standard_code,
    is_standard_code,
    normalize_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.dossier_group_classifier import (
    classify_dossier_group,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import normalize_issuer_name
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    detect_document_language,
    normalize_document_language,
    normalize_inline_whitespace,
    to_matching_upper,
)
from pdf_doc_manager.infrastructure.extraction.project_matcher import match_project
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text
from pdf_doc_manager.logging_setup import get_logger

DEFAULT_AI_RENDER_DPI = 140
DEFAULT_AI_HEADER_RATIO = 0.35
DEFAULT_AI_FOOTER_RATIO = 0.28
DEFAULT_AI_MAX_WIDTH_PX = 1280
DEFAULT_AI_JPEG_QUALITY = 78

logger = get_logger("infrastructure.ai.gemini")

HttpPostFn = Callable[[str, dict[str, str], dict[str, Any], int], tuple[int, str]]
HttpGetFn = Callable[[str, dict[str, str], int], tuple[int, str]]

_GEMINI_GENERATE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)
_VERTEX_AI_GENERATE_URL = (
    "https://aiplatform.googleapis.com/v1/publishers/google/models/{model}:generateContent"
)
_GEMINI_LIST_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

API_TEST_TIMEOUT_MS = 30_000
API_TEST_TIMEOUT_SECONDS = API_TEST_TIMEOUT_MS // 1000
API_TEST_HTTP_OPTIONS: dict[str, int] = {"timeout": API_TEST_TIMEOUT_MS}
DEFAULT_PER_KEY_MIN_INTERVAL = 0.8
OVERLOAD_RETRY_DELAYS: tuple[float, ...] = (1.5, 3.0)
GEMINI_FALLBACK_MODELS: tuple[str, ...] = FAST_SCAN_GEMINI_MODELS
PREFERRED_PING_MODELS: tuple[str, ...] = (
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
    "gemini-3-flash-preview",
)


def probe_gemini_tcp_connectivity(
    host: str = "generativelanguage.googleapis.com",
    port: int = 443,
    timeout: float = 5.0,
) -> bool:
    """Lightweight TCP reachability check isolated inside infrastructure/ai."""
    try:
        with socket.create_connection((host, int(port)), timeout=float(timeout)):
            return True
    except OSError:
        return False


def is_ai_studio_api_key(api_key: str | None) -> bool:
    """Return True if key has an official Google AI Studio prefix (`AIzaSy...` or `AQ....`)."""
    cleaned = (api_key or "").strip()
    return cleaned.startswith("AIzaSy") or cleaned.startswith("AQ.")


def is_vertex_ai_api_key(api_key: str | None) -> bool:
    """Return True if key starts with `AQ.` (Google AI Studio new format; also accepted by Vertex Express)."""
    return (api_key or "").strip().startswith("AQ.")


def classify_api_key(api_key: str | None, *, use_vertex: bool = False) -> str:
    """Classify API key backend: standard `'ai_studio'` for both `AIzaSy...` & `AQ....`, `'vertex_ai'` only if explicit."""
    cleaned = (api_key or "").strip()
    if use_vertex:
        return "vertex_ai"
    if cleaned.startswith("AIzaSy") or cleaned.startswith("AQ."):
        return "ai_studio"
    return "generic"


def _is_vertex_specific_error(error_text: str | None) -> bool:
    """Return True if standard Google AI Studio explicitly indicates a Vertex-only key/endpoint error."""
    low = (error_text or "").lower()
    if not low:
        return False
    return any(
        marker in low
        for marker in (
            "vertex ai",
            "vertexai",
            "aiplatform.googleapis.com",
            "express mode",
            "use vertex",
        )
    )


def _is_invalid_api_key_error(error_text: str | None) -> bool:
    low = (error_text or "").lower()
    return any(
        tok in low
        for tok in (
            "api_key_invalid",
            "api key not valid",
            "invalid api key",
            "unauthenticated",
        )
    )


def build_vertex_key_guidance_vi() -> str:
    """Clear Vietnamese guidance when API key authentication fails (accepts both `AQ....` and `AIzaSy...`)."""
    return (
        "Vui lòng kiểm tra lại API Key (hỗ trợ cả định dạng 'AQ....' và 'AIzaSy...') tại "
        "https://aistudio.google.com/apikey và đảm bảo khóa còn hiệu lực trên Google Cloud Project."
    )


def build_genai_client_kwargs(
    api_key: str,
    *,
    timeout_ms: int = API_TEST_TIMEOUT_MS,
    vertexai: bool = False,
) -> dict[str, Any]:
    """Build `google.genai.Client` kwargs routing both `AIzaSy...` and `AQ....` to standard Google AI Studio.

    `vertexai=True` is only included when explicitly requested.
    """
    cleaned = (api_key or "").strip()
    kwargs: dict[str, Any] = {
        "api_key": cleaned,
        "http_options": {"timeout": max(1_000, int(timeout_ms or API_TEST_TIMEOUT_MS))},
    }
    if vertexai:
        kwargs["vertexai"] = True
    return kwargs


def create_genai_client(
    api_key: str,
    *,
    timeout_ms: int = API_TEST_TIMEOUT_MS,
    vertexai: bool = False,
    genai_module: Any | None = None,
) -> Any:
    """Instantiate `google.genai.Client(api_key=key, http_options={'timeout': 30000})` (standard AI Studio by default)."""
    mod = genai_module
    if mod is None:
        from google import genai as mod  # type: ignore[import-not-found]
    return mod.Client(
        **build_genai_client_kwargs(api_key, timeout_ms=timeout_ms, vertexai=vertexai)
    )


def ping_with_genai_client(
    api_key: str,
    model_chain: list[str],
    *,
    timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    vertexai: bool = False,
    genai_module: Any | None = None,
) -> tuple[bool, str | None, str | None]:
    """Ping Gemini via `genai.Client` across `model_chain`, falling back automatically on 403/404 model errors."""
    client = create_genai_client(
        api_key,
        timeout_ms=max(1, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS)) * 1000,
        vertexai=vertexai,
        genai_module=genai_module,
    )
    last_error: str | None = None
    for model_id in model_chain:
        try:
            resp = client.models.generate_content(
                model=model_id,
                contents='Trả về JSON {"ok": true}',
            )
            if resp is not None:
                return True, model_id, None
        except Exception as exc:
            err_txt = str(exc) or type(exc).__name__
            last_error = f"Model {model_id}: {err_txt}"
            if _is_invalid_api_key_error(err_txt) or _is_vertex_specific_error(err_txt):
                break
            continue
    return False, None, last_error or "Không kết nối được Gemini API."


def ping_vertex_express_with_genai(
    api_key: str,
    model_chain: list[str],
    *,
    timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    genai_module: Any | None = None,
) -> tuple[bool, str | None, str | None]:
    """Explicit Vertex AI Express fallback ping via `genai.Client(vertexai=True, api_key=key)`."""
    return ping_with_genai_client(
        api_key,
        model_chain,
        timeout_seconds=timeout_seconds,
        vertexai=True,
        genai_module=genai_module,
    )


def _resolve_generate_url(model: str, api_key: str, *, use_vertex: bool = False) -> str:
    """Route both `AIzaSy...` and `AQ....` to standard Google AI Studio; use Vertex endpoint only when explicit."""
    del api_key
    if use_vertex:
        return _VERTEX_AI_GENERATE_URL.format(model=model)
    return _GEMINI_GENERATE_URL.format(model=model)


def select_active_models_for_ping(discovered_models: list[str]) -> list[str]:
    """Pick an ordered list of active models from `models.list()` for connection tests (prefers live Flash)."""
    if not discovered_models:
        return []
    discovered_set = set(discovered_models)
    ordered: list[str] = []
    for cand in PREFERRED_PING_MODELS:
        if cand in discovered_set and cand not in ordered:
            ordered.append(cand)
    for mid in discovered_models:
        low = mid.lower()
        if mid not in ordered and "flash" in low and "lite" not in low:
            ordered.append(mid)
    for mid in discovered_models:
        low = mid.lower()
        if mid not in ordered and "flash" in low:
            ordered.append(mid)
    for mid in discovered_models:
        if mid not in ordered:
            ordered.append(mid)
    return ordered


@dataclass(frozen=True, slots=True)
class BinaryPart:
    """Direct binary media part (`Part.from_bytes`) for Gemini multimodal requests."""

    data: bytes
    mime_type: str = "image/jpeg"

    @classmethod
    def from_bytes(cls, *, data: bytes, mime_type: str = "image/jpeg") -> BinaryPart:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("BinaryPart.from_bytes requires bytes-like data")
        return cls(data=bytes(data), mime_type=mime_type)

    def to_inline_dict(self) -> dict[str, Any]:
        return {
            "inlineData": {
                "mimeType": self.mime_type,
                "data": base64.b64encode(self.data).decode("ascii"),
            }
        }


class _TypesNamespace:
    """SDK-compatible `types.Part.from_bytes(...)` namespace."""

    Part = BinaryPart


types = _TypesNamespace()


def build_model_fallback_chain(
    primary_model: str | None,
    *,
    task_type: str | TaskType = TaskType.FAST_SCAN,
) -> list[str]:
    """Build ordered non-deprecated fallback model chain (defaulting to gemini-flash-lite-latest -> gemini-2.5-flash-lite -> gemini-flash-latest)."""
    is_reasoning = str(task_type.value if isinstance(task_type, TaskType) else task_type).lower() in (
        TaskType.EXECUTIVE_SUMMARY.value,
        TaskType.REFERENCE_CHAIN_ANALYSIS.value,
    )
    defaults = REASONING_GEMINI_MODELS if is_reasoning else FAST_SCAN_GEMINI_MODELS
    cleaned = normalize_model_id(primary_model or DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL
    if is_deprecated_gemini_model(cleaned):
        cleaned = defaults[0]
    if cleaned in defaults:
        idx = defaults.index(cleaned)
        return list(defaults[idx:])
    chain = [cleaned]
    for fb in defaults:
        if fb not in chain and not is_deprecated_gemini_model(fb):
            chain.append(fb)
    return chain

_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "is_administrative_document": {"type": "BOOLEAN"},
        "doc_number": {"type": "STRING", "nullable": True},
        "issue_date": {"type": "STRING", "nullable": True},
        "issue_date_raw": {"type": "STRING", "nullable": True},
        "doc_type": {"type": "STRING", "nullable": True},
        "issuer_name": {"type": "STRING", "nullable": True},
        "signer_name": {"type": "STRING", "nullable": True},
        "signer_title": {"type": "STRING", "nullable": True},
        "summary": {"type": "STRING", "nullable": True},
        "recipients_to": {"type": "STRING", "nullable": True},
        "document_group": {"type": "STRING", "nullable": True},
        "document_language": {"type": "STRING", "nullable": True},
    },
    "required": ["is_administrative_document"],
}

_ADMIN_VISION_PROMPT = (
    "Bạn là chuyên gia trích xuất dữ liệu văn bản hành chính Việt Nam (Nghị định 30/2020/NĐ-CP), "
    "công văn doanh nghiệp / ngân hàng / tập đoàn (kể cả mẫu không có dấu hai chấm sau 'Số' như 'Số 2205/2025/VPB' hoặc dòng 'V/v...' in nghiêng nằm ngang hàng với dòng ngày tháng), "
    "hồ sơ dự án & kỹ thuật xây dựng Ban QLDA (Báo cáo nghiên cứu khả thi / BCNCKT, Báo cáo nghiên cứu tiền khả thi / BCNCTKT, Báo cáo kinh tế - kỹ thuật / BCKTKT, "
    "Thuyết minh thiết kế / Thuyết minh dự án, Bản tính kết cấu, Thiết kế cơ sở / TKCS, Thiết kế kỹ thuật / TKKT, Thiết kế bản vẽ thi công / TKBVTC, "
    "Hợp đồng, Phụ lục hợp đồng, Bảng tiến độ thi công / tổng thể, Bản vẽ thiết kế/thi công, "
    "Chỉ dẫn kỹ thuật, Dự toán / Bảng giá, HSMT/HSDT, Báo cáo khảo sát, Báo cáo thẩm tra, Biên bản nghiệm thu, Chứng chỉ CO-CQ), "
    "tài liệu Tiếng Anh quốc tế (hợp đồng FIDIC, thư công vụ, biên bản họp MoM, thông báo, báo cáo) "
    "và văn bản song ngữ Anh - Việt.\n"
    "Ảnh đầu vào gồm 2 phần ghép theo chiều dọc (ngăn cách bởi vạch đen) hoặc nguyên trang 1 (trang bìa / trang đầu):\n"
    "- Nửa TRÊN: Vùng Header Trang 1 (hoặc toàn bộ Trang bìa hồ sơ kỹ thuật / khung tên góc dưới-phải nếu là Bản vẽ khổ ngang).\n"
    "- Nửa DƯỚI: Vùng Chữ ký & Nơi nhận Trang cuối (hoặc phần bổ sung khung tên).\n\n"
    "QUY TẮC BẮT BUỘC:\n"
    "- Giữ nguyên ngôn ngữ gốc của tài liệu (KHÔNG tự ý dịch văn bản thuần Tiếng Anh sang Tiếng Việt hoặc ngược lại). RIÊNG văn bản SONG NGỮ TRUNG – VIỆT (văn bản đầu đỏ 红头文件 của Viện Khảo sát và Thiết kế số 4 / Viện 2 / Công ty 3 / Cục Đường sắt Trung Quốc...): BẮT BUỘC ưu tiên trích xuất phần TIẾNG VIỆT (Số văn bản sau 'Số văn bản:', Tên cơ quan tiếng Việt, Trích yếu sau 'V/v:', Kính gửi tiếng Việt) thay vì trả về chữ Hán.\n"
    "- TUYỆT ĐỐI ƯU TIÊN NỘI DUNG TRÊN ẢNH hơn tiền tố loại hồ sơ cũ trong tên file (VD: nếu tên file cũ bị gắn nhầm tiền tố 'BCKS_' hay 'VB_' nhưng trang bìa ghi 'BƯỚC: BÁO CÁO NGHIÊN CỨU KHẢ THI' hoặc 'PHỤ LỤC 1: BẢN TÍNH KẾT CẤU...', BẮT BUỘC phân loại đúng theo trang bìa là 'Báo cáo nghiên cứu khả thi' / nhóm 'Thiết kế', KHÔNG bị ảnh hưởng bởi tiền tố sai của tên file).\n"
    "Hãy phân tích kỹ và trả về JSON đúng schema:\n"
    "1. is_administrative_document: false CHỈ khi là ảnh chụp hiện trường thuần túy không có văn bản/khung tên hoặc trang trắng; true nếu là văn bản hành chính, công văn ngân hàng/doanh nghiệp, thư công vụ, trang bìa hồ sơ dự án / BCNCKT / BCKTKT / thuyết minh / bản tính kết cấu, hợp đồng, phụ lục hợp đồng, hồ sơ thiết kế, bảng tiến độ, bản vẽ kỹ thuật có khung tên, chỉ dẫn kỹ thuật, dự toán, HSMT/HSDT, báo cáo khảo sát/thẩm tra, biên bản nghiệm thu, chứng chỉ CO-CQ.\n"
    "2. doc_number: Số và ký hiệu văn bản / số tham chiếu đầy đủ (Tiếng Việt: 'Số:', 'Số 2205/2025/VPB' -> '2205/2025/VPB', '12 /BQLDAĐS-DA5' -> '12/BQLDAĐS-DA5'; Hợp đồng/PLHĐ: số hợp đồng; Tiêu chuẩn / Quy chuẩn / Quy phạm: đọc ĐẦY ĐỦ mã hiệu tiêu chuẩn chính in trên trang bìa và chuẩn hóa dấu gạch ngang thường '-' (VD: 'TB 10002—2017 / PJ 460—2017' -> 'TB 10002-2017', 'TB 10001-2016', 'TB/T 3193-2016', 'Q/CR 9211-2015', 'GB 50010-2010', 'TCVN 11823-2017', 'QCVN 02:2022/BXD', 'ISO 9001:2015') — TUYỆT ĐỐI KHÔNG rút gọn thành '1/TB' hay số thứ tự và không gộp mã phụ J/PJ vào doc_number; Hồ sơ thiết kế / BCNCKT / Bản tính / Bản vẽ: đọc mã hồ sơ tư vấn / ký hiệu bản vẽ nếu có in rõ như '23-HECO-035-H.C', 'KC-01', 'BV-TKKT-05' làm doc_number, nếu trang bìa không in mã số riêng thì trả null — TUYỆT ĐỐI KHÔNG lấy số văn bản trong dấu đóng 'THẨM TRA - Theo Văn bản số...' làm doc_number trừ khi chính tài liệu đó là Báo cáo thẩm tra; Tiếng Anh: 'Ref.:', 'Our Ref:', 'Letter No.:', 'No.:', 'Contract No.:'). KHÔNG lấy từ 'Số đến' hay 'Your Ref:'. Nếu phần số viết tay trên văn bản hành chính bị mờ, đè dấu đỏ hoặc mất chữ số đầu (VD nhìn giống '22/ĐS-QLXD', '4405/...'), đối chiếu với 'Tên file gốc' đính kèm khi ký hiệu đuôi khớp để lấy đủ con số và giữ chuẩn dấu tiếng Việt ('ĐS', 'QĐ', 'BQLDAĐS').\n"
    "3. issue_date: Chuỗi ISO YYYY-MM-DD (hỗ trợ cả ngày Tiếng Anh như '15 November 2026', 'November 15, 2026', '15-Nov-2026' và ngày Tiếng Trung như '2026年3月15日', '二〇二六年三月十五日'); issue_date_raw: cụm ngày gốc sạch theo nguyên văn tài liệu. QUY TẮC BẮT BUỘC: Ưu tiên tuyệt đối dò ngày ban hành tại vùng địa danh góc trên bên phải Trang 1 (x >= 45% chiều rộng, y <= 38%–45% chiều cao trang 1, VD 'Hà Nội, ngày ... tháng ... năm ...'). RIÊNG ĐỐI VỚI văn bản SONG NGỮ TRUNG – VIỆT / văn bản đầu đỏ (红头文件) KHÔNG ghi ngày ở góc trên bên phải Trang 1: BẮT BUỘC đọc ngày ban hành nằm ở NỬA DƯỚI (vùng chữ ký / con dấu đỏ ở cuối trang cuối, dạng '2026年...月...日', '二〇二六年...' hoặc 'Ngày ... tháng ... năm ...'). Đối với văn bản hành chính thông thường (Công văn, Quyết định, Thông báo, Tờ trình, Báo cáo), TUYỆT ĐỐI LOẠI BỎ ngày nằm sau cụm 'Căn cứ', 'Thực hiện', văn bản viện dẫn, hoặc ngày diễn ra cuộc họp / sự kiện trong nội dung ('hôm nay, ngày...', 'vào hồi...', 'cuộc họp ngày...'). RIÊNG ĐỐI VỚI Biên bản, Biên bản làm việc, Biên bản nghiệm thu, Hợp đồng, Phụ lục hợp đồng: BẮT BUỘC trích xuất ngày lập biên bản / ngày ký ở giữa trang 1 sau các cụm 'Hôm nay, [vào hồi/vào lúc ...] ngày ... tháng ... năm ...', 'Ngày lập biên bản:', 'Thời gian: ... ngày ...', 'Ngày ký:' (loại bỏ ngày của văn bản 'Căn cứ ...' hoặc ngày ký HĐ gốc viện dẫn). RIÊNG ĐỐI VỚI Trang bìa hồ sơ kỹ thuật / BCNCKT / Thuyết minh / Bản tính / Bản vẽ: nếu bìa không ghi ngày đầy đủ (chỉ có năm hoặc không ghi ngày) thì trả null (hoặc lấy ngày trên dấu 'THẨM TRA' nếu có ghi rõ đầy đủ ngày/tháng/năm).\n"
    "4. issuer_name: Cơ quan/ngân hàng/công ty/liên danh ban hành trực tiếp (nếu góc trái trên có 2 cấp cơ quan quản lý + đơn vị trực thuộc như 'BỘ GIAO THÔNG VẬN TẢI' + 'BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT' -> LẤY dòng 2 'Ban Quản lý dự án Đường sắt'; nếu là 1 tên tổ chức/ngân hàng/công ty ngắt 2 dòng như 'NGÂN HÀNG TMCP' + 'VIỆT NAM THỊNH VƯỢNG' -> GHÉP ĐỦ CẢ 2 DÒNG; nếu 'ỦY BAN NHÂN DÂN' + địa danh -> ghép đủ 'ỦY BAN NHÂN DÂN ...'; TUYỆT ĐỐI không dính nhãn 'Số:', 'S6:', 'BỊ SỐ:' hay số hiệu văn bản vào issuer_name; giữ nguyên tên công ty/tư vấn Tiếng Anh nếu là thư quốc tế). RIÊNG ĐỐI VỚI Hợp đồng, Phụ lục hợp đồng và Biên bản làm việc / Biên bản nghiệm thu: ghi ngắn gọn các bên ký kết / tham gia chính theo dạng 'Bên A - Bên B' hoặc 'Bên A - Bên B - Bên C' (VD: 'Ban QLDA - VPBank - Công ty CP Xây dựng Sông Hồng' hoặc 'Ban QLDA - TVGS - Công ty CP Alpha').\n"
    "5. doc_type: Chọn chính xác theo nhóm NĐ 30 ('Công văn', 'Quyết định', 'Thông báo', 'Tờ trình', 'Báo cáo', 'Báo cáo thẩm định', 'Thông báo thẩm định', 'Biên bản', 'Kế hoạch', 'Giấy mời', ...) hoặc hồ sơ dự án / kỹ thuật Ban QLDA ('Tiêu chuẩn', 'Quy chuẩn', 'Bảng biểu', 'Báo cáo nghiên cứu khả thi', 'Báo cáo nghiên cứu tiền khả thi', 'Báo cáo kinh tế - kỹ thuật', 'Thiết kế kỹ thuật', 'Thiết kế bản vẽ thi công', 'Thiết kế cơ sở', 'Hồ sơ thiết kế', 'Thuyết minh', 'Bản tính', 'Bản vẽ', 'Chỉ dẫn kỹ thuật', 'Dự toán / Bảng giá', 'Bảng tiến độ', 'Hợp đồng', 'Phụ lục hợp đồng', 'Hồ sơ mời thầu', 'Hồ sơ dự thầu', 'Báo cáo khảo sát', 'Báo cáo thẩm tra', 'Biên bản nghiệm thu', 'Chứng chỉ / CO-CQ'). QUY TẮC PHÂN BIỆT RÕ: Nếu trang bìa là Tiêu chuẩn / Quy phạm thiết kế / Quy phạm thi công / Quy phạm nghiệm thu (VD: Tiêu chuẩn công nghiệp / quốc gia 中华人民共和国行业标准 / 国家标准 / 企业标准 / 设计规范 / Code for Design / Standard for — mã TB, TB/T, GB, GB/T, Q/CR, TCVN, TCXD, TCCS, ISO, EN, UIC...) -> BẮT BUỘC chọn 'Tiêu chuẩn' (TUYỆT ĐỐI KHÔNG chọn 'Chỉ dẫn kỹ thuật', 'Báo cáo nghiên cứu khả thi', 'Quyết định' hay 'Thông báo'); nếu là Quy chuẩn kỹ thuật (QCVN) -> chọn 'Quy chuẩn'. Nếu trang tài liệu là Bảng tổng hợp / Bảng thông số kỹ thuật / Bảng thống kê / Bảng so sánh / Danh mục dạng lưới bảng (kể cả khổ ngang A3, tiếng Việt hoặc tiếng Trung như 汇总表 / 统计表 / 一览表 / 明细表 / 技术标准表) -> BẮT BUỘC chọn 'Bảng biểu' (KHÔNG chọn 'Báo cáo nghiên cứu khả thi' hay 'Phi văn bản'). Nếu văn bản có số hiệu/ngày tháng và tiêu đề là 'BÁO CÁO KẾT QUẢ THẨM ĐỊNH ...' / 'BÁO CÁO THẨM ĐỊNH ...' -> chọn 'Báo cáo thẩm định'; nếu tiêu đề là 'THÔNG BÁO KẾT QUẢ THẨM ĐỊNH ...' / 'THÔNG BÁO THẨM ĐỊNH ...' -> chọn 'Thông báo thẩm định' (TUYỆT ĐỐI KHÔNG chọn 'Báo cáo nghiên cứu khả thi' hay 'Hồ sơ thiết kế' dù đối tượng thẩm định là BCNCKT/TKKT). Nếu trang bìa hồ sơ thiết kế ghi rõ bước 'Thiết kế bản vẽ thi công' / 'TKBVTC' / 'BVTC' -> chọn 'Thiết kế bản vẽ thi công'; nếu ghi rõ bước 'Thiết kế kỹ thuật' / 'TKKT' / 'HSTKKT' -> chọn 'Thiết kế kỹ thuật'; nếu ghi rõ bước 'Thiết kế cơ sở' / 'TKCS' -> chọn 'Thiết kế cơ sở'; chỉ chọn 'Hồ sơ thiết kế' chung khi bìa không nêu rõ bước thiết kế. Nếu bìa ghi 'BƯỚC: BÁO CÁO NGHIÊN CỨU KHẢ THI' (kể cả Tập I/II, Phụ lục bản tính, Thuyết minh BCNCKT) -> chọn 'Báo cáo nghiên cứu khả thi'; CHỈ chọn 'Báo cáo khảo sát' khi tiêu đề trên trang bìa thực sự ghi 'Khảo sát địa chất / địa hình / thủy văn / Báo cáo khảo sát'; công văn ngân hàng/doanh nghiệp có 'V/v...' chọn 'Công văn'; tài liệu Tiếng Anh dùng 'Letter', 'Minutes of Meeting', 'Notice', 'Report', 'Contract'.\n"
    "6. summary: Trích yếu hoặc tiêu đề đầy đủ của tài liệu (KHÔNG ĐƯỢC ĐỂ TRỐNG nếu trang có tiêu đề rõ ràng!): "
    "(a) Văn bản hành chính: đọc đầy đủ cụm sau 'V/v' (kể cả khi in nghiêng, viết thường đầu câu hoặc ngang hàng dòng ngày tháng) — giữ nguyên 'V/v ...', hoặc tiêu đề dưới tên loại VB; "
    "(b) TRANG BÌA HỒ SƠ DỰ ÁN / THIẾT KẾ / KỸ THUẬT (HSTKKT, TKBVTC, TKCS, BCNCKT, BCKTKT, Thuyết minh, Chỉ dẫn kỹ thuật, Bảng tính/Bản tính, Bản vẽ, Khảo sát, Dự toán): BẮT BUỘC đặt số Tập/Quyển (VD: 'Quyển I', 'Quyển II.1', 'Tập I') + Tên hạng mục / nội dung chuyên môn chính lên ĐẦU summary (VD: 'Quyển I: Thuyết minh chung', 'Quyển II.1: Cầu vượt sông', 'Quyển II.2: Cầu đường sắt', 'Chỉ dẫn kỹ thuật', 'Bảng tính kết cấu cầu chính', 'Phụ lục 1: Bản tính kết cấu cầu Sông Hồng (Bước: Báo cáo nghiên cứu khả thi)'), KHÔNG mở đầu dài dòng bằng tên dự án ('Dự án ...') hoặc lặp lại cụm 'Hồ sơ thiết kế bước thiết kế kỹ thuật...' làm che mất tên quyển/hạng mục, và KHÔNG được trả null khi trang bìa có in rõ tên hồ sơ!; "
    "(c) Hợp đồng / Phụ lục hợp đồng: ghi ngắn gọn, trọn câu về nội dung/đối tượng của hợp đồng hoặc phụ lục (VD: 'Điều chỉnh nội dung Hợp đồng mua bán vật liệu số 289/2025'); "
    "(d) Biên bản làm việc / Biên bản nghiệm thu: ghi rõ nội dung cụ thể của buổi làm việc hoặc hạng mục nghiệm thu, tránh lặp chung chung 'Biên bản làm việc về dự án...'; "
    "(e) Tiêu chuẩn / Quy chuẩn / Quy phạm: ghi đúng tên tiêu chuẩn/quy phạm chính trên trang bìa bằng TIẾNG VIỆT chuẩn chuyên ngành (VD: 'Quy phạm thiết kế nền đường sắt', 'Quy phạm thiết kế nền móng cầu cống đường sắt'), KHÔNG lặp lại mã hiệu tiêu chuẩn hoặc dòng 'Tiêu chuẩn công nghiệp / Tiêu chuẩn ngành của nước Cộng hòa Nhân Dân Trung Hoa' vào đầu summary; "
    "(f) Bảng biểu / Bảng tổng hợp (kể cả khổ ngang A3 tiếng Trung như 汇总表 / 统计表): đọc tiêu đề bảng ở dòng đầu tiên phía trên bảng và trả về TIẾNG VIỆT ngắn gọn, chuẩn chuyên ngành (VD: 'Bảng tổng hợp tiêu chuẩn kỹ thuật chủ yếu tuyến đường sắt Lào Cai - Hà Nội - Hải Phòng'), TUYỆT ĐỐI không để trống hoặc trả chữ Hán thuần túy; "
    "(g) Tiếng Anh: sau 'Subject:', 'Re:' — giữ nguyên Tiếng Anh (riêng tiêu chuẩn Trung Quốc có kèm tên tiếng Anh vẫn dịch sang Tiếng Việt); cắt bỏ đoạn cắt lửng giữa câu như 'hướng dẫn có liên quan. — Căn cứ...', lọc sạch tiền tố ký tự rác đứng trước động từ hành chính như 'J Sâu Phê duyệt...' -> 'Phê duyệt...', và KHÔNG gộp dòng địa danh ngày tháng hoặc chức danh người ký vào cuối summary.\n"
    "7. recipients_to: Phần 'Kính gửi:' hoặc Tiếng Anh 'To:', 'Attn:'/'Attention:' ở nửa trên (KHÔNG lấy 'Nơi nhận:' hoặc 'Cc:'/'Distribution:' ở nửa dưới).\n"
    "8. signer_name & signer_title: Họ tên người ký và chức vụ ở khối chữ ký (gồm cả khối sau 'Sincerely,'/'Yours faithfully,' với các chức danh quốc tế như 'Project Director', 'Team Leader', 'Chief Resident Engineer', 'General Director', 'Deputy General Director'; bỏ qua dòng 'Ký bởi:' nếu đã có tên người ký chính).\n"
    "9. document_group: Chọn 1 trong 15 nhóm hồ sơ ('Pháp lý', 'Quản lý dự án', 'Khảo sát', 'Thiết kế', 'Thẩm tra/Thẩm định', 'GPMB', 'Đấu thầu', 'Hợp đồng', 'Thi công', 'Chất lượng/Nghiệm thu', 'An toàn/RAMS', 'Tài chính/Thanh toán', 'Quyết toán', 'Báo cáo', 'Khác'). LƯU Ý: Báo cáo nghiên cứu khả thi (BCNCKT), Báo cáo kinh tế - kỹ thuật (BCKTKT), Thuyết minh dự án/thiết kế, Bản tính kết cấu, Thiết kế cơ sở/TKKT/TKBVTC, Bản vẽ thiết kế, Bảng biểu thông số kỹ thuật thuộc nhóm 'Thiết kế' (CHỈ chọn 'Khảo sát' cho hồ sơ khảo sát địa hình/địa chất/thủy văn).\n"
    "10. document_language: Ngôn ngữ thực tế của văn bản/trang bìa trên ảnh — trả đúng 1 mã: 'TQ' nếu viết bằng Tiếng Trung Quốc (chữ Hán như '中华人民共和国行业标准', '铁路建设项目...', '主要技术标准汇总表'), 'VN' nếu viết bằng Tiếng Việt (kể cả tiêu chuẩn Trung Quốc đã dịch sang Tiếng Việt dù có dòng tên Tiếng Anh phụ trong ngoặc đơn), 'EN' nếu viết bằng Tiếng Anh, 'TQ-VN' nếu trình bày song ngữ Trung - Việt song song, 'EN-VN' nếu song ngữ Anh - Việt. LƯU Ý BẮT BUỘC CHO MỌI TÀI LIỆU TIẾNG TRUNG ('TQ' — gồm Tiêu chuẩn, Bảng biểu, Bản vẽ, Thuyết minh): luôn dịch tiêu đề sang Tiếng Việt chuẩn xác vào trường summary để đặt tên file dễ đọc (không bao giờ để chữ Hán thuần túy hoặc null), đồng thời BẮT BUỘC đặt document_language = 'TQ'.\n"
    "Trả null cho trường thực sự không xuất hiện, không bịa đặt."
)


class GeminiApiError(RuntimeError):
    """Base error raised when calling Gemini API fails."""


class GeminiRateLimitError(GeminiApiError):
    """Raised when Gemini returns HTTP 429 rate-limit / quota exceeded."""


class GeminiUnavailableError(GeminiApiError):
    """Raised when network is unreachable, timed out, or service is unavailable."""


@dataclass(slots=True)
class GeminiConnectionStatus:
    """Result summary returned by Settings -> 'Kiểm tra kết nối API'."""

    ok: bool
    message: str
    model: str
    keys_tested: int = 0
    working_key_index: int | None = None


class ApiKeyRotator:
    """Thread-safe key pool with Round-Robin rotation, per-key pacing, and HTTP 429 cooldown."""

    def __init__(self, api_keys: list[str], *, cooldown_seconds: float = 60.0) -> None:
        cleaned: list[str] = []
        for raw in api_keys:
            k = (raw or "").strip()
            if k and k not in cleaned:
                cleaned.append(k)
        self._keys = cleaned
        self._cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._lock = threading.Lock()
        self._cursor = 0
        self._cooldown_until: dict[str, float] = {}
        self._key_locks: dict[str, threading.Lock] = {k: threading.Lock() for k in cleaned}
        self._key_last_used: dict[str, float] = {}

    @property
    def keys(self) -> list[str]:
        return list(self._keys)

    def count(self) -> int:
        return len(self._keys)

    def acquire_ordered_candidates(self) -> list[tuple[int, str]]:
        """Return candidate `(1-based index, key)` pairs using strict Round-Robin from request #1."""
        if not self._keys:
            return []
        now = time.monotonic()
        with self._lock:
            n = len(self._keys)
            start = self._cursor % n
            self._cursor = (start + 1) % n
            rotated = [(idx + 1, self._keys[idx]) for idx in ((start + i) % n for i in range(n))]

        ready = [(i, k) for i, k in rotated if self._cooldown_until.get(k, 0.0) <= now]
        cooling = [(i, k) for i, k in rotated if self._cooldown_until.get(k, 0.0) > now]
        return ready or cooling

    def mark_rate_limited(self, key: str) -> None:
        with self._lock:
            self._cooldown_until[key] = time.monotonic() + self._cooldown_seconds

    def wait_for_key_slot(
        self,
        key: str,
        min_interval_seconds: float,
        *,
        cancellation_token: Any | None = None,
    ) -> None:
        """Enforce per-key cooldown gap independently so parallel workers never serialize across keys."""
        delay = float(min_interval_seconds or 0.0)
        if delay <= 0.0:
            return
        with self._lock:
            klock = self._key_locks.setdefault(key, threading.Lock())
        with klock:
            last_at = self._key_last_used.get(key)
            if last_at is not None:
                wait_s = (last_at + delay) - time.monotonic()
                while wait_s > 0.0:
                    if cancellation_token is not None and (
                        getattr(cancellation_token, "should_stop", lambda: False)()
                        or cancellation_token.is_cancelled()
                    ):
                        raise GeminiApiError("Đã hủy/tạm dừng tác vụ gọi Gemini API.")
                    time.sleep(min(0.15, wait_s))
                    wait_s = (last_at + delay) - time.monotonic()
            self._key_last_used[key] = time.monotonic()


class KeepAliveHttpsPool:
    """Thread-safe HTTP/1.1 Keep-Alive TLS connection pool avoiding repeated TLS handshakes."""

    def __init__(self, *, max_idle_per_host: int = 12) -> None:
        self._max_idle = max(2, int(max_idle_per_host))
        self._lock = threading.Lock()
        self._pools: dict[tuple[str, int], queue.LifoQueue[http.client.HTTPSConnection]] = {}
        self._ssl_ctx = ssl.create_default_context()
        self.reused_connections = 0
        self.created_connections = 0

    def _get_pool(self, host: str, port: int) -> queue.LifoQueue[http.client.HTTPSConnection]:
        key = (host, port)
        with self._lock:
            pool = self._pools.get(key)
            if pool is None:
                pool = queue.LifoQueue(maxsize=self._max_idle)
                self._pools[key] = pool
            return pool

    def post_json(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: int,
    ) -> tuple[int, str]:
        status, _resp_headers, text = self.post_json_with_headers(
            url, headers, body, timeout_seconds
        )
        return status, text

    def post_json_with_headers(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        timeout_seconds: int,
    ) -> tuple[int, dict[str, str], str]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return (
                    int(getattr(resp, "status", 200)),
                    resp_hdrs,
                    resp.read().decode("utf-8", errors="replace"),
                )

        host = parsed.hostname
        port = parsed.port or 443
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        pool = self._get_pool(host, port)
        req_headers = {
            **headers,
            "Connection": "keep-alive",
            "Content-Length": str(len(body)),
        }

        for attempt in range(2):
            reused = False
            try:
                conn = pool.get_nowait()
                reused = True
            except queue.Empty:
                conn = http.client.HTTPSConnection(
                    host,
                    port,
                    timeout=timeout_seconds,
                    context=self._ssl_ctx,
                )
                with self._lock:
                    self.created_connections += 1

            try:
                conn.timeout = timeout_seconds
                if getattr(conn, "sock", None) is not None:
                    conn.sock.settimeout(timeout_seconds)
                conn.request("POST", path, body=body, headers=req_headers)
                resp = conn.getresponse()
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                raw_bytes = resp.read()
                status = int(resp.status)
                if reused:
                    with self._lock:
                        self.reused_connections += 1
                if not resp.will_close:
                    try:
                        pool.put_nowait(conn)
                    except queue.Full:
                        conn.close()
                else:
                    conn.close()
                return status, resp_hdrs, raw_bytes.decode("utf-8", errors="replace")
            except (
                http.client.RemoteDisconnected,
                http.client.CannotSendRequest,
                http.client.BadStatusLine,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise GeminiUnavailableError(
                    f"Không thể kết nối mạng tới AI API: {scrub_secret_text(str(exc))[:180]}"
                ) from exc
            except (TimeoutError, socket.timeout, OSError, http.client.HTTPException) as exc:
                try:
                    conn.close()
                except Exception:
                    pass
                raise GeminiUnavailableError(
                    f"Không thể kết nối mạng tới AI API: {scrub_secret_text(str(exc))[:180]}"
                ) from exc

        raise GeminiUnavailableError("Không thể thiết lập kết nối Keep-Alive tới AI API.")


_KEEPALIVE_POOL = KeepAliveHttpsPool(max_idle_per_host=12)


def _default_http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: int,
) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        return _KEEPALIVE_POOL.post_json(url, headers, body, timeout_seconds)
    except urllib.error.HTTPError as err:
        raw_err = ""
        try:
            raw_err = err.read().decode("utf-8", errors="replace")
        except Exception:
            raw_err = str(err)
        return int(err.code), raw_err
    except GeminiUnavailableError:
        raise
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise GeminiUnavailableError(
            f"Không thể kết nối mạng tới Gemini API: {exc}"
        ) from exc


def _default_http_get(
    url: str,
    headers: dict[str, str],
    timeout_seconds: int,
) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            return int(getattr(resp, "status", 200)), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        raw_err = ""
        try:
            raw_err = err.read().decode("utf-8", errors="replace")
        except Exception:
            raw_err = str(err)
        return int(err.code), raw_err
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise GeminiUnavailableError(
            f"Không thể kết nối mạng tới Gemini API: {exc}"
        ) from exc


def build_drawing_title_block_jpeg(
    pdf_engine: IPdfEngine,
    file_path: Path,
    *,
    dpi: int = DEFAULT_AI_RENDER_DPI,
    max_width_px: int = DEFAULT_AI_MAX_WIDTH_PX,
    jpeg_quality: int = DEFAULT_AI_JPEG_QUALITY,
) -> bytes:
    """Crop bottom-right title block + bottom strip of landscape engineering drawing sheets."""
    from pdf_doc_manager.infrastructure.ocr.image_preprocessor import (
        compose_header_footer_jpeg,
    )

    p1_bgr = _render_page_bgr(pdf_engine, file_path, 1, dpi=dpi)
    h, w = p1_bgr.shape[:2]
    # Bottom-right title block (right 48%, bottom 38%) + full lower strip for drawing number/title context
    title_block = p1_bgr[int(round(h * 0.62)) :, int(round(w * 0.52)) :]
    bottom_strip = p1_bgr[int(round(h * 0.78)) :, :]
    return compose_header_footer_jpeg(
        title_block,
        bottom_strip,
        max_width_px=max_width_px,
        jpeg_quality=jpeg_quality,
    )


class _ModelsNamespace:
    """SDK-compatible `client.models.list()` live model discovery facade."""

    def __init__(self, client: GeminiVisionClient) -> None:
        self._client = client

    def list(self, *, timeout_seconds: int = API_TEST_TIMEOUT_SECONDS) -> list[DiscoveredModel]:
        return self._client.list_models(timeout_seconds=timeout_seconds)


def _render_page_bgr(
    pdf_engine: IPdfEngine,
    file_path: Path,
    page_number: int,
    dpi: int,
    *,
    max_dimension: int | None = None,
) -> Any:
    render_bgr = getattr(pdf_engine, "render_page_bgr", None)
    if callable(render_bgr):
        if max_dimension is not None and max_dimension > 0:
            try:
                bgr = render_bgr(file_path, page_number, dpi=dpi, max_dimension=int(max_dimension))
            except TypeError:
                bgr = render_bgr(file_path, page_number, dpi=dpi)
        else:
            bgr = render_bgr(file_path, page_number, dpi=dpi)
        if bgr is not None:
            return bgr
    from pdf_doc_manager.infrastructure.ocr.pil_image_ops import decode_bgr

    png_bytes = pdf_engine.render_page_image(file_path, page_number, dpi=dpi)
    try:
        return decode_bgr(png_bytes)
    except ValueError as exc:
        raise RuntimeError(
            f"Không giải mã được ảnh trang {page_number} của {file_path.name}."
        ) from exc


_FOOTER_END_CUES: tuple[str, ...] = (
    "NOI NHAN",
    "KT. GIAM DOC",
    "TM. UY BAN",
    "CHU TICH",
    "PHO GIAM DOC",
    "GIAM DOC",
    "KT. CHU TICH",
    "TL. CHU TICH",
    "PHO CHU TICH",
    "CHANH VAN PHONG",
    "TRUONG BAN",
    "CUC TRUONG",
    "BO TRUONG",
    "THU TRUONG",
    "YOURS FAITHFULLY",
    "YOURS SINCERELY",
    "SINCERELY",
    "PROJECT DIRECTOR",
    "TEAM LEADER",
    "CHIEF RESIDENT ENGINEER",
    "GENERAL DIRECTOR",
    "DEPUTY GENERAL DIRECTOR",
)


def _detect_scanned_signature_page_by_red_seal(
    pdf_engine: IPdfEngine,
    file_path: Path,
    candidate_pages: list[int],
) -> int | None:
    """Fast 72-DPI scan on pages 2..5 to locate the signature stamp page on scanned multi-page PDFs."""
    if not candidate_pages or not Path(file_path).is_file():
        return None
    import numpy as np

    best_page: int | None = None
    best_ratio = 0.0
    for pno in candidate_pages:
        try:
            bgr = _render_page_bgr(pdf_engine, file_path, pno, dpi=72)
        except Exception:
            continue
        if bgr is None or bgr.size == 0 or bgr.ndim < 3:
            continue
        h, w = bgr.shape[:2]
        if h < 20 or w < 20:
            continue
        # Focus on right-half interior box (avoid left giáp lai edge stamp margins)
        roi = bgr[int(0.08 * h) : int(0.96 * h), int(0.40 * w) : int(0.92 * w)]
        if roi.size == 0:
            continue
        r = roi[:, :, 2].astype(np.int16)
        gb_max = np.maximum(roi[:, :, 0], roi[:, :, 1]).astype(np.int16)
        red_mask = (r > 120) & ((r - gb_max) > 45)
        ratio = float(np.mean(red_mask))
        if ratio > best_ratio:
            best_ratio = ratio
            best_page = pno
            if best_ratio >= 0.0040:
                break
    return best_page if best_ratio >= 0.0020 else None


def select_footer_page_number(
    pdf_engine: IPdfEngine,
    file_path: Path,
    page_count: int,
    *,
    pages: list[PageContent] | None = None,
) -> int:
    """Detect the main-document closing/signature page before trailing appendices when page_count >= 4."""
    safe_pages = max(1, int(page_count or 1))
    if safe_pages < 4:
        return safe_pages
    # Thick technical books/standards (>= 40 pages) without preloaded pages never carry a Decree-30 closing
    # signature on pages 2..12; skip expensive multi-page text/red-seal probing immediately.
    if safe_pages >= 40 and not pages:
        return safe_pages

    by_num = {p.page_number: (p.raw_text or "") for p in (pages or [])}
    max_scan = min(12, safe_pages)
    matched_page: int | None = None
    extract_fn = getattr(pdf_engine, "extract_page_text", None)
    scanned_candidates: list[int] = []

    for pno in range(2, max_scan + 1):
        raw_txt = by_num.get(pno, "")
        if not raw_txt.strip() and callable(extract_fn):
            try:
                pc = extract_fn(file_path, pno)
                raw_txt = (pc.raw_text if pc is not None else "") or ""
            except Exception:
                raw_txt = ""
        up = to_matching_upper(raw_txt)
        if len(up) < 25:
            scanned_candidates.append(pno)
        if not up:
            continue
        has_footer_cue = any(cue in up for cue in _FOOTER_END_CUES)
        # Skip trailing appendix pages once they begin unless clear signature cues exist on the same page
        first_line_up = up.splitlines()[0].strip() if up.splitlines() else ""
        if first_line_up.startswith("PHU LUC") and not (
            "NOI NHAN" in up or "KT." in up or "TM." in up or "CHU TICH" in up or "GIAM DOC" in up
        ):
            if matched_page is not None:
                break
            continue
        if has_footer_cue:
            matched_page = pno

    if matched_page is not None:
        return matched_page

    # Scanned multi-page fallback: probe pages 2..5 at 72 DPI for an interior right-half red official seal
    interior_scanned = [p for p in scanned_candidates if p < safe_pages]
    if interior_scanned and len(scanned_candidates) >= max(1, len(range(2, max_scan + 1)) - 1):
        seal_page = _detect_scanned_signature_page_by_red_seal(
            pdf_engine, file_path, interior_scanned
        )
        if seal_page is not None:
            return seal_page

    return safe_pages


def build_header_footer_composite_jpeg(
    pdf_engine: IPdfEngine,
    file_path: Path,
    page_count: int,
    *,
    dpi: int = DEFAULT_AI_RENDER_DPI,
    header_ratio: float = DEFAULT_AI_HEADER_RATIO,
    footer_ratio: float = DEFAULT_AI_FOOTER_RATIO,
    max_width_px: int = DEFAULT_AI_MAX_WIDTH_PX,
    footer_page_number: int | None = None,
    pages: list[PageContent] | None = None,
    jpeg_quality: int = DEFAULT_AI_JPEG_QUALITY,
) -> bytes:
    """Crop Page 1 top header (35%) + closing signature footer (28%) at 140 DPI into 1 JPEG (78%)."""
    safe_pages = max(1, int(page_count or 1))
    h_ratio = max(0.15, min(0.70, float(header_ratio)))
    f_ratio = max(0.15, min(0.70, float(footer_ratio)))

    p1_bgr = _render_page_bgr(pdf_engine, file_path, 1, dpi=dpi)
    h1, _ = p1_bgr.shape[:2]
    header_y0 = 0
    if h1 > 80:
        import numpy as np
        from pdf_doc_manager.infrastructure.ocr.pil_image_ops import bgr_to_gray

        gray_p1 = bgr_to_gray(p1_bgr)
        ink_p1 = np.where(np.mean(gray_p1 < 235, axis=1) > 0.002)[0]
        if len(ink_p1) > 0:
            header_y0 = max(0, int(ink_p1[0]) - int(round(0.02 * h1)))
            if header_y0 > int(round(0.20 * h1)):
                header_y0 = int(round(0.20 * h1))
    header_y1 = min(h1, header_y0 + max(20, int(round(h1 * h_ratio))))
    header_crop = p1_bgr[header_y0:header_y1, :]

    target_footer_page = (
        int(footer_page_number)
        if footer_page_number is not None
        else select_footer_page_number(pdf_engine, file_path, safe_pages, pages=pages)
    )
    target_footer_page = max(1, min(safe_pages, target_footer_page))

    if target_footer_page <= 1:
        last_bgr = p1_bgr
    else:
        last_bgr = _render_page_bgr(pdf_engine, file_path, target_footer_page, dpi=dpi)
    hn, _ = last_bgr.shape[:2]
    y_start = max(0, min(hn - 20, int(round(hn * (1.0 - f_ratio)))))
    y_end = hn
    if target_footer_page > 1 and hn > 40:
        import numpy as np
        from pdf_doc_manager.infrastructure.ocr.pil_image_ops import bgr_to_gray

        gray_last = bgr_to_gray(last_bgr)
        ink_rows = np.where(np.mean(gray_last < 235, axis=1) > 0.002)[0]
        if len(ink_rows) > 0:
            y_end = max(20, min(hn, int(ink_rows[-1]) + int(round(0.04 * hn))))
            crop_h = max(20, int(round(hn * f_ratio)))
            y_start = max(0, y_end - crop_h)
    footer_crop = last_bgr[y_start:y_end, :]

    from pdf_doc_manager.infrastructure.ocr.image_preprocessor import (
        compose_header_footer_jpeg,
    )

    return compose_header_footer_jpeg(
        header_crop,
        footer_crop,
        max_width_px=max_width_px,
        jpeg_quality=jpeg_quality,
    )


class GeminiVisionClient:
    """Thread-safe Gemini generateContent client supporting Structured Outputs, 429/503 retries & model fallback."""

    def __init__(
        self,
        config: AiConfig,
        *,
        http_post: HttpPostFn | None = None,
        http_get: HttpGetFn | None = None,
        max_429_retries: int = 2,
        sleep_fn: Callable[[float], None] | None = None,
        notification_service: NotificationService | None = None,
        model_router: DynamicModelRouter | None = None,
        genai_module: Any | None = None,
    ) -> None:
        self.config = config
        self.rotator = ApiKeyRotator(config.api_keys)
        self._http_post = http_post or _default_http_post
        self._http_get = http_get or _default_http_get
        self._genai_module = genai_module
        self._max_429_retries = max(0, int(max_429_retries))
        self._sleep_fn = sleep_fn
        self.notification_service = (
            notification_service
            if notification_service is not None
            else get_default_notification_service()
        )
        self.last_used_model: str | None = None
        self.last_used_endpoint_type: str = "ai_studio"
        self._rate_lock = threading.Lock()
        self._last_live_call_at: float | None = None
        self._backoff_lock = threading.Lock()
        self._backoff_factor = 1.0
        self.models = _ModelsNamespace(self)
        self.router = model_router or DynamicModelRouter(
            list_models_fn=self.models.list,
            routing_mode=getattr(config, "model_routing_mode", AUTO_MODEL_ROUTING_MODE),
            manual_model=getattr(config, "model", DEFAULT_GEMINI_MODEL) or DEFAULT_GEMINI_MODEL,
        )

    def list_models(self, *, timeout_seconds: int = API_TEST_TIMEOUT_SECONDS) -> list[DiscoveredModel]:
        """Discover live Gemini models from Google Generative Language API (`GET /v1beta/models`)."""
        candidates = self.rotator.acquire_ordered_candidates()
        if not candidates:
            return []
        eff_timeout = max(2, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS))
        for _, api_key in candidates:
            headers = {"x-goog-api-key": api_key}
            try:
                status_code, raw_body = self._http_get(
                    _GEMINI_LIST_MODELS_URL, headers, eff_timeout
                )
            except GeminiApiError:
                continue
            if status_code != 200:
                continue
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError:
                continue
            raw_models = parsed.get("models") if isinstance(parsed, dict) else None
            if not isinstance(raw_models, list):
                continue
            results: list[DiscoveredModel] = []
            for item in raw_models:
                if not isinstance(item, dict):
                    continue
                mid = normalize_model_id(str(item.get("name") or ""))
                if not mid:
                    continue
                methods = tuple(str(m) for m in (item.get("supportedGenerationMethods") or ()))
                results.append(
                    DiscoveredModel(
                        model_id=mid,
                        display_name=str(item.get("displayName") or mid),
                        supported_methods=methods,
                    )
                )
            return results
        return []

    def recommended_workers(self) -> int:
        """Scale parallel AI workers as `min(8, max(4, len(api_keys) * 3))` (1 when no key)."""
        n = self.rotator.count()
        if n <= 0:
            return 1
        cap = max(1, int(getattr(self.config, "max_parallel_workers", 8) or 8))
        return min(cap, max(4, n * 3))

    @property
    def backoff_factor(self) -> float:
        return self._backoff_factor

    def _register_rate_limit(self) -> None:
        """Adaptive slow-down after HTTP 429: double per-key spacing (max x8)."""
        with self._backoff_lock:
            self._backoff_factor = min(8.0, self._backoff_factor * 2.0)

    def _register_success(self) -> None:
        with self._backoff_lock:
            if self._backoff_factor > 1.0:
                self._backoff_factor = max(1.0, self._backoff_factor * 0.75)

    def effective_per_key_delay_seconds(self) -> float:
        """Per-Key Rate Limiter (`min_interval = 0.8s` default per key) x adaptive 429 backoff."""
        base = max(
            0.0,
            float(
                getattr(
                    self.config,
                    "multi_key_delay_seconds",
                    DEFAULT_PER_KEY_MIN_INTERVAL,
                )
            ),
        )
        return base * self._backoff_factor

    def _pace_live_request(self, cancellation_token: Any | None = None) -> None:
        delay = float(getattr(self.config, "request_delay_seconds", 0.0) or 0.0)
        if delay <= 0.0 or self._http_post is not _default_http_post:
            return
        with self._rate_lock:
            now = time.monotonic()
            if self._last_live_call_at is not None:
                wait_s = (self._last_live_call_at + delay) - now
                while wait_s > 0.0:
                    if cancellation_token is not None and (
                        getattr(cancellation_token, "should_stop", lambda: False)()
                        or cancellation_token.is_cancelled()
                    ):
                        raise GeminiApiError("Đã hủy/tạm dừng tác vụ gọi Gemini API.")
                    time.sleep(min(0.25, wait_s))
                    wait_s = (self._last_live_call_at + delay) - time.monotonic()
            self._last_live_call_at = time.monotonic()

    def is_configured(self) -> bool:
        return bool(self.config.enabled and self.rotator.count() > 0)

    @staticmethod
    def _extract_candidate_text(response_json: dict[str, Any]) -> str:
        candidates = response_json.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise GeminiApiError("Gemini API không trả về candidate hợp lệ.")
        first = candidates[0]
        content = first.get("content") if isinstance(first, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise GeminiApiError("Phản hồi Gemini thiếu content.parts.")
        texts = [
            str(p.get("text"))
            for p in parts
            if isinstance(p, dict) and p.get("text") is not None
        ]
        joined = "".join(texts).strip()
        if not joined:
            raise GeminiApiError("Phản hồi Gemini không chứa nội dung văn bản JSON.")
        return joined

    def _sleep_with_cancel(
        self,
        delay: float,
        *,
        cancellation_token: Any | None = None,
    ) -> None:
        if delay <= 0.0:
            return
        if self._sleep_fn is not None:
            if cancellation_token is not None and (
                getattr(cancellation_token, "should_stop", lambda: False)()
                or cancellation_token.is_cancelled()
            ):
                raise GeminiApiError("Đã hủy/tạm dừng tác vụ gọi Gemini API.")
            self._sleep_fn(delay)
            return
        end_wait = time.monotonic() + delay
        while time.monotonic() < end_wait:
            if cancellation_token is not None and (
                getattr(cancellation_token, "should_stop", lambda: False)()
                or cancellation_token.is_cancelled()
            ):
                raise GeminiApiError("Đã hủy/tạm dừng tác vụ gọi Gemini API.")
            time.sleep(min(0.20, max(0.0, end_wait - time.monotonic())))

    def _prepare_payload_for_model(
        self,
        payload: dict[str, Any],
        model_id: str,
    ) -> dict[str, Any]:
        """Strip responseMimeType/responseSchema for open-weight Gemma models on AI Studio."""
        if not (model_id or "").strip().lower().startswith("gemma-"):
            return payload
        out = dict(payload)
        gcfg = dict(out.get("generationConfig") or {})
        gcfg.pop("responseMimeType", None)
        gcfg.pop("responseSchema", None)
        if gcfg:
            out["generationConfig"] = gcfg
        return out

    @staticmethod
    def _strip_json_fences(raw_text: str) -> str:
        txt = (raw_text or "").strip()
        if txt.startswith("```"):
            lines = txt.splitlines()
            if lines and lines[0].strip().startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            txt = "\n".join(lines).strip()
        if not txt.startswith("{"):
            first = txt.find("{")
            last = txt.rfind("}")
            if first != -1 and last != -1 and last > first:
                txt = txt[first : last + 1]
        return txt

    def _call_with_rotation(
        self,
        payload: dict[str, Any],
        *,
        cancellation_token: Any | None = None,
        timeout_override: int | None = None,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        use_live_discovery: bool = False,
        explicit_model_chain: list[str] | None = None,
        use_vertex: bool = False,
        explicit_candidates: list[tuple[int, str]] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        candidates = (
            list(explicit_candidates)
            if explicit_candidates is not None
            else self.rotator.acquire_ordered_candidates()
        )
        if not candidates:
            raise GeminiApiError("Chưa cấu hình Gemini API Key.")

        routing_mode = getattr(self.config, "model_routing_mode", AUTO_MODEL_ROUTING_MODE)
        self.router.routing_mode = routing_mode
        configured_model = (self.config.model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        self.router.manual_model = configured_model
        if explicit_model_chain:
            model_chain = list(explicit_model_chain)
        else:
            model_chain = self.router.get_fallback_chain(
                task_type,
                use_live_discovery=(use_live_discovery and self._http_get is _default_http_get),
            )
            # Append proven active fallback models in case configured/preview models return 403/404 on a project
            for fb in CONNECTION_TEST_FALLBACK_MODELS:
                if fb not in model_chain:
                    model_chain.append(fb)
        eff_timeout = (
            max(1, int(timeout_override))
            if timeout_override is not None
            else max(1, int(self.config.timeout_seconds))
        )
        retry_delays = OVERLOAD_RETRY_DELAYS
        attempts_per_model = 1 + min(len(retry_delays), self._max_429_retries)
        last_error: Exception | None = None

        for model_idx, active_model in enumerate(model_chain):
            if model_idx > 0:
                logger.warning(
                    "Chuyển sang model dự phòng '%s' sau khi model trước quá tải/hạn chế.",
                    active_model,
                )
                candidates = self.rotator.acquire_ordered_candidates()

            overload_exhausted_for_model = False
            model_restricted_fallback = False
            for attempt in range(attempts_per_model):
                if attempt > 0:
                    delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
                    logger.warning(
                        "Tạm chờ %.1fs trước khi thử lại model '%s' sau HTTP 503/429 (lần thử lại %d/%d).",
                        delay,
                        active_model,
                        attempt,
                        attempts_per_model - 1,
                    )
                    self._sleep_with_cancel(delay, cancellation_token=cancellation_token)
                    candidates = self.rotator.acquire_ordered_candidates()

                all_overloaded = True
                total_keys = self.rotator.count()
                for cand_pos, (idx_1based, api_key) in enumerate(candidates):
                    if cancellation_token is not None and (
                        getattr(cancellation_token, "should_stop", lambda: False)()
                        or cancellation_token.is_cancelled()
                    ):
                        raise GeminiApiError("Đã hủy/tạm dừng tác vụ gọi Gemini API.")

                    if self._http_post is _default_http_post and payload is not None:
                        self.rotator.wait_for_key_slot(
                            api_key,
                            self.effective_per_key_delay_seconds(),
                            cancellation_token=cancellation_token,
                        )

                    url = _resolve_generate_url(active_model, api_key, use_vertex=use_vertex)
                    key_kind = classify_api_key(api_key, use_vertex=use_vertex)
                    model_payload = self._prepare_payload_for_model(payload, active_model)
                    headers = {
                        "Content-Type": "application/json",
                        "Connection": "keep-alive",
                        "x-goog-api-key": api_key,
                    }
                    try:
                        status_code, raw_body = self._http_post(
                            url,
                            headers,
                            model_payload,
                            eff_timeout,
                        )
                    except GeminiApiError as exc:
                        last_error = exc
                        raise

                    if status_code == 200:
                        try:
                            parsed = json.loads(raw_body)
                        except json.JSONDecodeError as exc:
                            raise GeminiApiError(f"Gemini trả về JSON không hợp lệ: {exc}") from exc
                        if not isinstance(parsed, dict):
                            raise GeminiApiError("Phản hồi JSON từ Gemini không đúng định dạng.")
                        self.last_used_model = active_model
                        self.last_used_endpoint_type = key_kind
                        self._register_success()
                        get_quota_tracker().record_success("gemini", "Google Gemini", api_key)
                        return idx_1based, parsed

                    if status_code == 429:
                        self.rotator.mark_rate_limited(api_key)
                        self._register_rate_limit()
                        get_quota_tracker().record_rate_limit(
                            "gemini", "Google Gemini", api_key, f"HTTP 429 ({active_model})"
                        )
                        if cand_pos + 1 < len(candidates):
                            next_key_idx = candidates[cand_pos + 1][0]
                            self.notification_service.notify_key_rotated(
                                exhausted_key_index=idx_1based,
                                next_key_index=next_key_idx,
                                total_keys=total_keys,
                                model=active_model,
                            )
                        last_error = GeminiRateLimitError(
                            f"API Key #{idx_1based} gặp giới hạn tốc độ (HTTP 429) trên {active_model}."
                        )
                        logger.warning(
                            "Gemini HTTP 429 ở key #%d (model=%s), xoay vòng key / chuẩn bị fallback.",
                            idx_1based,
                            active_model,
                        )
                        continue

                    if status_code == 503:
                        last_error = GeminiUnavailableError(
                            f"Model {active_model} đang quá tải tạm thời (HTTP 503)."
                        )
                        logger.warning(
                            "Gemini HTTP 503 ở key #%d (model=%s).",
                            idx_1based,
                            active_model,
                        )
                        continue

                    if (
                        status_code == 404
                        or (
                            status_code == 403
                            and not _is_invalid_api_key_error(raw_body)
                            and not _is_vertex_specific_error(raw_body)
                            and model_idx + 1 < len(model_chain)
                        )
                        or (
                            status_code == 400
                            and key_kind == "vertex_ai"
                            and model_idx + 1 < len(model_chain)
                        )
                    ):
                        # Model unavailable or restricted on this project (403/404) -> fall back to next model
                        self.router.mark_model_restricted(active_model)
                        last_error = GeminiApiError(
                            f"Model {active_model} không khả dụng trên dự án hiện tại (HTTP {status_code})."
                        )
                        model_restricted_fallback = True
                        all_overloaded = False
                        break

                    all_overloaded = False
                    if (
                        not use_vertex
                        and status_code in (400, 401, 403)
                        and _is_vertex_specific_error(raw_body)
                    ):
                        # Retry once against Vertex Express endpoint ONLY if standard AI Studio returned a Vertex-specific error
                        try:
                            v_url = _resolve_generate_url(active_model, api_key, use_vertex=True)
                            v_status, v_body = self._http_post(v_url, headers, payload, eff_timeout)
                            if v_status == 200:
                                parsed_v = json.loads(v_body)
                                if isinstance(parsed_v, dict):
                                    self.last_used_model = active_model
                                    self.last_used_endpoint_type = "vertex_ai"
                                    self._register_success()
                                    return idx_1based, parsed_v
                        except Exception:
                            pass
                        last_error = GeminiApiError(
                            f"API Key #{idx_1based} (HTTP {status_code}): {build_vertex_key_guidance_vi()}"
                        )
                        continue

                    if status_code in (401, 403):
                        get_quota_tracker().record_error(
                            "gemini", "Google Gemini", api_key, f"HTTP {status_code}"
                        )
                        last_error = GeminiApiError(
                            f"API Key #{idx_1based} không hợp lệ hoặc bị từ chối (HTTP {status_code})."
                        )
                        continue

                    if status_code >= 500:
                        last_error = GeminiUnavailableError(
                            f"Dịch vụ Gemini tạm thời gián đoạn (HTTP {status_code})."
                        )
                        continue

                    last_error = GeminiApiError(
                        f"Gemini API trả lỗi HTTP {status_code}: {scrub_secret_text(raw_body)[:240]}"
                    )
                    break

                if model_restricted_fallback:
                    break
                if all_overloaded and isinstance(
                    last_error, (GeminiRateLimitError, GeminiUnavailableError)
                ):
                    overload_exhausted_for_model = True
                    continue
                break

            if not (overload_exhausted_for_model or model_restricted_fallback):
                break

        assert last_error is not None
        if isinstance(last_error, GeminiRateLimitError):
            self.notification_service.notify_all_keys_exhausted(
                total_keys=self.rotator.count(),
                model=configured_model,
                detail=str(last_error),
            )
        raise last_error

    def test_connection(
        self,
        *,
        timeout_seconds: int | None = API_TEST_TIMEOUT_SECONDS,
    ) -> GeminiConnectionStatus:
        """Test configured Gemini keys (`AIzaSy...` & `AQ....`) on standard Google AI Studio with auto model fallback."""
        configured_model = (self.config.model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        all_keys = self.rotator.keys
        total_keys = len(all_keys)
        if total_keys == 0:
            return GeminiConnectionStatus(
                ok=False,
                message="Chưa nhập Gemini API Key nào.",
                model=configured_model,
                keys_tested=0,
            )

        eff_timeout = (
            max(1, int(timeout_seconds))
            if timeout_seconds is not None
            else API_TEST_TIMEOUT_SECONDS
        )
        explicit_vertex = bool(getattr(self.config, "use_vertex_ai", False))

        # Optionally discover live models from standard Google AI Studio when GET hook or live network is used
        discovered_active: list[str] = []
        should_discover = (self._http_get is not _default_http_get) or (
            self._http_post is _default_http_post and self._genai_module is None
        )
        if should_discover and not explicit_vertex:
            try:
                raw_discovered = self.list_models(timeout_seconds=eff_timeout)
                usable = filter_usable_gemini_models(raw_discovered)
            except Exception as exc:
                logger.warning("Không truy vấn được models.list() trước khi ping: %s", exc)
                usable = []
            if usable:
                with self.router._lock:
                    self.router._cached_models = list(usable)
                    self.router._cache_timestamp = time.monotonic()
                discovered_active = select_active_models_for_ping(usable)

        # Always test the selected model FIRST, then fall back across active models
        # (`gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-flash-latest`, `gemini-3-flash-preview`, ...)
        ping_chain = build_connection_test_model_chain(
            configured_model,
            discovered_models=discovered_active,
        )

        # Prefer official `google.genai.Client(api_key=key, http_options={"timeout": 30000})` on standard AI Studio
        use_genai_sdk = self._genai_module is not None or (
            self._http_post is _default_http_post and self._http_get is _default_http_get
        )
        if use_genai_sdk:
            sdk_available = True
            sdk_last_err: str | None = None
            for key_idx, api_key in enumerate(all_keys, start=1):
                try:
                    ok_sdk, used_model, err_sdk = ping_with_genai_client(
                        api_key,
                        ping_chain,
                        timeout_seconds=eff_timeout,
                        vertexai=explicit_vertex,
                        genai_module=self._genai_module,
                    )
                    # Only fall back to vertexai=True if standard AI Studio explicitly returned a Vertex-specific error
                    if not ok_sdk and not explicit_vertex and _is_vertex_specific_error(err_sdk):
                        ok_v, used_v, err_v = ping_with_genai_client(
                            api_key,
                            ping_chain,
                            timeout_seconds=eff_timeout,
                            vertexai=True,
                            genai_module=self._genai_module,
                        )
                        if ok_v and used_v:
                            self.last_used_model = used_v
                            self.last_used_endpoint_type = "vertex_ai"
                            return GeminiConnectionStatus(
                                ok=True,
                                message=(
                                    f"Kết nối thành công tới {used_v} qua Vertex AI "
                                    f"(Key #{key_idx}/{total_keys})."
                                ),
                                model=used_v,
                                keys_tested=total_keys,
                                working_key_index=key_idx,
                            )
                        err_sdk = err_v or err_sdk
                except ImportError:
                    sdk_available = False
                    break

                if ok_sdk and used_model:
                    self.last_used_model = used_model
                    self.last_used_endpoint_type = "vertex_ai" if explicit_vertex else "ai_studio"
                    if used_model != configured_model:
                        msg = (
                            f"Kết nối thành công tới {used_model} "
                            f"(tự động chuyển dự phòng từ {configured_model}, Key #{key_idx}/{total_keys})."
                        )
                    else:
                        msg = f"Kết nối thành công tới {used_model} (Key #{key_idx}/{total_keys})."
                    return GeminiConnectionStatus(
                        ok=True,
                        message=msg,
                        model=used_model,
                        keys_tested=total_keys,
                        working_key_index=key_idx,
                    )
                sdk_last_err = err_sdk

            if sdk_available:
                err_msg = sdk_last_err or "Không kết nối được Gemini API."
                if "aistudio.google.com/apikey" not in err_msg:
                    err_msg = f"{err_msg} — {build_vertex_key_guidance_vi()}"
                return GeminiConnectionStatus(
                    ok=False,
                    message=err_msg,
                    model=ping_chain[0] if ping_chain else configured_model,
                    keys_tested=total_keys,
                )

        ping_payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": 'Trả về JSON {"ok": true}'}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 32,
                "responseMimeType": "application/json",
            },
        }
        try:
            key_idx, _ = self._call_with_rotation(
                ping_payload,
                timeout_override=eff_timeout,
                explicit_model_chain=ping_chain,
                use_vertex=explicit_vertex,
            )
            used_model = self.last_used_model or configured_model
            if self.last_used_endpoint_type == "vertex_ai":
                msg = (
                    f"Kết nối thành công tới {used_model} qua Vertex AI "
                    f"(Key #{key_idx}/{total_keys})."
                )
            elif used_model != configured_model:
                msg = (
                    f"Kết nối thành công qua model dự phòng {used_model} "
                    f"(model {configured_model} không khả dụng/quá tải, Key #{key_idx}/{total_keys})."
                )
            else:
                msg = f"Kết nối thành công tới {used_model} (Key #{key_idx}/{total_keys})."
            return GeminiConnectionStatus(
                ok=True,
                message=msg,
                model=used_model,
                keys_tested=total_keys,
                working_key_index=key_idx,
            )
        except GeminiApiError as exc:
            err_msg = str(exc)
            if "aistudio.google.com/apikey" not in err_msg:
                err_msg = f"{err_msg} — {build_vertex_key_guidance_vi()}"
            return GeminiConnectionStatus(
                ok=False,
                message=err_msg,
                model=self.last_used_model or configured_model,
                keys_tested=total_keys,
            )

    def extract_metadata_from_image(
        self,
        image_jpeg_bytes: bytes,
        *,
        file_name: str = "",
        page_count: int = 1,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        cancellation_token: Any | None = None,
        explicit_model: str | None = None,
        explicit_api_key: str | None = None,
    ) -> dict[str, Any]:
        """Call Gemini Vision API using binary `types.Part.from_bytes` + HTTP Keep-Alive."""
        image_part = types.Part.from_bytes(data=image_jpeg_bytes, mime_type="image/jpeg")
        orig_name = Path(file_name).name if file_name else "document.pdf"
        fn_meta = parse_filename_metadata(orig_name)
        hint_parts: list[str] = []
        if fn_meta.doc_number:
            hint_parts.append(f"số hiệu gợi ý từ tên file={fn_meta.doc_number}")
        if fn_meta.issue_date:
            hint_parts.append(f"ngày gợi ý từ tên file={fn_meta.issue_date}")
        hint_txt = f" ({'; '.join(hint_parts)})" if hint_parts else ""
        safe_hint_name = sanitize_filename_hint_for_ai(orig_name)
        prompt = (
            f"{_ADMIN_VISION_PROMPT}\n"
            f"Tên file gốc: {safe_hint_name} ({page_count} trang){hint_txt}."
        )
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"text": prompt},
                        image_part.to_inline_dict(),
                    ],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }
        _, resp_json = self._call_with_rotation(
            payload,
            task_type=task_type,
            cancellation_token=cancellation_token,
            explicit_model_chain=[explicit_model] if explicit_model else None,
            explicit_candidates=[(1, explicit_api_key)] if explicit_api_key else None,
        )
        raw_text = self._strip_json_fences(self._extract_candidate_text(resp_json))
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiApiError(f"Không parse được JSON metadata từ Gemini: {exc}") from exc
        if not isinstance(data, dict):
            raise GeminiApiError("Payload metadata từ Gemini không phải JSON object.")
        return data

    def generate_structured_json(
        self,
        prompt: str,
        response_schema: dict[str, Any],
        *,
        task_type: str | TaskType = TaskType.EXECUTIVE_SUMMARY,
        image_jpeg_bytes: bytes | None = None,
        temperature: float = 0.1,
        cancellation_token: Any | None = None,
    ) -> dict[str, Any]:
        """Execute a task-routed Gemini structured JSON request (text or multimodal)."""
        parts: list[dict[str, Any]] = [{"text": prompt}]
        if image_jpeg_bytes:
            parts.append(
                types.Part.from_bytes(
                    data=image_jpeg_bytes, mime_type="image/jpeg"
                ).to_inline_dict()
            )
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": float(temperature),
                "responseMimeType": "application/json",
                "responseSchema": response_schema,
            },
        }
        _, resp_json = self._call_with_rotation(
            payload,
            task_type=task_type,
            cancellation_token=cancellation_token,
        )
        raw_text = self._extract_candidate_text(resp_json)
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiApiError(f"Không parse được JSON phản hồi từ Gemini: {exc}") from exc
        if not isinstance(data, dict):
            raise GeminiApiError("Phản hồi JSON từ Gemini không phải JSON object.")
        return data


_STALE_FILENAME_PREFIX_RE = __import__("re").compile(
    r"^(?:(?:0000-00-00|000000|00000000)[_\-\s]+)*"
    r"(?:(?:BCKS|BCNCKT|BCNCTKT|BCKTKT|HSTK|HSTKKT|TKCS|TKKT|TKBVTC|BVTC|TM|BT|BV|BTD|DT|CDKT|HSDT|HSMT|BCTT|PVB|VB|HS|KHONGSO)[_\-\s]+){2,}",
    __import__("re").IGNORECASE,
)


def sanitize_filename_hint_for_ai(file_name: str) -> str:
    """Strip repeated/corrupted stale doc-type prefixes (e.g. `BCKS_BCKS-BCKS-...`) before prompting AI."""
    name = Path(str(file_name or "document.pdf")).name
    ext = Path(name).suffix or ".pdf"
    stem = Path(name).stem
    cleaned = _STALE_FILENAME_PREFIX_RE.sub("", stem).strip(" _-")
    if cleaned and len(cleaned) >= 4:
        return f"{cleaned}{ext}"
    return name


def _reconcile_technical_dossier_fields(
    doc_type: str | None,
    doc_group: str | None,
    summary: str | None,
    doc_number: str | None = None,
) -> tuple[str | None, str | None]:
    """Deterministically correct obvious Cover-Page misclassifications (e.g. BCNCKT mis-tagged as Khảo sát/BCKS, Standards mis-tagged as Quyết định/Thông báo)."""
    sum_up = to_matching_upper(summary or "")
    type_up = to_matching_upper(doc_type or "")
    grp_up = to_matching_upper(doc_group or "")
    num_raw = (doc_number or "").strip()
    combined = f"{type_up} {sum_up}".strip()
    if not combined and not num_raw:
        return doc_type, doc_group

    # 0a. Technical Standards & Norms (TB 10001-2016, TCVN, QCVN, GB, Q/CR, ISO, Quy phạm thiết kế/thi công...)
    # A real Decree-30 Quyết định/Công văn/Thông báo has a slash-agency number like "125/QĐ-BGTVT", never "TB 10001-2016".
    if num_raw and is_standard_code(num_raw):
        std_type = (
            "Quy chuẩn"
            if (num_raw.upper().startswith("QCVN") or "QUY CHUAN" in type_up)
            else "Tiêu chuẩn"
        )
        std_group = doc_group if grp_up not in ("", "KHAC", "BAO CAO") else "Thiết kế"
        return std_type, std_group

    is_admin_slash_number = bool(
        num_raw
        and "/" in num_raw
        and any(
            tok in num_raw.upper()
            for tok in ("/QD", "/QĐ", "/CV", "/TTR", "/BC", "/NQ", "/CT", "/TT", "/HD", "/HĐ")
        )
    )
    if not is_admin_slash_number and (
        type_up in ("TIEU CHUAN", "QUY CHUAN", "QUY PHAM", "TIEU CHUAN KY THUAT", "QUY CHUAN KY THUAT")
        or sum_up.startswith(
            (
                "QUY PHAM THIET KE",
                "QUY PHAM THI CONG",
                "QUY PHAM NGHIEM THU",
                "QUY PHAM KHAO SAT",
                "TIEU CHUAN QUOC GIA",
                "TIEU CHUAN CONG NGHIEP",
                "TIEU CHUAN KY THUAT",
                "QUY CHUAN KY THUAT",
                "CODE FOR DESIGN",
                "CODE FOR CONSTRUCTION",
                "STANDARD FOR DESIGN",
                "TECHNICAL CODE FOR",
            )
        )
        or any(
            zh in (summary or "")
            for zh in ("中华人民共和国行业标准", "中华人民共和国国家标准", "设计规范", "施工规范", "验收标准")
        )
        or bool(extract_standard_code((summary or "")[:64]))
    ):
        std_type = (
            "Quy chuẩn"
            if ("QUY CHUAN" in type_up or sum_up.startswith("QUY CHUAN"))
            else "Tiêu chuẩn"
        )
        std_group = doc_group if grp_up not in ("", "KHAC", "BAO CAO") else "Thiết kế"
        return std_type, std_group

    # 0b. Engineering Tables / Summary Schedules (Bảng biểu / Bảng tổng hợp / 汇总表)
    if not is_admin_slash_number and (
        type_up in ("BANG BIEU", "BANG TONG HOP", "BIEU BANG", "SUMMARY TABLE", "TECHNICAL TABLE")
        or (
            type_up in ("", "BAO CAO NGHIEN CUU KHA THI", "BAO CAO NGHIEN CUU TIEN KHA THI", "HO SO THIET KE", "THUYET MINH", "VAN BAN", "PHI VAN BAN")
            and (
                sum_up.startswith(
                    (
                        "BANG TONG HOP",
                        "BANG THONG KE",
                        "BANG THONG SO",
                        "BANG SO SANH",
                        "BIEU TONG HOP",
                        "SUMMARY TABLE",
                    )
                )
                or any(zh in (summary or "") for zh in ("汇总表", "统计表", "一览表", "明细表", "技术标准表"))
            )
        )
    ):
        tbl_group = doc_group if grp_up not in ("", "KHAC", "BAO CAO") else "Thiết kế"
        return "Bảng biểu", tbl_group

    # 0. Appraisal reports / appraisal notices MUST NEVER be hijacked into BCNCKT / HSTK
    # even when their title mentions "Báo cáo nghiên cứu khả thi" or "Thiết kế kỹ thuật" as the appraised subject!
    if any(
        kw in combined
        for kw in ("BAO CAO KET QUA THAM DINH", "BAO CAO THAM DINH")
    ):
        if type_up in (
            "",
            "BAO CAO",
            "BAO CAO THAM DINH",
            "BAO CAO KET QUA THAM DINH",
            "BAO CAO NGHIEN CUU KHA THI",
            "BAO CAO NGHIEN CUU TIEN KHA THI",
            "BAO CAO KINH TE - KY THUAT",
            "BAO CAO KINH TE KY THUAT",
            "HO SO THIET KE",
            "BAO CAO KHAO SAT",
        ):
            return "Báo cáo thẩm định", "Thẩm tra/Thẩm định"
        return doc_type, (doc_group or "Thẩm tra/Thẩm định")
    if any(
        kw in combined
        for kw in ("THONG BAO KET QUA THAM DINH", "THONG BAO THAM DINH", "VAN BAN THAM DINH")
    ):
        if type_up in (
            "",
            "THONG BAO",
            "CONG VAN",
            "BAO CAO",
            "THONG BAO THAM DINH",
            "THONG BAO KET QUA THAM DINH",
            "BAO CAO NGHIEN CUU KHA THI",
            "BAO CAO NGHIEN CUU TIEN KHA THI",
            "BAO CAO KINH TE - KY THUAT",
            "BAO CAO KINH TE KY THUAT",
            "HO SO THIET KE",
            "BAO CAO KHAO SAT",
        ):
            return "Thông báo thẩm định", "Thẩm tra/Thẩm định"
        return doc_type, (doc_group or "Thẩm tra/Thẩm định")
    if any(kw in combined for kw in ("BAO CAO KET QUA THAM TRA", "BAO CAO THAM TRA")):
        if type_up in ("", "BAO CAO", "BAO CAO NGHIEN CUU KHA THI", "HO SO THIET KE", "BAO CAO KHAO SAT"):
            return "Báo cáo thẩm tra", "Thẩm tra/Thẩm định"
        return doc_type, (doc_group or "Thẩm tra/Thẩm định")

    # Administrative correspondence / decisions / contracts about a technical dossier stay administrative
    if type_up in (
        "QUYET DINH",
        "CONG VAN",
        "TO TRINH",
        "THONG BAO",
        "BIEN BAN",
        "BIEN BAN LAM VIEC",
        "BIEN BAN NGHIEM THU",
        "HOP DONG",
        "PHU LUC HOP DONG",
    ):
        return doc_type, doc_group

    has_real_survey = any(
        kw in sum_up
        for kw in (
            "KHAO SAT DIA CHAT",
            "KHAO SAT DIA HINH",
            "KHAO SAT THUY VAN",
            "BAO CAO KHAO SAT",
            "KHOAN DIA CHAT",
            "NHIEM VU KHAO SAT",
        )
    )
    if has_real_survey:
        return doc_type, doc_group

    new_type = doc_type
    new_group = doc_group

    if "BAO CAO NGHIEN CUU TIEN KHA THI" in combined or "BCNCTKT" in combined:
        if type_up in ("", "BAO CAO", "BAO CAO KHAO SAT", "HO SO THIET KE", "THUYET MINH", "BAN TINH"):
            new_type = "Báo cáo nghiên cứu tiền khả thi"
        if grp_up in ("", "KHAO SAT", "KHAC", "BAO CAO"):
            new_group = "Thiết kế"
    elif "BAO CAO NGHIEN CUU KHA THI" in combined or "BCNCKT" in combined:
        if type_up in ("", "BAO CAO", "BAO CAO KHAO SAT", "HO SO THIET KE", "THUYET MINH", "BAN TINH"):
            new_type = "Báo cáo nghiên cứu khả thi"
        if grp_up in ("", "KHAO SAT", "KHAC", "BAO CAO"):
            new_group = "Thiết kế"
    elif "BAO CAO KINH TE - KY THUAT" in combined or "BAO CAO KINH TE KY THUAT" in combined or "BCKTKT" in combined:
        if type_up in ("", "BAO CAO", "BAO CAO KHAO SAT", "HO SO THIET KE", "THUYET MINH"):
            new_type = "Báo cáo kinh tế - kỹ thuật"
        if grp_up in ("", "KHAO SAT", "KHAC", "BAO CAO"):
            new_group = "Thiết kế"
    elif "THIET KE BAN VE THI CONG" in sum_up or "TKBVTC" in sum_up:
        if type_up in ("", "HS", "HO SO", "HO SO THIET KE", "BAO CAO KHAO SAT", "BAN VE"):
            new_type = "Thiết kế bản vẽ thi công"
        if grp_up in ("", "KHAO SAT", "KHAC"):
            new_group = "Thiết kế"
    elif "THIET KE KY THUAT" in sum_up or "HSTKKT" in sum_up or "TKKT" in sum_up:
        if type_up in ("", "HS", "HO SO", "HO SO THIET KE", "BAO CAO KHAO SAT", "BAN VE"):
            new_type = "Thiết kế kỹ thuật"
        if grp_up in ("", "KHAO SAT", "KHAC"):
            new_group = "Thiết kế"
    elif "THIET KE CO SO" in sum_up or "TKCS" in sum_up:
        if type_up in ("", "HS", "HO SO", "HO SO THIET KE", "BAO CAO KHAO SAT", "BAN VE"):
            new_type = "Thiết kế cơ sở"
        if grp_up in ("", "KHAO SAT", "KHAC"):
            new_group = "Thiết kế"
    elif any(
        kw in sum_up
        for kw in ("BAN TINH KET CAU", "BANG TINH KET CAU", "THUYET MINH TINH TOAN", "BAN TINH ", "BANG TINH ")
    ):
        if type_up in ("", "BAO CAO KHAO SAT"):
            new_type = "Bản tính"
        if grp_up in ("", "KHAO SAT", "KHAC"):
            new_group = "Thiết kế"
    elif "THUYET MINH THIET KE" in sum_up:
        if type_up in ("", "BAO CAO KHAO SAT"):
            new_type = "Hồ sơ thiết kế"
        if grp_up in ("", "KHAO SAT", "KHAC"):
            new_group = "Thiết kế"

    return new_type, new_group


def _clean_opt_str(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = normalize_inline_whitespace(str(value))
    return cleaned or None


def build_extraction_result_from_ai_payload(
    payload: dict[str, Any],
    *,
    file_path: Path,
    page_count: int,
    scorer: ConfidenceScorer | None = None,
    projects: list[Project] | None = None,
    aliases_by_project: dict[int, list[ProjectAlias]] | None = None,
    folder_context: WatchedFolder | None = None,
    locked_project_id: int | None = None,
    locked_fields: set[str] | frozenset[str] | None = None,
    allow_non_admin_metadata: bool = False,
) -> ExtractionResult:
    """Convert Gemini JSON payload into validated domain ExtractionResult + FieldTraces."""
    scorer = scorer or ConfidenceScorer()
    if payload.get("is_administrative_document") is False:
        has_useful_non_admin = allow_non_admin_metadata and any(
            bool(_clean_opt_str(payload.get(k)))
            for k in ("summary", "doc_number", "issuer_name", "issue_date")
        )
        if not has_useful_non_admin:
            return ExtractionResult(
                doc_type="Phi văn bản",
                overall_confidence=0.0,
                review_status=ReviewStatus.SKIPPED_NON_TEXT,
                warning_codes=[WarningCode.NON_ADMINISTRATIVE_PDF.value],
            )

    raw_doc_num = _clean_opt_str(payload.get("doc_number"))
    if raw_doc_num and is_standard_code(raw_doc_num):
        doc_num_disp = extract_standard_code(raw_doc_num) or compact_doc_number_separators(raw_doc_num)
    else:
        doc_num_disp = compact_doc_number_separators(raw_doc_num) if raw_doc_num else None
    doc_num_norm = normalize_doc_number(doc_num_disp) if doc_num_disp else None

    raw_date = clean_issue_date_raw(
        _clean_opt_str(payload.get("issue_date_raw"))
        or _clean_opt_str(payload.get("issue_date"))
    )
    iso_date = _clean_opt_str(payload.get("issue_date"))
    if iso_date:
        try:
            date.fromisoformat(iso_date)
        except ValueError:
            iso_date = None

    doc_type = _clean_opt_str(payload.get("doc_type"))
    issuer_name = normalize_issuer_name(_clean_opt_str(payload.get("issuer_name")))
    signer_name = _clean_opt_str(payload.get("signer_name"))
    signer_title = _clean_opt_str(payload.get("signer_title"))
    raw_summary = _clean_opt_str(payload.get("summary"))
    summary = (
        (clean_summary_ocr_artifacts(raw_summary, allow_lowercase_start=True) or None)
        if raw_summary
        else None
    )
    recipients_to = _clean_opt_str(payload.get("recipients_to"))
    ai_doc_group = _clean_opt_str(payload.get("document_group"))
    raw_doc_lang = _clean_opt_str(payload.get("document_language"))
    if not doc_num_disp:
        fname_std = extract_standard_code(file_path.stem[:64])
        if fname_std and to_matching_upper(doc_type or "") not in (
            "QUYET DINH", "CONG VAN", "TO TRINH", "THONG BAO", "HOP DONG", "PHU LUC HOP DONG", "BIEN BAN",
        ):
            doc_num_disp = fname_std
            doc_num_norm = normalize_doc_number(fname_std)
    doc_lang = normalize_document_language(raw_doc_lang) or detect_document_language(
        summary=summary,
        issuer_name=issuer_name,
        source_path=file_path,
        std_code=doc_num_disp if (doc_num_disp and is_standard_code(doc_num_disp)) else None,
    )
    doc_type, ai_doc_group = _reconcile_technical_dossier_fields(
        doc_type, ai_doc_group, summary, doc_number=doc_num_disp
    )
    is_tech_dossier = is_technical_dossier_doc_type(doc_type)

    last_page = max(1, int(page_count or 1))

    def _make_trace(
        fname: str,
        val: str | None,
        norm: str | None,
        raw_val: str | None,
        src_page: int,
        *,
        required: bool = True,
    ) -> FieldTrace:
        has_val = bool(val)
        bd = scorer.build_breakdown(
            text_source=TextSource.AI_VISION,
            ocr_confidence=0.96 if has_val else 0.0,
            structure_confidence=0.95 if has_val else 0.0,
            rule_confidence=0.95 if has_val else 0.0,
            dictionary_fuzzy_confidence=0.94 if has_val else 0.0,
        )
        return FieldTrace(
            field_name=fname,
            raw_extracted_value=raw_val if has_val else None,
            normalized_value=norm if has_val else None,
            current_value=val,
            source_page=src_page,
            confidence_score=bd.combined_confidence,
            confidence_breakdown=bd,
            extraction_method=ExtractionMethod.AI_VISION,
            extraction_rule="gemini_vision_structured_json",
            text_source=TextSource.AI_VISION,
            review_status=(
                ReviewStatus.AUTO_VERIFIED
                if has_val
                else (ReviewStatus.REVIEW_REQUIRED if required else ReviewStatus.NEEDS_REVIEW)
            ),
        )

    synthetic_text = "\n".join(
        part
        for part in (issuer_name, doc_num_disp, summary, recipients_to, signer_name)
        if part
    )
    proj_outcome = match_project(
        file_path=file_path,
        summary_text=summary,
        full_text=synthetic_text,
        projects=projects or [],
        aliases_by_project=aliases_by_project or {},
        folder_context=folder_context,
        locked_project_id=locked_project_id,
        text_source=TextSource.AI_VISION,
        ocr_confidence=0.96,
        scorer=scorer,
    )
    if ai_doc_group:
        grp_trace = _make_trace("document_group", ai_doc_group, ai_doc_group, ai_doc_group, 1)
        doc_group = ai_doc_group
    else:
        grp_trace = classify_dossier_group(
            summary_text=summary,
            doc_type=doc_type,
            file_path=file_path,
            full_text=synthetic_text,
            text_source=TextSource.AI_VISION,
            ocr_confidence=0.96,
            scorer=scorer,
        )
        doc_group = grp_trace.current_value

    traces: dict[str, FieldTrace] = {
        "doc_number": _make_trace(
            "doc_number", doc_num_disp, doc_num_norm, raw_doc_num, 1, required=not is_tech_dossier
        ),
        "issue_date": _make_trace(
            "issue_date", iso_date, iso_date, raw_date, 1, required=not is_tech_dossier
        ),
        "doc_type": _make_trace("doc_type", doc_type, doc_type, doc_type, 1),
        "issuer_name": _make_trace("issuer_name", issuer_name, issuer_name, issuer_name, 1),
        "signer_name": _make_trace("signer_name", signer_name, signer_name, signer_name, last_page, required=False),
        "summary": _make_trace("summary", summary, summary, summary, 1),
        "recipients_to": _make_trace("recipients_to", recipients_to, recipients_to, recipients_to, 1, required=False),
        "project": proj_outcome.trace,
        "document_group": grp_trace,
    }
    if signer_title:
        traces["signer_title"] = _make_trace(
            "signer_title", signer_title, signer_title, signer_title, last_page
        )

    warnings: list[str] = []
    if proj_outcome.has_conflict:
        warnings.append(WarningCode.PROJECT_CONFLICT.value)

    keywords = [k for k in (doc_type, doc_group, proj_outcome.project_name) if k]
    result = ExtractionResult(
        doc_number=doc_num_disp,
        doc_number_normalized=doc_num_norm,
        issue_date=iso_date,
        issue_date_raw=raw_date,
        doc_type=doc_type,
        issuer_name=issuer_name,
        signer_name=signer_name,
        signer_title=signer_title,
        summary=summary,
        recipients_to=recipients_to,
        project_id=proj_outcome.project_id,
        project_name=proj_outcome.project_name,
        project_match_source=proj_outcome.match_source,
        document_group=doc_group,
        document_language=doc_lang,
        keywords=keywords,
        field_traces=traces,
        warning_codes=warnings,
        candidate_projects=proj_outcome.candidate_projects,
    )
    result, _ = apply_filename_cross_check(
        result,
        file_path.name,
        locked_fields=locked_fields,
        scorer=scorer,
    )
    return DocumentCrossValidator(scorer).validate(result)
