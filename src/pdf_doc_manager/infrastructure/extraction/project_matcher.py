"""Project matcher enforcing strict priority chain and conflict protection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz

from pdf_doc_manager.domain.confidence import ConfidenceScorer, FuzzyMatchTier
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import FieldTrace, Project, ProjectAlias, WatchedFolder
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_lower


@dataclass(slots=True)
class ProjectMatchOutcome:
    """Resolved project ID/name, match source, FieldTrace, and conflict status."""

    project_id: int | None
    project_name: str | None
    match_source: str | None
    trace: FieldTrace
    has_conflict: bool = False
    candidate_projects: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.candidate_projects is None:
            self.candidate_projects = []


def match_project(
    *,
    file_path: Path,
    summary_text: str | None,
    full_text: str,
    projects: list[Project],
    aliases_by_project: dict[int, list[ProjectAlias]],
    folder_context: WatchedFolder | None = None,
    locked_project_id: int | None = None,
    text_source: TextSource = TextSource.UNKNOWN,
    ocr_confidence: float | None = None,
    scorer: ConfidenceScorer | None = None,
) -> ProjectMatchOutcome:
    """Match document to a managed Project strictly following priority:

    USER_LOCKED -> FOLDER_DEFAULT -> PATH_ALIAS -> SUMMARY_ALIAS -> CONTENT_ALIAS -> FUZZY_SUGGESTION.
    Never auto-assigns when multiple distinct projects conflict at the active priority level.
    """
    scorer = scorer or ConfidenceScorer()
    projects_by_id = {p.id: p for p in projects if p.id is not None}

    def make_outcome(
        proj_id: int | None,
        source: str | None,
        *,
        struct_c: float,
        rule_c: float,
        dict_c: float,
        rule_name: str,
        blocking: bool = False,
        soft: bool = False,
        candidates: list[str] | None = None,
    ) -> ProjectMatchOutcome:
        proj = projects_by_id.get(proj_id) if proj_id is not None else None
        proj_name = proj.name if proj else None
        breakdown = scorer.build_breakdown(
            text_source=text_source,
            ocr_confidence=ocr_confidence,
            structure_confidence=struct_c,
            rule_confidence=rule_c,
            dictionary_fuzzy_confidence=dict_c,
        )
        status = scorer.classify_confidence(
            breakdown.combined_confidence,
            has_blocking_warning=blocking,
            has_soft_warning=soft,
        )
        trace = FieldTrace(
            field_name="project",
            raw_extracted_value=proj_name,
            normalized_value=proj_name,
            current_value=proj_name,
            source_page=1,
            confidence_score=breakdown.combined_confidence,
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod.MANUAL if source == "USER_LOCKED" else ExtractionMethod.DICTIONARY,
            extraction_rule=rule_name,
            text_source=text_source,
            review_status=status,
            is_locked=(source == "USER_LOCKED"),
        )
        return ProjectMatchOutcome(
            project_id=proj_id,
            project_name=proj_name,
            match_source=source,
            trace=trace,
            has_conflict=blocking,
            candidate_projects=candidates or ([] if not proj_name else [proj_name]),
        )

    # 1. USER_LOCKED
    if locked_project_id is not None and locked_project_id in projects_by_id:
        return make_outcome(
            locked_project_id,
            "USER_LOCKED",
            struct_c=1.0,
            rule_c=1.0,
            dict_c=1.0,
            rule_name="user_locked_project",
        )

    # 2. FOLDER_DEFAULT
    if (
        folder_context is not None
        and folder_context.default_project_id is not None
        and folder_context.default_project_id in projects_by_id
    ):
        return make_outcome(
            folder_context.default_project_id,
            "FOLDER_DEFAULT",
            struct_c=0.95,
            rule_c=0.95,
            dict_c=0.95,
            rule_name="folder_default_project",
        )

    if not projects_by_id:
        return make_outcome(
            None,
            None,
            struct_c=0.50,
            rule_c=0.50,
            dict_c=0.50,
            rule_name="no_projects_configured",
        )

    # Build searchable alias terms per project
    terms_by_project: dict[int, list[tuple[str, str]]] = {}
    for pid, proj in projects_by_id.items():
        terms: list[tuple[str, str]] = [
            (to_matching_lower(proj.code), "BOTH"),
            (to_matching_lower(proj.name), "BOTH"),
        ]
        for al in aliases_by_project.get(pid, []):
            norm_al = to_matching_lower(al.alias_normalized or al.alias_text)
            if norm_al:
                terms.append((norm_al, al.match_source.upper()))
        terms_by_project[pid] = [(t, src) for t, src in terms if len(t) >= 2]

    def find_exact_hits(haystack_lower: str, allowed_sources: set[str]) -> list[int]:
        if not haystack_lower:
            return []
        hits: list[int] = []
        for pid, tlist in terms_by_project.items():
            for term, src in tlist:
                if src not in allowed_sources and src != "BOTH":
                    continue
                if term in haystack_lower:
                    hits.append(pid)
                    break
        return hits

    # 3. PATH_ALIAS
    path_lower = to_matching_lower(str(file_path))
    path_hits = find_exact_hits(path_lower, {"PATH", "BOTH"})
    if len(path_hits) == 1:
        return make_outcome(
            path_hits[0],
            "PATH_ALIAS",
            struct_c=0.94,
            rule_c=0.95,
            dict_c=1.0,
            rule_name="path_alias_exact",
        )
    if len(path_hits) > 1:
        names = [projects_by_id[pid].name for pid in path_hits]
        return make_outcome(
            None,
            "PATH_ALIAS",
            struct_c=0.40,
            rule_c=0.30,
            dict_c=0.50,
            rule_name="path_alias_conflict",
            blocking=True,
            candidates=names,
        )

    # 4. SUMMARY_ALIAS
    summary_lower = to_matching_lower(summary_text or "")
    sum_hits = find_exact_hits(summary_lower, {"CONTENT", "BOTH"})
    if len(sum_hits) == 1:
        return make_outcome(
            sum_hits[0],
            "SUMMARY_ALIAS",
            struct_c=0.92,
            rule_c=0.94,
            dict_c=1.0,
            rule_name="summary_alias_exact",
        )
    if len(sum_hits) > 1:
        names = [projects_by_id[pid].name for pid in sum_hits]
        return make_outcome(
            None,
            "SUMMARY_ALIAS",
            struct_c=0.40,
            rule_c=0.30,
            dict_c=0.50,
            rule_name="summary_alias_conflict",
            blocking=True,
            candidates=names,
        )

    # 5. CONTENT_ALIAS
    content_lower = to_matching_lower(full_text)
    content_hits = find_exact_hits(content_lower, {"CONTENT", "BOTH"})
    if len(content_hits) == 1:
        return make_outcome(
            content_hits[0],
            "CONTENT_ALIAS",
            struct_c=0.88,
            rule_c=0.90,
            dict_c=1.0,
            rule_name="content_alias_exact",
        )
    if len(content_hits) > 1:
        names = [projects_by_id[pid].name for pid in content_hits]
        return make_outcome(
            None,
            "CONTENT_ALIAS",
            struct_c=0.40,
            rule_c=0.30,
            dict_c=0.50,
            rule_name="content_alias_conflict",
            blocking=True,
            candidates=names,
        )

    # 6. FUZZY_SUGGESTION (restricted by RapidFuzz tiers: >=95 strong, 85-94 suggest+review, <85 reject)
    target_snippet = summary_lower or path_lower
    best_pid: int | None = None
    best_fuzzy = 0.0
    if target_snippet:
        for pid, tlist in terms_by_project.items():
            for term, _ in tlist:
                if len(term) < 5:
                    continue
                score = float(fuzz.partial_ratio(term, target_snippet))
                if score > best_fuzzy:
                    best_fuzzy = score
                    best_pid = pid

    tier = scorer.evaluate_fuzzy_tier(best_fuzzy)
    if tier == FuzzyMatchTier.STRONG and best_pid is not None:
        return make_outcome(
            best_pid,
            "FUZZY_SUGGESTION",
            struct_c=0.85,
            rule_c=0.86,
            dict_c=best_fuzzy / 100.0,
            rule_name="fuzzy_project_strong",
            soft=True,
        )
    if tier == FuzzyMatchTier.SUGGESTION_REVIEW and best_pid is not None:
        # 85-94: do NOT auto-assign silently; mark NEEDS_REVIEW with candidate suggestion
        return make_outcome(
            None,
            "FUZZY_SUGGESTION",
            struct_c=0.75,
            rule_c=0.75,
            dict_c=best_fuzzy / 100.0,
            rule_name="fuzzy_project_suggestion_review",
            soft=True,
            candidates=[projects_by_id[best_pid].name],
        )

    return make_outcome(
        None,
        None,
        struct_c=0.80,
        rule_c=0.80,
        dict_c=0.0,
        rule_name="no_project_match",
    )
