"""Dossier group (Nhóm hồ sơ) classifier tailored to railway construction projects."""

from __future__ import annotations

from pathlib import Path
import re

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import FieldTrace
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    load_dictionary,
    to_matching_lower,
)

_AGENCY_BQLDA_RE = re.compile(r"\bban\s+quan\s+ly\s+du\s+an\b")


def classify_dossier_group(
    *,
    summary_text: str | None,
    doc_type: str | None,
    file_path: Path,
    full_text: str,
    text_source: TextSource = TextSource.UNKNOWN,
    ocr_confidence: float | None = None,
    scorer: ConfidenceScorer | None = None,
) -> FieldTrace:
    """Classify document into one of 15 railway dossier groups if evidence meets threshold.

    Leaves group empty (None) when evidence is insufficient rather than guessing.
    """
    scorer = scorer or ConfidenceScorer()
    cfg = load_dictionary("dossier_groups.json")
    min_score = float(cfg.get("min_evidence_score", 2.0))
    groups = cfg.get("groups", [])

    # Weight summary & title higher than generic body mentions; ignore org name 'Ban Quản lý dự án'
    summary_low = to_matching_lower(summary_text or "")
    path_low = to_matching_lower(str(file_path))
    type_low = to_matching_lower(doc_type or "")
    body_low = to_matching_lower(full_text[:4000])
    body_non_agency_low = _AGENCY_BQLDA_RE.sub(" ", body_low)

    scored_groups: list[tuple[float, str, list[str]]] = []
    for grp in groups:
        name = str(grp["name"])
        strong_kws = [to_matching_lower(str(k)) for k in grp.get("strong_keywords", [])]
        weak_kws = [to_matching_lower(str(k)) for k in grp.get("weak_keywords", [])]
        effective_body = body_non_agency_low if name == "Quản lý dự án" else body_low

        score = 0.0
        matched_kws: list[str] = []
        for kw in strong_kws:
            if not kw:
                continue
            if kw in summary_low or kw in type_low:
                score += 3.0
                matched_kws.append(kw)
            elif kw in path_low:
                score += 1.8
                matched_kws.append(kw)
            elif kw in effective_body:
                score += 1.0
                matched_kws.append(kw)

        for kw in weak_kws:
            if not kw:
                continue
            if kw in summary_low or kw in path_low:
                score += 0.9
                matched_kws.append(kw)
            elif kw in effective_body:
                score += 0.45
                matched_kws.append(kw)

        if score > 0:
            scored_groups.append((score, name, matched_kws))

    scored_groups.sort(key=lambda x: x[0], reverse=True)

    if not scored_groups or scored_groups[0][0] < min_score:
        return FieldTrace(
            field_name="document_group",
            raw_extracted_value=None,
            normalized_value=None,
            current_value=None,
            source_page=1,
            confidence_score=0.0,
            confidence_breakdown=scorer.build_breakdown(
                text_source=text_source,
                ocr_confidence=ocr_confidence,
                structure_confidence=0.60,
                rule_confidence=0.40,
                dictionary_fuzzy_confidence=0.0,
            ),
            extraction_method=ExtractionMethod.DICTIONARY,
            extraction_rule="insufficient_dossier_evidence",
            text_source=text_source,
            review_status=ReviewStatus.NEEDS_REVIEW,
        )

    top_score, top_name, hits = scored_groups[0]
    second_score = scored_groups[1][0] if len(scored_groups) > 1 else 0.0
    margin = top_score - second_score

    # High confidence when clear winner; NEEDS_REVIEW if close tie
    dict_conf = min(1.0, top_score / 4.5)
    rule_conf = 0.94 if margin >= 1.2 else 0.78
    struct_conf = 0.92 if any(k in summary_low for k in hits) else 0.84

    breakdown = scorer.build_breakdown(
        text_source=text_source,
        ocr_confidence=ocr_confidence,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=dict_conf,
    )
    status = scorer.classify_confidence(
        breakdown.combined_confidence,
        has_soft_warning=(margin < 1.0),
    )

    return FieldTrace(
        field_name="document_group",
        raw_extracted_value=top_name,
        normalized_value=top_name,
        current_value=top_name,
        source_page=1,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.DICTIONARY,
        extraction_rule=f"dossier_keywords({','.join(hits[:3])})",
        text_source=text_source,
        review_status=status,
    )
