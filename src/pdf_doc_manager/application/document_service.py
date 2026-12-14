"""Application service for querying documents, reading details, and read-only PDF access."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.application.file_renamer import (
    _is_file_safe,
    _stat_safe,
    _unique_destination,
    build_standardized_filename,
    fit_filename_to_path_limit,
    is_design_or_survey_dossier_doc,
    is_standardized_filename,
    rename_or_move_document,
    resolve_live_source_path,
)
from pdf_doc_manager.application.rename_history_service import (
    new_rename_batch_id,
    tag_reason_with_batch,
)
from pdf_doc_manager.config import AutoRenameConfig
from pdf_doc_manager.domain.enums import AuditActionType, FileSyncState, ReviewStatus
from pdf_doc_manager.domain.interfaces import IPdfEngine
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    DocumentRecord,
    ExtractionResult,
    PageContent,
    Project,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import is_file_locked_for_rename


@dataclass(slots=True)
class DocumentFilter:
    """Multi-criteria filter parameters for Document Catalog and Review Queue."""

    project_id: int | None = None
    doc_type: str | None = None
    issuer_name: str | None = None
    signer_name: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    document_group: str | None = None
    review_status: str | None = None
    review_statuses: list[str] = field(default_factory=list)
    pdf_type: str | None = None
    ocr_state: str | None = None
    folder_id: int | None = None
    folder_ids: list[int] = field(default_factory=list)
    file_sync_state: str | None = None
    quick_search: str | None = None
    quick_search_scope: str = "ALL"  # "ALL" | "DOC_NUMBER" | "CONTENT"
    has_warnings_only: bool = False
    warning_code: str | None = None
    hide_duplicates: bool = False
    urgency_level: str | None = None
    direction: str | None = None
    reply_status: str | None = None
    ai_status: str | None = None
    rename_status: str | None = None  # "RENAMED" | "UNRENAMED" | None

    def to_repo_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "doc_type": self.doc_type,
            "issuer_name": self.issuer_name,
            "signer_name": self.signer_name,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "document_group": self.document_group,
            "review_status": self.review_status,
            "review_statuses": self.review_statuses,
            "pdf_type": self.pdf_type,
            "ocr_state": self.ocr_state,
            "folder_id": self.folder_id,
            "folder_ids": list(self.folder_ids),
            "file_sync_state": self.file_sync_state,
            "quick_search": self.quick_search,
            "quick_search_scope": self.quick_search_scope,
            "has_warnings_only": self.has_warnings_only,
            "warning_code": self.warning_code,
            "hide_duplicates": self.hide_duplicates,
            "urgency_level": self.urgency_level,
            "direction": self.direction,
            "reply_status": self.reply_status,
            "ai_status": self.ai_status,
            "rename_status": self.rename_status,
        }


@dataclass(slots=True)
class DocumentDetailBundle:
    """Aggregated read-only bundle for Document Detail and Review screens."""

    document: DocumentRecord
    pages: list[PageContent]
    audit_logs: list[AuditLogEntry]
    project_name: str | None = None
    folder_name: str | None = None


@dataclass(slots=True)
class RenamePreviewItem:
    """Single row previewing `Tên cũ -> Tên mới` before standardized file rename."""

    doc_id: int
    old_path: Path
    old_name: str
    new_name: str
    status: str  # "READY" | "SKIPPED_STANDARD" | "ONLINE_ONLY" | "MISSING_FILE"
    reason: str = ""

    @property
    def will_rename(self) -> bool:
        return self.status == "READY" and self.new_name != self.old_name


class DocumentService:
    """Coordinates document catalog queries, details, and safe read-only PDF operations."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        pdf_engine: IPdfEngine | None = None,
    ) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.project_repo = ProjectRepository(db)
        self.folder_repo = FolderRepository(db)
        self.audit_repo = AuditRepository(db)
        self._pdf_engine: IPdfEngine | None = pdf_engine

    @property
    def pdf_engine(self) -> IPdfEngine:
        if self._pdf_engine is None:
            self._pdf_engine = create_pdf_engine()
        return self._pdf_engine

    @pdf_engine.setter
    def pdf_engine(self, value: IPdfEngine) -> None:
        self._pdf_engine = value

    def list_documents(
        self,
        doc_filter: DocumentFilter | None = None,
        *,
        page: int = 1,
        page_size: int = 100,
        sort_by: str = "issue_date",
        sort_desc: bool = True,
    ) -> tuple[list[DocumentRecord], int, dict[int, str]]:
        """Query documents and return (records, total_count, project_names_by_id)."""
        records, total = self.doc_repo.query_documents(
            doc_filter.to_repo_dict() if doc_filter else None,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_desc=sort_desc,
        )
        proj_map = {
            p.id: p.name for p in self.project_repo.list_projects() if p.id is not None
        }
        return records, total, proj_map

    def list_renamed_document_ids(self, doc_ids: list[int] | None = None) -> set[int]:
        """Return document IDs whose current filename was actively renamed by the app."""
        return self.doc_repo.list_renamed_document_ids(doc_ids)

    def get_filter_options(self) -> dict[str, Any]:
        """Return distinct metadata values, projects, and watched folders for filter UI."""
        distinct = self.doc_repo.list_distinct_filter_values()
        projects: list[Project] = self.project_repo.list_projects()
        folders = self.folder_repo.list_all()
        return {
            **distinct,
            "projects": projects,
            "folders": folders,
        }

    def get_document_detail(self, document_id: int) -> DocumentDetailBundle | None:
        """Load full DocumentRecord, traces, pages, audit log, and project/folder labels."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            return None
        pages = self.doc_repo.get_pages(document_id)
        audits = self.audit_repo.list_for_document(document_id)
        project_name: str | None = None
        if doc.project_id is not None:
            proj = self.project_repo.get_by_id(doc.project_id)
            project_name = proj.name if proj else None
        folder = self.folder_repo.get_by_id(doc.folder_id)
        folder_name = (folder.display_name or folder.path) if folder else None
        return DocumentDetailBundle(
            document=doc,
            pages=pages,
            audit_logs=audits,
            project_name=project_name,
            folder_name=folder_name,
        )

    def render_pdf_page(
        self,
        document_id: int,
        page_number: int,
        *,
        dpi: int = 150,
    ) -> tuple[bytes | None, str | None]:
        """Render a single page to PNG bytes strictly read-only, refusing ONLINE_ONLY files."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            return None, "Không tìm thấy hồ sơ văn bản."
        if doc.file_sync_state == FileSyncState.ONLINE_ONLY:
            return None, (
                "Tệp đang ở trạng thái Chỉ có trên Cloud (ONLINE_ONLY) của Google Drive. "
                "Ứng dụng không tự tải về; vui lòng mở file trên Google Drive khi cần xem."
            )
        file_path = Path(doc.file_path)
        if not file_path.exists():
            return None, f"Không tìm thấy tệp PDF trên ổ đĩa: {file_path}"
        try:
            png_bytes = self.pdf_engine.render_page_image(
                file_path, page_number=page_number, dpi=dpi
            )
            return png_bytes, None
        except Exception as exc:
            return None, f"Không thể hiển thị trang {page_number}: {exc}"

    def open_pdf_external(self, file_path: str | Path) -> tuple[bool, str]:
        """Open a local PDF file with the default Windows viewer (read-only OS launch)."""
        p = Path(file_path)
        if not p.exists():
            return False, f"Tệp không tồn tại trên máy: {p}"
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(p))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(p)])
            return True, str(p)
        except Exception as exc:
            return False, f"Không thể mở tệp PDF: {exc}"

    def delete_documents(
        self,
        document_ids: list[int],
        *,
        cancel_jobs_cb: Callable[[set[int]], None] | None = None,
    ) -> int:
        """Remove documents from SQLite & FTS5 only (source PDFs on disk remain untouched)."""
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        if not unique_ids:
            return 0
        if cancel_jobs_cb is not None:
            cancel_jobs_cb(set(unique_ids))
        return self.doc_repo.delete_documents(unique_ids)

    def delete_document(
        self,
        document_id: int,
        *,
        cancel_jobs_cb: Callable[[set[int]], None] | None = None,
    ) -> bool:
        """Remove one document from SQLite & FTS5 only (source PDF on disk remains untouched)."""
        return self.delete_documents([document_id], cancel_jobs_cb=cancel_jobs_cb) > 0

    def open_containing_folder(self, file_path: str | Path) -> tuple[bool, str]:
        """Open Windows Explorer selecting the PDF file without modifying it."""
        p = Path(file_path)
        target_dir = p.parent if p.parent.exists() else p
        if not target_dir.exists():
            return False, f"Thư mục không tồn tại: {target_dir}"
        try:
            if os.name == "nt":
                if p.exists():
                    subprocess.Popen(["explorer", "/select,", str(p)])
                else:
                    os.startfile(str(target_dir))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target_dir)])
            return True, str(target_dir)
        except Exception as exc:
            return False, f"Không thể mở thư mục: {exc}"

    def preview_standardized_renames(
        self,
        document_ids: list[int],
        rename_config: AutoRenameConfig | None = None,
        *,
        lock_checker: Callable[[Path | str], bool] | None = None,
    ) -> list[RenamePreviewItem]:
        """Preview `Tên cũ -> Tên mới` for selected documents without touching disk."""
        cfg = rename_config or AutoRenameConfig()
        check_locked = lock_checker or is_file_locked_for_rename
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        previews: list[RenamePreviewItem] = []

        for doc_id in unique_ids:
            doc = self.doc_repo.get_by_id(doc_id)
            if doc is None:
                continue
            src = Path(doc.file_path)
            if doc.file_sync_state == FileSyncState.ONLINE_ONLY:
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=doc.file_name,
                        new_name=doc.file_name,
                        status="ONLINE_ONLY",
                        reason="Chỉ có trên Cloud (ONLINE_ONLY) — bỏ qua",
                    )
                )
                continue
            if not _is_file_safe(src):
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=doc.file_name,
                        new_name=doc.file_name,
                        status="MISSING_FILE",
                        reason="Không tìm thấy tệp trên ổ đĩa",
                    )
                )
                continue
            if is_standardized_filename(src.name):
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=src.name,
                        new_name=src.name,
                        status="SKIPPED_STANDARD",
                        reason="Đã khớp chuẩn đặt tên (bỏ qua chống trùng lặp)",
                    )
                )
                continue
            if doc.file_sync_state == FileSyncState.LOCKED or check_locked(src):
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=src.name,
                        new_name=src.name,
                        status="LOCKED",
                        reason="Tệp đang bị khóa bởi tiến trình khác — bỏ qua an toàn",
                    )
                )
                continue

            desired = build_standardized_filename(
                src.name,
                issue_date=doc.issue_date,
                doc_type=doc.doc_type,
                doc_number=doc.doc_number,
                issuer_name=doc.issuer_name,
                summary=doc.summary,
                document_language=(doc.pdf_metadata or {}).get("document_language"),
                source_path=src,
                rename_config=cfg,
            )
            dest_cand = _unique_destination(
                src.parent, fit_filename_to_path_limit(src.parent, desired), src
            )
            if os.path.normcase(dest_cand.name) == os.path.normcase(src.name):
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=src.name,
                        new_name=src.name,
                        status="SKIPPED_STANDARD",
                        reason="Tên tệp đã khớp chuẩn",
                    )
                )
            else:
                previews.append(
                    RenamePreviewItem(
                        doc_id=doc_id,
                        old_path=src,
                        old_name=src.name,
                        new_name=dest_cand.name,
                        status="READY",
                        reason="Sẵn sàng đổi tên chuẩn",
                    )
                )
        return previews

    def build_rename_recommendations(
        self,
        document_ids: list[int],
        rename_config: AutoRenameConfig | None = None,
        *,
        lock_checker: Callable[[Path | str], bool] | None = None,
    ) -> list[RenamePreviewItem]:
        """Return actionable rename recommendations for newly detected non-standard documents.

        Only includes documents that:
        - are READY, non-locked, and administrative (not `SKIPPED_NON_TEXT`),
        - do not yet match `[YYYY-MM-DD]_[LoaiVB]_[SoVB]_...`,
        - have a valid `issue_date` plus at least `doc_number` or `summary` extracted.
        """
        cfg = rename_config or AutoRenameConfig()
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        eligible_ids: list[int] = []
        for doc_id in unique_ids:
            doc = self.doc_repo.get_by_id(doc_id)
            if doc is None or doc.review_status == ReviewStatus.SKIPPED_NON_TEXT:
                continue
            if doc.file_sync_state != FileSyncState.READY:
                continue
            iso = (doc.issue_date or "").strip()
            has_valid_date = len(iso) >= 10 and not iso.startswith("0000")
            has_num_or_sum = bool((doc.doc_number or "").strip()) or bool(
                (doc.summary or "").strip()
            )
            is_design = is_design_or_survey_dossier_doc(doc.doc_type, doc.summary, doc.file_name)
            if not (
                (has_valid_date and has_num_or_sum)
                or (is_design and bool((doc.summary or "").strip()))
            ):
                continue
            eligible_ids.append(doc_id)

        if not eligible_ids:
            return []
        previews = self.preview_standardized_renames(
            eligible_ids,
            cfg,
            lock_checker=lock_checker,
        )
        return [item for item in previews if item.will_rename]

    def rename_document_to(
        self,
        document_id: int,
        new_filename: str,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
        reason: str = "Đổi tên theo đề xuất khi có văn bản mới",
    ) -> tuple[bool, str, Path | None]:
        """Rename ONE document in place to `new_filename` (user-confirmed), updating DB + FTS + audit.

        Returns `(ok, message, new_path)`. Never overwrites; respects the Windows path limit.
        """
        from pdf_doc_manager.application.file_renamer import (
            FileOperationPlanItem,
            execute_file_operation,
        )
        from pdf_doc_manager.constants import SAVE_MODE_IN_PLACE

        doc = self.doc_repo.get_by_id(int(document_id))
        if doc is None:
            return False, "Không tìm thấy văn bản trong CSDL.", None
        if doc.file_sync_state in (FileSyncState.ONLINE_ONLY, FileSyncState.LOCKED):
            return False, "Tệp đang ở trạng thái Cloud/Khóa — chưa thể đổi tên.", None
        src = resolve_live_source_path(
            Path(doc.file_path),
            expected_sha256=doc.sha256,
            expected_size=doc.file_size,
        )
        if src is None:
            return False, f"Không tìm thấy tệp trên ổ đĩa: {doc.file_path}", None
        if is_file_locked_for_rename(src):
            return False, "Tệp đang được mở bởi chương trình khác — hãy đóng tệp rồi thử lại.", None
        if suppress_cb is not None:
            suppress_cb(src)
        outcome = execute_file_operation(
            FileOperationPlanItem(doc_id=int(document_id), source_path=src, target_filename=new_filename),
            save_mode=SAVE_MODE_IN_PLACE,
        )
        if outcome.action == "SKIPPED":
            return False, outcome.message or "Tên tệp không đổi.", src
        if outcome.action != "RENAMED" or outcome.dest_path is None:
            return False, outcome.message or "Không đổi tên được tệp.", None
        dest = outcome.dest_path
        if suppress_cb is not None:
            suppress_cb(dest)
        st = _stat_safe(dest)
        try:
            rel_path = dest.relative_to(Path(doc.folder_path)).as_posix()
        except ValueError:
            rel_path = dest.name
        self.doc_repo.mark_moved(
            int(document_id),
            new_folder_id=doc.folder_id,
            new_file_path=str(dest),
            new_folder_path=doc.folder_path,
            new_relative_path=rel_path,
            new_file_name=dest.name,
            file_size=int(st.st_size),
            mtime_ns=int(st.st_mtime_ns),
        )
        self.doc_repo.sync_fts_document(int(document_id))
        self.audit_repo.record(
            AuditLogEntry(
                document_id=int(document_id),
                field_name="file_name",
                action_type=AuditActionType.EDIT,
                old_value=src.name,
                new_value=dest.name,
                changed_by="USER",
                reason=tag_reason_with_batch(reason, new_rename_batch_id()),
            )
        )
        return True, f"{src.name} → {dest.name}", dest

    def apply_standardized_renames(
        self,
        document_ids: list[int],
        rename_config: AutoRenameConfig | None = None,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
        lock_checker: Callable[[Path | str], bool] | None = None,
        reason: str = "Đổi tên file chuẩn",
    ) -> tuple[int, int, list[str]]:
        """Execute standardized renames on disk and update SQLite + FTS5 + AuditLog cleanly.

        Returns `(renamed_count, skipped_count, error_messages)`.
        Already-standardized or locked files are strictly skipped and never get `_1`, `_2` suffixes.
        """
        cfg = rename_config or AutoRenameConfig()
        check_locked = lock_checker or is_file_locked_for_rename
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        renamed = 0
        skipped = 0
        errors: list[str] = []
        batch_reason = tag_reason_with_batch(reason, new_rename_batch_id())

        for doc_id in unique_ids:
            doc = self.doc_repo.get_by_id(doc_id)
            if doc is None:
                skipped += 1
                continue
            if doc.file_sync_state in (FileSyncState.ONLINE_ONLY, FileSyncState.LOCKED):
                skipped += 1
                continue
            src = Path(doc.file_path)
            if not _is_file_safe(src):
                skipped += 1
                continue
            if is_standardized_filename(src.name) or check_locked(src):
                skipped += 1
                continue

            ext_res = ExtractionResult(
                doc_number=doc.doc_number,
                doc_number_normalized=doc.doc_number_normalized,
                issue_date=doc.issue_date,
                doc_type=doc.doc_type,
                issuer_name=doc.issuer_name,
                summary=doc.summary,
            )
            try:
                if suppress_cb is not None:
                    suppress_cb(src)
                final_path = rename_or_move_document(
                    src,
                    ext_res,
                    rename_config=cfg,
                    target_dir=src.parent,
                    force_rename=True,
                )
                if suppress_cb is not None:
                    suppress_cb(final_path)
                if os.path.normcase(str(final_path)) == os.path.normcase(str(src)):
                    skipped += 1
                    continue

                st = _stat_safe(final_path)
                folder_root = Path(doc.folder_path)
                try:
                    rel_path = final_path.relative_to(folder_root).as_posix()
                except ValueError:
                    rel_path = final_path.name

                self.doc_repo.mark_moved(
                    doc_id,
                    new_folder_id=doc.folder_id,
                    new_file_path=str(final_path),
                    new_folder_path=doc.folder_path,
                    new_relative_path=rel_path,
                    new_file_name=final_path.name,
                    file_size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                )
                self.doc_repo.sync_fts_document(doc_id)
                self.audit_repo.record(
                    AuditLogEntry(
                        document_id=doc_id,
                        field_name="file_name",
                        action_type=AuditActionType.EDIT,
                        old_value=src.name,
                        new_value=final_path.name,
                        changed_by="USER",
                        reason=batch_reason,
                    )
                )
                renamed += 1
            except PermissionError:
                skipped += 1
            except OSError as exc:
                if getattr(exc, "winerror", None) in (5, 32, 33):
                    skipped += 1
                else:
                    errors.append(f"{src.name}: {exc}")
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")

        return renamed, skipped, errors
