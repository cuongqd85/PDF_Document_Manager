"""Application service for Review Queue operations, Field Locking, and audit-safe edits."""

from __future__ import annotations

from pdf_doc_manager.application.document_service import DocumentFilter
from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    ProjectRepository,
)


class ReviewService:
    """Handles human-in-the-loop review queue, manual edits, Field Locking, and restoration."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.project_repo = ProjectRepository(db)

    def list_review_queue(
        self,
        *,
        status_filter: str | None = None,
        warning_code: str | None = None,
        folder_id: int | None = None,
        folder_ids: list[int] | tuple[int, ...] | None = None,
        page: int = 1,
        page_size: int = 100,
        sort_by: str = "first_seen_at",
        sort_desc: bool = True,
    ) -> tuple[list[DocumentRecord], int, dict[int, str]]:
        """List documents requiring review (REVIEW_REQUIRED, NEEDS_REVIEW, ERROR), newest discovered first."""
        statuses = (
            [status_filter]
            if status_filter
            else [
                ReviewStatus.REVIEW_REQUIRED.value,
                ReviewStatus.NEEDS_REVIEW.value,
                ReviewStatus.ERROR.value,
            ]
        )
        clean_fids = [int(fid) for fid in (folder_ids or []) if fid is not None]
        flt = DocumentFilter(
            review_statuses=statuses,
            warning_code=warning_code,
            folder_id=folder_id if not clean_fids else None,
            folder_ids=clean_fids,
        )
        records, total = self.doc_repo.query_documents(
            flt.to_repo_dict(),
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_desc=sort_desc,
        )
        proj_map = {
            p.id: p.name for p in self.project_repo.list_projects() if p.id is not None
        }
        return records, total, proj_map

    def edit_field(
        self,
        document_id: int,
        field_name: str,
        new_value: str | None,
        *,
        lock: bool = True,
        reason: str | None = None,
    ) -> None:
        """Edit a metadata field via DocumentRepository while optionally locking it."""
        self.doc_repo.edit_field(
            document_id,
            field_name,
            new_value,
            lock=lock,
            changed_by="USER",
            reason=reason or "Người dùng chỉnh sửa từ giao diện kiểm duyệt",
        )

    def edit_project(
        self,
        document_id: int,
        project_id: int | None,
        *,
        lock: bool = True,
        reason: str | None = None,
    ) -> None:
        """Assign or clear document project manually."""
        self.doc_repo.update_project(
            document_id,
            project_id,
            lock=lock,
            changed_by="USER",
            reason=reason,
        )

    def lock_field(self, document_id: int, field_name: str) -> None:
        self.doc_repo.lock_field(document_id, field_name)

    def unlock_field(self, document_id: int, field_name: str) -> None:
        self.doc_repo.unlock_field(document_id, field_name)

    def restore_original(
        self,
        document_id: int,
        field_name: str,
        *,
        unlock: bool = False,
    ) -> None:
        self.doc_repo.restore_field_original(document_id, field_name, unlock=unlock)

    def mark_verified(
        self,
        document_id: int,
        *,
        lock_fields: list[str] | None = None,
        note: str | None = None,
    ) -> None:
        """Lock specified fields (if provided) and mark the document HUMAN_VERIFIED."""
        if lock_fields:
            for fname in lock_fields:
                try:
                    self.doc_repo.lock_field(document_id, fname)
                except ValueError:
                    continue
        self.doc_repo.update_review_status(
            document_id,
            ReviewStatus.HUMAN_VERIFIED,
            note=note or "Người dùng đã kiểm tra và xác nhận đạt",
            changed_by="USER",
        )

    def mark_verified_batch(
        self,
        document_ids: list[int] | tuple[int, ...],
        *,
        lock_fields: list[str] | tuple[str, ...] | None = None,
        note: str | None = None,
    ) -> int:
        """Atomically lock fields and mark all `document_ids` as HUMAN_VERIFIED in one transaction."""
        return self.doc_repo.mark_verified_batch(
            document_ids,
            lock_fields=lock_fields,
            note=note or "Người dùng đã kiểm tra và duyệt đạt hàng loạt",
            changed_by="USER",
        )

    def mark_needs_review(
        self,
        document_id: int,
        *,
        note: str | None = None,
    ) -> None:
        self.doc_repo.update_review_status(
            document_id,
            ReviewStatus.NEEDS_REVIEW,
            note=note or "Đánh dấu cần rà soát tiếp",
            changed_by="USER",
        )
