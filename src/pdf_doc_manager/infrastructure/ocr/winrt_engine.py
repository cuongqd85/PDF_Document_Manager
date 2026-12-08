"""Windows Native OCR (WinRT Windows.Media.Ocr) engine and Auto fallback wrapper."""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
import time
from typing import Any

import numpy as np

from pdf_doc_manager.infrastructure.concurrency import get_default_pool_manager

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.enums import OcrStatus
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrPageResult,
    OcrRuntimeStatus,
    PageTextBlock,
)
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import (
    TesseractOcrEngine,
    create_default_tesseract_engine,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("ocr.winrt")

_VN_DIACRITIC_RE = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
    r"ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
)
_EN_DOC_HINT_RE = re.compile(
    r"\b(?:our\s+ref|your\s+ref|letter\s+no|subject|attn|attention|dear\s+|"
    r"yours\s+faithfully|yours\s+sincerely|sincerely|minutes\s+of\s+meeting|"
    r"project\s+director|team\s+leader|chief\s+resident\s+engineer|"
    r"general\s+director|fidic|contract\s+no|submittal|notice\s+to)\b",
    re.IGNORECASE,
)


def is_likely_english_text(text: str | None, file_name: str = "") -> bool:
    """Return True when page text or filename strongly indicates English-only international docs."""
    sample = (text or "").strip()
    if sample and _VN_DIACRITIC_RE.search(sample):
        return False
    if sample and _EN_DOC_HINT_RE.search(sample):
        return True
    fn_clean = (file_name or "").replace("_", " ").replace("-", " ")
    if fn_clean and not _VN_DIACRITIC_RE.search(fn_clean) and _EN_DOC_HINT_RE.search(fn_clean):
        return True
    return False


def build_winrt_install_guidance() -> str:
    """Return clear Windows instructions to enable Vietnamese Windows OCR language pack."""
    return (
        "Windows Native OCR (WinRT) cần gói ngôn ngữ Tiếng Việt (vi) trên Windows 10/11.\n"
        "Cách cài đặt nhanh:\n"
        "1. Mở Settings -> Time & language -> Language & region (Cài đặt -> Thời gian & ngôn ngữ).\n"
        "2. Chọn 'Add a language' -> tìm 'Tiếng Việt (Vietnamese)' và cài đặt gói ngôn ngữ + OCR.\n"
        "3. Khi chưa có gói Tiếng Việt ở Windows OCR, chế độ 'Tự động: Ưu tiên Windows OCR' "
        "sẽ tự động fallback mượt mà sang Tesseract 5."
    )


def _token_should_stop(cancellation_token: Any | None) -> bool:
    if cancellation_token is None:
        return False
    fn = getattr(cancellation_token, "should_stop", None)
    if callable(fn):
        return bool(fn())
    fn_cancel = getattr(cancellation_token, "is_cancelled", None)
    return bool(fn_cancel()) if callable(fn_cancel) else False


_winrt_loop_tls = threading.local()
_WINRT_LOOP_REGISTRY: set[asyncio.AbstractEventLoop] = set()
_WINRT_LOOP_LOCK = threading.Lock()


def close_all_winrt_loops() -> None:
    """Explicitly close all registered thread-local WinRT event loops (called after pool shutdown)."""
    with _WINRT_LOOP_LOCK:
        loops = list(_WINRT_LOOP_REGISTRY)
        _WINRT_LOOP_REGISTRY.clear()
    for lp in loops:
        if not lp.is_running():
            with contextlib.suppress(Exception):
                lp.close()


def _run_async(coro: Any, *, pools: Any | None = None) -> Any:
    """Execute a WinRT IAsyncOperation reusing a per-thread loop or dedicated Tier-C fallback."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop: asyncio.AbstractEventLoop | None = getattr(_winrt_loop_tls, "loop", None)
        if loop is None or loop.is_closed():
            loop = asyncio.new_event_loop()
            _winrt_loop_tls.loop = loop
            with _WINRT_LOOP_LOCK:
                _WINRT_LOOP_REGISTRY.add(loop)
        return loop.run_until_complete(coro)

    # Already inside a running event loop: strictly use Tier-C leaf executor (NEVER Tier-B crop pool)
    pool_mgr = pools or get_default_pool_manager()
    return pool_mgr.submit_winrt_fallback(asyncio.run, coro).result()


class WinRtOcrEngine:
    """In-memory Windows 10/11 WinRT OCR engine (`Windows.Media.Ocr.OcrEngine`)."""

    _GLOBAL_STATUS_LOCK = threading.RLock()
    _GLOBAL_STATUS_CACHE: OcrRuntimeStatus | None = None

    def __init__(self, *, timeout_seconds: int = 15) -> None:
        self.timeout_seconds = max(3, int(timeout_seconds))
        self._lock = threading.RLock()
        self._cached_status: OcrRuntimeStatus | None = None

    @property
    def engine_name(self) -> str:
        return "winrt"

    @classmethod
    def clear_status_cache(cls) -> None:
        """Clear cached WinRT runtime status diagnostics."""
        with cls._GLOBAL_STATUS_LOCK:
            cls._GLOBAL_STATUS_CACHE = None

    def _has_instance_overrides(self) -> bool:
        inst_dict = getattr(self, "__dict__", {})
        return any(
            name in inst_dict
            for name in ("_query_installed_languages", "_recognize_bgra")
        )

    @staticmethod
    def _clone_status(status: OcrRuntimeStatus) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name=status.engine_name,
            is_installed=status.is_installed,
            is_ready=status.is_ready,
            version=status.version,
            executable_path=status.executable_path,
            tessdata_dir=status.tessdata_dir,
            available_languages=list(status.available_languages),
            has_vie=status.has_vie,
            has_eng=status.has_eng,
            missing_requirements=list(status.missing_requirements),
            error_message=status.error_message,
            install_guidance=status.install_guidance,
        )

    @staticmethod
    def _import_winrt() -> tuple[Any, Any, Any, Any, Any, Any]:
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import (
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
        )
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        return (
            Language,
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
            OcrEngine,
            DataWriter,
        )

    def _query_installed_languages(self) -> tuple[bool, list[str], str | None]:
        """Return `(is_runtime_available, language_tags, error_message)`."""
        try:
            _, _, _, _, OcrEngine, _ = self._import_winrt()
            langs = [
                str(lang.language_tag)
                for lang in OcrEngine.available_recognizer_languages
                if getattr(lang, "language_tag", None)
            ]
            return True, langs, None
        except Exception as exc:
            return False, [], f"WinRT OCR không khả dụng trên hệ thống này: {exc}"

    @staticmethod
    def _map_lang_tag(req_token: str, available_tags: list[str]) -> str | None:
        tok = (req_token or "").strip().lower()
        if not tok:
            return None
        if tok in ("vie", "vi", "vi-vn"):
            prefixes = ("vi",)
        elif tok in ("eng", "en", "en-us", "en-gb"):
            prefixes = ("en",)
        else:
            prefixes = (tok,)
        for tag in available_tags:
            low = tag.lower()
            if any(low == p or low.startswith(f"{p}-") for p in prefixes):
                return tag
        return None

    def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
        if self._has_instance_overrides():
            with self._lock:
                if not force_refresh and self._cached_status is not None:
                    return self._clone_status(self._cached_status)
                st = self._probe_status()
                self._cached_status = st
                return self._clone_status(st)

        with self._GLOBAL_STATUS_LOCK:
            if not force_refresh and self._GLOBAL_STATUS_CACHE is not None:
                return self._clone_status(self._GLOBAL_STATUS_CACHE)
            st = self._probe_status()
            self._GLOBAL_STATUS_CACHE = st
            return self._clone_status(st)

    def _probe_status(self) -> OcrRuntimeStatus:
        ok, tags, err = self._query_installed_languages()
        if not ok:
            return OcrRuntimeStatus(
                engine_name=self.engine_name,
                is_installed=False,
                is_ready=False,
                missing_requirements=["Windows.Media.Ocr"],
                error_message=err,
                install_guidance=build_winrt_install_guidance(),
            )

        has_vie = self._map_lang_tag("vie", tags) is not None
        has_eng = self._map_lang_tag("eng", tags) is not None
        missing: list[str] = []
        if not has_vie:
            missing.append("Windows Vietnamese OCR (vi)")
        if not has_eng:
            missing.append("Windows English OCR (en)")

        is_ready = bool(has_vie)
        error_msg = None
        guidance = build_winrt_install_guidance() if not is_ready else None
        if not has_vie:
            error_msg = (
                "Windows OCR chưa cài gói ngôn ngữ Tiếng Việt (vi). "
                f"Hiện có: {', '.join(tags) or 'không có'}."
            )

        return OcrRuntimeStatus(
            engine_name=self.engine_name,
            is_installed=True,
            is_ready=is_ready,
            version="Windows Native OCR (WinRT)",
            available_languages=list(tags),
            has_vie=has_vie,
            has_eng=has_eng,
            missing_requirements=missing,
            error_message=error_msg,
            install_guidance=guidance,
        )

    def _resolve_target_language_tag(
        self, language: str, status: OcrRuntimeStatus
    ) -> tuple[str | None, list[str]]:
        required = [part.strip() for part in (language or "vie+eng").split("+") if part.strip()]
        if not required:
            required = ["vie"]
        tags = list(status.available_languages)

        missing: list[str] = []
        # Strictly require Vietnamese Windows OCR whenever 'vie' is part of requested languages
        if any(r.lower() in ("vie", "vi", "vi-vn") for r in required):
            vi_tag = self._map_lang_tag("vie", tags)
            if vi_tag is None:
                missing.append("vi")
                return None, missing
            return vi_tag, []

        for r in required:
            mapped = self._map_lang_tag(r, tags)
            if mapped is not None:
                return mapped, []
            missing.append(r)
        return None, missing

    def is_available(self, language: str = "vie+eng") -> bool:
        status = self.check_status()
        if not status.is_installed:
            return False
        tag, missing = self._resolve_target_language_tag(language, status)
        return bool(tag and not missing)

    def is_english_available(self) -> bool:
        """Return True when Windows Native OCR has an English (e.g. en-US) recognizer installed."""
        return self.is_available("eng")

    def _recognize_bgra(
        self, bgra: np.ndarray, language_tag: str
    ) -> tuple[str, list[tuple[str, float, float, float, float]]]:
        """Run Windows.Media.Ocr in-memory recognition on a contiguous uint8 BGRA image."""
        (
            Language,
            BitmapAlphaMode,
            BitmapPixelFormat,
            SoftwareBitmap,
            OcrEngine,
            DataWriter,
        ) = self._import_winrt()

        lang_obj = Language(language_tag)
        if not OcrEngine.is_language_supported(lang_obj):
            raise RuntimeError(
                f"Windows OCR không hỗ trợ ngôn ngữ '{language_tag}'."
            )
        engine = OcrEngine.try_create_from_language(lang_obj)
        if engine is None:
            raise RuntimeError(
                f"Không khởi tạo được Windows OcrEngine cho ngôn ngữ '{language_tag}'."
            )

        h, w = bgra.shape[:2]
        writer = DataWriter()
        writer.write_bytes(np.ascontiguousarray(bgra).tobytes())
        buf = writer.detach_buffer()
        bmp = SoftwareBitmap.create_copy_from_buffer(
            buf,
            BitmapPixelFormat.BGRA8,
            int(w),
            int(h),
            BitmapAlphaMode.PREMULTIPLIED,
        )
        res = _run_async(engine.recognize_async(bmp))
        lines_out: list[str] = []
        words_out: list[tuple[str, float, float, float, float]] = []
        for line in res.lines:
            txt = (getattr(line, "text", "") or "").strip()
            if txt:
                lines_out.append(txt)
            for word in line.words:
                w_txt = (getattr(word, "text", "") or "").strip()
                if not w_txt:
                    continue
                rect = word.bounding_rect
                words_out.append(
                    (
                        w_txt,
                        float(rect.x),
                        float(rect.y),
                        float(rect.width),
                        float(rect.height),
                    )
                )
        full_text = "\n".join(lines_out) or (getattr(res, "text", "") or "").strip()
        return full_text, words_out

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie+eng",
        *,
        psm: int = 6,
        single_thread: bool = False,
        cancellation_token: Any | None = None,
    ) -> OcrPageResult:
        """Execute Windows Native OCR on encoded PNG/JPEG bytes completely in memory."""
        _ = (psm, single_thread)
        started = time.perf_counter()
        if _token_should_stop(cancellation_token):
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                language=language,
                status=OcrStatus.CANCELLED,
                error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
            )
        if not image_bytes:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                language=language,
                status=OcrStatus.FAILED,
                error_message="Dữ liệu ảnh đầu vào rỗng.",
            )

        status = self.check_status()
        if not status.is_installed:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.ENGINE_UNAVAILABLE,
                error_message=status.error_message or "Windows Native OCR chưa sẵn sàng.",
            )

        target_tag, missing = self._resolve_target_language_tag(language, status)
        if target_tag is None or missing:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.ENGINE_UNAVAILABLE,
                error_message=(
                    f"Windows OCR thiếu gói ngôn ngữ: {', '.join(missing) or language}."
                ),
            )

        import io
        from PIL import Image

        try:
            with Image.open(io.BytesIO(image_bytes)) as pil_im:
                rgba = np.asarray(pil_im.convert("RGBA"), dtype=np.uint8)
        except Exception:
            rgba = None
        if rgba is None or rgba.size == 0:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.FAILED,
                error_message="Không giải mã được ảnh đầu vào cho Windows OCR.",
            )

        orig_h, orig_w = rgba.shape[:2]
        # Convert RGBA -> contiguous BGRA for WinRT SoftwareBitmap
        bgra = np.ascontiguousarray(rgba[:, :, [2, 1, 0, 3]])

        work_bgra = bgra
        max_dim = 4800
        longest = max(orig_h, orig_w)
        if longest > max_dim and longest > 0:
            scale = float(max_dim) / float(longest)
            new_w = max(1, int(round(orig_w * scale)))
            new_h = max(1, int(round(orig_h * scale)))
            resized_rgba = np.asarray(
                Image.fromarray(rgba, mode="RGBA").resize(
                    (new_w, new_h), resample=Image.Resampling.BOX
                ),
                dtype=np.uint8,
            )
            work_bgra = np.ascontiguousarray(resized_rgba[:, :, [2, 1, 0, 3]])

        work_h, work_w = work_bgra.shape[:2]
        scale_x = float(orig_w) / float(max(1, work_w))
        scale_y = float(orig_h) / float(max(1, work_h))

        try:
            full_text, raw_words = self._recognize_bgra(work_bgra, target_tag)
        except Exception as exc:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.FAILED,
                error_message=f"Lỗi Windows Native OCR: {exc}",
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if _token_should_stop(cancellation_token):
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=elapsed_ms,
                status=OcrStatus.CANCELLED,
                error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
            )

        blocks: list[PageTextBlock] = [
            PageTextBlock(
                text=w_txt,
                bbox=BoundingBox(
                    x0=round(x * scale_x, 2),
                    y0=round(y * scale_y, 2),
                    x1=round((x + bw) * scale_x, 2),
                    y1=round((y + bh) * scale_y, 2),
                    page_width=float(orig_w),
                    page_height=float(orig_h),
                ),
                confidence=0.90,
            )
            for w_txt, x, y, bw, bh in raw_words
        ]
        mean_conf = 0.90 if full_text.strip() else 0.0
        return OcrPageResult(
            page_number=page_number,
            text=full_text,
            mean_confidence=mean_conf,
            blocks=blocks,
            engine_name=self.engine_name,
            engine_version=status.version or "",
            language=language,
            processing_ms=elapsed_ms,
            status=OcrStatus.SUCCESS,
        )


class AutoOcrEngine:
    """High-speed hybrid offline IOcrEngine: prefers WinRT OCR, falls back seamlessly to Tesseract 5."""

    def __init__(
        self,
        *,
        winrt_engine: WinRtOcrEngine | None = None,
        tesseract_engine: TesseractOcrEngine | None = None,
        default_language: str = "vie+eng",
    ) -> None:
        self.primary = winrt_engine or WinRtOcrEngine()
        self.fallback = tesseract_engine or create_default_tesseract_engine()
        self.default_language = default_language

    @property
    def engine_name(self) -> str:
        if self.primary.is_available(self.default_language):
            return self.primary.engine_name
        return self.fallback.engine_name

    def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
        p_status = self.primary.check_status(force_refresh=force_refresh)
        if p_status.is_ready:
            return p_status

        fb_status = self.fallback.check_status(force_refresh=force_refresh)
        if fb_status.is_ready:
            return OcrRuntimeStatus(
                engine_name=fb_status.engine_name,
                is_installed=True,
                is_ready=True,
                version=(
                    f"{fb_status.version or '5.x'} "
                    "(Tự động fallback từ Windows OCR — thiếu gói tiếng Việt)"
                ),
                executable_path=fb_status.executable_path,
                tessdata_dir=fb_status.tessdata_dir,
                available_languages=list(fb_status.available_languages),
                has_vie=fb_status.has_vie,
                has_eng=fb_status.has_eng,
                missing_requirements=[],
                error_message=None,
                install_guidance=p_status.install_guidance,
            )

        combined_missing = list(
            dict.fromkeys(p_status.missing_requirements + fb_status.missing_requirements)
        )
        return OcrRuntimeStatus(
            engine_name=self.engine_name,
            is_installed=bool(p_status.is_installed or fb_status.is_installed),
            is_ready=False,
            version=fb_status.version or p_status.version,
            executable_path=fb_status.executable_path,
            tessdata_dir=fb_status.tessdata_dir,
            available_languages=list(fb_status.available_languages),
            has_vie=bool(p_status.has_vie or fb_status.has_vie),
            has_eng=bool(p_status.has_eng or fb_status.has_eng),
            missing_requirements=combined_missing,
            error_message=fb_status.error_message or p_status.error_message,
            install_guidance=fb_status.install_guidance or p_status.install_guidance,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return self.primary.is_available(language) or self.fallback.is_available(language)

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie+eng",
        *,
        psm: int = 6,
        single_thread: bool = False,
        prefer_english: bool = False,
        cancellation_token: Any | None = None,
    ) -> OcrPageResult:
        eff_language = language
        if prefer_english and self.primary.is_available("eng"):
            eff_language = "eng"
        if self.primary.is_available(eff_language):
            try:
                res = self.primary.ocr_image(
                    image_bytes,
                    page_number=page_number,
                    language=eff_language,
                    psm=psm,
                    single_thread=single_thread,
                    cancellation_token=cancellation_token,
                )
                if res.status in (OcrStatus.SUCCESS, OcrStatus.CANCELLED):
                    return res
                logger.warning(
                    "WinRT OCR thất bại ở trang %d (%s), fallback sang Tesseract 5.",
                    page_number,
                    res.error_message or res.status.value,
                )
            except Exception as exc:
                logger.warning(
                    "WinRT OCR gặp ngoại lệ ở trang %d (%s), fallback sang Tesseract 5.",
                    page_number,
                    exc,
                )

        return self.fallback.ocr_image(
            image_bytes,
            page_number=page_number,
            language=language,
            psm=psm,
            single_thread=single_thread,
            cancellation_token=cancellation_token,
        )


def create_winrt_ocr_engine(ocr_config: OcrConfig | None = None) -> WinRtOcrEngine:
    cfg = ocr_config or OcrConfig()
    return WinRtOcrEngine(timeout_seconds=cfg.timeout_seconds)


def create_auto_ocr_engine(ocr_config: OcrConfig | None = None) -> AutoOcrEngine:
    cfg = ocr_config or OcrConfig()
    return AutoOcrEngine(
        winrt_engine=create_winrt_ocr_engine(cfg),
        tesseract_engine=create_default_tesseract_engine(cfg),
        default_language=cfg.language,
    )
