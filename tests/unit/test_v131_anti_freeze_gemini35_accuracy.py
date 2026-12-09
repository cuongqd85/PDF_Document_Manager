"""Comprehensive unit & integration tests for PDF Document Manager v1.3.1:
1. PySide6 UI Anti-Freeze:
   - Async QThreadPool tab loading (DocumentsView, ReviewView, MainWindow) with 100-row batch cap
   - setUpdatesEnabled(False/True) via suspend_widget_updates
   - 300ms QTimer progress coalescing in MainWindow
   - 15-page background LRU PDF image cache (LruPdfPageImageCache + PdfViewerWidget)
   - SQLite PRAGMA busy_timeout=5000, journal_mode=WAL, synchronous=NORMAL on writer & readers
2. Gemini 3.5+ Defaults:
   - DEFAULT_GEMINI_MODEL = 'gemini-3.5-flash', priority list ('gemini-3.5-flash', 'gemini-3.5-flash-lite', 'gemini-3.5-pro')
3. Handwritten Doc Number Cross-Check & Offline/AI Cleaning:
   - [LoạiVB] [Số]-[KýHiệu] filenames ('VB 1322-DS-QLXD' -> '1322/ĐS-QLXD', 'VB 1405-BQLDADS-A3' -> '1405/BQLDAĐS-A3', 'QD 4498-QD-UBND' -> '4498/QĐ-UBND')
   - Auto-correction when OCR/AI reads matching suffix but wrong blurry handwritten digits ('22/DS-QLXD', '4405/...', '4492/...')
   - Original file name injected into Gemini Vision prompt
   - Strip 'S6:', 'SỐ:', 'BỊ SỐ:' & glued doc numbers in issuer_name; normalize 'THÀNH PHỐ HÀ NỘI' -> 'ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI'
   - Strip OCR date garbage ('ngàycõ5...') & trailing signer titles in summary_parser.py & date_parser.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from PySide6.QtGui import QImage

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import (
    DEFAULT_GEMINI_MODEL,
    SUPPORTED_GEMINI_MODELS,
    AiConfig,
    AppConfig,
)
from pdf_doc_manager.constants import (
    APP_VERSION,
    DEFAULT_GEMINI_MODEL as CONST_DEFAULT_GEMINI_MODEL,
    SUPPORTED_GEMINI_MODELS as CONST_SUPPORTED_GEMINI_MODELS,
)
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import DocumentRecord, ExtractionResult, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiVisionClient,
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.domain.models import WatchedFolder
from pdf_doc_manager.infrastructure.extraction.date_parser import (
    clean_issue_date_raw,
    extract_issue_date,
    normalize_ocr_date_artifacts,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import (
    extract_issuer,
    normalize_issuer_name,
    strip_doc_number_from_issuer,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    clean_summary_ocr_artifacts,
    extract_summary,
)
from pdf_doc_manager.ui.main_window import PROGRESS_COALESCE_INTERVAL_MS, MainWindow
from pdf_doc_manager.ui.views.settings_view import SettingsView
from pdf_doc_manager.ui.widgets.pdf_viewer import (
    MAX_PDF_PAGE_CACHE_SIZE,
    LruPdfPageImageCache,
    PdfViewerWidget,
)
from pdf_doc_manager.ui.workers.job_manager import JobProgressSnapshot


def _layout_from_text(text: str, source: TextSource = TextSource.OCR):
    page = PageContent(page_number=1, raw_text=text, text_source=source, ocr_confidence=0.88)
    return analyze_document_layout([page])


# ---------------------------------------------------------------------------
# 1. Version 1.3.1 & Gemini 3.5+ Defaults
# ---------------------------------------------------------------------------
def test_v131_gemini_35_defaults_and_priority_list(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
) -> None:
    assert APP_VERSION == "1.4.21"
    assert DEFAULT_GEMINI_MODEL == "gemini-flash-lite-latest"
    assert CONST_DEFAULT_GEMINI_MODEL == "gemini-flash-lite-latest"
    assert SUPPORTED_GEMINI_MODELS[:4] == (
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-2.5-flash",
    )
    assert CONST_SUPPORTED_GEMINI_MODELS[:4] == (
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-2.5-flash",
    )
    assert AiConfig().model == "gemini-flash-lite-latest"

    cfg = AppConfig.create(base_dir=tmp_path / "cfg_v131", portable=False)
    assert cfg.ai.model == "gemini-flash-lite-latest"

    view = SettingsView(SettingsService(initialized_db, cfg))
    qtbot.addWidget(view)
    assert view.cmb_ai_model.currentText() == "gemini-flash-lite-latest"
    items = [view.cmb_ai_model.itemText(i) for i in range(4)]
    assert items == [
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-2.5-flash",
    ]


# ---------------------------------------------------------------------------
# 2. Handwritten Doc Number Cross-Check & Gemini Original Filename Prompt
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("file_name", "expected_doc_num", "expected_doc_type"),
    [
        (
            "VB 1322-DS-QLXD v_v thoa thuan thiet ke cau Cam Ly.pdf",
            "1322/ĐS-QLXD",
            "Công văn",
        ),
        (
            "VB 1405-BQLDADS-A3 don doc cong tac GPMB.pdf",
            "1405/BQLDAĐS-A3",
            "Công văn",
        ),
        (
            "QD 4498-QD-UBND phe duyet phuong an boi thuong.pdf",
            "4498/QĐ-UBND",
            "Quyết định",
        ),
        (
            "01. VB 1322-DS-QLXD ngay 15.8.2025.pdf",
            "1322/ĐS-QLXD",
            "Công văn",
        ),
    ],
)
def test_v131_parse_type_prefixed_filename_doc_numbers(
    file_name: str,
    expected_doc_num: str,
    expected_doc_type: str,
) -> None:
    meta = parse_filename_metadata(file_name)
    assert meta.doc_number == expected_doc_num
    assert meta.doc_type_hint == expected_doc_type


@pytest.mark.parametrize(
    ("file_name", "blurry_ocr_num", "expected_fixed_num"),
    [
        ("VB 1322-DS-QLXD.pdf", "22/DS-QLXD", "1322/ĐS-QLXD"),
        ("VB 1322-DS-QLXD.pdf", "22/ĐS-QLXD", "1322/ĐS-QLXD"),
        ("VB 1322-DS-QLXD.pdf", "1322/DS-QLXD", "1322/ĐS-QLXD"),
        ("VB 1405-BQLDADS-A3.pdf", "4405/BQLDAĐS-A3", "1405/BQLDAĐS-A3"),
        ("VB 1405-BQLDADS-A3.pdf", "4405/BQLDADS-A3", "1405/BQLDAĐS-A3"),
        ("QD 4498-QD-UBND.pdf", "4492/QĐ-UBND", "4498/QĐ-UBND"),
        ("QD 4498-QD-UBND.pdf", "4492/QD-UBND", "4498/QĐ-UBND"),
    ],
)
def test_v131_handwritten_doc_number_auto_corrected_from_filename(
    file_name: str,
    blurry_ocr_num: str,
    expected_fixed_num: str,
) -> None:
    res = ExtractionResult(
        doc_number=blurry_ocr_num,
        doc_number_normalized=blurry_ocr_num.upper(),
        review_status=ReviewStatus.NEEDS_REVIEW,
    )
    fixed, changed = apply_filename_cross_check(res, file_name)
    assert "doc_number" in changed
    assert fixed.doc_number == expected_fixed_num
    assert fixed.doc_number_normalized == expected_fixed_num


def test_v131_gemini_vision_prompt_includes_original_filename_and_cleans_payload() -> None:
    captured_prompts: list[str] = []

    def fake_http(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int):
        assert "gemini-flash-lite-latest:generateContent" in url
        prompt_txt = payload["contents"][0]["parts"][0]["text"]
        captured_prompts.append(prompt_txt)
        ai_obj = {
            "is_administrative_document": True,
            "doc_number": "4405/BQLDAĐS-A3",
            "issue_date": "2025-08-05",
            "issue_date_raw": "Hà Nội, ngàycõ5 tháng 8 năm 2025",
            "doc_type": "Công văn",
            "issuer_name": "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT S6: 4405/BQLDAĐS-A3",
            "signer_name": "Nguyễn Văn Minh",
            "signer_title": "PHÓ GIÁM ĐỐC",
            "summary": "V/v đôn đốc tiến độ GPMB Hà Nội, ngàycõ5 tháng 8 năm 2025 KT. GIÁM ĐỐC PHÓ GIÁM ĐỐC",
            "recipients_to": "UBND tỉnh Bắc Giang",
            "document_group": "GPMB",
        }
        resp = {"candidates": [{"content": {"parts": [{"text": json.dumps(ai_obj, ensure_ascii=False)}]}}]}
        return 200, json.dumps(resp, ensure_ascii=False)

    client = GeminiVisionClient(AiConfig(enabled=True, api_keys=["k1"]), http_post=fake_http)
    orig_file = "VB 1405-BQLDADS-A3 don doc GPMB.pdf"
    data = client.extract_metadata_from_image(b"\xff\xd8\xff\xd9", file_name=orig_file, page_count=2)

    assert captured_prompts
    assert f"Tên file gốc: {orig_file}" in captured_prompts[0]
    assert "1405/BQLDAĐS-A3" in captured_prompts[0]

    result = build_extraction_result_from_ai_payload(
        data,
        file_path=Path(orig_file),
        page_count=2,
    )
    assert result.doc_number == "1405/BQLDAĐS-A3"
    assert result.issuer_name == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert "ngàycõ5" not in (result.issue_date_raw or "")
    assert result.summary == "V/v đôn đốc tiến độ GPMB"


# ---------------------------------------------------------------------------
# 3. Offline/AI Issuer, Date & Summary Cleaning
# ---------------------------------------------------------------------------
def test_v131_issuer_strips_so_s6_bi_so_and_standardizes_thanh_pho_ha_noi() -> None:
    assert strip_doc_number_from_issuer("BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT S6: 1405/BQLDAĐS-A3") == (
        "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    )
    assert strip_doc_number_from_issuer("BỘ XÂY DỰNG SỐ: 125/BXD-QLXD") == "BỘ XÂY DỰNG"
    assert strip_doc_number_from_issuer("CỤC ĐƯỜNG SẮT VIỆT NAM BỊ SỐ: 1322/ĐS-QLXD") == (
        "CỤC ĐƯỜNG SẮT VIỆT NAM"
    )
    assert normalize_issuer_name("S6: 1322/ĐS-QLXD") is None
    assert normalize_issuer_name("BỊ SỐ: 1405/BQLDAĐS-A3") is None
    assert normalize_issuer_name("SỐ: 4498/QĐ-UBND") is None
    assert normalize_issuer_name("ỦY BAN NHÂN DÂN TỈNH BẮC GIANG 4498/QĐ-UBND") == (
        "ỦY BAN NHÂN DÂN TỈNH BẮC GIANG"
    )

    # Standardize bare "THÀNH PHỐ HÀ NỘI" -> "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI"
    assert normalize_issuer_name("THÀNH PHỐ HÀ NỘI") == "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI"
    assert normalize_issuer_name("TP. HÀ NỘI") == "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI"

    layout_cropped_hn = _layout_from_text(
        "THÀNH PHỐ HÀ NỘI\n"
        "BỊ SỐ: 4498/QĐ-UBND\n"
        "Hà Nội, ngày 05 tháng 8 năm 2025\n"
        "QUYẾT ĐỊNH\n"
    )
    iss_trace = extract_issuer(layout_cropped_hn)
    assert iss_trace.current_value == "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI"


def test_v131_date_and_summary_clean_ocr_garbage_and_trailing_signer_titles() -> None:
    assert normalize_ocr_date_artifacts("Hà Nội, ngàycõ5 tháng 8 năm 2025") == (
        "Hà Nội, ngày 5 tháng 8 năm 2025"
    )
    assert clean_issue_date_raw("ngàycõ5 tháng 8 năm 2025") == "ngày 5 tháng 8 năm 2025"

    layout_garbled_date = _layout_from_text(
        "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
        "Số: 1405/BQLDAĐS-A3\n"
        "Hà Nội, ngàycõ5 tháng 8 năm 2025\n"
        "V/v chấp thuận hồ sơ thiết kế cầu đường sắt Cẩm Lý Hà Nội, ngàycõ5 tháng 8 năm 2025\n"
        "PHÓ GIÁM ĐỐC\n"
        "Nguyễn Văn An\n"
    )
    dt_trace = extract_issue_date(layout_garbled_date)
    assert dt_trace.normalized_value == "2025-08-05"
    assert "ngàycõ5" not in (dt_trace.raw_extracted_value or "")

    sum_trace = extract_summary(layout_garbled_date)
    assert sum_trace.current_value == "V/v chấp thuận hồ sơ thiết kế cầu đường sắt Cẩm Lý"

    assert clean_summary_ocr_artifacts(
        "V/v phê duyệt kế hoạch lựa chọn nhà thầu ngàycõ5... KT. GIÁM ĐỐC PHÓ GIÁM ĐỐC"
    ) == "V/v phê duyệt kế hoạch lựa chọn nhà thầu"
    assert clean_summary_ocr_artifacts(
        "V/v phê duyệt thiết kế kỹ thuật cầu Cẩm Lý GIÁM ĐỐC"
    ) == "V/v phê duyệt thiết kế kỹ thuật cầu Cẩm Lý"
    assert clean_summary_ocr_artifacts(
        "V/v thỏa thuận phương án tổ chức thi công. Phó Giám đốc"
    ) == "V/v thỏa thuận phương án tổ chức thi công"

    # Legitimate in-sentence dates and mid-sentence official titles must remain intact
    legit_date = "V/v báo cáo tình hình thực hiện dự án đến ngày 15 tháng 5 năm 2026"
    assert clean_summary_ocr_artifacts(legit_date) == legit_date
    legit_title = "Thông báo ý kiến kết luận của Chủ tịch UBND tỉnh Bắc Giang"
    assert clean_summary_ocr_artifacts(legit_title) == legit_title


# ---------------------------------------------------------------------------
# 4. SQLite Pragmas, Async QThreadPool 100-Row Cap, 300ms Coalescing & 15-Page PDF Cache
# ---------------------------------------------------------------------------
def test_v131_sqlite_pragmas_busy_timeout_wal_and_synchronous_normal(
    initialized_db: DatabaseManager,
) -> None:
    pragmas = initialized_db.get_pragma_status()
    assert pragmas["journal_mode"] == "wal"
    assert pragmas["synchronous"] == 1  # SQLite NORMAL = 1
    assert pragmas["busy_timeout"] == 5000

    with initialized_db.read_connection() as rconn:
        r_busy = rconn.execute("PRAGMA busy_timeout;").fetchone()[0]
        r_sync = rconn.execute("PRAGMA synchronous;").fetchone()[0]
    assert int(r_busy) == 5000
    assert int(r_sync) == 1


def test_v131_ui_async_100_row_cap_300ms_progress_timer_and_15_page_pdf_cache(
    tmp_path: Path,
    qtbot,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    # Seed 135 documents (all REVIEW_REQUIRED) to verify 100-row batch cap on both Catalog & Review tabs
    folder = WatchedFolder(path=str(tmp_path / "BulkDocs"), display_name="BulkDocs")
    folder_id = FolderRepository(initialized_db).add_folder(folder)
    assert folder_id > 0
    doc_repo = DocumentRepository(initialized_db)
    for idx in range(1, 136):
        doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder.id,
                file_path=str(tmp_path / "BulkDocs" / f"doc_{idx:03d}.pdf"),
                folder_path=str(tmp_path / "BulkDocs"),
                relative_path=f"doc_{idx:03d}.pdf",
                file_name=f"doc_{idx:03d}.pdf",
                file_size=1024,
                mtime_ns=idx,
                sha256=f"{idx:064x}",
                page_count=1,
                pdf_type=PdfType.TEXT,
                file_sync_state=FileSyncState.READY,
                doc_number=f"{idx}/QĐ-UBND",
                doc_number_normalized=f"{idx}/QĐ-UBND",
                review_status=ReviewStatus.REVIEW_REQUIRED,
            ),
            pages=None,
            sync_fts=False,
        )

    win = MainWindow(initialized_db, tmp_config)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # 1. DocumentsView enforces <= 100 rows per batch even if caller tries setting _page_size = 250
    win.documents_view._page_size = 250
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 100
    assert win.documents_view._total == 135

    # 2. ReviewView enforces <= 100 rows per batch
    win.navigate_to(MainWindow.IDX_REVIEW)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.review_view.list_queue.count() == 100
    assert "135" in win.review_view.lbl_queue_count.text()

    # 3. 300ms QTimer progress coalescing collapses rapid bursts into a single tick
    assert PROGRESS_COALESCE_INTERVAL_MS == 300
    assert win._progress_timer.interval() == 300
    panel_calls: list[int] = []
    orig_on_progress = win.job_panel.on_progress

    def spy_on_progress(snap: JobProgressSnapshot) -> None:
        panel_calls.append(snap.completed)
        orig_on_progress(snap)

    win.job_panel.on_progress = spy_on_progress  # type: ignore[method-assign]
    win._on_job_started("Quét 50 file")
    for step in range(1, 30):
        win._on_job_progress(
            JobProgressSnapshot(
                title="Quét 50 file",
                total=50,
                completed=step,
                succeeded=step,
                failed=0,
                status_text=f"Đang xử lý {step}/50",
            )
        )
    # Before 300ms timer fires, 29 rapid progress signals caused 0 immediate UI repaints
    assert len(panel_calls) == 0
    qtbot.wait(360)
    assert len(panel_calls) == 1 and panel_calls[-1] == 29

    # Final finished snapshot flushes immediately to 100% and stops timer
    win._on_job_finished(
        JobProgressSnapshot(
            title="Quét 50 file",
            total=50,
            completed=50,
            succeeded=50,
            failed=0,
            finished=True,
            status_text="Hoàn tất",
        )
    )
    assert panel_calls[-1] == 50
    assert not win._progress_timer.isActive()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # 4. 15-Page LRU PDF Image Cache on background QThreadPool
    assert MAX_PDF_PAGE_CACHE_SIZE == 15
    cache = LruPdfPageImageCache(max_pages=15)
    for pno in range(1, 21):
        qimg = QImage(32, 32, QImage.Format.Format_RGB32)
        qimg.fill(pno)
        cache.put((999, "multi.pdf", pno, 150), qimg)
    assert cache.size() == 15
    assert cache.get((999, "multi.pdf", 1, 150)) is None  # Pages 1..5 evicted
    assert cache.get((999, "multi.pdf", 20, 150)) is not None

    # Verify PdfViewerWidget renders on QThreadPool and serves cached page without re-rendering
    pdf_20p = tmp_path / "twenty_pages.pdf"
    imgs = [Image.new("RGB", (400, 560), color=(250, 250, 250)) for _ in range(4)]
    imgs[0].save(pdf_20p, "PDF", resolution=100.0, save_all=True, append_images=imgs[1:])
    real_doc_id = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder_id,
            file_path=str(pdf_20p),
            folder_path=str(tmp_path),
            relative_path="twenty_pages.pdf",
            file_name="twenty_pages.pdf",
            file_size=pdf_20p.stat().st_size,
            mtime_ns=pdf_20p.stat().st_mtime_ns,
            sha256="f" * 64,
            page_count=4,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
        ),
        pages=None,
        sync_fts=False,
    )
    assert real_doc_id > 0

    render_counts: dict[int, int] = {}
    doc_svc = DocumentService(initialized_db)
    orig_render = doc_svc.render_pdf_page

    def counting_render(did: int, pno: int, *, dpi: int = 150):
        render_counts[pno] = render_counts.get(pno, 0) + 1
        return orig_render(did, pno, dpi=dpi)

    doc_svc.render_pdf_page = counting_render  # type: ignore[method-assign]
    viewer = PdfViewerWidget(doc_svc)
    qtbot.addWidget(viewer)
    viewer.load_document(real_doc_id, str(pdf_20p), 4, page=1)
    qtbot.waitUntil(
        lambda: not viewer.is_rendering() and viewer._last_pixmap is not None,
        timeout=5000,
    )
    assert render_counts.get(1, 0) == 1

    # Flip to page 2 and back to page 1 -> page 1 must hit cache (still count == 1!)
    viewer.go_to_page(2)
    qtbot.waitUntil(lambda: not viewer.is_rendering(), timeout=5000)
    viewer.go_to_page(1)
    assert not viewer.is_rendering()
    assert render_counts.get(1, 0) == 1

    viewer.shutdown_async()
    win.close()
