"""Unit tests for domain protocols, Google Drive sync states, and Field Locking."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.domain.enums import (
    ExtractionMethod,
    FileSyncState,
    PdfType,
    TextSource,
)
from pdf_doc_manager.domain.interfaces import (
    IAuditRepository,
    IDocumentRepository,
    IExcelExporter,
    IFileWatcher,
    IFolderRepository,
    IJobRepository,
    IMetadataExtractor,
    IOcrEngine,
    IOcrRepository,
    IPdfEngine,
    IProjectRepository,
)
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    BoundingBox,
    DocumentRecord,
    ExportOptions,
    ExtractionResult,
    FieldTrace,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
    PdfDocumentInfo,
    Project,
    ProjectAlias,
    ScanJobItemRecord,
    ScanJobRecord,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
    JobRepository,
    OcrRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine


class _DummyPdfEngine:
    @property
    def engine_name(self) -> str:
        return "pypdfium2"

    def inspect_document(self, file_path: Path) -> PdfDocumentInfo:
        return PdfDocumentInfo(
            file_path=file_path,
            page_count=1,
            pdf_type=PdfType.TEXT,
            engine_name=self.engine_name,
        )

    def get_metadata(self, file_path: Path) -> dict[str, str]:
        return {}

    def extract_page_text(self, file_path: Path, page_number: int) -> PageContent:
        return PageContent(page_number=page_number, raw_text="")

    def extract_all_pages(self, file_path: Path) -> list[PageContent]:
        return []

    def render_page_image(
        self, file_path: Path, page_number: int, dpi: int = 300
    ) -> bytes:
        return b""


class _DummyOcrEngine:
    @property
    def engine_name(self) -> str:
        return "tesseract"

    def check_status(self) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name="tesseract",
            is_installed=True,
            is_ready=True,
            version="5.4.0",
            available_languages=["eng", "vie"],
            has_vie=True,
            has_eng=True,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return True

    def ocr_image(
        self, image_bytes: bytes, page_number: int = 1, language: str = "vie"
    ) -> OcrPageResult:
        return OcrPageResult(page_number=page_number, text="", mean_confidence=0.0)


class _DummyExtractor:
    def extract(
        self,
        pages: list[PageContent],
        file_path: Path,
        folder_context: WatchedFolder | None = None,
    ) -> ExtractionResult:
        return ExtractionResult()


class _DummyWatcher:
    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def is_running(self) -> bool:
        return False


class _DummyExporter:
    def export(
        self,
        documents: list[DocumentRecord],
        output_path: Path,
        options: ExportOptions | None = None,
    ) -> Path:
        return output_path


def test_runtime_protocols_satisfied(initialized_db: DatabaseManager) -> None:
    assert isinstance(_DummyPdfEngine(), IPdfEngine)
    assert isinstance(Pypdfium2Engine(), IPdfEngine)
    assert isinstance(_DummyOcrEngine(), IOcrEngine)
    assert isinstance(TesseractOcrEngine(), IOcrEngine)
    assert isinstance(_DummyExtractor(), IMetadataExtractor)
    assert isinstance(DocumentRepository(initialized_db), IDocumentRepository)
    assert isinstance(FolderRepository(initialized_db), IFolderRepository)
    assert isinstance(ProjectRepository(initialized_db), IProjectRepository)
    assert isinstance(AuditRepository(initialized_db), IAuditRepository)
    assert isinstance(JobRepository(initialized_db), IJobRepository)
    assert isinstance(OcrRepository(initialized_db), IOcrRepository)
    assert isinstance(_DummyWatcher(), IFileWatcher)
    assert isinstance(_DummyExporter(), IExcelExporter)


def test_google_drive_sync_states_present() -> None:
    states = {s.value for s in FileSyncState}
    assert {"READY", "SYNCING", "ONLINE_ONLY", "LOCKED", "ERROR", "MISSING"} == states


def test_field_trace_locking_and_restore_original() -> None:
    trace = FieldTrace(
        field_name="recipients_to",
        raw_extracted_value="Bộ Xây dựng; Ban Quản lý dự án Đường sắt",
        current_value="Bộ Xây dựng; Ban Quản lý dự án Đường sắt",
        source_page=1,
        bbox=BoundingBox(50.0, 120.0, 500.0, 220.0, 595.0, 842.0),
        confidence_score=0.91,
        extraction_method=ExtractionMethod.LAYOUT_ZONE,
        text_source=TextSource.PDF_TEXT,
    )
    assert trace.is_locked is False
    assert trace.has_user_edit() is False

    trace.apply_user_edit("Bộ Xây dựng; Ban QLDA Đường sắt", lock=True)
    assert trace.is_locked is True
    assert trace.has_user_edit() is True
    assert trace.raw_extracted_value == "Bộ Xây dựng; Ban Quản lý dự án Đường sắt"
    assert trace.current_value == "Bộ Xây dựng; Ban QLDA Đường sắt"

    trace.restore_original(unlock=True)
    assert trace.current_value == "Bộ Xây dựng; Ban Quản lý dự án Đường sắt"
    assert trace.user_edited_value is None
    assert trace.is_locked is False
