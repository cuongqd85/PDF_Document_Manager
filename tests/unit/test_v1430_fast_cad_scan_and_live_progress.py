"""Unit tests for v1.4.30 single-pass CAD scan speedup and real-time scan progress."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import PdfType, TextSource
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import (
    _MAX_BLOCK_RECTS_PER_PAGE,
    Pypdfium2Engine,
)
from pdf_doc_manager.ui.workers.job_manager import (
    BackgroundJobWorker,
    JobProgressSnapshot,
    JobRequest,
    JobType,
)
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def test_single_pass_scan_matches_metadata_and_releases_handle(tmp_path: Path) -> None:
    pdf_path = create_text_pdf(
        tmp_path / "single_pass.pdf",
        pages_text=[
            ["Cong van so 128/BQLDA-KT", "Ve viec tham dinh ho so"],
            ["Noi dung trang 2 chi tiet"],
            ["Noi nhan: Luu VT", "Ky ten Nguyen Van A"],
        ],
        title="Cong van 128",
    )
    eng = Pypdfium2Engine()
    info, pages = eng.inspect_and_extract_for_scan(pdf_path)

    assert info.page_count == 3
    assert info.pdf_type == PdfType.TEXT
    assert info.has_extractable_text is True
    assert info.metadata.get("Title") == "Cong van 128"
    assert info.metadata.get("scan_text_sampled") is None
    assert len(pages) == 3
    assert [p.page_number for p in pages] == [1, 2, 3]
    assert all(p.blocks == [] for p in pages)
    assert "128/BQLDA-KT" in pages[0].raw_text
    assert "Nguyen Van A" in pages[2].raw_text
    assert all(p.text_source == TextSource.PDF_TEXT for p in pages)

    # Ensure zero leaked Windows file handle
    pdf_path.unlink()
    assert not pdf_path.exists()


def test_single_pass_scan_samples_head_and_tail_for_large_books(tmp_path: Path) -> None:
    pages_text = [[f"Page {i} content of large feasibility report"] for i in range(1, 21)]
    pdf_path = create_text_pdf(tmp_path / "large_fs_book.pdf", pages_text=pages_text)

    eng = Pypdfium2Engine()
    info, pages = eng.inspect_and_extract_for_scan(
        pdf_path,
        max_full_pages=10,
        per_doc_time_budget_s=10.0,
    )

    assert info.page_count == 20
    assert info.pdf_type == PdfType.TEXT
    assert info.metadata.get("scan_text_sampled") == "1"
    extracted_nums = [p.page_number for p in pages]
    # Head (1..8) and tail (19..20) must always be preserved
    assert 1 in extracted_nums
    assert 8 in extracted_nums
    assert 19 in extracted_nums
    assert 20 in extracted_nums
    assert len(pages) < 20


def test_single_pass_scan_detects_scanned_pdf(tmp_path: Path) -> None:
    pdf_path = create_image_only_pdf(tmp_path / "scan_only.pdf", page_count=2)
    eng = Pypdfium2Engine()
    info, pages = eng.inspect_and_extract_for_scan(pdf_path)

    assert info.page_count == 2
    assert info.pdf_type == PdfType.SCANNED
    assert info.has_extractable_text is False
    assert len(pages) == 2


def test_cad_rect_cap_skips_quadratic_get_text_bounded() -> None:
    """When a CAD page reports > _MAX_BLOCK_RECTS_PER_PAGE rects, get_text_bounded must not run."""
    bounded_called = {"count": 0}

    class _FakeTextPage:
        def get_text_range(self) -> str:
            return "CAD LABEL 12345"

        def count_rects(self) -> int:
            return _MAX_BLOCK_RECTS_PER_PAGE + 5000

        def get_rect(self, _idx: int) -> tuple[float, float, float, float]:
            bounded_called["count"] += 1
            return (0.0, 0.0, 10.0, 10.0)

        def get_text_bounded(self, **_kwargs: Any) -> str:
            bounded_called["count"] += 1
            return "X"

        def close(self) -> None:
            pass

    class _FakePage:
        def get_width(self) -> float:
            return 38000.0

        def get_height(self) -> float:
            return 1191.0

        def get_textpage(self) -> _FakeTextPage:
            return _FakeTextPage()

        def close(self) -> None:
            pass

    class _FakeDoc:
        def get_page(self, _idx: int) -> _FakePage:
            return _FakePage()

    pc = Pypdfium2Engine._extract_page_content_from_doc(_FakeDoc(), 0, include_blocks=True)
    assert pc.raw_text == "CAD LABEL 12345"
    assert pc.blocks == []
    assert bounded_called["count"] == 0


def test_scan_service_emits_live_progress_and_supports_cancel(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    folder = tmp_path / "docs_batch"
    folder.mkdir()
    for idx in range(1, 6):
        create_text_pdf(folder / f"doc_{idx:02d}.pdf", pages_text=[[f"Van ban so {idx}/CV-BXD"]])

    events: list[dict[str, Any]] = []
    svc = ScanService(initialized_db)
    job = svc.scan_folder_path(folder, progress_callback=events.append)

    assert job.total_files == 5
    assert job.processed_files == 5
    assert job.new_files == 5

    stages = [e.get("stage") for e in events]
    assert "discovering" in stages
    assert "scanning" in stages
    scan_events = [e for e in events if e.get("stage") == "scanning"]
    completed_vals = [int(e.get("completed") or 0) for e in scan_events]
    assert max(completed_vals) == 5
    assert any(0 < v < 5 for v in completed_vals)

    # Verify cancellation during discovery stops immediately
    tok = CancellationToken()
    tok.cancel()
    cancelled_job = svc.scan_folder_path(
        folder,
        force_rescan=True,
        cancellation_token=tok,
    )
    assert cancelled_job.status.value == "CANCELLED"


def test_background_job_worker_scan_emits_nonzero_percent_before_finish(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    folder = tmp_path / "ui_scan_progress"
    folder.mkdir()
    for idx in range(1, 5):
        create_text_pdf(folder / f"vb_{idx}.pdf", pages_text=[[f"So {idx}/TB-UBND"]])

    snaps: list[tuple[int, int, int, bool, str]] = []
    req = JobRequest(
        job_type=JobType.SCAN_FOLDER,
        title="Quét thử tiến độ",
        folder_path=folder,
    )
    worker = BackgroundJobWorker(initialized_db, tmp_config, req)
    worker.progress_changed.connect(
        lambda s: snaps.append((s.percent, s.completed, s.total, s.finished, s.status_text))
    )
    worker.run()

    in_progress_percents = [pct for pct, _c, _t, fin, _txt in snaps if not fin]
    assert any(0 < pct < 100 for pct in in_progress_percents), f"Expected live progress before finish, got: {snaps}"
    assert snaps[-1][3] is True
    assert snaps[-1][0] == 100
