"""Phase 3 Application Service orchestrating administrative document metadata extraction."""

from __future__ import annotations

import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz

from pdf_doc_manager.application.main_doc_ocr_orchestrator import (
    MainDocumentOcrOrchestrator,
)
from pdf_doc_manager.config import AiConfig, OcrConfig
from pdf_doc_manager.constants import (
    AI_STATUS_COMPLETED,
    AI_STATUS_FAILED,
    AI_STATUS_OCR_FALLBACK,
    AI_STATUS_PENDING,
    EXTRACTION_PIPELINE_VERSION,
    META_EXTRACTED_SHA256_KEY,
    META_EXTRACTED_WITH_HEADER_OCR_KEY,
    META_NEEDS_REEXTRACT_KEY,
    META_PIPELINE_VERSION_KEY,
    OFFLINE_POLICY_DEFER_AI,
    OFFLINE_POLICY_IMMEDIATE_OCR,
)
from pdf_doc_manager.domain.confidence import ConfidenceConfig
from pdf_doc_manager.domain.enums import (
    AuditActionType,
    ExtractionMethod,
    FileSyncState,
    OcrMode,
    PdfType,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    DocumentRecord,
    ExtractionResult,
    FieldTrace,
    MainDocumentBoundary,
    OcrRunRecord,
    PageContent,
    ProjectAlias,
)
from pdf_doc_manager.infrastructure.concurrency import (
    SharedWorkerPoolManager,
    get_default_pool_manager,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
    OcrRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiApiError,
    GeminiRateLimitError,
    GeminiVisionClient,
    build_extraction_result_from_ai_payload,
    build_header_footer_composite_jpeg,
    select_footer_page_number,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    MultiProviderAiClient,
)
from pdf_doc_manager.infrastructure.ai.proxy_vision_client import ProxyQuotaError
from pdf_doc_manager.application.file_renamer import (
    is_contract_or_minutes_doc,
    is_standard_doc,
    is_technical_dossier_doc,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    build_full_page1_high_dpi_jpeg,
    build_optimized_scan_jpeg,
    build_stage2_header_zoom_jpeg,
)
from pdf_doc_manager.infrastructure.ai.weighted_scheduler import (
    AllSlotsCoolingDown,
    AttemptBudget,
    PermanentAiError,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import scrub_secret_text
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_blank_doc_number_suffix,
    extract_doc_number,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    Tier1Verdict,
    evaluate_native_header_fields,
    evaluate_stage1_needs_header_zoom,
    has_admin_filename_cues,
    has_nd30_header_markers,
    is_signature_overlay_only_text,
    merge_stage2_header_result,
    overlaps_header_field_lines,
)
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import (
    apply_bid_dossier_override,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.infrastructure.extraction.signer_parser import (
    has_signer_authority_cue,
)
from pdf_doc_manager.infrastructure.ocr.cache import deserialize_blocks
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.ocr.pipeline import (
    CancellationToken,
    ProgressCallback,
)
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.pdf.text_quality import TextQualityChecker
from pdf_doc_manager.infrastructure.watcher.fingerprint import compute_sha256
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import to_windows_long_path
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.extraction_service")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExtractionService:
    """Extracts structured Vietnamese administrative metadata from Phase 1-2 text/OCR."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        confidence_config: ConfidenceConfig | None = None,
        pipeline: AdminDocumentExtractionPipeline | None = None,
        pool_manager: SharedWorkerPoolManager | None = None,
    ) -> None:
        self.db = db
        self.pool_manager = pool_manager
        self.doc_repo = DocumentRepository(db)
        self.folder_repo = FolderRepository(db)
        self.project_repo = ProjectRepository(db)
        self.ocr_repo = OcrRepository(db)
        self.audit_repo = AuditRepository(db)
        self.pipeline = pipeline or AdminDocumentExtractionPipeline(
            confidence_config=confidence_config
        )

    def _hydrate_ocr_blocks_and_detect_conflict(
        self,
        document_id: int,
        pages: list[PageContent],
    ) -> bool:
        """Attach bounding boxes from Phase 2 ocr_page_results and check PDF_TEXT vs OCR conflicts."""
        history = self.ocr_repo.list_page_history(document_id)
        if not history:
            return False

        active_by_page = {
            int(row["page_number"]): row
            for row in history
            if int(row["is_active"]) == 1
        }
        has_conflict = False
        for page in pages:
            row = active_by_page.get(page.page_number)
            if row is None:
                continue
            blocks_json = str(row.get("blocks_json") or "")
            if blocks_json and not page.blocks:
                page.blocks = deserialize_blocks(blocks_json)

            orig_pdf = to_matching_upper(str(row.get("original_pdf_text") or ""))
            ocr_txt = to_matching_upper(str(row.get("ocr_text") or ""))
            if len(orig_pdf) >= 20 and len(ocr_txt) >= 20:
                if float(fuzz.ratio(orig_pdf, ocr_txt)) < 75.0:
                    has_conflict = True
        return has_conflict

    def is_document_up_to_date(
        self,
        doc: DocumentRecord,
        *,
        require_header_ocr_pass: bool = False,
        verify_disk_fingerprint: bool = True,
    ) -> bool:
        """Return True if file SHA-256, OCR state, and pipeline version match last extraction."""
        if (
            not doc.sha256
            or doc.content_extracted_at is None
            or doc.file_sync_state != FileSyncState.READY
            or doc.review_status == ReviewStatus.ERROR
        ):
            return False

        meta = doc.pdf_metadata or {}
        if meta.get(META_NEEDS_REEXTRACT_KEY) == "1":
            return False
        if meta.get(META_EXTRACTED_SHA256_KEY) != doc.sha256:
            return False
        if meta.get(META_PIPELINE_VERSION_KEY) != EXTRACTION_PIPELINE_VERSION:
            return False
        if meta.get("_extracted_ocr_pages_count") != str(doc.ocr_pages_count):
            return False
        if (
            require_header_ocr_pass
            and meta.get(META_EXTRACTED_WITH_HEADER_OCR_KEY) != "1"
        ):
            return False

        if verify_disk_fingerprint:
            fpath = Path(doc.file_path)
            long_path = to_windows_long_path(fpath)
            if not os.path.isfile(long_path):
                return False
            try:
                st = os.stat(long_path)
                if st.st_size != doc.file_size or st.st_mtime_ns != doc.mtime_ns:
                    disk_sha = compute_sha256(fpath, sync_state=FileSyncState.READY)
                    if disk_sha != doc.sha256:
                        return False
            except OSError:
                return False

        return True

    _NON_SIGNED_TECHNICAL_TYPES: frozenset[str] = frozenset(
        {
            "bản vẽ",
            "hồ sơ thiết kế",
            "báo cáo nghiên cứu khả thi",
            "báo cáo nghiên cứu tiền khả thi",
            "báo cáo khảo sát",
            "chỉ dẫn kỹ thuật",
            "dự toán",
            "dự toán / bảng giá",
            "bảng tiến độ",
            "chứng chỉ / co-cq",
            "phi văn bản",
        }
    )

    def _apply_digital_signature_signer_fallback(
        self,
        file_path: Path,
        result: ExtractionResult,
        *,
        pdf_engine: IPdfEngine | None,
        locked_set: set[str],
        pdf_metadata: dict[str, Any] | None = None,
        file_size: int | None = None,
    ) -> ExtractionResult:
        """Recover signer_name/signer_title from PDF /Sig digital signatures when text/OCR missed it."""
        if (
            result.review_status == ReviewStatus.SKIPPED_NON_TEXT
            or result.signer_name is not None
            or "signer_name" in locked_set
        ):
            return result
        if str(result.doc_type or "").strip().lower() in self._NON_SIGNED_TECHNICAL_TYPES:
            return result
        if (
            pdf_metadata is not None
            and str(pdf_metadata.get("has_digital_signature") or "") != "1"
            and int(file_size or 0) >= 15 * 1024 * 1024
        ):
            return result
        eng = pdf_engine or create_pdf_engine()
        get_sigs = getattr(eng, "get_digital_signatures", None)
        if not callable(get_sigs):
            return result
        try:
            sigs = get_sigs(file_path) or []
        except Exception:
            return result
        if not sigs:
            return result

        first_sig = sigs[0]
        signer_name = (first_sig.get("signer_name") or "").strip()
        if not signer_name:
            return result
        signer_title = (first_sig.get("signer_title") or "").strip() or None

        bd = self.pipeline.scorer.build_breakdown(
            text_source=TextSource.PDF_TEXT,
            ocr_confidence=0.95,
            structure_confidence=0.90,
            rule_confidence=0.92,
            dictionary_fuzzy_confidence=0.90,
        )
        sig_trace = FieldTrace(
            field_name="signer_name",
            raw_extracted_value=signer_name,
            normalized_value=signer_name,
            current_value=signer_name,
            source_page=max(1, (result.boundary.end_page if result.boundary else 1)),
            confidence_score=bd.combined_confidence,
            confidence_breakdown=bd,
            extraction_method=ExtractionMethod.HEURISTIC,
            extraction_rule="pdf_digital_signature_sig",
            text_source=TextSource.PDF_TEXT,
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
        result.signer_name = signer_name
        result.field_traces["signer_name"] = sig_trace
        if result.signer_title is None and signer_title and "signer_title" not in locked_set:
            result.signer_title = signer_title
            result.field_traces["signer_title"] = FieldTrace(
                field_name="signer_title",
                raw_extracted_value=signer_title,
                normalized_value=signer_title,
                current_value=signer_title,
                source_page=sig_trace.source_page,
                confidence_score=bd.combined_confidence,
                confidence_breakdown=bd,
                extraction_method=ExtractionMethod.HEURISTIC,
                extraction_rule="pdf_digital_signature_sig",
                text_source=TextSource.PDF_TEXT,
                review_status=ReviewStatus.AUTO_VERIFIED,
            )
        logger.info(
            "Khôi phục người ký từ chữ ký số /Sig (%s): signer_name=%s",
            file_path.name,
            signer_name,
        )
        return self.pipeline.validator.validate(result)

    def _apply_v122_postprocessing(
        self,
        file_path: Path,
        result: ExtractionResult,
        *,
        locked_set: set[str],
        page1_text: str | None,
    ) -> ExtractionResult:
        """v1.2.2: bid-dossier tagging + file name cross-check (shared by Offline and AI Hybrid paths)."""
        if result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
            return result
        scorer = self.pipeline.scorer
        try:
            result, bid_changed = apply_bid_dossier_override(
                result,
                file_path=file_path,
                page1_text=page1_text,
                scorer=scorer,
            )
            result, fn_changed = apply_filename_cross_check(
                result,
                file_path.name,
                locked_fields=locked_set,
                scorer=scorer,
            )
        except Exception as exc:  # post-processing must never break extraction
            logger.debug("Hậu xử lý v1.2.2 bỏ qua cho %s: %s", file_path.name, exc)
            return result
        if bid_changed or fn_changed:
            return self.pipeline.validator.validate(result)
        return result

    def _try_inherit_from_sha256_donor(
        self,
        doc: DocumentRecord,
        *,
        ai_requested: bool = False,
        auto_link_references: bool = False,
    ) -> ExtractionResult | None:
        """Inherit already-extracted metadata from a SHA-256 identical sibling while respecting locks."""
        if not doc.sha256 or doc.id is None:
            return None
        donor = self.doc_repo.find_extracted_by_sha256(
            doc.sha256,
            exclude_doc_id=doc.id,
            require_ai=False,
        )
        if donor is None:
            return None
        donor_meta = donor.pdf_metadata or {}
        if donor_meta.get(META_PIPELINE_VERSION_KEY) != EXTRACTION_PIPELINE_VERSION:
            return None
        if ai_requested:
            donor_engine = str(donor.ocr_engine or "").strip().lower()
            donor_used_ai = donor_engine.startswith(
                (
                    "gemini:",
                    "groq:",
                    "mistral:",
                    "openrouter:",
                    "ollama:",
                    "openai_compatible:",
                    "proxy:",
                )
            )
            donor_is_non_admin = donor.review_status == ReviewStatus.SKIPPED_NON_TEXT
            donor_clean_text = (
                donor.pdf_type == PdfType.TEXT
                and (donor.ocr_pages_count or 0) == 0
                and bool(donor.doc_number)
                and bool(donor.issuer_name)
            )
            if not (donor_used_ai or donor_is_non_admin or donor_clean_text):
                return None

        locked_set = set(doc.locked_fields)
        for fname, existing_trace in doc.field_traces.items():
            if existing_trace.is_locked:
                locked_set.add(fname)

        result = self._build_cached_result_from_doc(donor)
        cloned_traces: dict[str, FieldTrace] = {}
        for fname, tr in donor.field_traces.items():
            cloned_traces[fname] = FieldTrace(
                field_name=tr.field_name,
                raw_extracted_value=tr.raw_extracted_value,
                normalized_value=tr.normalized_value,
                current_value=tr.current_value,
                source_page=tr.source_page,
                bbox=tr.bbox,
                confidence_score=tr.confidence_score,
                confidence_breakdown=tr.confidence_breakdown,
                extraction_method=tr.extraction_method,
                extraction_rule=tr.extraction_rule,
                text_source=tr.text_source,
                review_status=tr.review_status,
                preprocessing_profile=tr.preprocessing_profile,
                candidates=list(tr.candidates),
            )
        result.field_traces = cloned_traces

        self._apply_result_to_document(doc, result, locked_set)
        doc.needs_ocr = False
        doc.ocr_engine = donor.ocr_engine
        doc.ocr_pages_count = donor.ocr_pages_count
        doc.processing_ms = 0
        doc.content_extracted_at = doc.content_extracted_at or _utc_now_iso()
        doc.pdf_metadata[META_EXTRACTED_SHA256_KEY] = doc.sha256
        doc.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        doc.pdf_metadata["_extracted_ocr_pages_count"] = str(doc.ocr_pages_count)
        doc.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = donor_meta.get(
            META_EXTRACTED_WITH_HEADER_OCR_KEY, "1"
        )
        doc.pdf_metadata["_inherited_from_doc_id"] = str(donor.id)
        doc.pdf_metadata.pop(META_NEEDS_REEXTRACT_KEY, None)

        audit_entry = AuditLogEntry(
            document_id=doc.id,
            field_name="ALL_EXTRACTED_FIELDS",
            action_type=AuditActionType.EXTRACT,
            new_value=f"inherited_from={donor.id}, status={doc.review_status.value}",
            changed_by="SYSTEM",
            reason=f"SHA-256 duplicate metadata inheritance from doc #{donor.id}",
        )
        self.doc_repo.upsert_document(
            doc,
            pages=None,
            sync_fts=True,
            audit_entry=audit_entry,
        )
        if auto_link_references and doc.id is not None:
            try:
                ReferenceLinker(self.db).index_document_references(doc.id)
            except Exception as exc:
                logger.debug("Bỏ qua lỗi liên kết chuỗi văn bản trên doc #%d: %s", doc.id, exc)
        logger.info(
            "Kế thừa metadata SHA-256 cho doc #%d (%s) từ bản gốc #%d (tiết kiệm OCR/AI).",
            doc.id,
            doc.file_name,
            donor.id,
        )
        return self._build_cached_result_from_doc(doc)

    def mark_needs_reextract(self, document_id: int) -> None:
        """Flag a document so the next incremental extraction run re-processes it."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để đánh dấu trích xuất lại.")
        doc.pdf_metadata[META_NEEDS_REEXTRACT_KEY] = "1"
        self.doc_repo.upsert_document(doc, pages=None)

    @staticmethod
    def _build_cached_result_from_doc(doc: DocumentRecord) -> ExtractionResult:
        """Reconstruct ExtractionResult from persisted DB columns/traces when skipping unchanged files."""
        keywords = (
            [k.strip() for k in doc.keywords.split(",") if k.strip()]
            if doc.keywords
            else []
        )
        proj_trace = doc.field_traces.get("project")
        project_name = proj_trace.current_value if proj_trace else None
        return ExtractionResult(
            doc_number=doc.doc_number,
            doc_number_normalized=doc.doc_number_normalized,
            issue_date=doc.issue_date,
            issue_date_raw=doc.issue_date_raw,
            doc_type=doc.doc_type,
            issuer_name=doc.issuer_name,
            signer_name=doc.signer_name,
            signer_title=doc.signer_title,
            summary=doc.summary,
            recipients_to=doc.recipients_to,
            project_id=doc.project_id,
            project_name=project_name,
            project_match_source=doc.project_match_source,
            document_group=doc.document_group,
            keywords=keywords,
            overall_confidence=doc.overall_confidence,
            review_status=doc.review_status,
            field_traces=dict(doc.field_traces),
            warning_codes=list(doc.review_reasons),
            is_multi_document=(WarningCode.MULTI_DOCUMENT_PDF.value in doc.review_reasons),
        )

    def load_folder_extraction_context(
        self, folder_id: int
    ) -> tuple[Any, list[Any], dict[int, list[ProjectAlias]]]:
        """Pre-load folder metadata, active projects, and aliases once for batch extraction."""
        folder = self.folder_repo.get_by_id(folder_id)
        projects = self.project_repo.list_projects(status="ACTIVE")
        aliases_by_project: dict[int, list[ProjectAlias]] = {
            p.id: self.project_repo.list_aliases(p.id)
            for p in projects
            if p.id is not None
        }
        return folder, projects, aliases_by_project

    def extract_document(
        self,
        document_id: int,
        *,
        precomputed_boundary: MainDocumentBoundary | None = None,
        enable_header_ocr: bool = False,
        ocr_config: OcrConfig | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        force_reextract: bool = False,
        pre_rendered_page1_bgr: Any | None = None,
        cancellation_token: CancellationToken | None = None,
        allow_non_admin_fast_skip: bool = True,
        auto_link_references: bool = False,
        extra_review_reasons: list[str] | tuple[str, ...] | None = None,
        _preloaded_context: tuple[Any, list[Any], dict[int, list[ProjectAlias]]] | None = None,
    ) -> ExtractionResult:
        """Run Phase 3 extraction on the first main document while honoring Field Locking."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để trích xuất.")

        if doc.file_sync_state == FileSyncState.ONLINE_ONLY or doc.pdf_type in (
            PdfType.ENCRYPTED,
            PdfType.CORRUPTED,
        ):
            raise RuntimeError(
                f"Không thể trích xuất cho document #{document_id} "
                f"(sync={doc.file_sync_state.value}, pdf={doc.pdf_type.value})."
            )

        if not force_reextract and self.is_document_up_to_date(
            doc, require_header_ocr_pass=enable_header_ocr
        ):
            logger.debug(
                "Bỏ qua trích xuất doc #%d (%s) vì SHA-256 & pipeline %s không thay đổi.",
                document_id,
                doc.file_name,
                EXTRACTION_PIPELINE_VERSION,
            )
            return self._build_cached_result_from_doc(doc)

        if not force_reextract:
            inherited = self._try_inherit_from_sha256_donor(
                doc,
                ai_requested=False,
                auto_link_references=auto_link_references,
            )
            if inherited is not None:
                return inherited

        started = time.perf_counter()
        pages = self.doc_repo.get_pages(document_id)
        if not pages:
            raise RuntimeError(
                f"Document #{document_id} chưa có nội dung trang (cần chạy Phase 1/2 trước)."
            )

        page1_refreshed = False
        # On force_reextract for local native-text PDFs (especially digitally signed / annotated PDFs),
        # refresh Page 1 text via pdf_engine so newly supported Widget/FreeText annotations (VGCA number/date)
        # are spliced into the text without needing a full folder rescan.
        if (
            force_reextract
            and pages
            and pages[0].text_source == TextSource.PDF_TEXT
            and doc.file_sync_state == FileSyncState.READY
            and doc.file_path
        ):
            try:
                fpath = Path(doc.file_path)
                if fpath.is_file():
                    eng = pdf_engine or create_pdf_engine()
                    refreshed_p1 = eng.extract_page_text(fpath, 1)
                    if refreshed_p1.raw_text and refreshed_p1.raw_text.strip() != (pages[0].raw_text or "").strip():
                        pages[0] = refreshed_p1
                        page1_refreshed = True
            except Exception as exc:
                logger.debug("Không làm mới Page 1 annotation doc #%d: %s", document_id, exc)

        has_conflict = self._hydrate_ocr_blocks_and_detect_conflict(document_id, pages)
        if _preloaded_context is not None:
            folder, projects, aliases_by_project = _preloaded_context
        else:
            folder, projects, aliases_by_project = self.load_folder_extraction_context(
                doc.folder_id
            )

        locked_set = set(doc.locked_fields)
        for fname, existing_trace in doc.field_traces.items():
            if existing_trace.is_locked:
                locked_set.add(fname)

        locked_project_id = doc.project_id if "project" in locked_set else None

        is_non_admin_skip = allow_non_admin_fast_skip and (
            (
                precomputed_boundary is not None
                and precomputed_boundary.attachment_kind == "NON_ADMIN_SKIP"
            )
            or assess_page1_administrative(pages[0])[0]
        )
        if is_non_admin_skip:
            skip_boundary = precomputed_boundary or MainDocumentBoundary(
                start_page=1,
                end_page=1,
                main_pages=[1],
                skipped_pages=list(range(2, max(1, len(pages)) + 1)),
                attachment_start_page=(2 if len(pages) > 1 else None),
                attachment_kind="NON_ADMIN_SKIP",
                confidence=0.95,
                reasons=["non_administrative_page1_fast_skip"],
                stopped_early_ocr=(len(pages) > 1),
            )
            result = ExtractionResult(
                doc_type="Phi văn bản",
                overall_confidence=0.0,
                review_status=ReviewStatus.SKIPPED_NON_TEXT,
                warning_codes=[WarningCode.NON_ADMINISTRATIVE_PDF.value],
                boundary=skip_boundary,
            )
            self._apply_result_to_document(doc, result, locked_set)
            if extra_review_reasons:
                merged_reasons = list(doc.review_reasons)
                for r_code in extra_review_reasons:
                    if r_code and r_code not in merged_reasons:
                        merged_reasons.append(r_code)
                doc.review_reasons = merged_reasons
            doc.needs_ocr = False
            doc.processing_ms = int((time.perf_counter() - started) * 1000)
            doc.content_extracted_at = doc.content_extracted_at or _utc_now_iso()
            doc.pdf_metadata[META_EXTRACTED_SHA256_KEY] = doc.sha256
            doc.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
            doc.pdf_metadata["_extracted_ocr_pages_count"] = str(doc.ocr_pages_count)
            doc.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = (
                "1" if enable_header_ocr else doc.pdf_metadata.get(META_EXTRACTED_WITH_HEADER_OCR_KEY, "0")
            )
            doc.pdf_metadata.pop(META_NEEDS_REEXTRACT_KEY, None)
            audit_entry = AuditLogEntry(
                document_id=document_id,
                field_name="ALL_EXTRACTED_FIELDS",
                action_type=AuditActionType.EXTRACT,
                new_value=f"status={doc.review_status.value}, type=Phi văn bản",
                changed_by="SYSTEM",
                reason="Non-administrative Page 1 fast-skip",
            )
            self.doc_repo.upsert_document(
                doc,
                pages=None,
                sync_fts=True,
                audit_entry=audit_entry,
            )
            logger.info(
                "Bỏ qua nhanh phi văn bản hành chính doc #%d (%s): %s",
                document_id,
                doc.file_name,
                doc.review_status.value,
            )
            return result

        result = self.pipeline.extract(
            pages,
            Path(doc.file_path),
            folder_context=folder,
            projects=projects,
            aliases_by_project=aliases_by_project,
            locked_project_id=locked_project_id,
            has_text_source_conflict=has_conflict,
            precomputed_boundary=precomputed_boundary,
        )

        if enable_header_ocr and Path(doc.file_path).is_file():
            cfg = ocr_config or OcrConfig()
            p_eng = pdf_engine or create_pdf_engine()
            annot_info: dict[str, object] = {}
            inspect_annots = getattr(p_eng, "inspect_page_annotations", None)
            if callable(inspect_annots):
                annot_info = inspect_annots(Path(doc.file_path), 1)
            has_sig_or_annot = bool(
                int(annot_info.get("signature_count", 0) or 0) > 0
                or int(annot_info.get("header_annot_count", 0) or 0) > 0
                or int(annot_info.get("annot_count", 0) or 0) > 0
            )
            from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import (
                HeaderOcrAnalyzer,
            )

            should_header, _ = HeaderOcrAnalyzer.should_run_header_ocr(
                pages[0],
                result,
                has_signatures_or_annots=has_sig_or_annot,
                annot_info=annot_info,
            )
            if should_header or pages[0].text_source == TextSource.OCR:
                o_eng = ocr_engine or OcrEngineFactory.create(cfg)
                if o_eng.is_available(cfg.language):
                    analyzer = HeaderOcrAnalyzer(
                        pdf_engine=p_eng,
                        ocr_engine=o_eng,
                        ocr_config=cfg,
                        confidence_scorer=self.pipeline.scorer,
                    )
                    result = analyzer.analyze_and_reconcile(
                        Path(doc.file_path),
                        pages[0],
                        result,
                        has_signatures_or_annots=has_sig_or_annot,
                        annot_info=annot_info,
                        pre_rendered_bgr=pre_rendered_page1_bgr,
                        cancellation_token=cancellation_token,
                    )

            # P1-C: Red-stamp recovery pass on last main page when signer_name is still missing
            if (
                result.signer_name is None
                and result.review_status != ReviewStatus.SKIPPED_NON_TEXT
                and not (
                    cancellation_token is not None
                    and (
                        getattr(cancellation_token, "should_stop", lambda: False)()
                        or cancellation_token.is_cancelled()
                    )
                )
            ):
                last_main_page = pages[-1]
                if result.boundary is not None and result.boundary.main_pages:
                    end_p = result.boundary.main_pages[-1]
                    last_main_page = next(
                        (p for p in pages if p.page_number == end_p), pages[-1]
                    )
                if has_signer_authority_cue(last_main_page.raw_text) or bool(
                    result.signer_title
                ):
                    o_eng_sig = ocr_engine or OcrEngineFactory.create(cfg)
                    if o_eng_sig.is_available(cfg.language):
                        sig_pre_bgr = (
                            pre_rendered_page1_bgr
                            if last_main_page.page_number == 1
                            else None
                        )
                        from pdf_doc_manager.infrastructure.ocr.signer_red_stamp_recovery import (
                            recover_signer_under_red_stamp,
                        )

                        result = recover_signer_under_red_stamp(
                            Path(doc.file_path),
                            last_main_page,
                            result,
                            pdf_engine=p_eng,
                            ocr_engine=o_eng_sig,
                            ocr_config=cfg,
                            confidence_scorer=self.pipeline.scorer,
                            cancellation_token=cancellation_token,
                            pre_rendered_bgr=sig_pre_bgr,
                        )

        result = self._apply_digital_signature_signer_fallback(
            Path(doc.file_path),
            result,
            pdf_engine=pdf_engine,
            locked_set=locked_set,
            pdf_metadata=doc.pdf_metadata,
            file_size=doc.file_size,
        )
        result = self._apply_v122_postprocessing(
            Path(doc.file_path),
            result,
            locked_set=locked_set,
            page1_text=(pages[0].raw_text if pages else None),
        )

        if cancellation_token is not None and (
            getattr(cancellation_token, "should_stop", lambda: False)()
            or cancellation_token.is_cancelled()
        ):
            logger.info("Hủy/tạm dừng lưu metadata doc #%d theo yêu cầu người dùng.", document_id)
            return result

        # Apply extracted values strictly to unlocked fields only
        self._apply_result_to_document(doc, result, locked_set)
        if extra_review_reasons:
            merged_reasons = list(doc.review_reasons)
            for r_code in extra_review_reasons:
                if r_code and r_code not in merged_reasons:
                    merged_reasons.append(r_code)
            doc.review_reasons = merged_reasons
        doc.processing_ms = int((time.perf_counter() - started) * 1000)
        doc.content_extracted_at = doc.content_extracted_at or _utc_now_iso()
        doc.pdf_metadata[META_EXTRACTED_SHA256_KEY] = doc.sha256
        doc.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        doc.pdf_metadata["_extracted_ocr_pages_count"] = str(doc.ocr_pages_count)
        if enable_header_ocr or "TIER1_NON_ADMIN_NATIVE" in (extra_review_reasons or ()):
            doc.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "1"
        elif META_EXTRACTED_WITH_HEADER_OCR_KEY not in doc.pdf_metadata:
            doc.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "0"
        doc.pdf_metadata.pop(META_NEEDS_REEXTRACT_KEY, None)

        boundary_info = ""
        if result.boundary is not None:
            boundary_info = (
                f" | main_pages={result.boundary.main_pages}"
                f", skipped_pages={result.boundary.skipped_pages}"
                f", attachment_kind={result.boundary.attachment_kind}"
                f", stopped_early_ocr={result.boundary.stopped_early_ocr}"
            )

        # Persist without passing pages so Phase 2 document_pages/ocr_page_results stay intact,
        # and record audit log in the same atomic transaction.
        audit_entry = AuditLogEntry(
            document_id=document_id,
            field_name="ALL_EXTRACTED_FIELDS",
            action_type=AuditActionType.EXTRACT,
            new_value=f"status={doc.review_status.value}, conf={doc.overall_confidence:.2f}",
            changed_by="SYSTEM",
            reason=f"Phase 3 main-document extraction{boundary_info}",
        )
        self.doc_repo.upsert_document(
            doc,
            pages=(pages if page1_refreshed else None),
            sync_fts=True,
            audit_entry=audit_entry,
        )
        if auto_link_references and doc.id is not None:
            try:
                ReferenceLinker(self.db).index_document_references(doc.id)
            except Exception as exc:
                logger.debug("Bỏ qua lỗi liên kết chuỗi văn bản trên doc #%d: %s", doc.id, exc)
        logger.info(
            "Trích xuất Phase 3 hoàn tất cho doc #%d: status=%s, conf=%.2f, warnings=%s%s",
            document_id,
            doc.review_status.value,
            doc.overall_confidence,
            doc.review_reasons,
            boundary_info,
        )
        return result

    @staticmethod
    def _evaluate_tier1(
        doc: DocumentRecord,
        pages: list[PageContent],
        pdf_engine: IPdfEngine,
    ) -> tuple[Tier1Verdict, tuple[str, ...]]:
        """Evaluate Page 1 native text quality and header completeness using the shared gate."""
        if doc.pdf_type != PdfType.TEXT or doc.needs_ocr or not pages:
            return Tier1Verdict.REJECT, ("NON_TEXT_OR_NEEDS_OCR",)
        checker = TextQualityChecker()
        for p in pages:
            if p.text_source != TextSource.PDF_TEXT:
                return Tier1Verdict.REJECT, ("NON_NATIVE_TEXT_SOURCE",)
            rep = checker.evaluate_text(p.raw_text, page_count=1)
            if rep.status != TextQualityStatus.GOOD or rep.needs_ocr:
                return Tier1Verdict.REJECT, ("POOR_TEXT_QUALITY",)

        p1_text = pages[0].raw_text or ""
        if is_signature_overlay_only_text(p1_text):
            return Tier1Verdict.REJECT, ("VGCA_SIGNATURE_OVERLAY_ONLY",)
        blank_suffix = extract_blank_doc_number_suffix(p1_text)
        layout1 = analyze_document_layout([pages[0]])
        dn_tr = extract_doc_number(layout1)
        iss_tr = extract_issuer(layout1)
        dt_tr = extract_issue_date(layout1)

        gate = evaluate_native_header_fields(
            p1_text,
            dn_tr,
            iss_tr,
            dt_tr,
            blank_suffix=blank_suffix,
        )
        if not gate.all_valid:
            if has_nd30_header_markers(p1_text):
                return Tier1Verdict.NEEDS_HEADER_RECOVERY, gate.reasons
            non_ws_len = sum(1 for ch in p1_text if not ch.isspace())
            if non_ws_len < 240 and has_admin_filename_cues(doc.file_name):
                return Tier1Verdict.NEEDS_HEADER_RECOVERY, ("SPARSE_NATIVE_ADMIN_FILENAME",)
            return Tier1Verdict.NON_ADMIN_NATIVE, ("TIER1_NON_ADMIN_NATIVE",)

        # P0.1-D: Never touch filesystem / hydrate Google Drive ONLINE_ONLY placeholders
        if doc.file_sync_state != FileSyncState.READY:
            return Tier1Verdict.ACCEPT, ()

        inspect_annots = getattr(pdf_engine, "inspect_page_annotations", None)
        if callable(inspect_annots) and doc.file_path:
            try:
                file_path = Path(doc.file_path)
                if file_path.is_file():
                    info = inspect_annots(file_path, 1)
                    if int(info.get("header_annot_count", 0) or 0) > 0:
                        rects = info.get("header_annot_rects")
                        if rects is not None and overlaps_header_field_lines(rects, layout1):
                            return (
                                Tier1Verdict.NEEDS_HEADER_RECOVERY,
                                ("PDF_HAS_HEADER_ANNOTATIONS",),
                            )
            except Exception as exc:
                logger.debug(
                    "inspect_page_annotations lỗi doc #%s: %s",
                    doc.id,
                    exc,
                )
        return Tier1Verdict.ACCEPT, ()

    @staticmethod
    def _is_clean_tier1_text_document(
        doc: DocumentRecord,
        pages: list[PageContent],
        pdf_engine: IPdfEngine,
    ) -> bool:
        """Legacy boolean wrapper: True for ACCEPT or NON_ADMIN_NATIVE (default native path)."""
        verdict, _ = ExtractionService._evaluate_tier1(doc, pages, pdf_engine)
        return verdict in (Tier1Verdict.ACCEPT, Tier1Verdict.NON_ADMIN_NATIVE)

    def _run_gemini_vision_tier(
        self,
        doc: DocumentRecord,
        *,
        client: GeminiVisionClient,
        ai_config: AiConfig,
        pdf_engine: IPdfEngine,
        ocr_config: OcrConfig | None = None,
        ocr_engine: IOcrEngine | None = None,
        cancellation_token: CancellationToken | None,
        audit_reason: str,
        auto_link_references: bool = False,
        high_dpi_full_page: bool = False,
        _preloaded_context: tuple[Any, list[Any], dict[int, list[ProjectAlias]]] | None = None,
    ) -> ExtractionResult:
        """Execute Gemini Vision Header+Footer (or Full-Page High-DPI) extraction respecting LOCKED fields."""
        assert doc.id is not None
        started = time.perf_counter()
        file_path = Path(doc.file_path)
        page_count = max(1, int(doc.page_count or 1))
        existing_pages = self.doc_repo.get_pages(doc.id)
        footer_page_num = select_footer_page_number(
            pdf_engine,
            file_path,
            page_count,
            pages=existing_pages,
        )
        bytes_per_page = int(doc.file_size or 0) // max(1, page_count)
        p1_max_pt = max(
            (
                max(float(p.page_width or 0.0), float(p.page_height or 0.0))
                for p in existing_pages
                if p.page_number == 1
            ),
            default=0.0,
        )
        is_heavy_cad_sheet = (bytes_per_page >= 15 * 1024 * 1024) or (p1_max_pt > 1250.0)
        auto_full_page_hint = (
            is_contract_or_minutes_doc(
                doc.doc_type,
                doc.file_name,
                include_non_admin=False,
                review_status=doc.review_status,
            )
            or is_technical_dossier_doc(doc.doc_type, doc.file_name)
            or is_standard_doc(doc.doc_type, doc.doc_number, doc.summary, doc.file_name)
            or page_count >= 30
        )
        use_full_page_stage1 = bool(
            high_dpi_full_page
            or (page_count > 1 and auto_full_page_hint and not is_heavy_cad_sheet)
        )
        if use_full_page_stage1:
            is_std_or_thick = bool(
                is_standard_doc(doc.doc_type, doc.doc_number, doc.summary, doc.file_name)
                or page_count >= 30
            )
            jpeg_bytes = build_full_page1_high_dpi_jpeg(
                pdf_engine,
                file_path,
                dpi=220 if high_dpi_full_page else (150 if is_std_or_thick else 190),
                max_width_px=1360 if high_dpi_full_page else (1120 if is_std_or_thick else 1280),
                jpeg_quality=int(getattr(ai_config, "jpeg_quality", 80) or 80),
                max_bytes=220_000 if high_dpi_full_page else (145_000 if is_std_or_thick else 195_000),
            )
        else:
            jpeg_bytes = build_optimized_scan_jpeg(
                pdf_engine,
                file_path,
                page_count,
                dpi=ai_config.render_dpi,
                header_ratio=max(0.45, float(getattr(ai_config, "header_crop_ratio", 0.35))),
                footer_ratio=ai_config.footer_crop_ratio,
                max_width_px=min(1024, int(ai_config.max_width_px or 1024)),
                footer_page_number=footer_page_num,
                pages=existing_pages,
                jpeg_quality=int(getattr(ai_config, "jpeg_quality", 78) or 78),
            )
        try:
            payload = client.extract_metadata_from_image(
                jpeg_bytes,
                file_name=doc.file_name,
                page_count=page_count,
                stage=1,
                doc_id=doc.id,
                cancellation_token=cancellation_token,
            )
        except TypeError:
            payload = client.extract_metadata_from_image(
                jpeg_bytes,
                file_name=doc.file_name,
                page_count=page_count,
                cancellation_token=cancellation_token,
            )
        actual_provider = getattr(client, "last_used_provider", None) or "gemini"
        actual_model = getattr(client, "last_used_model", None) or ai_config.model

        if _preloaded_context is not None:
            folder, projects, aliases_by_project = _preloaded_context
        else:
            folder, projects, aliases_by_project = self.load_folder_extraction_context(
                doc.folder_id
            )

        locked_set = set(doc.locked_fields)
        for fname, existing_trace in doc.field_traces.items():
            if existing_trace.is_locked:
                locked_set.add(fname)
        locked_project_id = doc.project_id if "project" in locked_set else None

        result = build_extraction_result_from_ai_payload(
            payload,
            file_path=file_path,
            page_count=page_count,
            scorer=self.pipeline.scorer,
            projects=projects,
            aliases_by_project=aliases_by_project,
            folder_context=folder,
            locked_project_id=locked_project_id,
            locked_fields=locked_set,
            allow_non_admin_metadata=high_dpi_full_page,
        )

        # Stage 2: 240-DPI Header Zoom (or Full-Page 1 220-DPI for Contracts/PLHĐ/Minutes)
        # Skip Stage 2 if Stage 1 already sent full Page 1 at high DPI.
        stage2_applied = False
        proxy_client = getattr(client, "proxy_client", None)
        proxy_rem = getattr(proxy_client, "last_daily_remaining", None)
        allow_stage2 = (
            not use_full_page_stage1
            and not is_heavy_cad_sheet
            and bool(getattr(ai_config, "stage2_header_zoom_enabled", True))
            and not (str(actual_provider).startswith("proxy") and proxy_rem is not None and proxy_rem <= 3)
            and not (
                cancellation_token is not None
                and (
                    getattr(cancellation_token, "should_stop", lambda: False)()
                    or cancellation_token.is_cancelled()
                )
            )
        )
        if allow_stage2:
            needs_zoom, zoom_reasons = evaluate_stage1_needs_header_zoom(result)
            stage1_is_contract_or_minutes = is_contract_or_minutes_doc(
                result.doc_type,
                doc.file_name,
                include_non_admin=False,
                review_status=result.review_status,
            )
            stage1_needs_full_cover = stage1_is_contract_or_minutes or (
                is_technical_dossier_doc(result.doc_type, doc.file_name)
                or (page_count > 1 and not (result.summary or "").strip())
            )
            if not needs_zoom and stage1_is_contract_or_minutes and page_count > 1:
                if not result.issue_date or not (result.issuer_name and " - " in result.issuer_name):
                    needs_zoom = True
                    zoom_reasons = ("STAGE1_CONTRACT_OR_MINUTES_FULL_PAGE1",)
            if needs_zoom:
                try:
                    if stage1_needs_full_cover:
                        zoom_bytes = build_full_page1_high_dpi_jpeg(
                            pdf_engine,
                            file_path,
                            dpi=220,
                            max_width_px=1360,
                            jpeg_quality=80,
                            max_bytes=220_000,
                        )
                    else:
                        zoom_bytes = build_stage2_header_zoom_jpeg(
                            pdf_engine,
                            file_path,
                            dpi=240,
                            header_ratio=max(0.52, float(getattr(ai_config, "header_crop_ratio", 0.35))),
                        )
                    stage2_budget = AttemptBudget(
                        max_attempts=2,
                        deadline=time.monotonic() + 30.0,
                    )
                    try:
                        payload2 = client.extract_metadata_from_image(
                            zoom_bytes,
                            file_name=doc.file_name,
                            page_count=page_count,
                            stage=2,
                            doc_id=doc.id,
                            budget=stage2_budget,
                            cancellation_token=cancellation_token,
                        )
                    except TypeError:
                        payload2 = client.extract_metadata_from_image(
                            zoom_bytes,
                            file_name=doc.file_name,
                            page_count=page_count,
                            cancellation_token=cancellation_token,
                        )
                    result2 = build_extraction_result_from_ai_payload(
                        payload2,
                        file_path=file_path,
                        page_count=page_count,
                        scorer=self.pipeline.scorer,
                        projects=projects,
                        aliases_by_project=aliases_by_project,
                        folder_context=folder,
                        locked_project_id=locked_project_id,
                        locked_fields=locked_set,
                    )
                    result = merge_stage2_header_result(
                        result, result2, locked_set=locked_set
                    )
                    stage2_applied = True
                    s2_prov = getattr(client, "last_used_provider", None) or actual_provider
                    s2_mod = getattr(client, "last_used_model", None) or actual_model
                    logger.info(
                        "Stage 2 Header 240-DPI hoàn tất cho doc #%d (%s, reasons=%s) qua %s:%s",
                        doc.id,
                        doc.file_name,
                        zoom_reasons,
                        s2_prov,
                        s2_mod,
                    )
                except Exception as exc:
                    # A9: Stage 2 error NEVER triggers PENDING_AI; keep valid Stage 1 result cleanly
                    warn_codes = list(getattr(result, "warning_codes", []) or [])
                    if "STAGE2_ZOOM_SKIPPED" not in warn_codes:
                        warn_codes.append("STAGE2_ZOOM_SKIPPED")
                    result.warning_codes = warn_codes
                    logger.debug(
                        "Bỏ qua Stage 2 Header Zoom cho doc #%d (%s), giữ kết quả Stage 1: %s",
                        doc.id,
                        doc.file_name,
                        scrub_secret_text(str(exc))[:180],
                    )

        # AI + Red-Stamp Synergy (skipped when v1.3.0 ai_first_bypass=True so scanned PDFs never touch Tesseract)
        if (
            not bool(getattr(ai_config, "ai_first_bypass", True))
            and result.review_status != ReviewStatus.SKIPPED_NON_TEXT
            and result.signer_name is None
            and "signer_name" not in locked_set
            and not (
                cancellation_token is not None
                and (
                    getattr(cancellation_token, "should_stop", lambda: False)()
                    or cancellation_token.is_cancelled()
                )
            )
        ):
            try:
                eff_ocr_cfg = ocr_config or OcrConfig()
                eff_ocr_eng = ocr_engine or OcrEngineFactory.create(eff_ocr_cfg)
                if eff_ocr_eng.is_available(eff_ocr_cfg.language):
                    footer_page = next(
                        (p for p in existing_pages if p.page_number == footer_page_num),
                        PageContent(
                            page_number=footer_page_num,
                            raw_text="",
                            text_source=TextSource.AI_VISION,
                        ),
                    )
                    from pdf_doc_manager.infrastructure.ocr.signer_red_stamp_recovery import (
                        recover_signer_under_red_stamp,
                    )

                    result = recover_signer_under_red_stamp(
                        file_path,
                        footer_page,
                        result,
                        pdf_engine=pdf_engine,
                        ocr_engine=eff_ocr_eng,
                        ocr_config=eff_ocr_cfg,
                        confidence_scorer=self.pipeline.scorer,
                        cancellation_token=cancellation_token,
                        force_run=True,
                    )
            except Exception as exc:
                logger.debug(
                    "Bổ sung Red-Stamp Recovery sau AI thất bại an toàn cho doc #%d (%s): %s",
                    doc.id,
                    doc.file_name,
                    exc,
                )

        result = self._apply_digital_signature_signer_fallback(
            file_path,
            result,
            pdf_engine=pdf_engine,
            locked_set=locked_set,
            pdf_metadata=doc.pdf_metadata,
            file_size=doc.file_size,
        )
        result = self._apply_v122_postprocessing(
            file_path,
            result,
            locked_set=locked_set,
            page1_text=next(
                (p.raw_text for p in existing_pages if p.page_number == 1),
                None,
            ),
        )

        if cancellation_token is not None and (
            getattr(cancellation_token, "should_stop", lambda: False)()
            or cancellation_token.is_cancelled()
        ):
            return result

        self._apply_result_to_document(doc, result, locked_set)
        doc.needs_ocr = False
        doc.ai_status = AI_STATUS_COMPLETED
        doc.ocr_engine = (
            f"{actual_provider}:{actual_model}"
            + ("+fullp1" if use_full_page_stage1 else ("+zoom" if stage2_applied else ""))
        )
        doc.processing_ms = int((time.perf_counter() - started) * 1000)
        doc.content_extracted_at = doc.content_extracted_at or _utc_now_iso()
        doc.pdf_metadata[META_EXTRACTED_SHA256_KEY] = doc.sha256
        doc.pdf_metadata[META_PIPELINE_VERSION_KEY] = EXTRACTION_PIPELINE_VERSION
        doc.pdf_metadata["_extracted_ocr_pages_count"] = str(doc.ocr_pages_count)
        doc.pdf_metadata[META_EXTRACTED_WITH_HEADER_OCR_KEY] = "1"
        doc.pdf_metadata.pop(META_NEEDS_REEXTRACT_KEY, None)

        audit_entry = AuditLogEntry(
            document_id=doc.id,
            field_name="ALL_EXTRACTED_FIELDS",
            action_type=AuditActionType.EXTRACT,
            new_value=f"status={doc.review_status.value}, engine={doc.ocr_engine}, conf={doc.overall_confidence:.2f}",
            changed_by="SYSTEM",
            reason=audit_reason,
        )
        self.doc_repo.upsert_document(
            doc,
            pages=None,
            sync_fts=True,
            audit_entry=audit_entry,
        )
        if auto_link_references and doc.id is not None:
            try:
                ReferenceLinker(self.db).index_document_references(doc.id)
            except Exception as exc:
                logger.debug("Bỏ qua lỗi liên kết chuỗi văn bản trên doc #%d: %s", doc.id, exc)
        logger.info(
            "Gemini Vision AI (%s) hoàn tất cho doc #%d (%s): doc_number=%s, status=%s",
            ai_config.model,
            doc.id,
            doc.file_name,
            doc.doc_number,
            doc.review_status.value,
        )
        return result

    def extract_document_with_ai(
        self,
        document_id: int,
        *,
        ai_config: AiConfig,
        ai_client: GeminiVisionClient | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_config: OcrConfig | None = None,
        ocr_engine: IOcrEngine | None = None,
        cancellation_token: CancellationToken | None = None,
        auto_link_references: bool = False,
        high_dpi_full_page: bool = False,
        _preloaded_context: tuple[Any, list[Any], dict[int, list[ProjectAlias]]] | None = None,
    ) -> ExtractionResult:
        """Tier 3: Explicitly re-extract a document using Gemini Vision AI while honoring Field Locking."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để trích xuất AI.")
        if doc.file_sync_state == FileSyncState.ONLINE_ONLY or doc.pdf_type in (
            PdfType.ENCRYPTED,
            PdfType.CORRUPTED,
        ):
            raise RuntimeError(
                f"Không thể trích xuất AI cho document #{document_id} "
                f"(sync={doc.file_sync_state.value}, pdf={doc.pdf_type.value})."
            )
        if not Path(doc.file_path).is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp PDF gốc: {doc.file_path}")

        if not high_dpi_full_page:
            inherited = self._try_inherit_from_sha256_donor(
                doc,
                ai_requested=True,
                auto_link_references=auto_link_references,
            )
            if inherited is not None:
                return inherited

        client = ai_client or MultiProviderAiClient(ai_config)
        if not client.is_configured():
            raise RuntimeError(
                "Chưa cấu hình AI Provider / API Key nào trong Cài đặt. Vui lòng thêm ít nhất 1 API Key hoặc bật Ollama Local."
            )
        shared_pdf = pdf_engine or create_pdf_engine()
        return self._run_gemini_vision_tier(
            doc,
            client=client,
            ai_config=ai_config,
            pdf_engine=shared_pdf,
            ocr_config=ocr_config,
            ocr_engine=ocr_engine,
            cancellation_token=cancellation_token,
            audit_reason=(
                f"Tier 3 full-page high-DPI Vision AI extraction ({ai_config.model})"
                if high_dpi_full_page
                else f"Tier 3 manual Gemini Vision AI extraction ({ai_config.model})"
            ),
            auto_link_references=auto_link_references,
            high_dpi_full_page=high_dpi_full_page,
            _preloaded_context=_preloaded_context,
        )

    def extract_document_with_main_doc_ocr(
        self,
        document_id: int,
        *,
        ocr_config: OcrConfig | None = None,
        ai_config: AiConfig | None = None,
        ai_client: GeminiVisionClient | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        ocr_mode: OcrMode | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
        force_reextract: bool = False,
        smart_early_stop: bool | None = None,
        allow_non_admin_fast_skip: bool | None = None,
        offline_policy: str | None = None,
        auto_link_references: bool = False,
        _preloaded_context: tuple[Any, list[Any], dict[int, list[ProjectAlias]]] | None = None,
    ) -> tuple[ExtractionResult, OcrRunRecord | None]:
        """Smart 3-Tier router: Tier 1 Clean Fast Path -> Tier 2 Gemini Vision (if enabled) -> Offline Tesseract."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để trích xuất.")

        if (
            not force_reextract
            and ocr_mode != OcrMode.FORCE_ALL
            and self.is_document_up_to_date(doc, require_header_ocr_pass=True)
        ):
            logger.debug(
                "Bỏ qua OCR + trích xuất doc #%d (%s) vì tệp & pipeline %s không đổi.",
                document_id,
                doc.file_name,
                EXTRACTION_PIPELINE_VERSION,
            )
            return self._build_cached_result_from_doc(doc), None

        cfg = ocr_config or OcrConfig()
        shared_pdf = pdf_engine or create_pdf_engine()

        # Tier 1 / Tier 2 Smart Routing before touching Tesseract
        active_ai_cfg = ai_config
        active_client = ai_client
        ai_enabled = bool(
            (active_ai_cfg is not None and active_ai_cfg.has_any_active_provider())
            or (active_client is not None and active_client.is_configured())
        )
        if not force_reextract and ocr_mode != OcrMode.FORCE_ALL:
            inherited = self._try_inherit_from_sha256_donor(
                doc,
                ai_requested=ai_enabled,
                auto_link_references=auto_link_references,
            )
            if inherited is not None:
                return inherited, None
        ai_failed_for_ocr_fallback = False
        extra_review_reasons: list[str] = []
        if ai_enabled and ocr_mode != OcrMode.FORCE_ALL and doc.file_sync_state == FileSyncState.READY and Path(doc.file_path).is_file():
            existing_pages = self.doc_repo.get_pages(document_id)
            verdict, _tier1_reasons = self._evaluate_tier1(doc, existing_pages, shared_pdf)
            # Proxy Quota Shield: only route NON_ADMIN_NATIVE to Vision when user has BYOK or local provider
            proxy_only_mode = bool(
                active_ai_cfg is not None
                and not active_ai_cfg.has_personal_or_local_provider()
                and active_ai_cfg.has_proxy_ready()
            )
            route_non_admin = bool(
                getattr(active_ai_cfg, "route_non_admin_text_to_vision", False)
            ) and not proxy_only_mode
            needs_ai = verdict in (
                Tier1Verdict.REJECT,
                Tier1Verdict.NEEDS_HEADER_RECOVERY,
            ) or (verdict is Tier1Verdict.NON_ADMIN_NATIVE and route_non_admin)
            if verdict is Tier1Verdict.NON_ADMIN_NATIVE and not route_non_admin:
                extra_review_reasons.append("TIER1_NON_ADMIN_NATIVE")
                logger.info(
                    "Giữ văn bản phi hành chính có text sạch ở luồng native (0 AI) cho doc #%d (%s).",
                    document_id,
                    doc.file_name,
                )
            if needs_ai:
                eff_ai_cfg = active_ai_cfg or AiConfig(enabled=True, api_keys=["injected"])
                eff_client = active_client or MultiProviderAiClient(eff_ai_cfg)
                eff_offline_policy = (
                    (offline_policy or getattr(eff_ai_cfg, "offline_policy", OFFLINE_POLICY_DEFER_AI))
                    .strip()
                    .upper()
                )
                try:
                    ai_result = self._run_gemini_vision_tier(
                        doc,
                        client=eff_client,
                        ai_config=eff_ai_cfg,
                        pdf_engine=shared_pdf,
                        ocr_config=cfg,
                        ocr_engine=ocr_engine,
                        cancellation_token=cancellation_token,
                        audit_reason=f"Tier 2 smart Vision AI extraction ({eff_ai_cfg.model})",
                        auto_link_references=auto_link_references,
                        _preloaded_context=_preloaded_context,
                    )
                    return ai_result, None
                except PermanentAiError as exc:
                    safe_msg = scrub_secret_text(str(exc))[:400]
                    doc.ai_status = AI_STATUS_FAILED
                    doc.review_status = ReviewStatus.NEEDS_REVIEW
                    reasons = list(doc.review_reasons)
                    if "PERMANENT_AI_ERROR" not in reasons:
                        reasons.append("PERMANENT_AI_ERROR")
                    doc.review_reasons = reasons
                    doc.last_error_message = safe_msg
                    self.doc_repo.upsert_document(doc, pages=None, sync_fts=True)
                    logger.warning(
                        "Lỗi vĩnh viễn khi trích xuất AI doc #%d (%s) — không đưa vào PENDING_AI: %s",
                        document_id,
                        doc.file_name,
                        safe_msg,
                    )
                    ai_failed_for_ocr_fallback = True
                except GeminiApiError as exc:
                    safe_msg = scrub_secret_text(str(exc))[:400]
                    if eff_offline_policy == OFFLINE_POLICY_DEFER_AI:
                        from pdf_doc_manager.application.network_watcher import (
                            AiErrorClass,
                            AiPendingQueueManager,
                            _utc_future_iso,
                            next_not_before_seconds,
                        )

                        is_quota = isinstance(
                            exc, (AllSlotsCoolingDown, ProxyQuotaError, GeminiRateLimitError)
                        )
                        err_cls = AiErrorClass.QUOTA if is_quota else AiErrorClass.OFFLINE
                        ready_in = getattr(exc, "earliest_ready_in", None) or getattr(exc, "retry_after", None)
                        not_before = (
                            _utc_future_iso(next_not_before_seconds(err_cls, 0, ready_in))
                            if is_quota
                            else None
                        )
                        logger.warning(
                            "Vision AI %s cho doc #%d (%s): %s -> đưa vào Hàng đợi Chờ AI (PENDING_AI).",
                            err_cls.value,
                            document_id,
                            doc.file_name,
                            safe_msg,
                        )
                        doc.ai_status = AI_STATUS_PENDING
                        doc.review_status = ReviewStatus.NEEDS_REVIEW
                        reasons = list(doc.review_reasons)
                        if "PENDING_AI_OFFLINE" not in reasons:
                            reasons.append("PENDING_AI_OFFLINE")
                        doc.review_reasons = reasons
                        doc.last_error_message = safe_msg
                        self.doc_repo.upsert_document(doc, pages=None, sync_fts=True)
                        AiPendingQueueManager(self.db).enqueue_document(
                            document_id,
                            reason=err_cls.value,
                            reason_class=err_cls.value,
                            not_before_utc=not_before,
                            last_error=safe_msg,
                            defer_auto_rename=True,
                            defer_auto_filing=True,
                        )
                        return (
                            ExtractionResult(
                                overall_confidence=0.0,
                                review_status=ReviewStatus.NEEDS_REVIEW,
                                warning_codes=["PENDING_AI_OFFLINE"],
                            ),
                            None,
                        )
                    ai_failed_for_ocr_fallback = True
                    logger.warning(
                        "Vision AI lỗi/mất mạng cho doc #%d (%s): %s -> fallback tự động sang OCR Offline.",
                        document_id,
                        doc.file_name,
                        safe_msg,
                    )
                except Exception as exc:
                    ai_failed_for_ocr_fallback = True
                    logger.warning(
                        "Vision AI fallback cho doc #%d (%s): %s",
                        document_id,
                        doc.file_name,
                        scrub_secret_text(str(exc))[:300],
                    )

        shared_ocr = ocr_engine or OcrEngineFactory.create(cfg)

        orchestrator = MainDocumentOcrOrchestrator(
            self.db,
            ocr_config=cfg,
            pdf_engine=shared_pdf,
            ocr_engine=shared_ocr,
        )
        effective_fast_skip = (
            bool(allow_non_admin_fast_skip)
            if allow_non_admin_fast_skip is not None
            else (not force_reextract and ocr_mode != OcrMode.FORCE_ALL)
        )
        page1_bgr_sink: dict[int, tuple[int, Any]] = {}
        try:
            _, boundary, run = orchestrator.prepare_main_document_pages(
                doc,
                mode=ocr_mode,
                cancellation_token=cancellation_token,
                progress_callback=progress_callback,
                rendered_bgr_sink=page1_bgr_sink,
                sync_fts=False,
                smart_early_stop=smart_early_stop,
                allow_non_admin_fast_skip=effective_fast_skip,
            )
            if cancellation_token is not None and (
                getattr(cancellation_token, "should_stop", lambda: False)()
                or cancellation_token.is_cancelled()
            ):
                return self._build_cached_result_from_doc(doc), run
            p1_bgr = page1_bgr_sink[1][1] if 1 in page1_bgr_sink else None
            is_tier1_non_admin_native = "TIER1_NON_ADMIN_NATIVE" in extra_review_reasons
            try:
                result = self.extract_document(
                    document_id,
                    precomputed_boundary=boundary,
                    enable_header_ocr=not is_tier1_non_admin_native,
                    ocr_config=cfg,
                    pdf_engine=shared_pdf,
                    ocr_engine=shared_ocr,
                    force_reextract=True,
                    pre_rendered_page1_bgr=p1_bgr,
                    cancellation_token=cancellation_token,
                    allow_non_admin_fast_skip=effective_fast_skip,
                    auto_link_references=auto_link_references,
                    extra_review_reasons=extra_review_reasons or None,
                    _preloaded_context=_preloaded_context,
                )
            except Exception:
                # Ensure OCR'd pages remain FTS-indexed even if metadata extraction fails
                self.doc_repo.sync_fts_document(document_id)
                raise
            if ai_failed_for_ocr_fallback or (run is not None and run.ocr_pages_count > 0):
                self.doc_repo.update_ai_status(document_id, AI_STATUS_OCR_FALLBACK)
            return result, run
        finally:
            page1_bgr_sink.clear()

    def extract_folder(
        self,
        folder_id: int,
        *,
        auto_ocr_main: bool = False,
        ocr_config: OcrConfig | None = None,
        ai_config: AiConfig | None = None,
        ai_client: GeminiVisionClient | None = None,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        ocr_mode: OcrMode | None = None,
        force_reextract: bool = False,
        max_workers: int | None = None,
        cancellation_token: CancellationToken | None = None,
        auto_link_references: bool = False,
    ) -> list[tuple[int, ExtractionResult]]:
        """Run extraction for all READY non-error documents in a watched folder (parallel when configured)."""
        docs = [
            d
            for d in self.doc_repo.list_by_folder(folder_id)
            if d.id is not None
            and d.file_sync_state == FileSyncState.READY
            and d.pdf_type not in (PdfType.ENCRYPTED, PdfType.CORRUPTED)
        ]
        preloaded_ctx = self.load_folder_extraction_context(folder_id)
        cfg = ocr_config or OcrConfig()
        shared_pdf = pdf_engine or create_pdf_engine()
        shared_ocr = ocr_engine or OcrEngineFactory.create(cfg)

        shared_ai_client = ai_client
        ai_is_on = bool(
            (ai_config is not None and ai_config.has_any_active_provider())
            or (shared_ai_client is not None and shared_ai_client.is_configured())
        )
        if ai_is_on and shared_ai_client is None and ai_config is not None:
            shared_ai_client = MultiProviderAiClient(ai_config)

        if max_workers is not None:
            eff_workers = max(1, int(max_workers))
        elif ai_is_on and shared_ai_client is not None and shared_ai_client.is_configured():
            eff_workers = shared_ai_client.recommended_workers()
        elif ai_is_on:
            eff_workers = 1
        else:
            eff_workers = max(1, min(int(getattr(cfg, "max_workers", 3) or 3), 6))

        outcomes: list[tuple[int, ExtractionResult]] = []
        primary_docs = [d for d in docs if not d.is_duplicate_content]
        duplicate_docs = [d for d in docs if d.is_duplicate_content]
        ordered_batches = [primary_docs, duplicate_docs]
        try:
            for batch_idx, batch_docs in enumerate(ordered_batches):
                if not batch_docs:
                    continue
                use_parallel = batch_idx == 0 and auto_ocr_main and eff_workers >= 2 and len(batch_docs) >= 2
                if use_parallel:
                    ordered_results: dict[int, tuple[int, ExtractionResult]] = {}

                    def _worker(doc_item: DocumentRecord) -> tuple[int, ExtractionResult]:
                        assert doc_item.id is not None
                        res, _ = self.extract_document_with_main_doc_ocr(
                            doc_item.id,
                            ocr_config=cfg,
                            ai_config=ai_config,
                            ai_client=shared_ai_client,
                            pdf_engine=shared_pdf,
                            ocr_engine=shared_ocr,
                            ocr_mode=ocr_mode,
                            cancellation_token=cancellation_token,
                            force_reextract=force_reextract,
                            auto_link_references=auto_link_references,
                            _preloaded_context=preloaded_ctx,
                        )
                        return doc_item.id, res

                    pool_mgr = self.pool_manager or get_default_pool_manager()

                    def _indexed_worker(pair: tuple[int, DocumentRecord]) -> tuple[int, ExtractionResult]:
                        _idx, doc_item = pair
                        return _worker(doc_item)

                    def _on_done(pair: tuple[int, DocumentRecord], fut: Any) -> None:
                        orig_idx, _doc_item = pair
                        ordered_results[orig_idx] = fut.result()

                    pool_mgr.run_bounded(
                        enumerate(batch_docs),
                        _indexed_worker,
                        max_concurrency=eff_workers,
                        category=("ai" if ai_is_on else "general"),
                        token=cancellation_token,
                        on_done=_on_done,
                    )
                    outcomes.extend(ordered_results[i] for i in sorted(ordered_results))
                else:
                    for doc in batch_docs:
                        if cancellation_token is not None and (
                            getattr(cancellation_token, "should_stop", lambda: False)()
                            or cancellation_token.is_cancelled()
                        ):
                            break
                        assert doc.id is not None
                        if auto_ocr_main:
                            res, _ = self.extract_document_with_main_doc_ocr(
                                doc.id,
                                ocr_config=cfg,
                                ai_config=ai_config,
                                ai_client=shared_ai_client,
                                pdf_engine=shared_pdf,
                                ocr_engine=shared_ocr,
                                ocr_mode=ocr_mode,
                                cancellation_token=cancellation_token,
                                force_reextract=force_reextract,
                                auto_link_references=auto_link_references,
                                _preloaded_context=preloaded_ctx,
                            )
                            outcomes.append((doc.id, res))
                        else:
                            if not self.doc_repo.get_pages(doc.id):
                                continue
                            outcomes.append(
                                (
                                    doc.id,
                                    self.extract_document(
                                        doc.id,
                                        pdf_engine=shared_pdf,
                                        ocr_engine=shared_ocr,
                                        force_reextract=force_reextract,
                                        cancellation_token=cancellation_token,
                                        auto_link_references=auto_link_references,
                                        _preloaded_context=preloaded_ctx,
                                    ),
                                )
                            )
        finally:
            self.doc_repo.sync_fts_missing_for_folder(folder_id)
        return outcomes

    @staticmethod
    def _apply_result_to_document(
        doc: DocumentRecord,
        result: ExtractionResult,
        locked_set: set[str],
    ) -> None:
        if "doc_number" not in locked_set:
            doc.doc_number = result.doc_number
            doc.doc_number_normalized = result.doc_number_normalized
        if "issue_date" not in locked_set:
            doc.issue_date = result.issue_date
            doc.issue_date_raw = result.issue_date_raw
        if "doc_type" not in locked_set:
            doc.doc_type = result.doc_type
        if "issuer_name" not in locked_set:
            doc.issuer_name = result.issuer_name
        if "signer_name" not in locked_set:
            doc.signer_name = result.signer_name
        if "signer_title" not in locked_set:
            doc.signer_title = result.signer_title
        if "summary" not in locked_set:
            doc.summary = result.summary
        if "recipients_to" not in locked_set:
            doc.recipients_to = result.recipients_to
        if "project" not in locked_set:
            doc.project_id = result.project_id
            doc.project_match_source = result.project_match_source
        if "document_group" not in locked_set:
            doc.document_group = result.document_group
        if result.document_language:
            doc.pdf_metadata["document_language"] = result.document_language
        if "keywords" not in locked_set:
            doc.keywords = ", ".join(result.keywords) if result.keywords else None

        doc.overall_confidence = result.overall_confidence
        doc.field_confidences = {
            fname: tr.confidence_score for fname, tr in result.field_traces.items()
        }
        merged_traces = dict(doc.field_traces)
        for fname, tr in result.field_traces.items():
            if fname not in locked_set:
                merged_traces[fname] = tr
        doc.field_traces = merged_traces

        # Preserve existing HUMAN_VERIFIED status if already verified; otherwise use pipeline status
        if doc.review_status != ReviewStatus.HUMAN_VERIFIED:
            doc.review_status = result.review_status
        doc.review_reasons = list(result.warning_codes)
