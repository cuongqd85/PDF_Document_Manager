"""Zero-Key Cloudflare Worker Community Free Proxy Vision Client (v1.4.0 B5/B6/R1)."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from pdf_doc_manager.constants import APP_VERSION
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _KEEPALIVE_POOL,
    GeminiApiError,
    GeminiRateLimitError,
    GeminiUnavailableError,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    DEFAULT_PROXY_MAX_IMAGE_BYTES,
    compress_jpeg_bytes_to_limit,
)
from pdf_doc_manager.infrastructure.ai.weighted_scheduler import (
    PermanentAiError,
    parse_duration,
    seconds_until_midnight_utc,
)
from pdf_doc_manager.infrastructure.security.crypto_store import (
    is_allowed_provider_base_url,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text

DEFAULT_PROXY_HTTP_TIMEOUT_S = 60  # Exceeds Cloudflare Worker 45s total deadline cleanly (B3)
MAX_PROXY_RESPONSE_BYTES = 256_000

ProxyHttpFn = Callable[
    [str, str, dict[str, str], bytes | None, int],
    tuple[int, dict[str, str], bytes],
]


class ProxyUnavailableError(GeminiUnavailableError):
    """Raised when Cloudflare Proxy is unreachable or returned non-JSON/HTML error page (B5)."""

    def __init__(self, message: str, *, retry_after: float = 120.0) -> None:
        self.retry_after = float(retry_after)
        super().__init__(message)


class ProxyQuotaError(GeminiRateLimitError):
    """Raised when Free Proxy returns HTTP 429 (client daily, IP daily, or RPM cap)."""

    def __init__(
        self,
        message: str,
        *,
        remaining: int = 0,
        retry_after: float = 3600.0,
        scope: str = "CLIENT",
    ) -> None:
        self.remaining = int(remaining)
        self.retry_after = float(retry_after)
        self.scope = scope
        super().__init__(message)


@dataclass(slots=True)
class ProxyHealthStatus:
    """Snapshot from `GET /v1/health` on the Cloudflare Free Vision Proxy."""

    ok: bool
    message: str
    daily_limit: int | None = None
    daily_remaining: int | None = None
    ip_remaining: int | None = None


def parse_proxy_response(
    status: int,
    headers: Mapping[str, str] | None,
    body: bytes,
) -> dict[str, Any]:
    """Validate Proxy HTTP response strictly: reject Cloudflare HTML 1102/1015/52x cleanly (B5)."""
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    ctype = h.get("content-type", "").lower()
    if "application/json" not in ctype:
        snippet = scrub_secret_text(body[:200].decode("utf-8", errors="replace"))
        raise ProxyUnavailableError(
            f"Proxy trả HTTP {status} không phải JSON (có thể là trang lỗi Cloudflare): {snippet!r}",
            retry_after=parse_duration(h.get("retry-after")) or 120.0,
        )
    if len(body) > MAX_PROXY_RESPONSE_BYTES:
        raise ProxyUnavailableError("Phản hồi từ Proxy vượt quá 256 KB.", retry_after=300.0)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProxyUnavailableError(f"Proxy trả JSON hỏng: {exc}", retry_after=120.0) from exc

    if not isinstance(data, dict):
        raise ProxyUnavailableError("Phản hồi Proxy không đúng cấu trúc JSON object.", retry_after=120.0)

    if status == 429:
        rem_hdr = h.get("x-pdm-daily-remaining")
        rem = int(rem_hdr) if (rem_hdr and rem_hdr.isdigit()) else int(data.get("remaining", 0) or 0)
        scope = str(data.get("scope") or data.get("code") or "DAILY").upper()
        default_ra = 60.0 if "RPM" in scope else seconds_until_midnight_utc()
        ra = parse_duration(h.get("retry-after")) or default_ra
        raise ProxyQuotaError(
            scrub_secret_text(str(data.get("message") or f"Free Proxy đã hết hạn mức ({scope})."))[:200],
            remaining=rem,
            retry_after=ra,
            scope=scope,
        )

    if status in (400, 413, 415, 422):
        raise PermanentAiError(
            scrub_secret_text(str(data.get("message") or f"Proxy từ chối payload (HTTP {status})."))[:200]
        )

    if status >= 500 or not data.get("ok"):
        code = scrub_secret_text(str(data.get("code") or data.get("message") or f"HTTP {status}"))[:120]
        raise ProxyUnavailableError(
            f"Proxy tạm thời gián đoạn ({code}).",
            retry_after=parse_duration(h.get("retry-after")) or 60.0,
        )

    return data


def _default_proxy_http_call(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout_seconds: int,
) -> tuple[int, dict[str, str], bytes]:
    if method.upper() == "POST" and url.lower().startswith("https://"):
        status, resp_headers, raw_text = _KEEPALIVE_POOL.post_json_with_headers(
            url, headers, body or b"", timeout_seconds
        )
        return status, resp_headers, raw_text.encode("utf-8", errors="replace")

    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(getattr(resp, "status", 200)), resp_headers, resp.read(MAX_PROXY_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as err:
        resp_headers = {k.lower(): v for k, v in (err.headers.items() if err.headers else ())}
        try:
            raw_err = err.read(MAX_PROXY_RESPONSE_BYTES + 1)
        except Exception:
            raw_err = str(err).encode("utf-8", errors="replace")
        return int(err.code), resp_headers, raw_err
    except (TimeoutError, OSError, urllib.error.URLError) as exc:
        raise ProxyUnavailableError(
            f"Không thể kết nối tới Free Proxy: {scrub_secret_text(str(exc))[:180]}"
        ) from exc


class ProxyVisionClient:
    """Client calling the Cloudflare Worker Free Vision Proxy (`/v1/health` & `/v1/extract`)."""

    def __init__(
        self,
        proxy_base_url: str,
        *,
        client_install_id: str,
        http_call: ProxyHttpFn | None = None,
        timeout_seconds: int = DEFAULT_PROXY_HTTP_TIMEOUT_S,
        allow_insecure_test_http: bool = False,
    ) -> None:
        cleaned = (proxy_base_url or "").strip().rstrip("/")
        if not cleaned or (not allow_insecure_test_http and not is_allowed_provider_base_url(cleaned)):
            raise GeminiApiError(f"URL Free Proxy không hợp lệ: {cleaned!r}")
        if not allow_insecure_test_http and not cleaned.lower().startswith("https://"):
            raise GeminiApiError("Free Proxy bắt buộc sử dụng HTTPS.")
        self.base_url = cleaned
        self.client_install_id = (client_install_id or "").strip()
        self._http_call = http_call or _default_proxy_http_call
        self._timeout_seconds = max(10, int(timeout_seconds or DEFAULT_PROXY_HTTP_TIMEOUT_S))
        self.last_used_provider: str | None = "community_proxy"
        self.last_used_model: str | None = "proxy-auto"
        self.last_daily_limit: int | None = None
        self.last_daily_remaining: int | None = None
        self.last_ip_remaining: int | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"PDF-Document-Manager/{APP_VERSION}",
            "X-Client-ID": self.client_install_id,
        }

    def _update_quota_headers(self, headers: Mapping[str, str]) -> None:
        h = {str(k).lower(): str(v) for k, v in headers.items()}
        if h.get("x-pdm-daily-limit", "").isdigit():
            self.last_daily_limit = int(h["x-pdm-daily-limit"])
        if h.get("x-pdm-daily-remaining", "").isdigit():
            self.last_daily_remaining = int(h["x-pdm-daily-remaining"])
        if h.get("x-pdm-ip-remaining", "").isdigit():
            self.last_ip_remaining = int(h["x-pdm-ip-remaining"])

    def check_health(self, *, timeout_seconds: int = 10) -> ProxyHealthStatus:
        url = f"{self.base_url}/health"
        try:
            status, resp_headers, raw = self._http_call(
                "GET", url, self._headers(), None, max(3, int(timeout_seconds))
            )
            self._update_quota_headers(resp_headers)
            data = parse_proxy_response(status, resp_headers, raw)
            limit = int(data.get("daily_limit") or self.last_daily_limit or 50)
            rem = int(
                data.get("daily_remaining")
                if data.get("daily_remaining") is not None
                else (self.last_daily_remaining if self.last_daily_remaining is not None else limit)
            )
            ip_rem = int(data.get("ip_remaining")) if data.get("ip_remaining") is not None else self.last_ip_remaining
            self.last_daily_limit = limit
            self.last_daily_remaining = rem
            self.last_ip_remaining = ip_rem
            return ProxyHealthStatus(
                ok=True,
                message=f"Free Proxy sẵn sàng (còn {rem}/{limit} lượt hôm nay).",
                daily_limit=limit,
                daily_remaining=rem,
                ip_remaining=ip_rem,
            )
        except GeminiApiError as exc:
            return ProxyHealthStatus(
                ok=False,
                message=scrub_secret_text(str(exc))[:180],
                daily_limit=self.last_daily_limit,
                daily_remaining=self.last_daily_remaining,
                ip_remaining=self.last_ip_remaining,
            )

    def extract_metadata_from_image(
        self,
        image_jpeg_bytes: bytes,
        *,
        file_name: str = "",
        page_count: int = 1,
        stage: int = 1,
        cancellation_token: Any | None = None,
    ) -> dict[str, Any]:
        if cancellation_token is not None and (
            getattr(cancellation_token, "should_stop", lambda: False)()
            or cancellation_token.is_cancelled()
        ):
            raise GeminiApiError("Đã hủy tác vụ gọi Free Proxy.")

        compact = compress_jpeg_bytes_to_limit(
            image_jpeg_bytes, max_bytes=DEFAULT_PROXY_MAX_IMAGE_BYTES
        )
        safe_name = "".join(
            ch for ch in (Path(file_name).name if file_name else "document.pdf")
            if ch >= " "
        )[:120]
        payload = {
            "image_b64": base64.b64encode(compact).decode("ascii"),
            "mime_type": "image/jpeg",
            "file_name": safe_name or "document.pdf",
            "page_count": max(1, min(5000, int(page_count or 1))),
            "stage": 2 if int(stage or 1) == 2 else 1,
        }
        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, resp_headers, raw = self._http_call(
            "POST",
            f"{self.base_url}/extract",
            self._headers(),
            body_bytes,
            self._timeout_seconds,
        )
        self._update_quota_headers(resp_headers)
        data = parse_proxy_response(status, resp_headers, raw)

        self.last_used_provider = f"proxy:{data.get('provider') or 'auto'}"
        self.last_used_model = str(data.get("model") or "proxy-auto")

        content_obj = data.get("data")
        if isinstance(content_obj, dict):
            return content_obj
        raw_content = str(data.get("content") or "").strip()
        if raw_content.startswith("```"):
            lines = raw_content.splitlines()
            if lines and lines[0].strip().startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            raw_content = "\n".join(lines).strip()
        first = raw_content.find("{")
        last = raw_content.rfind("}")
        if first != -1 and last > first:
            raw_content = raw_content[first : last + 1]
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError as exc:
            raise GeminiApiError(f"Proxy trả nội dung không phải JSON hợp lệ: {exc}") from exc
        if not isinstance(parsed, dict):
            raise GeminiApiError("Dữ liệu trích xuất từ Proxy không phải JSON object.")
        return parsed
