"""Automated Multi-Project Gemini API Key Provisioner using Playwright with graceful fallback."""

from __future__ import annotations

import importlib.util
import os
import re
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.config import (
    AiConfig,
    AppConfig,
    parse_api_keys,
    resolve_default_base_dir,
)
from pdf_doc_manager.constants import DEFAULT_GEMINI_MODEL
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("infrastructure.ai.key_provisioner")

AI_STUDIO_APIKEY_URL = "https://aistudio.google.com/apikey"
GOOGLE_LOGOUT_URL = "https://accounts.google.com/Logout"
DEFAULT_CDP_ENDPOINT = "http://127.0.0.1:9222"
PLAYWRIGHT_IGNORE_DEFAULT_ARGS: tuple[str, ...] = ("--enable-automation",)
PLAYWRIGHT_STEALTH_ARGS: tuple[str, ...] = ("--disable-blink-features=AutomationControlled",)
API_KEY_PATTERN = re.compile(
    r"\b(?:AIzaSy[A-Za-z0-9_\-]{20,60}|AQ\.[A-Za-z0-9_\-\.]{20,120})\b"
)
PLAYWRIGHT_PROFILE_DIRNAME = "playwright_profile"
MIN_TARGET_KEYS = 1
MAX_TARGET_KEYS = 20
DEFAULT_TARGET_KEYS = 5


@dataclass(slots=True)
class KeyProvisionConfig:
    """Configuration for automated multi-project Gemini API key creation."""

    target_count: int = DEFAULT_TARGET_KEYS
    browser_channel: str = "auto"  # "auto" | "cdp" | "msedge" | "chrome" | "chromium"
    user_data_dir: Path | None = None
    headless: bool = False
    login_timeout_seconds: int = 180
    step_timeout_ms: int = 15_000
    validate_live: bool = True
    logout_before_start: bool = False
    cdp_endpoint: str | None = DEFAULT_CDP_ENDPOINT
    prefer_cdp: bool = True
    keep_browser_open_on_error: bool = True
    allow_existing_project: bool = True
    manual_wait_seconds: float = 120.0

    def __post_init__(self) -> None:
        self.target_count = max(
            MIN_TARGET_KEYS,
            min(MAX_TARGET_KEYS, int(self.target_count or DEFAULT_TARGET_KEYS)),
        )
        self.login_timeout_seconds = max(10, int(self.login_timeout_seconds or 180))
        self.step_timeout_ms = max(2_000, int(self.step_timeout_ms or 15_000))
        self.logout_before_start = bool(self.logout_before_start)
        self.cdp_endpoint = (self.cdp_endpoint or "").strip() or None
        self.prefer_cdp = bool(self.prefer_cdp)
        self.keep_browser_open_on_error = bool(self.keep_browser_open_on_error)
        self.allow_existing_project = bool(self.allow_existing_project)
        self.manual_wait_seconds = max(0.0, float(self.manual_wait_seconds))


@dataclass(slots=True)
class ProvisionedKeyResult:
    """Structured result returned by `ApiKeyProvisioner.provision_keys`."""

    ok: bool
    captured_keys: list[str] = field(default_factory=list)
    added_keys: list[str] = field(default_factory=list)
    duplicate_keys: list[str] = field(default_factory=list)
    validated_keys: list[str] = field(default_factory=list)
    invalid_keys: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    used_fallback: bool = False
    fallback_instructions: str = ""
    logs: list[str] = field(default_factory=list)
    manual_intervention_needed: bool = False
    browser_kept_open: bool = False
    used_existing_project: bool = False


def is_playwright_available() -> bool:
    """Return True if the `playwright` Python package is installed."""
    try:
        return importlib.util.find_spec("playwright") is not None
    except Exception:
        return False


def resolve_default_playwright_profile_dir(app_config: AppConfig | None = None) -> Path:
    """Return an isolated persistent Playwright profile directory (portable_data/playwright_profile in Portable mode)."""
    if app_config is not None:
        return (app_config.paths.base_dir / PLAYWRIGHT_PROFILE_DIRNAME).resolve()
    base_dir, _ = resolve_default_base_dir()
    return (base_dir / PLAYWRIGHT_PROFILE_DIRNAME).resolve()


def detect_local_browser_channels() -> list[tuple[str, Path]]:
    """Locate system Microsoft Edge (msedge) and Google Chrome (chrome) on Windows in priority order."""
    prog_files = [
        os.environ.get("PROGRAMFILES", r"C:\Program Files"),
        os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    rel_paths = [
        ("msedge", Path("Microsoft") / "Edge" / "Application" / "msedge.exe"),
        ("chrome", Path("Google") / "Chrome" / "Application" / "chrome.exe"),
    ]
    found: list[tuple[str, Path]] = []
    seen_channels: set[str] = set()
    for channel, rel in rel_paths:
        for base in prog_files:
            if not base:
                continue
            exe = Path(base) / rel
            if exe.is_file() and channel not in seen_channels:
                found.append((channel, exe))
                seen_channels.add(channel)
                break
    return found


def detect_local_browser_executable() -> tuple[str | None, Path | None]:
    """Locate Microsoft Edge or Google Chrome on Windows to avoid extra Chromium downloads."""
    detected = detect_local_browser_channels()
    if detected:
        return detected[0]
    return None, None


def extract_api_keys_from_text(text: str | None) -> list[str]:
    """Extract unique Google AI Studio Gemini API keys (`AIzaSy...` and `AQ....`) preserving order."""
    if not text:
        return []
    found: list[str] = []
    for match in API_KEY_PATTERN.findall(text):
        if match not in found:
            found.append(match)
    return found


def is_cdp_endpoint_reachable(endpoint_url: str, timeout: float = 0.4) -> bool:
    """Fast local TCP probe checking whether Chrome/Edge CDP (--remote-debugging-port) is listening."""
    try:
        parsed = urllib.parse.urlsplit(endpoint_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def build_manual_fallback_instructions(target_count: int, reason: str) -> str:
    """Build clear Vietnamese fallback instructions when Playwright or browsers are unavailable."""
    return (
        f"Không thể chạy tự động hóa trình duyệt ({reason}).\n\n"
        f"Cách 1 — Vượt chặn Google OAuth bằng Chrome/Edge thật (CDP 9222):\n"
        f"  • Đóng toàn bộ Chrome/Edge, mở lại bằng lệnh: msedge.exe --remote-debugging-port=9222 (hoặc chrome.exe --remote-debugging-port=9222).\n"
        f"  • Đăng nhập tài khoản Google như bình thường, rồi bấm 'Bắt đầu tạo tự động' — phần mềm sẽ tự nối vào phiên trình duyệt đó.\n\n"
        f"Cách 2 — Tạo nhanh {target_count} API Key thủ công (mỗi Key 1 Project riêng, mất ~1 phút):\n"
        f"  1. Mở {AI_STUDIO_APIKEY_URL} và đăng nhập Google / 2FA.\n"
        f"  2. Lặp lại {target_count} lần: bấm 'Create API key' -> chọn 'Create API key in new project'.\n"
        f"  3. Sao chép các mã API Key (AIzaSy... hoặc AQ....) và dán vào ô 'Gemini API Key(s)' (mỗi dòng 1 key) rồi bấm 'Lưu cài đặt'."
    )


def _default_validate_key(api_key: str, *, model: str = DEFAULT_GEMINI_MODEL) -> tuple[bool, str]:
    """Validate one Gemini API key via a live lightweight API ping."""
    from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
        API_TEST_TIMEOUT_SECONDS,
        GeminiVisionClient,
    )

    cfg = AiConfig(
        enabled=True,
        api_keys=[api_key],
        model=model,
        timeout_seconds=API_TEST_TIMEOUT_SECONDS,
    )
    st = GeminiVisionClient(cfg).test_connection(timeout_seconds=API_TEST_TIMEOUT_SECONDS)
    return st.ok, st.message


def _is_login_or_2fa_url(url: str) -> bool:
    low = (url or "").lower()
    return any(
        tok in low
        for tok in (
            "accounts.google.com",
            "signin",
            "servicelogin",
            "challenge/",
            "v3/signin",
        )
    )


_PROJECT_CREATION_ERROR_MARKERS: tuple[str, ...] = (
    "unable to create api key",
    "google cloud console",
    "cannot create a new project",
    "project creation is not allowed",
    "you do not have permission to create",
    "failed to create project",
)


def _detect_project_creation_error(page_text: str | None) -> str | None:
    """Detect Google AI Studio errors indicating automatic Cloud Project creation is restricted."""
    low = (page_text or "").lower()
    if not low:
        return None
    for marker in _PROJECT_CREATION_ERROR_MARKERS:
        if marker in low:
            return marker
    return None


class ApiKeyProvisioner:
    """Drives Google AI Studio via Playwright to create N multi-project Gemini API keys."""

    def __init__(
        self,
        *,
        playwright_factory: Callable[[], Any] | None = None,
        validator_fn: Callable[[str], tuple[bool, str]] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        cdp_probe_fn: Callable[[str], bool] | None = None,
    ) -> None:
        self._playwright_factory = playwright_factory
        self._validator_fn = validator_fn or _default_validate_key
        self._sleep_fn = sleep_fn or time.sleep
        self._cdp_probe_fn = cdp_probe_fn

    def _emit_log(
        self,
        logs: list[str],
        msg: str,
        log_cb: Callable[[str], None] | None,
    ) -> None:
        logs.append(msg)
        if log_cb is not None:
            try:
                log_cb(msg)
            except Exception:
                pass

    def _emit_status(
        self,
        msg: str,
        status_cb: Callable[[str], None] | None,
    ) -> None:
        if status_cb is not None:
            try:
                status_cb(msg)
            except Exception:
                pass

    def _resolve_playwright_factory(self) -> tuple[Callable[[], Any] | None, str | None]:
        if self._playwright_factory is not None:
            return self._playwright_factory, None
        if not is_playwright_available():
            return None, "Chưa cài thư viện Playwright trong môi trường Python"
        try:
            from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

            return sync_playwright, None
        except Exception as exc:
            return None, f"Không nạp được Playwright ({type(exc).__name__}): {exc}"

    @staticmethod
    def _build_launch_candidates(browser_channel: str) -> list[tuple[str, dict[str, Any]]]:
        """Build ordered persistent-context launch candidates prioritizing system Edge/Chrome without bundled Chromium."""
        pref = (browser_channel or "auto").strip().lower()
        detected_channels = [chan for chan, _ in detect_local_browser_channels()]
        candidates: list[tuple[str, dict[str, Any]]] = []
        seen: set[str] = set()

        def _add_channel(chan: str | None) -> None:
            label = f"channel='{chan}'" if chan else "chromium (bundled)"
            if label in seen:
                return
            seen.add(label)
            extra: dict[str, Any] = {"channel": chan} if chan else {}
            candidates.append((label, extra))

        if pref == "msedge":
            _add_channel("msedge")
            _add_channel("chrome")
        elif pref == "chrome":
            _add_channel("chrome")
            _add_channel("msedge")
        elif pref == "chromium":
            _add_channel(None)
            _add_channel("msedge")
            _add_channel("chrome")
        else:
            # "auto": prioritize system Microsoft Edge, then Google Chrome (no playwright install chromium required)
            for chan in detected_channels:
                _add_channel(chan)
            _add_channel("msedge")
            _add_channel("chrome")

        return candidates

    @staticmethod
    def _click_first_visible(page: Any, selectors: list[str], timeout_ms: int) -> bool:
        for sel in selectors:
            try:
                locator = page.locator(sel)
                if locator is None:
                    continue
                first = getattr(locator, "first", locator)
                first.click(timeout=timeout_ms)
                return True
            except Exception:
                continue
        return False

    @staticmethod
    def _read_page_text_for_keys(page: Any) -> str:
        chunks: list[str] = []
        for fn_name in ("content",):
            fn = getattr(page, fn_name, None)
            if callable(fn):
                try:
                    chunks.append(str(fn() or ""))
                except Exception:
                    pass
        try:
            body_loc = page.locator("body")
            if body_loc is not None and hasattr(body_loc, "inner_text"):
                chunks.append(str(body_loc.inner_text(timeout=3000) or ""))
        except Exception:
            pass
        return "\n".join(chunks)

    def provision_keys(
        self,
        prov_config: KeyProvisionConfig,
        *,
        existing_keys: list[str] | tuple[str, ...] = (),
        status_cb: Callable[[str], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProvisionedKeyResult:
        """Open Google AI Studio, pause for login/2FA if needed, create N keys, validate & deduplicate."""
        logs: list[str] = []
        errors: list[str] = []
        existing_set = set(parse_api_keys(list(existing_keys)))
        target_n = prov_config.target_count

        factory, err_reason = self._resolve_playwright_factory()
        if factory is None:
            reason = err_reason or "Playwright chưa sẵn sàng"
            self._emit_log(logs, f"⚠ {reason}", log_cb)
            return ProvisionedKeyResult(
                ok=False,
                errors=[reason],
                used_fallback=True,
                fallback_instructions=build_manual_fallback_instructions(target_n, reason),
                logs=logs,
            )

        captured_keys: list[str] = []
        duplicate_keys: list[str] = []
        manual_intervention_needed = False
        browser_kept_open = False
        used_existing_project = False

        profile_dir = (
            Path(prov_config.user_data_dir).expanduser().resolve()
            if prov_config.user_data_dir is not None
            else resolve_default_playwright_profile_dir()
        )
        profile_dir.mkdir(parents=True, exist_ok=True)

        base_launch_kwargs: dict[str, Any] = {
            "user_data_dir": str(profile_dir),
            "headless": prov_config.headless,
            "ignore_default_args": list(PLAYWRIGHT_IGNORE_DEFAULT_ARGS),
            "args": list(PLAYWRIGHT_STEALTH_ARGS),
        }
        pref_channel = (prov_config.browser_channel or "auto").strip().lower()
        cdp_url = prov_config.cdp_endpoint
        launch_candidates = self._build_launch_candidates(pref_channel)

        self._emit_status("Đang mở trình duyệt Google AI Studio...", status_cb)
        self._emit_log(
            logs,
            f"Khởi chạy phiên trình duyệt bền vững (mục tiêu: {target_n} API Key / Project riêng)...",
            log_cb,
        )
        self._emit_log(
            logs,
            f"Thư mục hồ sơ cô lập: {profile_dir}",
            log_cb,
        )

        try:
            with factory() as pw:
                context = None
                cdp_browser = None
                attached_via_cdp = False
                cdp_attempted = False
                launch_errors: list[str] = []

                def _try_attach_cdp(endpoint: str) -> bool:
                    nonlocal context, cdp_browser, attached_via_cdp, cdp_attempted
                    cdp_attempted = True
                    connect_fn = getattr(pw.chromium, "connect_over_cdp", None)
                    if not callable(connect_fn):
                        return False
                    self._emit_log(
                        logs,
                        f"Đang kết nối phiên Chrome/Edge thật qua CDP ({endpoint})...",
                        log_cb,
                    )
                    try:
                        cdp_browser = connect_fn(endpoint)
                        contexts = getattr(cdp_browser, "contexts", None) or []
                        context = contexts[0] if contexts else cdp_browser.new_context()
                        attached_via_cdp = True
                        self._emit_log(
                            logs,
                            f"✓ Đã gắn trực tiếp vào phiên trình duyệt thật qua CDP ({endpoint}).",
                            log_cb,
                        )
                        return True
                    except Exception as cdp_exc:
                        exc_detail = f"{type(cdp_exc).__name__}: {cdp_exc}"
                        launch_errors.append(f"cdp='{endpoint}' -> {exc_detail}")
                        self._emit_log(
                            logs,
                            f"⚠ Không gắn được CDP ({endpoint}): {exc_detail}",
                            log_cb,
                        )
                        logger.warning("Playwright CDP attach failed for %s: %s", endpoint, exc_detail)
                        return False

                # 1. Explicit CDP mode or automatic attach when a real --remote-debugging-port=9222 browser is already running
                if pref_channel == "cdp":
                    target_cdp = cdp_url or DEFAULT_CDP_ENDPOINT
                    if not _try_attach_cdp(target_cdp):
                        raise RuntimeError(
                            f"Không kết nối được trình duyệt qua CDP ({target_cdp}). "
                            "Hãy mở Chrome/Edge với tham số --remote-debugging-port=9222 và đăng nhập Google trước."
                        )
                elif (
                    prov_config.prefer_cdp
                    and cdp_url
                    and callable(getattr(pw.chromium, "connect_over_cdp", None))
                ):
                    should_try_cdp = (
                        self._cdp_probe_fn(cdp_url)
                        if self._cdp_probe_fn is not None
                        else (
                            is_cdp_endpoint_reachable(cdp_url)
                            if self._playwright_factory is None
                            else True
                        )
                    )
                    if should_try_cdp:
                        _try_attach_cdp(cdp_url)

                # 2. Launch persistent system Edge/Chrome with OAuth-safe anti-automation flags (no --no-sandbox)
                if context is None:
                    for label, extra_kwargs in launch_candidates:
                        attempt_kwargs = {**base_launch_kwargs, **extra_kwargs}
                        self._emit_log(
                            logs,
                            f"Đang thử mở trình duyệt hệ thống ({label})...",
                            log_cb,
                        )
                        try:
                            context = pw.chromium.launch_persistent_context(**attempt_kwargs)
                            add_init = getattr(context, "add_init_script", None)
                            if callable(add_init):
                                try:
                                    add_init(
                                        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
                                    )
                                except Exception:
                                    pass
                            self._emit_log(
                                logs,
                                f"✓ Đã mở trình duyệt thành công ({label}).",
                                log_cb,
                            )
                            break
                        except Exception as attempt_exc:
                            exc_detail = f"{type(attempt_exc).__name__}: {attempt_exc}"
                            launch_errors.append(f"{label} -> {exc_detail}")
                            self._emit_log(
                                logs,
                                f"⚠ Khởi chạy thất bại ({label}): {exc_detail}",
                                log_cb,
                            )
                            logger.warning("Playwright launch failed for %s: %s", label, exc_detail)

                # 3. Fallback CDP attach if persistent launch failed and CDP hasn't been tried yet
                if (
                    context is None
                    and not cdp_attempted
                    and cdp_url
                    and callable(getattr(pw.chromium, "connect_over_cdp", None))
                ):
                    _try_attach_cdp(cdp_url)

                if context is None:
                    raise RuntimeError(
                        "Không thể khởi chạy trình duyệt hệ thống (Edge/Chrome): "
                        + " | ".join(launch_errors)
                    )

                keep_browser_open = False
                try:
                    pages = getattr(context, "pages", None) or []
                    if attached_via_cdp and callable(getattr(context, "new_page", None)):
                        page = context.new_page()
                    else:
                        page = pages[0] if pages else context.new_page()

                    if prov_config.logout_before_start:
                        self._emit_status(
                            "Đang đăng xuất tài khoản Google hiện tại để chuyển tài khoản...",
                            status_cb,
                        )
                        self._emit_log(
                            logs,
                            "Đang đăng xuất tài khoản Google hiện tại trên trình duyệt (xoay tua tài khoản)...",
                            log_cb,
                        )
                        try:
                            page.goto(GOOGLE_LOGOUT_URL, timeout=prov_config.step_timeout_ms)
                            self._sleep_fn(1.0)
                        except Exception as logout_exc:
                            self._emit_log(
                                logs,
                                f"⚠ Cảnh báo khi mở trang đăng xuất Google ({type(logout_exc).__name__}): {logout_exc}",
                                log_cb,
                            )
                        clear_cookies_fn = getattr(context, "clear_cookies", None)
                        if callable(clear_cookies_fn):
                            try:
                                clear_cookies_fn()
                                self._emit_log(
                                    logs,
                                    "✓ Đã xóa cookie phiên đăng nhập cũ của trình duyệt.",
                                    log_cb,
                                )
                            except Exception as cookie_exc:
                                self._emit_log(
                                    logs,
                                    f"⚠ Không thể xóa cookie phiên cũ ({type(cookie_exc).__name__}): {cookie_exc}",
                                    log_cb,
                                )
                        self._emit_log(
                            logs,
                            "✓ Đã đăng xuất phiên cũ. Đang mở AI Studio để đăng nhập tài khoản Google khác...",
                            log_cb,
                        )

                    page.goto(AI_STUDIO_APIKEY_URL, timeout=prov_config.step_timeout_ms)

                    # Pause cleanly if Google Login / 2FA is required
                    deadline = time.monotonic() + prov_config.login_timeout_seconds
                    notified_login = False
                    while _is_login_or_2fa_url(str(getattr(page, "url", ""))):
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("Người dùng đã hủy quá trình tạo API Key.")
                        if not notified_login:
                            notified_login = True
                            self._emit_status(
                                "Đang chờ đăng nhập Google / xác thực 2FA trên trình duyệt...",
                                status_cb,
                            )
                            self._emit_log(
                                logs,
                                "Phát hiện trang đăng nhập Google / 2FA — vui lòng hoàn tất đăng nhập trên trình duyệt vừa mở.",
                                log_cb,
                            )
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "Hết thời gian chờ đăng nhập Google / xác thực 2FA."
                            )
                        self._sleep_fn(1.0)

                    if notified_login:
                        self._emit_log(logs, "✓ Đã vượt qua bước đăng nhập Google AI Studio.", log_cb)

                    seen_on_page = set(
                        extract_api_keys_from_text(self._read_page_text_for_keys(page))
                    )

                    def _try_existing_project_flow() -> bool:
                        nonlocal used_existing_project
                        if not prov_config.allow_existing_project:
                            return False
                        self._emit_log(
                            logs,
                            "↷ Google hạn chế tạo Project mới — thử chuyển sang 'Create API key in existing project'...",
                            log_cb,
                        )
                        clicked_existing = self._click_first_visible(
                            page,
                            [
                                "button:has-text('Create API key in existing project')",
                                "text=Create API key in existing project",
                                "[data-test-id='create-api-key-existing-project']",
                            ],
                            min(4_000, prov_config.step_timeout_ms),
                        )
                        if not clicked_existing:
                            return False
                        used_existing_project = True
                        self._sleep_fn(0.4)
                        # If a project picker dropdown/list appears, select the first project and confirm
                        self._click_first_visible(
                            page,
                            [
                                "[data-test-id='project-option']",
                                "mat-option",
                                "[role='option']",
                            ],
                            2_000,
                        )
                        self._sleep_fn(0.3)
                        self._click_first_visible(
                            page,
                            [
                                "button:has-text('Create API key in existing project')",
                                "button:has-text('Create')",
                            ],
                            2_000,
                        )
                        self._emit_log(
                            logs,
                            "✓ Đã chọn tạo API Key trong Google Cloud Project sẵn có.",
                            log_cb,
                        )
                        return True

                    def _pause_and_keep_browser_open(reason_vi: str) -> None:
                        nonlocal manual_intervention_needed, keep_browser_open
                        manual_intervention_needed = True
                        errors.append(reason_vi)
                        self._emit_log(logs, f"⚠ {reason_vi}", log_cb)
                        if prov_config.keep_browser_open_on_error:
                            keep_browser_open = True
                            instruction = (
                                "Trình duyệt đang được GIỮ MỞ — vui lòng bấm 'Google Cloud Console' trên trình duyệt "
                                "để tạo Project mới hoặc chọn Project sẵn có, rồi tạo API Key (AQ.... hoặc AIzaSy...) thủ công. "
                                "Phần mềm sẽ tự động phát hiện mã AQ.... / AIzaSy... ngay khi xuất hiện (hoặc bấm Dừng/Hủy khi xong)."
                            )
                            self._emit_status(instruction, status_cb)
                            self._emit_log(logs, f"ℹ {instruction}", log_cb)
                            waited = 0.0
                            poll_step = 1.0
                            max_wait = max(0.0, float(prov_config.manual_wait_seconds))
                            while waited < max_wait:
                                if cancel_event is not None and cancel_event.is_set():
                                    break
                                page_keys = extract_api_keys_from_text(
                                    self._read_page_text_for_keys(page)
                                )
                                fresh_manual = [
                                    k
                                    for k in page_keys
                                    if k not in seen_on_page
                                    and k not in captured_keys
                                    and k not in existing_set
                                ]
                                if fresh_manual:
                                    for fk in fresh_manual:
                                        seen_on_page.add(fk)
                                        captured_keys.append(fk)
                                        self._emit_log(
                                            logs,
                                            f"✓ Đã bắt được API Key tạo thủ công: {fk[:10]}...{fk[-4:]}",
                                            log_cb,
                                        )
                                    break
                                self._sleep_fn(poll_step)
                                waited += poll_step

                    for step_idx in range(1, target_n + 1):
                        if cancel_event is not None and cancel_event.is_set():
                            self._emit_log(logs, "Đã dừng theo yêu cầu người dùng.", log_cb)
                            break

                        self._emit_status(
                            f"Đang tạo API Key {step_idx}/{target_n} (Project mới)...",
                            status_cb,
                        )
                        if progress_cb is not None:
                            progress_cb(step_idx - 1, target_n)

                        clicked_create = self._click_first_visible(
                            page,
                            [
                                "button:has-text('Create API key')",
                                "text=Create API key",
                                "[data-test-id='create-api-key']",
                            ],
                            prov_config.step_timeout_ms,
                        )
                        if not clicked_create:
                            err_marker = _detect_project_creation_error(
                                self._read_page_text_for_keys(page)
                            )
                            if err_marker:
                                _pause_and_keep_browser_open(
                                    f"Bước {step_idx}: Google AI Studio hiển thị '{err_marker}' — cần thao tác trên Google Cloud Console."
                                )
                            else:
                                errors.append(
                                    f"Bước {step_idx}: Không tìm thấy nút 'Create API key'."
                                )
                                self._emit_log(logs, f"✗ {errors[-1]}", log_cb)
                            break

                        self._sleep_fn(0.5)
                        clicked_new_proj = self._click_first_visible(
                            page,
                            [
                                "button:has-text('Create API key in new project')",
                                "text=Create API key in new project",
                                "[data-test-id='create-api-key-new-project']",
                            ],
                            prov_config.step_timeout_ms,
                        )
                        if not clicked_new_proj:
                            if not _try_existing_project_flow():
                                page_txt_after = self._read_page_text_for_keys(page)
                                err_marker = _detect_project_creation_error(page_txt_after)
                                reason = (
                                    f"Bước {step_idx}: Google AI Studio báo '{err_marker}' (không thể tự tạo Project mới)."
                                    if err_marker
                                    else f"Bước {step_idx}: Không tìm thấy tùy chọn 'Create API key in new project' hoặc Project sẵn có."
                                )
                                _pause_and_keep_browser_open(reason)
                                break

                        # Wait for a fresh AIzaSy... key to appear (or detect 'Unable to create API key' / 'Google Cloud Console')
                        key_found: str | None = None
                        project_err_marker: str | None = None
                        poll_end = time.monotonic() + max(5.0, prov_config.step_timeout_ms / 1000.0)
                        while time.monotonic() < poll_end:
                            if cancel_event is not None and cancel_event.is_set():
                                break
                            page_text = self._read_page_text_for_keys(page)
                            page_keys = extract_api_keys_from_text(page_text)
                            fresh = [
                                k
                                for k in page_keys
                                if k not in seen_on_page and k not in captured_keys
                            ]
                            if fresh:
                                key_found = fresh[0]
                                seen_on_page.add(key_found)
                                break
                            err_marker = _detect_project_creation_error(page_text)
                            if err_marker:
                                project_err_marker = err_marker
                                break
                            if page_keys and not fresh:
                                # In case AI Studio returned an existing key
                                key_found = page_keys[-1]
                                break
                            self._sleep_fn(0.4)

                        if project_err_marker and not key_found:
                            # If clicking new project triggered Google Cloud Console error, try existing project once
                            if clicked_new_proj and _try_existing_project_flow():
                                self._sleep_fn(0.5)
                                retry_keys = extract_api_keys_from_text(
                                    self._read_page_text_for_keys(page)
                                )
                                fresh_retry = [
                                    k
                                    for k in retry_keys
                                    if k not in seen_on_page and k not in captured_keys
                                ]
                                if fresh_retry:
                                    key_found = fresh_retry[0]
                                    seen_on_page.add(key_found)
                            if not key_found:
                                _pause_and_keep_browser_open(
                                    f"Bước {step_idx}: Google AI Studio báo '{project_err_marker}' — cần mở Google Cloud Console để tạo/chọn Project."
                                )
                                break

                        if key_found:
                            if key_found in existing_set or key_found in captured_keys:
                                if key_found not in duplicate_keys:
                                    duplicate_keys.append(key_found)
                                self._emit_log(
                                    logs,
                                    f"↷ Key bước {step_idx} bị trùng ({key_found[:10]}...), bỏ qua.",
                                    log_cb,
                                )
                            else:
                                captured_keys.append(key_found)
                                self._emit_log(
                                    logs,
                                    f"✓ Thu thập thành công Key #{step_idx}: {key_found[:10]}...{key_found[-4:]}",
                                    log_cb,
                                )
                        else:
                            msg = f"Bước {step_idx}: Chưa đọc được mã API Key (AQ.... / AIzaSy...) sau khi bấm tạo Project mới."
                            errors.append(msg)
                            self._emit_log(logs, f"⚠ {msg}", log_cb)

                        # Close modal dialog cleanly before next iteration
                        self._click_first_visible(
                            page,
                            [
                                "button:has-text('Close')",
                                "button[aria-label='Close']",
                                "button:has-text('Done')",
                            ],
                            3000,
                        )
                        if progress_cb is not None:
                            progress_cb(step_idx, target_n)
                        self._sleep_fn(0.4)
                finally:
                    if keep_browser_open:
                        browser_kept_open = True
                    elif attached_via_cdp:
                        # Disconnect CDP cleanly without closing the user's real browser session/tabs
                        if cdp_browser is not None and callable(getattr(cdp_browser, "close", None)):
                            try:
                                cdp_browser.close()
                            except Exception:
                                pass
                    else:
                        try:
                            context.close()
                        except Exception:
                            pass
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            is_binary_missing = any(
                tok in err_msg.lower()
                for tok in (
                    "executable doesn't exist",
                    "browser",
                    "playwright install",
                    "not found",
                    "trình duyệt hệ thống",
                    "channel",
                )
            )
            errors.append(err_msg)
            self._emit_log(logs, f"✗ Lỗi phiên trình duyệt: {err_msg}", log_cb)
            logger.exception("AutoKeyProvisioner browser session failed: %s", err_msg)
            if is_binary_missing and not captured_keys:
                return ProvisionedKeyResult(
                    ok=False,
                    errors=errors,
                    used_fallback=True,
                    fallback_instructions=build_manual_fallback_instructions(target_n, err_msg),
                    logs=logs,
                )

        # Deduplicate & live API ping validation
        deduped = [k for k in parse_api_keys(captured_keys) if k not in existing_set]
        validated_keys: list[str] = []
        invalid_keys: list[str] = []

        if prov_config.validate_live and deduped:
            self._emit_status(
                f"Đang kiểm tra kết nối live (API ping) cho {len(deduped)} key...",
                status_cb,
            )
            for idx, key in enumerate(deduped, start=1):
                if cancel_event is not None and cancel_event.is_set():
                    break
                ok_ping, ping_msg = self._validator_fn(key)
                if ok_ping:
                    validated_keys.append(key)
                    self._emit_log(
                        logs,
                        f"✓ Ping Key #{idx} ({key[:10]}...): Hợp lệ ({ping_msg})",
                        log_cb,
                    )
                else:
                    invalid_keys.append(key)
                    errors.append(f"Key {key[:10]}... thất bại ping: {ping_msg}")
                    self._emit_log(
                        logs,
                        f"✗ Ping Key #{idx} ({key[:10]}...): Không hợp lệ ({ping_msg})",
                        log_cb,
                    )
        else:
            validated_keys = list(deduped)

        added_keys = list(validated_keys)
        ok = len(added_keys) > 0
        self._emit_status(
            f"Hoàn tất: thu thập {len(captured_keys)} key, hợp lệ & thêm mới {len(added_keys)} key.",
            status_cb,
        )
        return ProvisionedKeyResult(
            ok=ok,
            captured_keys=captured_keys,
            added_keys=added_keys,
            duplicate_keys=duplicate_keys,
            validated_keys=validated_keys,
            invalid_keys=invalid_keys,
            errors=errors,
            used_fallback=False,
            logs=logs,
            manual_intervention_needed=manual_intervention_needed,
            browser_kept_open=browser_kept_open,
            used_existing_project=used_existing_project,
        )

    def provision_and_save(
        self,
        app_config: AppConfig,
        prov_config: KeyProvisionConfig,
        *,
        status_cb: Callable[[str], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ProvisionedKeyResult:
        """Provision keys, merge deduplicated valid keys into `app_config.ai.api_keys`, and save."""
        if prov_config.user_data_dir is None:
            prov_config.user_data_dir = resolve_default_playwright_profile_dir(app_config)
        result = self.provision_keys(
            prov_config,
            existing_keys=app_config.ai.api_keys,
            status_cb=status_cb,
            log_cb=log_cb,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        if result.added_keys:
            merged = parse_api_keys([*app_config.ai.api_keys, *result.added_keys])
            app_config.ai.api_keys = merged
            app_config.ai.enabled = True
            app_config.save()
        return result


AutoKeyProvisioner = ApiKeyProvisioner
