"""Universal Multi-Provider AI Hub: Gemini primary + OpenAI-Compatible Fallback Pool & Clipboard Bulk Key Import."""

from __future__ import annotations

import base64
import json
import random
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from pdf_doc_manager.application.notification_service import (
    NotificationService,
    get_default_notification_service,
)
from pdf_doc_manager.config import (
    AiConfig,
    AiProviderEntry,
    AppConfig,
    _is_local_provider_url,
    parse_api_keys,
)
from pdf_doc_manager.constants import (
    AI_STUDIO_APIKEY_URL,
    AUTO_MODEL_ROUTING_MODE,
    DEFAULT_GEMINI_MODEL,
    GEMMA_FREE_VISION_MODEL,
    GROQ_APIKEY_URL,
    MANUAL_MODEL_ROUTING_MODE,
    OPENAI_COMPATIBLE_PRESETS,
    OPENROUTER_APIKEY_URL,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _ADMIN_VISION_PROMPT,
    sanitize_filename_hint_for_ai,
    _KEEPALIVE_POOL,
    API_TEST_TIMEOUT_SECONDS,
    ApiKeyRotator,
    GeminiApiError,
    GeminiConnectionStatus,
    GeminiRateLimitError,
    GeminiUnavailableError,
    GeminiVisionClient,
    HttpGetFn,
    HttpPostFn,
)
from pdf_doc_manager.infrastructure.ai.model_router import TaskType
from pdf_doc_manager.infrastructure.ai.proxy_vision_client import (
    ProxyHttpFn,
    ProxyQuotaError,
    ProxyUnavailableError,
    ProxyVisionClient,
)
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    _key_fingerprint,
    get_quota_tracker,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    render_vision_canary_png,
)
from pdf_doc_manager.infrastructure.ai.weighted_scheduler import (
    CAPABILITY_TEXT_ONLY,
    CAPABILITY_VISION,
    AllSlotsCoolingDown,
    AttemptBudget,
    CapabilityMismatch,
    EndpointSlot,
    NonVisionModelServed,
    OperationCancelled,
    PermanentAiError,
    PoisonDocumentError,
    WeightedProviderScheduler,
    classify_429,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import (
    register_runtime_secrets,
    scrub_secret_text,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("infrastructure.ai.multi_provider")

_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
_OPENROUTER_CACHE_TTL_S = 12 * 3600.0
_DEFAULT_OPENROUTER_FREE_VISION_FALLBACK: frozenset[str] = frozenset(
    {
        "google/gemma-4-31b-it:free",
        "google/gemma-4-26b-a4b-it:free",
        "nvidia/nemotron-3.5-super-vl:free",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "particle-ai/particle-1:free",
        "qwen/qwen2.5-vl-72b-instruct:free",
        "google/gemma-3-27b-it:free",
        "mistralai/mistral-small-3.1-24b-instruct:free",
    }
)
_OPENROUTER_CACHE_LOCK = threading.Lock()
_OPENROUTER_VISION_CACHE: tuple[float, frozenset[str]] | None = None


def set_openrouter_vision_catalog_cache(model_ids: frozenset[str] | set[str] | list[str]) -> None:
    """Populate/override cached OpenRouter free Vision model IDs (12h TTL)."""
    global _OPENROUTER_VISION_CACHE
    with _OPENROUTER_CACHE_LOCK:
        _OPENROUTER_VISION_CACHE = (time.monotonic(), frozenset(str(m).strip() for m in model_ids if str(m).strip()))


def fetch_openrouter_free_vision_ids(
    *,
    force_refresh: bool = False,
    timeout_seconds: int = 8,
    http_get: HttpGetFn | None = None,
) -> frozenset[str]:
    """Return active `$0` Vision model IDs from OpenRouter `/api/v1/models`, cached for 12 hours."""
    global _OPENROUTER_VISION_CACHE
    now = time.monotonic()
    with _OPENROUTER_CACHE_LOCK:
        if (
            not force_refresh
            and _OPENROUTER_VISION_CACHE is not None
            and (now - _OPENROUTER_VISION_CACHE[0]) < _OPENROUTER_CACHE_TTL_S
        ):
            return _OPENROUTER_VISION_CACHE[1]

    try:
        if http_get is not None:
            status, raw = http_get(_OPENROUTER_MODELS_URL, {"Accept": "application/json"}, timeout_seconds)
        else:
            req = urllib.request.Request(
                _OPENROUTER_MODELS_URL,
                headers={"Accept": "application/json", "User-Agent": "PDF-Document-Manager/1.4.4"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read().decode("utf-8", errors="replace")
        if status == 200:
            data = json.loads(raw)
            rows = data.get("data") if isinstance(data, dict) else None
            if isinstance(rows, list):
                found: set[str] = set()
                for item in rows:
                    if not isinstance(item, dict):
                        continue
                    mid = str(item.get("id") or "").strip()
                    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
                    mods = [str(m).lower() for m in (arch.get("input_modalities") or ())]
                    pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
                    try:
                        p_prompt = float(pricing.get("prompt", 1) or 0)
                        p_comp = float(pricing.get("completion", 1) or 0)
                        p_img = float(pricing.get("image", 0) or 0)
                    except (TypeError, ValueError):
                        continue
                    if mid and "image" in mods and p_prompt == 0.0 and p_comp == 0.0 and p_img == 0.0:
                        found.add(mid)
                if found:
                    frozen = frozenset(found)
                    with _OPENROUTER_CACHE_LOCK:
                        _OPENROUTER_VISION_CACHE = (time.monotonic(), frozen)
                    return frozen
    except Exception:
        pass

    with _OPENROUTER_CACHE_LOCK:
        if _OPENROUTER_VISION_CACHE is not None:
            return _OPENROUTER_VISION_CACHE[1]
    return _DEFAULT_OPENROUTER_FREE_VISION_FALLBACK


def assert_openrouter_vision_model(
    resp_json: dict[str, Any],
    vision_ids: frozenset[str] | None,
) -> None:
    """Reject responses routed by `openrouter/free` to a non-vision model (A7/T12)."""
    served = str(resp_json.get("model") or "").strip()
    if not served or served == "openrouter/free":
        return
    catalog = vision_ids if vision_ids else _DEFAULT_OPENROUTER_FREE_VISION_FALLBACK
    if served not in catalog:
        raise NonVisionModelServed(
            f"OpenRouter định tuyến sang model '{served}' không nằm trong danh sách Vision :free."
        )

# Regex patterns for multi-provider clipboard bulk key extraction
# Order matters: check `sk-or-` before generic tokens so OpenRouter keys are matched accurately.
_MULTI_KEY_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])"
    r"(?:"
    r"(?P<gemini_aq>AQ\.[A-Za-z0-9_\-\.]{20,160})"
    r"|(?P<gemini_aiza>AIzaSy[A-Za-z0-9_\-]{20,60})"
    r"|(?P<groq>gsk_[A-Za-z0-9_\-]{20,120})"
    r"|(?P<openrouter>sk-or-(?:v1-)?[A-Za-z0-9_\-]{20,160})"
    r")"
    r"(?![A-Za-z0-9_\-])"
)

API_KEY_PATTERN = _MULTI_KEY_TOKEN_RE

PROVIDER_KEY_PORTAL_URLS: dict[str, str] = {
    "gemini": AI_STUDIO_APIKEY_URL,
    "groq": GROQ_APIKEY_URL,
    "openrouter": OPENROUTER_APIKEY_URL,
}


@dataclass(slots=True)
class ProviderConnectionStatus:
    """Result summary returned by per-provider 'Kiểm tra kết nối API'."""

    provider_id: str
    provider_name: str
    ok: bool
    message: str
    model: str
    base_url: str = ""
    keys_tested: int = 0
    working_key_index: int | None = None


@dataclass(slots=True)
class BulkKeyImportResult:
    """Structured result returned by Clipboard Bulk Key Import & live validation."""

    parsed_by_provider: dict[str, list[str]] = field(default_factory=dict)
    added_by_provider: dict[str, list[str]] = field(default_factory=dict)
    duplicate_keys: list[str] = field(default_factory=list)
    invalid_keys: list[tuple[str, str, str]] = field(default_factory=list)  # (provider_id, masked_key, reason)
    tested_count: int = 0
    saved: bool = False

    @property
    def total_parsed(self) -> int:
        return sum(len(v) for v in self.parsed_by_provider.values())

    @property
    def total_added(self) -> int:
        return sum(len(v) for v in self.added_by_provider.values())

    def format_summary_vi(self) -> str:
        if self.total_parsed == 0:
            return (
                "Không tìm thấy API Key hợp lệ nào trong Clipboard "
                "(hỗ trợ AQ...., AIzaSy..., gsk_..., sk-or-...)."
            )
        parts: list[str] = []
        for pid, keys in self.added_by_provider.items():
            if keys:
                label = {
                    "gemini": "Gemini",
                    "groq": "Groq",
                    "openrouter": "OpenRouter",
                }.get(pid, pid)
                parts.append(f"{label}: +{len(keys)}")
        added_txt = ", ".join(parts) if parts else "0 key mới"
        extra: list[str] = []
        if self.duplicate_keys:
            extra.append(f"bỏ qua {len(self.duplicate_keys)} trùng")
        if self.invalid_keys:
            extra.append(f"{len(self.invalid_keys)} lỗi kết nối")
        tail = f" ({'; '.join(extra)})" if extra else ""
        return f"Đã nhập & lưu {self.total_added} key hoạt động [{added_txt}]{tail}."


def mask_api_key(key: str) -> str:
    cleaned = (key or "").strip()
    if len(cleaned) <= 12:
        return cleaned[:4] + "..."
    return f"{cleaned[:8]}...{cleaned[-4:]}"


def make_provider_from_preset(
    preset_id: str,
    *,
    api_keys: list[str] | None = None,
    priority: int | None = None,
    base_url: str | None = None,
    model: str | None = None,
    name: str | None = None,
    enabled: bool = True,
) -> AiProviderEntry:
    """Create a configured `AiProviderEntry` from one of the 1-click built-in presets."""
    pid = (preset_id or "custom").strip().lower()
    raw = OPENAI_COMPATIBLE_PRESETS.get(pid) or OPENAI_COMPATIBLE_PRESETS["custom"]
    return AiProviderEntry(
        id=pid,
        name=name or str(raw["name"]),
        provider_type=str(raw.get("provider_type", "openai_compatible")),
        enabled=bool(enabled),
        priority=int(priority if priority is not None else raw.get("priority", 10)),
        base_url=str(base_url if base_url is not None else raw["base_url"]),
        model=str(model if model is not None else raw["model"]),
        api_keys=parse_api_keys(api_keys or []),
        supports_vision=bool(raw.get("supports_vision", True)),
        requires_api_key=bool(raw.get("requires_api_key", True)),
    )


def extract_multi_provider_keys(text: str | None) -> dict[str, list[str]]:
    """Parse pasted clipboard text into deduplicated keys grouped by provider (`gemini`, `groq`, `openrouter`)."""
    grouped: dict[str, list[str]] = {"gemini": [], "groq": [], "openrouter": []}
    if not text:
        return grouped
    seen: set[str] = set()
    for match in _MULTI_KEY_TOKEN_RE.finditer(text):
        token = match.group(0).strip().rstrip(".,;:")
        if not token or token in seen:
            continue
        seen.add(token)
        if match.group("gemini_aq") or match.group("gemini_aiza"):
            grouped["gemini"].append(token)
        elif match.group("groq"):
            grouped["groq"].append(token)
        elif match.group("openrouter"):
            grouped["openrouter"].append(token)
    return grouped


def extract_api_keys_from_text(text: str | None) -> list[str]:
    """Extract all unique recognized API keys (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`) preserving order."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _MULTI_KEY_TOKEN_RE.finditer(text):
        token = match.group(0).strip().rstrip(".,;:")
        if token and token not in seen:
            seen.add(token)
            found.append(token)
    return found


def _strip_json_code_fences(raw_text: str) -> str:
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


def _default_openai_http_post_with_headers(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: int,
) -> tuple[int, dict[str, str], str]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        if url.lower().startswith("https://"):
            return _KEEPALIVE_POOL.post_json_with_headers(url, headers, body, timeout_seconds)
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return (
                int(getattr(resp, "status", 200)),
                resp_hdrs,
                resp.read().decode("utf-8", errors="replace"),
            )
    except urllib.error.HTTPError as err:
        resp_hdrs = {k.lower(): v for k, v in (err.headers.items() if err.headers else ())}
        try:
            raw_err = err.read().decode("utf-8", errors="replace")
        except Exception:
            raw_err = str(err)
        return int(err.code), resp_hdrs, raw_err
    except GeminiUnavailableError:
        raise
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise GeminiUnavailableError(
            f"Không thể kết nối tới AI Provider ({url}): {scrub_secret_text(str(exc))[:180]}"
        ) from exc


def _default_openai_http_post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: int,
) -> tuple[int, str]:
    status, _hdrs, text = _default_openai_http_post_with_headers(
        url, headers, payload, timeout_seconds
    )
    return status, text


class OpenAICompatibleClient:
    """Pure-Python client for any OpenAI-Compatible `/chat/completions` provider (Groq, OpenRouter, Mistral, DeepSeek, Qwen, Ollama, Custom)."""

    def __init__(
        self,
        entry: AiProviderEntry,
        *,
        http_post: HttpPostFn | None = None,
        http_get: HttpGetFn | None = None,
        timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    ) -> None:
        self.entry = entry
        self.rotator = ApiKeyRotator(entry.api_keys)
        self._http_post = http_post or _default_openai_http_post
        self._http_get = http_get
        self._timeout_seconds = max(5, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS))
        self.last_used_model: str | None = entry.model or None
        self.last_response_headers: dict[str, str] = {}
        self.capability_verified: bool | None = None

    def is_configured(self) -> bool:
        return self.entry.is_ready()

    def _chat_completions_url(self) -> str:
        base = self.entry.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _build_headers(self, api_key: str) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "PDF-Document-Manager/1.3.1",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if "openrouter.ai" in self.entry.base_url.lower():
            headers["HTTP-Referer"] = "https://github.com/cuongqd85/PDF_Document_Manager"
            headers["X-Title"] = "PDF Document Manager"
        return headers

    @staticmethod
    def _extract_choice_text(resp_json: dict[str, Any]) -> str:
        choices = resp_json.get("choices")
        if not isinstance(choices, list) or not choices:
            raise GeminiApiError("OpenAI-Compatible API không trả về choices hợp lệ.")
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            parts = [
                str(p.get("text"))
                for p in content
                if isinstance(p, dict) and p.get("text") is not None
            ]
            joined = "".join(parts).strip()
        else:
            joined = str(content or "").strip()
        if not joined:
            raise GeminiApiError("OpenAI-Compatible API trả về nội dung rỗng.")
        return joined

    def _call_chat_completions(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        timeout_override: int | None = None,
        cancellation_token: Any | None = None,
        explicit_candidates: list[tuple[int, str]] | None = None,
        model_override: str | None = None,
        expect_vision: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        target_model = (model_override or self.entry.model or "").strip()
        if not self.entry.base_url or not target_model:
            raise GeminiApiError(
                f"Provider '{self.entry.name}' thiếu Base URL hoặc Model."
            )
        if explicit_candidates is not None:
            candidates = list(explicit_candidates)
        else:
            candidates = self.rotator.acquire_ordered_candidates()
        if not candidates:
            if not self.entry.requires_api_key:
                candidates = [(1, "")]
            else:
                raise GeminiApiError(
                    f"Provider '{self.entry.name}' chưa có API Key."
                )

        eff_timeout = (
            max(1, int(timeout_override))
            if timeout_override is not None
            else self._timeout_seconds
        )
        url = self._chat_completions_url()
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": float(temperature),
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)

        last_error: Exception | None = None
        for idx_1based, api_key in candidates:
            if cancellation_token is not None and (
                getattr(cancellation_token, "should_stop", lambda: False)()
                or cancellation_token.is_cancelled()
            ):
                raise OperationCancelled("Đã hủy/tạm dừng tác vụ gọi AI Provider.")

            headers = self._build_headers(api_key)
            resp_headers: dict[str, str] = {}
            try:
                if self._http_post is _default_openai_http_post:
                    status_code, resp_headers, raw_body = _default_openai_http_post_with_headers(
                        url, headers, payload, eff_timeout
                    )
                else:
                    status_code, raw_body = self._http_post(
                        url, headers, payload, eff_timeout
                    )
            except GeminiApiError as exc:
                last_error = exc
                raise
            self.last_response_headers = resp_headers

            if status_code == 200:
                try:
                    parsed = json.loads(raw_body)
                except json.JSONDecodeError as exc:
                    raise GeminiApiError(
                        f"{self.entry.name} trả về JSON không hợp lệ: {exc}"
                    ) from exc
                if not isinstance(parsed, dict):
                    raise GeminiApiError(
                        f"{self.entry.name} trả về phản hồi không đúng định dạng."
                    )
                if expect_vision and target_model == "openrouter/free":
                    catalog = fetch_openrouter_free_vision_ids(http_get=self._http_get)
                    assert_openrouter_vision_model(parsed, catalog)
                served_model = str(parsed.get("model") or target_model).strip()
                self.last_used_model = served_model or target_model
                get_quota_tracker().record_success(self.entry.id, self.entry.name, api_key)
                return idx_1based, parsed

            if status_code == 429:
                if api_key:
                    self.rotator.mark_rate_limited(api_key)
                get_quota_tracker().record_rate_limit(
                    self.entry.id, self.entry.name, api_key, f"HTTP 429 ({target_model})"
                )
                last_error = GeminiRateLimitError(
                    f"{self.entry.name} (Key #{idx_1based}) gặp giới hạn tốc độ (HTTP 429)."
                )
                continue
            if status_code == 402:
                err_msg = f"{self.entry.name} trả HTTP 402 (Model '{target_model}' yêu cầu nạp Credit — hãy đổi sang 'openrouter/free')."
                get_quota_tracker().record_error(
                    self.entry.id, self.entry.name, api_key, err_msg
                )
                last_error = GeminiApiError(err_msg)
                break
            if status_code in (401, 403):
                get_quota_tracker().record_error(
                    self.entry.id, self.entry.name, api_key, f"HTTP {status_code}"
                )
                last_error = GeminiApiError(
                    f"{self.entry.name} (Key #{idx_1based}) bị từ chối quyền truy cập (HTTP {status_code})."
                )
                continue
            if status_code in (400, 413, 415, 422):
                last_error = PermanentAiError(
                    f"{self.entry.name} từ chối payload (HTTP {status_code}): {scrub_secret_text(raw_body)[:220]}"
                )
                break
            if status_code >= 500:
                last_error = GeminiUnavailableError(
                    f"{self.entry.name} tạm thời gián đoạn (HTTP {status_code})."
                )
                continue
            last_error = GeminiApiError(
                f"{self.entry.name} trả lỗi HTTP {status_code}: {scrub_secret_text(raw_body)[:220]}"
            )
            break

        assert last_error is not None
        raise last_error

    def verify_vision_canary(
        self,
        *,
        timeout_seconds: int = 15,
        code_override: str | None = None,
    ) -> bool:
        """Verify true multimodal vision capability using an image-only Canary challenge (A7)."""
        if not self.entry.supports_vision:
            self.capability_verified = False
            return False
        code = code_override or "".join(random.choices("ACDEFHJKMNPRTUVWXY34679", k=5))
        png_bytes = render_vision_canary_png(code)
        b64_png = base64.b64encode(png_bytes).decode("ascii")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Chỉ trả về đúng chuỗi ký tự nhìn thấy trong ảnh, không giải thích."},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_png}"},
                    },
                ],
            }
        ]
        try:
            _, resp_json = self._call_chat_completions(
                messages,
                temperature=0.0,
                max_tokens=20,
                timeout_override=max(5, int(timeout_seconds)),
                expect_vision=True,
            )
            reply = self._extract_choice_text(resp_json)
            cleaned = re.sub(r"[^A-Z0-9]", "", reply.upper())
            ok = code.upper() in cleaned
            self.capability_verified = ok
            return ok
        except NonVisionModelServed:
            self.capability_verified = False
            return False
        except GeminiApiError:
            raise

    def test_connection(
        self,
        *,
        timeout_seconds: int = 15,
    ) -> ProviderConnectionStatus:
        """Ping the OpenAI-Compatible provider using a tiny JSON request."""
        total_keys = self.rotator.count()
        if self.entry.requires_api_key and total_keys == 0:
            return ProviderConnectionStatus(
                provider_id=self.entry.id,
                provider_name=self.entry.name,
                ok=False,
                message=f"Chưa nhập API Key cho {self.entry.name}.",
                model=self.entry.model,
                base_url=self.entry.base_url,
                keys_tested=0,
            )
        messages = [
            {"role": "user", "content": 'Trả về duy nhất JSON: {"ok": true}'}
        ]
        try:
            key_idx, _ = self._call_chat_completions(
                messages,
                temperature=0.0,
                max_tokens=24,
                timeout_override=max(3, int(timeout_seconds)),
            )
            key_info = (
                f" (Key #{key_idx}/{total_keys})"
                if total_keys > 0
                else " (Local / Không cần Key)"
            )
            return ProviderConnectionStatus(
                provider_id=self.entry.id,
                provider_name=self.entry.name,
                ok=True,
                message=f"Kết nối thành công tới {self.entry.name} [{self.entry.model}]{key_info}.",
                model=self.entry.model,
                base_url=self.entry.base_url,
                keys_tested=max(1, total_keys),
                working_key_index=key_idx,
            )
        except GeminiApiError as exc:
            return ProviderConnectionStatus(
                provider_id=self.entry.id,
                provider_name=self.entry.name,
                ok=False,
                message=str(exc),
                model=self.entry.model,
                base_url=self.entry.base_url,
                keys_tested=max(1, total_keys),
            )

    def extract_metadata_from_image(
        self,
        image_jpeg_bytes: bytes,
        *,
        file_name: str = "",
        page_count: int = 1,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        cancellation_token: Any | None = None,
        explicit_api_key: str | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        del task_type
        if not self.entry.supports_vision or self.capability_verified is False:
            raise CapabilityMismatch(
                f"Provider '{self.entry.name}' ({self.entry.model}) không hỗ trợ đầu vào ảnh (Vision)."
            )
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
            f"Tên file gốc: {safe_hint_name} ({page_count} trang){hint_txt}.\n"
            "Chỉ trả về DUY NHẤT 1 JSON object hợp lệ (không thêm giải thích ngoài JSON)."
        )
        b64_img = base64.b64encode(image_jpeg_bytes).decode("ascii")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                    },
                ],
            }
        ]
        _, resp_json = self._call_chat_completions(
            messages,
            temperature=0.0,
            cancellation_token=cancellation_token,
            explicit_candidates=[(1, explicit_api_key)] if explicit_api_key is not None else None,
            model_override=model_override,
            expect_vision=True,
        )
        raw_text = _strip_json_code_fences(self._extract_choice_text(resp_json))
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiApiError(
                f"Không parse được JSON metadata từ {self.entry.name}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise GeminiApiError(
                f"Payload metadata từ {self.entry.name} không phải JSON object."
            )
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
        del response_schema, task_type
        if image_jpeg_bytes and (not self.entry.supports_vision or self.capability_verified is False):
            raise CapabilityMismatch(
                f"Provider '{self.entry.name}' ({self.entry.model}) không hỗ trợ đầu vào ảnh (Vision)."
            )
        strict_prompt = (
            f"{prompt}\n\n"
            "QUAN TRỌNG: Chỉ trả về DUY NHẤT 1 JSON object hợp lệ đúng các khóa yêu cầu, "
            "không giải thích thêm."
        )
        if image_jpeg_bytes and self.entry.supports_vision:
            b64_img = base64.b64encode(image_jpeg_bytes).decode("ascii")
            content: Any = [
                {"type": "text", "text": strict_prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                },
            ]
        else:
            content = strict_prompt

        messages = [{"role": "user", "content": content}]
        _, resp_json = self._call_chat_completions(
            messages,
            temperature=temperature,
            cancellation_token=cancellation_token,
            expect_vision=bool(image_jpeg_bytes),
        )
        raw_text = _strip_json_code_fences(self._extract_choice_text(resp_json))
        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise GeminiApiError(
                f"Không parse được JSON phản hồi từ {self.entry.name}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise GeminiApiError(
                f"Phản hồi JSON từ {self.entry.name} không phải JSON object."
            )
        return data


class MultiProviderAiClient:
    """Universal Multi-Provider AI Hub coordinating Weighted Striping Vision Mesh, BYOK & Zero-Key Proxy."""

    def __init__(
        self,
        config: AiConfig,
        *,
        http_post: HttpPostFn | None = None,
        http_get: HttpGetFn | None = None,
        openai_http_post: HttpPostFn | None = None,
        proxy_http_call: ProxyHttpFn | None = None,
        proxy_client: ProxyVisionClient | None = None,
        max_429_retries: int = 2,
        sleep_fn: Callable[[float], None] | None = None,
        notification_service: NotificationService | None = None,
        genai_module: Any | None = None,
        scheduler: WeightedProviderScheduler | None = None,
    ) -> None:
        self.config = config
        self.notification_service = (
            notification_service
            if notification_service is not None
            else get_default_notification_service()
        )
        self.gemini_client = GeminiVisionClient(
            config,
            http_post=http_post,
            http_get=http_get,
            max_429_retries=max_429_retries,
            sleep_fn=sleep_fn,
            notification_service=self.notification_service,
            genai_module=genai_module,
        )
        ext_post = openai_http_post or http_post
        self._external_clients: list[tuple[AiProviderEntry, OpenAICompatibleClient]] = []
        strict_local = bool(getattr(config, "strict_local_only", False))
        for entry in config.get_provider_entries():
            if not entry.enabled:
                continue
            if strict_local and not _is_local_provider_url(entry.base_url):
                continue
            self._external_clients.append(
                (
                    entry,
                    OpenAICompatibleClient(
                        entry,
                        http_post=ext_post,
                        http_get=http_get,
                        timeout_seconds=config.timeout_seconds,
                    ),
                )
            )
        self.proxy_client: ProxyVisionClient | None = proxy_client
        if (
            self.proxy_client is None
            and not strict_local
            and hasattr(config, "has_proxy_ready")
            and config.has_proxy_ready()
        ):
            proxy_url = config.effective_proxy_url()
            if proxy_url:
                self.proxy_client = ProxyVisionClient(
                    proxy_url,
                    client_install_id=config.ensure_client_install_id(),
                    http_call=proxy_http_call,
                )
        self.last_used_provider: str | None = None
        self.last_used_model: str | None = None
        self.last_used_endpoint_type: str = "ai_studio"
        self.failover_events: list[str] = []
        self.scheduler = scheduler or self._build_scheduler()

    def _build_scheduler(self) -> WeightedProviderScheduler:
        slots: list[EndpointSlot] = []
        strict_local = bool(getattr(self.config, "strict_local_only", False))

        # 1. Gemini BYOK per-key slot (internal router already spans FAST_SCAN_GEMINI_MODELS incl. gemma-3-27b-it)
        if not strict_local and self.gemini_client.is_configured():
            configured = (self.config.model or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
            for key in self.gemini_client.rotator.keys:
                fp = _key_fingerprint("gemini", key)
                slots.append(
                    EndpointSlot(
                        provider_id="gemini",
                        provider_name="Google Gemini",
                        key_fingerprint=fp,
                        model_bucket=configured,
                        capability=CAPABILITY_VISION,
                        base_weight=4,
                        max_in_flight=2,
                        client_ref=self.gemini_client,
                        meta={"api_key": key},
                    )
                )

        # 2. External OpenAI-Compatible providers (strictly segregated VISION vs TEXT_ONLY)
        for entry, client in self._external_clients:
            if not client.is_configured():
                continue
            is_local = _is_local_provider_url(entry.base_url)
            if strict_local and not is_local:
                continue
            cap = CAPABILITY_VISION if entry.supports_vision else CAPABILITY_TEXT_ONLY
            keys = list(entry.api_keys) if entry.api_keys else [""]
            if is_local:
                # D7: start local Ollama conservatively at weight 1, adapt upward via EWMA latency
                base_w, max_inf = 1, 1
            elif entry.id.startswith("groq"):
                base_w, max_inf = 4, 2
            elif entry.id.startswith("openrouter") or entry.id.startswith("mistral"):
                base_w, max_inf = 2, 2
            else:
                base_w, max_inf = (2, 2) if cap == CAPABILITY_VISION else (3, 2)

            for key in keys:
                fp = _key_fingerprint(entry.id, key)
                slots.append(
                    EndpointSlot(
                        provider_id=entry.id,
                        provider_name=entry.name,
                        key_fingerprint=fp,
                        model_bucket=entry.model,
                        capability=cap,
                        base_weight=base_w,
                        max_in_flight=max_inf,
                        is_local=is_local,
                        client_ref=client,
                        meta={"api_key": key, "entry": entry},
                    )
                )

        # 3. Zero-Key Community Free Proxy (Standby in VISION_POOL, eligible ONLY when no healthy BYOK/Local per A8)
        if not strict_local and self.proxy_client is not None:
            slots.append(
                EndpointSlot(
                    provider_id="community_proxy",
                    provider_name="Free Proxy Cộng đồng",
                    key_fingerprint="proxy",
                    model_bucket="proxy-auto",
                    capability=CAPABILITY_VISION,
                    base_weight=1,
                    max_in_flight=2,
                    is_proxy=True,
                    client_ref=self.proxy_client,
                )
            )
        return WeightedProviderScheduler(slots)

    @property
    def rotator(self) -> ApiKeyRotator:
        return self.gemini_client.rotator

    @property
    def router(self) -> Any:
        return self.gemini_client.router

    @property
    def models(self) -> Any:
        return self.gemini_client.models

    def _ordered_slots(
        self, *, require_vision: bool = False
    ) -> list[tuple[int, int, str, str, Any]]:
        """Return `(priority, order, provider_id, provider_name, client)` across Gemini & external pool."""
        slots: list[tuple[int, int, str, str, Any]] = []
        order = 0
        strict_local = bool(getattr(self.config, "strict_local_only", False))
        if not strict_local and self.gemini_client.is_configured():
            slots.append(
                (
                    int(getattr(self.config, "gemini_priority", 1) or 1),
                    order,
                    "gemini",
                    "Google Gemini",
                    self.gemini_client,
                )
            )
            order += 1
        for entry, client in self._external_clients:
            if not client.is_configured():
                continue
            if strict_local and not _is_local_provider_url(entry.base_url):
                continue
            if require_vision and not entry.supports_vision:
                continue
            slots.append((entry.priority, order, entry.id, entry.name, client))
            order += 1
        slots.sort(key=lambda item: (item[0], item[1]))
        return slots

    def is_configured(self) -> bool:
        if not self.config.enabled:
            return False
        if self._ordered_slots(require_vision=False):
            return True
        return bool(self.proxy_client is not None and not getattr(self.config, "strict_local_only", False))

    def recommended_workers(self) -> int:
        return self.config.recommended_workers()

    def _execute_vision_slot(
        self,
        slot: EndpointSlot,
        image_jpeg_bytes: bytes,
        *,
        file_name: str,
        page_count: int,
        stage: int,
        task_type: str | TaskType,
        cancellation_token: Any | None,
    ) -> dict[str, Any]:
        client = slot.client_ref
        if slot.is_proxy and isinstance(client, ProxyVisionClient):
            return client.extract_metadata_from_image(
                image_jpeg_bytes,
                file_name=file_name,
                page_count=page_count,
                stage=stage,
                cancellation_token=cancellation_token,
            )
        if slot.provider_id == "gemini" and isinstance(client, GeminiVisionClient):
            api_key = str(slot.meta.get("api_key") or "")
            explicit_mod = slot.meta.get("explicit_model")
            return client.extract_metadata_from_image(
                image_jpeg_bytes,
                file_name=file_name,
                page_count=page_count,
                task_type=task_type,
                cancellation_token=cancellation_token,
                explicit_model=str(explicit_mod) if explicit_mod else None,
                explicit_api_key=api_key or None,
            )
        if isinstance(client, OpenAICompatibleClient):
            api_key = str(slot.meta.get("api_key") or "")
            return client.extract_metadata_from_image(
                image_jpeg_bytes,
                file_name=file_name,
                page_count=page_count,
                task_type=task_type,
                cancellation_token=cancellation_token,
                explicit_api_key=api_key,
                model_override=slot.model_bucket,
            )
        raise CapabilityMismatch(f"Client không hợp lệ cho slot {slot.provider_id}.")

    def extract_metadata_from_image(
        self,
        image_jpeg_bytes: bytes,
        *,
        file_name: str = "",
        page_count: int = 1,
        task_type: str | TaskType = TaskType.FAST_SCAN,
        stage: int = 1,
        doc_id: int | None = None,
        budget: AttemptBudget | None = None,
        cancellation_token: Any | None = None,
    ) -> dict[str, Any]:
        vision_slots = self.scheduler.slots_for(CAPABILITY_VISION)
        if not vision_slots:
            raise GeminiApiError(
                "Chưa cấu hình AI Provider hỗ trợ Vision (Gemini / Groq / OpenRouter / Ollama / Free Proxy)."
            )

        active_budget = budget or AttemptBudget(
            max_attempts=6,
            deadline=time.monotonic() + 90.0,
        )
        last_error: Exception | None = None
        while not active_budget.exhausted():
            try:
                slot = self.scheduler.acquire(
                    CAPABILITY_VISION,
                    active_budget,
                    cancellation_token,
                )
            except AllSlotsCoolingDown:
                if isinstance(last_error, (NonVisionModelServed, CapabilityMismatch)):
                    raise last_error
                raise
            t0 = time.perf_counter()
            try:
                data = self._execute_vision_slot(
                    slot,
                    image_jpeg_bytes,
                    file_name=file_name,
                    page_count=page_count,
                    stage=stage,
                    task_type=task_type,
                    cancellation_token=cancellation_token,
                )
                elapsed = time.perf_counter() - t0
                self.scheduler.record_success(slot, latency_s=elapsed)
                if slot.is_proxy and isinstance(slot.client_ref, ProxyVisionClient):
                    self.last_used_provider = slot.client_ref.last_used_provider or "community_proxy"
                    self.last_used_model = slot.client_ref.last_used_model or "proxy-auto"
                    self.last_used_endpoint_type = "cloudflare_proxy"
                else:
                    self.last_used_provider = slot.provider_id
                    self.last_used_model = getattr(slot.client_ref, "last_used_model", None) or slot.model_bucket
                    self.last_used_endpoint_type = (
                        getattr(slot.client_ref, "last_used_endpoint_type", "ai_studio")
                        if slot.provider_id == "gemini"
                        else f"openai_compatible:{slot.provider_id}"
                    )
                return data
            except (OperationCancelled,):
                raise
            except (CapabilityMismatch, NonVisionModelServed) as exc:
                last_error = exc
                self.scheduler.record_failure(
                    slot, kind="AUTH", cooldown_s=24.0 * 3600.0, doc_id=doc_id
                )
                msg = scrub_secret_text(f"Loại khỏi Vision Pool ({slot.provider_name}): {exc}")
                self.failover_events.append(msg)
                logger.warning("%s", msg)
            except PermanentAiError:
                raise
            except (ProxyQuotaError, GeminiRateLimitError) as exc:
                last_error = exc
                hdrs = getattr(slot.client_ref, "last_response_headers", {}) or {}
                kind, cd_s, qid = classify_429(slot.provider_id, hdrs, None)
                if isinstance(exc, ProxyQuotaError):
                    cd_s = max(cd_s, exc.retry_after)
                    kind = "RPD" if exc.remaining == 0 and "RPM" not in exc.scope else "RPM"
                self.scheduler.record_failure(
                    slot, kind=kind, cooldown_s=cd_s, doc_id=doc_id, quota_id=qid
                )
                msg = scrub_secret_text(
                    f"Chuyển dự phòng AI ({kind} -> cooldown {cd_s:.0f}s): {slot.provider_name} [{slot.model_bucket}] ({exc})"
                )
                self.failover_events.append(msg)
                logger.warning("%s", msg)
            except (ProxyUnavailableError, GeminiUnavailableError, TimeoutError) as exc:
                last_error = exc
                cd_s = getattr(exc, "retry_after", None)
                self.scheduler.record_failure(
                    slot, kind="TIMEOUT", cooldown_s=cd_s, doc_id=doc_id
                )
                msg = scrub_secret_text(f"Chuyển dự phòng AI: {slot.provider_name} lỗi ({exc})")
                self.failover_events.append(msg)
                logger.warning("%s", msg)
            except GeminiApiError as exc:
                last_error = exc
                err_txt = str(exc)
                is_auth = any(code in err_txt for code in ("401", "402", "403", "AUTH"))
                self.scheduler.record_failure(
                    slot,
                    kind="AUTH" if is_auth else "TRANSIENT",
                    cooldown_s=(12.0 * 3600.0 if is_auth else None),
                    doc_id=doc_id,
                )
                msg = scrub_secret_text(f"Chuyển dự phòng AI: {slot.provider_name} lỗi ({exc})")
                self.failover_events.append(msg)
                logger.warning("%s", msg)
            finally:
                self.scheduler.release(slot)

        if last_error is not None:
            raise last_error
        raise AllSlotsCoolingDown(None)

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
        # A7: NEVER fall back to TEXT_ONLY providers when image_jpeg_bytes is attached!
        slots = self._ordered_slots(require_vision=bool(image_jpeg_bytes))
        if not slots:
            if image_jpeg_bytes:
                raise CapabilityMismatch(
                    "Không có AI Provider hỗ trợ Vision nào cho tác vụ có đính kèm ảnh."
                )
            raise GeminiApiError("Chưa cấu hình AI Provider nào trong hệ thống.")
        last_error: Exception | None = None
        for idx, (_prio, _ord, pid, pname, client) in enumerate(slots):
            try:
                data = client.generate_structured_json(
                    prompt,
                    response_schema,
                    task_type=task_type,
                    image_jpeg_bytes=image_jpeg_bytes,
                    temperature=temperature,
                    cancellation_token=cancellation_token,
                )
                self.last_used_provider = pid
                self.last_used_model = getattr(client, "last_used_model", None)
                self.last_used_endpoint_type = (
                    getattr(client, "last_used_endpoint_type", pid)
                    if pid == "gemini"
                    else f"openai_compatible:{pid}"
                )
                return data
            except GeminiApiError as exc:
                last_error = exc
                if cancellation_token is not None and (
                    getattr(cancellation_token, "should_stop", lambda: False)()
                    or cancellation_token.is_cancelled()
                ):
                    raise
                if idx + 1 < len(slots):
                    next_name = slots[idx + 1][3]
                    msg = scrub_secret_text(
                        f"Chuyển dự phòng AI: {pname} lỗi ({exc}) -> thử {next_name}"
                    )
                    self.failover_events.append(msg)
                    logger.warning("%s", msg)
                    continue
                raise
        assert last_error is not None
        raise last_error

    def test_provider_connection(
        self,
        entry: AiProviderEntry,
        *,
        timeout_seconds: int = 15,
        http_post: HttpPostFn | None = None,
    ) -> ProviderConnectionStatus:
        """Test connectivity for a specific external OpenAI-Compatible provider entry."""
        client = OpenAICompatibleClient(
            entry,
            http_post=http_post,
            timeout_seconds=timeout_seconds,
        )
        return client.test_connection(timeout_seconds=timeout_seconds)

    def test_connection(
        self,
        *,
        timeout_seconds: int | None = API_TEST_TIMEOUT_SECONDS,
    ) -> GeminiConnectionStatus:
        """Test primary Gemini first, then external fallback providers if Gemini is unconfigured or fails."""
        eff_timeout = (
            max(1, int(timeout_seconds))
            if timeout_seconds is not None
            else API_TEST_TIMEOUT_SECONDS
        )
        slots = self._ordered_slots(require_vision=False)
        if not slots:
            return GeminiConnectionStatus(
                ok=False,
                message="Chưa cấu hình API Key / AI Provider nào.",
                model=self.config.model or DEFAULT_GEMINI_MODEL,
                keys_tested=0,
            )

        last_err = ""
        total_tested = 0
        for _prio, _ord, pid, pname, client in slots:
            if pid == "gemini":
                st = self.gemini_client.test_connection(timeout_seconds=eff_timeout)
                total_tested += st.keys_tested
                if st.ok:
                    self.last_used_provider = "gemini"
                    self.last_used_model = st.model
                    self.last_used_endpoint_type = self.gemini_client.last_used_endpoint_type
                    return st
                last_err = st.message
            else:
                pst = client.test_connection(timeout_seconds=eff_timeout)
                total_tested += pst.keys_tested
                if pst.ok:
                    self.last_used_provider = pid
                    self.last_used_model = pst.model
                    self.last_used_endpoint_type = f"openai_compatible:{pid}"
                    return GeminiConnectionStatus(
                        ok=True,
                        message=pst.message,
                        model=f"{pname}: {pst.model}",
                        keys_tested=total_tested,
                        working_key_index=pst.working_key_index,
                    )
                last_err = pst.message

        return GeminiConnectionStatus(
            ok=False,
            message=last_err or "Không kết nối được AI Provider nào.",
            model=self.config.model or DEFAULT_GEMINI_MODEL,
            keys_tested=total_tested,
        )


def _default_validate_provider_key(
    provider_id: str,
    api_key: str,
    *,
    gemini_model: str = DEFAULT_GEMINI_MODEL,
    timeout_seconds: int = 15,
) -> tuple[bool, str]:
    """Run a live lightweight check for one imported key belonging to Gemini, Groq, or OpenRouter."""
    pid = provider_id.strip().lower()
    if pid == "gemini":
        cfg = AiConfig(
            enabled=True,
            api_keys=[api_key],
            model=gemini_model or DEFAULT_GEMINI_MODEL,
            timeout_seconds=max(5, timeout_seconds),
        )
        st = GeminiVisionClient(cfg).test_connection(timeout_seconds=timeout_seconds)
        return st.ok, st.message

    entry = make_provider_from_preset(pid, api_keys=[api_key])
    pst = OpenAICompatibleClient(entry, timeout_seconds=timeout_seconds).test_connection(
        timeout_seconds=timeout_seconds
    )
    return pst.ok, pst.message


def bulk_import_keys_from_text(
    raw_text: str | None,
    app_config: AppConfig,
    *,
    validator_fn: Callable[[str, str], tuple[bool, str]] | None = None,
    validate_live: bool = True,
    save: bool = True,
    apply_to_config: bool = True,
    timeout_seconds: int = 15,
) -> BulkKeyImportResult:
    """Parse pasted keys (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`), deduplicate, test live & optionally apply/save."""
    parsed = extract_multi_provider_keys(raw_text)
    result = BulkKeyImportResult(
        parsed_by_provider={k: list(v) for k, v in parsed.items() if v},
        added_by_provider={"gemini": [], "groq": [], "openrouter": []},
    )
    if result.total_parsed == 0:
        return result

    all_parsed = [k for ks in parsed.values() for k in ks]
    register_runtime_secrets(all_parsed)

    existing_gemini = set(parse_api_keys(app_config.ai.api_keys))
    provider_entries = app_config.ai.get_provider_entries()
    entry_by_id: dict[str, AiProviderEntry] = {e.id: e for e in provider_entries}
    existing_by_provider: dict[str, set[str]] = {
        "gemini": existing_gemini,
        "groq": set(entry_by_id["groq"].api_keys) if "groq" in entry_by_id else set(),
        "openrouter": (
            set(entry_by_id["openrouter"].api_keys)
            if "openrouter" in entry_by_id
            else set()
        ),
    }

    validate = validator_fn or (
        lambda pid, k: _default_validate_provider_key(
            pid,
            k,
            gemini_model=app_config.ai.model or DEFAULT_GEMINI_MODEL,
            timeout_seconds=timeout_seconds,
        )
    )

    validated_to_add: list[tuple[str, str]] = []
    for pid in ("gemini", "groq", "openrouter"):
        keys = parsed.get(pid, [])
        for key in keys:
            if key in existing_by_provider[pid]:
                result.duplicate_keys.append(key)
                continue
            if validate_live:
                result.tested_count += 1
                try:
                    ok, msg = validate(pid, key)
                except Exception as exc:
                    ok, msg = False, scrub_secret_text(str(exc))
                if not ok:
                    result.invalid_keys.append((pid, mask_api_key(key), scrub_secret_text(msg)))
                    continue
            existing_by_provider[pid].add(key)
            result.added_by_provider[pid].append(key)
            validated_to_add.append((pid, key))

    if apply_to_config and validated_to_add:
        for pid, key in validated_to_add:
            if pid == "gemini":
                app_config.ai.api_keys = parse_api_keys([*app_config.ai.api_keys, key])
            else:
                if pid in entry_by_id:
                    ent = entry_by_id[pid]
                    ent.api_keys = parse_api_keys([*ent.api_keys, key])
                    ent.enabled = True
                else:
                    ent = make_provider_from_preset(pid, api_keys=[key], enabled=True)
                    entry_by_id[pid] = ent
                    provider_entries.append(ent)
        app_config.ai.enabled = True
        app_config.ai.set_provider_entries(provider_entries)
        if save:
            app_config.save()
            result.saved = True

    return result
