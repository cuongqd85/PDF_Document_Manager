"""Domain entities and value objects (pure Python, no UI/DB dependencies)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pdf_doc_manager.domain.enums import (
    AuditActionType,
    ExtractionMethod,
    FileSyncState,
    OcrMode,
    OcrQualityStatus,
    OcrStatus,
    PageOcrDecision,
    PdfType,
    ReviewStatus,
    ScanItemAction,
    ScanJobStatus,
    TextQualityStatus,
    TextSource,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class BoundingBox:
    """Normalized or page-space bounding rectangle on a PDF page."""

    x0: float
    y0: float
    x1: float
    y1: float
    page_width: float | None = None
    page_height: float | None = None

    def to_dict(self) -> dict[str, float | None]:
        return {
            "x0": self.x0,
            "y0": self.y0,
            "x1": self.x1,
            "y1": self.y1,
            "page_width": self.page_width,
            "page_height": self.page_height,
        }


@dataclass(slots=True)
class ConfidenceBreakdown:
    """Separate confidence dimensions for traceability and review diagnostics."""

    ocr_confidence: float = 1.0
    structure_confidence: float = 0.0
    rule_confidence: float = 0.0
    dictionary_fuzzy_confidence: float = 0.0
    combined_confidence: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "ocr_confidence": round(self.ocr_confidence, 4),
            "structure_confidence": round(self.structure_confidence, 4),
            "rule_confidence": round(self.rule_confidence, 4),
            "dictionary_fuzzy_confidence": round(self.dictionary_fuzzy_confidence, 4),
            "combined_confidence": round(self.combined_confidence, 4),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConfidenceBreakdown:
        return cls(
            ocr_confidence=float(data.get("ocr_confidence", 1.0)),
            structure_confidence=float(data.get("structure_confidence", 0.0)),
            rule_confidence=float(data.get("rule_confidence", 0.0)),
            dictionary_fuzzy_confidence=float(
                data.get("dictionary_fuzzy_confidence", 0.0)
            ),
            combined_confidence=float(data.get("combined_confidence", 0.0)),
        )


@dataclass(slots=True)
class FieldTrace:
    """Traceability & Field Locking state for a single extracted metadata field."""

    field_name: str
    raw_extracted_value: str | None = None
    current_value: str | None = None
    user_edited_value: str | None = None
    normalized_value: str | None = None
    source_page: int | None = None
    bbox: BoundingBox | None = None
    confidence_score: float = 0.0
    confidence_breakdown: ConfidenceBreakdown | None = None
    extraction_method: ExtractionMethod = ExtractionMethod.UNKNOWN
    extraction_rule: str | None = None
    text_source: TextSource = TextSource.UNKNOWN
    review_status: ReviewStatus = ReviewStatus.NEEDS_REVIEW
    is_locked: bool = False
    locked_at: str | None = None
    updated_at: str = field(default_factory=_utc_now_iso)
    preprocessing_profile: str | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def has_user_edit(self) -> bool:
        """Return True if the user supplied a value differing from raw OCR/text extraction."""
        return (
            self.user_edited_value is not None
            and self.user_edited_value != self.raw_extracted_value
        )

    def apply_user_edit(self, new_value: str | None, lock: bool = True) -> None:
        """Record a manual edit while preserving the original extracted value."""
        now = _utc_now_iso()
        self.user_edited_value = new_value
        self.current_value = new_value
        if lock:
            self.is_locked = True
            self.locked_at = now
        self.updated_at = now

    def restore_original(self, unlock: bool = False) -> None:
        """Restore the field's current value back to the original extracted value."""
        self.current_value = self.raw_extracted_value
        self.user_edited_value = None
        if unlock:
            self.is_locked = False
            self.locked_at = None
        self.updated_at = _utc_now_iso()


@dataclass(slots=True)
class PageTextBlock:
    """Positioned text block extracted from a PDF page or OCR TSV."""

    text: str
    bbox: BoundingBox | None = None
    confidence: float = 1.0


@dataclass(slots=True)
class PageContent:
    """Extracted text and metadata for a single PDF page."""

    page_number: int
    raw_text: str
    normalized_text: str = ""
    text_source: TextSource = TextSource.UNKNOWN
    ocr_confidence: float | None = None
    blocks: list[PageTextBlock] = field(default_factory=list)
    page_width: float | None = None
    page_height: float | None = None


@dataclass(slots=True)
class PdfDocumentInfo:
    """Low-level technical inspection result from an IPdfEngine."""

    file_path: Path
    page_count: int
    pdf_type: PdfType
    engine_name: str
    is_encrypted: bool = False
    has_extractable_text: bool = False
    error_message: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)
    page_sizes: list[tuple[float, float]] = field(default_factory=list)


@dataclass(slots=True)
class TextQualityReport:
    """Evaluation summary of native text extracted from a PDF document or page."""

    status: TextQualityStatus
    char_count: int
    non_whitespace_char_count: int
    word_count: int
    abnormal_char_count: int
    abnormal_char_ratio: float
    replacement_char_count: int
    alphanumeric_ratio: float
    needs_ocr: bool
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FileFingerprint:
    """Lightweight filesystem metadata fingerprint for incremental change detection."""

    file_path: Path
    file_size: int
    mtime_ns: int


@dataclass(slots=True)
class FileDiscoveryEntry:
    """Discovered file entry from FolderScanner with Google Drive / Windows sync state."""

    file_path: Path
    relative_path: str
    file_name: str
    sync_state: FileSyncState
    file_size: int = 0
    mtime_ns: int = 0
    error_message: str | None = None


@dataclass(slots=True)
class OcrRuntimeStatus:
    """Availability and language diagnostic details of an offline OCR engine."""

    engine_name: str
    is_installed: bool
    is_ready: bool
    version: str | None = None
    executable_path: str | None = None
    tessdata_dir: str | None = None
    available_languages: list[str] = field(default_factory=list)
    has_vie: bool = False
    has_eng: bool = False
    missing_requirements: list[str] = field(default_factory=list)
    error_message: str | None = None
    install_guidance: str | None = None


@dataclass(slots=True)
class OcrPageResult:
    """Result returned by an IOcrEngine for a single page image."""

    page_number: int
    text: str
    mean_confidence: float
    blocks: list[PageTextBlock] = field(default_factory=list)
    engine_name: str = ""
    engine_version: str = ""
    language: str = ""
    processing_ms: int = 0
    status: OcrStatus = OcrStatus.SUCCESS
    error_message: str | None = None


@dataclass(slots=True)
class PreprocessingProfile:
    """Selected adaptive preprocessing configuration applied to a page image."""

    name: str = "none"
    grayscale: bool = False
    upscale_factor: float = 1.0
    red_stamp_suppression: bool = False
    deskew_angle_deg: float = 0.0
    rotation_applied_deg: int = 0
    denoise: bool = False
    contrast_enhance: bool = False
    sharpen: bool = False
    threshold_mode: str = "none"
    notes: list[str] = field(default_factory=list)

    def signature(self) -> str:
        return (
            f"name={self.name}|gray={int(self.grayscale)}|"
            f"up={self.upscale_factor:.2f}|red={int(self.red_stamp_suppression)}|"
            f"denoise={int(self.denoise)}|clahe={int(self.contrast_enhance)}|"
            f"sharp={int(self.sharpen)}|thresh={self.threshold_mode}"
        )


@dataclass(slots=True)
class OcrQualityReport:
    """Multi-criteria quality evaluation for OCR output text."""

    status: OcrQualityStatus
    char_count: int
    non_whitespace_char_count: int
    word_count: int
    vietnamese_char_ratio: float
    alphanumeric_ratio: float
    abnormal_char_ratio: float
    invalid_char_ratio: float
    mean_confidence: float
    score: float
    needs_retry: bool
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OcrPageExecutionResult:
    """Complete per-page record produced by PdfOcrPipeline (traceable & retry-aware)."""

    page_number: int
    decision: PageOcrDecision
    native_quality: TextQualityReport
    original_pdf_text: str
    final_text: str
    text_source: TextSource
    ocr_status: OcrStatus
    ocr_text: str = ""
    ocr_engine: str = ""
    ocr_engine_version: str = ""
    language: str = ""
    dpi: int = 0
    preprocessing_profile: str = "none"
    preprocessing_config_json: str = "{}"
    mean_confidence: float | None = None
    ocr_quality: OcrQualityReport | None = None
    blocks: list[PageTextBlock] = field(default_factory=list)
    attempt_number: int = 0
    is_active: bool = True
    from_cache: bool = False
    processing_ms: int = 0
    error_message: str | None = None


@dataclass(slots=True)
class OcrRunRecord:
    """Document-level OCR run summary persisted in ocr_runs."""

    document_id: int
    mode: OcrMode = OcrMode.AUTO
    language: str = "vie+eng"
    engine: str = "tesseract"
    engine_version: str = ""
    dpi: int = 300
    status: OcrStatus = OcrStatus.SUCCESS
    total_pages: int = 0
    ocr_pages_count: int = 0
    cache_hits_count: int = 0
    failed_pages_count: int = 0
    retry_count: int = 0
    processing_ms: int = 0
    error_message: str | None = None
    started_at: str = field(default_factory=_utc_now_iso)
    finished_at: str | None = None
    id: int | None = None


@dataclass(slots=True)
class OcrProgressEvent:
    """Progress notification emitted during document OCR execution."""

    document_id: int | None
    file_path: Path
    current_page: int
    total_pages: int
    status: OcrStatus
    message: str = ""


@dataclass(slots=True)
class OcrCacheEntry:
    """Cached OCR output keyed by content hash, page, engine version, and config."""

    cache_key: str
    file_sha256: str
    page_number: int
    engine: str
    engine_version: str
    language: str
    dpi: int
    preprocessing_signature: str
    ocr_config_signature: str
    ocr_text: str
    mean_confidence: float
    blocks_json: str = "[]"
    quality_status: str = OcrQualityStatus.ACCEPTABLE.value
    quality_score: float = 0.0
    created_at: str = field(default_factory=_utc_now_iso)


@dataclass(slots=True)
class MainDocumentBoundary:
    """Detected page scope separating the first main administrative document from appendices/attachments."""

    start_page: int = 1
    end_page: int = 1
    main_pages: list[int] = field(default_factory=list)
    skipped_pages: list[int] = field(default_factory=list)
    attachment_start_page: int | None = None
    attachment_kind: str | None = None
    has_multiple_documents: bool = False
    is_uncertain: bool = False
    uncertain_pages: list[int] = field(default_factory=list)
    confidence: float = 1.0
    reasons: list[str] = field(default_factory=list)
    stopped_early_ocr: bool = False


@dataclass(slots=True)
class ExtractionResult:
    """Output of metadata extraction before persistence."""

    doc_number: str | None = None
    doc_number_normalized: str | None = None
    issue_date: str | None = None
    issue_date_raw: str | None = None
    doc_type: str | None = None
    issuer_name: str | None = None
    signer_name: str | None = None
    signer_title: str | None = None
    summary: str | None = None
    recipients_to: str | None = None
    project_id: int | None = None
    project_name: str | None = None
    project_match_source: str | None = None
    document_group: str | None = None
    document_language: str | None = None
    keywords: list[str] = field(default_factory=list)
    field_traces: dict[str, FieldTrace] = field(default_factory=dict)
    overall_confidence: float = 0.0
    review_status: ReviewStatus = ReviewStatus.NEEDS_REVIEW
    warning_codes: list[str] = field(default_factory=list)
    is_multi_document: bool = False
    candidate_projects: list[str] = field(default_factory=list)
    boundary: MainDocumentBoundary | None = None


@dataclass(slots=True)
class DocumentRecord:
    """Primary domain record representing an indexed PDF document."""

    folder_id: int
    file_path: str
    folder_path: str
    relative_path: str
    file_name: str
    file_size: int
    mtime_ns: int
    sha256: str
    id: int | None = None
    file_sync_state: FileSyncState = FileSyncState.READY
    is_duplicate_content: bool = False
    duplicate_of_doc_id: int | None = None
    page_count: int = 0
    pdf_type: PdfType = PdfType.UNKNOWN
    pdf_engine: str | None = None
    pdf_metadata: dict[str, str] = field(default_factory=dict)
    text_quality_status: TextQualityStatus = TextQualityStatus.UNKNOWN
    needs_ocr: bool = False
    char_count: int = 0
    word_count: int = 0
    abnormal_char_ratio: float = 0.0
    last_error_message: str | None = None
    ocr_engine: str | None = None
    ocr_pages_count: int = 0
    processing_ms: int | None = None

    # Administrative metadata fields
    doc_number: str | None = None
    doc_number_normalized: str | None = None
    issue_date: str | None = None
    issue_date_raw: str | None = None
    doc_type: str | None = None
    issuer_name: str | None = None
    issuer_id: int | None = None
    signer_name: str | None = None
    signer_title: str | None = None
    summary: str | None = None
    recipients_to: str | None = None
    project_id: int | None = None
    project_match_source: str | None = None
    document_group: str | None = None
    keywords: str | None = None

    # v1.1.0 Executive Summary, Direction/Urgency & Correspondence Tracking
    executive_summary: str | None = None
    key_requests_or_decisions: str | None = None
    deadlines_or_assignees: str | None = None
    urgency_level: str | None = None
    direction: str | None = None
    reply_status: str = "Chờ xử lý"
    response_deadline: str | None = None
    summary_generated_at: str | None = None
    ai_status: str = "COMPLETED"

    # Quality, traceability & review state
    overall_confidence: float = 0.0
    field_confidences: dict[str, float] = field(default_factory=dict)
    review_status: ReviewStatus = ReviewStatus.NEEDS_REVIEW
    review_reasons: list[str] = field(default_factory=list)
    locked_fields: list[str] = field(default_factory=list)
    field_traces: dict[str, FieldTrace] = field(default_factory=dict)
    notes: str | None = None
    reviewed_at: str | None = None
    first_seen_at: str = field(default_factory=_utc_now_iso)
    last_scanned_at: str = field(default_factory=_utc_now_iso)
    content_extracted_at: str | None = None
    updated_at: str = field(default_factory=_utc_now_iso)


@dataclass(slots=True)
class WatchedFolder:
    """A root folder monitored for PDF documents, bound to a Project & per-folder notification toggles."""

    path: str
    display_name: str | None = None
    id: int | None = None
    default_project_id: int | None = None
    project_name: str | None = None
    project_code: str | None = None
    root_archive_folder: str | None = None
    project_keywords: list[str] = field(default_factory=list)
    notify_new_docs: bool = True
    notify_urgent: bool = True
    notify_overdue_sla: bool = True
    is_active: bool = True
    watch_realtime: bool = True
    is_google_drive: bool = False
    google_drive_mode: str = "UNKNOWN"
    exclude_patterns: list[str] = field(default_factory=list)
    last_scanned_at: str | None = None
    created_at: str = field(default_factory=_utc_now_iso)

    @property
    def effective_project_name(self) -> str:
        """Resolve project name cleanly (explicit project_name -> display_name -> folder base name)."""
        if self.project_name and self.project_name.strip():
            return self.project_name.strip()
        if self.display_name and self.display_name.strip():
            return self.display_name.strip()
        base = Path(self.path).name
        return base or self.path

    @property
    def effective_project_label(self) -> str:
        """Human-friendly label combining optional project code and project name."""
        name = self.effective_project_name
        code = (self.project_code or "").strip()
        if code and code.lower() not in name.lower():
            return f"[{code}] {name}"
        return name

    @property
    def unified_project_key(self) -> str:
        """Case-insensitive consolidation key unifying multiple folders under one Project."""
        return " ".join(self.effective_project_name.split()).casefold()


@dataclass(slots=True)
class Project:
    """Managed project entity with v1.3.0 smart archive filing settings."""

    code: str
    name: str
    id: int | None = None
    description: str | None = None
    status: str = "ACTIVE"
    color_hex: str | None = None
    keywords: list[str] = field(default_factory=list)
    contract_prefixes: list[str] = field(default_factory=list)
    root_archive_folder: str | None = None
    auto_filing_enabled: bool = False
    confidence_threshold: float = 0.80
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)


@dataclass(slots=True)
class ProjectAlias:
    """Keyword or path alias mapped to a managed project."""

    project_id: int
    alias_text: str
    alias_normalized: str
    match_source: str = "BOTH"
    priority: int = 10
    id: int | None = None


@dataclass(slots=True)
class AuditLogEntry:
    """Audit trail record for automated or manual field changes."""

    document_id: int
    field_name: str
    action_type: AuditActionType
    old_value: str | None = None
    new_value: str | None = None
    changed_by: str = "SYSTEM"
    reason: str | None = None
    created_at: str = field(default_factory=_utc_now_iso)
    id: int | None = None


@dataclass(slots=True)
class ScanJobRecord:
    """Execution record and counters for a folder scan job."""

    folder_id: int | None = None
    trigger_type: str = "MANUAL"
    status: ScanJobStatus = ScanJobStatus.RUNNING
    total_files: int = 0
    processed_files: int = 0
    skipped_files: int = 0
    new_files: int = 0
    updated_files: int = 0
    duplicate_files: int = 0
    online_only_files: int = 0
    syncing_files: int = 0
    locked_files: int = 0
    missing_files: int = 0
    error_files: int = 0
    last_processed_path: str | None = None
    error_message: str | None = None
    started_at: str = field(default_factory=_utc_now_iso)
    finished_at: str | None = None
    duration_ms: int | None = None
    id: int | None = None

    @property
    def succeeded_files(self) -> int:
        return max(0, int(self.processed_files) - int(self.error_files))


def format_scan_timestamp(iso_ts: str | None, fallback: str = "—") -> str:
    """Format ISO-8601 timestamp into clean local `YYYY-MM-DD HH:MM:SS`."""
    raw = (iso_ts or "").strip()
    if not raw:
        return fallback
    norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return raw[:19].replace("T", " ")


def compute_job_duration_ms(job: ScanJobRecord) -> int | None:
    """Return explicit `duration_ms` or compute elapsed ms from `started_at` -> `finished_at`."""
    if job.duration_ms is not None and job.duration_ms >= 0:
        return int(job.duration_ms)
    if not job.started_at or not job.finished_at:
        return None
    s_raw = job.started_at[:-1] + "+00:00" if job.started_at.endswith("Z") else job.started_at
    e_raw = job.finished_at[:-1] + "+00:00" if job.finished_at.endswith("Z") else job.finished_at
    try:
        dt_s = datetime.fromisoformat(s_raw)
        dt_e = datetime.fromisoformat(e_raw)
        return max(0, int(round((dt_e - dt_s).total_seconds() * 1000)))
    except ValueError:
        return None


def format_scan_duration(
    duration_ms: int | None,
    *,
    file_count: int = 0,
    running_label: str = "Đang chạy...",
) -> str:
    """Format duration as `01m 32s` or `18.5s`, optionally appending `(X.XXs/tệp)`."""
    if duration_ms is None:
        return running_label
    total_sec = max(0.0, float(duration_ms) / 1000.0)
    if total_sec >= 60.0:
        mins = int(total_sec // 60)
        rem_s = int(round(total_sec - mins * 60))
        if rem_s >= 60:
            mins += 1
            rem_s = 0
        if mins >= 60:
            hrs = mins // 60
            mins = mins % 60
            dur_txt = f"{hrs:02d}h {mins:02d}m {rem_s:02d}s"
        else:
            dur_txt = f"{mins:02d}m {rem_s:02d}s"
    else:
        dur_txt = f"{total_sec:.1f}s"

    denom = max(0, int(file_count))
    if denom > 0:
        avg_s = total_sec / denom
        return f"{dur_txt} ({avg_s:.2f}s/tệp)"
    return dur_txt


@dataclass(slots=True)
class ScanJobItemRecord:
    """Per-file outcome logged under a ScanJobRecord."""

    job_id: int
    file_path: str
    file_sync_state: FileSyncState
    action: ScanItemAction
    error_code: str | None = None
    error_message: str | None = None
    duration_ms: int | None = None
    created_at: str = field(default_factory=_utc_now_iso)
    id: int | None = None


@dataclass(slots=True)
class DocumentReferenceRecord:
    """Directed citation/reply link between two documents in SQLite."""

    source_doc_id: int
    cited_doc_number: str
    cited_doc_number_normalized: str
    relation_type: str = "CAN_CU"  # CAN_CU | PHUC_DAP | KEM_THEO | LIEN_QUAN
    target_doc_id: int | None = None
    citation_context: str | None = None
    created_at: str = field(default_factory=_utc_now_iso)
    id: int | None = None


@dataclass(slots=True)
class ExportOptions:
    """Configuration options for Excel export."""

    only_verified: bool = False
    use_relative_links: bool = False
    include_stats_sheet: bool = True
    include_review_sheet: bool = True
    extra_options: dict[str, Any] = field(default_factory=dict)
