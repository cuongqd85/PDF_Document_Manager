"""Unit & integration tests for P0-C database, FTS5/quick search, batching & OCR cache optimizations."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, OcrStatus, TextSource
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
    PageTextBlock,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    OcrRepository,
)
from pdf_doc_manager.infrastructure.export.excel_exporter import OpenPyxlExcelExporter
from pdf_doc_manager.infrastructure.ocr.cache import OcrCacheManager
from pdf_doc_manager.infrastructure.ocr.pipeline import PdfOcrPipeline
from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


class _FakeOcrEngine:
    """Fast deterministic OCR engine double that records ocr_image invocations."""

    def __init__(self) -> None:
        self.calls = 0

    @property
    def engine_name(self) -> str:
        return "tesseract"

    def check_status(self) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name="tesseract",
            is_installed=True,
            is_ready=True,
            version="5.5.3",
            available_languages=["vie", "eng"],
            has_vie=True,
            has_eng=True,
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return True

    def ocr_image(
        self,
        image_bytes: bytes,
        page_number: int = 1,
        language: str = "vie+eng",
    ) -> OcrPageResult:
        self.calls += 1
        return OcrPageResult(
            page_number=page_number,
            text=(
                "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
                "Số: 8291/UBND-KTN\n"
                "V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án.\n"
                "Người ký: Nguyễn Trung Trực"
            ),
            mean_confidence=0.92,
            blocks=[PageTextBlock(text="8291/UBND-KTN", confidence=0.92)],
            engine_name="tesseract",
            engine_version="5.5.3",
            language=language,
            status=OcrStatus.SUCCESS,
        )


def test_p0c_search_fts_with_snippets_eliminates_n_plus_1_queries(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    folder = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="P0C_N1")
    )
    assert folder.id is not None
    repo = DocumentRepository(initialized_db)

    for i in range(40):
        doc = DocumentRecord(
            folder_id=folder.id,
            file_path=str(tmp_path / f"doc_{i:02d}.pdf"),
            folder_path=str(tmp_path),
            relative_path=f"doc_{i:02d}.pdf",
            file_name=f"doc_{i:02d}.pdf",
            file_size=1024 + i,
            mtime_ns=100 + i,
            sha256=f"{i:064x}",
            doc_number=f"{100 + i}/UBND-KTN",
            doc_number_normalized=f"{100 + i}/UBND-KTN",
            doc_type="Công văn",
            summary="Triển khai công tác địa phương",
        )
        # Put target phrase specifically on page 2 for odd indices, page 1 for even
        if i % 2 == 1:
            pages = [
                PageContent(1, "Trang bìa văn bản hành chính", text_source=TextSource.PDF_TEXT),
                PageContent(2, "Nội dung giải phóng mặt bằng tuyến đường sắt", text_source=TextSource.PDF_TEXT),
                PageContent(3, "Phụ lục đính kèm", text_source=TextSource.PDF_TEXT),
            ]
        else:
            pages = [
                PageContent(1, "V/v giải phóng mặt bằng dự án cầu", text_source=TextSource.PDF_TEXT),
                PageContent(2, "Chi tiết thực hiện", text_source=TextSource.PDF_TEXT),
            ]
        repo.upsert_document(doc, pages=pages)

    executed_sql: list[str] = []
    with initialized_db.read_connection() as conn:
        conn.set_trace_callback(executed_sql.append)
        try:
            hits = repo.search_fts_with_snippets("giai phong mat bang", limit=50)
        finally:
            conn.set_trace_callback(None)

    assert len(hits) == 40
    # Exclude SQLite internal FTS5 shadow-table statements/comments emitted inside MATCH/snippet()
    app_queries = [
        s
        for s in executed_sql
        if "documents_fts_" not in s and not s.lstrip().startswith("--")
    ]
    page_queries = [s for s in app_queries if "FROM document_pages" in s]
    # Strictly 2 application SQL queries (1 FTS5 query + 1 batched document_pages lookup)
    assert len(page_queries) == 1, f"Expected 1 batched page query, got {len(page_queries)}"
    assert len(app_queries) <= 2, f"Expected <= 2 app SQL queries, got {len(app_queries)}: {app_queries}"

    for hit in hits:
        doc_name = hit["document"].file_name
        idx = int(doc_name.removeprefix("doc_").removesuffix(".pdf"))
        expected_page = 2 if idx % 2 == 1 else 1
        assert hit["matched_page"] == expected_page


def test_p0c_quick_search_variants_and_no_document_pages_scan(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    folder = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="P0C_Quick")
    )
    assert folder.id is not None
    repo = DocumentRepository(initialized_db)

    id1 = repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(tmp_path / "cam_ly_thong_bao.pdf"),
            folder_path=str(tmp_path),
            relative_path="cam_ly_thong_bao.pdf",
            file_name="cam_ly_thong_bao.pdf",
            file_size=2000,
            mtime_ns=1,
            sha256="a" * 64,
            doc_number="59 /TB-UBND",
            doc_number_normalized="59/TB-UBND",
            doc_type="Thông báo",
            issuer_name="ỦY BAN NHÂN DÂN XÃ CẨM LÝ",
            signer_name="Phạm Trí Nam",
            summary="Thông báo thu hồi đất phục vụ dự án",
        ),
        pages=[
            PageContent(1, "Trang 1 thông báo hành chính", text_source=TextSource.PDF_TEXT),
            PageContent(2, "Khu vực thu hồi đất tại xã Cẩm Lý", text_source=TextSource.PDF_TEXT),
        ],
    )
    id2 = repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(tmp_path / "bac_ninh_8291.pdf"),
            folder_path=str(tmp_path),
            relative_path="bac_ninh_8291.pdf",
            file_name="bac_ninh_8291.pdf",
            file_size=3000,
            mtime_ns=2,
            sha256="b" * 64,
            doc_number="8291/UBND-KTN",
            doc_number_normalized="8291/UBND-KTN",
            doc_type="Công văn",
            issuer_name="Ủy ban nhân dân tỉnh Bắc Ninh",
            signer_name="Nguyễn Trung Trực",
            summary="V/v khẩn trương hoàn thành GPMB",
        ),
        pages=[
            PageContent(1, "Công văn số 8291/UBND-KTN", text_source=TextSource.OCR, ocr_confidence=0.90),
            PageContent(2, "Chi tiết giải phóng mặt bằng cầu đường sắt", text_source=TextSource.OCR, ocr_confidence=0.90),
        ],
    )

    executed_sql: list[str] = []
    with initialized_db.read_connection() as conn:
        conn.set_trace_callback(executed_sql.append)
        try:
            for q in ("59/TB-UBND", "59 /TB-UBND", "59 / TB-UBND", "59TBUBND", "cam_ly_thong_bao"):
                recs, total = repo.query_documents({"quick_search": q})
                assert total == 1 and recs[0].id == id1, f"Failed quick_search='{q}'"

            for q in (
                "8291/UBND-KTN",
                "8291 / UBND-KTN",
                "8291UBNDKTN",
                "giai phong mat bang",
                "Giải phóng mặt bằng",
                "Nguyễn Trung Trực",
            ):
                recs, total = repo.query_documents({"quick_search": q})
                assert total == 1 and recs[0].id == id2, f"Failed quick_search='{q}'"
        finally:
            conn.set_trace_callback(None)

    assert all("FROM document_pages" not in sql for sql in executed_sql), (
        f"quick_search must not scan document_pages: {executed_sql}"
    )

    # Simulate a legacy FTS row without '59TBUBND' indexed in documents_fts
    with initialized_db.transaction() as conn:
        conn.execute(
            "UPDATE documents_fts SET doc_number = ? WHERE document_id = ?",
            ("59/TB-UBND", id1),
        )
    recs, total = repo.query_documents({"quick_search": "59TBUBND"})
    assert total == 1 and recs[0].id == id1


def test_p0c_ocr_cache_hits_before_render_and_preprocess(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_path = create_image_only_pdf(tmp_path / "scanned_page.pdf", page_count=1)
    pdf_engine = Pypdfium2Engine()
    ocr_engine = _FakeOcrEngine()
    preprocessor = ImagePreprocessor()
    cache_mgr = OcrCacheManager(OcrRepository(initialized_db))

    counts = {"render": 0, "preprocess": 0}
    orig_render_bgr = Pypdfium2Engine.render_page_bgr
    orig_prep_bgr = ImagePreprocessor.preprocess_bgr

    def counted_render_bgr(self, fp: Path, page_number: int, dpi: int = 300):
        counts["render"] += 1
        return orig_render_bgr(self, fp, page_number, dpi=dpi)

    def counted_prep_bgr(self, bgr, *, override_profile=None):
        counts["preprocess"] += 1
        return orig_prep_bgr(self, bgr, override_profile=override_profile)

    monkeypatch.setattr(Pypdfium2Engine, "render_page_bgr", counted_render_bgr)
    monkeypatch.setattr(ImagePreprocessor, "preprocess_bgr", counted_prep_bgr)

    pipeline = PdfOcrPipeline(
        pdf_engine=pdf_engine,
        ocr_engine=ocr_engine,
        ocr_config=tmp_config.ocr,
        preprocessor=preprocessor,
        cache_manager=cache_mgr,
    )

    # Run 1: cold cache -> 1 render, 1 preprocess, 1 OCR
    _, att1 = pipeline.process_document(pdf_path, file_sha256="1" * 64, mode=OcrMode.AUTO)
    assert len(att1) == 1
    assert att1[0].ocr_status == OcrStatus.SUCCESS
    assert counts == {"render": 1, "preprocess": 1}
    assert ocr_engine.calls == 1

    # Run 2: warm cache -> pre-render lookup hits! 0 render, 0 preprocess, 0 OCR
    _, att2 = pipeline.process_document(pdf_path, file_sha256="1" * 64, mode=OcrMode.AUTO)
    assert len(att2) == 1
    assert att2[0].ocr_status == OcrStatus.CACHE_HIT
    assert att2[0].from_cache is True
    assert "8291/UBND-KTN" in att2[0].final_text
    assert counts == {"render": 1, "preprocess": 1}
    assert ocr_engine.calls == 1

    # Run 3: changed SHA-256 -> cache miss, re-renders cleanly
    _, att3 = pipeline.process_document(pdf_path, file_sha256="2" * 64, mode=OcrMode.AUTO)
    assert att3[0].ocr_status == OcrStatus.SUCCESS
    assert counts == {"render": 2, "preprocess": 2}
    assert ocr_engine.calls == 2

    # Run 4: changed DPI on same SHA -> cache miss, re-renders cleanly
    tmp_config.ocr.default_dpi = 250
    _, att4 = pipeline.process_document(pdf_path, file_sha256="1" * 64, mode=OcrMode.AUTO)
    assert att4[0].ocr_status == OcrStatus.SUCCESS
    assert counts == {"render": 3, "preprocess": 3}
    assert ocr_engine.calls == 3


def test_p0c_batch_scan_and_extract_single_fts_sync_and_integrity(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf_dir = tmp_path / "batch_folder"
    pdf_dir.mkdir()
    for i in range(10):
        create_text_pdf(
            pdf_dir / f"cv_{i:02d}.pdf",
            [
                [
                    "UY BAN NHAN DAN TINH BAC NINH",
                    "CONG HOA XA HOI CHU NGHIA VIET NAM",
                    "Doc lap - Tu do - Hanh phuc",
                    f"So: {200 + i}/UBND-KTN",
                    "Bac Ninh, ngay 20 thang 08 nam 2026",
                    f"CONG VAN V/v giai phong mat bang du an so {i}.",
                    "Kinh gui: So Tai nguyen va Moi truong.",
                ]
            ],
        )

    fts_sync_calls = 0
    orig_sync_fts = DocumentRepository._sync_fts_in_tx

    def counted_sync_fts(self, conn, document_id: int) -> None:
        nonlocal fts_sync_calls
        fts_sync_calls += 1
        return orig_sync_fts(self, conn, document_id)

    monkeypatch.setattr(DocumentRepository, "_sync_fts_in_tx", counted_sync_fts)

    scan_svc = ScanService(initialized_db)
    job = scan_svc.scan_folder_path(
        pdf_dir, defer_fts_sync=True, batch_commit_size=4
    )
    assert job.new_files == 10
    assert fts_sync_calls == 0

    fld = FolderRepository(initialized_db).get_by_path(str(pdf_dir.resolve()))
    assert fld is not None and fld.id is not None

    ext_svc = ExtractionService(initialized_db)
    outcomes = ext_svc.extract_folder(
        fld.id, auto_ocr_main=True, ocr_config=tmp_config.ocr
    )
    assert len(outcomes) == 10
    # Strictly 1 FTS5 sync per document (10 total instead of 20)
    assert fts_sync_calls == 10

    ok, messages = initialized_db.check_integrity()
    assert ok is True and messages == ["ok"]

    # Verify search + User Edit/LOCK + Excel Export all remain intact
    repo = DocumentRepository(initialized_db)
    recs, total = repo.query_documents({"quick_search": "205/UBND-KTN"})
    assert total == 1
    target_doc = recs[0]
    assert target_doc.id is not None
    assert repo.search_fts_with_snippets("giai phong mat bang du an so 5", limit=10) != []

    repo.edit_field(target_doc.id, "summary", "Nội dung đã khóa thủ công", lock=True)
    ext_svc.extract_document(target_doc.id, force_reextract=True)
    reloaded = repo.get_by_id(target_doc.id)
    assert reloaded is not None
    assert reloaded.summary == "Nội dung đã khóa thủ công"
    assert "summary" in reloaded.locked_fields

    out_xlsx = tmp_path / "export_p0c.xlsx"
    all_docs, _ = repo.query_documents({}, page=1, page_size=50)
    exported = OpenPyxlExcelExporter().export(all_docs, out_xlsx)
    assert exported.is_file()
