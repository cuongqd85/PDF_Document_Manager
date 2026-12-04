"""Unit tests for OcrRepository history, migration 003, and FTS5 sync."""

from __future__ import annotations

from pdf_doc_manager.domain.enums import (
    FileSyncState,
    OcrMode,
    OcrQualityStatus,
    OcrStatus,
    PageOcrDecision,
    PdfType,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrPageExecutionResult,
    OcrQualityReport,
    OcrRunRecord,
    PageContent,
    TextQualityReport,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    OcrRepository,
)


def test_ocr_repository_history_and_fts_sync_no_duplicates(
    initialized_db: DatabaseManager,
) -> None:
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)
    ocr_repo = OcrRepository(initialized_db)

    folder_id = folder_repo.add_folder(WatchedFolder(path="C:/OcrRepoTest"))
    doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder_id,
            file_path="C:/OcrRepoTest/hybrid.pdf",
            folder_path="C:/OcrRepoTest",
            relative_path="hybrid.pdf",
            file_name="hybrid.pdf",
            file_size=5000,
            mtime_ns=999,
            sha256="b" * 64,
            file_sync_state=FileSyncState.READY,
            page_count=2,
            pdf_type=PdfType.HYBRID,
            doc_number="88/CV-BQLDA",
            summary="Công văn đề nghị thẩm định",
        ),
        pages=[
            PageContent(
                page_number=1,
                raw_text="Trang 1 văn bản gốc có sẵn chữ rõ ràng.",
                text_source=TextSource.PDF_TEXT,
            ),
            PageContent(
                page_number=2,
                raw_text="",
                text_source=TextSource.UNKNOWN,
            ),
        ],
    )

    run = OcrRunRecord(document_id=doc_id, mode=OcrMode.AUTO, engine_version="5.4.0")
    run_id = ocr_repo.create_run(run)

    native_q = TextQualityReport(
        status=TextQualityStatus.EMPTY,
        char_count=0,
        non_whitespace_char_count=0,
        word_count=0,
        abnormal_char_count=0,
        abnormal_char_ratio=0.0,
        replacement_char_count=0,
        alphanumeric_ratio=0.0,
        needs_ocr=True,
        score=0.0,
    )
    q_low = OcrQualityReport(
        status=OcrQualityStatus.LOW_QUALITY,
        char_count=10,
        non_whitespace_char_count=8,
        word_count=2,
        vietnamese_char_ratio=0.0,
        alphanumeric_ratio=0.8,
        abnormal_char_ratio=0.0,
        invalid_char_ratio=0.0,
        mean_confidence=0.45,
        score=0.35,
        needs_retry=True,
    )
    q_good = OcrQualityReport(
        status=OcrQualityStatus.GOOD,
        char_count=60,
        non_whitespace_char_count=50,
        word_count=11,
        vietnamese_char_ratio=0.1,
        alphanumeric_ratio=0.9,
        abnormal_char_ratio=0.0,
        invalid_char_ratio=0.0,
        mean_confidence=0.91,
        score=0.92,
        needs_retry=False,
    )

    # Save attempt 1 (inactive after retry) and attempt 2 (active)
    ocr_repo.save_page_attempt(
        doc_id,
        run_id,
        OcrPageExecutionResult(
            page_number=2,
            decision=PageOcrDecision.OCR_REQUIRED,
            native_quality=native_q,
            original_pdf_text="",
            final_text="mờ lỗi",
            text_source=TextSource.OCR,
            ocr_status=OcrStatus.SUCCESS,
            ocr_text="mờ lỗi",
            ocr_engine="tesseract",
            ocr_engine_version="5.4.0",
            language="vie+eng",
            dpi=300,
            mean_confidence=0.45,
            ocr_quality=q_low,
            attempt_number=1,
            is_active=False,
        ),
        mark_active=False,
    )
    ocr_repo.save_page_attempt(
        doc_id,
        run_id,
        OcrPageExecutionResult(
            page_number=2,
            decision=PageOcrDecision.OCR_REQUIRED,
            native_quality=native_q,
            original_pdf_text="",
            final_text="Phê duyệt nghiệm thu hoàn thành công trình.",
            text_source=TextSource.OCR,
            ocr_status=OcrStatus.SUCCESS,
            ocr_text="Phê duyệt nghiệm thu hoàn thành công trình.",
            ocr_engine="tesseract",
            ocr_engine_version="5.4.0",
            language="vie+eng",
            dpi=400,
            mean_confidence=0.91,
            ocr_quality=q_good,
            attempt_number=2,
            is_active=True,
        ),
        mark_active=True,
    )

    history = ocr_repo.list_page_history(doc_id, page_number=2)
    assert len(history) == 2
    assert history[0]["is_active"] == 0
    assert history[1]["is_active"] == 1

    # Selectively update page 2 in document_pages and sync FTS5
    doc_repo.apply_ocr_page_updates(
        doc_id,
        ocr_engine="tesseract",
        ocr_pages=[
            PageContent(
                page_number=2,
                raw_text="Phê duyệt nghiệm thu hoàn thành công trình.",
                text_source=TextSource.OCR,
                ocr_confidence=0.91,
            )
        ],
        needs_ocr=False,
    )

    pages = doc_repo.get_pages(doc_id)
    assert len(pages) == 2
    assert pages[0].text_source == TextSource.PDF_TEXT
    assert pages[1].text_source == TextSource.OCR

    # Both accented & unaccented OCR text AND existing metadata are searchable without duplicates
    assert doc_repo.search_fts("nghiệm thu hoàn thành") == [doc_id]
    assert doc_repo.search_fts("nghiem thu hoan thanh") == [doc_id]
    assert doc_repo.search_fts("88/CV-BQLDA") == [doc_id]

    with initialized_db.read_connection() as conn:
        fts_count = conn.execute(
            "SELECT count(*) FROM documents_fts WHERE document_id = ?",
            (doc_id,),
        ).fetchone()[0]
    assert fts_count == 1
