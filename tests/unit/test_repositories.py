"""Unit tests for all 5 Phase 1 SQLite Repositories."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from pdf_doc_manager.domain.enums import (
    AuditActionType,
    ExtractionMethod,
    FileSyncState,
    PdfType,
    ScanItemAction,
    ScanJobStatus,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    BoundingBox,
    DocumentRecord,
    FieldTrace,
    PageContent,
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
    ProjectRepository,
)


def test_folder_project_document_audit_job_crud(
    initialized_db: DatabaseManager,
) -> None:
    folder_repo = FolderRepository(initialized_db)
    project_repo = ProjectRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    audit_repo = AuditRepository(initialized_db)
    job_repo = JobRepository(initialized_db)

    project_id = project_repo.upsert_project(
        Project(code="DA-2026", name="Dự án Hạ tầng Khu Đông")
    )
    project_repo.add_alias(
        ProjectAlias(
            project_id=project_id,
            alias_text="Khu Đông",
            alias_normalized="khu dong",
        )
    )
    assert project_repo.get_by_code("DA-2026") is not None
    assert len(project_repo.list_aliases(project_id)) == 1

    folder_id = folder_repo.add_folder(
        WatchedFolder(
            path="C:/TempTestDocs",
            default_project_id=project_id,
            is_google_drive=True,
        )
    )
    assert folder_repo.get_by_id(folder_id) is not None

    doc = DocumentRecord(
        folder_id=folder_id,
        file_path="C:/TempTestDocs/qd_125.pdf",
        folder_path="C:/TempTestDocs",
        relative_path="qd_125.pdf",
        file_name="qd_125.pdf",
        file_size=2048,
        mtime_ns=123456,
        sha256="a" * 64,
        file_sync_state=FileSyncState.READY,
        page_count=2,
        pdf_type=PdfType.TEXT,
        pdf_engine="pypdfium2",
        text_quality_status=TextQualityStatus.GOOD,
        needs_ocr=False,
        char_count=350,
        word_count=60,
        doc_number="125/QĐ-UBND",
        recipients_to="Bộ Xây dựng; Ban Quản lý dự án",
        project_id=project_id,
        field_traces={
            "recipients_to": FieldTrace(
                field_name="recipients_to",
                raw_extracted_value="Bộ Xây dựng; Ban Quản lý dự án",
                current_value="Bộ Xây dựng; Ban Quản lý dự án",
                source_page=1,
                bbox=BoundingBox(40.0, 500.0, 520.0, 580.0, 595.0, 842.0),
                confidence_score=0.95,
                extraction_method=ExtractionMethod.LAYOUT_ZONE,
                text_source=TextSource.PDF_TEXT,
            )
        },
    )
    doc_id = doc_repo.upsert_document(
        doc,
        pages=[
            PageContent(
                page_number=1,
                raw_text="Kính gửi: Bộ Xây dựng; Ban Quản lý dự án.",
                text_source=TextSource.PDF_TEXT,
            ),
            PageContent(
                page_number=2,
                raw_text="Điều 2. Tổ chức thực hiện.",
                text_source=TextSource.PDF_TEXT,
            ),
        ],
    )

    loaded = doc_repo.get_by_id(doc_id)
    assert loaded is not None
    assert loaded.recipients_to == "Bộ Xây dựng; Ban Quản lý dự án"
    assert loaded.field_traces["recipients_to"].source_page == 1
    assert len(doc_repo.get_pages(doc_id)) == 2

    # FTS5 accented & unaccented search
    assert doc_repo.search_fts("Bộ Xây dựng") == [doc_id]
    assert doc_repo.search_fts("bo xay dung") == [doc_id]

    # Field Locking protects manual edit on subsequent upsert
    doc_repo.edit_field(
        doc_id,
        "recipients_to",
        "Bộ Xây dựng; Ban QLDA Đường sắt",
        lock=True,
        reason="Sửa tay chuẩn tên",
    )
    doc.recipients_to = "Giá trị OCR mới ghi đè"
    doc_repo.upsert_document(doc)
    after_upsert = doc_repo.get_by_id(doc_id)
    assert after_upsert is not None
    assert after_upsert.recipients_to == "Bộ Xây dựng; Ban QLDA Đường sắt"
    assert "recipients_to" in after_upsert.locked_fields

    # Restore original extracted value
    doc_repo.restore_field_original(doc_id, "recipients_to", unlock=True)
    restored = doc_repo.get_by_id(doc_id)
    assert restored is not None
    assert restored.recipients_to == "Bộ Xây dựng; Ban Quản lý dự án"
    assert "recipients_to" not in restored.locked_fields

    # Audit log recorded edit + restore
    audit_repo.record(
        AuditLogEntry(
            document_id=doc_id,
            field_name="doc_number",
            action_type=AuditActionType.VERIFY,
            changed_by="USER",
        )
    )
    logs = audit_repo.list_for_document(doc_id)
    assert len(logs) >= 3

    # Scan job + items
    job = ScanJobRecord(folder_id=folder_id, total_files=1)
    job_id = job_repo.create_job(job)
    job_repo.add_item(
        ScanJobItemRecord(
            job_id=job_id,
            file_path=doc.file_path,
            file_sync_state=FileSyncState.READY,
            action=ScanItemAction.INSERTED,
        )
    )
    job.processed_files = 1
    job.new_files = 1
    job_repo.finish_job(job, status=ScanJobStatus.COMPLETED)
    fetched_job = job_repo.get_job(job_id)
    assert fetched_job is not None
    assert fetched_job.status == ScanJobStatus.COMPLETED
    assert len(job_repo.list_items(job_id)) == 1


def test_repositories_single_writer_concurrent_writes(
    initialized_db: DatabaseManager,
) -> None:
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    folder_id = folder_repo.add_folder(WatchedFolder(path="C:/ConcurrentDocs"))

    def insert_doc(idx: int) -> int:
        rec = DocumentRecord(
            folder_id=folder_id,
            file_path=f"C:/ConcurrentDocs/doc_{idx}.pdf",
            folder_path="C:/ConcurrentDocs",
            relative_path=f"doc_{idx}.pdf",
            file_name=f"doc_{idx}.pdf",
            file_size=100 + idx,
            mtime_ns=1000 + idx,
            sha256=f"{idx:064x}",
            doc_number=f"{idx}/CV",
            summary=f"Văn bản số {idx}",
        )
        return doc_repo.upsert_document(
            rec,
            pages=[PageContent(page_number=1, raw_text=f"Nội dung văn bản {idx}", text_source=TextSource.PDF_TEXT)],
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        ids = list(pool.map(insert_doc, range(24)))

    assert len(set(ids)) == 24
    assert len(doc_repo.list_by_folder(folder_id)) == 24
