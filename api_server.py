"""Local FastAPI server wrapping PDF Document Manager Python core services.

Runs strictly on 127.0.0.1 with localhost-only CORS, strict path-traversal guards,
and zero exposure of secrets or API keys. Desktop UI (src/pdf_doc_manager/ui & app.py)
remains untouched as fallback.
"""

from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

# Ensure `src/` is importable when launched from the repository root.
_REPO_ROOT = Path(__file__).resolve().parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from pdf_doc_manager.application.document_service import (
    DocumentDetailBundle,
    DocumentFilter,
    DocumentService,
)
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.search_service import SearchService
from pdf_doc_manager.application.stats_service import StatsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import APP_NAME, APP_VERSION
from pdf_doc_manager.domain.enums import FileSyncState, OcrMode
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    DocumentRecord,
    FieldTrace,
    PageContent,
    Project,
    ScanJobRecord,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager

_ALLOWED_EDIT_FIELDS: frozenset[str] = frozenset(
    {
        "doc_number",
        "issue_date",
        "doc_type",
        "issuer_name",
        "signer_name",
        "signer_title",
        "summary",
        "recipients_to",
        "document_group",
        "keywords",
    }
)

_ALLOWED_DOC_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".docx"})
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_subpath(child: Path, parent: Path) -> bool:
    """Case-insensitive path containment check on Windows to block traversal."""
    try:
        c_norm = os.path.normcase(os.path.abspath(str(child)))
        p_norm = os.path.normcase(os.path.abspath(str(parent)))
        return os.path.commonpath([c_norm, p_norm]) == p_norm
    except ValueError:
        return False


def _validate_folder_input(raw_path: str) -> Path:
    """Validate a user-supplied folder path against traversal or invalid characters."""
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise HTTPException(status_code=400, detail="Đường dẫn thư mục không hợp lệ.")
    raw_obj = Path(cleaned)
    if ".." in raw_obj.parts:
        raise HTTPException(
            status_code=400,
            detail="Không chấp nhận đường dẫn chứa ký tự chuyển cấp (..).",
        )
    try:
        resolved = raw_obj.expanduser().resolve(strict=True)
    except OSError as exc:
        raise HTTPException(
            status_code=404,
            detail=f"Không tìm thấy thư mục: {exc}",
        ) from exc
    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail="Đường dẫn không phải là thư mục.")
    return resolved


def _resolve_safe_document_path(
    doc: DocumentRecord,
    *,
    allowed_exts: frozenset[str] = _ALLOWED_DOC_EXTENSIONS,
) -> Path:
    """Verify indexed document file path stays strictly inside its watched folder root."""
    if doc.file_sync_state == FileSyncState.ONLINE_ONLY:
        raise HTTPException(
            status_code=409,
            detail=(
                "Tệp đang ở trạng thái Chỉ có trên Cloud (ONLINE_ONLY) của Google Drive. "
                "Vui lòng mở hoặc đồng bộ tệp trước khi xem."
            ),
        )
    rel_parts = Path(doc.relative_path or "").parts
    if ".." in rel_parts or "\x00" in (doc.file_path or ""):
        raise HTTPException(status_code=403, detail="Đường dẫn tệp không hợp lệ.")

    try:
        folder_root = Path(doc.folder_path).resolve(strict=False)
        file_path = Path(doc.file_path).resolve(strict=False)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Đường dẫn tệp lỗi: {exc}") from exc

    if not _is_subpath(file_path, folder_root):
        raise HTTPException(
            status_code=403,
            detail="Truy cập bị từ chối: tệp nằm ngoài thư mục được phép.",
        )
    if file_path.suffix.lower() not in allowed_exts:
        raise HTTPException(
            status_code=403,
            detail=f"Định dạng tệp không được hỗ trợ: {file_path.suffix}",
        )
    if not file_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Không tìm thấy tệp PDF trên ổ đĩa cục bộ.",
        )
    return file_path


def _safe_export_path(base_dir: Path, requested_name: str | None) -> Path:
    """Resolve an Excel export path strictly inside `<base_dir>/exports`."""
    export_dir = (base_dir / "exports").resolve()
    export_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_name = Path((requested_name or "").strip()).name or f"Danh_muc_tai_lieu_{ts}.xlsx"
    stem = Path(raw_name).stem or f"Danh_muc_tai_lieu_{ts}"
    safe_stem = _SAFE_FILENAME_RE.sub("_", stem).strip("._-") or f"Danh_muc_{ts}"
    target = (export_dir / f"{safe_stem[:100]}.xlsx").resolve()
    if not _is_subpath(target, export_dir):
        raise HTTPException(status_code=403, detail="Đường dẫn xuất tệp không hợp lệ.")
    return target


def _serialize_trace(trace: FieldTrace) -> dict[str, Any]:
    return {
        "field_name": trace.field_name,
        "raw_extracted_value": trace.raw_extracted_value,
        "current_value": trace.current_value,
        "user_edited_value": trace.user_edited_value,
        "normalized_value": trace.normalized_value,
        "source_page": trace.source_page,
        "confidence_score": round(float(trace.confidence_score or 0.0), 4),
        "extraction_method": trace.extraction_method.value,
        "text_source": trace.text_source.value,
        "review_status": trace.review_status.value,
        "is_locked": bool(trace.is_locked),
        "locked_at": trace.locked_at,
        "updated_at": trace.updated_at,
    }


def _serialize_document(
    doc: DocumentRecord,
    project_map: dict[int, str] | None = None,
    *,
    include_traces: bool = False,
) -> dict[str, Any]:
    proj_name = (
        project_map.get(doc.project_id)
        if (project_map is not None and doc.project_id is not None)
        else None
    )
    payload: dict[str, Any] = {
        "id": doc.id,
        "folder_id": doc.folder_id,
        "relative_path": doc.relative_path,
        "file_name": doc.file_name,
        "file_size": doc.file_size,
        "file_sync_state": doc.file_sync_state.value,
        "is_duplicate_content": bool(doc.is_duplicate_content),
        "duplicate_of_doc_id": doc.duplicate_of_doc_id,
        "page_count": doc.page_count,
        "pdf_type": doc.pdf_type.value,
        "text_quality_status": doc.text_quality_status.value,
        "needs_ocr": bool(doc.needs_ocr),
        "char_count": doc.char_count,
        "word_count": doc.word_count,
        "ocr_engine": doc.ocr_engine,
        "ocr_pages_count": doc.ocr_pages_count,
        "doc_number": doc.doc_number,
        "issue_date": doc.issue_date,
        "issue_date_raw": doc.issue_date_raw,
        "doc_type": doc.doc_type,
        "issuer_name": doc.issuer_name,
        "signer_name": doc.signer_name,
        "signer_title": doc.signer_title,
        "summary": doc.summary,
        "recipients_to": doc.recipients_to,
        "project_id": doc.project_id,
        "project_name": proj_name,
        "document_group": doc.document_group,
        "keywords": doc.keywords,
        "executive_summary": doc.executive_summary,
        "key_requests_or_decisions": doc.key_requests_or_decisions,
        "deadlines_or_assignees": doc.deadlines_or_assignees,
        "urgency_level": doc.urgency_level,
        "direction": doc.direction,
        "reply_status": doc.reply_status,
        "response_deadline": doc.response_deadline,
        "ai_status": doc.ai_status,
        "overall_confidence": round(float(doc.overall_confidence or 0.0), 4),
        "field_confidences": dict(doc.field_confidences or {}),
        "review_status": doc.review_status.value,
        "review_reasons": list(doc.review_reasons or []),
        "locked_fields": list(doc.locked_fields or []),
        "notes": doc.notes,
        "last_error_message": doc.last_error_message,
        "first_seen_at": doc.first_seen_at,
        "last_scanned_at": doc.last_scanned_at,
        "updated_at": doc.updated_at,
    }
    if include_traces:
        payload["field_traces"] = {
            k: _serialize_trace(v) for k, v in (doc.field_traces or {}).items()
        }
    return payload


def _serialize_page(page: PageContent) -> dict[str, Any]:
    return {
        "page_number": page.page_number,
        "raw_text": page.raw_text,
        "normalized_text": page.normalized_text,
        "text_source": page.text_source.value,
        "ocr_confidence": page.ocr_confidence,
        "page_width": page.page_width,
        "page_height": page.page_height,
    }


def _serialize_audit(entry: AuditLogEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "document_id": entry.document_id,
        "field_name": entry.field_name,
        "action_type": entry.action_type.value,
        "old_value": entry.old_value,
        "new_value": entry.new_value,
        "changed_by": entry.changed_by,
        "reason": entry.reason,
        "created_at": entry.created_at,
    }


def _serialize_folder(fld: WatchedFolder) -> dict[str, Any]:
    return {
        "id": fld.id,
        "path": fld.path,
        "display_name": fld.display_name,
        "project_name": fld.effective_project_name,
        "project_code": fld.project_code,
        "effective_label": fld.effective_project_label,
        "default_project_id": fld.default_project_id,
        "is_active": bool(fld.is_active),
        "watch_realtime": bool(fld.watch_realtime),
        "is_google_drive": bool(fld.is_google_drive),
        "google_drive_mode": fld.google_drive_mode,
        "last_scanned_at": fld.last_scanned_at,
    }


def _serialize_job(job: ScanJobRecord) -> dict[str, Any]:
    return {
        "id": job.id,
        "folder_id": job.folder_id,
        "trigger_type": job.trigger_type,
        "status": job.status.value,
        "total_files": job.total_files,
        "processed_files": job.processed_files,
        "skipped_files": job.skipped_files,
        "new_files": job.new_files,
        "updated_files": job.updated_files,
        "duplicate_files": job.duplicate_files,
        "online_only_files": job.online_only_files,
        "error_files": job.error_files,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "error_message": job.error_message,
    }


def _serialize_project(proj: Project) -> dict[str, Any]:
    return {
        "id": proj.id,
        "code": proj.code,
        "name": proj.name,
        "status": proj.status,
        "color_hex": proj.color_hex,
    }


@dataclass
class _BackgroundTaskState:
    task_id: str
    kind: str
    status: str = "RUNNING"
    message: str = "Đang khởi chạy..."
    started_at: str = field(default_factory=_utc_now_iso)
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class _AppState:
    config: AppConfig
    db: DatabaseManager
    doc_service: DocumentService
    search_service: SearchService
    folder_service: FolderService
    stats_service: StatsService
    review_service: ReviewService
    _ocr_service: OcrService | None = None
    _scan_service: ScanService | None = None
    executor: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(max_workers=2, thread_name_prefix="pdm-web")
    )
    tasks: dict[str, _BackgroundTaskState] = field(default_factory=dict)
    tasks_lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def ocr_service(self) -> OcrService:
        if self._ocr_service is None:
            self._ocr_service = OcrService(self.db, ocr_config=self.config.ocr)
        return self._ocr_service

    @property
    def scan_service(self) -> ScanService:
        if self._scan_service is None:
            self._scan_service = ScanService(self.db)
        return self._scan_service


_STATE: _AppState | None = None


def _get_state() -> _AppState:
    global _STATE
    if _STATE is None:
        cfg = AppConfig.load()
        cfg.validate()
        cfg.ensure_directories()
        db = DatabaseManager(db_path=cfg.paths.db_path, config=cfg.database)
        db.initialize()
        _STATE = _AppState(
            config=cfg,
            db=db,
            doc_service=DocumentService(db),
            search_service=SearchService(db),
            folder_service=FolderService(db),
            stats_service=StatsService(db),
            review_service=ReviewService(db),
        )
    return _STATE


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _get_state()
    yield
    global _STATE
    if _STATE is not None:
        _STATE.executor.shutdown(wait=False)
        _STATE.db.close(final=True)
        _STATE = None


app = FastAPI(
    title=f"{APP_NAME} Local API",
    version=APP_VERSION,
    lifespan=lifespan,
)

# Restrict CORS strictly to localhost / 127.0.0.1 origins (no cookie credentials).
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class AddFolderRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=500)
    display_name: str | None = None
    project_name: str | None = None
    project_code: str | None = None
    watch_realtime: bool = True


class MetadataPatchRequest(BaseModel):
    edits: dict[str, str | None] = Field(default_factory=dict)
    lock: bool = True
    project_id: int | None = None
    update_project: bool = False
    reply_status: str | None = None
    reason: str | None = None


class VerifyDocumentRequest(BaseModel):
    lock_fields: list[str] | None = None
    note: str | None = None


class OcrTriggerRequest(BaseModel):
    mode: str | None = None


class ExcelExportPayload(BaseModel):
    filename: str | None = None
    export_all: bool = False
    folder_id: int | None = None
    project_id: int | None = None
    doc_type: str | None = None
    review_status: str | None = None
    quick_search: str | None = None


# ---------------------------------------------------------------------------
# Health & Overview Endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
def health_check() -> dict[str, Any]:
    state = _get_state()
    ocr_engine = state.config.ocr.engine
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "db_ready": True,
        "offline_only": bool(state.config.offline_only),
        "capabilities": {
            "pdf_render": _has_module("pypdfium2"),
            "extraction": _has_module("rapidfuzz"),
            "excel_export": _has_module("openpyxl"),
            "ocr_engine": ocr_engine,
        },
    }


@app.get("/api/stats")
def get_stats(
    folder_id: int | None = None,
    folder_ids: str | None = None,
) -> dict[str, Any]:
    state = _get_state()
    parsed_fids: list[int] | None = None
    if folder_ids:
        parsed_fids = [
            int(x.strip()) for x in folder_ids.split(",") if x.strip().isdigit()
        ]
    stats = state.stats_service.get_dashboard_stats(
        folder_id=folder_id,
        folder_ids=parsed_fids,
    )
    proj_map = {
        p.id: p.name
        for p in state.doc_service.project_repo.list_projects()
        if p.id is not None
    }
    return {
        "total_docs": stats.total_docs,
        "extracted_docs": stats.extracted_docs,
        "needs_review_count": stats.needs_review_count,
        "review_required_count": stats.review_required_count,
        "verified_count": stats.verified_count,
        "error_count": stats.error_count,
        "unprocessed_count": stats.unprocessed_count,
        "ocr_done_docs": stats.ocr_done_docs,
        "pdf_text_docs": stats.pdf_text_docs,
        "pdf_scanned_docs": stats.pdf_scanned_docs,
        "pdf_hybrid_docs": stats.pdf_hybrid_docs,
        "duplicate_docs": stats.duplicate_docs,
        "total_projects": stats.total_projects,
        "total_folders": stats.total_folders,
        "by_review_status": stats.by_review_status,
        "by_pdf_type": stats.by_pdf_type,
        "by_sync_state": stats.by_sync_state,
        "by_doc_type": [{"label": k, "count": v} for k, v in stats.by_doc_type],
        "by_project": [{"label": k, "count": v} for k, v in stats.by_project],
        "by_year": [{"label": k, "count": v} for k, v in stats.by_year],
        "recent_documents": [
            _serialize_document(d, proj_map) for d in stats.recent_documents
        ],
        "recent_jobs": [_serialize_job(j) for j in stats.recent_jobs],
        "consolidated_projects": [
            {
                "project_key": p.project_key,
                "project_name": p.project_name,
                "project_code": p.project_code,
                "scope_label": p.scope_label,
                "folder_ids": p.folder_ids,
                "total_files": p.total_files,
                "ready_files": p.ready_files,
                "online_only_files": p.online_only_files,
                "error_files": p.error_files,
            }
            for p in stats.consolidated_projects
        ],
    }


@app.get("/api/filters")
def get_filter_options() -> dict[str, Any]:
    state = _get_state()
    opts = state.doc_service.get_filter_options()
    return {
        "doc_types": opts.get("doc_types", []),
        "issuers": opts.get("issuers", []),
        "signers": opts.get("signers", []),
        "document_groups": opts.get("document_groups", []),
        "projects": [_serialize_project(p) for p in opts.get("projects", [])],
        "folders": [_serialize_folder(f) for f in opts.get("folders", [])],
    }


# ---------------------------------------------------------------------------
# Folders & Scanning Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/folders")
def list_folders() -> dict[str, Any]:
    state = _get_state()
    summaries = state.folder_service.list_folders_with_stats()
    consolidated = state.folder_service.list_consolidated_projects(summaries)
    return {
        "folders": [
            {
                **_serialize_folder(s.folder),
                "total_files": s.total_files,
                "ready_files": s.ready_files,
                "syncing_files": s.syncing_files,
                "online_only_files": s.online_only_files,
                "locked_files": s.locked_files,
                "error_files": s.error_files,
                "missing_files": s.missing_files,
            }
            for s in summaries
        ],
        "consolidated_projects": [
            {
                "project_key": c.project_key,
                "project_name": c.project_name,
                "project_code": c.project_code,
                "scope_label": c.scope_label,
                "folder_ids": c.folder_ids,
                "folder_count": c.folder_count,
                "total_files": c.total_files,
                "ready_files": c.ready_files,
                "online_only_files": c.online_only_files,
                "error_files": c.error_files,
            }
            for c in consolidated
        ],
    }


@app.post("/api/folders")
def add_watched_folder(payload: AddFolderRequest) -> dict[str, Any]:
    state = _get_state()
    resolved_dir = _validate_folder_input(payload.path)
    fld = state.folder_service.add_folder(
        resolved_dir,
        display_name=payload.display_name,
        project_name=payload.project_name,
        project_code=payload.project_code,
        watch_realtime=payload.watch_realtime,
    )
    return {"folder": _serialize_folder(fld)}


def _run_scan_job(state: _AppState, task_id: str, folder_ids: list[int]) -> None:
    try:
        scanned_jobs: list[dict[str, Any]] = []
        for fid in folder_ids:
            job = state.scan_service.scan_folder(fid, trigger_type="WEB_UI")
            scanned_jobs.append(_serialize_job(job))
        with state.tasks_lock:
            t = state.tasks[task_id]
            t.status = "COMPLETED"
            t.message = f"Đã quét xong {len(scanned_jobs)} thư mục."
            t.finished_at = _utc_now_iso()
            t.result = {"jobs": scanned_jobs}
    except Exception as exc:
        with state.tasks_lock:
            t = state.tasks[task_id]
            t.status = "FAILED"
            t.message = f"Lỗi khi quét thư mục: {exc}"
            t.error = str(exc)
            t.finished_at = _utc_now_iso()


@app.post("/api/folders/{folder_id}/scan")
def trigger_folder_scan(folder_id: int) -> dict[str, Any]:
    state = _get_state()
    fld = state.folder_service.folder_repo.get_by_id(folder_id)
    if fld is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy thư mục #{folder_id}")
    task_id = uuid.uuid4().hex[:12]
    task_state = _BackgroundTaskState(
        task_id=task_id,
        kind="SCAN",
        message=f"Đang quét thư mục {fld.effective_project_name}...",
    )
    with state.tasks_lock:
        state.tasks[task_id] = task_state
    state.executor.submit(_run_scan_job, state, task_id, [folder_id])
    return {"task_id": task_id, "status": task_state.status, "message": task_state.message}


@app.post("/api/scan-all")
def trigger_scan_all() -> dict[str, Any]:
    state = _get_state()
    active_ids = [
        int(f.id)
        for f in state.folder_service.list_folders()
        if f.id is not None and f.is_active
    ]
    if not active_ids:
        return {
            "task_id": None,
            "status": "SKIPPED",
            "message": "Chưa có thư mục quét nào đang bật.",
        }
    task_id = uuid.uuid4().hex[:12]
    task_state = _BackgroundTaskState(
        task_id=task_id,
        kind="SCAN_ALL",
        message=f"Đang quét {len(active_ids)} thư mục đang hoạt động...",
    )
    with state.tasks_lock:
        state.tasks[task_id] = task_state
    state.executor.submit(_run_scan_job, state, task_id, active_ids)
    return {"task_id": task_id, "status": task_state.status, "message": task_state.message}


@app.get("/api/jobs")
def list_jobs(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
    state = _get_state()
    jobs = state.folder_service.list_recent_jobs(limit=limit)
    with state.tasks_lock:
        active_tasks = [
            {
                "task_id": t.task_id,
                "kind": t.kind,
                "status": t.status,
                "message": t.message,
                "started_at": t.started_at,
                "finished_at": t.finished_at,
                "result": t.result,
                "error": t.error,
            }
            for t in state.tasks.values()
        ]
    return {
        "jobs": [_serialize_job(j) for j in jobs],
        "tasks": active_tasks[-10:],
    }


@app.get("/api/jobs/{task_id}")
def get_background_task(task_id: str) -> dict[str, Any]:
    state = _get_state()
    with state.tasks_lock:
        t = state.tasks.get(task_id)
    if t is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy tác vụ.")
    return {
        "task_id": t.task_id,
        "kind": t.kind,
        "status": t.status,
        "message": t.message,
        "started_at": t.started_at,
        "finished_at": t.finished_at,
        "result": t.result,
        "error": t.error,
    }


# ---------------------------------------------------------------------------
# Document Catalog, Search & Detail Endpoints
# ---------------------------------------------------------------------------


def _build_filter(
    *,
    project_id: int | None = None,
    folder_id: int | None = None,
    folder_ids: str | None = None,
    doc_type: str | None = None,
    review_status: str | None = None,
    review_statuses: str | None = None,
    pdf_type: str | None = None,
    ocr_state: str | None = None,
    quick_search: str | None = None,
    quick_search_scope: str = "ALL",
    has_warnings_only: bool = False,
    hide_duplicates: bool = False,
    urgency_level: str | None = None,
    direction: str | None = None,
    reply_status: str | None = None,
) -> DocumentFilter:
    fids = [
        int(x.strip())
        for x in (folder_ids or "").split(",")
        if x.strip().isdigit()
    ]
    r_statuses = [
        x.strip() for x in (review_statuses or "").split(",") if x.strip()
    ]
    return DocumentFilter(
        project_id=project_id,
        folder_id=folder_id if not fids else None,
        folder_ids=fids,
        doc_type=doc_type or None,
        review_status=review_status or None,
        review_statuses=r_statuses,
        pdf_type=pdf_type or None,
        ocr_state=ocr_state or None,
        quick_search=quick_search or None,
        quick_search_scope=quick_search_scope or "ALL",
        has_warnings_only=has_warnings_only,
        hide_duplicates=hide_duplicates,
        urgency_level=urgency_level or None,
        direction=direction or None,
        reply_status=reply_status or None,
    )


@app.get("/api/documents")
def list_documents(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    sort_by: str = "issue_date",
    sort_desc: bool = True,
    project_id: int | None = None,
    folder_id: int | None = None,
    folder_ids: str | None = None,
    doc_type: str | None = None,
    review_status: str | None = None,
    review_statuses: str | None = None,
    pdf_type: str | None = None,
    ocr_state: str | None = None,
    quick_search: str | None = None,
    quick_search_scope: str = "ALL",
    has_warnings_only: bool = False,
    hide_duplicates: bool = False,
    urgency_level: str | None = None,
    direction: str | None = None,
    reply_status: str | None = None,
) -> dict[str, Any]:
    state = _get_state()
    flt = _build_filter(
        project_id=project_id,
        folder_id=folder_id,
        folder_ids=folder_ids,
        doc_type=doc_type,
        review_status=review_status,
        review_statuses=review_statuses,
        pdf_type=pdf_type,
        ocr_state=ocr_state,
        quick_search=quick_search,
        quick_search_scope=quick_search_scope,
        has_warnings_only=has_warnings_only,
        hide_duplicates=hide_duplicates,
        urgency_level=urgency_level,
        direction=direction,
        reply_status=reply_status,
    )
    records, total, proj_map = state.doc_service.list_documents(
        flt,
        page=page,
        page_size=page_size,
        sort_by=sort_by,
        sort_desc=sort_desc,
    )
    return {
        "items": [_serialize_document(d, proj_map) for d in records],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@app.get("/api/search")
def fulltext_search(
    q: str = Query(..., min_length=1, max_length=200),
    scope: str = Query(default="ALL"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    state = _get_state()
    hits = state.search_service.search(q.strip(), field_scope=scope, limit=limit)
    return {
        "query": q,
        "items": [
            {
                "document": _serialize_document(
                    h.document,
                    {h.document.project_id: h.project_name}
                    if (h.document.project_id and h.project_name)
                    else None,
                ),
                "project_name": h.project_name,
                "snippet": h.snippet,
                "matched_page": h.matched_page,
            }
            for h in hits
        ],
    }


@app.get("/api/documents/{doc_id}")
def get_document_detail(doc_id: int) -> dict[str, Any]:
    state = _get_state()
    bundle: DocumentDetailBundle | None = state.doc_service.get_document_detail(doc_id)
    if bundle is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    proj_map = (
        {bundle.document.project_id: bundle.project_name}
        if (bundle.document.project_id is not None and bundle.project_name)
        else None
    )
    return {
        "document": _serialize_document(
            bundle.document,
            proj_map,
            include_traces=True,
        ),
        "pages": [_serialize_page(p) for p in bundle.pages],
        "audit_logs": [_serialize_audit(a) for a in bundle.audit_logs],
        "project_name": bundle.project_name,
        "folder_name": bundle.folder_name,
    }


# ---------------------------------------------------------------------------
# Metadata Review, Field Locking, OCR & Extraction Endpoints
# ---------------------------------------------------------------------------


@app.patch("/api/documents/{doc_id}/metadata")
def patch_document_metadata(doc_id: int, payload: MetadataPatchRequest) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")

    for field_name, val in payload.edits.items():
        if field_name not in _ALLOWED_EDIT_FIELDS:
            raise HTTPException(
                status_code=400,
                detail=f"Trường '{field_name}' không nằm trong danh sách cho phép chỉnh sửa.",
            )
        state.review_service.edit_field(
            doc_id,
            field_name,
            val,
            lock=payload.lock,
            reason=payload.reason or "Chỉnh sửa từ giao diện Web UI",
        )

    if payload.update_project:
        state.review_service.edit_project(
            doc_id,
            payload.project_id,
            lock=payload.lock,
            reason=payload.reason or "Cập nhật dự án từ giao diện Web UI",
        )

    if payload.reply_status is not None:
        state.doc_service.doc_repo.update_reply_status(doc_id, payload.reply_status)

    return get_document_detail(doc_id)


@app.post("/api/documents/{doc_id}/verify")
def verify_document(doc_id: int, payload: VerifyDocumentRequest) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    lock_fields = [
        f for f in (payload.lock_fields or []) if f in _ALLOWED_EDIT_FIELDS
    ]
    state.review_service.mark_verified(
        doc_id,
        lock_fields=lock_fields or None,
        note=payload.note or "Xác nhận đạt từ Web UI",
    )
    return get_document_detail(doc_id)


@app.post("/api/documents/{doc_id}/fields/{field_name}/lock")
def lock_document_field(doc_id: int, field_name: str) -> dict[str, Any]:
    if field_name not in _ALLOWED_EDIT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Trường không hợp lệ: {field_name}")
    state = _get_state()
    try:
        state.review_service.lock_field(doc_id, field_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return get_document_detail(doc_id)


@app.delete("/api/documents/{doc_id}/fields/{field_name}/lock")
def unlock_document_field(doc_id: int, field_name: str) -> dict[str, Any]:
    if field_name not in _ALLOWED_EDIT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Trường không hợp lệ: {field_name}")
    state = _get_state()
    try:
        state.review_service.unlock_field(doc_id, field_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return get_document_detail(doc_id)


@app.post("/api/documents/{doc_id}/fields/{field_name}/restore")
def restore_document_field(doc_id: int, field_name: str) -> dict[str, Any]:
    if field_name not in _ALLOWED_EDIT_FIELDS:
        raise HTTPException(status_code=400, detail=f"Trường không hợp lệ: {field_name}")
    state = _get_state()
    try:
        state.review_service.restore_original(doc_id, field_name, unlock=False)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return get_document_detail(doc_id)


@app.post("/api/documents/{doc_id}/ocr")
def run_document_ocr(doc_id: int, payload: OcrTriggerRequest | None = None) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    _resolve_safe_document_path(doc, allowed_exts=frozenset({".pdf"}))

    mode_enum: OcrMode | None = None
    if payload and payload.mode:
        try:
            mode_enum = OcrMode(payload.mode.strip().upper())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"Chế độ OCR không hợp lệ: {payload.mode}") from exc

    try:
        run_rec = state.ocr_service.process_document_by_id(doc_id, mode=mode_enum)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi chạy OCR: {exc}") from exc

    detail = get_document_detail(doc_id)
    detail["ocr_run"] = {
        "status": run_rec.status.value,
        "engine": run_rec.engine,
        "total_pages": run_rec.total_pages,
        "ocr_pages_count": run_rec.ocr_pages_count,
        "cache_hits_count": run_rec.cache_hits_count,
        "failed_pages_count": run_rec.failed_pages_count,
        "processing_ms": run_rec.processing_ms,
        "error_message": run_rec.error_message,
    }
    return detail


@app.post("/api/documents/{doc_id}/extract")
def run_document_extraction(doc_id: int) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    _resolve_safe_document_path(doc)

    try:
        from pdf_doc_manager.application.extraction_service import ExtractionService
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                "Chức năng trích xuất lại cần thư viện đầy đủ trong .venv "
                f"(thiếu: {exc.name}). Hãy chạy setup_venv.ps1 hoặc khởi chạy bằng .venv."
            ),
        ) from exc

    svc = ExtractionService(
        state.db,
        ocr_config=state.config.ocr,
        ai_config=state.config.ai,
    )
    svc.mark_needs_reextract(doc_id)
    svc.extract_document(doc_id, force_reextract=True)
    return get_document_detail(doc_id)


# ---------------------------------------------------------------------------
# PDF Preview, Safe File Access & Export Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/documents/{doc_id}/pages/{page_number}/render")
def render_pdf_page_image(
    doc_id: int,
    page_number: int,
    dpi: int = Query(default=150, ge=72, le=300),
) -> Response:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    if page_number < 1:
        raise HTTPException(status_code=400, detail="Số trang phải >= 1.")

    _resolve_safe_document_path(doc, allowed_exts=frozenset({".pdf"}))

    if not _has_module("pypdfium2"):
        raise HTTPException(
            status_code=501,
            detail="Máy chủ chưa cài pypdfium2 để kết xuất ảnh trang; chuyển sang xem PDF gốc.",
        )

    png_bytes, err = state.doc_service.render_pdf_page(doc_id, page_number, dpi=dpi)
    if err or not png_bytes:
        raise HTTPException(status_code=500, detail=err or "Không kết xuất được trang PDF.")
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=60"},
    )


@app.get("/api/documents/{doc_id}/file")
def stream_document_pdf(doc_id: int) -> FileResponse:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    safe_path = _resolve_safe_document_path(doc, allowed_exts=frozenset({".pdf"}))
    encoded_name = quote(safe_path.name)
    return FileResponse(
        path=str(safe_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{encoded_name}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/documents/{doc_id}/open-external")
def open_document_external(doc_id: int) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    safe_path = _resolve_safe_document_path(doc)
    ok, msg = state.doc_service.open_pdf_external(safe_path)
    if not ok:
        raise HTTPException(status_code=500, detail=msg)
    return {"ok": True, "message": "Đã mở tệp bằng trình xem mặc định."}


@app.post("/api/documents/{doc_id}/open-folder")
def open_document_folder(doc_id: int) -> dict[str, Any]:
    state = _get_state()
    doc = state.doc_service.doc_repo.get_by_id(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản #{doc_id}")
    safe_path = _resolve_safe_document_path(doc)
    ok, msg = state.doc_service.open_containing_folder(safe_path)
    if not ok:
        raise HTTPException(status_code=500, detail=msg)
    return {"ok": True, "message": "Đã mở thư mục chứa tệp."}


@app.post("/api/export/excel")
def export_excel_catalog(payload: ExcelExportPayload) -> FileResponse:
    state = _get_state()
    try:
        from pdf_doc_manager.application.excel_export_service import (
            ExcelExportRequest,
            ExcelExportService,
        )
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=(
                "Chức năng xuất Excel cần thư viện openpyxl/rapidfuzz trong .venv "
                f"(thiếu: {exc.name})."
            ),
        ) from exc

    output_path = _safe_export_path(state.config.paths.base_dir, payload.filename)
    doc_filter = None
    if not payload.export_all:
        doc_filter = _build_filter(
            project_id=payload.project_id,
            folder_id=payload.folder_id,
            doc_type=payload.doc_type,
            review_status=payload.review_status,
            quick_search=payload.quick_search,
        )

    svc = ExcelExportService(state.db)
    req = ExcelExportRequest(
        output_path=output_path,
        export_all=payload.export_all,
        doc_filter=doc_filter,
    )
    res = svc.export(req)
    encoded_name = quote(res.output_path.name)
    return FileResponse(
        path=str(res.output_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "X-Exported-Count": str(res.exported_count),
        },
    )


# Mount built web-ui static bundle if present (after all /api routes).
_WEB_UI_DIST = _REPO_ROOT / "web-ui" / "dist"
if _WEB_UI_DIST.is_dir() and (_WEB_UI_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=str(_WEB_UI_DIST), html=True), name="web-ui")


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PDM_API_PORT", "8765"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
