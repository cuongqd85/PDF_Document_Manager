"""Independent offline quality & speed audit script for a Google Drive or local PDF folder.

Uses an isolated temporary directory and temporary SQLite database. Never modifies source PDFs
or the user's main application database.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

# Ensure src/ is importable when run directly via `python scripts/audit_folder_quality.py`
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AiConfig, AppConfig, parse_api_keys
from pdf_doc_manager.domain.enums import (
    OcrMode,
    PdfType,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_blank_doc_number_suffix,
)
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker

DEFAULT_DRIVE_URL = "https://drive.google.com/drive/folders/1f4MqASVDrKh-FtEVfHQmf7OzRScN3Z8A"
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def extract_folder_id(drive_url_or_id: str) -> str:
    raw = (drive_url_or_id or "").strip()
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", raw)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([A-Za-z0-9_-]{10,})", raw)
    if m2:
        return m2.group(1)
    return raw


def sanitize_filename(name: str) -> str:
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", (name or "").strip()).strip(". ")
    return cleaned or "unnamed.pdf"


@dataclass(slots=True)
class DrivePdfItem:
    file_id: str
    name: str
    rel_dir: str = ""


def list_public_drive_pdfs_recursive(
    folder_id: str,
    rel_dir: str = "",
    *,
    visited: set[str] | None = None,
) -> tuple[list[DrivePdfItem], dict[str, int]]:
    """Crawl public Google Drive embeddedfolderview recursively (avoids 50-item JS pagination cap)."""
    visited = visited if visited is not None else set()
    if folder_id in visited:
        return [], {"folders": 0, "non_pdfs": 0}
    visited.add(folder_id)

    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}#list"
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", errors="replace")

    entries = re.findall(
        r'id="entry-([A-Za-z0-9_-]{10,})".*?href="([^"]+)".*?class="flip-entry-title">([^<]+)<',
        body,
        re.S,
    )
    pdfs: list[DrivePdfItem] = []
    stats = {"folders": 1, "non_pdfs": 0}
    subfolders: list[tuple[str, str]] = []

    for item_id, href, raw_title in entries:
        title = html_lib.unescape(raw_title).strip()
        if "/folders/" in href:
            subfolders.append((item_id, title))
        elif title.lower().endswith(".pdf"):
            pdfs.append(DrivePdfItem(file_id=item_id, name=title, rel_dir=rel_dir))
        else:
            stats["non_pdfs"] += 1

    for sub_id, sub_name in subfolders:
        sub_rel = str(Path(rel_dir) / sanitize_filename(sub_name)) if rel_dir else sanitize_filename(sub_name)
        sub_pdfs, sub_stats = list_public_drive_pdfs_recursive(
            sub_id, sub_rel, visited=visited
        )
        pdfs.extend(sub_pdfs)
        stats["folders"] += sub_stats["folders"]
        stats["non_pdfs"] += sub_stats["non_pdfs"]

    return pdfs, stats


def _download_single_drive_pdf(item: DrivePdfItem, dest_root: Path) -> tuple[DrivePdfItem, Path | None, str | None]:
    target_dir = dest_root / item.rel_dir if item.rel_dir else dest_root
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = sanitize_filename(item.name)
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"
    dest_path = target_dir / safe_name
    if dest_path.exists():
        stem = dest_path.stem
        dest_path = target_dir / f"{stem}_{item.file_id[:6]}.pdf"

    urls = [
        f"https://drive.usercontent.google.com/download?id={item.file_id}&export=download&confirm=t",
        f"https://drive.google.com/uc?export=download&id={item.file_id}&confirm=t",
    ]
    last_err = ""
    for attempt in range(3):
        url = urls[min(attempt, len(urls) - 1)]
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if data[:5] == b"%PDF-" or b"%PDF-" in data[:1024]:
                dest_path.write_bytes(data)
                return item, dest_path, None
            # Handle Google Drive virus-scan confirmation token HTML if ever encountered
            text_head = data[:4096].decode("utf-8", errors="ignore")
            m_uuid = re.search(r'name="uuid"\s+value="([^"]+)"', text_head)
            if m_uuid:
                confirm_url = (
                    f"https://drive.usercontent.google.com/download?id={item.file_id}"
                    f"&export=download&confirm=t&uuid={m_uuid.group(1)}"
                )
                req2 = urllib.request.Request(confirm_url, headers={"User-Agent": _USER_AGENT})
                with urllib.request.urlopen(req2, timeout=60) as resp2:
                    data2 = resp2.read()
                if data2[:5] == b"%PDF-" or b"%PDF-" in data2[:1024]:
                    dest_path.write_bytes(data2)
                    return item, dest_path, None
            last_err = f"Non-PDF payload ({len(data)} bytes)"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = str(exc)
        time.sleep(0.6 * (attempt + 1))

    return item, None, last_err or "Download failed"


def download_public_drive_folder(
    folder_id: str,
    dest_root: Path,
    *,
    max_workers: int = 6,
) -> tuple[list[Path], list[dict[str, str]], dict[str, int]]:
    pdfs, crawl_stats = list_public_drive_pdfs_recursive(folder_id)
    downloaded: list[Path] = []
    errors: list[dict[str, str]] = []

    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [pool.submit(_download_single_drive_pdf, item, dest_root) for item in pdfs]
        for fut in as_completed(futs):
            item, path, err = fut.result()
            if path is not None:
                downloaded.append(path)
            else:
                errors.append(
                    {
                        "file_id": item.file_id,
                        "name": item.name,
                        "rel_dir": item.rel_dir,
                        "error": err or "unknown",
                    }
                )
    crawl_stats["listed_pdfs"] = len(pdfs)
    crawl_stats["downloaded_pdfs"] = len(downloaded)
    crawl_stats["download_errors"] = len(errors)
    return sorted(downloaded), errors, crawl_stats


@dataclass(slots=True)
class FileAuditRecord:
    document_id: int
    file_name: str
    relative_path: str
    page_count: int
    pdf_type: str
    initial_text_quality: str
    had_blank_doc_number_placeholder: bool
    category: str
    elapsed_s: float
    ocr_pages_count: int
    stopped_early_ocr: bool
    attachment_kind: str
    review_status: str
    overall_confidence: float
    doc_number: str | None
    doc_number_normalized: str | None
    issue_date: str | None
    doc_type: str | None
    issuer_name: str | None
    summary: str | None
    recipients_to: str | None
    signer_name: str | None
    signer_title: str | None
    document_group: str | None
    review_reasons: list[str] = field(default_factory=list)
    error_message: str | None = None
    processing_engine: str = ""
    used_ai: bool = False


def _classify_bucket(
    *,
    pdf_type: PdfType,
    initial_tq: str,
    review_status: str,
    ocr_pages_count: int,
    had_error: bool,
    used_ai: bool = False,
) -> str:
    if had_error or pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
        return "ENCRYPTED_OR_ERROR"
    if review_status == ReviewStatus.SKIPPED_NON_TEXT.value:
        return "SKIPPED_NON_TEXT"
    if used_ai:
        return "AI_VISION_TIER2"
    if initial_tq == TextQualityStatus.ENCODING_ERROR.value:
        return "CORRUPT_FONT_FALLBACK_OCR"
    if pdf_type == PdfType.TEXT and ocr_pages_count == 0 and initial_tq == TextQualityStatus.GOOD.value:
        return "TEXT_FAST_PATH"
    return "SCAN_EARLY_STOP_OCR"


def _pct(num: int, den: int) -> float:
    return round((num / den) * 100.0, 1) if den > 0 else 0.0


def _esc_md(val: str | None, max_len: int = 80) -> str:
    if not val:
        return "—"
    s = " ".join(str(val).splitlines()).replace("|", "/")
    if len(s) > max_len:
        return s[: max_len - 1] + "…"
    return s


def build_markdown_report(
    source_desc: str,
    records: list[FileAuditRecord],
    *,
    scan_elapsed_s: float,
    extract_elapsed_s: float,
    total_elapsed_s: float,
    excel_path: Path,
    crawl_stats: dict[str, int] | None = None,
    download_errors: list[dict[str, str]] | None = None,
    ai_model_used: str | None = None,
) -> str:
    total = len(records)
    avg_s = (extract_elapsed_s / total) if total else 0.0
    total_avg_s = (total_elapsed_s / total) if total else 0.0

    bucket_defs = [
        ("TEXT_FAST_PATH", "PDF Text Layer (Tier 1 Fast Path)"),
        ("AI_VISION_TIER2", "Gemini Vision AI (Tier 2)"),
        ("SCAN_EARLY_STOP_OCR", "PDF Scan (Early-Stop / OCR Offline)"),
        ("CORRUPT_FONT_FALLBACK_OCR", "PDF Lỗi font fallback OCR (TCVN3/VNI)"),
        ("SKIPPED_NON_TEXT", "Phi văn bản bỏ qua sớm (SKIPPED_NON_TEXT)"),
        ("ENCRYPTED_OR_ERROR", "PDF lỗi / mã hóa / không đọc được"),
    ]

    admin_recs = [
        r
        for r in records
        if r.category not in ("SKIPPED_NON_TEXT", "ENCRYPTED_OR_ERROR")
    ]
    admin_n = len(admin_recs)

    early_stop_hits = sum(
        1 for r in records if r.category == "SCAN_EARLY_STOP_OCR" and r.stopped_early_ocr
    )
    scan_ge4 = sum(
        1 for r in records if r.category == "SCAN_EARLY_STOP_OCR" and r.page_count >= 4
    )
    blank_gap_recs = [r for r in records if r.had_blank_doc_number_placeholder]

    mode_label = f"AI HYBRID ({ai_model_used})" if ai_model_used else "OFFLINE (P1-A/P1-C)"
    lines: list[str] = []
    lines.append(f"# BÁO CÁO ĐÁNH GIÁ CHẤT LƯỢNG & TỐC ĐỘ PIPELINE ({mode_label}) — THƯ MỤC THỰC TẾ")
    lines.append("")
    lines.append("## 1. Thông tin chung & Hiệu năng tổng thể")
    lines.append(f"- **Nguồn dữ liệu:** `{source_desc}` (chạy hoàn toàn trên thư mục tạm & SQLite tạm độc lập, không chạm file gốc hay DB chính).")
    lines.append(f"- **File Excel kết quả:** `{excel_path}`")
    if crawl_stats:
        lines.append(
            f"- **Khám phá Drive:** {crawl_stats.get('folders', 1)} thư mục, "
            f"{crawl_stats.get('listed_pdfs', total)} file PDF (tải thành công {crawl_stats.get('downloaded_pdfs', total)}, "
            f"lỗi tải {crawl_stats.get('download_errors', 0)}), bỏ qua {crawl_stats.get('non_pdfs', 0)} file không phải PDF."
        )
    lines.append(f"- **Tổng số file PDF đã kiểm thử:** **{total}** (trong đó **{admin_n}** văn bản hành chính, **{sum(1 for r in records if r.category == 'SKIPPED_NON_TEXT')}** file phi văn bản, **{sum(1 for r in records if r.category == 'ENCRYPTED_OR_ERROR')}** file lỗi/mã hóa).")
    lines.append(f"- **Thời gian quét ScanService:** `{scan_elapsed_s:.2f}s`")
    lines.append(f"- **Thời gian trích xuất (OCR + Metadata):** `{extract_elapsed_s:.2f}s` (**{avg_s:.2f} giây/file**)")
    lines.append(f"- **Tổng thời gian toàn quy trình (Scan + Extract):** `{total_elapsed_s:.2f}s` (**{total_avg_s:.2f} giây/file**)")
    lines.append("")

    lines.append("## 2. Phân loại số lượng & thời gian theo từng nhóm xử lý")
    lines.append("| Nhóm xử lý | Số file | Tỷ lệ | Tổng thời gian (s) | Trung bình (s/file) | Tổng trang OCR |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for key, label in bucket_defs:
        grp = [r for r in records if r.category == key]
        cnt = len(grp)
        t_sum = sum(r.elapsed_s for r in grp)
        t_avg = (t_sum / cnt) if cnt else 0.0
        ocr_sum = sum(r.ocr_pages_count for r in grp)
        lines.append(
            f"| {label} | {cnt} | {_pct(cnt, total)}% | {t_sum:.2f} | {t_avg:.2f} | {ocr_sum} |"
        )
    lines.append("")
    lines.append(
        f"- **Smart Early-Stop OCR (>= 4 trang):** Có **{scan_ge4}** file PDF scan >= 4 trang; "
        f"kích hoạt dừng sớm (`stopped_early_ocr=True`) trên **{early_stop_hits}** file."
    )
    lines.append(
        f"- **Phát hiện mẫu trống số viết tay (`Số:   /KÝ-HIỆU`):** **{len(blank_gap_recs)}** file "
        f"(trích xuất lại được số văn bản trên **{sum(1 for r in blank_gap_recs if r.doc_number)}/{len(blank_gap_recs)}** file)."
    )
    lines.append("")

    lines.append("## 3. Tỷ lệ điền đủ các cột Metadata")
    lines.append("| Trường dữ liệu | Trên nhóm Văn bản hành chính (n=" + str(admin_n) + ") | Trên toàn bộ PDF (n=" + str(total) + ") |")
    lines.append("|---|---:|---:|")
    field_specs = [
        ("Số văn bản (`doc_number`)", lambda r: bool(r.doc_number)),
        ("Ngày ban hành (`issue_date`)", lambda r: bool(r.issue_date)),
        ("Loại văn bản (`doc_type`)", lambda r: bool(r.doc_type)),
        ("Cơ quan ban hành (`issuer_name`)", lambda r: bool(r.issuer_name)),
        ("Trích yếu (`summary`)", lambda r: bool(r.summary)),
        ("Kính gửi (`recipients_to`)", lambda r: bool(r.recipients_to)),
        ("Người ký (`signer_name`)", lambda r: bool(r.signer_name)),
        ("Chức vụ người ký (`signer_title`)", lambda r: bool(r.signer_title)),
    ]
    for label, pred in field_specs:
        c_admin = sum(1 for r in admin_recs if pred(r))
        c_all = sum(1 for r in records if pred(r))
        lines.append(
            f"| {label} | {c_admin}/{admin_n} (**{_pct(c_admin, admin_n)}%**) | {c_all}/{total} ({_pct(c_all, total)}%) |"
        )
    lines.append("")

    status_counts: dict[str, int] = {}
    for r in records:
        status_counts[r.review_status] = status_counts.get(r.review_status, 0) + 1
    lines.append("### Phân bố trạng thái rà soát (`review_status`)")
    for st, cnt in sorted(status_counts.items()):
        lines.append(f"- `{st}`: **{cnt}** file ({_pct(cnt, total)}%)")
    lines.append("")

    # 4. Spot-check: 12/BQLDAĐS-DA5, corrupt-font files, blank-doc-number files, and 2-level BQLDA/DA5 files
    lines.append("## 4. Kiểm tra trọng điểm: Công văn `12/BQLDAĐS-DA5`, lỗi font, viết tay & cơ quan 2 cấp")
    cv12_matches = [
        r
        for r in records
        if re.search(r"(?:^|[^0-9])12[^0-9].*(?:bqlda|da5|06[\.\-_]?01[\.\-_]?2026|20260106|260106)", r.file_name, re.I)
        or (r.doc_number_normalized and "12/BQLDA" in r.doc_number_normalized.upper())
        or (r.issue_date == "2026-01-06")
    ]
    if cv12_matches:
        lines.append("### 4.1. Kết quả kiểm tra công văn `12/BQLDAĐS-DA5`")
        for r in cv12_matches:
            lines.append(f"- **File:** `{r.relative_path}` ({r.page_count} trang | nhóm `{r.category}` | `{r.elapsed_s:.2f}s` | `initial_tq={r.initial_text_quality}`)")
            lines.append(
                f"  - Số VB: `{r.doc_number}` (`{r.doc_number_normalized}`) | Ngày: `{r.issue_date}` | Loại: `{r.doc_type}`"
            )
            lines.append(
                f"  - Cơ quan BH: `{r.issuer_name}` | Người ký: `{r.signer_name}` (`{r.signer_title}`)"
            )
            lines.append(
                f"  - Trích yếu: {_esc_md(r.summary, 140)}"
            )
            lines.append(
                f"  - Kính gửi: {_esc_md(r.recipients_to, 120)} | Trạng thái: `{r.review_status}` | Cảnh báo: `{r.review_reasons}`"
            )
    else:
        lines.append("- **Công văn `12/BQLDAĐS-DA5`:** Không tìm thấy file khớp tên/số/ngày `2026-01-06` trong thư mục Drive này.")
    lines.append("")

    corrupt_recs = [r for r in records if r.category == "CORRUPT_FONT_FALLBACK_OCR"]
    lines.append(f"### 4.2. Các file phát hiện text layer lỗi font tự động fallback OCR ({len(corrupt_recs)} file)")
    if corrupt_recs:
        lines.append("| File | Số VB | Ngày | Cơ quan ban hành | Người ký | Trạng thái | Thời gian (s) |")
        lines.append("|---|---|---|---|---|---|---:|")
        for r in corrupt_recs:
            lines.append(
                f"| `{_esc_md(r.file_name, 55)}` | {_esc_md(r.doc_number, 24)} | {_esc_md(r.issue_date, 12)} | "
                f"{_esc_md(r.issuer_name, 36)} | {_esc_md(r.signer_name, 24)} | `{r.review_status}` | {r.elapsed_s:.2f} |"
            )
    else:
        lines.append("- Không có file nào rơi vào nhóm `ENCODING_ERROR`.")
    lines.append("")

    bqlda_recs = [
        r
        for r in records
        if ("bqlda" in r.file_name.lower() or (r.doc_number_normalized and "BQLDA" in r.doc_number_normalized.upper()))
    ]
    lines.append(f"### 4.3. Kiểm tra quy tắc Cơ quan ban hành 2 cấp trên các file BQLDA ({len(bqlda_recs)} file)")
    if bqlda_recs:
        lines.append("| File | Nhóm | Số VB | Ngày | Cơ quan ban hành | Người ký | Trạng thái |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in bqlda_recs:
            lines.append(
                f"| `{_esc_md(r.file_name, 52)}` | `{r.category}` | {_esc_md(r.doc_number, 22)} | "
                f"{_esc_md(r.issue_date, 12)} | {_esc_md(r.issuer_name, 38)} | {_esc_md(r.signer_name, 22)} | `{r.review_status}` |"
            )
    else:
        lines.append("- Không có file BQLDA trong thư mục.")
    lines.append("")

    skipped_recs = [r for r in records if r.category == "SKIPPED_NON_TEXT"]
    lines.append(f"### 4.4. Các file Phi văn bản bỏ qua sớm từ Trang 1 ({len(skipped_recs)} file)")
    if skipped_recs:
        for r in skipped_recs:
            lines.append(
                f"- `{r.relative_path}` ({r.page_count} trang, OCR {r.ocr_pages_count} trang, `{r.elapsed_s:.2f}s`, `review_reasons={r.review_reasons}`)"
            )
    else:
        lines.append("- Không có file nào bị gắn nhãn `SKIPPED_NON_TEXT`.")
    lines.append("")

    # 5. Detailed list of REVIEW_REQUIRED or missing core fields
    flagged = [
        r
        for r in admin_recs
        if r.review_status in (ReviewStatus.REVIEW_REQUIRED.value, ReviewStatus.ERROR.value)
        or not r.doc_number
        or not r.issue_date
        or not r.issuer_name
        or not r.summary
    ]
    lines.append(f"## 5. Danh sách chi tiết các file cần kiểm tra (`REVIEW_REQUIRED`) hoặc còn thiếu trường cốt lõi ({len(flagged)}/{admin_n} file)")
    if flagged:
        lines.append("| # | File | Trang | Nhóm | Số VB | Ngày | Cơ quan BH | Người ký | Thiếu / Nguyên nhân (`review_reasons`) |")
        lines.append("|---:|---|---:|---|---|---|---|---|---|")
        for idx, r in enumerate(flagged, 1):
            missing: list[str] = []
            if not r.doc_number:
                missing.append("thiếu Số VB")
            if not r.issue_date:
                missing.append("thiếu Ngày")
            if not r.issuer_name:
                missing.append("thiếu Cơ quan")
            if not r.summary:
                missing.append("thiếu Trích yếu")
            if not r.signer_name:
                missing.append("thiếu Người ký")
            reason_parts = missing + [f"warn:{w}" for w in r.review_reasons]
            if r.error_message:
                reason_parts.append(f"err:{r.error_message}")
            reason_txt = "; ".join(reason_parts) or r.review_status
            lines.append(
                f"| {idx} | `{_esc_md(r.file_name, 46)}` | {r.page_count} | `{r.category}` | "
                f"{_esc_md(r.doc_number, 20)} | {_esc_md(r.issue_date, 12)} | "
                f"{_esc_md(r.issuer_name, 28)} | {_esc_md(r.signer_name, 20)} | {_esc_md(reason_txt, 90)} |"
            )
    else:
        lines.append("- Tất cả văn bản hành chính đều trích xuất đủ trường cốt lõi và không có cờ `REVIEW_REQUIRED`.")
    lines.append("")

    if download_errors:
        lines.append(f"## 6. Danh sách file tải lỗi từ Google Drive ({len(download_errors)} file)")
        for err in download_errors:
            lines.append(f"- `{err['rel_dir']}/{err['name']}` (id=`{err['file_id']}`): {err['error']}")
        lines.append("")

    return "\n".join(lines)


def _resolve_working_ai_client(
    api_keys: list[str],
    *,
    preferred_model: str = "auto",
    timeout_seconds: int = 45,
    request_delay_seconds: float = 2.0,
    multi_key_delay_seconds: float = 0.8,
) -> tuple[AiConfig, GeminiVisionClient]:
    """Run test_connection() and pick the first responsive Gemini model."""
    candidates = (
        [
            "gemini-3.5-flash",
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-2.5-flash",
            "gemini-flash-latest",
        ]
        if preferred_model.strip().lower() in ("", "auto")
        else [preferred_model.strip()]
    )
    errors: list[str] = []
    for model in candidates:
        ai_cfg = AiConfig(
            enabled=True,
            api_keys=list(api_keys),
            model=model,
            timeout_seconds=max(10, int(timeout_seconds)),
            request_delay_seconds=max(0.0, float(request_delay_seconds)),
            multi_key_delay_seconds=max(0.0, float(multi_key_delay_seconds)),
            header_crop_ratio=0.45,
            footer_crop_ratio=0.45,
            render_dpi=200,
            max_width_px=1600,
        )
        client = GeminiVisionClient(ai_cfg, max_429_retries=2)
        status = client.test_connection()
        print(f"      [AI Check] model={model:<24s} -> ok={status.ok} | {status.message}", flush=True)
        if status.ok:
            return ai_cfg, client
        errors.append(f"{model}: {status.message}")
    raise RuntimeError("Không kết nối được Gemini API trên mọi model thử nghiệm: " + " ; ".join(errors))


def run_audit(
    *,
    drive_url: str | None,
    local_dir: Path | None,
    excel_out: Path,
    report_out: Path,
    json_out: Path,
    keep_temp: bool = False,
    enable_ai: bool = False,
    ai_model: str = "auto",
    ai_delay: float = 1.5,
    ai_timeout: int = 45,
    ocr_engine_name: str = "auto",
    workers: int = 0,
) -> dict[str, Any]:
    import threading

    tmp_root = Path(tempfile.gettempdir()) / f"pdfdm_audit_{os.getpid()}_{int(time.time())}"
    tmp_root.mkdir(parents=True, exist_ok=True)
    crawl_stats: dict[str, int] | None = None
    download_errors: list[dict[str, str]] = []
    ai_cfg_active: AiConfig | None = None
    ai_client_active: GeminiVisionClient | None = None

    try:
        if enable_ai:
            env_keys = parse_api_keys(os.environ.get("GEMINI_API_KEY", ""))
            if not env_keys:
                raise RuntimeError(
                    "Đã bật --enable-ai nhưng chưa thiết lập biến môi trường GEMINI_API_KEY."
                )
            print(f"[0/4] Đang kiểm tra kết nối Gemini Vision API ({len(env_keys)} key từ GEMINI_API_KEY)...", flush=True)
            ai_cfg_active, ai_client_active = _resolve_working_ai_client(
                env_keys,
                preferred_model=ai_model,
                timeout_seconds=ai_timeout,
                request_delay_seconds=ai_delay,
                multi_key_delay_seconds=0.8,
            )

        if local_dir is not None:
            docs_dir = local_dir.expanduser().resolve()
            if not docs_dir.is_dir():
                raise FileNotFoundError(f"Không tìm thấy thư mục cục bộ: {docs_dir}")
            source_desc = str(docs_dir)
        else:
            folder_id = extract_folder_id(drive_url or DEFAULT_DRIVE_URL)
            docs_dir = tmp_root / "docs"
            docs_dir.mkdir(parents=True, exist_ok=True)
            source_desc = f"https://drive.google.com/drive/folders/{folder_id}"
            print(f"[1/4] Đang tải các file PDF từ Google Drive folder {folder_id}...", flush=True)
            t_dl = time.perf_counter()
            downloaded, download_errors, crawl_stats = download_public_drive_folder(
                folder_id, docs_dir
            )
            dl_s = time.perf_counter() - t_dl
            print(
                f"      Đã tải {len(downloaded)}/{crawl_stats['listed_pdfs']} PDF "
                f"(lỗi: {len(download_errors)}) trong {dl_s:.1f}s.",
                flush=True,
            )
            if not downloaded:
                raise RuntimeError("Không tải được file PDF nào từ thư mục Google Drive.")

        cfg = AppConfig.create(base_dir=tmp_root / "app", portable=False)
        cfg.logging.console_output = False
        cfg.ocr.engine = (ocr_engine_name or "auto").strip().lower()
        cfg.ocr.smart_early_stop_ocr = True
        if ai_cfg_active is not None:
            cfg.ai = ai_cfg_active
        else:
            cfg.ai.enabled = False
        cfg.ensure_directories()

        db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
        db.initialize()
        try:
            pdf_engine = create_pdf_engine(cfg.pdf_engine.preferred_engine)
            ocr_engine = OcrEngineFactory.create(cfg.ocr)
            tq_checker = TextQualityChecker()

            print("[2/4] Đang quét thư mục (ScanService)...", flush=True)
            t_scan0 = time.perf_counter()
            scan_job = ScanService(db, pdf_engine=pdf_engine).scan_folder_path(
                docs_dir, defer_fts_sync=True
            )
            scan_elapsed_s = time.perf_counter() - t_scan0
            print(
                f"      Scan xong {scan_job.total_files} PDF trong {scan_elapsed_s:.2f}s.",
                flush=True,
            )

            repo = DocumentRepository(db)
            docs = sorted(
                repo.list_by_folder(scan_job.folder_id),  # type: ignore[arg-type]
                key=lambda d: d.relative_path.lower(),
            )
            ext_svc = ExtractionService(db)
            preloaded_ctx = ext_svc.load_folder_extraction_context(scan_job.folder_id)  # type: ignore[arg-type]

            if workers > 0:
                eff_workers = workers
            elif ai_client_active is not None:
                eff_workers = ai_client_active.recommended_workers()
            else:
                eff_workers = max(1, min(int(cfg.ocr.max_workers), 3))

            mode_tag = f"AI Hybrid ({cfg.ai.model})" if ai_client_active is not None else f"Offline ({cfg.ocr.engine})"
            print(
                f"[3/4] Đang trích xuất {mode_tag} trên {len(docs)} PDF (workers={eff_workers})...",
                flush=True,
            )

            print_lock = threading.Lock()
            completed_counter = {"n": 0}

            def _process_one(item_tuple: tuple[int, Any]) -> tuple[int, FileAuditRecord]:
                orig_idx, doc = item_tuple
                assert doc.id is not None
                worker_ext = ExtractionService(db)
                pages_before = repo.get_pages(doc.id)
                p1_raw = pages_before[0].raw_text if pages_before else ""
                init_tq_rep = tq_checker.evaluate_text(p1_raw, page_count=1)
                had_blank_ph = extract_blank_doc_number_suffix(p1_raw) is not None

                t0 = time.perf_counter()
                err_msg: str | None = None
                ocr_pages_cnt = 0
                stopped_early = False
                attach_kind = "NONE"

                if doc.pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
                    err_msg = f"PDF trạng thái {doc.pdf_type.value}"
                    res = None
                else:
                    try:
                        res, ocr_run = worker_ext.extract_document_with_main_doc_ocr(
                            doc.id,
                            ocr_config=cfg.ocr,
                            ai_config=cfg.ai,
                            ai_client=ai_client_active,
                            pdf_engine=pdf_engine,
                            ocr_engine=ocr_engine,
                            ocr_mode=OcrMode.AUTO,
                            _preloaded_context=preloaded_ctx,
                        )
                        if ocr_run is not None:
                            ocr_pages_cnt = ocr_run.ocr_pages_count
                        if res.boundary is not None:
                            stopped_early = bool(res.boundary.stopped_early_ocr)
                            attach_kind = str(res.boundary.attachment_kind or "NONE")
                    except Exception as exc:
                        err_msg = str(exc)
                        res = None

                elapsed_s = time.perf_counter() - t0
                updated_doc = repo.get_by_id(doc.id) or doc
                if ocr_pages_cnt == 0 and updated_doc.ocr_pages_count > 0:
                    ocr_pages_cnt = updated_doc.ocr_pages_count
                used_ai = str(updated_doc.ocr_engine or "").startswith("gemini:")

                cat = _classify_bucket(
                    pdf_type=updated_doc.pdf_type,
                    initial_tq=init_tq_rep.status.value,
                    review_status=updated_doc.review_status.value,
                    ocr_pages_count=ocr_pages_cnt,
                    had_error=(err_msg is not None),
                    used_ai=used_ai,
                )
                rec = FileAuditRecord(
                    document_id=doc.id,
                    file_name=updated_doc.file_name,
                    relative_path=updated_doc.relative_path,
                    page_count=updated_doc.page_count,
                    pdf_type=updated_doc.pdf_type.value,
                    initial_text_quality=init_tq_rep.status.value,
                    had_blank_doc_number_placeholder=had_blank_ph,
                    category=cat,
                    elapsed_s=round(elapsed_s, 3),
                    ocr_pages_count=ocr_pages_cnt,
                    stopped_early_ocr=stopped_early,
                    attachment_kind=attach_kind,
                    review_status=updated_doc.review_status.value,
                    overall_confidence=round(float(updated_doc.overall_confidence or 0.0), 4),
                    doc_number=updated_doc.doc_number,
                    doc_number_normalized=updated_doc.doc_number_normalized,
                    issue_date=updated_doc.issue_date,
                    doc_type=updated_doc.doc_type,
                    issuer_name=updated_doc.issuer_name,
                    summary=updated_doc.summary,
                    recipients_to=updated_doc.recipients_to,
                    signer_name=updated_doc.signer_name,
                    signer_title=updated_doc.signer_title,
                    document_group=updated_doc.document_group,
                    review_reasons=list(updated_doc.review_reasons or []),
                    error_message=err_msg,
                    processing_engine=str(updated_doc.ocr_engine or ""),
                    used_ai=used_ai,
                )
                with print_lock:
                    completed_counter["n"] += 1
                    cnum = completed_counter["n"]
                    print(
                        f"      [{cnum:02d}/{len(docs):02d}] {cat:<25s} | {elapsed_s:5.2f}s | "
                        f"p={updated_doc.page_count:2d} ocr={ocr_pages_cnt:2d} | "
                        f"no={str(updated_doc.doc_number or '-'):<18s} | {updated_doc.file_name[:48]}",
                        flush=True,
                    )
                return orig_idx, rec

            t_ext_all0 = time.perf_counter()
            if eff_workers >= 2 and len(docs) >= 2:
                ordered: dict[int, FileAuditRecord] = {}
                with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                    futs = [pool.submit(_process_one, (i, d)) for i, d in enumerate(docs)]
                    for fut in as_completed(futs):
                        orig_idx, rec = fut.result()
                        ordered[orig_idx] = rec
                records = [ordered[i] for i in sorted(ordered)]
            else:
                records = [_process_one((i, d))[1] for i, d in enumerate(docs)]

            extract_elapsed_s = time.perf_counter() - t_ext_all0
            total_elapsed_s = scan_elapsed_s + extract_elapsed_s
            repo.sync_fts_missing_for_folder(scan_job.folder_id)  # type: ignore[arg-type]

            print(f"[4/4] Đang xuất Excel ra {excel_out} và tạo báo cáo...", flush=True)
            excel_out.parent.mkdir(parents=True, exist_ok=True)
            exp_res = ExcelExportService(db).export(
                ExcelExportRequest(
                    output_path=excel_out,
                    export_all=True,
                    sort_by="file_name",
                    sort_desc=False,
                )
            )
            print(
                f"      Xuất Excel hoàn tất: {exp_res.exported_count} dòng -> {exp_res.output_path}",
                flush=True,
            )
        finally:
            db.close()

        md_report = build_markdown_report(
            source_desc,
            records,
            scan_elapsed_s=scan_elapsed_s,
            extract_elapsed_s=extract_elapsed_s,
            total_elapsed_s=total_elapsed_s,
            excel_path=excel_out,
            crawl_stats=crawl_stats,
            download_errors=download_errors,
            ai_model_used=(ai_cfg_active.model if ai_cfg_active is not None else None),
        )
        report_out.parent.mkdir(parents=True, exist_ok=True)
        report_out.write_text(md_report, encoding="utf-8")

        summary_payload = {
            "mode": ("AI_HYBRID" if ai_cfg_active is not None else "OFFLINE"),
            "ai_model": (ai_cfg_active.model if ai_cfg_active is not None else None),
            "source": source_desc,
            "excel_out": str(excel_out),
            "report_out": str(report_out),
            "crawl_stats": crawl_stats,
            "download_errors": download_errors,
            "total_pdfs": len(records),
            "scan_elapsed_s": round(scan_elapsed_s, 3),
            "extract_elapsed_s": round(extract_elapsed_s, 3),
            "total_elapsed_s": round(total_elapsed_s, 3),
            "avg_extract_s_per_file": round(extract_elapsed_s / max(1, len(records)), 3),
            "records": [asdict(r) for r in records],
        }
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return summary_payload
    finally:
        if not keep_temp:
            shutil.rmtree(tmp_root, ignore_errors=True)
            print(f"Temp directory cleaned: {not tmp_root.exists()} ({tmp_root})", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Independent quality & speed audit on a Google Drive or local PDF folder."
    )
    parser.add_argument("--drive-url", default=DEFAULT_DRIVE_URL, help="Public Google Drive folder URL or ID.")
    parser.add_argument("--local-dir", type=Path, default=None, help="Optional local folder path (read-only).")
    parser.add_argument("--excel-out", type=Path, default=REPO_ROOT / "reports" / "audit_drive_offline.xlsx")
    parser.add_argument("--report-out", type=Path, default=REPO_ROOT / "reports" / "audit_drive_offline_report.md")
    parser.add_argument("--json-out", type=Path, default=REPO_ROOT / "reports" / "audit_drive_offline_metrics.json")
    parser.add_argument("--enable-ai", action="store_true", help="Enable AI Hybrid (Tier 2 Gemini Vision via GEMINI_API_KEY env var).")
    parser.add_argument("--ai-model", default="auto", help="Gemini model name or 'auto' to pick first responsive model via test_connection().")
    parser.add_argument("--ai-delay", type=float, default=1.5, help="Seconds to pace per single-key AI Vision request.")
    parser.add_argument("--ai-timeout", type=int, default=45, help="Timeout seconds per Gemini API call.")
    parser.add_argument("--ocr-engine", default="auto", choices=["auto", "winrt", "tesseract"], help="Offline OCR engine selection.")
    parser.add_argument("--workers", type=int, default=0, help="Worker thread count (0 = auto).")
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary directory for debugging.")
    args = parser.parse_args()

    run_audit(
        drive_url=args.drive_url,
        local_dir=args.local_dir,
        excel_out=args.excel_out,
        report_out=args.report_out,
        json_out=args.json_out,
        keep_temp=args.keep_temp,
        enable_ai=args.enable_ai,
        ai_model=args.ai_model,
        ai_delay=args.ai_delay,
        ai_timeout=args.ai_timeout,
        ocr_engine_name=args.ocr_engine,
        workers=args.workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
