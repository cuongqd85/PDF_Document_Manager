"""Cross-validation rules for extracted Vietnamese administrative document metadata."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from pdf_doc_manager.domain.confidence import ConfidenceConfig, ConfidenceScorer
from pdf_doc_manager.domain.enums import ReviewStatus, WarningCode
from pdf_doc_manager.domain.models import ExtractionResult

_YEAR_IN_DOC_NUMBER_RE = re.compile(r"(19\d{2}|20\d{2})")

# Technical / engineering / bidding dossiers that legitimately lack Decree-30 doc_number & issue_date
TECHNICAL_DOSSIER_DOC_TYPES_UPPER: frozenset[str] = frozenset(
    {
        "BAO CAO NGHIEN CUU KHA THI",
        "BAO CAO NGHIEN CUU TIEN KHA THI",
        "BAO CAO KINH TE - KY THUAT",
        "BAO CAO KINH TE KY THUAT",
        "HO SO THIET KE",
        "HO SO THIET KE KY THUAT",
        "HO SO THIET KE BAN VE THI CONG",
        "HO SO THIET KE CO SO",
        "THIET KE CO SO",
        "THIET KE KY THUAT",
        "THIET KE BAN VE THI CONG",
        "THUYET MINH",
        "THUYET MINH THIET KE",
        "BAN TINH",
        "BANG TINH",
        "BAN TINH KET CAU",
        "BAN VE",
        "BAN VE THIET KE",
        "BAN VE THI CONG",
        "CHI DAN KY THUAT",
        "DU TOAN / BANG GIA",
        "DU TOAN",
        "BANG GIA",
        "BANG TIEN DO",
        "TIEN DO THI CONG",
        "TIEN DO TONG THE",
        "BANG BIEU",
        "BANG TONG HOP",
        "BIEU BANG",
        "BANG THONG KE",
        "BANG THONG SO",
        "BANG THONG SO KY THUAT",
        "BANG SO SANH",
        "BIEU TONG HOP",
        "SUMMARY TABLE",
        "TECHNICAL TABLE",
        "BIEN PHAP THI CONG",
        "HO SO MOI THAU",
        "HO SO DU THAU",
        "BAO CAO KHAO SAT",
        "BAO CAO THAM TRA",
        "CHUNG CHI / CO-CQ",
        "CHUNG CHI",
        "TIEU CHUAN",
        "TIEU CHUAN KY THUAT",
        "TIEU CHUAN QUOC GIA",
        "TIEU CHUAN CONG NGHIEP",
        "TIEU CHUAN / QUY CHUAN",
        "QUY CHUAN / TIEU CHUAN",
        "QUY CHUAN",
        "QUY CHUAN KY THUAT",
        "QUY PHAM",
        "STANDARD",
        "TECHNICAL STANDARD",
    }
)

_TECHNICAL_OPTIONAL_FIELDS: frozenset[str] = frozenset(
    {"doc_number", "issue_date", "recipients_to", "signer_name"}
)


def _fold_upper_ascii(text: str | None) -> str:
    raw = (text or "").strip().replace("Đ", "D").replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", raw)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip().upper()


def is_technical_dossier_doc_type(doc_type: str | None) -> bool:
    """Return True for engineering/technical/bid dossiers that do not require Decree-30 number/date."""
    up = _fold_upper_ascii(doc_type)
    if not up:
        return False
    return up in TECHNICAL_DOSSIER_DOC_TYPES_UPPER

_RECOMPUTABLE_WARNINGS: frozenset[str] = frozenset(
    {
        WarningCode.MISSING_DOC_NUMBER.value,
        WarningCode.MISSING_OR_INVALID_DATE.value,
        WarningCode.FUTURE_DATE_WARNING.value,
        WarningCode.DATE_NUMBER_YEAR_MISMATCH.value,
        WarningCode.MISSING_SUMMARY.value,
        WarningCode.MULTI_DOCUMENT_PDF.value,
    }
)


class DocumentCrossValidator:
    """Applies business validation rules across extracted fields without deleting user/raw values."""

    def __init__(
        self,
        scorer: ConfidenceScorer | None = None,
        *,
        reference_today: date | None = None,
    ) -> None:
        self.scorer = scorer or ConfidenceScorer(ConfidenceConfig())
        self.reference_today = reference_today

    def validate(self, result: ExtractionResult) -> ExtractionResult:
        """Evaluate cross-field consistency and determine overall ReviewStatus."""
        # Preserve non-recomputable warnings (conflicts, OCR/boundary flags) and drop stale missing/date/summary warnings
        warnings: list[str] = []
        for w in result.warning_codes:
            if w not in _RECOMPUTABLE_WARNINGS and w not in warnings:
                warnings.append(w)
        blocking = False
        soft = False

        def add_warning(code: WarningCode, *, is_blocking: bool) -> None:
            nonlocal blocking, soft
            if code.value not in warnings:
                warnings.append(code.value)
            if is_blocking:
                blocking = True
            else:
                soft = True

        is_tech_dossier = is_technical_dossier_doc_type(result.doc_type)

        # 1. Missing core fields (optional for technical engineering/bid dossiers without Decree-30 headers)
        if not result.doc_number:
            if not is_tech_dossier:
                add_warning(WarningCode.MISSING_DOC_NUMBER, is_blocking=True)

        if not result.issue_date:
            if not is_tech_dossier:
                add_warning(WarningCode.MISSING_OR_INVALID_DATE, is_blocking=True)
        else:
            # Future date: warn & flag for review, NEVER delete or reject the extracted date value
            try:
                parsed_date = date.fromisoformat(result.issue_date)
                today = self.reference_today or date.today()
                if parsed_date > today:
                    add_warning(WarningCode.FUTURE_DATE_WARNING, is_blocking=False)
                if parsed_date.year < 1990:
                    add_warning(WarningCode.MISSING_OR_INVALID_DATE, is_blocking=True)
            except ValueError:
                add_warning(WarningCode.MISSING_OR_INVALID_DATE, is_blocking=True)

        # 2. Year consistency between doc_number and issue_date
        if result.doc_number and result.issue_date:
            try:
                issue_year = date.fromisoformat(result.issue_date).year
                num_years = [int(y) for y in _YEAR_IN_DOC_NUMBER_RE.findall(result.doc_number)]
                if num_years and all(abs(issue_year - y) > 1 for y in num_years):
                    add_warning(WarningCode.DATE_NUMBER_YEAR_MISMATCH, is_blocking=False)
            except ValueError:
                pass

        # 3. Missing or too-short summary
        if not result.summary or len(result.summary.strip()) < 8:
            add_warning(WarningCode.MISSING_SUMMARY, is_blocking=True)

        # 4. Multi-document PDF detection: warn only, never split document
        if result.is_multi_document:
            add_warning(WarningCode.MULTI_DOCUMENT_PDF, is_blocking=False)

        # 5. Any pre-flagged blocking warnings (e.g. DOC_TYPE_CONFLICT, PROJECT_CONFLICT, RECIPIENTS_END_UNCERTAIN)
        blocking_codes = {
            WarningCode.DOC_TYPE_CONFLICT.value,
            WarningCode.PROJECT_CONFLICT.value,
            WarningCode.RECIPIENTS_END_UNCERTAIN.value,
            WarningCode.TEXT_SOURCE_CONFLICT.value,
            WarningCode.LOW_RECIPIENTS_CONFIDENCE.value,
            WarningCode.LOW_OCR_QUALITY.value,
            WarningCode.MAIN_DOCUMENT_BOUNDARY_UNCERTAIN.value,
            WarningCode.DOC_NUMBER_CONFLICT.value,
            WarningCode.ISSUE_DATE_CONFLICT.value,
        }
        for w in warnings:
            if w in blocking_codes:
                blocking = True

        # 6. Check individual core field review_statuses
        core_fields = (
            ("doc_type", "issuer_name", "summary")
            if is_tech_dossier
            else ("doc_number", "issue_date", "doc_type", "issuer_name", "summary")
        )
        for fname in core_fields:
            trace = result.field_traces.get(fname)
            if trace is None:
                continue
            if trace.review_status == ReviewStatus.REVIEW_REQUIRED:
                blocking = True
            elif trace.review_status == ReviewStatus.NEEDS_REVIEW:
                soft = True

        # Optional fields only force review if present & uncertain
        opt_fields = (
            ("doc_number", "issue_date", "recipients_to", "signer_name", "project")
            if is_tech_dossier
            else ("recipients_to", "signer_name", "project")
        )
        for opt_fname in opt_fields:
            trace = result.field_traces.get(opt_fname)
            if trace is None:
                continue
            if trace.review_status == ReviewStatus.REVIEW_REQUIRED and (
                not is_tech_dossier or bool(trace.current_value)
            ):
                blocking = True
            elif trace.review_status == ReviewStatus.NEEDS_REVIEW and trace.current_value:
                soft = True

        overall = self.scorer.compute_overall_confidence(
            result.field_traces,
            optional_fields=_TECHNICAL_OPTIONAL_FIELDS if is_tech_dossier else frozenset(),
        )
        result.overall_confidence = overall
        result.warning_codes = warnings
        result.review_status = self.scorer.classify_confidence(
            overall,
            has_blocking_warning=blocking,
            has_soft_warning=soft,
        )
        return result
