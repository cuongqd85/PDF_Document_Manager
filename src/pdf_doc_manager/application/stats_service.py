"""Application service aggregating real SQLite statistics for Dashboard & Statistics screens."""

from __future__ import annotations

from dataclasses import dataclass, field

from pdf_doc_manager.application.folder_service import (
    ConsolidatedProjectSummary,
    FolderService,
)
from pdf_doc_manager.domain.enums import PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, ScanJobRecord
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
)


@dataclass(slots=True)
class DashboardStats:
    """Real database metrics without any placeholder/mock data."""

    total_docs: int = 0
    extracted_docs: int = 0
    needs_review_count: int = 0
    review_required_count: int = 0
    verified_count: int = 0
    error_count: int = 0
    unprocessed_count: int = 0
    ocr_done_docs: int = 0
    pdf_text_docs: int = 0
    pdf_scanned_docs: int = 0
    pdf_hybrid_docs: int = 0
    duplicate_docs: int = 0
    total_projects: int = 0
    total_folders: int = 0
    by_review_status: dict[str, int] = field(default_factory=dict)
    by_pdf_type: dict[str, int] = field(default_factory=dict)
    by_sync_state: dict[str, int] = field(default_factory=dict)
    by_doc_type: list[tuple[str, int]] = field(default_factory=list)
    by_project: list[tuple[str, int]] = field(default_factory=list)
    by_issuer: list[tuple[str, int]] = field(default_factory=list)
    by_document_group: list[tuple[str, int]] = field(default_factory=list)
    by_year: list[tuple[str, int]] = field(default_factory=list)
    by_month: list[tuple[str, int]] = field(default_factory=list)
    recent_documents: list[DocumentRecord] = field(default_factory=list)
    recent_jobs: list[ScanJobRecord] = field(default_factory=list)
    consolidated_projects: list[ConsolidatedProjectSummary] = field(default_factory=list)


class StatsService:
    """Computes live Dashboard and Statistics breakdowns from SQLite."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.folder_repo = FolderRepository(db)
        self.job_repo = JobRepository(db)
        self.folder_service = FolderService(db)

    def get_dashboard_stats(
        self,
        folder_id: int | None = None,
        *,
        folder_ids: list[int] | tuple[int, ...] | None = None,
    ) -> DashboardStats:
        clean_fids: list[int] | None = None
        if folder_ids:
            clean_fids = [int(fid) for fid in dict.fromkeys(folder_ids) if fid is not None]
        elif folder_id is not None:
            clean_fids = [int(folder_id)]

        raw = self.doc_repo.get_statistics(folder_id=folder_id, folder_ids=clean_fids)
        by_review = raw["by_review_status"]
        by_pdf = raw["by_pdf_type"]
        folders = self.folder_repo.list_all()
        recent_jobs = self.job_repo.list_jobs(folder_id=folder_id, folder_ids=clean_fids, limit=15)
        all_consolidated = self.folder_service.list_consolidated_projects()
        if clean_fids:
            fid_set = set(clean_fids)
            consolidated = [
                p for p in all_consolidated if any(fid in fid_set for fid in p.folder_ids)
            ]
        else:
            consolidated = all_consolidated

        total_docs = raw["total_docs"]
        extracted_docs = raw["extracted_docs"]
        needs_rev = by_review.get(ReviewStatus.NEEDS_REVIEW.value, 0)
        rev_req = by_review.get(ReviewStatus.REVIEW_REQUIRED.value, 0)
        verified = (
            by_review.get(ReviewStatus.AUTO_VERIFIED.value, 0)
            + by_review.get(ReviewStatus.HUMAN_VERIFIED.value, 0)
        )
        err_cnt = (
            by_review.get(ReviewStatus.ERROR.value, 0)
            + by_pdf.get(PdfType.CORRUPTED.value, 0)
            + by_pdf.get(PdfType.ENCRYPTED.value, 0)
        )

        return DashboardStats(
            total_docs=total_docs,
            extracted_docs=extracted_docs,
            needs_review_count=needs_rev + rev_req,
            review_required_count=rev_req,
            verified_count=verified,
            error_count=err_cnt,
            unprocessed_count=max(0, total_docs - extracted_docs),
            ocr_done_docs=raw["ocr_done_docs"],
            pdf_text_docs=by_pdf.get(PdfType.TEXT.value, 0),
            pdf_scanned_docs=by_pdf.get(PdfType.SCANNED.value, 0),
            pdf_hybrid_docs=by_pdf.get(PdfType.HYBRID.value, 0),
            duplicate_docs=raw["duplicate_docs"],
            total_projects=raw["total_projects"],
            total_folders=len(clean_fids) if clean_fids is not None else len(folders),
            by_review_status=by_review,
            by_pdf_type=by_pdf,
            by_sync_state=raw["by_sync_state"],
            by_doc_type=raw["by_doc_type"],
            by_project=raw["by_project"],
            by_issuer=raw["by_issuer"],
            by_document_group=raw["by_document_group"],
            by_year=raw["by_year"],
            by_month=raw["by_month"],
            recent_documents=raw["recent_documents"],
            recent_jobs=recent_jobs,
            consolidated_projects=consolidated,
        )
