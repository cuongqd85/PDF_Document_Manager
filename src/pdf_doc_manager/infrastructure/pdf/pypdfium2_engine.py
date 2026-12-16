"""Default IPdfEngine implementation powered by pypdfium2 (strictly read-only)."""

from __future__ import annotations

import ctypes
import io
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from pdf_doc_manager.infrastructure.ocr.pil_image_ops import resize_array
import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from PIL import Image

from pdf_doc_manager.domain.enums import PdfType, TextSource
from pdf_doc_manager.domain.models import (
    BoundingBox,
    PageContent,
    PageTextBlock,
    PdfDocumentInfo,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import to_windows_long_path
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("pdf.pypdfium2")
_PDFIUM_LOCK = threading.RLock()
DEFAULT_MAX_RENDER_DIMENSION = 2800
_LARGE_PAGE_PT_THRESHOLD = 1250.0
_NORMAL_PAGE_SAFETY_DIM = 4800
# Guard against O(rects * chars) PDFium get_text_bounded explosion on vector CAD drawings
_MAX_BLOCK_RECTS_PER_PAGE = 2500
_GIANT_CAD_PAGE_PT_THRESHOLD = 3000.0
_SCAN_HEAD_PAGES = 8
_SCAN_TAIL_PAGES = 2
_SCAN_CAD_HEAD_PAGES = 3
_SCAN_DEFAULT_MAX_FULL_PAGES = 120
_SCAN_DEFAULT_TIME_BUDGET_S = 4.0


def _effective_max_dimension(
    page_width_pt: float,
    page_height_pt: float,
    max_dimension: int | None,
) -> int | None:
    """Enforce 2800 px cap on large-format sheets (A2/A1/A0); keep full 300 DPI (~3508 px) for A4/A3."""
    if max_dimension is None or max_dimension <= 0:
        return None
    longest_pt = max(float(page_width_pt or 0.0), float(page_height_pt or 0.0))
    if longest_pt > _LARGE_PAGE_PT_THRESHOLD or max_dimension != DEFAULT_MAX_RENDER_DIMENSION:
        return int(max_dimension)
    return _NORMAL_PAGE_SAFETY_DIM


def _compute_clamped_scale(
    page_width_pt: float,
    page_height_pt: float,
    dpi: int,
    max_dimension: int | None = DEFAULT_MAX_RENDER_DIMENSION,
) -> float:
    """Compute PDFium render scale while keeping longest edge <= effective max_dimension."""
    base_scale = max(72, int(dpi)) / 72.0
    eff_max = _effective_max_dimension(page_width_pt, page_height_pt, max_dimension)
    if eff_max is None or eff_max <= 0:
        return base_scale
    longest_pt = max(float(page_width_pt or 0.0), float(page_height_pt or 0.0))
    if longest_pt <= 0.0:
        return base_scale
    if longest_pt * base_scale <= eff_max:
        return base_scale
    return max(0.05, float(eff_max) / longest_pt)


def _is_password_error(exc: Exception) -> bool:
    err_code = getattr(exc, "err_code", None)
    if err_code == getattr(pdfium_raw, "FPDF_ERR_PASSWORD", None):
        return True
    msg = str(exc).lower()
    return "password" in msg or "incorrect password" in msg


def _open_pdf_document(file_path: Path, *, init_forms: bool = False) -> Any:
    """Open a PDF in read-only mode via pypdfium2 with Windows long-path support.

    When `init_forms=True`, initializes the PDFium form environment IMMEDIATELY
    before any `len(doc)` or `doc.get_page()` calls (required by PDFium so
    `FORM_OnAfterLoadPage` and `FPDF_FFLDraw` render AcroForm/VGCA signature
    widgets, numbers, and dates).
    """
    doc = pdfium.PdfDocument(to_windows_long_path(file_path))
    if init_forms:
        try:
            doc.init_forms()
        except Exception:
            pass
    return doc


_TEXT_BEARING_ANNOT_SUBTYPES: frozenset[int] = frozenset(
    {
        int(getattr(pdfium_raw, "FPDF_ANNOT_WIDGET", 20)),
        int(getattr(pdfium_raw, "FPDF_ANNOT_FREETEXT", 3)),
        int(getattr(pdfium_raw, "FPDF_ANNOT_STAMP", 13)),
        int(getattr(pdfium_raw, "FPDF_ANNOT_TEXT", 1)),
        int(getattr(pdfium_raw, "FPDF_ANNOT_WATERMARK", 22)),
        int(getattr(pdfium_raw, "FPDF_ANNOT_UNKNOWN", 0)),
    }
)
_ANNOT_HIDDEN_FLAGS = int(getattr(pdfium_raw, "FPDF_ANNOT_FLAG_HIDDEN", 2)) | int(
    getattr(pdfium_raw, "FPDF_ANNOT_FLAG_INVISIBLE", 1)
)
_PAGEOBJ_TEXT = int(getattr(pdfium_raw, "FPDF_PAGEOBJ_TEXT", 1))
_PAGEOBJ_FORM = int(getattr(pdfium_raw, "FPDF_PAGEOBJ_FORM", 5))
_BLANK_NUM_LINE_SPLICE_RE = re.compile(
    r"((?:S[ốoóồộỗổ]|SO|S6)\s*[:\.\-]?\s*)([\._\-\s]{0,30})(/\s*[A-ZĐ][A-ZĐ0-9]{1,14}(?:-[A-ZĐ0-9\.]{1,15})*)",
    re.IGNORECASE,
)
_BLANK_DAY_MONTH_SPLICE_RE = re.compile(
    r"(ng[àaáảãạ]y)([\s.\u2026_\-/]*)(th[áaàảãạ]ng)([\s.\u2026_\-/]*)(n[ăaằắẵặ]m\s*(?:19|20)\d{2})",
    re.IGNORECASE,
)
_BLANK_DAY_ONLY_SPLICE_RE = re.compile(
    r"(ng[àaáảãạ]y)([\s.\u2026_\-/]*)(th[áaàảãạ]ng\s*\d{1,2}\s*n[ăaằắẵặ]m\s*(?:19|20)\d{2})",
    re.IGNORECASE,
)
_BLANK_MONTH_ONLY_SPLICE_RE = re.compile(
    r"(ng[àaáảãạ]y\s*\d{1,2}\s*th[áaàảãạ]ng)([\s.\u2026_\-/]*)(n[ăaằắẵặ]m\s*(?:19|20)\d{2})",
    re.IGNORECASE,
)


def _decode_pdfium_utf16(nbytes: int, fill_fn: Any) -> str:
    """Invoke a PDFium UTF-16-LE string getter safely and decode to stripped str."""
    if nbytes <= 2 or nbytes > 65536:
        return ""
    buf = (ctypes.c_ushort * ((nbytes + 1) // 2))()
    written = int(fill_fn(buf, nbytes) or 0)
    if written <= 2:
        return ""
    raw = bytes(buf)[:written]
    return raw.decode("utf-16-le", errors="ignore").rstrip("\x00").strip()


def _collect_pageobj_text(page_obj: Any, textpage_raw: Any, out: list[str], depth: int = 0) -> None:
    if not page_obj or depth > 4:
        return
    try:
        obj_type = int(pdfium_raw.FPDFPageObj_GetType(page_obj))
    except Exception:
        return
    if obj_type == _PAGEOBJ_TEXT:
        try:
            nbytes = int(pdfium_raw.FPDFTextObj_GetText(page_obj, textpage_raw, None, 0) or 0)
            txt = _decode_pdfium_utf16(
                nbytes,
                lambda b, sz: pdfium_raw.FPDFTextObj_GetText(page_obj, textpage_raw, b, sz),
            )
            if txt:
                out.append(txt)
        except Exception:
            return
    elif obj_type == _PAGEOBJ_FORM:
        try:
            cnt = int(pdfium_raw.FPDFFormObj_CountObjects(page_obj) or 0)
            for i in range(min(cnt, 128)):
                child = pdfium_raw.FPDFFormObj_GetObject(page_obj, i)
                _collect_pageobj_text(child, textpage_raw, out, depth + 1)
        except Exception:
            return


def _extract_page_annotation_items(
    page: Any,
    textpage: Any,
    formenv: Any,
    page_width: float,
    page_height: float,
) -> list[tuple[str, BoundingBox]]:
    """Extract visible text + BoundingBox from Widget/FreeText/Stamp PDF annotations (read-only)."""
    items: list[tuple[str, BoundingBox]] = []
    try:
        annot_count = max(0, int(pdfium_raw.FPDFPage_GetAnnotCount(page.raw)))
    except Exception:
        return items
    if annot_count <= 0:
        return items

    textpage_raw = getattr(textpage, "raw", None) if textpage is not None else None
    formenv_raw = getattr(formenv, "raw", None) if formenv is not None else None

    for idx in range(min(annot_count, 200)):
        annot = None
        try:
            annot = pdfium_raw.FPDFPage_GetAnnot(page.raw, idx)
            if not annot:
                continue
            try:
                flags = int(pdfium_raw.FPDFAnnot_GetFlags(annot) or 0)
                if flags & _ANNOT_HIDDEN_FLAGS:
                    continue
            except Exception:
                pass
            try:
                subtype = int(pdfium_raw.FPDFAnnot_GetSubtype(annot))
                if subtype not in _TEXT_BEARING_ANNOT_SUBTYPES:
                    continue
            except Exception:
                pass

            rect = pdfium_raw.FS_RECTF()
            if not pdfium_raw.FPDFAnnot_GetRect(annot, ctypes.byref(rect)):
                continue
            bbox = BoundingBox(
                x0=float(rect.left),
                y0=float(rect.bottom),
                x1=float(rect.right),
                y1=float(rect.top),
                page_width=page_width,
                page_height=page_height,
            )

            parts: list[str] = []
            # 1. AcroForm field value via formenv
            if formenv_raw is not None:
                try:
                    nbytes = int(
                        pdfium_raw.FPDFAnnot_GetFormFieldValue(formenv_raw, annot, None, 0) or 0
                    )
                    val = _decode_pdfium_utf16(
                        nbytes,
                        lambda b, sz: pdfium_raw.FPDFAnnot_GetFormFieldValue(
                            formenv_raw, annot, b, sz
                        ),
                    )
                    if val:
                        parts.append(val)
                except Exception:
                    pass
            # 2. Raw /V and /Contents annotation string entries
            if not parts:
                for key in (b"V", b"Contents"):
                    try:
                        nbytes = int(
                            pdfium_raw.FPDFAnnot_GetStringValue(annot, key, None, 0) or 0
                        )
                        val = _decode_pdfium_utf16(
                            nbytes,
                            lambda b, sz, k=key: pdfium_raw.FPDFAnnot_GetStringValue(
                                annot, k, b, sz
                            ),
                        )
                        if val and val not in parts:
                            parts.append(val)
                    except Exception:
                        continue
            # 3. Embedded text objects in appearance stream (/AP)
            if not parts:
                try:
                    obj_cnt = int(pdfium_raw.FPDFAnnot_GetObjectCount(annot) or 0)
                    for oidx in range(min(obj_cnt, 128)):
                        pobj = pdfium_raw.FPDFAnnot_GetObject(annot, oidx)
                        _collect_pageobj_text(pobj, textpage_raw, parts)
                except Exception:
                    pass

            joined = normalize_inline_whitespace(" ".join(parts))
            if joined:
                items.append((joined, bbox))
        except Exception:
            continue
        finally:
            if annot is not None:
                try:
                    pdfium_raw.FPDFPage_CloseAnnot(annot)
                except Exception:
                    pass
    return items


def _splice_header_annotations_into_text(
    raw_text: str,
    annot_items: list[tuple[str, BoundingBox]],
    page_width: float,
    page_height: float,
) -> str:
    """Splice digital-signature header Widget/FreeText numbers & dates into blank Page-1 placeholders."""
    if not annot_items:
        return raw_text

    # Header band in PDF bottom-up coordinates: top 45% of page (y1 >= 0.55 * page_height)
    header_items: list[tuple[str, BoundingBox]] = []
    for txt, bbox in annot_items:
        if page_height <= 0 or bbox.y1 >= page_height * 0.55:
            header_items.append((txt, bbox))
    if not header_items:
        return raw_text

    # Sort top-to-bottom (descending y1), then left-to-right (ascending x0)
    header_items.sort(key=lambda it: (-round(it[1].y1 / 12.0), it[1].x0))
    updated = raw_text or ""
    consumed: set[int] = set()

    # 1. Splice missing document number digits into blank "Số:    /TB-BXD"
    if _BLANK_NUM_LINE_SPLICE_RE.search(updated):
        left_cands: list[tuple[int, str, float]] = []
        for idx, (txt, bbox) in enumerate(header_items):
            clean = txt.strip()
            # Left half of page (or full doc number matching digits/slash)
            if page_width > 0 and bbox.x0 > page_width * 0.52:
                continue
            m_num = re.fullmatch(r"(?:S[ốo]\s*[:\.]?\s*)?(\d{1,6}(?:/[A-ZĐ0-9\-]+)?)", clean, re.IGNORECASE)
            if m_num:
                left_cands.append((idx, m_num.group(1), bbox.x0))
        if left_cands:
            c_idx, num_val, _ = left_cands[0]
            if "/" in num_val:
                updated = _BLANK_NUM_LINE_SPLICE_RE.sub(
                    lambda m: f"{m.group(1)}{num_val}",
                    updated,
                    count=1,
                )
            else:
                updated = _BLANK_NUM_LINE_SPLICE_RE.sub(
                    lambda m: f"{m.group(1)}{num_val}{m.group(3)}",
                    updated,
                    count=1,
                )
            consumed.add(c_idx)

    # 2. Splice missing day/month numbers into blank "ngày   tháng   năm 2026"
    right_nums: list[tuple[int, int, float]] = []
    right_full_date: tuple[int, str] | None = None
    for idx, (txt, bbox) in enumerate(header_items):
        if idx in consumed:
            continue
        if page_width > 0 and bbox.x1 < page_width * 0.42:
            continue
        clean = txt.strip()
        if re.search(r"ng[àaáảãạ]y\s*\d{1,2}\s*th[áaàảãạ]ng\s*\d{1,2}", clean, re.IGNORECASE):
            right_full_date = (idx, clean)
            break
        m_dig = re.fullmatch(r"0?(\d{1,2})", clean)
        if m_dig:
            val = int(m_dig.group(1))
            if 1 <= val <= 31:
                right_nums.append((idx, val, bbox.x0))

    if right_full_date is not None and (
        _BLANK_DAY_MONTH_SPLICE_RE.search(updated)
        or _BLANK_DAY_ONLY_SPLICE_RE.search(updated)
        or _BLANK_MONTH_ONLY_SPLICE_RE.search(updated)
    ):
        d_idx, full_d = right_full_date
        updated = _BLANK_DAY_MONTH_SPLICE_RE.sub(full_d, updated, count=1)
        consumed.add(d_idx)
    elif right_nums:
        # Sort left-to-right: first number is day (1..31), second is month (1..12)
        right_nums.sort(key=lambda item: item[2])
        if _BLANK_DAY_MONTH_SPLICE_RE.search(updated) and len(right_nums) >= 2:
            d_idx, day_v, _ = right_nums[0]
            m_idx, mon_v, _ = right_nums[1]
            if 1 <= day_v <= 31 and 1 <= mon_v <= 12:
                updated = _BLANK_DAY_MONTH_SPLICE_RE.sub(
                    lambda m: f"{m.group(1)} {day_v:02d} {m.group(3)} {mon_v:02d} {m.group(5)}",
                    updated,
                    count=1,
                )
                consumed.add(d_idx)
                consumed.add(m_idx)
        elif _BLANK_DAY_ONLY_SPLICE_RE.search(updated):
            d_idx, day_v, _ = right_nums[0]
            if 1 <= day_v <= 31:
                updated = _BLANK_DAY_ONLY_SPLICE_RE.sub(
                    lambda m: f"{m.group(1)} {day_v:02d} {m.group(3)}",
                    updated,
                    count=1,
                )
                consumed.add(d_idx)
        elif _BLANK_MONTH_ONLY_SPLICE_RE.search(updated):
            m_idx, mon_v, _ = right_nums[0]
            if 1 <= mon_v <= 12:
                updated = _BLANK_MONTH_ONLY_SPLICE_RE.sub(
                    lambda m: f"{m.group(1)} {mon_v:02d} {m.group(3)}",
                    updated,
                    count=1,
                )
                consumed.add(m_idx)

    # Append any remaining substantial unconsumed header annotation texts not already in raw_text
    extra_lines: list[str] = []
    norm_existing = normalize_inline_whitespace(updated).lower()
    for idx, (txt, _bbox) in enumerate(header_items):
        if idx in consumed:
            continue
        if len(txt) >= 4 and txt.lower() not in norm_existing:
            extra_lines.append(txt)
    if extra_lines:
        updated = (updated.rstrip() + "\n" + "\n".join(extra_lines)).strip()
    return updated


_SIG_CA_ORG_TERMS: tuple[str, ...] = (
    "VNPT",
    "VIETTEL",
    "BKAV",
    "FPT",
    "VGCA",
    "NACENCOMM",
    "NEWCA",
    "FASTCA",
    "SAFE-CA",
    "TRUSTCA",
    "EFY",
    "ROOT CA",
    "AUTHORITY",
    "CERTIFICATE",
    "TIMESTAMP",
    "BAN QUAN LY",
    "BQLDA",
    "UY BAN",
    "UBND",
    "CONG TY",
    "TONG CONG TY",
    "TAP DOAN",
    "TRUNG TAM",
    "CUC ",
    "BO ",
    "SO ",
    "PHONG ",
    "VIEN ",
    "CHI CUC",
    "MINISTRY",
    "DEPARTMENT",
    "COMPANY",
    "CORPORATION",
)
_OID_COMMON_NAME = b"\x06\x03\x55\x04\x03"
_OID_TITLE = b"\x06\x03\x55\x04\x0c"
_RAW_SIG_DICT_RE = re.compile(
    rb"<<[^<>]{0,2500}/(?:Type\s*/Sig|SubFilter\s*/(?:adbe\.pkcs7|ETSI\.CAdES))[^<>]{0,2500}>>",
    re.DOTALL,
)
_RAW_SIG_NAME_PAREN_RE = re.compile(rb"/Name\s*\(((?:\\.|[^\\)]){2,160})\)")
_RAW_SIG_NAME_HEX_RE = re.compile(rb"/Name\s*<([0-9A-Fa-f\s]{4,320})>")
_RAW_SIG_REASON_PAREN_RE = re.compile(rb"/Reason\s*\(((?:\\.|[^\\)]){2,160})\)")


def _clean_human_signature_name(raw_name: str | None) -> str | None:
    """Filter out CA / agency CNs and retain plausible human signer names."""
    text = normalize_inline_whitespace((raw_name or "").replace("\x00", ""))
    if not text or len(text) < 4 or len(text) > 70:
        return None
    if any(ch.isdigit() for ch in text):
        return None
    if any(sym in text for sym in ("@", "http", "www.", "=", ":", "/", "\\")):
        return None
    up = to_matching_upper(text)
    if any(term in up for term in _SIG_CA_ORG_TERMS):
        return None
    words = [w.strip(".,;:-()") for w in text.split() if w.strip(".,;:-()")]
    if not (2 <= len(words) <= 5):
        return None
    if not all(sum(1 for c in w if c.isalpha()) >= 1 for w in words):
        return None
    return " ".join(words)


def _decode_der_string_at(data: bytes, offset: int) -> str | None:
    if offset + 2 > len(data):
        return None
    tag = data[offset]
    if tag not in (0x0C, 0x13, 0x14, 0x16, 0x1E):
        return None
    length_byte = data[offset + 1]
    val_start = offset + 2
    if length_byte < 0x80:
        length = length_byte
    else:
        num_len_bytes = length_byte & 0x7F
        if num_len_bytes == 0 or num_len_bytes > 2 or val_start + num_len_bytes > len(data):
            return None
        length = int.from_bytes(data[val_start : val_start + num_len_bytes], "big")
        val_start += num_len_bytes
    if length <= 0 or length > 256 or val_start + length > len(data):
        return None
    raw_val = data[val_start : val_start + length]
    try:
        if tag == 0x1E:
            return raw_val.decode("utf-16-be", errors="ignore").strip()
        if tag == 0x0C:
            return raw_val.decode("utf-8", errors="ignore").strip()
        return raw_val.decode("latin-1", errors="ignore").strip()
    except Exception:
        return None


def _extract_der_oid_strings(der_bytes: bytes, oid: bytes) -> list[str]:
    values: list[str] = []
    pos = 0
    while True:
        idx = der_bytes.find(oid, pos)
        if idx < 0:
            break
        val = _decode_der_string_at(der_bytes, idx + len(oid))
        if val and val not in values:
            values.append(val)
        pos = idx + len(oid)
    return values


def _decode_pdf_bytes_text(raw: bytes) -> str:
    cleaned = raw.replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
    if cleaned.startswith(b"\xfe\xff"):
        return cleaned[2:].decode("utf-16-be", errors="ignore").strip()
    try:
        return cleaned.decode("utf-8").strip()
    except UnicodeDecodeError:
        return cleaned.decode("latin-1", errors="ignore").strip()


def _extract_raw_pdf_sig_signers(pdf_bytes: bytes) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in _RAW_SIG_DICT_RE.finditer(pdf_bytes):
        block = m.group(0)
        raw_name = ""
        m_p = _RAW_SIG_NAME_PAREN_RE.search(block)
        if m_p:
            raw_name = _decode_pdf_bytes_text(m_p.group(1))
        else:
            m_h = _RAW_SIG_NAME_HEX_RE.search(block)
            if m_h:
                hex_clean = re.sub(rb"\s+", b"", m_h.group(1))
                try:
                    raw_name = _decode_pdf_bytes_text(bytes.fromhex(hex_clean.decode("ascii")))
                except Exception:
                    raw_name = ""
        human_name = _clean_human_signature_name(raw_name)
        if not human_name or human_name.lower() in seen:
            continue
        reason = ""
        m_r = _RAW_SIG_REASON_PAREN_RE.search(block)
        if m_r:
            reason = _decode_pdf_bytes_text(m_r.group(1))
        seen.add(human_name.lower())
        results.append(
            {"signer_name": human_name, "signer_title": "", "reason": reason, "time": ""}
        )
    return results


def extract_digital_signature_signers(file_path: Path) -> list[dict[str, str]]:
    """Extract plausible human signer names/titles from PDF /Sig digital signatures (read-only)."""
    os_path = to_windows_long_path(file_path)
    if not os.path.isfile(os_path):
        return []

    results: list[dict[str, str]] = []
    seen_names: set[str] = set()

    with _PDFIUM_LOCK:
        doc = None
        try:
            doc = pdfium.PdfDocument(os_path)
            sig_count = 0
            try:
                sig_count = max(0, int(pdfium_raw.FPDF_GetSignatureCount(doc.raw)))
            except Exception:
                sig_count = 0

            for idx in range(sig_count):
                sig_obj = pdfium_raw.FPDF_GetSignatureObject(doc.raw, idx)
                if not sig_obj:
                    continue

                reason = ""
                try:
                    r_len = int(pdfium_raw.FPDFSignatureObj_GetReason(sig_obj, None, 0))
                    if r_len > 2:
                        r_buf = (ctypes.c_ubyte * r_len)()
                        pdfium_raw.FPDFSignatureObj_GetReason(
                            sig_obj, ctypes.cast(r_buf, ctypes.c_void_p), r_len
                        )
                        reason = bytes(r_buf).decode("utf-16-le", errors="ignore").rstrip("\x00").strip()
                except Exception:
                    reason = ""

                sig_time = ""
                try:
                    t_len = int(pdfium_raw.FPDFSignatureObj_GetTime(sig_obj, None, 0))
                    if t_len > 1:
                        t_buf = ctypes.create_string_buffer(t_len)
                        pdfium_raw.FPDFSignatureObj_GetTime(sig_obj, t_buf, t_len)
                        sig_time = t_buf.value.decode("ascii", errors="ignore").strip()
                except Exception:
                    sig_time = ""

                try:
                    c_len = int(pdfium_raw.FPDFSignatureObj_GetContents(sig_obj, None, 0))
                except Exception:
                    c_len = 0
                if c_len <= 0:
                    continue
                c_buf = (ctypes.c_ubyte * c_len)()
                pdfium_raw.FPDFSignatureObj_GetContents(
                    sig_obj, ctypes.cast(c_buf, ctypes.c_void_p), c_len
                )
                der_bytes = bytes(c_buf)
                titles = _extract_der_oid_strings(der_bytes, _OID_TITLE)
                cand_title = normalize_inline_whitespace(titles[0]) if titles else ""

                for cn in _extract_der_oid_strings(der_bytes, _OID_COMMON_NAME):
                    human_name = _clean_human_signature_name(cn)
                    if human_name and human_name.lower() not in seen_names:
                        seen_names.add(human_name.lower())
                        results.append(
                            {
                                "signer_name": human_name,
                                "signer_title": cand_title,
                                "reason": reason,
                                "time": sig_time,
                            }
                        )
        except Exception:
            pass
        finally:
            if doc is not None:
                doc.close()

    if not results:
        try:
            fsize = os.path.getsize(os_path)
            if fsize <= 25 * 1024 * 1024:
                with open(os_path, "rb") as fh:
                    raw_bytes = fh.read()
            else:
                with open(os_path, "rb") as fh:
                    head = fh.read(2 * 1024 * 1024)
                    fh.seek(max(0, fsize - 4 * 1024 * 1024))
                    raw_bytes = head + b"\n" + fh.read()
            for item in _extract_raw_pdf_sig_signers(raw_bytes):
                nm = item["signer_name"]
                if nm.lower() not in seen_names:
                    seen_names.add(nm.lower())
                    results.append(item)
        except Exception:
            pass

    return results


class Pypdfium2Engine:
    """Read-only PDF engine backed by Google PDFium via pypdfium2."""

    @property
    def engine_name(self) -> str:
        return "pypdfium2"

    @staticmethod
    def _validate_page_number(page_number: int, total_pages: int) -> None:
        if page_number < 1 or page_number > total_pages:
            raise IndexError(
                f"Số trang {page_number} nằm ngoài phạm vi hợp lệ [1..{total_pages}]."
            )

    @staticmethod
    def _extract_page_content_from_doc(
        doc: Any,
        page_index: int,
        *,
        include_blocks: bool = True,
    ) -> PageContent:
        """Extract text, page size, optional text rects, and Page-1 annotation text for a 0-based page index."""
        page = doc.get_page(page_index)
        textpage = None
        try:
            width = float(page.get_width())
            height = float(page.get_height())
            textpage = page.get_textpage()
            raw_text = textpage.get_text_range() or ""
            blocks: list[PageTextBlock] = []
            if include_blocks and raw_text.strip():
                rect_count = int(textpage.count_rects())
                if 0 < rect_count <= _MAX_BLOCK_RECTS_PER_PAGE:
                    for rect_idx in range(rect_count):
                        left, bottom, right, top = textpage.get_rect(rect_idx)
                        block_text = textpage.get_text_bounded(
                            left=left,
                            bottom=bottom,
                            right=right,
                            top=top,
                        )
                        if block_text and block_text.strip():
                            blocks.append(
                                PageTextBlock(
                                    text=block_text,
                                    bbox=BoundingBox(
                                        x0=float(left),
                                        y0=float(bottom),
                                        x1=float(right),
                                        y1=float(top),
                                        page_width=width,
                                        page_height=height,
                                    ),
                                    confidence=1.0,
                                )
                            )
            # On Page 1, also inspect visible Widget/FreeText/Stamp annotations (VGCA/CA numbers & dates)
            if page_index == 0:
                annot_items = _extract_page_annotation_items(
                    page,
                    textpage,
                    getattr(doc, "formenv", None),
                    width,
                    height,
                )
                if annot_items:
                    raw_text = _splice_header_annotations_into_text(
                        raw_text, annot_items, width, height
                    )
                    if include_blocks:
                        for atxt, abbox in annot_items:
                            blocks.append(
                                PageTextBlock(
                                    text=atxt,
                                    bbox=abbox,
                                    confidence=1.0,
                                )
                            )
            return PageContent(
                page_number=page_index + 1,
                raw_text=raw_text,
                text_source=TextSource.PDF_TEXT if raw_text.strip() else TextSource.UNKNOWN,
                blocks=blocks,
                page_width=width,
                page_height=height,
            )
        finally:
            if textpage is not None:
                textpage.close()
            page.close()

    def get_digital_signatures(self, file_path: Path) -> list[dict[str, str]]:
        """Extract digital signature human signer names/titles from PDF /Sig metadata."""
        return extract_digital_signature_signers(file_path)

    def get_metadata(self, file_path: Path) -> dict[str, str]:
        """Read standard PDF metadata dictionary without altering the source PDF."""
        with _PDFIUM_LOCK:
            doc = None
            try:
                doc = _open_pdf_document(file_path)
                raw_meta = doc.get_metadata_dict(skip_empty=True)
                return {str(k): str(v) for k, v in raw_meta.items() if v is not None}
            except Exception as exc:
                logger.warning("Không đọc được metadata PDF (%s): %s", file_path, exc)
                return {}
            finally:
                if doc is not None:
                    doc.close()

    def get_page_count(self, file_path: Path) -> int:
        """O(1) page count lookup without iterating/extracting text from all pages (critical for 200-500 page PDFs)."""
        if not os.path.exists(to_windows_long_path(file_path)):
            return 0
        with _PDFIUM_LOCK:
            doc = None
            try:
                doc = _open_pdf_document(file_path)
                return max(0, int(len(doc)))
            except Exception:
                return 0
            finally:
                if doc is not None:
                    doc.close()

    def inspect_document(self, file_path: Path) -> PdfDocumentInfo:
        """Inspect PDF structure, page count, page sizes, metadata, and text presence."""
        if not os.path.exists(to_windows_long_path(file_path)):
            return PdfDocumentInfo(
                file_path=file_path,
                page_count=0,
                pdf_type=PdfType.CORRUPTED,
                engine_name=self.engine_name,
                error_message="Không tìm thấy tệp PDF.",
            )

        with _PDFIUM_LOCK:
            doc = None
            try:
                doc = _open_pdf_document(file_path)
                page_count = len(doc)
                raw_meta = doc.get_metadata_dict(skip_empty=True)
                metadata = {str(k): str(v) for k, v in raw_meta.items() if v is not None}

                page_sizes: list[tuple[float, float]] = []
                pages_with_text = 0
                page1_annot_count = 0
                sig_count = 0
                try:
                    sig_count = int(pdfium_raw.FPDF_GetSignatureCount(doc.raw))
                except Exception:
                    sig_count = 0

                for idx in range(page_count):
                    page = doc.get_page(idx)
                    textpage = None
                    try:
                        w = float(page.get_width())
                        h = float(page.get_height())
                        page_sizes.append((w, h))
                        if idx == 0:
                            try:
                                page1_annot_count = int(
                                    pdfium_raw.FPDFPage_GetAnnotCount(page.raw)
                                )
                            except Exception:
                                page1_annot_count = 0
                        textpage = page.get_textpage()
                        if textpage.count_chars() > 0:
                            txt = textpage.get_text_range() or ""
                            if txt.strip():
                                pages_with_text += 1
                    finally:
                        if textpage is not None:
                            textpage.close()
                        page.close()

                if sig_count > 0:
                    metadata["has_digital_signature"] = "1"
                    metadata["signature_count"] = str(sig_count)
                if page1_annot_count > 0:
                    metadata["page1_annot_count"] = str(page1_annot_count)

                if page_count == 0:
                    pdf_type = PdfType.CORRUPTED
                    has_text = False
                    err_msg = "PDF có 0 trang."
                elif pages_with_text == 0:
                    pdf_type = PdfType.SCANNED
                    has_text = False
                    err_msg = None
                elif pages_with_text < page_count:
                    pdf_type = PdfType.HYBRID
                    has_text = True
                    err_msg = None
                else:
                    pdf_type = PdfType.TEXT
                    has_text = True
                    err_msg = None

                return PdfDocumentInfo(
                    file_path=file_path,
                    page_count=page_count,
                    pdf_type=pdf_type,
                    engine_name=self.engine_name,
                    is_encrypted=False,
                    has_extractable_text=has_text,
                    error_message=err_msg,
                    metadata=metadata,
                    page_sizes=page_sizes,
                )
            except Exception as exc:
                if _is_password_error(exc):
                    return PdfDocumentInfo(
                        file_path=file_path,
                        page_count=0,
                        pdf_type=PdfType.ENCRYPTED,
                        engine_name=self.engine_name,
                        is_encrypted=True,
                        has_extractable_text=False,
                        error_message=f"Tệp PDF được bảo vệ bằng mật khẩu: {exc}",
                    )
                return PdfDocumentInfo(
                    file_path=file_path,
                    page_count=0,
                    pdf_type=PdfType.CORRUPTED,
                    engine_name=self.engine_name,
                    is_encrypted=False,
                    has_extractable_text=False,
                    error_message=f"Tệp PDF bị lỗi hoặc không hợp lệ: {exc}",
                )
            finally:
                if doc is not None:
                    doc.close()

    def extract_page_text(self, file_path: Path, page_number: int) -> PageContent:
        """Extract native text and bounding boxes for a 1-based page number."""
        with _PDFIUM_LOCK:
            doc = None
            try:
                doc = _open_pdf_document(file_path, init_forms=(page_number == 1))
                self._validate_page_number(page_number, len(doc))
                return self._extract_page_content_from_doc(doc, page_number - 1)
            finally:
                if doc is not None:
                    doc.close()

    def extract_all_pages(
        self,
        file_path: Path,
        *,
        include_blocks: bool = True,
    ) -> list[PageContent]:
        """Extract native text and dimensions for all pages, closing each handle immediately."""
        with _PDFIUM_LOCK:
            doc = None
            try:
                doc = _open_pdf_document(file_path, init_forms=True)
                total = len(doc)
                pages: list[PageContent] = []
                for idx in range(total):
                    pages.append(
                        self._extract_page_content_from_doc(
                            doc,
                            idx,
                            include_blocks=include_blocks,
                        )
                    )
                return pages
            finally:
                if doc is not None:
                    doc.close()

    def inspect_and_extract_for_scan(
        self,
        file_path: Path,
        *,
        max_full_pages: int = _SCAN_DEFAULT_MAX_FULL_PAGES,
        per_doc_time_budget_s: float = _SCAN_DEFAULT_TIME_BUDGET_S,
        cancellation_token: object | None = None,
    ) -> tuple[PdfDocumentInfo, list[PageContent]]:
        """Single-pass read-only inspection + text extraction optimized for Phase 1 Scan.

        - Opens the PDF ONCE (instead of inspect_document + extract_all_pages).
        - Skips per-rect bounding boxes (not stored in document_pages), avoiding O(rects*chars) CAD stalls.
        - Releases `_PDFIUM_LOCK` between pages so UI PDF preview never freezes during big folder scans.
        - Applies a smart head+tail sampling budget on giant vector CAD roll sheets / huge books.
        """
        if not os.path.exists(to_windows_long_path(file_path)):
            return (
                PdfDocumentInfo(
                    file_path=file_path,
                    page_count=0,
                    pdf_type=PdfType.CORRUPTED,
                    engine_name=self.engine_name,
                    error_message="Không tìm thấy tệp PDF.",
                ),
                [],
            )

        is_cancel_fn = (
            getattr(cancellation_token, "is_cancelled", None)
            if cancellation_token is not None
            else None
        )
        t_start = time.perf_counter()
        doc = None
        try:
            with _PDFIUM_LOCK:
                doc = _open_pdf_document(file_path, init_forms=True)
                page_count = len(doc)
                raw_meta = doc.get_metadata_dict(skip_empty=True)
                metadata = {str(k): str(v) for k, v in raw_meta.items() if v is not None}
                sig_count = 0
                try:
                    sig_count = int(pdfium_raw.FPDF_GetSignatureCount(doc.raw))
                except Exception:
                    sig_count = 0

            if page_count == 0:
                return (
                    PdfDocumentInfo(
                        file_path=file_path,
                        page_count=0,
                        pdf_type=PdfType.CORRUPTED,
                        engine_name=self.engine_name,
                        is_encrypted=False,
                        has_extractable_text=False,
                        error_message="PDF có 0 trang.",
                        metadata=metadata,
                        page_sizes=[],
                    ),
                    [],
                )

            pages_by_idx: dict[int, PageContent] = {}
            page_sizes_by_idx: dict[int, tuple[float, float]] = {}
            page1_annot_count = 0
            pages_with_text = 0
            inspected_count = 0
            is_giant_cad = False
            sampled_early = False

            def _read_one_page(idx: int) -> float:
                nonlocal page1_annot_count, pages_with_text, inspected_count, is_giant_cad
                p_t0 = time.perf_counter()
                with _PDFIUM_LOCK:
                    page = doc.get_page(idx)
                    textpage = None
                    try:
                        w = float(page.get_width())
                        h = float(page.get_height())
                        if idx == 0:
                            try:
                                page1_annot_count = int(
                                    pdfium_raw.FPDFPage_GetAnnotCount(page.raw)
                                )
                            except Exception:
                                page1_annot_count = 0
                        textpage = page.get_textpage()
                        raw_text = textpage.get_text_range() or ""
                        if idx == 0 and page1_annot_count > 0:
                            annot_items = _extract_page_annotation_items(
                                page,
                                textpage,
                                getattr(doc, "formenv", None),
                                w,
                                h,
                            )
                            if annot_items:
                                raw_text = _splice_header_annotations_into_text(
                                    raw_text, annot_items, w, h
                                )
                    finally:
                        if textpage is not None:
                            textpage.close()
                        page.close()
                p_elapsed = time.perf_counter() - p_t0
                has_txt = bool(raw_text.strip())
                if has_txt:
                    pages_with_text += 1
                inspected_count += 1
                page_sizes_by_idx[idx] = (w, h)
                if max(w, h) > _GIANT_CAD_PAGE_PT_THRESHOLD or p_elapsed > 1.2:
                    is_giant_cad = True
                pages_by_idx[idx] = PageContent(
                    page_number=idx + 1,
                    raw_text=raw_text,
                    text_source=TextSource.PDF_TEXT if has_txt else TextSource.UNKNOWN,
                    blocks=[],
                    page_width=w,
                    page_height=h,
                )
                return p_elapsed

            # 1. Read page 1 first so we immediately know page dimensions & parse cost
            _read_one_page(0)

            head_limit = (
                min(page_count, _SCAN_CAD_HEAD_PAGES)
                if is_giant_cad
                else min(page_count, _SCAN_HEAD_PAGES)
            )
            tail_start = max(
                head_limit,
                page_count - (1 if is_giant_cad else _SCAN_TAIL_PAGES),
            )

            # 2. Read remaining head pages (cover/title/TOC)
            for idx in range(1, head_limit):
                if callable(is_cancel_fn) and is_cancel_fn():
                    sampled_early = True
                    break
                _read_one_page(idx)
                if is_giant_cad and idx + 1 >= _SCAN_CAD_HEAD_PAGES:
                    break

            # 3. Always read tail pages (signature block / approval date) if multi-page
            if not sampled_early and tail_start < page_count:
                for idx in range(tail_start, page_count):
                    if callable(is_cancel_fn) and is_cancel_fn():
                        sampled_early = True
                        break
                    if idx not in pages_by_idx:
                        _read_one_page(idx)

            # 4. Read middle pages while within full-scan threshold & time budget
            middle_start = max(pages_by_idx.keys()) + 1 if tail_start >= page_count else head_limit
            middle_end = tail_start
            if not sampled_early and middle_start < middle_end:
                if is_giant_cad:
                    sampled_early = True
                else:
                    for idx in range(middle_start, middle_end):
                        if callable(is_cancel_fn) and is_cancel_fn():
                            sampled_early = True
                            break
                        if (
                            inspected_count >= max_full_pages
                            or (time.perf_counter() - t_start) >= per_doc_time_budget_s
                        ):
                            sampled_early = True
                            break
                        _read_one_page(idx)
                        if is_giant_cad and (time.perf_counter() - t_start) >= per_doc_time_budget_s:
                            sampled_early = True
                            break

            if sig_count > 0:
                metadata["has_digital_signature"] = "1"
                metadata["signature_count"] = str(sig_count)
            if page1_annot_count > 0:
                metadata["page1_annot_count"] = str(page1_annot_count)
            if sampled_early or len(pages_by_idx) < page_count:
                metadata["scan_text_sampled"] = "1"
                metadata["scan_sampled_pages"] = str(len(pages_by_idx))

            if pages_with_text == 0:
                pdf_type = PdfType.SCANNED
                has_text = False
            elif pages_with_text < inspected_count:
                pdf_type = PdfType.HYBRID
                has_text = True
            else:
                pdf_type = PdfType.TEXT
                has_text = True

            ordered_pages = [pages_by_idx[i] for i in sorted(pages_by_idx.keys())]
            ordered_sizes = [page_sizes_by_idx[i] for i in sorted(page_sizes_by_idx.keys())]
            info = PdfDocumentInfo(
                file_path=file_path,
                page_count=page_count,
                pdf_type=pdf_type,
                engine_name=self.engine_name,
                is_encrypted=False,
                has_extractable_text=has_text,
                error_message=None,
                metadata=metadata,
                page_sizes=ordered_sizes,
            )
            return info, ordered_pages
        except Exception as exc:
            if _is_password_error(exc):
                return (
                    PdfDocumentInfo(
                        file_path=file_path,
                        page_count=0,
                        pdf_type=PdfType.ENCRYPTED,
                        engine_name=self.engine_name,
                        is_encrypted=True,
                        has_extractable_text=False,
                        error_message=f"Tệp PDF được bảo vệ bằng mật khẩu: {exc}",
                    ),
                    [],
                )
            return (
                PdfDocumentInfo(
                    file_path=file_path,
                    page_count=0,
                    pdf_type=PdfType.CORRUPTED,
                    engine_name=self.engine_name,
                    is_encrypted=False,
                    has_extractable_text=False,
                    error_message=f"Tệp PDF bị lỗi hoặc không hợp lệ: {exc}",
                ),
                [],
            )
        finally:
            if doc is not None:
                with _PDFIUM_LOCK:
                    doc.close()

    def inspect_page_annotations(
        self,
        file_path: Path,
        page_number: int = 1,
    ) -> dict[str, Any]:
        """Read-only check for digital signatures and visual annotations on a page."""
        with _PDFIUM_LOCK:
            doc = None
            page = None
            try:
                doc = _open_pdf_document(file_path)
                self._validate_page_number(page_number, len(doc))
                sig_count = 0
                try:
                    sig_count = int(pdfium_raw.FPDF_GetSignatureCount(doc.raw))
                except Exception:
                    sig_count = 0

                page = doc.get_page(page_number - 1)
                page_w = float(page.get_width())
                page_h = float(page.get_height())
                annot_count = 0
                try:
                    annot_count = max(0, int(pdfium_raw.FPDFPage_GetAnnotCount(page.raw)))
                except Exception:
                    annot_count = 0

                header_annots = 0
                annot_rects: list[dict[str, float]] = []
                header_annot_rects: list[dict[str, float]] = []
                for idx in range(annot_count):
                    annot = None
                    try:
                        annot = pdfium_raw.FPDFPage_GetAnnot(page.raw, idx)
                        rect = pdfium_raw.FS_RECTF()
                        if pdfium_raw.FPDFAnnot_GetRect(annot, ctypes.byref(rect)):
                            left_f = float(rect.left)
                            bottom_f = float(rect.bottom)
                            right_f = float(rect.right)
                            top_f = float(rect.top)
                            annot_rects.append(
                                {
                                    "left": left_f,
                                    "bottom": bottom_f,
                                    "right": right_f,
                                    "top": top_f,
                                }
                            )
                            if page_h > 0 and top_f >= page_h * 0.50:
                                header_annots += 1
                                norm_x0 = max(0.0, min(1.0, left_f / page_w)) if page_w > 0 else 0.0
                                norm_x1 = max(0.0, min(1.0, right_f / page_w)) if page_w > 0 else 1.0
                                norm_y0 = max(0.0, min(1.0, (page_h - top_f) / page_h))
                                norm_y1 = max(0.0, min(1.0, (page_h - bottom_f) / page_h))
                                header_annot_rects.append(
                                    {
                                        "x0": norm_x0,
                                        "y0": min(norm_y0, norm_y1),
                                        "x1": norm_x1,
                                        "y1": max(norm_y0, norm_y1),
                                        "left": left_f,
                                        "bottom": bottom_f,
                                        "right": right_f,
                                        "top": top_f,
                                    }
                                )
                    except Exception:
                        continue
                    finally:
                        if annot is not None:
                            try:
                                pdfium_raw.FPDFPage_CloseAnnot(annot)
                            except Exception:
                                pass

                return {
                    "signature_count": sig_count,
                    "annot_count": annot_count,
                    "header_annot_count": header_annots,
                    "page_width": page_w,
                    "page_height": page_h,
                    "annot_rects": annot_rects,
                    "header_annot_rects": header_annot_rects,
                }
            except Exception as exc:
                logger.debug("Không kiểm tra được annotation PDF (%s): %s", file_path, exc)
                return {
                    "signature_count": 0,
                    "annot_count": 0,
                    "header_annot_count": 0,
                    "annot_rects": [],
                    "header_annot_rects": [],
                }
            finally:
                if page is not None:
                    page.close()
                if doc is not None:
                    doc.close()

    def render_page_bgr(
        self,
        file_path: Path,
        page_number: int,
        dpi: int = 300,
        max_dimension: int = DEFAULT_MAX_RENDER_DIMENSION,
    ) -> np.ndarray:
        """Render a 1-based page directly to an owned uint8 BGR numpy array (no PNG round-trip)."""
        with _PDFIUM_LOCK:
            doc = None
            page = None
            bitmap = None
            try:
                # CRITICAL: init_forms() MUST run right after opening the PDF, BEFORE len(doc)
                # and doc.get_page(), otherwise page.formenv is None and FPDF_FFLDraw never runs
                # (leaving VGCA / digital-signature Widget numbers & dates completely blank).
                doc = _open_pdf_document(file_path, init_forms=True)
                page_count = max(1, len(doc))
                self._validate_page_number(page_number, page_count)
                page = doc.get_page(page_number - 1)
                page_w_pt = float(page.get_width())
                page_h_pt = float(page.get_height())
                try:
                    fsize = os.path.getsize(to_windows_long_path(file_path))
                except OSError:
                    fsize = 0
                is_heavy_cad_page = (
                    (fsize // page_count) >= 15 * 1024 * 1024
                    and max(page_w_pt, page_h_pt) > _LARGE_PAGE_PT_THRESHOLD
                )
                eff_cap = (
                    min(int(max_dimension), 1280)
                    if (is_heavy_cad_page and max_dimension and max_dimension > 0)
                    else max_dimension
                )
                scale = _compute_clamped_scale(page_w_pt, page_h_pt, dpi, eff_cap)
                if is_heavy_cad_page:
                    bitmap = page.render(
                        scale=scale,
                        may_draw_forms=False,
                        draw_annots=False,
                        no_smoothpath=True,
                        no_smoothtext=True,
                        no_smoothimage=True,
                    )
                else:
                    bitmap = page.render(
                        scale=scale,
                        may_draw_forms=True,
                        draw_annots=True,
                    )
                arr = bitmap.to_numpy()
                if arr.ndim == 2:
                    bgr = np.stack([arr, arr, arr], axis=-1).copy()
                elif arr.shape[2] == 4:
                    bgr = arr[:, :, :3].copy()
                else:
                    bgr = arr.copy()
                eff_max = _effective_max_dimension(page_w_pt, page_h_pt, max_dimension)
                if eff_max and eff_max > 0:
                    h, w = bgr.shape[:2]
                    longest = max(h, w)
                    if longest > eff_max:
                        ratio = float(eff_max) / float(longest)
                        bgr = resize_array(
                            bgr,
                            max(1, int(w * ratio)),
                            max(1, int(h * ratio)),
                            downscale=True,
                        )
                return bgr
            finally:
                if bitmap is not None:
                    bitmap.close()
                if page is not None:
                    page.close()
                if doc is not None:
                    doc.close()

    def render_page_image(
        self,
        file_path: Path,
        page_number: int,
        dpi: int = 300,
        max_dimension: int = DEFAULT_MAX_RENDER_DIMENSION,
    ) -> bytes:
        """Render a 1-based page into PNG bytes cleanly closing PDFium bitmaps (including forms/annots)."""
        with _PDFIUM_LOCK:
            doc = None
            page = None
            bitmap = None
            try:
                # CRITICAL: init_forms() MUST run right after opening the PDF, BEFORE len(doc)
                # and doc.get_page(), otherwise page.formenv is None and FPDF_FFLDraw never runs
                # (leaving VGCA / digital-signature Widget numbers & dates completely blank).
                doc = _open_pdf_document(file_path, init_forms=True)
                page_count = max(1, len(doc))
                self._validate_page_number(page_number, page_count)
                page = doc.get_page(page_number - 1)
                page_w_pt = float(page.get_width())
                page_h_pt = float(page.get_height())
                try:
                    fsize = os.path.getsize(to_windows_long_path(file_path))
                except OSError:
                    fsize = 0
                is_heavy_cad_page = (
                    (fsize // page_count) >= 15 * 1024 * 1024
                    and max(page_w_pt, page_h_pt) > _LARGE_PAGE_PT_THRESHOLD
                )
                eff_cap = (
                    min(int(max_dimension), 1280)
                    if (is_heavy_cad_page and max_dimension and max_dimension > 0)
                    else max_dimension
                )
                scale = _compute_clamped_scale(page_w_pt, page_h_pt, dpi, eff_cap)
                if is_heavy_cad_page:
                    bitmap = page.render(
                        scale=scale,
                        may_draw_forms=False,
                        draw_annots=False,
                        no_smoothpath=True,
                        no_smoothtext=True,
                        no_smoothimage=True,
                    )
                else:
                    bitmap = page.render(
                        scale=scale,
                        may_draw_forms=True,
                        draw_annots=True,
                    )
                pil_image = bitmap.to_pil()
                buffer = io.BytesIO()
                try:
                    eff_max = _effective_max_dimension(page_w_pt, page_h_pt, max_dimension)
                    if eff_max and eff_max > 0:
                        pw, ph = pil_image.size
                        longest = max(pw, ph)
                        if longest > eff_max:
                            ratio = float(eff_max) / float(longest)
                            resized = pil_image.resize(
                                (max(1, int(pw * ratio)), max(1, int(ph * ratio))),
                                resample=Image.Resampling.LANCZOS,
                            )
                            pil_image.close()
                            pil_image = resized
                    pil_image.save(buffer, format="PNG", compress_level=1)
                    return buffer.getvalue()
                finally:
                    pil_image.close()
                    buffer.close()
            finally:
                if bitmap is not None:
                    bitmap.close()
                if page is not None:
                    page.close()
                if doc is not None:
                    doc.close()
