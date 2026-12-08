"""Fast file-transfer helpers for sending PDFs from PDF Document Manager into external AI tools
(Gemini, ChatGPT, Claude, NotebookLM) or messaging apps via Windows Clipboard (`CF_HDROP`),
native Drag-and-Drop (`text/uri-list`), structured AI prompts, and Windows Explorer reveal.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence
import webbrowser

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.domain.models import DocumentRecord

EXTERNAL_AI_TARGETS: dict[str, tuple[str, str]] = {
    "gemini": ("Gemini", "https://gemini.google.com/app"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com/"),
    "notebooklm": ("NotebookLM", "https://notebooklm.google.com/"),
    "claude": ("Claude", "https://claude.ai/new"),
}


def resolve_existing_local_files(file_paths: Sequence[str | Path]) -> list[Path]:
    """Deduplicate and return existing local file paths preserving caller order."""
    seen: set[str] = set()
    existing: list[Path] = []
    for raw in file_paths:
        if not raw:
            continue
        p = Path(str(raw))
        try:
            resolved = p.resolve()
        except OSError:
            resolved = p
        key = str(resolved).lower()
        if key in seen:
            continue
        if resolved.is_file():
            seen.add(key)
            existing.append(resolved)
    return existing


def create_file_drag_mime_data(file_paths: Sequence[str | Path]) -> QMimeData | None:
    """Build pure `text/uri-list` (`CF_HDROP`) QMimeData for Clipboard paste or Drag-and-Drop.

    Keeping ONLY file URLs (no `text/plain`) ensures Chromium/Edge web apps (Gemini, ChatGPT,
    Claude, NotebookLM, Zalo Web) attach the actual PDF files immediately on `Ctrl+V` or drop,
    instead of pasting plain file paths as text.
    """
    existing = resolve_existing_local_files(file_paths)
    if not existing:
        return None
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in existing])
    return mime


def copy_files_to_clipboard(file_paths: Sequence[str | Path]) -> tuple[bool, int, str]:
    """Copy one or more local PDF files to the Windows Clipboard (`CF_HDROP`) for instant `Ctrl+V`."""
    existing = resolve_existing_local_files(file_paths)
    if not existing:
        return False, 0, "Không tìm thấy tệp PDF gốc trên máy (có thể tệp chỉ ở chế độ ONLINE_ONLY hoặc đã bị di chuyển)."
    mime = create_file_drag_mime_data(existing)
    if mime is None:
        return False, 0, "Không thể tạo dữ liệu Clipboard cho tệp đã chọn."
    cb = QApplication.clipboard()
    if cb is None:
        return False, 0, "Không truy cập được Clipboard của hệ thống."
    cb.setMimeData(mime)
    if len(existing) == 1:
        msg = (
            f"✅ Đã copy file '{existing[0].name}' vào Clipboard — "
            "sang Gemini / ChatGPT / Claude / Zalo bấm Ctrl+V để đính kèm ngay!"
        )
    else:
        msg = (
            f"✅ Đã copy {len(existing)} file PDF vào Clipboard — "
            "sang Gemini / ChatGPT / Claude / Zalo bấm Ctrl+V để đính kèm hàng loạt!"
        )
    return True, len(existing), msg


def copy_file_paths_to_clipboard(file_paths: Sequence[str | Path]) -> tuple[bool, int, str]:
    """Copy clean Windows file path(s) as plain text (handy for Open File dialogs or notes)."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in file_paths:
        s = str(raw or "").strip()
        if not s:
            continue
        norm = str(Path(s))
        k = norm.lower()
        if k not in seen:
            seen.add(k)
            cleaned.append(norm)
    if not cleaned:
        return False, 0, "Không có đường dẫn tệp hợp lệ để sao chép."
    cb = QApplication.clipboard()
    if cb is None:
        return False, 0, "Không truy cập được Clipboard của hệ thống."
    cb.setText("\n".join(cleaned))
    if len(cleaned) == 1:
        return True, 1, f"✅ Đã copy đường dẫn: {cleaned[0]}"
    return True, len(cleaned), f"✅ Đã copy {len(cleaned)} đường dẫn tệp vào Clipboard."


def open_external_ai_with_files(
    target: str,
    file_paths: Sequence[str | Path],
    *,
    url_opener: Callable[[str], bool] | None = None,
) -> tuple[bool, int, str]:
    """Copy PDF file(s) to Clipboard (`CF_HDROP`) and open the chosen external AI web app."""
    key = (target or "gemini").strip().lower()
    label, url = EXTERNAL_AI_TARGETS.get(key, EXTERNAL_AI_TARGETS["gemini"])
    ok_copy, count, err_msg = copy_files_to_clipboard(file_paths)
    if not ok_copy:
        return False, 0, err_msg

    opened = False
    if url_opener is not None:
        opened = bool(url_opener(url))
    else:
        try:
            opened = bool(QDesktopServices.openUrl(QUrl(url)))
        except Exception:
            opened = False
        if not opened:
            try:
                opened = bool(webbrowser.open(url))
            except Exception:
                opened = False

    if not opened:
        return (
            True,
            count,
            f"✅ Đã copy {count} file PDF vào Clipboard (không tự mở được trình duyệt — hãy mở {url} và bấm Ctrl+V).",
        )
    return (
        True,
        count,
        f"✅ Đã copy {count} file PDF & mở {label} — chuyển sang tab {label} bấm Ctrl+V là đính kèm ngay!",
    )


def build_ai_prompt_context(
    docs: Sequence[DocumentRecord],
    *,
    page_texts_by_doc: dict[int, str] | None = None,
    max_text_chars_per_doc: int = 2500,
) -> str:
    """Build a structured Vietnamese prompt + metadata block ready to paste into Gemini / ChatGPT."""
    items = [d for d in docs if d is not None]
    if not items:
        return ""
    lines: list[str] = [
        "Dưới đây là thông tin hồ sơ/văn bản cần phân tích chuyên sâu:",
        "",
    ]
    for idx, d in enumerate(items, start=1):
        lines.append(f"=== Tài liệu {idx}: {d.file_name} ===")
        if d.doc_type:
            lines.append(f"- Loại văn bản: {d.doc_type}")
        if d.doc_number:
            lines.append(f"- Số hiệu: {d.doc_number}")
        if d.issue_date:
            lines.append(f"- Ngày ban hành / Ngày lập: {d.issue_date}")
        if d.issuer_name:
            lines.append(f"- Cơ quan ban hành / Các bên: {d.issuer_name}")
        if d.signer_name:
            lines.append(f"- Người ký: {d.signer_name}")
        if d.summary:
            lines.append(f"- Trích yếu / Chủ đề: {d.summary}")
        if d.executive_summary:
            lines.append(f"- Tóm tắt điều hành: {d.executive_summary}")
        lines.append(f"- Đường dẫn gốc: {d.file_path}")
        if page_texts_by_doc and d.id is not None:
            raw_txt = (page_texts_by_doc.get(int(d.id)) or "").strip()
            if raw_txt:
                excerpt = raw_txt[:max_text_chars_per_doc]
                if len(raw_txt) > max_text_chars_per_doc:
                    excerpt += "\n[... còn tiếp trong file PDF đính kèm ...]"
                lines.append("- Nội dung trích xuất:")
                lines.append(excerpt)
        lines.append("")
    lines.append(
        "Yêu cầu: Hãy phân tích chi tiết nội dung, các mốc thời gian/nghĩa vụ quan trọng, rủi ro cần lưu ý và đề xuất hướng xử lý / dự thảo phúc đáp phù hợp."
    )
    return "\n".join(lines).strip()
