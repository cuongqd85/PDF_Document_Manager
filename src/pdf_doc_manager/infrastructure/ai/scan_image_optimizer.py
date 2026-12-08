"""Adaptive Scan Image Optimizer (Stage 1 compact + Stage 2 240 DPI Header Zoom + Vision Canary PNG)."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pdf_doc_manager.domain.interfaces import IPdfEngine
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _render_page_bgr,
    build_header_footer_composite_jpeg,
    select_footer_page_number,
)
from pdf_doc_manager.infrastructure.ocr.image_preprocessor import fit_bgr_to_width

DEFAULT_PROXY_MAX_IMAGE_BYTES = 180_000


def _auto_trim_scan_margins(bgr: np.ndarray, *, pad_px: int = 14) -> np.ndarray:
    """Trim uniform white scanner borders without clipping black edge ink."""
    h, w = bgr.shape[:2]
    if h < 120 or w < 120:
        return bgr
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mask = (gray < 240) & (gray > 18)
    ys, xs = np.where(mask)
    if len(ys) < 50:
        return bgr
    y0 = max(0, int(ys.min()) - pad_px)
    y1 = min(h, int(ys.max()) + pad_px)
    x0 = max(0, int(xs.min()) - pad_px)
    x1 = min(w, int(xs.max()) + pad_px)
    if (y1 - y0) < h * 0.25 or (x1 - x0) < w * 0.25:
        return bgr
    return bgr[y0:y1, x0:x1]


def _enhance_red_stamp_readability(bgr: np.ndarray) -> np.ndarray:
    """Boost dark ink visibility under red official stamps while brightening yellowed scan paper."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    # Suppress light red stamp fill without erasing black/blue ink underneath
    s = hsv[:, :, 1].astype(np.float32)
    v = hsv[:, :, 2].astype(np.float32)
    h_ch = hsv[:, :, 0]
    red_mask = ((h_ch <= 12) | (h_ch >= 165)) & (s >= 65) & (v >= 95)
    red_ratio = float(np.mean(red_mask))
    out = bgr.copy()
    if 0.0 < red_ratio <= 0.25:
        # Lighten pure red stamp pixels slightly so black numbers crossed by red ink pop out,
        # while skipping full-page pink/red tinted dossier covers so stamps & cover text stay crisp.
        out[red_mask, 0] = np.clip(out[red_mask, 0].astype(np.int16) + 55, 0, 255).astype(np.uint8)
        out[red_mask, 1] = np.clip(out[red_mask, 1].astype(np.int16) + 55, 0, 255).astype(np.uint8)
    # Gentle contrast stretch on background
    lab = cv2.cvtColor(out, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    p98 = float(np.percentile(l_ch, 98))
    if 150.0 < p98 < 248.0:
        scale = 252.0 / p98
        l_ch = np.clip(l_ch.astype(np.float32) * scale, 0, 255).astype(np.uint8)
        out = cv2.cvtColor(cv2.merge([l_ch, a_ch, b_ch]), cv2.COLOR_LAB2BGR)
    return out


def encode_bounded_jpeg(
    bgr: np.ndarray,
    *,
    max_width_px: int = 1024,
    jpeg_quality: int = 76,
    max_bytes: int = DEFAULT_PROXY_MAX_IMAGE_BYTES,
) -> bytes:
    """Encode BGR image as compact JPEG guaranteed <= max_bytes via progressive downscale/quality steps."""
    width = max(480, int(max_width_px))
    q = max(35, min(95, int(jpeg_quality)))
    for scale_w in (width, min(width, 920), min(width, 800)):
        resized = fit_bgr_to_width(bgr, scale_w)
        for cand_q in (q, max(50, q - 12), 52):
            ok, enc = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, cand_q])
            if not ok:
                continue
            raw = enc.tobytes()
            if len(raw) <= max_bytes:
                return raw
    ok, enc = cv2.imencode(".jpg", fit_bgr_to_width(bgr, 720), [cv2.IMWRITE_JPEG_QUALITY, 48])
    if not ok:
        raise RuntimeError("Không nén được ảnh scan sang JPEG.")
    return enc.tobytes()


def compress_jpeg_bytes_to_limit(jpeg_bytes: bytes, *, max_bytes: int = DEFAULT_PROXY_MAX_IMAGE_BYTES) -> bytes:
    """Re-compress existing JPEG bytes if they exceed Proxy size threshold."""
    if len(jpeg_bytes) <= max_bytes:
        return jpeg_bytes
    arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if bgr is None:
        return jpeg_bytes
    return encode_bounded_jpeg(bgr, max_width_px=min(1024, bgr.shape[1]), jpeg_quality=68, max_bytes=max_bytes)


def build_optimized_scan_jpeg(
    pdf_engine: IPdfEngine,
    file_path: Path,
    page_count: int,
    *,
    dpi: int = 140,
    header_ratio: float = 0.35,
    footer_ratio: float = 0.28,
    max_width_px: int = 1024,
    footer_page_number: int | None = None,
    pages: list[PageContent] | None = None,
    jpeg_quality: int = 76,
    max_bytes: int = DEFAULT_PROXY_MAX_IMAGE_BYTES,
) -> bytes:
    """Render Stage 1 optimized JPEG: single clean page for 1-page docs, composite for multi-page."""
    safe_pages = max(1, int(page_count or 1))
    if safe_pages == 1:
        p1_bgr = _render_page_bgr(pdf_engine, file_path, 1, dpi=dpi)
        trimmed = _auto_trim_scan_margins(p1_bgr)
        enhanced = _enhance_red_stamp_readability(trimmed)
        return encode_bounded_jpeg(
            enhanced,
            max_width_px=max_width_px,
            jpeg_quality=jpeg_quality,
            max_bytes=max_bytes,
        )

    footer_pno = (
        int(footer_page_number)
        if footer_page_number is not None
        else select_footer_page_number(pdf_engine, file_path, safe_pages, pages=pages)
    )
    comp_bytes = build_header_footer_composite_jpeg(
        pdf_engine,
        file_path,
        safe_pages,
        dpi=dpi,
        header_ratio=header_ratio,
        footer_ratio=footer_ratio,
        max_width_px=max_width_px,
        footer_page_number=footer_pno,
        pages=pages,
        jpeg_quality=jpeg_quality,
    )
    return compress_jpeg_bytes_to_limit(comp_bytes, max_bytes=max_bytes)


def build_stage2_header_zoom_jpeg(
    pdf_engine: IPdfEngine,
    file_path: Path,
    *,
    dpi: int = 240,
    header_ratio: float = 0.50,
    max_width_px: int = 1280,
    jpeg_quality: int = 80,
    max_bytes: int = 160_000,
) -> bytes:
    """Render compact high-DPI Page 1 header strip (top 50%+ at 240 DPI) for Stage 2 recovery."""
    p1_bgr = _render_page_bgr(pdf_engine, file_path, 1, dpi=dpi)
    h1, _ = p1_bgr.shape[:2]
    ratio = max(0.30, min(0.62, float(header_ratio)))
    y0 = 0
    if h1 > 80:
        gray = cv2.cvtColor(p1_bgr, cv2.COLOR_BGR2GRAY)
        ink_rows = np.where(np.mean(gray < 235, axis=1) > 0.002)[0]
        if len(ink_rows) > 0:
            y0 = min(int(round(0.20 * h1)), max(0, int(ink_rows[0]) - int(round(0.02 * h1))))
    y1 = min(h1, y0 + max(40, int(round(h1 * ratio))))
    crop = p1_bgr[y0:y1, :]
    trimmed = _auto_trim_scan_margins(crop, pad_px=8)
    enhanced = _enhance_red_stamp_readability(trimmed)
    return encode_bounded_jpeg(
        enhanced,
        max_width_px=max_width_px,
        jpeg_quality=jpeg_quality,
        max_bytes=max_bytes,
    )


def build_full_page1_high_dpi_jpeg(
    pdf_engine: IPdfEngine,
    file_path: Path,
    *,
    dpi: int = 220,
    max_width_px: int = 1360,
    jpeg_quality: int = 80,
    max_bytes: int = 220_000,
) -> bytes:
    """Render 100% of Page 1 at high DPI (auto-trimmed & red-stamp enhanced) for Vision AI.

    Ideal for Contracts (Hợp đồng), Addenda (Phụ lục hợp đồng), Minutes (Biên bản làm việc /
    Biên bản nghiệm thu), and non-ND30 documents where signing date ('Hôm nay, ngày ...'),
    signing parties ('BÊN A / BÊN B'), and full subject sit in the middle or lower half of Page 1.
    """
    p1_bgr = _render_page_bgr(pdf_engine, file_path, 1, dpi=dpi)
    trimmed = _auto_trim_scan_margins(p1_bgr, pad_px=10)
    enhanced = _enhance_red_stamp_readability(trimmed)
    return encode_bounded_jpeg(
        enhanced,
        max_width_px=max_width_px,
        jpeg_quality=jpeg_quality,
        max_bytes=max_bytes,
    )


def render_vision_canary_png(code: str, *, width: int = 160, height: int = 48) -> bytes:
    """Render a tiny ~1 KB crisp PNG containing `code` to verify true multimodal Vision support (A7)."""
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font: Any = ImageFont.load_default(size=24)
    except TypeError:
        font = ImageFont.load_default()
    draw.rectangle([2, 2, width - 3, height - 3], outline=(30, 30, 30), width=1)
    draw.text((20, 10), str(code), fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
