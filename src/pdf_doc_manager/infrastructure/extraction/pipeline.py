"""End-to-end Phase 3 administrative metadata extraction pipeline (IMetadataExtractor)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.domain.confidence import ConfidenceConfig, ConfidenceScorer
from pdf_doc_manager.domain.enums import TextSource, WarningCode
from pdf_doc_manager.domain.models import (
    ExtractionResult,
    FieldTrace,
    MainDocumentBoundary,
    PageContent,
    Project,
    ProjectAlias,
    WatchedFolder,
)
from pdf_doc_manager.domain.validation import DocumentCrossValidator
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import extract_doc_number
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import (
    apply_bid_dossier_override,
    classify_doc_type,
)
from pdf_doc_manager.infrastructure.extraction.document_classifier import (
    apply_engineering_classification,
)
from pdf_doc_manager.infrastructure.extraction.dossier_group_classifier import (
    classify_dossier_group,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.main_document_boundary_detector import (
    MainDocumentBoundaryDetector,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    detect_document_language,
)
from pdf_doc_manager.infrastructure.extraction.project_matcher import match_project
from pdf_doc_manager.infrastructure.extraction.recipients_parser import (
    extract_recipients_kinh_gui,
)
from pdf_doc_manager.infrastructure.extraction.signer_parser import extract_signer
from pdf_doc_manager.infrastructure.extraction.summary_parser import extract_summary


class AdminDocumentExtractionPipeline:
    """Modular rule/layout/dictionary extraction pipeline for Vietnamese admin PDFs."""

    def __init__(
        self,
        *,
        confidence_config: ConfidenceConfig | None = None,
        cross_validator: DocumentCrossValidator | None = None,
        boundary_detector: MainDocumentBoundaryDetector | None = None,
    ) -> None:
        self.scorer = ConfidenceScorer(confidence_config)
        self.validator = cross_validator or DocumentCrossValidator(self.scorer)
        self.boundary_detector = boundary_detector or MainDocumentBoundaryDetector()

    def extract(
        self,
        pages: list[PageContent],
        file_path: Path,
        folder_context: WatchedFolder | None = None,
        *,
        projects: list[Project] | None = None,
        aliases_by_project: dict[int, list[ProjectAlias]] | None = None,
        custom_issuers: list[dict[str, object]] | None = None,
        custom_classification_rules: list[dict[str, object]] | None = None,
        locked_project_id: int | None = None,
        has_text_source_conflict: bool = False,
        precomputed_boundary: MainDocumentBoundary | None = None,
    ) -> ExtractionResult:
        """Run all field extractors strictly on the first main document pages."""
        ordered_pages = sorted(pages, key=lambda p: p.page_number)
        boundary = precomputed_boundary or self.boundary_detector.detect(ordered_pages)
        main_page_set = set(boundary.main_pages)
        main_pages = [p for p in ordered_pages if p.page_number in main_page_set]
        if not main_pages and ordered_pages:
            main_pages = [ordered_pages[0]]

        layout = analyze_document_layout(main_pages)
        warnings: list[str] = []

        if boundary.is_uncertain:
            warnings.append(WarningCode.MAIN_DOCUMENT_BOUNDARY_UNCERTAIN.value)

        # Detect mixed/conflicting PDF_TEXT vs OCR sources across pages or caller signal
        distinct_sources = {
            src
            for src in layout.page_sources.values()
            if src in (TextSource.PDF_TEXT, TextSource.OCR)
        }
        if has_text_source_conflict or len(distinct_sources) > 1:
            if has_text_source_conflict:
                warnings.append(WarningCode.TEXT_SOURCE_CONFLICT.value)

        # 1. Document number
        doc_num_trace = extract_doc_number(layout, scorer=self.scorer)

        # 2. Issue date
        date_trace = extract_issue_date(layout, scorer=self.scorer)

        # 3. Summary (needed by doc_type_classifier & dossier_group)
        summary_trace = extract_summary(layout, scorer=self.scorer)

        # 4. Document type (doc_number suffix + heading + summary/V/v)
        doc_type_trace, doc_type_conflict = classify_doc_type(
            layout,
            doc_number_normalized=doc_num_trace.normalized_value,
            summary_text=summary_trace.current_value,
            scorer=self.scorer,
        )
        if (
            doc_type_trace.extraction_rule == "cong_van_vv_pattern"
            and summary_trace.bbox is not None
        ):
            doc_type_trace.bbox = summary_trace.bbox
        if doc_type_conflict:
            warnings.append(WarningCode.DOC_TYPE_CONFLICT.value)

        # 4b. For Biên bản / Hợp đồng / Phụ lục hợp đồng without a top-right ND30 dateline,
        # extract signing / meeting date from Page 1 ("Hôm nay, ngày ...", "Vào hồi ... ngày ...").
        if date_trace.current_value is None and (doc_type_trace.current_value or "") in (
            "Biên bản",
            "Biên bản nghiệm thu",
            "Hợp đồng",
            "Phụ lục hợp đồng",
            "Minutes of Meeting",
            "Contract",
        ):
            minutes_date = extract_issue_date(
                layout,
                scorer=self.scorer,
                allow_contract_or_minutes_date=True,
            )
            if minutes_date.current_value is not None:
                date_trace = minutes_date

        # 5. Issuing agency
        issuer_trace = extract_issuer(
            layout,
            custom_issuers=custom_issuers,
            scorer=self.scorer,
        )

        # 6. Signer & signer title
        signer_trace, signer_title = extract_signer(layout, scorer=self.scorer)

        # 7. Kính gửi (strictly opening section, never Nơi nhận)
        recipients_trace, end_uncertain = extract_recipients_kinh_gui(
            layout, scorer=self.scorer
        )
        if end_uncertain:
            warnings.append(WarningCode.RECIPIENTS_END_UNCERTAIN.value)
            warnings.append(WarningCode.LOW_RECIPIENTS_CONFIDENCE.value)

        # Dominant text source & OCR confidence for document-level matchers (main pages only)
        p1_src = layout.page_sources.get(1, TextSource.UNKNOWN)
        p1_ocr_conf = next(
            (p.ocr_confidence for p in main_pages if p.page_number == 1),
            None,
        )
        full_text = "\n".join(p.raw_text or "" for p in main_pages)

        # 8. Project matching
        proj_outcome = match_project(
            file_path=file_path,
            summary_text=summary_trace.current_value,
            full_text=full_text,
            projects=projects or [],
            aliases_by_project=aliases_by_project or {},
            folder_context=folder_context,
            locked_project_id=locked_project_id,
            text_source=p1_src,
            ocr_confidence=p1_ocr_conf,
            scorer=self.scorer,
        )
        if proj_outcome.has_conflict:
            warnings.append(WarningCode.PROJECT_CONFLICT.value)

        # 9. Dossier group (15 railway dossier groups)
        dossier_trace = classify_dossier_group(
            summary_text=summary_trace.current_value,
            doc_type=doc_type_trace.current_value,
            file_path=file_path,
            full_text=full_text,
            text_source=p1_src,
            ocr_confidence=p1_ocr_conf,
            scorer=self.scorer,
        )

        traces: dict[str, FieldTrace] = {
            "doc_number": doc_num_trace,
            "issue_date": date_trace,
            "doc_type": doc_type_trace,
            "issuer_name": issuer_trace,
            "signer_name": signer_trace,
            "summary": summary_trace,
            "recipients_to": recipients_trace,
            "project": proj_outcome.trace,
            "document_group": dossier_trace,
        }

        keywords = [
            k
            for k in (
                doc_type_trace.current_value,
                dossier_trace.current_value,
                proj_outcome.project_name,
            )
            if k
        ]

        result = ExtractionResult(
            doc_number=doc_num_trace.current_value,
            doc_number_normalized=doc_num_trace.normalized_value,
            issue_date=date_trace.normalized_value,
            issue_date_raw=date_trace.raw_extracted_value,
            doc_type=doc_type_trace.current_value,
            issuer_name=issuer_trace.current_value,
            signer_name=signer_trace.current_value,
            signer_title=signer_title,
            summary=summary_trace.current_value,
            recipients_to=recipients_trace.current_value,
            project_id=proj_outcome.project_id,
            project_name=proj_outcome.project_name,
            project_match_source=proj_outcome.match_source,
            document_group=dossier_trace.current_value,
            keywords=keywords,
            field_traces=traces,
            warning_codes=warnings,
            is_multi_document=(
                boundary.has_multiple_documents or (layout.multi_document_count > 1)
            ),
            candidate_projects=proj_outcome.candidate_projects,
            boundary=boundary,
        )
        p1_raw = next((p.raw_text for p in main_pages if p.page_number == 1), None)
        result.document_language = detect_document_language(
            page_text=p1_raw,
            summary=result.summary,
            issuer_name=result.issuer_name,
            source_path=file_path,
            std_code=result.doc_number,
        )
        result, _ = apply_engineering_classification(
            result,
            pages=main_pages,
            file_path=file_path,
            custom_rules=custom_classification_rules,
            scorer=self.scorer,
        )
        result, _ = apply_bid_dossier_override(
            result,
            file_path=file_path,
            page1_text=p1_raw,
            scorer=self.scorer,
        )
        result, _ = apply_filename_cross_check(
            result,
            file_path.name,
            scorer=self.scorer,
        )
        return self.validator.validate(result)
