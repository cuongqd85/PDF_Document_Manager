"""Unit & integration-style tests for P0-A performance optimizations."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from pdf_doc_manager import constants
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, TextSource
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.pdf_factory import create_text_pdf


def test_clean_text_pdf_fast_path_skips_render_preprocess_and_ocr(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clean PDF_TEXT with valid doc_number & issue_date must run Fast Path (0 render, 0 preproc, 0 OCR)."""
    pdf_dir = tmp_path / "fast_path"
    pdf_dir.mkdir()
    # Intentionally omit issuer/summary perfection except inline summary so LOW_OR_MISSING_SUMMARY would previously trigger Header OCR
    pdf_path = create_text_pdf(
        pdf_dir / "clean_admin.pdf",
        [
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "Doc lap - Tu do - Hanh phuc",
                "So: 125/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "QUYET DINH phe duyet du an dau tu xay dung tuyen duong sat do thi.",
                "Kinh gui: Bo Xay dung; Ban Quan ly du an Duong sat.",
            ]
        ],
    )

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    calls = {"render": 0, "preprocess": 0, "ocr": 0, "check_status": 0}

    def forbid_render(*args, **kwargs):
        calls["render"] += 1
        raise AssertionError("render_page_image must not be called on clean PDF_TEXT Fast Path")

    def forbid_preprocess(*args, **kwargs):
        calls["preprocess"] += 1
        raise AssertionError("preprocess must not be called on clean PDF_TEXT Fast Path")

    def forbid_ocr(*args, **kwargs):
        calls["ocr"] += 1
        raise AssertionError("ocr_image must not be called on clean PDF_TEXT Fast Path")

    def forbid_status(*args, **kwargs):
        calls["check_status"] += 1
        raise AssertionError("check_status must not be called on clean PDF_TEXT Fast Path")

    monkeypatch.setattr(Pypdfium2Engine, "render_page_image", forbid_render)
    monkeypatch.setattr(ImagePreprocessor, "preprocess", forbid_preprocess)
    monkeypatch.setattr(ImagePreprocessor, "preprocess_bgr", forbid_preprocess)
    monkeypatch.setattr(TesseractOcrEngine, "ocr_image", forbid_ocr)
    monkeypatch.setattr(TesseractOcrEngine, "check_status", forbid_status)

    ext_svc = ExtractionService(initialized_db)
    res, ocr_run = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ocr_mode=OcrMode.AUTO,
    )

    assert ocr_run is None
    assert calls == {"render": 0, "preprocess": 0, "ocr": 0, "check_status": 0}
    assert res.doc_number_normalized == "125/QĐ-UBND"
    assert res.issue_date == "2026-05-15"
    assert res.doc_type == "Quyết định"
    assert "HÀ NỘI" in (res.issuer_name or "").upper()


def test_text_pdf_with_blank_header_or_header_annot_still_triggers_header_ocr(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fast Path must NOT suppress OCR when PDF_TEXT has missing/blank header number or header annotations."""
    from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import HeaderOcrAnalyzer
    from pdf_doc_manager.infrastructure.extraction.pipeline import (
        AdminDocumentExtractionPipeline,
    )
    from pdf_doc_manager.domain.models import PageContent

    # Case 1: Clean PDF_TEXT with header annotations (like Cam Ly signed PDF)
    p1 = PageContent(
        page_number=1,
        raw_text=(
            "ỦY BAN NHÂN DÂN XÃ CẨM LÝ\n"
            "Số: /TB-UBND\n"
            "Cẩm Lý, ngày 12 tháng 11 năm 2026\n"
            "THÔNG BÁO\n"
            "Về việc giải phóng mặt bằng.\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    res1 = AdminDocumentExtractionPipeline().extract([p1], tmp_path / "annot.pdf")
    should1, reasons1 = HeaderOcrAnalyzer.should_run_header_ocr(
        p1,
        res1,
        has_signatures_or_annots=True,
        annot_info={"signature_count": 3, "annot_count": 1, "header_annot_count": 1},
    )
    assert should1 is True
    assert "PDF_HAS_HEADER_ANNOTATIONS" in reasons1

    # Case 2: Clean PDF_TEXT with valid number & date and ONLY footer digital signature (0 header annots)
    p2 = PageContent(
        page_number=1,
        raw_text=(
            "ỦY BAN NHÂN DÂN TỈNH BẮC NINH\n"
            "Số: 125/QĐ-UBND\n"
            "Bắc Ninh, ngày 15 tháng 05 năm 2026\n"
            "QUYẾT ĐỊNH\n"
            "Về việc phê duyệt kế hoạch sử dụng đất năm 2026.\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    res2 = AdminDocumentExtractionPipeline().extract([p2], tmp_path / "footer_sig_only.pdf")
    should2, reasons2 = HeaderOcrAnalyzer.should_run_header_ocr(
        p2,
        res2,
        has_signatures_or_annots=True,
        annot_info={"signature_count": 1, "annot_count": 0, "header_annot_count": 0},
    )
    assert should2 is False
    assert reasons2 == []


def test_unchanged_document_skips_reextraction_and_honors_changes_locks_and_force(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unchanged SHA-256 + pipeline version skips extraction & DB/FTS writes; changes/force re-run keeping locks."""
    pdf_dir = tmp_path / "skip_test"
    pdf_dir.mkdir()
    pdf_path = create_text_pdf(
        pdf_dir / "doc_a.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "So: 100/CV-UBND",
                "Bac Ninh, ngay 01 thang 06 nam 2026",
                "V/v trien khai ke hoach",
                "Kinh gui: So Tai chinh.",
            ]
        ],
    )

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None
    doc_id = doc.id

    ext_svc = ExtractionService(initialized_db)
    first_res, _ = ext_svc.extract_document_with_main_doc_ocr(
        doc_id, ocr_config=tmp_config.ocr, ocr_mode=OcrMode.AUTO
    )
    assert first_res.doc_number_normalized == "100/CV-UBND"

    # Edit & lock a field -> still keeps metadata up to date
    doc_repo.edit_field(doc_id, "doc_number", "100/CV-LOCKED", lock=True)

    # 1. Second run on identical file + version: must NOT call upsert_document, _sync_fts_in_tx, inspect_document, or render
    counts = {"upsert": 0, "fts": 0, "inspect": 0, "render": 0, "extract": 0}
    orig_upsert = DocumentRepository.upsert_document
    orig_fts = DocumentRepository._sync_fts_in_tx
    orig_inspect = Pypdfium2Engine.inspect_document
    orig_extract = ext_svc.pipeline.extract

    def count_upsert(self_r, *a, **kw):
        counts["upsert"] += 1
        return orig_upsert(self_r, *a, **kw)

    def count_fts(self_r, *a, **kw):
        counts["fts"] += 1
        return orig_fts(self_r, *a, **kw)

    def count_inspect(self_p, *a, **kw):
        counts["inspect"] += 1
        return orig_inspect(self_p, *a, **kw)

    def count_extract(*a, **kw):
        counts["extract"] += 1
        return orig_extract(*a, **kw)

    monkeypatch.setattr(DocumentRepository, "upsert_document", count_upsert)
    monkeypatch.setattr(DocumentRepository, "_sync_fts_in_tx", count_fts)
    monkeypatch.setattr(Pypdfium2Engine, "inspect_document", count_inspect)
    monkeypatch.setattr(ext_svc.pipeline, "extract", count_extract)

    skipped_res, skipped_run = ext_svc.extract_document_with_main_doc_ocr(
        doc_id, ocr_config=tmp_config.ocr, ocr_mode=OcrMode.AUTO
    )
    assert skipped_run is None
    assert skipped_res.doc_number == "100/CV-LOCKED"
    assert counts == {"upsert": 0, "fts": 0, "inspect": 0, "render": 0, "extract": 0}

    # 2. force_reextract=True runs extraction while strictly preserving LOCKED field
    forced_res, _ = ext_svc.extract_document_with_main_doc_ocr(
        doc_id,
        ocr_config=tmp_config.ocr,
        ocr_mode=OcrMode.AUTO,
        force_reextract=True,
    )
    assert counts["extract"] == 1
    assert counts["upsert"] == 1
    after_force = doc_repo.get_by_id(doc_id)
    assert after_force is not None
    assert after_force.doc_number == "100/CV-LOCKED"

    # 3. mark_needs_reextract triggers next incremental run
    counts["extract"] = 0
    counts["upsert"] = 0
    monkeypatch.setattr(DocumentRepository, "upsert_document", orig_upsert)
    ext_svc.mark_needs_reextract(doc_id)
    monkeypatch.setattr(DocumentRepository, "upsert_document", count_upsert)
    ext_svc.extract_document_with_main_doc_ocr(
        doc_id, ocr_config=tmp_config.ocr, ocr_mode=OcrMode.AUTO
    )
    assert counts["extract"] == 1
    assert counts["upsert"] == 1

    # 4. Pipeline version bump invalidates skip cache cleanly
    counts["extract"] = 0
    monkeypatch.setattr(
        "pdf_doc_manager.application.extraction_service.EXTRACTION_PIPELINE_VERSION",
        f"{constants.EXTRACTION_PIPELINE_VERSION}-next",
    )
    ext_svc.extract_document_with_main_doc_ocr(
        doc_id, ocr_config=tmp_config.ocr, ocr_mode=OcrMode.AUTO
    )
    assert counts["extract"] == 1

    # Restore original pipeline version -> now changing source PDF content invalidates SHA-256
    monkeypatch.undo()
    pdf_path2 = create_text_pdf(
        pdf_dir / "doc_a.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "So: 101/CV-UBND",
                "Bac Ninh, ngay 02 thang 06 nam 2026",
                "V/v thay doi noi dung van ban",
                "Kinh gui: So Tai chinh.",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(pdf_dir)
    res_changed, _ = ext_svc.extract_document_with_main_doc_ocr(
        doc_id, ocr_config=tmp_config.ocr, ocr_mode=OcrMode.AUTO
    )
    # Lock on doc_number is still preserved, while issue_date updated cleanly from new PDF
    assert res_changed.issue_date == "2026-06-02"
    final_doc = doc_repo.get_by_id(doc_id)
    assert final_doc is not None
    assert final_doc.doc_number == "100/CV-LOCKED"


def test_tesseract_global_status_cache_is_thread_safe_across_instances(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Across multiple TesseractOcrEngine instances and threads, --version/--list-langs run only once."""
    fake_exe = tmp_path / "tesseract.exe"
    fake_exe.write_bytes(b"stub")
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "vie.traineddata").write_bytes(b"vie")
    (tessdata / "eng.traineddata").write_bytes(b"eng")

    TesseractOcrEngine.clear_status_cache()
    spawn_counts = {"version": 0, "list_langs": 0}

    def fake_global_run(args, *, input_bytes=None, timeout=30):
        if "--version" in args:
            spawn_counts["version"] += 1
            return subprocess.CompletedProcess(args, 0, b"tesseract 5.5.3\n", b"")
        if "--list-langs" in args:
            spawn_counts["list_langs"] += 1
            return subprocess.CompletedProcess(
                args, 0, b"List of available languages (2):\neng\nvie\n", b""
            )
        raise AssertionError(f"Unexpected args: {args}")

    monkeypatch.setattr(TesseractOcrEngine, "_run_subprocess", staticmethod(fake_global_run))

    engines = [
        TesseractOcrEngine(tesseract_cmd=str(fake_exe), tessdata_dir=str(tessdata))
        for _ in range(8)
    ]

    def _check(idx: int):
        st = engines[idx % len(engines)].check_status()
        assert st.is_ready is True
        assert st.version == "5.5.3"
        # Mutate returned list to confirm callers receive an isolated copy
        st.available_languages.append("mutated_test")
        return st

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_check, range(24)))

    assert len(results) == 24
    assert spawn_counts == {"version": 1, "list_langs": 1}

    # Verify cached entry was not polluted by caller mutation
    fresh = TesseractOcrEngine(
        tesseract_cmd=str(fake_exe), tessdata_dir=str(tessdata)
    ).check_status()
    assert "mutated_test" not in fresh.available_languages

    TesseractOcrEngine.clear_status_cache()
