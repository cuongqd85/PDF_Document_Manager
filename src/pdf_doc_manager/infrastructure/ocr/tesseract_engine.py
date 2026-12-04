"""Offline Tesseract OCR 5 adapter with installation, language, and TSV diagnostics."""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from pdf_doc_manager.config import OcrConfig, detect_resource_root
from pdf_doc_manager.domain.enums import OcrStatus
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrPageResult,
    OcrRuntimeStatus,
    PageTextBlock,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("ocr.tesseract")

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_VERSION_RE = re.compile(r"tesseract\s+v?([0-9]+(?:\.[0-9]+)*)", re.IGNORECASE)
HARD_MAX_TIMEOUT_SECONDS = 15


def build_tesseract_install_guidance() -> str:
    """Return clear Windows offline setup instructions when Tesseract or traineddata is missing."""
    return (
        "Tesseract OCR 5 hoặc gói ngôn ngữ tiếng Việt (vie.traineddata) chưa sẵn sàng.\n"
        "Phương án cài đặt khuyến nghị trên Windows:\n"
        "1. Cài Tesseract OCR 5 (64-bit) từ UB-Mannheim tại "
        "C:\\Program Files\\Tesseract-OCR\\ hoặc đặt bản portable tại resources\\tesseract\\.\n"
        "2. Khi cài đặt, chọn thêm gói ngôn ngữ Vietnamese (vie) và English (eng), "
        "hoặc chép vie.traineddata & eng.traineddata vào thư mục tessdata.\n"
        "3. Có thể chỉ định đường dẫn trực tiếp trong config.json (ocr.tesseract_cmd và ocr.tessdata_dir)."
    )


class TesseractOcrEngine:
    """Offline IOcrEngine adapter invoking local Tesseract 5 CLI via stdin/stdout."""

    _GLOBAL_STATUS_LOCK = threading.RLock()
    _GLOBAL_STATUS_CACHE: dict[tuple[str | None, str | None, str], OcrRuntimeStatus] = {}
    _OCR_SEMAPHORE_LOCK = threading.RLock()
    _MAX_CONCURRENT_OCR: int = max(1, min(3, (os.cpu_count() or 4) // 2 or 2))
    _OCR_SEMAPHORE = threading.BoundedSemaphore(_MAX_CONCURRENT_OCR)
    _ACTIVE_PROCS_LOCK = threading.RLock()
    _ACTIVE_PROCS: set[subprocess.Popen[bytes]] = set()

    @classmethod
    def kill_all_active_processes(cls) -> int:
        """Force-terminate any running Tesseract subprocesses launched by this engine."""
        killed = 0
        with cls._ACTIVE_PROCS_LOCK:
            procs = list(cls._ACTIVE_PROCS)
        for proc in procs:
            try:
                if proc.poll() is None:
                    proc.kill()
                    killed += 1
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        return killed

    def __init__(
        self,
        *,
        tesseract_cmd: str | None = None,
        tessdata_dir: str | None = None,
        timeout_seconds: int = HARD_MAX_TIMEOUT_SECONDS,
    ) -> None:
        self.configured_cmd = tesseract_cmd
        self.configured_tessdata_dir = tessdata_dir
        self.timeout_seconds = max(5, min(int(timeout_seconds), HARD_MAX_TIMEOUT_SECONDS))
        self._lock = threading.RLock()
        self._status_cache_key: tuple[str | None, str | None, str] | None = None
        self._cached_status: OcrRuntimeStatus | None = None

    @classmethod
    def get_max_concurrent_ocr(cls) -> int:
        """Return active process-wide maximum concurrent Tesseract OCR worker bound (<= 4)."""
        with cls._OCR_SEMAPHORE_LOCK:
            return cls._MAX_CONCURRENT_OCR

    @classmethod
    def set_max_concurrent_ocr(cls, limit: int) -> int:
        """Update process-wide Tesseract OCR concurrency limit safely (clamped to [1, 4])."""
        bounded = max(1, min(4, int(limit)))
        with cls._OCR_SEMAPHORE_LOCK:
            cls._MAX_CONCURRENT_OCR = bounded
            cls._OCR_SEMAPHORE = threading.BoundedSemaphore(bounded)
            return bounded

    @classmethod
    def clear_status_cache(cls) -> None:
        """Clear the process-wide cached Tesseract availability diagnostics."""
        with cls._GLOBAL_STATUS_LOCK:
            cls._GLOBAL_STATUS_CACHE.clear()

    def _has_instance_overrides(self) -> bool:
        inst_dict = getattr(self, "__dict__", {})
        return any(
            name in inst_dict
            for name in (
                "_run_subprocess",
                "_resolve_executable",
                "_resolve_tessdata_dir",
                "_query_version",
                "_query_languages",
            )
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

    @property
    def engine_name(self) -> str:
        return "tesseract"

    def _resolve_executable(self) -> Path | None:
        candidates: list[Path] = []
        if self.configured_cmd:
            candidates.append(Path(self.configured_cmd))

        bundled = detect_resource_root() / "tesseract" / "tesseract.exe"
        candidates.append(bundled)

        which_cmd = shutil.which("tesseract")
        if which_cmd:
            candidates.append(Path(which_cmd))

        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA", "")
            candidates.extend(
                [
                    Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
                    Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
                    Path(local_app) / "Programs" / "Tesseract-OCR" / "tesseract.exe"
                    if local_app
                    else Path("tesseract.exe"),
                    Path(local_app) / "Tesseract-OCR" / "tesseract.exe"
                    if local_app
                    else Path("tesseract.exe"),
                ]
            )

        for candidate in candidates:
            if candidate and candidate.is_file():
                return candidate.resolve()
        return None

    def _resolve_tessdata_dir(self, exe_path: Path | None) -> Path | None:
        candidates: list[Path] = []
        if self.configured_tessdata_dir:
            candidates.append(Path(self.configured_tessdata_dir))
        env_prefix = os.environ.get("TESSDATA_PREFIX", "").strip()
        if env_prefix:
            candidates.append(Path(env_prefix))
        bundled_tessdata = detect_resource_root() / "tesseract" / "tessdata"
        candidates.append(bundled_tessdata)
        if exe_path is not None:
            candidates.append(exe_path.parent / "tessdata")

        for cand in candidates:
            if cand.is_dir():
                return cand.resolve()
        return None

    @staticmethod
    def _run_subprocess(
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[bytes]:
        kwargs: dict[str, object] = {
            "input": input_bytes,
            "capture_output": True,
            "timeout": timeout,
            "check": False,
        }
        if os.name == "nt" and _CREATE_NO_WINDOW:
            kwargs["creationflags"] = _CREATE_NO_WINDOW
        return subprocess.run(args, **kwargs)  # type: ignore[arg-type]

    @staticmethod
    def _token_should_stop(cancellation_token: Any | None) -> bool:
        if cancellation_token is None:
            return False
        fn = getattr(cancellation_token, "should_stop", None)
        if callable(fn):
            return bool(fn())
        fn_cancel = getattr(cancellation_token, "is_cancelled", None)
        return bool(fn_cancel()) if callable(fn_cancel) else False

    def _run_ocr_subprocess(
        self,
        args: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 30,
        single_thread: bool = False,
        cancellation_token: Any | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        sem = self._OCR_SEMAPHORE
        acquired = False
        while not acquired:
            if self._token_should_stop(cancellation_token):
                return subprocess.CompletedProcess(args, -1, b"", b"CANCELLED")
            acquired = sem.acquire(timeout=0.05)

        try:
            if self._token_should_stop(cancellation_token):
                return subprocess.CompletedProcess(args, -1, b"", b"CANCELLED")

            # Honor monkeypatched _run_subprocess in tests without changing its signature
            if "_run_subprocess" in getattr(self, "__dict__", {}):
                return self._run_subprocess(args, input_bytes=input_bytes, timeout=timeout)

            env = None
            if single_thread:
                env = os.environ.copy()
                env["OMP_THREAD_LIMIT"] = "1"
            kwargs: dict[str, object] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
            }
            if env is not None:
                kwargs["env"] = env
            if os.name == "nt" and _CREATE_NO_WINDOW:
                kwargs["creationflags"] = _CREATE_NO_WINDOW

            proc = subprocess.Popen(args, **kwargs)  # type: ignore[arg-type,call-overload]
            with self._ACTIVE_PROCS_LOCK:
                self._ACTIVE_PROCS.add(proc)
            reg_fn = getattr(cancellation_token, "register_process", None)
            if callable(reg_fn):
                reg_fn(proc)
            try:
                if self._token_should_stop(cancellation_token):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    return subprocess.CompletedProcess(args, -1, b"", b"CANCELLED")

                try:
                    stdout, stderr = proc.communicate(input=input_bytes, timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    raise
                except (BrokenPipeError, OSError):
                    if self._token_should_stop(cancellation_token):
                        return subprocess.CompletedProcess(args, -1, b"", b"CANCELLED")
                    raise
                return subprocess.CompletedProcess(
                    args,
                    int(proc.returncode or 0),
                    stdout or b"",
                    stderr or b"",
                )
            finally:
                with self._ACTIVE_PROCS_LOCK:
                    self._ACTIVE_PROCS.discard(proc)
                unreg_fn = getattr(cancellation_token, "unregister_process", None)
                if callable(unreg_fn):
                    unreg_fn(proc)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
        finally:
            sem.release()

    def _query_version(self, exe_path: Path) -> str | None:
        try:
            proc = self._run_subprocess([str(exe_path), "--version"], timeout=10)
            output = proc.stdout.decode("utf-8", errors="replace") or proc.stderr.decode(
                "utf-8", errors="replace"
            )
            match = _VERSION_RE.search(output)
            if match:
                return match.group(1)
            first_line = output.strip().splitlines()[0] if output.strip() else ""
            return first_line or None
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Không đọc được phiên bản Tesseract: %s", exc)
            return None

    def _query_languages(
        self, exe_path: Path, tessdata_dir: Path | None
    ) -> list[str]:
        langs: set[str] = set()
        if tessdata_dir and tessdata_dir.is_dir():
            for td in tessdata_dir.glob("*.traineddata"):
                langs.add(td.stem)

        cmd = [str(exe_path)]
        if tessdata_dir is not None:
            cmd.extend(["--tessdata-dir", str(tessdata_dir)])
        cmd.append("--list-langs")

        try:
            proc = self._run_subprocess(cmd, timeout=10)
            if proc.returncode == 0:
                lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
                for line in lines:
                    cleaned = line.strip()
                    if not cleaned or cleaned.lower().startswith("list of available"):
                        continue
                    langs.add(cleaned)
        except (OSError, subprocess.SubprocessError):
            pass

        return sorted(langs)

    def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
        """Inspect Tesseract installation, version, and vie/eng traineddata availability."""
        env_prefix = os.environ.get("TESSDATA_PREFIX", "").strip()
        cache_key = (self.configured_cmd, self.configured_tessdata_dir, env_prefix)
        use_instance_only = self._has_instance_overrides()

        if use_instance_only:
            with self._lock:
                if (
                    not force_refresh
                    and self._cached_status is not None
                    and self._status_cache_key == cache_key
                ):
                    return self._clone_status(self._cached_status)
                res = self._probe_status()
                self._status_cache_key = cache_key
                self._cached_status = res
                return self._clone_status(res)

        with self._GLOBAL_STATUS_LOCK:
            if not force_refresh:
                global_hit = self._GLOBAL_STATUS_CACHE.get(cache_key)
                if global_hit is not None:
                    with self._lock:
                        self._status_cache_key = cache_key
                        self._cached_status = global_hit
                    return self._clone_status(global_hit)
            res = self._probe_status()
            self._GLOBAL_STATUS_CACHE[cache_key] = res

        with self._lock:
            self._status_cache_key = cache_key
            self._cached_status = res
        return self._clone_status(res)

    def _probe_status(self) -> OcrRuntimeStatus:
        exe_path = self._resolve_executable()
        if exe_path is None:
            return OcrRuntimeStatus(
                engine_name=self.engine_name,
                is_installed=False,
                is_ready=False,
                missing_requirements=["tesseract.exe", "vie.traineddata", "eng.traineddata"],
                error_message="Không tìm thấy Tesseract OCR trên máy.",
                install_guidance=build_tesseract_install_guidance(),
            )

        tessdata_dir = self._resolve_tessdata_dir(exe_path)
        version = self._query_version(exe_path)
        languages = self._query_languages(exe_path, tessdata_dir)
        has_vie = "vie" in languages
        has_eng = "eng" in languages

        missing: list[str] = []
        if tessdata_dir is None:
            missing.append("tessdata directory")
        if not has_vie:
            missing.append("vie.traineddata")
        if not has_eng:
            missing.append("eng.traineddata")

        # Require at least Vietnamese traineddata (and ideally English too) for ready status
        is_ready = bool(version is not None and has_vie and has_eng)
        error_msg = None
        guidance = None
        if not is_ready:
            error_msg = f"Thiếu thành phần OCR: {', '.join(missing) or 'tesseract version check failed'}."
            guidance = build_tesseract_install_guidance()

        return OcrRuntimeStatus(
            engine_name=self.engine_name,
            is_installed=True,
            is_ready=is_ready,
            version=version,
            executable_path=str(exe_path),
            tessdata_dir=str(tessdata_dir) if tessdata_dir else None,
            available_languages=languages,
            has_vie=has_vie,
            has_eng=has_eng,
            missing_requirements=missing,
            error_message=error_msg,
            install_guidance=guidance,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        """Return True only when Tesseract and all requested languages are present."""
        status = self.check_status()
        if not status.is_installed or status.version is None:
            return False
        required = [part.strip() for part in language.split("+") if part.strip()]
        if not required:
            return status.is_ready
        avail = set(status.available_languages)
        return all(lang in avail for lang in required)

    @staticmethod
    def _parse_tsv_output(
        tsv_text: str,
        *,
        image_width: float | None = None,
        image_height: float | None = None,
    ) -> tuple[str, float, list[PageTextBlock]]:
        """Reconstruct verbatim lines and positioned word blocks from Tesseract TSV."""
        reader = csv.DictReader(io.StringIO(tsv_text), delimiter="\t")
        lines_map: dict[tuple[int, int, int], list[str]] = {}
        blocks: list[PageTextBlock] = []
        confidences: list[float] = []

        for row in reader:
            word = (row.get("text") or "").strip()
            if not word:
                continue
            try:
                conf_raw = float(row.get("conf", "-1"))
            except ValueError:
                conf_raw = -1.0

            conf_norm = max(0.0, min(1.0, conf_raw / 100.0)) if conf_raw >= 0 else 0.0
            if conf_raw >= 0:
                confidences.append(conf_norm)

            try:
                block_num = int(row.get("block_num", "0"))
                par_num = int(row.get("par_num", "0"))
                line_num = int(row.get("line_num", "0"))
                left = float(row.get("left", "0"))
                top = float(row.get("top", "0"))
                width = float(row.get("width", "0"))
                height = float(row.get("height", "0"))
            except ValueError:
                block_num, par_num, line_num = 0, 0, 0
                left = top = width = height = 0.0

            key = (block_num, par_num, line_num)
            lines_map.setdefault(key, []).append(word)
            blocks.append(
                PageTextBlock(
                    text=word,
                    bbox=BoundingBox(
                        x0=left,
                        y0=top,
                        x1=left + width,
                        y1=top + height,
                        page_width=image_width,
                        page_height=image_height,
                    ),
                    confidence=round(conf_norm, 4),
                )
            )

        reconstructed_lines = [" ".join(words) for _, words in sorted(lines_map.items())]
        full_text = "\n".join(reconstructed_lines)
        mean_conf = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        return full_text, mean_conf, blocks

    @staticmethod
    def _extract_png_dimensions(image_bytes: bytes) -> tuple[float | None, float | None]:
        """Fast PNG IHDR dimension inspection without extra heavy imports."""
        if len(image_bytes) >= 24 and image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            w = int.from_bytes(image_bytes[16:20], "big")
            h = int.from_bytes(image_bytes[20:24], "big")
            if w > 0 and h > 0:
                return float(w), float(h)
        return None, None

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
        """Execute offline Tesseract OCR on PNG/image bytes and return traceable output."""
        started = time.perf_counter()
        if self._token_should_stop(cancellation_token):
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
        required = [part.strip() for part in language.split("+") if part.strip()]
        avail = set(status.available_languages)
        missing_langs = [lang for lang in required if lang not in avail]

        if not status.is_installed or status.executable_path is None or missing_langs:
            reasons = list(status.missing_requirements)
            for ml in missing_langs:
                entry = f"{ml}.traineddata"
                if entry not in reasons:
                    reasons.append(entry)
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
                    f"OCR Engine chưa sẵn sàng ({', '.join(reasons) or 'thiếu thành phần'}). "
                    "Không thể thực hiện OCR."
                ),
            )

        cmd = [
            status.executable_path,
            "stdin",
            "stdout",
            "--psm",
            str(int(psm)),
            "-l",
            language,
        ]
        if status.tessdata_dir:
            cmd.extend(["--tessdata-dir", status.tessdata_dir])
        cmd.append("tsv")

        img_w, img_h = self._extract_png_dimensions(image_bytes)
        use_single_thread = single_thread or (
            img_w is not None and img_h is not None and (img_w * img_h) < 3_500_000
        )

        effective_timeout = max(1, min(int(self.timeout_seconds), HARD_MAX_TIMEOUT_SECONDS))

        try:
            proc = self._run_ocr_subprocess(
                cmd,
                input_bytes=image_bytes,
                timeout=effective_timeout,
                single_thread=use_single_thread,
                cancellation_token=cancellation_token,
            )
        except subprocess.TimeoutExpired:
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.FAILED,
                error_message=f"Tesseract timeout sau {effective_timeout} giây.",
            )
        except OSError as exc:
            if self._token_should_stop(cancellation_token):
                return OcrPageResult(
                    page_number=page_number,
                    text="",
                    mean_confidence=0.0,
                    engine_name=self.engine_name,
                    engine_version=status.version or "",
                    language=language,
                    processing_ms=int((time.perf_counter() - started) * 1000),
                    status=OcrStatus.CANCELLED,
                    error_message="Tác vụ OCR đã bị hủy hoặc tạm dừng.",
                )
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=int((time.perf_counter() - started) * 1000),
                status=OcrStatus.FAILED,
                error_message=f"Lỗi thực thi Tesseract: {exc}",
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if self._token_should_stop(cancellation_token):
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
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            return OcrPageResult(
                page_number=page_number,
                text="",
                mean_confidence=0.0,
                engine_name=self.engine_name,
                engine_version=status.version or "",
                language=language,
                processing_ms=elapsed_ms,
                status=OcrStatus.FAILED,
                error_message=f"Tesseract trả về mã lỗi {proc.returncode}: {err}",
            )

        tsv_text = proc.stdout.decode("utf-8", errors="replace")
        text, mean_conf, blocks = self._parse_tsv_output(
            tsv_text, image_width=img_w, image_height=img_h
        )
        return OcrPageResult(
            page_number=page_number,
            text=text,
            mean_confidence=mean_conf,
            blocks=blocks,
            engine_name=self.engine_name,
            engine_version=status.version or "",
            language=language,
            processing_ms=elapsed_ms,
            status=OcrStatus.SUCCESS,
        )


def create_default_tesseract_engine(ocr_config: OcrConfig | None = None) -> TesseractOcrEngine:
    cfg = ocr_config or OcrConfig()
    return TesseractOcrEngine(
        tesseract_cmd=cfg.tesseract_cmd,
        tessdata_dir=cfg.tessdata_dir,
        timeout_seconds=cfg.timeout_seconds,
    )
