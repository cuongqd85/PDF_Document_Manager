"""Phase 2 OCR validation tests (both honest missing-Tesseract checks and real-Tesseract suite)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_doc_manager.application.ocr_validation import (
    OcrValidationRunner,
    format_validation_markdown,
)
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, OcrStatus
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from tests.fixtures.ocr_fixtures import create_validation_pdf_suite
from tests.integration.test_phase2_ocr_pipeline import _StubOcrEngine


def test_validation_runner_refuses_false_success_when_tesseract_missing(
    tmp_path: Path,
    tmp_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docs_dir = tmp_path / "validation_docs"
    suite = create_validation_pdf_suite(docs_dir)

    engine = TesseractOcrEngine(
        tesseract_cmd=str(tmp_path / "missing_tesseract.exe"),
        tessdata_dir=str(tmp_path / "missing_tessdata"),
    )
    monkeypatch.setattr("shutil.which", lambda _: None)
    monkeypatch.setattr(engine, "_resolve_executable", lambda: None)

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        runner = OcrValidationRunner(db, tmp_config, ocr_engine=engine)
        summary = runner.validate(docs_dir, mode=OcrMode.AUTO)

    assert summary.runtime_status.is_installed is False
    assert summary.runtime_status.is_ready is False
    assert summary.tsv_smoke_ok is False
    assert summary.real_ocr_executed is False
    assert summary.ready_for_phase3 is False
    assert summary.data_dir_outside_source is True
    assert summary.total_files == len(suite)
    assert len(summary.blocking_reasons) >= 1

    # All source PDFs remained completely untouched
    for rep in summary.files_reports:
        assert rep.integrity_check is not None
        assert rep.integrity_check.unchanged is True
        if rep.file_name == "01_good_text.pdf":
            assert rep.skipped_pages_count == 1
        else:
            assert rep.run_status == OcrStatus.ENGINE_UNAVAILABLE.value

    md = format_validation_markdown(summary)
    assert "Đủ điều kiện chuyển Phase 3: `False`" in md


def test_validation_runner_report_cache_hybrid_and_single_file_mode(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    docs_dir = tmp_path / "validation_stub_docs"
    suite = create_validation_pdf_suite(docs_dir)
    stub = _StubOcrEngine(fail_first_attempt=False, available=True)

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        runner = OcrValidationRunner(db, tmp_config, ocr_engine=stub)

        # Single-file validation on hybrid PDF
        single_summary = runner.validate(suite["hybrid"], mode=OcrMode.AUTO)
        assert single_summary.total_files == 1
        hybrid_rep = single_summary.files_reports[0]
        assert hybrid_rep.page_count == 2
        assert hybrid_rep.skipped_pages_count == 1  # Page 1 good text kept
        assert hybrid_rep.ocr_pages_count == 1      # Page 2 scanned OCR'd
        assert hybrid_rep.cache_hits_pass2 == 1     # Pass 2 hits cache
        assert hybrid_rep.integrity_check is not None
        assert hybrid_rep.integrity_check.unchanged is True

        # Full test suite validation
        folder_summary = runner.validate(docs_dir, mode=OcrMode.AUTO)
        assert folder_summary.total_files == len(suite)
        assert folder_summary.tsv_smoke_ok is True
        assert folder_summary.data_dir_outside_source is True
        assert all(
            r.integrity_check is not None and r.integrity_check.unchanged
            for r in folder_summary.files_reports
        )


@pytest.mark.real_tesseract
def test_real_tesseract_validation_suite_when_installed(
    tmp_path: Path,
    tmp_config: AppConfig,
) -> None:
    engine = TesseractOcrEngine(
        tesseract_cmd=tmp_config.ocr.tesseract_cmd,
        tessdata_dir=tmp_config.ocr.tessdata_dir,
    )
    status = engine.check_status()
    if not status.is_ready:
        pytest.skip(
            "Tesseract OCR 5 với vie.traineddata và eng.traineddata chưa được cài đặt trên máy."
        )

    docs_dir = tmp_path / "real_ocr_docs"
    create_validation_pdf_suite(docs_dir)

    with DatabaseManager(db_path=tmp_config.paths.db_path) as db:
        runner = OcrValidationRunner(db, tmp_config, ocr_engine=engine)
        summary = runner.validate(docs_dir, mode=OcrMode.AUTO, verify_cache=True)

    assert summary.tsv_smoke_ok is True
    assert summary.real_ocr_executed is True
    assert summary.ready_for_phase3 is True
    assert all(
        r.integrity_check is not None and r.integrity_check.unchanged
        for r in summary.files_reports
    )
