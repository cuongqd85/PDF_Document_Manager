"""Targeted Header-Region OCR & Multi-Profile Cross-Validation for incomplete, scanned, or digitally-signed PDFs."""

from __future__ import annotations

import inspect
import re
import unicodedata
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, wait as cf_wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pdf_doc_manager.infrastructure.ocr.pil_image_ops import (
    decode_bgr,
    encode_png,
    resize_array,
)
import numpy as np

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import (
    ExtractionMethod,
    OcrStatus,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import (
    BoundingBox,
    ExtractionResult,
    FieldTrace,
    PageContent,
    PageTextBlock,
    PreprocessingProfile,
)
from pdf_doc_manager.domain.validation import DocumentCrossValidator
from pdf_doc_manager.infrastructure.concurrency import (
    SharedWorkerPoolManager,
    get_default_pool_manager,
)
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    compact_doc_number_separators,
    extract_blank_doc_number_suffix,
    extract_doc_number,
    has_confusable_digit_diff,
    is_valid_doc_number_structure,
    normalize_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    evaluate_native_header_fields,
)
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import classify_doc_type
from pdf_doc_manager.infrastructure.extraction.dossier_group_classifier import (
    classify_dossier_group,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    to_matching_lower,
    to_matching_upper,
)
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    assess_summary_quality,
    clean_summary_ocr_artifacts,
    extract_summary,
)
from pdf_doc_manager.infrastructure.ocr.preprocessor import (
    ImageDiagnostics,
    ImagePreprocessor,
)
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("ocr.header_analyzer")


def _count_nfd_marks(token: str) -> int:
    """Count NFD combining diacritics plus Vietnamese đ/Đ without inventing characters."""
    decomposed = unicodedata.normalize("NFD", token or "")
    marks = sum(1 for ch in decomposed if unicodedata.combining(ch) > 0)
    marks += sum(1 for ch in (token or "") if ch in ("đ", "Đ"))
    return marks


@dataclass(slots=True)
class FieldCandidate:
    """One observed candidate value for a metadata field from PDF_TEXT or an OCR pass."""

    raw_value: str
    normalized_value: str
    source_kind: str  # "PDF_TEXT" | "OCR_FULL_PAGE" | "OCR_HEADER" | "OCR_FOCUSED_STRIP"
    profile_name: str
    ocr_confidence: float
    structure_score: float
    bbox: BoundingBox | None = None
    extraction_rule: str = ""


@dataclass(slots=True)
class ReconciliationOutcome:
    """Result of cross-validating candidates across PDF_TEXT and OCR profiles."""

    winning_raw: str | None
    winning_normalized: str | None
    winning_source: TextSource
    winning_profile: str | None
    winning_ocr_confidence: float | None
    winning_bbox: BoundingBox | None
    winning_rule: str
    has_conflict: bool
    agreement_boost: float
    candidates_summary: list[dict[str, Any]] = field(default_factory=list)


_SOURCE_WEIGHTS: dict[str, float] = {
    "PDF_TEXT": 1.10,
    "OCR_FOCUSED_STRIP": 1.25,
    "OCR_HEADER": 1.00,
    "OCR_FULL_PAGE": 0.78,
}


def reconcile_candidates(
    candidates: list[FieldCandidate],
    *,
    field_name: str,
) -> ReconciliationOutcome | None:
    """Cross-validate and select the best candidate or detect unresolvable conflicts."""
    valid = [c for c in candidates if c.normalized_value and c.raw_value]
    if not valid:
        return None

    groups: dict[str, list[FieldCandidate]] = {}
    for cand in valid:
        groups.setdefault(cand.normalized_value, []).append(cand)

    scored: list[tuple[float, str, list[FieldCandidate]]] = []
    for norm_val, items in groups.items():
        distinct_sources = {(it.source_kind, it.profile_name) for it in items}
        base_score = sum(
            _SOURCE_WEIGHTS.get(it.source_kind, 1.0)
            * max(0.25, min(1.0, it.ocr_confidence))
            * max(0.30, min(1.0, it.structure_score))
            for it in items
        )
        # Small diversity bonus when multiple distinct passes/profiles agree
        diversity_bonus = min(0.25, 0.08 * max(0, len(distinct_sources) - 1))
        scored.append((base_score + diversity_bonus, norm_val, items))

    scored.sort(key=lambda t: t[0], reverse=True)
    top_score, top_norm, top_items = scored[0]
    total_score = sum(s for s, _, _ in scored) or 1.0
    top_share = top_score / total_score

    # Red-stamp recovery rule: if a red_stamp profile cleanly recovers trailing suffix chars (e.g. UBND-KT -> UBND-KTN)
    if field_name == "doc_number" and len(scored) > 1:
        top_p, top_s = (top_norm.split("/", 1) + [""])[:2]
        for sc_val, cand_norm, cand_items in scored[1:]:
            c_p, c_s = (cand_norm.split("/", 1) + [""])[:2]
            if (
                c_p == top_p
                and len(c_s) > len(top_s)
                and len(c_s) - len(top_s) <= 2
                and c_s.startswith(top_s)
                and any("red_stamp" in it.profile_name for it in cand_items)
            ):
                top_score, top_norm, top_items = sc_val + top_score * 0.6, cand_norm, cand_items
                top_share = 0.85
                break

    other_groups = [(sc, n, its) for sc, n, its in scored if n != top_norm]
    has_conflict = False
    if other_groups:
        runner_score, runner_norm, runner_items = other_groups[0]
        pdf_values = {c.normalized_value for c in valid if c.source_kind == "PDF_TEXT"}
        high_ocr_values = {
            norm
            for _, norm, grp in scored
            if any(
                it.source_kind in ("OCR_HEADER", "OCR_FOCUSED_STRIP")
                and it.ocr_confidence >= 0.70
                for it in grp
            )
        }

        is_red_stamp_extension = (
            field_name == "doc_number"
            and top_norm.split("/", 1)[0] == runner_norm.split("/", 1)[0]
            and top_norm.startswith(runner_norm)
            and any("red_stamp" in it.profile_name for it in top_items)
        )

        if is_red_stamp_extension:
            has_conflict = False
        elif pdf_values and high_ocr_values and pdf_values != high_ocr_values:
            # Explicit disagreement between native PDF_TEXT and header OCR -> must review
            has_conflict = True
        elif field_name == "doc_number" and has_confusable_digit_diff(top_norm, runner_norm):
            # Confusable digits (e.g. 8291 vs 8221): require clear high-DPI / focused consensus
            has_focused_top = any(
                it.source_kind in ("OCR_HEADER", "OCR_FOCUSED_STRIP") for it in top_items
            )
            only_fullpage_runner = all(
                it.source_kind == "OCR_FULL_PAGE" for it in runner_items
            )
            if not (
                has_focused_top
                and (
                    (only_fullpage_runner and len(top_items) >= 1 and top_share >= 0.55)
                    or (len(top_items) >= 2 and top_share >= 0.65)
                )
            ):
                has_conflict = True
        elif top_share < 0.72 and runner_score >= 0.50 * top_score:
            has_conflict = True

    rep = max(
        top_items,
        key=lambda c: (
            _SOURCE_WEIGHTS.get(c.source_kind, 1.0),
            c.ocr_confidence,
            c.structure_score,
        ),
    )

    winning_source = (
        TextSource.PDF_TEXT
        if any(c.source_kind == "PDF_TEXT" for c in top_items) and not has_conflict
        else TextSource.OCR
    )
    ocr_confs = [c.ocr_confidence for c in top_items if c.source_kind != "PDF_TEXT"]
    winning_ocr_conf = (
        round(max(ocr_confs), 4)
        if ocr_confs
        else (1.0 if winning_source == TextSource.PDF_TEXT else None)
    )

    agreement_boost = 0.0
    if not has_conflict and len({(c.source_kind, c.profile_name) for c in top_items}) >= 2:
        agreement_boost = 0.04

    summary_list: list[dict[str, Any]] = []
    for score_val, norm_val, items in scored:
        best_it = max(items, key=lambda c: c.ocr_confidence)
        summary_list.append(
            {
                "value": best_it.raw_value,
                "normalized": norm_val,
                "count": len(items),
                "sources": sorted({f"{it.source_kind}:{it.profile_name}" for it in items}),
                "max_ocr_conf": round(max(it.ocr_confidence for it in items), 4),
                "score": round(score_val, 3),
            }
        )

    return ReconciliationOutcome(
        winning_raw=rep.raw_value,
        winning_normalized=top_norm,
        winning_source=winning_source,
        winning_profile=rep.profile_name if rep.source_kind != "PDF_TEXT" else None,
        winning_ocr_confidence=winning_ocr_conf,
        winning_bbox=next((c.bbox for c in top_items if c.bbox is not None), rep.bbox),
        winning_rule=rep.extraction_rule,
        has_conflict=has_conflict,
        agreement_boost=agreement_boost,
        candidates_summary=summary_list,
    )


class HeaderOcrAnalyzer:
    """Runs targeted, layout-aware multi-profile OCR on Page 1 header & cross-validates results."""

    def __init__(
        self,
        *,
        pdf_engine: IPdfEngine,
        ocr_engine: IOcrEngine,
        ocr_config: OcrConfig | None = None,
        preprocessor: ImagePreprocessor | None = None,
        confidence_scorer: ConfidenceScorer | None = None,
        pool_manager: SharedWorkerPoolManager | None = None,
    ) -> None:
        self.pdf_engine = pdf_engine
        self.ocr_engine = ocr_engine
        self.config = ocr_config or OcrConfig()
        self.pool_manager = pool_manager
        self.preprocessor = preprocessor or ImagePreprocessor(
            max_image_pixels=self.config.max_image_pixels,
            enable_red_stamp_suppression=self.config.enable_red_stamp_suppression,
        )
        self.scorer = confidence_scorer or ConfidenceScorer()

    @staticmethod
    def should_run_header_ocr(
        page1: PageContent,
        initial_result: ExtractionResult,
        *,
        has_signatures_or_annots: bool = False,
        annot_info: dict[str, object] | None = None,
    ) -> tuple[bool, list[str]]:
        """Decide whether targeted Page 1 header OCR is required beyond existing text/OCR."""
        # Skip Header OCR on non-text/CAD drawings and large-format engineering sheets (> A3)
        if initial_result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
            return False, []
        if str(initial_result.doc_type or "").strip().lower() == "bản vẽ":
            return False, []
        if max(float(page1.page_width or 0.0), float(page1.page_height or 0.0)) > 1250.0:
            return False, []
        reasons: list[str] = []
        dn = initial_result.field_traces.get("doc_number")
        dt = initial_result.field_traces.get("issue_date")
        iss = initial_result.field_traces.get("issuer_name")
        summ = initial_result.field_traces.get("summary")
        blank_suffix = extract_blank_doc_number_suffix(page1.raw_text)

        # Fast Path for clean PDF_TEXT pages: never run OCR unless header fields are missing/conflicted, font corrupt, or header annots exist
        if page1.text_source == TextSource.PDF_TEXT:
            tq_report = TextQualityChecker().evaluate_text(page1.raw_text, page_count=1)
            if tq_report.status == TextQualityStatus.ENCODING_ERROR:
                reasons.append("CORRUPT_TEXT_LAYER_FONT")

            gate = evaluate_native_header_fields(
                page1.raw_text,
                dn,
                iss,
                dt,
                blank_suffix=blank_suffix,
            )
            if "BLANK_DOC_NUMBER_PLACEHOLDER" in gate.reasons:
                reasons.append("BLANK_DOC_NUMBER_PLACEHOLDER")
            elif "INVALID_DOC_NUMBER" in gate.reasons:
                if dn is None or not dn.current_value:
                    reasons.append("MISSING_DOC_NUMBER")
                else:
                    reasons.append("LOW_DOC_NUMBER_CONFIDENCE")

            if "BLANK_ISSUE_DATE" in gate.reasons:
                reasons.append("BLANK_ISSUE_DATE")
            elif "INVALID_ISSUE_DATE" in gate.reasons:
                if dt is None or not dt.normalized_value:
                    reasons.append("MISSING_ISSUE_DATE")
                else:
                    reasons.append("LOW_ISSUE_DATE_CONFIDENCE")

            header_annot_count = (
                int(annot_info.get("header_annot_count", 0) or 0)
                if annot_info is not None
                else (1 if has_signatures_or_annots else 0)
            )
            if header_annot_count > 0 and not (
                gate.has_valid_doc_number and gate.has_valid_issuer
            ):
                reasons.append("PDF_HAS_HEADER_ANNOTATIONS")

            conflict_warnings = (
                WarningCode.TEXT_SOURCE_CONFLICT.value,
                WarningCode.DOC_NUMBER_CONFLICT.value,
                WarningCode.ISSUE_DATE_CONFLICT.value,
            )
            if any(w in initial_result.warning_codes for w in conflict_warnings):
                reasons.append("TEXT_OR_FIELD_CONFLICT")

            return bool(reasons), reasons

        if has_signatures_or_annots:
            reasons.append("PDF_HAS_SIGNATURE_OR_ANNOTATIONS")

        if dn is None or not dn.current_value:
            reasons.append("MISSING_DOC_NUMBER")
        elif dn.extraction_rule == "blank_doc_number_placeholder" or (
            blank_suffix is not None
            and (not dn.normalized_value or not re.match(r"^\d+", dn.normalized_value))
        ):
            reasons.append("BLANK_DOC_NUMBER_PLACEHOLDER")
        elif dn.review_status == ReviewStatus.REVIEW_REQUIRED or dn.confidence_score < 0.90:
            reasons.append("LOW_DOC_NUMBER_CONFIDENCE")

        if dt is None or not dt.normalized_value:
            reasons.append("MISSING_ISSUE_DATE")
        elif dt.review_status == ReviewStatus.REVIEW_REQUIRED or dt.confidence_score < 0.90:
            reasons.append("LOW_ISSUE_DATE_CONFIDENCE")

        if iss is None or not iss.current_value or iss.confidence_score < 0.80:
            reasons.append("LOW_OR_MISSING_ISSUER")

        if summ is None or not summ.current_value or summ.confidence_score < 0.85:
            reasons.append("LOW_OR_MISSING_SUMMARY")
        elif page1.text_source == TextSource.OCR:
            q = assess_summary_quality(summ.current_value, text_source=TextSource.OCR)
            if (
                q["has_garbage"]
                or q["suspect_ocr_accents"]
                or summ.review_status != ReviewStatus.AUTO_VERIFIED
            ):
                reasons.append("OCR_SUMMARY_QUALITY_CHECK")

        if page1.text_source == TextSource.OCR:
            issuer_txt = (iss.current_value or "") if iss else ""
            if any(tok in issuer_txt.upper() for tok in ("TINH ", "UY BAN", "THANH PHO", "BO GIAO")):
                reasons.append("OCR_ISSUER_ACCENT_CHECK")

        return bool(reasons), reasons

    @staticmethod
    def _estimate_top_header_bottom_fraction(page1: PageContent) -> float:
        """Tight top-band fraction covering Agency + Quốc hiệu + Số + Ngày (strictly above V/v/Body)."""
        if page1.blocks and page1.page_height and page1.page_height > 0:
            is_pdf_coords = page1.text_source == TextSource.PDF_TEXT
            for blk in page1.blocks:
                if blk.bbox is None:
                    continue
                up = to_matching_upper(blk.text)
                if up.startswith(("V/V", "VE VIEC", "KINH GUI", "QUYET DINH", "TO TRINH", "BAO CAO", "CAN CU")):
                    frac = (
                        1.0 - (blk.bbox.y1 / page1.page_height)
                        if is_pdf_coords
                        else blk.bbox.y0 / page1.page_height
                    )
                    if 0.14 <= frac <= 0.34:
                        return max(0.18, min(0.32, frac + 0.015))
        return 0.25

    @staticmethod
    def _estimate_header_bottom_fraction(page1: PageContent) -> float:
        """Estimate vertical extent of page 1 header from existing layout blocks."""
        if page1.blocks and page1.page_height and page1.page_height > 0:
            is_pdf_coords = page1.text_source == TextSource.PDF_TEXT
            for blk in page1.blocks:
                if blk.bbox is None:
                    continue
                up = to_matching_upper(blk.text)
                if any(
                    up.startswith(mk)
                    for mk in ("CAN CU", "THUC HIEN", "THEO DE NGHI", "DIEU 1", "NOI NHAN")
                ):
                    if is_pdf_coords:
                        # Convert PDF bottom-left coordinate to top-down fraction
                        frac = 1.0 - (blk.bbox.y1 / page1.page_height)
                    else:
                        frac = blk.bbox.y0 / page1.page_height
                    if 0.25 <= frac <= 0.62:
                        return max(0.36, min(0.56, frac + 0.03))
        return 0.48

    @staticmethod
    def _crop_bgr_array(
        bgr: np.ndarray,
        x0_frac: float,
        y0_frac: float,
        x1_frac: float,
        y1_frac: float,
    ) -> tuple[np.ndarray, int, int]:
        h, w = bgr.shape[:2]
        x0 = max(0, min(w - 1, int(w * x0_frac)))
        y0 = max(0, min(h - 1, int(h * y0_frac)))
        x1 = max(x0 + 1, min(w, int(w * x1_frac)))
        y1 = max(y0 + 1, min(h, int(h * y1_frac)))
        return bgr[y0:y1, x0:x1], x0, y0

    @classmethod
    def _crop_bgr(
        cls,
        bgr: np.ndarray,
        x0_frac: float,
        y0_frac: float,
        x1_frac: float,
        y1_frac: float,
    ) -> tuple[bytes, np.ndarray, int, int]:
        cropped, x0, y0 = cls._crop_bgr_array(bgr, x0_frac, y0_frac, x1_frac, y1_frac)
        return encode_png(cropped, compress_level=1), cropped, x0, y0

    def _can_parallelize_ocr(self) -> bool:
        return type(self.ocr_engine).__name__ in (
            "TesseractOcrEngine",
            "WinRtOcrEngine",
            "AutoOcrEngine",
        )

    @staticmethod
    def _token_should_stop(cancellation_token: Any | None) -> bool:
        if cancellation_token is None:
            return False
        fn = getattr(cancellation_token, "should_stop", None)
        if callable(fn):
            return bool(fn())
        fn_c = getattr(cancellation_token, "is_cancelled", None)
        return bool(fn_c()) if callable(fn_c) else False

    def _run_ocr_with_profile(
        self,
        crop_png: bytes | None,
        *,
        profile_name: str,
        psm: int = 6,
        crop_bgr: np.ndarray | None = None,
        precomputed_diag: ImageDiagnostics | None = None,
        cancellation_token: Any | None = None,
    ) -> tuple[str, float, list[PageTextBlock], PreprocessingProfile]:
        if self._token_should_stop(cancellation_token):
            return "", 0.0, [], PreprocessingProfile(name=profile_name)
        if profile_name == "none":
            if crop_png is None:
                if crop_bgr is None:
                    return "", 0.0, [], PreprocessingProfile(name="none")
                crop_png = self.preprocessor._encode_png(crop_bgr)
            proc_png = crop_png
            prof = PreprocessingProfile(name="none", notes=["Ảnh vùng header gốc."])
        elif crop_bgr is not None and hasattr(self.preprocessor, "preprocess_bgr"):
            proc_png, prof = self.preprocessor.preprocess_bgr(
                crop_bgr,
                override_profile=profile_name,
                precomputed_diag=precomputed_diag,
            )
        else:
            if crop_png is None:
                if crop_bgr is None:
                    return "", 0.0, [], PreprocessingProfile(name="none")
                crop_png = self.preprocessor._encode_png(crop_bgr)
            proc_png, prof = self.preprocessor.preprocess(
                crop_png, override_profile=profile_name
            )
        if self._token_should_stop(cancellation_token):
            return "", 0.0, [], prof
        ocr_kwargs: dict[str, Any] = {
            "page_number": 1,
            "language": self.config.language,
        }
        try:
            sig_params = inspect.signature(self.ocr_engine.ocr_image).parameters
            if "psm" in sig_params:
                ocr_kwargs["psm"] = psm
            if "single_thread" in sig_params:
                ocr_kwargs["single_thread"] = True
            if "cancellation_token" in sig_params and cancellation_token is not None:
                ocr_kwargs["cancellation_token"] = cancellation_token
        except (TypeError, ValueError):
            pass

        ocr_res = self.ocr_engine.ocr_image(proc_png, **ocr_kwargs)
        if ocr_res.status != OcrStatus.SUCCESS:
            return "", 0.0, [], prof
        return ocr_res.text, ocr_res.mean_confidence, ocr_res.blocks, prof

    @staticmethod
    def _map_bbox_to_full_page(
        bbox: BoundingBox | None,
        *,
        offset_x: int,
        offset_y: int,
        crop_scale_x: float,
        crop_scale_y: float,
        full_w: int,
        full_h: int,
    ) -> BoundingBox | None:
        if bbox is None:
            return None
        return BoundingBox(
            x0=round(offset_x + bbox.x0 / max(crop_scale_x, 0.1), 1),
            y0=round(offset_y + bbox.y0 / max(crop_scale_y, 0.1), 1),
            x1=round(offset_x + bbox.x1 / max(crop_scale_x, 0.1), 1),
            y1=round(offset_y + bbox.y1 / max(crop_scale_y, 0.1), 1),
            page_width=float(full_w),
            page_height=float(full_h),
        )

    def _focused_strip_candidates(
        self,
        crop_bgr: np.ndarray,
        blocks: list[PageTextBlock],
        target_line_bbox: BoundingBox | None,
        *,
        field_name: str,
        offset_x: int,
        offset_y: int,
        full_w: int,
        full_h: int,
        crop_scale_factor: float,
        expected_norm: str | None = None,
        cancellation_token: Any | None = None,
        blank_suffix_hint: str | None = None,
    ) -> list[FieldCandidate]:
        """Extract a tight 2x-upscaled strip around a candidate line and run focused --psm 7 OCR sequentially."""
        if target_line_bbox is None and not blocks:
            return []
        ch, cw = crop_bgr.shape[:2]
        bbox = target_line_bbox
        if bbox is None:
            return []

        x0 = max(0, int(bbox.x0 / max(crop_scale_factor, 0.1)) - 24)
        y0 = max(0, int(bbox.y0 / max(crop_scale_factor, 0.1)) - 14)
        x1 = min(cw, int(bbox.x1 / max(crop_scale_factor, 0.1)) + 90)
        y1 = min(ch, int(bbox.y1 / max(crop_scale_factor, 0.1)) + 16)
        if x1 - x0 < 30 or y1 - y0 < 12:
            return []

        strip = crop_bgr[y0:y1, x0:x1]
        up_strip = resize_array(
            strip,
            max(1, strip.shape[1] * 2),
            max(1, strip.shape[0] * 2),
            downscale=False,
        )

        if hasattr(self.preprocessor, "diagnose_bgr"):
            diag = self.preprocessor.diagnose_bgr(up_strip)
            strip_png: bytes | None = None
        else:
            strip_png = self.preprocessor._encode_png(up_strip)
            diag = self.preprocessor.diagnose(strip_png)

        if diag.has_red_stamp:
            profiles = ["red_stamp", "grayscale_contrast", "upscale_sharpen"]
        else:
            profiles = ["grayscale_contrast", "upscale_sharpen"]
            if diag.red_pixel_ratio >= 0.0003:
                profiles.append("red_stamp")

        found: list[FieldCandidate] = []
        mapped_box = BoundingBox(
            x0=float(offset_x + x0),
            y0=float(offset_y + y0),
            x1=float(offset_x + x1),
            y1=float(offset_y + y1),
            page_width=float(full_w),
            page_height=float(full_h),
        )

        for prof_name in profiles:
            if self._token_should_stop(cancellation_token):
                break
            txt, conf, _, used_prof = self._run_ocr_with_profile(
                strip_png,
                profile_name=prof_name,
                psm=7,
                crop_bgr=up_strip,
                precomputed_diag=diag,
                cancellation_token=cancellation_token,
            )
            if not txt.strip():
                continue
            page_obj = PageContent(
                page_number=1,
                raw_text=txt,
                text_source=TextSource.OCR,
                ocr_confidence=conf,
            )
            layout = analyze_document_layout([page_obj])
            tr = (
                extract_doc_number(layout, scorer=self.scorer)
                if field_name == "doc_number"
                else extract_issue_date(layout, scorer=self.scorer)
            )
            if (
                field_name == "doc_number"
                and (not tr.current_value or not tr.normalized_value)
                and blank_suffix_hint
            ):
                m_hand = re.search(
                    r"(?:S[ốoóồộỗổ]|SO|5O|S6)?\s*[:\.]?\s*(\d{1,5})\s*(?:/|\s*$|\s+"
                    + re.escape(blank_suffix_hint.split("-", 1)[0])
                    + r")",
                    txt.strip(),
                    re.IGNORECASE,
                )
                if m_hand:
                    cand_raw = f"{m_hand.group(1)}/{blank_suffix_hint}"
                    cand_norm = normalize_doc_number(cand_raw)
                    _, s_score = is_valid_doc_number_structure(cand_norm)
                    found.append(
                        FieldCandidate(
                            raw_value=cand_raw,
                            normalized_value=cand_norm,
                            source_kind="OCR_FOCUSED_STRIP",
                            profile_name=f"strip_{used_prof.name}_psm7",
                            ocr_confidence=max(0.1, conf),
                            structure_score=s_score,
                            bbox=mapped_box,
                            extraction_rule="handwritten_prefix_blank_suffix_fill",
                        )
                    )
                    continue
            if tr.current_value and tr.normalized_value:
                _, s_score = (
                    is_valid_doc_number_structure(tr.normalized_value)
                    if field_name == "doc_number"
                    else (True, 0.95)
                )
                cand = FieldCandidate(
                    raw_value=tr.raw_extracted_value or tr.current_value,
                    normalized_value=tr.normalized_value,
                    source_kind="OCR_FOCUSED_STRIP",
                    profile_name=f"strip_{used_prof.name}_psm7",
                    ocr_confidence=max(0.1, conf),
                    structure_score=s_score,
                    bbox=mapped_box,
                    extraction_rule=tr.extraction_rule or "focused_strip_psm7",
                )
                found.append(cand)
                if (
                    expected_norm is not None
                    and cand.normalized_value == expected_norm
                    and cand.ocr_confidence >= 0.85
                    and cand.structure_score >= 0.90
                ):
                    # Focused strip confirmed parent header candidate cleanly
                    break
        return found

    def _locate_summary_crop_box(
        self,
        page1: PageContent,
        cur_summ: FieldTrace | None,
        *,
        full_w: int,
        full_h: int,
    ) -> tuple[int, int, int, int] | None:
        """Compute left-column summary crop coordinates on full_bgr, avoiding right-side stamps."""
        if cur_summ is not None and cur_summ.bbox is not None:
            bw = float(cur_summ.bbox.page_width or page1.page_width or full_w)
            bh = float(cur_summ.bbox.page_height or page1.page_height or full_h)
            h_frac = (cur_summ.bbox.y1 - cur_summ.bbox.y0) / max(1.0, bh)
            x1_frac = cur_summ.bbox.x1 / max(1.0, bw)
            if 0.01 < h_frac <= 0.22 and 0.15 < x1_frac <= 0.64:
                sx = full_w / max(1.0, bw)
                sy = full_h / max(1.0, bh)
                x0 = max(0, int(cur_summ.bbox.x0 * sx) - max(24, int(0.015 * full_w)))
                y0 = max(0, int(cur_summ.bbox.y0 * sy) - max(10, int(0.004 * full_h)))
                x1 = min(int(full_w * 0.54), int(cur_summ.bbox.x1 * sx) + max(36, int(0.022 * full_w)))
                y1 = min(int(full_h * 0.45), int(cur_summ.bbox.y1 * sy) + max(18, int(0.008 * full_h)))
                if x1 - x0 >= 80 and y1 - y0 >= 30:
                    return x0, y0, x1, y1

        if page1.blocks and page1.page_width and page1.page_height:
            pw = float(page1.page_width)
            ph = float(page1.page_height)
            sx = full_w / max(1.0, pw)
            sy = full_h / max(1.0, ph)
            left_blocks = [
                b for b in page1.blocks
                if b.bbox is not None and b.bbox.x0 < 0.52 * pw and 0.08 * ph <= b.bbox.y0 <= 0.40 * ph
            ]
            start_y: float | None = None
            stop_y: float | None = None
            for b in sorted(left_blocks, key=lambda x: x.bbox.y0 if x.bbox else 0.0):
                up = to_matching_upper(b.text)
                if start_y is None and (up.startswith("V/V") or up.startswith("VE")):
                    start_y = b.bbox.y0  # type: ignore[union-attr]
                elif start_y is not None and up in ("KINH", "CAN", "THUC", "THEO"):
                    stop_y = b.bbox.y0  # type: ignore[union-attr]
                    break
            if start_y is not None:
                y_end = stop_y if stop_y is not None and stop_y > start_y else start_y + 0.10 * ph
                x0 = max(0, int(0.08 * full_w))
                x1 = min(int(full_w * 0.54), max(int((b.bbox.x1 if b.bbox else 0.45 * pw) * sx) for b in left_blocks) + 30)
                y0 = max(0, int(start_y * sy) - 10)
                y1 = min(int(full_h * 0.42), int(y_end * sy) + 14)
                if x1 - x0 >= 80 and y1 - y0 >= 30:
                    return x0, y0, x1, y1
        return None

    def _prepare_summary_passes(
        self,
        full_bgr: np.ndarray,
        page1: PageContent,
        cur_summ: FieldTrace | None,
        *,
        full_w: int,
        full_h: int,
        has_red_ink: bool,
    ) -> tuple[
        BoundingBox | None,
        list[tuple[str, bytes | None, str, np.ndarray, ImageDiagnostics | None]],
    ]:
        box = self._locate_summary_crop_box(page1, cur_summ, full_w=full_w, full_h=full_h)
        if box is None:
            return None, []
        sx0, sy0, sx1, sy1 = box
        crop_bgr = full_bgr[sy0:sy1, sx0:sx1]
        if crop_bgr.size == 0:
            return None, []
        if full_w < 2200:
            crop_bgr = resize_array(
                crop_bgr,
                max(1, crop_bgr.shape[1] * 2),
                max(1, crop_bgr.shape[0] * 2),
                downscale=False,
            )

        if hasattr(self.preprocessor, "diagnose_bgr"):
            crop_diag = self.preprocessor.diagnose_bgr(crop_bgr)
            crop_png: bytes | None = None
        else:
            crop_png = self.preprocessor._encode_png(crop_bgr)
            crop_diag = self.preprocessor.diagnose(crop_png)

        crop_bbox = BoundingBox(
            x0=float(sx0),
            y0=float(sy0),
            x1=float(sx1),
            y1=float(sy1),
            page_width=float(full_w),
            page_height=float(full_h),
        )

        # Complementary 3-pass summary OCR (preserves diacritic voting without redundant 2x/4th pass)
        red_present = (
            has_red_ink
            or crop_diag.has_red_stamp
            or crop_diag.red_pixel_ratio >= 0.0003
        )
        profile_names = (
            ("none", "upscale_sharpen", "red_stamp")
            if red_present
            else ("none", "grayscale_contrast", "upscale_sharpen")
        )
        passes: list[tuple[str, bytes | None, str, np.ndarray, ImageDiagnostics | None]] = [
            (prof, crop_png, f"summary:{prof}", crop_bgr, crop_diag)
            for prof in profile_names
        ]
        return crop_bbox, passes

    def _eval_summary_pass(
        self,
        pass_item: tuple[str, bytes | None, str, np.ndarray, ImageDiagnostics | None],
        *,
        cancellation_token: Any | None = None,
    ) -> dict[str, Any] | None:
        if self._token_should_stop(cancellation_token):
            return None
        prof_name, img_bytes, label, bgr_arr, pre_diag = pass_item
        txt, mean_c, _, _ = self._run_ocr_with_profile(
            img_bytes,
            profile_name=prof_name,
            psm=6,
            crop_bgr=bgr_arr,
            precomputed_diag=pre_diag,
            cancellation_token=cancellation_token,
        )
        if not txt.strip():
            return None
        # Clean leading 1-2 char bleed from line above and stop cleanly before Kính gửi / Căn cứ
        raw_lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        cleaned_lines: list[str] = []
        started_vv = False
        for ln in raw_lines:
            up_ln = to_matching_upper(ln)
            if not started_vv:
                if len(ln) <= 3 and not up_ln.startswith(("V/V", "VE")):
                    continue
                if re.match(r"^(?:V/V|V[Ii]V)\b", ln):
                    ln = re.sub(r"^V[Ii]v\b", "V/v", ln)
                    started_vv = True
                elif up_ln.startswith(("VE VIEC", "V/V")):
                    started_vv = True
            if re.match(r"^(?:KINH GUI|CAN CU|THUC HIEN|THEO DE NGHI|DIEU 1\b|NOI NHAN)", up_ln):
                break
            cleaned_lines.append(ln)
        if not cleaned_lines:
            return None
        raw_cand = "\n".join(cleaned_lines)
        norm_cand = clean_summary_ocr_artifacts(raw_cand)
        q = assess_summary_quality(norm_cand, text_source=TextSource.OCR, line_confidences=[mean_c])
        nfd_marks = sum(_count_nfd_marks(t) for t in norm_cand.split())
        return {
            "raw": raw_cand,
            "normalized": norm_cand,
            "profile": label,
            "ocr_conf": round(mean_c, 4),
            "has_garbage": q["has_garbage"],
            "suspect_accents": q["suspect_ocr_accents"],
            "nfd_marks": nfd_marks,
        }

    def _finalize_summary_results(
        self,
        observed: list[dict[str, Any]],
        crop_bbox: BoundingBox,
        cur_summ: FieldTrace | None,
    ) -> FieldTrace | None:
        if not observed:
            return None

        clean_cands = [c for c in observed if not c["has_garbage"] and c["normalized"]]
        pool = clean_cands or observed

        # Group by accent-stripped token sequence for evidence-only diacritic reconciliation
        seq_groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
        for cand in pool:
            key = tuple(to_matching_lower(t) for t in cand["normalized"].split())
            seq_groups.setdefault(key, []).append(cand)

        best_key, best_group = max(
            seq_groups.items(),
            key=lambda kv: (len(kv[1]), sum(item["ocr_conf"] for item in kv[1])),
        )

        # Single highest-scoring observed candidate preserves exact raw OCR output
        rep = max(
            best_group,
            key=lambda c: (not c["has_garbage"], c["ocr_conf"] * 100.0 + c["nfd_marks"] * 0.6),
        )

        has_accent_disagreement = False
        reconciled_text = rep["normalized"]
        used_profile = rep["profile"]
        if len(best_group) >= 2 and all(len(c["normalized"].split()) == len(best_key) for c in best_group):
            merged_tokens: list[str] = []
            high_group = [c for c in best_group if c["ocr_conf"] >= 0.70] or best_group
            for idx in range(len(best_key)):
                variants = [c["normalized"].split()[idx] for c in high_group]
                if len(set(variants)) > 1:
                    has_accent_disagreement = True
                counts = Counter(variants)
                max_conf_by_tok: dict[str, float] = {}
                for c in high_group:
                    tok = c["normalized"].split()[idx]
                    max_conf_by_tok[tok] = max(max_conf_by_tok.get(tok, 0.0), c["ocr_conf"])
                best_tok = max(
                    counts.keys(),
                    key=lambda tok: (_count_nfd_marks(tok), counts[tok], max_conf_by_tok.get(tok, 0.0)),
                )
                merged_tokens.append(best_tok)
            reconciled_text = clean_summary_ocr_artifacts(" ".join(merged_tokens))
            if reconciled_text != rep["normalized"]:
                used_profile = f"summary_multi_profile({'+'.join(c['profile'].split(':', 1)[-1] for c in high_group[:3])})"

        final_quality = assess_summary_quality(
            reconciled_text,
            text_source=TextSource.OCR,
            line_confidences=[c["ocr_conf"] for c in best_group],
            had_column_merge=False,
        )
        mean_ocr = round(sum(c["ocr_conf"] for c in best_group) / len(best_group), 4)
        min_ocr = min(c["ocr_conf"] for c in best_group)

        dict_conf = 0.90 if not final_quality["suspect_ocr_accents"] else 0.74
        rule_conf = 0.94 if not final_quality["has_garbage"] else 0.45
        has_blocking = bool(final_quality["has_garbage"])
        # Require explicit review if OCR profiles disagreed on diacritics or suspect accents remain
        has_soft = bool(
            has_accent_disagreement
            or final_quality["suspect_ocr_accents"]
            or min_ocr < 0.88
            or (cur_summ is not None and cur_summ.extraction_rule and assess_summary_quality(cur_summ.current_value or "", text_source=TextSource.OCR)["has_garbage"])
        )

        breakdown = self.scorer.build_breakdown(
            text_source=TextSource.OCR,
            ocr_confidence=min(mean_ocr, 0.6 * mean_ocr + 0.4 * min_ocr),
            structure_confidence=0.94,
            rule_confidence=rule_conf,
            dictionary_fuzzy_confidence=dict_conf,
        )
        status = self.scorer.classify_confidence(
            breakdown.combined_confidence,
            has_blocking_warning=has_blocking,
            has_soft_warning=has_soft,
        )

        cand_summary = [
            {
                "value": c["normalized"],
                "normalized": c["normalized"],
                "profile": c["profile"],
                "ocr_conf": c["ocr_conf"],
                "has_garbage": c["has_garbage"],
                "nfd_marks": c["nfd_marks"],
            }
            for c in observed
        ]

        return FieldTrace(
            field_name="summary",
            raw_extracted_value=rep["raw"],
            normalized_value=reconciled_text,
            current_value=reconciled_text,
            source_page=1,
            bbox=crop_bbox,
            confidence_score=breakdown.combined_confidence,
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod.LAYOUT_ZONE,
            extraction_rule="regex_vv_ve_viec" if to_matching_upper(reconciled_text).startswith(("V/V", "VE VIEC")) else "ocr_summary_crop",
            text_source=TextSource.OCR,
            review_status=status,
            preprocessing_profile=used_profile,
            candidates=cand_summary,
        )

    def _analyze_summary_region(
        self,
        full_bgr: np.ndarray,
        page1: PageContent,
        cur_summ: FieldTrace | None,
        *,
        full_w: int,
        full_h: int,
        has_red_ink: bool,
    ) -> FieldTrace | None:
        """Run isolated multi-profile OCR sequentially on left-column summary region."""
        crop_bbox, passes = self._prepare_summary_passes(
            full_bgr,
            page1,
            cur_summ,
            full_w=full_w,
            full_h=full_h,
            has_red_ink=has_red_ink,
        )
        if crop_bbox is None or not passes:
            return None
        observed = [
            res
            for item_arg in passes
            if (res := self._eval_summary_pass(item_arg)) is not None
        ]
        return self._finalize_summary_results(observed, crop_bbox, cur_summ)

    @staticmethod
    def _classify_annot_sides(
        annot_info: dict[str, object] | None,
        *,
        has_signatures_or_annots: bool,
    ) -> tuple[bool, bool]:
        if annot_info:
            rects = annot_info.get("annot_rects")
            pw = float(annot_info.get("page_width") or 0.0)
            ph = float(annot_info.get("page_height") or 0.0)
            if isinstance(rects, list) and rects and pw > 0 and ph > 0:
                left_hit = False
                right_hit = False
                for r in rects:
                    if not isinstance(r, dict):
                        continue
                    cx = (float(r.get("left", 0.0)) + float(r.get("right", 0.0))) / 2.0
                    cy_pdf = (float(r.get("bottom", 0.0)) + float(r.get("top", 0.0))) / 2.0
                    cy_top_frac = 1.0 - (cy_pdf / ph)
                    if cy_top_frac <= 0.45:
                        if cx <= 0.58 * pw:
                            left_hit = True
                        if cx >= 0.42 * pw:
                            right_hit = True
                return left_hit, right_hit
        if has_signatures_or_annots:
            return True, True
        return False, False

    def _run_left_header(
        self,
        full_bgr: np.ndarray,
        *,
        top_bottom: float,
        full_w: int,
        full_h: int,
        init_dn_norm: str | None,
        cancellation_token: Any | None = None,
        blank_suffix_hint: str | None = None,
    ) -> list[FieldCandidate]:
        crop_bgr, off_x, off_y = self._crop_bgr_array(
            full_bgr, 0.0, 0.0, 0.58, top_bottom
        )
        if hasattr(self.preprocessor, "diagnose_bgr"):
            diag = self.preprocessor.diagnose_bgr(crop_bgr)
            crop_png: bytes | None = None
        else:
            crop_png = self.preprocessor._encode_png(crop_bgr)
            diag = self.preprocessor.diagnose(crop_png)
        has_red = diag.has_red_stamp or diag.red_pixel_ratio >= 0.0003
        ordered_profiles = ["grayscale_contrast", "none"]
        if has_red:
            ordered_profiles.append("red_stamp")
        ordered_profiles.append("upscale_sharpen")
        if init_dn_norm is None or blank_suffix_hint is not None:
            ordered_profiles.append("adaptive")

        cands: list[FieldCandidate] = []
        strip_done = False
        first_norm: str | None = None
        first_conf: float = 0.0
        for idx, prof_name in enumerate(ordered_profiles):
            if self._token_should_stop(cancellation_token):
                break
            txt, mean_c, blocks, used_prof = self._run_ocr_with_profile(
                crop_png,
                profile_name=prof_name,
                psm=6,
                crop_bgr=crop_bgr,
                precomputed_diag=diag,
                cancellation_token=cancellation_token,
            )
            if not txt.strip():
                continue
            crop_scale = max(1.0, used_prof.upscale_factor)
            page_obj = PageContent(
                page_number=1,
                raw_text=txt,
                text_source=TextSource.OCR,
                ocr_confidence=mean_c,
                blocks=blocks,
                page_width=float(crop_bgr.shape[1]),
                page_height=float(crop_bgr.shape[0]),
            )
            layout = analyze_document_layout([page_obj])
            dn_tr = extract_doc_number(layout, scorer=self.scorer)
            if (
                dn_tr.extraction_rule == "blank_doc_number_placeholder"
                and dn_tr.bbox is not None
                and not strip_done
            ):
                strip_done = True
                cands.extend(
                    self._focused_strip_candidates(
                        crop_bgr,
                        blocks,
                        dn_tr.bbox,
                        field_name="doc_number",
                        offset_x=off_x,
                        offset_y=off_y,
                        full_w=full_w,
                        full_h=full_h,
                        crop_scale_factor=crop_scale,
                        expected_norm=None,
                        cancellation_token=cancellation_token,
                        blank_suffix_hint=blank_suffix_hint,
                    )
                )
            if dn_tr.current_value and dn_tr.normalized_value:
                _, s_score = is_valid_doc_number_structure(dn_tr.normalized_value)
                line_ocr_c = (
                    dn_tr.confidence_breakdown.ocr_confidence
                    if dn_tr.confidence_breakdown
                    else mean_c
                )
                mapped_dn_box = self._map_bbox_to_full_page(
                    dn_tr.bbox,
                    offset_x=off_x,
                    offset_y=off_y,
                    crop_scale_x=crop_scale,
                    crop_scale_y=crop_scale,
                    full_w=full_w,
                    full_h=full_h,
                )
                cands.append(
                    FieldCandidate(
                        raw_value=dn_tr.raw_extracted_value or dn_tr.current_value,
                        normalized_value=dn_tr.normalized_value,
                        source_kind="OCR_HEADER",
                        profile_name=f"left_header:{used_prof.name}",
                        ocr_confidence=max(0.1, line_ocr_c),
                        structure_score=s_score,
                        bbox=mapped_dn_box,
                        extraction_rule=dn_tr.extraction_rule or "",
                    )
                )
                if idx == 0:
                    first_norm = dn_tr.normalized_value
                    first_conf = line_ocr_c
                elif (
                    idx == 1
                    and not has_red
                    and first_norm == dn_tr.normalized_value
                    and first_conf >= 0.90
                    and line_ocr_c >= 0.90
                    and (init_dn_norm is None or init_dn_norm == first_norm)
                    and s_score >= 0.90
                ):
                    # Two independent passes already agree cleanly at high confidence
                    break

                if (
                    not strip_done
                    and dn_tr.bbox is not None
                    and (
                        (init_dn_norm is not None and init_dn_norm != dn_tr.normalized_value)
                        or line_ocr_c < 0.88
                        or s_score < 0.90
                    )
                ):
                    strip_done = True
                    cands.extend(
                        self._focused_strip_candidates(
                            crop_bgr,
                            blocks,
                            dn_tr.bbox,
                            field_name="doc_number",
                            offset_x=off_x,
                            offset_y=off_y,
                            full_w=full_w,
                            full_h=full_h,
                            crop_scale_factor=crop_scale,
                            expected_norm=dn_tr.normalized_value,
                            cancellation_token=cancellation_token,
                            blank_suffix_hint=blank_suffix_hint,
                        )
                    )
                    if init_dn_norm is not None and init_dn_norm != dn_tr.normalized_value and len(cands) >= 3:
                        # Focused strip + header pass already collected strong multi-profile consensus
                        distinct_high = {c.normalized_value for c in cands if c.ocr_confidence >= 0.85}
                        if len(distinct_high) == 1:
                            break
        return cands

    def _run_right_header(
        self,
        full_bgr: np.ndarray,
        *,
        top_bottom: float,
        full_w: int,
        full_h: int,
        init_dt_norm: str | None,
        cancellation_token: Any | None = None,
    ) -> list[FieldCandidate]:
        crop_bgr, off_x, off_y = self._crop_bgr_array(
            full_bgr, 0.42, 0.0, 1.0, top_bottom
        )
        if hasattr(self.preprocessor, "diagnose_bgr"):
            diag = self.preprocessor.diagnose_bgr(crop_bgr)
            crop_png: bytes | None = None
        else:
            crop_png = self.preprocessor._encode_png(crop_bgr)
            diag = self.preprocessor.diagnose(crop_png)
        has_red = diag.has_red_stamp or diag.red_pixel_ratio >= 0.0003
        ordered_profiles = (
            ["red_stamp", "grayscale_contrast", "none", "upscale_sharpen"]
            if has_red
            else ["grayscale_contrast", "none", "upscale_sharpen"]
        )

        cands: list[FieldCandidate] = []
        strip_done = False
        first_norm: str | None = None
        first_conf: float = 0.0
        for idx, prof_name in enumerate(ordered_profiles):
            if self._token_should_stop(cancellation_token):
                break
            txt, mean_c, blocks, used_prof = self._run_ocr_with_profile(
                crop_png,
                profile_name=prof_name,
                psm=6,
                crop_bgr=crop_bgr,
                precomputed_diag=diag,
                cancellation_token=cancellation_token,
            )
            if not txt.strip():
                continue
            crop_scale = max(1.0, used_prof.upscale_factor)
            page_obj = PageContent(
                page_number=1,
                raw_text=txt,
                text_source=TextSource.OCR,
                ocr_confidence=mean_c,
                blocks=blocks,
                page_width=float(crop_bgr.shape[1]),
                page_height=float(crop_bgr.shape[0]),
            )
            layout = analyze_document_layout([page_obj])
            dt_tr = extract_issue_date(layout, scorer=self.scorer)
            if dt_tr.normalized_value:
                line_ocr_c = (
                    dt_tr.confidence_breakdown.ocr_confidence
                    if dt_tr.confidence_breakdown
                    else mean_c
                )
                mapped_dt_box = self._map_bbox_to_full_page(
                    dt_tr.bbox,
                    offset_x=off_x,
                    offset_y=off_y,
                    crop_scale_x=crop_scale,
                    crop_scale_y=crop_scale,
                    full_w=full_w,
                    full_h=full_h,
                )
                cands.append(
                    FieldCandidate(
                        raw_value=dt_tr.raw_extracted_value or dt_tr.normalized_value,
                        normalized_value=dt_tr.normalized_value,
                        source_kind="OCR_HEADER",
                        profile_name=f"right_header:{used_prof.name}",
                        ocr_confidence=max(0.1, line_ocr_c),
                        structure_score=0.96,
                        bbox=mapped_dt_box,
                        extraction_rule=dt_tr.extraction_rule or "",
                    )
                )
                if idx == 0:
                    first_norm = dt_tr.normalized_value
                    first_conf = line_ocr_c
                    if init_dt_norm and init_dt_norm == first_norm and first_conf >= 0.90:
                        # Confirmed existing date cleanly at high confidence
                        break
                elif (
                    idx == 1
                    and first_norm == dt_tr.normalized_value
                    and first_conf >= 0.90
                    and line_ocr_c >= 0.90
                ):
                    break

                if (
                    not strip_done
                    and dt_tr.bbox is not None
                    and (init_dt_norm is None or init_dt_norm != dt_tr.normalized_value or line_ocr_c < 0.88)
                ):
                    strip_done = True
                    cands.extend(
                        self._focused_strip_candidates(
                            crop_bgr,
                            blocks,
                            dt_tr.bbox,
                            field_name="issue_date",
                            offset_x=off_x,
                            offset_y=off_y,
                            full_w=full_w,
                            full_h=full_h,
                            crop_scale_factor=crop_scale,
                            expected_norm=dt_tr.normalized_value,
                            cancellation_token=cancellation_token,
                        )
                    )
        return cands

    def analyze_and_reconcile(
        self,
        file_path: Path,
        page1: PageContent,
        initial_result: ExtractionResult,
        *,
        has_signatures_or_annots: bool = False,
        annot_info: dict[str, object] | None = None,
        pre_rendered_bgr: np.ndarray | None = None,
        cancellation_token: Any | None = None,
    ) -> ExtractionResult:
        """Run multi-profile header OCR when needed and reconcile doc_number/issue_date/issuer/summary."""
        if self._token_should_stop(cancellation_token):
            return initial_result
        should_run, trigger_reasons = self.should_run_header_ocr(
            page1,
            initial_result,
            has_signatures_or_annots=has_signatures_or_annots,
            annot_info=annot_info,
        )

        # Reuse pre_rendered_bgr whenever available to eliminate redundant Page 1 renders
        render_bgr_fn = getattr(self.pdf_engine, "render_page_bgr", None)
        if not should_run and page1.text_source == TextSource.OCR:
            if pre_rendered_bgr is not None:
                page_diag = self.preprocessor.diagnose_bgr(pre_rendered_bgr)
            else:
                render_dpi_check = max(200, self.config.default_dpi)
                if callable(render_bgr_fn):
                    pre_rendered_bgr = render_bgr_fn(file_path, 1, dpi=render_dpi_check)
                    page_diag = self.preprocessor.diagnose_bgr(pre_rendered_bgr)
                else:
                    cand_png = self.pdf_engine.render_page_image(file_path, 1, dpi=render_dpi_check)
                    page_diag = self.preprocessor.diagnose(cand_png)
                    if page_diag.red_pixel_ratio >= 0.0003 and render_dpi_check >= 300:
                        pre_rendered_bgr = decode_bgr(cand_png)
            if page_diag.red_pixel_ratio >= 0.0003:
                should_run = True
                trigger_reasons.append("OCR_PAGE_HAS_RED_INK")

        if not should_run:
            return initial_result

        if pre_rendered_bgr is not None:
            full_bgr = pre_rendered_bgr
        else:
            render_dpi = min(350, max(300, self.config.retry_dpi))
            if callable(render_bgr_fn):
                full_bgr = render_bgr_fn(file_path, 1, dpi=render_dpi)
            else:
                raw_png = self.pdf_engine.render_page_image(
                    file_path, 1, dpi=render_dpi
                )
                full_bgr = decode_bgr(raw_png)
        if full_bgr is None:
            return initial_result

        full_h, full_w = full_bgr.shape[:2]
        top_bottom = self._estimate_top_header_bottom_fraction(page1)
        header_bottom = self._estimate_header_bottom_fraction(page1)

        doc_num_candidates: list[FieldCandidate] = []
        date_candidates: list[FieldCandidate] = []

        # Seed with existing page 1 trace (PDF_TEXT or OCR_FULL_PAGE)
        init_dn = initial_result.field_traces.get("doc_number")
        init_dn_norm: str | None = None
        if (
            init_dn is not None
            and init_dn.current_value
            and init_dn.normalized_value
            and init_dn.extraction_rule != "blank_doc_number_placeholder"
        ):
            init_dn_norm = init_dn.normalized_value
            _, init_s = is_valid_doc_number_structure(init_dn.normalized_value)
            init_kind = (
                "PDF_TEXT"
                if init_dn.text_source == TextSource.PDF_TEXT
                else "OCR_FULL_PAGE"
            )
            init_ocr_c = (
                init_dn.confidence_breakdown.ocr_confidence
                if init_dn.confidence_breakdown
                else (1.0 if init_kind == "PDF_TEXT" else (page1.ocr_confidence or 0.75))
            )
            doc_num_candidates.append(
                FieldCandidate(
                    raw_value=init_dn.raw_extracted_value or init_dn.current_value,
                    normalized_value=init_dn.normalized_value,
                    source_kind=init_kind,
                    profile_name="native" if init_kind == "PDF_TEXT" else "full_page",
                    ocr_confidence=init_ocr_c,
                    structure_score=init_s,
                    bbox=init_dn.bbox,
                    extraction_rule=init_dn.extraction_rule or "",
                )
            )

        init_dt = initial_result.field_traces.get("issue_date")
        init_dt_norm: str | None = None
        if init_dt is not None and init_dt.normalized_value:
            init_dt_norm = init_dt.normalized_value
            dt_kind = (
                "PDF_TEXT"
                if init_dt.text_source == TextSource.PDF_TEXT
                else "OCR_FULL_PAGE"
            )
            dt_ocr_c = (
                init_dt.confidence_breakdown.ocr_confidence
                if init_dt.confidence_breakdown
                else (1.0 if dt_kind == "PDF_TEXT" else (page1.ocr_confidence or 0.75))
            )
            date_candidates.append(
                FieldCandidate(
                    raw_value=init_dt.raw_extracted_value or init_dt.normalized_value,
                    normalized_value=init_dt.normalized_value,
                    source_kind=dt_kind,
                    profile_name="native" if dt_kind == "PDF_TEXT" else "full_page",
                    ocr_confidence=dt_ocr_c,
                    structure_score=0.95,
                    bbox=init_dt.bbox,
                    extraction_rule=init_dt.extraction_rule or "",
                )
            )

        left_has_annot, right_has_annot = self._classify_annot_sides(
            annot_info, has_signatures_or_annots=has_signatures_or_annots
        )
        blank_suffix_hint = extract_blank_doc_number_suffix(page1.raw_text)
        need_left = (
            init_dn_norm is None
            or blank_suffix_hint is not None
            or (init_dn is not None and (init_dn.text_source != TextSource.PDF_TEXT or init_dn.confidence_score < 0.90))
            or left_has_annot
        )
        date_already_verified = bool(
            init_dt_norm is not None
            and init_dt is not None
            and init_dt.review_status == ReviewStatus.AUTO_VERIFIED
            and init_dt.confidence_score >= 0.92
            and date_candidates
            and date_candidates[0].ocr_confidence >= 0.92
            and not right_has_annot
            and WarningCode.ISSUE_DATE_CONFLICT.value not in initial_result.warning_codes
        )
        need_right = not date_already_verified and (
            init_dt_norm is None
            or (init_dt is not None and (init_dt.text_source != TextSource.PDF_TEXT or init_dt.confidence_score < 0.90))
            or right_has_annot
        )

        cur_summ = initial_result.field_traces.get("summary")
        need_summary = False
        if page1.text_source == TextSource.OCR:
            cur_q = (
                assess_summary_quality(cur_summ.current_value or "", text_source=TextSource.OCR)
                if cur_summ and cur_summ.current_value
                else {"has_garbage": True, "suspect_ocr_accents": True}
            )
            need_summary = bool(
                cur_summ is None
                or not cur_summ.current_value
                or cur_summ.confidence_score < 0.90
                or cur_summ.review_status != ReviewStatus.AUTO_VERIFIED
                or cur_q["has_garbage"]
                or cur_q["suspect_ocr_accents"]
                or "OCR_PAGE_HAS_RED_INK" in trigger_reasons
            )

        left_cands: list[FieldCandidate] = []
        right_cands: list[FieldCandidate] = []
        summ_trace: FieldTrace | None = None

        summ_bbox: BoundingBox | None = None
        summ_passes: list[tuple[str, bytes | None, str, np.ndarray, ImageDiagnostics | None]] = []
        if need_summary:
            summ_bbox, summ_passes = self._prepare_summary_passes(
                full_bgr,
                page1,
                cur_summ,
                full_w=full_w,
                full_h=full_h,
                has_red_ink=("OCR_PAGE_HAS_RED_INK" in trigger_reasons),
            )

        if self._can_parallelize_ocr():
            if self._token_should_stop(cancellation_token):
                return initial_result
            pool_mgr = self.pool_manager or get_default_pool_manager()
            cancelled_early = False
            all_futs: list[Any] = []
            try:
                fut_left = (
                    pool_mgr.submit_crop(
                        self._run_left_header,
                        full_bgr,
                        top_bottom=top_bottom,
                        full_w=full_w,
                        full_h=full_h,
                        init_dn_norm=init_dn_norm,
                        cancellation_token=cancellation_token,
                        blank_suffix_hint=blank_suffix_hint,
                    )
                    if need_left
                    else None
                )
                fut_right = (
                    pool_mgr.submit_crop(
                        self._run_right_header,
                        full_bgr,
                        top_bottom=top_bottom,
                        full_w=full_w,
                        full_h=full_h,
                        init_dt_norm=init_dt_norm,
                        cancellation_token=cancellation_token,
                    )
                    if need_right
                    else None
                )
                fut_summ_list = (
                    [
                        pool_mgr.submit_crop(
                            self._eval_summary_pass,
                            item_arg,
                            cancellation_token=cancellation_token,
                        )
                        for item_arg in summ_passes
                    ]
                    if summ_bbox is not None and summ_passes
                    else []
                )
                all_futs = [f for f in [fut_left, fut_right, *fut_summ_list] if f is not None]
                pending = set(all_futs)
                while pending:
                    if self._token_should_stop(cancellation_token):
                        cancelled_early = True
                        for pf in pending:
                            pf.cancel()
                        kill_fn = getattr(cancellation_token, "kill_active_processes", None)
                        if callable(kill_fn):
                            kill_fn()
                        break
                    _, pending = cf_wait(pending, timeout=0.05, return_when=FIRST_COMPLETED)
                if cancelled_early:
                    if pending:
                        cf_wait(pending, timeout=2.0)
                    return initial_result
                if fut_left is not None:
                    left_cands = fut_left.result()
                if fut_right is not None:
                    right_cands = fut_right.result()
                if fut_summ_list and summ_bbox is not None:
                    observed_summ = [
                        res
                        for fut in fut_summ_list
                        if (res := fut.result()) is not None
                    ]
                    summ_trace = self._finalize_summary_results(
                        observed_summ, summ_bbox, cur_summ
                    )
            finally:
                if cancelled_early and all_futs:
                    for pf in all_futs:
                        pf.cancel()
        else:
            if need_left and not self._token_should_stop(cancellation_token):
                left_cands = self._run_left_header(
                    full_bgr,
                    top_bottom=top_bottom,
                    full_w=full_w,
                    full_h=full_h,
                    init_dn_norm=init_dn_norm,
                    cancellation_token=cancellation_token,
                    blank_suffix_hint=blank_suffix_hint,
                )
            if need_right and not self._token_should_stop(cancellation_token):
                right_cands = self._run_right_header(
                    full_bgr,
                    top_bottom=top_bottom,
                    full_w=full_w,
                    full_h=full_h,
                    init_dt_norm=init_dt_norm,
                    cancellation_token=cancellation_token,
                )
            if summ_bbox is not None and summ_passes and not self._token_should_stop(cancellation_token):
                observed_summ = []
                for item_arg in summ_passes:
                    if self._token_should_stop(cancellation_token):
                        break
                    if (res := self._eval_summary_pass(item_arg, cancellation_token=cancellation_token)) is not None:
                        observed_summ.append(res)
                if not self._token_should_stop(cancellation_token):
                    summ_trace = self._finalize_summary_results(
                        observed_summ, summ_bbox, cur_summ
                    )
            if self._token_should_stop(cancellation_token):
                return initial_result

        doc_num_candidates.extend(left_cands)
        date_candidates.extend(right_cands)

        # Only run full_header when issuer/doc_type/summary still missing or doc_number/issue_date missing/unresolved
        cur_iss = initial_result.field_traces.get("issuer_name")
        cur_type = initial_result.field_traces.get("doc_type")
        need_full = bool(
            not doc_num_candidates
            or not date_candidates
            or cur_iss is None
            or not cur_iss.current_value
            or cur_iss.confidence_score < 0.80
            or cur_type is None
            or not cur_type.current_value
            or (summ_trace is None and (cur_summ is None or not cur_summ.current_value or cur_summ.confidence_score < 0.78))
        )

        best_full_header_layout = None
        best_full_header_conf = -1.0
        if need_full and not self._token_should_stop(cancellation_token):
            crop_png, crop_bgr, off_x, off_y = self._crop_bgr(
                full_bgr, 0.0, 0.0, 1.0, min(0.45, max(header_bottom, top_bottom + 0.10))
            )
            diag = (
                self.preprocessor.diagnose_bgr(crop_bgr)
                if hasattr(self.preprocessor, "diagnose_bgr")
                else self.preprocessor.diagnose(crop_png)
            )
            profiles = ["grayscale_contrast"]
            if diag.has_red_stamp or diag.red_pixel_ratio >= 0.0003:
                profiles.append("red_stamp")

            for prof_name in profiles:
                if self._token_should_stop(cancellation_token):
                    return initial_result
                txt, mean_c, blocks, used_prof = self._run_ocr_with_profile(
                    crop_png,
                    profile_name=prof_name,
                    psm=6,
                    crop_bgr=crop_bgr,
                    precomputed_diag=diag,
                    cancellation_token=cancellation_token,
                )
                if not txt.strip():
                    continue
                crop_scale = max(1.0, used_prof.upscale_factor)
                page_obj = PageContent(
                    page_number=1,
                    raw_text=txt,
                    text_source=TextSource.OCR,
                    ocr_confidence=mean_c,
                    blocks=blocks,
                    page_width=float(crop_bgr.shape[1]),
                    page_height=float(crop_bgr.shape[0]),
                )
                layout = analyze_document_layout([page_obj])
                if mean_c > best_full_header_conf:
                    best_full_header_conf = mean_c
                    best_full_header_layout = layout

                if not doc_num_candidates:
                    dn_tr = extract_doc_number(layout, scorer=self.scorer)
                    if dn_tr.current_value and dn_tr.normalized_value:
                        _, s_score = is_valid_doc_number_structure(dn_tr.normalized_value)
                        line_ocr_c = (
                            dn_tr.confidence_breakdown.ocr_confidence
                            if dn_tr.confidence_breakdown
                            else mean_c
                        )
                        mapped_dn_box = self._map_bbox_to_full_page(
                            dn_tr.bbox,
                            offset_x=off_x,
                            offset_y=off_y,
                            crop_scale_x=crop_scale,
                            crop_scale_y=crop_scale,
                            full_w=full_w,
                            full_h=full_h,
                        )
                        doc_num_candidates.append(
                            FieldCandidate(
                                raw_value=dn_tr.raw_extracted_value or dn_tr.current_value,
                                normalized_value=dn_tr.normalized_value,
                                source_kind="OCR_HEADER",
                                profile_name=f"full_header:{used_prof.name}",
                                ocr_confidence=max(0.1, line_ocr_c),
                                structure_score=s_score,
                                bbox=mapped_dn_box,
                                extraction_rule=dn_tr.extraction_rule or "",
                            )
                        )

                if not date_candidates:
                    dt_tr = extract_issue_date(layout, scorer=self.scorer)
                    if dt_tr.normalized_value:
                        line_ocr_c = (
                            dt_tr.confidence_breakdown.ocr_confidence
                            if dt_tr.confidence_breakdown
                            else mean_c
                        )
                        mapped_dt_box = self._map_bbox_to_full_page(
                            dt_tr.bbox,
                            offset_x=off_x,
                            offset_y=off_y,
                            crop_scale_x=crop_scale,
                            crop_scale_y=crop_scale,
                            full_w=full_w,
                            full_h=full_h,
                        )
                        date_candidates.append(
                            FieldCandidate(
                                raw_value=dt_tr.raw_extracted_value or dt_tr.normalized_value,
                                normalized_value=dt_tr.normalized_value,
                                source_kind="OCR_HEADER",
                                profile_name=f"full_header:{used_prof.name}",
                                ocr_confidence=max(0.1, line_ocr_c),
                                structure_score=0.96,
                                bbox=mapped_dt_box,
                                extraction_rule=dt_tr.extraction_rule or "",
                            )
                        )

        if self._token_should_stop(cancellation_token):
            return initial_result

        # Apply parallel summary recovery result if present
        if summ_trace is not None and summ_trace.current_value:
            initial_result.field_traces["summary"] = summ_trace
            initial_result.summary = summ_trace.current_value
            cur_dt_type = initial_result.field_traces.get("doc_type")
            if (
                cur_dt_type is not None
                and cur_dt_type.extraction_rule == "cong_van_vv_pattern"
                and summ_trace.bbox is not None
            ):
                cur_dt_type.bbox = summ_trace.bbox
            if (
                summ_trace.current_value
                and initial_result.field_traces.get("document_group") is not None
            ):
                reclassified_grp = classify_dossier_group(
                    summary_text=summ_trace.current_value,
                    doc_type=initial_result.doc_type,
                    file_path=file_path,
                    full_text=page1.raw_text or summ_trace.current_value,
                    text_source=page1.text_source,
                    ocr_confidence=page1.ocr_confidence,
                    scorer=self.scorer,
                )
                if reclassified_grp.current_value:
                    initial_result.field_traces["document_group"] = reclassified_grp
                    initial_result.document_group = reclassified_grp.current_value

        # Reconcile doc_number
        dn_outcome = reconcile_candidates(doc_num_candidates, field_name="doc_number")
        if dn_outcome is not None:
            valid_struct, struct_sc = is_valid_doc_number_structure(
                dn_outcome.winning_normalized
            )
            dict_c = 0.95 if (dn_outcome.winning_normalized and "-" in dn_outcome.winning_normalized) else 0.78
            breakdown = self.scorer.build_breakdown(
                text_source=dn_outcome.winning_source,
                ocr_confidence=dn_outcome.winning_ocr_confidence,
                structure_confidence=struct_sc if valid_struct else 0.45,
                rule_confidence=0.95 if not dn_outcome.has_conflict else 0.42,
                dictionary_fuzzy_confidence=dict_c,
            )
            if dn_outcome.agreement_boost > 0:
                breakdown.combined_confidence = round(
                    min(0.99, breakdown.combined_confidence + dn_outcome.agreement_boost), 4
                )
            dn_status = self.scorer.classify_confidence(
                breakdown.combined_confidence,
                has_blocking_warning=dn_outcome.has_conflict,
            )
            if dn_outcome.has_conflict:
                if WarningCode.DOC_NUMBER_CONFLICT.value not in initial_result.warning_codes:
                    initial_result.warning_codes.append(WarningCode.DOC_NUMBER_CONFLICT.value)
            else:
                initial_result.warning_codes = [
                    w for w in initial_result.warning_codes if w != WarningCode.DOC_NUMBER_CONFLICT.value
                ]

            display_dn = compact_doc_number_separators(
                dn_outcome.winning_raw or dn_outcome.winning_normalized or ""
            )
            new_dn_trace = FieldTrace(
                field_name="doc_number",
                raw_extracted_value=dn_outcome.winning_raw,
                normalized_value=dn_outcome.winning_normalized,
                current_value=display_dn or dn_outcome.winning_raw,
                source_page=1,
                bbox=dn_outcome.winning_bbox,
                confidence_score=breakdown.combined_confidence,
                confidence_breakdown=breakdown,
                extraction_method=ExtractionMethod.REGEX,
                extraction_rule=dn_outcome.winning_rule or "header_ocr_cross_validated",
                text_source=dn_outcome.winning_source,
                review_status=dn_status,
                preprocessing_profile=dn_outcome.winning_profile,
                candidates=dn_outcome.candidates_summary,
            )
            initial_result.field_traces["doc_number"] = new_dn_trace
            initial_result.doc_number = new_dn_trace.current_value
            initial_result.doc_number_normalized = new_dn_trace.normalized_value

        # Reconcile issue_date
        dt_outcome = reconcile_candidates(date_candidates, field_name="issue_date")
        if dt_outcome is not None:
            breakdown = self.scorer.build_breakdown(
                text_source=dt_outcome.winning_source,
                ocr_confidence=dt_outcome.winning_ocr_confidence,
                structure_confidence=0.96,
                rule_confidence=0.96 if not dt_outcome.has_conflict else 0.42,
                dictionary_fuzzy_confidence=0.95,
            )
            if dt_outcome.agreement_boost > 0:
                breakdown.combined_confidence = round(
                    min(0.99, breakdown.combined_confidence + dt_outcome.agreement_boost), 4
                )
            dt_status = self.scorer.classify_confidence(
                breakdown.combined_confidence,
                has_blocking_warning=dt_outcome.has_conflict,
            )
            if dt_outcome.has_conflict:
                if WarningCode.ISSUE_DATE_CONFLICT.value not in initial_result.warning_codes:
                    initial_result.warning_codes.append(WarningCode.ISSUE_DATE_CONFLICT.value)
            else:
                initial_result.warning_codes = [
                    w for w in initial_result.warning_codes if w != WarningCode.ISSUE_DATE_CONFLICT.value
                ]

            new_dt_trace = FieldTrace(
                field_name="issue_date",
                raw_extracted_value=dt_outcome.winning_raw,
                normalized_value=dt_outcome.winning_normalized,
                current_value=dt_outcome.winning_normalized,
                source_page=1,
                bbox=dt_outcome.winning_bbox,
                confidence_score=breakdown.combined_confidence,
                confidence_breakdown=breakdown,
                extraction_method=ExtractionMethod.REGEX,
                extraction_rule=dt_outcome.winning_rule or "header_ocr_cross_validated",
                text_source=dt_outcome.winning_source,
                review_status=dt_status,
                preprocessing_profile=dt_outcome.winning_profile,
                candidates=dt_outcome.candidates_summary,
            )
            initial_result.field_traces["issue_date"] = new_dt_trace
            initial_result.issue_date = new_dt_trace.normalized_value
            initial_result.issue_date_raw = new_dt_trace.raw_extracted_value

        # Recover issuer_name / summary / doc_type if initial extraction missed or had low confidence
        if best_full_header_layout is not None:
            cur_iss = initial_result.field_traces.get("issuer_name")
            if cur_iss is None or not cur_iss.current_value or cur_iss.confidence_score < 0.80:
                ocr_iss = extract_issuer(best_full_header_layout, scorer=self.scorer)
                if ocr_iss.current_value and (
                    cur_iss is None or not cur_iss.current_value or ocr_iss.confidence_score > cur_iss.confidence_score
                ):
                    ocr_iss.preprocessing_profile = "full_header"
                    initial_result.field_traces["issuer_name"] = ocr_iss
                    initial_result.issuer_name = ocr_iss.current_value

            cur_summ = initial_result.field_traces.get("summary")
            if cur_summ is None or not cur_summ.current_value or cur_summ.confidence_score < 0.78:
                ocr_summ = extract_summary(best_full_header_layout, scorer=self.scorer)
                if ocr_summ.current_value and (
                    cur_summ is None or not cur_summ.current_value or ocr_summ.confidence_score > cur_summ.confidence_score
                ):
                    ocr_summ.preprocessing_profile = "full_header"
                    initial_result.field_traces["summary"] = ocr_summ
                    initial_result.summary = ocr_summ.current_value

            cur_type = initial_result.field_traces.get("doc_type")
            if cur_type is None or not cur_type.current_value:
                ocr_type, has_type_conflict = classify_doc_type(
                    best_full_header_layout,
                    doc_number_normalized=initial_result.doc_number_normalized,
                    summary_text=initial_result.summary,
                    scorer=self.scorer,
                )
                if ocr_type.current_value:
                    initial_result.field_traces["doc_type"] = ocr_type
                    initial_result.doc_type = ocr_type.current_value
                    if has_type_conflict and WarningCode.DOC_TYPE_CONFLICT.value not in initial_result.warning_codes:
                        initial_result.warning_codes.append(WarningCode.DOC_TYPE_CONFLICT.value)

        logger.info(
            "Header OCR đối chiếu (%s) | triggers=%s | doc_number=%s | issue_date=%s",
            file_path.name,
            trigger_reasons,
            initial_result.doc_number,
            initial_result.issue_date,
        )
        return DocumentCrossValidator(self.scorer).validate(initial_result)
