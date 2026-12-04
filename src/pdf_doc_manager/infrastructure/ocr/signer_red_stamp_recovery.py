"""Red-channel signature recovery pass for retrieving signer_name under red official stamps."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, OcrStatus, ReviewStatus, TextSource
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import (
    BoundingBox,
    ExtractionResult,
    FieldTrace,
    PageContent,
    PageTextBlock,
)
from pdf_doc_manager.domain.validation import DocumentCrossValidator
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)
from pdf_doc_manager.infrastructure.extraction.signer_parser import (
    _PERSON_NAME_RE,
    extract_signer,
    has_signer_authority_cue,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("ocr.signer_red_stamp_recovery")

_DEFAULT_MAX_DIMENSION = 2800

_NON_PERSON_NAME_PHRASES: tuple[str, ...] = (
    "CONG HOA",
    "DOC LAP",
    "HANH PHUC",
    "VIET NAM",
    "UY BAN",
    "NHAN DAN",
    "GIAM DOC",
    "CHU TICH",
    "PHO CHU TICH",
    "PHO GIAM DOC",
    "CHANH VAN PHONG",
    "TRUONG BAN",
    "CUC TRUONG",
    "BO TRUONG",
    "BAN QUAN LY",
    "DUONG SAT",
    "NOI NHAN",
    "KINH GUI",
    "QUYET DINH",
    "CONG VAN",
    "THONG BAO",
    "HA NOI",
    "BAC NINH",
    "DA KY",
    "KY TEN",
)


def _token_should_stop(cancellation_token: Any | None) -> bool:
    if cancellation_token is None:
        return False
    fn = getattr(cancellation_token, "should_stop", None)
    if callable(fn):
        return bool(fn())
    fn_cancel = getattr(cancellation_token, "is_cancelled", None)
    return bool(fn_cancel()) if callable(fn_cancel) else False


def isolate_red_channel_for_dark_ink(
    bgr: np.ndarray,
    *,
    upscale_factor: float = 2.0,
    max_dimension: int = _DEFAULT_MAX_DIMENSION,
) -> np.ndarray:
    """Suppress red official stamp ink using Red channel + local contrast enhancement while keeping dark ink."""
    if bgr.size == 0:
        return bgr
    if bgr.ndim == 2:
        work = bgr.copy()
    else:
        red = bgr[:, :, 2].astype(np.float32)
        min_bg = np.minimum(bgr[:, :, 0], bgr[:, :, 1]).astype(np.float32)
        # Red stamps have high Red and much lower Green/Blue; lift stamp pixels toward white while dark ink stays dark
        red_dominant = (red > 85.0) & ((red - min_bg) > 35.0)
        lifted = red.copy()
        lifted[red_dominant] = np.minimum(255.0, red[red_dominant] * 1.18 + 30.0)
        work = np.clip(lifted, 0, 255).astype(np.uint8)

    # Mild normalization + CLAHE to sharpen faint printed signer letters without breaking diacritics
    work = cv2.normalize(work, None, alpha=0, beta=255, norm_type=cv2.NORM_MINMAX)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    work = clahe.apply(work)

    if upscale_factor > 1.05:
        h, w = work.shape[:2]
        longest = max(h, w)
        eff_factor = float(upscale_factor)
        if longest * eff_factor > max_dimension and longest > 0:
            eff_factor = float(max_dimension) / float(longest)
        if eff_factor > 1.05:
            work = cv2.resize(
                work,
                (max(1, int(w * eff_factor)), max(1, int(h * eff_factor))),
                interpolation=cv2.INTER_CUBIC,
            )
    return work


def crop_signature_region(
    bgr: np.ndarray,
    last_page: PageContent,
) -> tuple[np.ndarray, int, int]:
    """Crop the right-hand signature region (anchored on title/Nơi nhận or lower-right 45% footer).

    Returns `(cropped_bgr, x_offset_px, y_offset_px)`.
    """
    h, w = bgr.shape[:2]
    if h <= 0 or w <= 0:
        return bgr, 0, 0

    anchor_ratios: list[float] = []
    ph_ref = float(last_page.page_height or 0.0)
    if last_page.blocks:
        if ph_ref <= 0.0:
            ph_ref = max(
                (
                    float(b.bbox.page_height or b.bbox.y1)
                    for b in last_page.blocks
                    if b.bbox is not None
                ),
                default=0.0,
            )
        if ph_ref > 0.0:
            for b in last_page.blocks:
                if b.bbox is None or not (b.text or "").strip():
                    continue
                if has_signer_authority_cue(b.text):
                    ratio = max(0.0, min(1.0, float(b.bbox.y0) / ph_ref))
                    if ratio >= 0.05:
                        anchor_ratios.append(ratio)

    if anchor_ratios:
        y_start_ratio = max(0.0, min(anchor_ratios) - 0.05)
        y_end_ratio = min(1.0, max(y_start_ratio + 0.30, min(anchor_ratios) + 0.42))
    elif last_page.page_number > 1 and len((last_page.raw_text or "").strip()) < 900:
        y_start_ratio = 0.08
        y_end_ratio = 0.98
    else:
        y_start_ratio = 0.55
        y_end_ratio = 1.00

    x0 = max(0, min(w - 1, int(0.35 * w)))
    y0 = max(0, min(h - 1, int(y_start_ratio * h)))
    y1 = max(y0 + 1, min(h, int(y_end_ratio * h)))
    return bgr[y0:y1, x0:w].copy(), x0, y0


def _looks_like_person_name(cand: str) -> bool:
    clean = normalize_inline_whitespace(cand).strip(" .;,:")
    if not clean or len(clean) < 5 or any(ch.isdigit() for ch in clean):
        return False
    words = clean.split()
    if not (2 <= len(words) <= 5):
        return False
    if not _PERSON_NAME_RE.match(clean):
        return False
    up = to_matching_upper(clean)
    if any(bad in up for bad in _NON_PERSON_NAME_PHRASES):
        return False
    return True


def _extract_name_after_title_lines(ocr_text: str) -> str | None:
    lines = [normalize_inline_whitespace(ln) for ln in (ocr_text or "").splitlines() if ln.strip()]
    seen_title = False
    for ln in lines:
        up = to_matching_upper(ln)
        if has_signer_authority_cue(ln) and not up.startswith("NOI NHAN"):
            seen_title = True
            continue
        if "(KY" in up or "DA KY" in up or up.startswith("NOI NHAN"):
            continue
        if seen_title and _looks_like_person_name(ln):
            return ln.strip(" .;,:")
    # Fallback: scan bottom-up for clean Title Case Vietnamese name inside the right signature crop
    for ln in reversed(lines):
        if _looks_like_person_name(ln):
            return ln.strip(" .;,:")
    return None


def _render_page_for_signer(
    pdf_engine: IPdfEngine,
    file_path: Path,
    page_number: int,
    dpi: int,
) -> np.ndarray | None:
    render_bgr = getattr(pdf_engine, "render_page_bgr", None)
    if callable(render_bgr):
        try:
            return render_bgr(file_path, page_number, dpi=dpi)
        except Exception as exc:
            logger.debug("render_page_bgr thất bại ở trang %d (%s): %s", page_number, file_path, exc)
    try:
        png_bytes = pdf_engine.render_page_image(file_path, page_number, dpi=dpi)
        arr = np.frombuffer(png_bytes, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception as exc:
        logger.debug("render_page_image thất bại ở trang %d (%s): %s", page_number, file_path, exc)
        return None


def recover_signer_under_red_stamp(
    file_path: Path,
    last_page: PageContent,
    result: ExtractionResult,
    *,
    pdf_engine: IPdfEngine,
    ocr_engine: IOcrEngine,
    ocr_config: OcrConfig | None = None,
    confidence_scorer: ConfidenceScorer | None = None,
    cancellation_token: Any | None = None,
    pre_rendered_bgr: np.ndarray | None = None,
    force_run: bool = False,
) -> ExtractionResult:
    """Run one Red-channel OCR pass over the signature box to recover signer_name under a red seal."""
    if result.signer_name:
        return result
    if result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
        return result
    if _token_should_stop(cancellation_token):
        return result
    if not file_path.is_file():
        return result
    if not force_run and not (
        has_signer_authority_cue(last_page.raw_text) or bool(result.signer_title)
    ):
        return result

    cfg = ocr_config or OcrConfig()
    scorer = confidence_scorer or ConfidenceScorer()
    if not ocr_engine.is_available(cfg.language):
        return result

    dpi = 300
    bgr = (
        pre_rendered_bgr
        if pre_rendered_bgr is not None
        else _render_page_for_signer(pdf_engine, file_path, last_page.page_number, dpi)
    )
    if bgr is None or bgr.size == 0 or _token_should_stop(cancellation_token):
        return result

    crop_bgr, x_off, y_off = crop_signature_region(bgr, last_page)
    if crop_bgr.size == 0:
        return result

    clean_gray = isolate_red_channel_for_dark_ink(
        crop_bgr, upscale_factor=2.0, max_dimension=_DEFAULT_MAX_DIMENSION
    )
    ok, encoded = cv2.imencode(".png", clean_gray, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        return result

    ocr_res = ocr_engine.ocr_image(
        encoded.tobytes(),
        page_number=last_page.page_number,
        language=cfg.language,
        psm=6,
        single_thread=True,
        cancellation_token=cancellation_token,
    )
    if ocr_res.status != OcrStatus.SUCCESS or not (ocr_res.text or "").strip():
        return result

    ch, cw = clean_gray.shape[:2]
    orig_ch, orig_cw = crop_bgr.shape[:2]
    scale_x = (float(orig_cw) / float(cw)) if cw > 0 else 1.0
    scale_y = (float(orig_ch) / float(ch)) if ch > 0 else 1.0
    full_h, full_w = bgr.shape[:2]

    mapped_blocks: list[PageTextBlock] = []
    for blk in ocr_res.blocks:
        if blk.bbox is None:
            mapped_blocks.append(blk)
            continue
        mapped_blocks.append(
            PageTextBlock(
                text=blk.text,
                confidence=blk.confidence,
                bbox=BoundingBox(
                    x0=x_off + blk.bbox.x0 * scale_x,
                    y0=y_off + blk.bbox.y0 * scale_y,
                    x1=x_off + blk.bbox.x1 * scale_x,
                    y1=y_off + blk.bbox.y1 * scale_y,
                    page_width=float(full_w),
                    page_height=float(full_h),
                ),
            )
        )

    synthetic_page = PageContent(
        page_number=last_page.page_number,
        raw_text=ocr_res.text,
        text_source=TextSource.OCR,
        ocr_confidence=ocr_res.mean_confidence,
        blocks=mapped_blocks,
        page_width=float(full_w),
        page_height=float(full_h),
    )
    sig_trace, recovered_title = extract_signer(
        analyze_document_layout([synthetic_page]),
        scorer=scorer,
    )

    recovered_name = sig_trace.current_value
    if not recovered_name or not _looks_like_person_name(recovered_name):
        fallback_name = _extract_name_after_title_lines(ocr_res.text)
        if fallback_name:
            recovered_name = fallback_name

    if not recovered_name or not _looks_like_person_name(recovered_name):
        return result

    breakdown = scorer.build_breakdown(
        text_source=TextSource.OCR,
        ocr_confidence=ocr_res.mean_confidence or 0.80,
        structure_confidence=0.90,
        rule_confidence=0.88,
        dictionary_fuzzy_confidence=0.88 if (recovered_title or result.signer_title) else 0.72,
    )
    status = scorer.classify_confidence(breakdown.combined_confidence)
    final_trace = FieldTrace(
        field_name="signer_name",
        raw_extracted_value=recovered_name,
        normalized_value=recovered_name,
        current_value=recovered_name,
        source_page=last_page.page_number,
        bbox=sig_trace.bbox,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.LAYOUT_ZONE,
        extraction_rule="red_stamp_channel_recovery",
        text_source=TextSource.OCR,
        review_status=status,
        candidates=[
            {
                "rule": "red_stamp_channel_recovery",
                "ocr_confidence": round(float(ocr_res.mean_confidence or 0.0), 4),
                "recovered_title": recovered_title or result.signer_title,
                "recovered_name": recovered_name,
            }
        ],
    )
    result.signer_name = recovered_name
    if not result.signer_title and recovered_title:
        result.signer_title = recovered_title
    result.field_traces["signer_name"] = final_trace
    DocumentCrossValidator(scorer).validate(result)
    logger.info(
        "Khôi phục người ký dưới dấu đỏ trang %d (%s): signer_name=%s, signer_title=%s",
        last_page.page_number,
        file_path.name,
        result.signer_name,
        result.signer_title,
    )
    return result
