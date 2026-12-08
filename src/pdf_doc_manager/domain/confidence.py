"""Configurable confidence scoring, fuzzy-tier evaluation, and field review status rules."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from pdf_doc_manager.domain.enums import ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ConfidenceBreakdown, FieldTrace


class FuzzyMatchTier(str, Enum):
    """Interpretation tier for fuzzy dictionary/alias scores on [0, 100]."""

    STRONG = "STRONG"
    SUGGESTION_REVIEW = "SUGGESTION_REVIEW"
    REJECTED = "REJECTED"


@dataclass(slots=True)
class ConfidenceConfig:
    """Configurable thresholds and weights for Phase 3 extraction confidence."""

    auto_accept_threshold: float = 0.90
    needs_review_min: float = 0.75
    fuzzy_strong_min: float = 95.0
    fuzzy_suggest_min: float = 85.0

    # Breakdown component weights
    weight_ocr: float = 0.25
    weight_structure: float = 0.25
    weight_rule: float = 0.30
    weight_dict_fuzzy: float = 0.20

    # Document-level field weights
    field_weights: dict[str, float] = field(
        default_factory=lambda: {
            "doc_number": 0.20,
            "issue_date": 0.18,
            "doc_type": 0.14,
            "issuer_name": 0.14,
            "summary": 0.14,
            "recipients_to": 0.10,
            "signer_name": 0.06,
            "project": 0.04,
        }
    )


class ConfidenceScorer:
    """Computes separated confidence dimensions and determines field/document review status."""

    def __init__(self, config: ConfidenceConfig | None = None) -> None:
        self.config = config or ConfidenceConfig()

    def evaluate_fuzzy_tier(self, score_0_to_100: float) -> FuzzyMatchTier:
        if score_0_to_100 >= self.config.fuzzy_strong_min:
            return FuzzyMatchTier.STRONG
        if score_0_to_100 >= self.config.fuzzy_suggest_min:
            return FuzzyMatchTier.SUGGESTION_REVIEW
        return FuzzyMatchTier.REJECTED

    def build_breakdown(
        self,
        *,
        text_source: TextSource,
        ocr_confidence: float | None,
        structure_confidence: float,
        rule_confidence: float,
        dictionary_fuzzy_confidence: float,
    ) -> ConfidenceBreakdown:
        if text_source == TextSource.PDF_TEXT:
            ocr_conf = 1.0
        elif ocr_confidence is not None:
            ocr_conf = max(0.0, min(1.0, float(ocr_confidence)))
        else:
            ocr_conf = 0.75

        struct_c = max(0.0, min(1.0, float(structure_confidence)))
        rule_c = max(0.0, min(1.0, float(rule_confidence)))
        dict_c = max(0.0, min(1.0, float(dictionary_fuzzy_confidence)))

        total_w = (
            self.config.weight_ocr
            + self.config.weight_structure
            + self.config.weight_rule
            + self.config.weight_dict_fuzzy
        )
        combined = (
            self.config.weight_ocr * ocr_conf
            + self.config.weight_structure * struct_c
            + self.config.weight_rule * rule_c
            + self.config.weight_dict_fuzzy * dict_c
        ) / max(total_w, 1e-6)

        # Prevent a low OCR or low rule score from being masked by dictionary bonuses
        if ocr_conf < 0.60 or rule_c < 0.50:
            combined = min(combined, max(ocr_conf, rule_c) * 0.9 + 0.05)

        return ConfidenceBreakdown(
            ocr_confidence=round(ocr_conf, 4),
            structure_confidence=round(struct_c, 4),
            rule_confidence=round(rule_c, 4),
            dictionary_fuzzy_confidence=round(dict_c, 4),
            combined_confidence=round(max(0.0, min(1.0, combined)), 4),
        )

    def classify_confidence(
        self,
        confidence: float,
        *,
        has_blocking_warning: bool = False,
        has_soft_warning: bool = False,
    ) -> ReviewStatus:
        """Map confidence & warnings onto AUTO_VERIFIED / NEEDS_REVIEW / REVIEW_REQUIRED."""
        if has_blocking_warning or confidence < self.config.needs_review_min:
            return ReviewStatus.REVIEW_REQUIRED
        if has_soft_warning or confidence < self.config.auto_accept_threshold:
            return ReviewStatus.NEEDS_REVIEW
        return ReviewStatus.AUTO_VERIFIED

    def compute_overall_confidence(
        self,
        traces: dict[str, FieldTrace],
        *,
        optional_fields: frozenset[str] = frozenset(),
    ) -> float:
        """Compute weighted average confidence across core administrative fields.

        Fields listed in `optional_fields` are excluded from the denominator when empty
        (e.g., `doc_number` / `issue_date` / `recipients_to` on technical dossiers like BCNCKT,
        Thuyết minh, Bản tính, Bản vẽ, Dự toán that legitimately lack Decree-30 headers).
        """
        weighted_sum = 0.0
        total_weight = 0.0
        for fname, weight in self.config.field_weights.items():
            trace = traces.get(fname)
            if trace is None:
                continue
            if fname in optional_fields and not (trace.current_value or "").strip():
                continue
            weighted_sum += weight * max(0.0, min(1.0, trace.confidence_score))
            total_weight += weight
        if total_weight == 0.0:
            return 0.0
        return round(weighted_sum / total_weight, 4)
