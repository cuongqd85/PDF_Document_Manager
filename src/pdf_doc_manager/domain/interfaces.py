"""Domain Protocol interfaces for replaceable engines, repositories, and exporters."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from pdf_doc_manager.domain.enums import FileSyncState
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    DocumentRecord,
    ExportOptions,
    ExtractionResult,
    OcrCacheEntry,
    OcrPageExecutionResult,
    OcrPageResult,
    OcrRunRecord,
    OcrRuntimeStatus,
    PageContent,
    PdfDocumentInfo,
    Project,
    ProjectAlias,
    ScanJobItemRecord,
    ScanJobRecord,
    WatchedFolder,
)


@runtime_checkable
class IPdfEngine(Protocol):
    """Abstraction over the PDF reading/rendering backend (default: pypdfium2)."""

    @property
    def engine_name(self) -> str:
        """Unique identifier of the PDF engine (e.g. 'pypdfium2', 'pymupdf')."""
        ...

    def inspect_document(self, file_path: Path) -> PdfDocumentInfo:
        """Inspect page count, sizes, metadata, encryption, and text availability."""
        ...

    def get_metadata(self, file_path: Path) -> dict[str, str]:
        """Read standard PDF document metadata dictionary without modifying the file."""
        ...

    def extract_page_text(self, file_path: Path, page_number: int) -> PageContent:
        """Extract native text and positional blocks for a 1-based page number."""
        ...

    def extract_all_pages(self, file_path: Path) -> list[PageContent]:
        """Extract native text and page dimensions for every page in the PDF."""
        ...

    def render_page_image(
        self,
        file_path: Path,
        page_number: int,
        dpi: int = 300,
    ) -> bytes:
        """Render a 1-based PDF page into PNG image bytes for OCR or preview."""
        ...


@runtime_checkable
class IOcrEngine(Protocol):
    """Abstraction over offline Vietnamese OCR engines (e.g. Tesseract, ONNX)."""

    @property
    def engine_name(self) -> str:
        """Unique identifier of the OCR engine."""
        ...

    def check_status(self) -> OcrRuntimeStatus:
        """Inspect installation, engine version, and available language traineddata."""
        ...

    def is_available(self, language: str = "vie+eng") -> bool:
        """Return True only if the OCR binary and required languages are ready."""
        ...

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie",
    ) -> OcrPageResult:
        """Run offline OCR on preprocessed image bytes."""
        ...


@runtime_checkable
class IOcrRepository(Protocol):
    """Persistence contract for OCR runs, page history, and OCR cache."""

    def create_run(self, run: OcrRunRecord) -> int:
        ...

    def update_run(self, run: OcrRunRecord) -> None:
        ...

    def save_page_attempt(
        self,
        document_id: int,
        run_id: int,
        attempt: OcrPageExecutionResult,
        *,
        mark_active: bool = True,
    ) -> int:
        ...

    def list_page_history(
        self, document_id: int, page_number: int | None = None
    ) -> list[dict[str, object]]:
        ...

    def get_cache(self, cache_key: str) -> OcrCacheEntry | None:
        ...

    def put_cache(self, entry: OcrCacheEntry) -> None:
        ...

    def clear_cache(self, *, file_sha256: str | None = None) -> int:
        ...


@runtime_checkable
class IMetadataExtractor(Protocol):
    """Extracts Vietnamese administrative document metadata and field traces."""

    def extract(
        self,
        pages: list[PageContent],
        file_path: Path,
        folder_context: WatchedFolder | None = None,
    ) -> ExtractionResult:
        """Extract metadata fields, confidence scores, and source traceability."""
        ...


@runtime_checkable
class IDocumentRepository(Protocol):
    """Persistence contract for documents, field traces, and field locking."""

    def get_by_id(self, document_id: int) -> DocumentRecord | None:
        ...

    def get_by_path(self, file_path: str) -> DocumentRecord | None:
        ...

    def find_by_sha256(self, sha256: str) -> list[DocumentRecord]:
        ...

    def upsert_document(
        self,
        record: DocumentRecord,
        pages: list[PageContent] | None = None,
    ) -> int:
        ...

    def update_sync_state(
        self,
        document_id: int,
        sync_state: FileSyncState,
        note: str | None = None,
    ) -> None:
        ...

    def lock_field(self, document_id: int, field_name: str) -> None:
        ...

    def unlock_field(self, document_id: int, field_name: str) -> None:
        ...

    def restore_field_original(
        self,
        document_id: int,
        field_name: str,
        unlock: bool = False,
    ) -> None:
        ...


@runtime_checkable
class IFolderRepository(Protocol):
    """Persistence contract for monitored root folders."""

    def list_active_folders(self) -> list[WatchedFolder]:
        ...

    def add_folder(self, folder: WatchedFolder) -> int:
        ...

    def update_folder(self, folder: WatchedFolder) -> None:
        ...

    def remove_folder(self, folder_id: int) -> None:
        ...


@runtime_checkable
class IProjectRepository(Protocol):
    """Persistence contract for managed projects and aliases."""

    def list_projects(self, status: str | None = None) -> list[Project]:
        ...

    def get_by_id(self, project_id: int) -> Project | None:
        ...

    def get_by_code(self, code: str) -> Project | None:
        ...

    def upsert_project(self, project: Project) -> int:
        ...

    def add_alias(self, alias: ProjectAlias) -> int:
        ...

    def list_aliases(self, project_id: int) -> list[ProjectAlias]:
        ...


@runtime_checkable
class IAuditRepository(Protocol):
    """Persistence contract for document field audit logs."""

    def record(self, entry: AuditLogEntry) -> int:
        ...

    def list_for_document(self, document_id: int) -> list[AuditLogEntry]:
        ...


@runtime_checkable
class IJobRepository(Protocol):
    """Persistence contract for scan jobs and per-file scan items."""

    def create_job(self, job: ScanJobRecord) -> int:
        ...

    def get_job(self, job_id: int) -> ScanJobRecord | None:
        ...

    def update_job(self, job: ScanJobRecord) -> None:
        ...

    def add_item(self, item: ScanJobItemRecord) -> int:
        ...

    def list_items(self, job_id: int) -> list[ScanJobItemRecord]:
        ...


@runtime_checkable
class IFileWatcher(Protocol):
    """Contract for real-time directory and Google Drive monitoring."""

    def start(self) -> None:
        ...

    def stop(self) -> None:
        ...

    def is_running(self) -> bool:
        ...


@runtime_checkable
class IExcelExporter(Protocol):
    """Contract for exporting cataloged documents to Excel workbooks."""

    def export(
        self,
        documents: list[DocumentRecord],
        output_path: Path,
        options: ExportOptions | None = None,
    ) -> Path:
        ...
