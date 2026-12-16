"""Regression & verification tests for v2.0.4 upgrades:
1. Signed PDF AcroForm widget rendering (init_forms before get_page) + annotation text splicing + header_annot_rects.
2. Technical standards recognition & naming (TB 10093-2017, TB 10504-2018, Chinese/English covers, dangling English words).
3. Table / Summary Schedule classification & naming (BANG_, eliminating 'BCNCKT_Van ban.pdf' for CJK tables).
4. RenameView re-scan name modes (RULE / AI / AI_HIGH_DPI) and targeted quick-select filters.
5. Newly discovered documents sorted to the top across DocumentRepository, DocumentsView, RenameView, and ReviewView.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standard_doc,
    is_standardized_filename,
    is_table_doc,
    translate_common_cjk_title,
)
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import DocumentRecord, PageContent, WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _reconcile_technical_dossier_fields,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories.document_repo import DocumentRepository
from pdf_doc_manager.infrastructure.db.repositories.folder_repo import FolderRepository
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import classify_doc_type
from pdf_doc_manager.infrastructure.extraction.document_classifier import (
    classify_engineering_document,
)
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    overlaps_header_field_lines,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine


def _build_pdf_with_header_widgets(out_path: Path) -> Path:
    """Create a valid PDF whose Page 1 has blank 'So:   /TB-BXD' & 'Ha Noi, ngay   thang   nam 2026'
    in the page stream, while '712', '14', '12' live inside AcroForm Widget fields (VGCA/CA style).
    """
    content = (
        b"BT\n"
        b"/Helv 12 Tf\n"
        b"50 720 Td (So:       /TB-BXD) Tj\n"
        b"250 0 Td (Ha Noi, ngay     thang     nam 2026) Tj\n"
        b"-250 -40 Td (THONG BAO) Tj\n"
        b"ET\n"
    )
    objs = [
        (
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R "
            b"/AcroForm << /Fields [6 0 R 7 0 R 8 0 R] /NeedAppearances true "
            b"/DR << /Font << /Helv 5 0 R >> >> >> >>\nendobj\n"
        ),
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /Helv 5 0 R >> >> "
            b"/Contents 4 0 R /Annots [6 0 R 7 0 R 8 0 R] >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(content)} >>\nstream\n".encode("ascii")
            + content
            + b"endstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            b"6 0 obj\n<< /Type /Annot /Subtype /Widget /FT /Tx /T (SoVB) /V (712) "
            b"/DA (/Helv 12 Tf 0 0 0 rg) /Rect [72 715 102 732] /F 4 /P 3 0 R >>\nendobj\n"
        ),
        (
            b"7 0 obj\n<< /Type /Annot /Subtype /Widget /FT /Tx /T (Ngay) /V (14) "
            b"/DA (/Helv 12 Tf 0 0 0 rg) /Rect [368 715 388 732] /F 4 /P 3 0 R >>\nendobj\n"
        ),
        (
            b"8 0 obj\n<< /Type /Annot /Subtype /Widget /FT /Tx /T (Thang) /V (12) "
            b"/DA (/Helv 12 Tf 0 0 0 rg) /Rect [428 715 448 732] /F 4 /P 3 0 R >>\nendobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for o in objs:
        offsets.append(len(buf))
        buf.extend(o)
    xref = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    )
    out_path.write_bytes(bytes(buf))
    return out_path


# ---------------------------------------------------------------------------
# Phase 1: Signed PDF Form Rendering & Annotation Extraction
# ---------------------------------------------------------------------------
def test_signed_pdf_widget_rendering_and_annotation_splicing(tmp_path: Path) -> None:
    pdf_path = _build_pdf_with_header_widgets(tmp_path / "signed_tb_bxd.pdf")
    engine = Pypdfium2Engine()

    # 1. Rendered BGR must actually draw the widget digits ('712' inside Rect [72..102, 715..732])
    bgr = engine.render_page_bgr(pdf_path, 1, dpi=150)
    h, w = bgr.shape[:2]
    # PDF rect [72..102, 715..732] in 595x842 -> top-down crop around x=[11%..18%], y=[12%..16%]
    crop = bgr[int(0.11 * h) : int(0.17 * h), int(0.11 * w) : int(0.19 * w)]
    dark_pixels = int(np.sum(crop < 200))
    assert dark_pixels > 40, f"Expected rendered widget digits in header crop, got {dark_pixels} dark px"

    # 2. inspect_page_annotations must populate normalized `header_annot_rects`
    ann_info = engine.inspect_page_annotations(pdf_path, 1)
    assert ann_info["header_annot_count"] == 3
    assert len(ann_info["header_annot_rects"]) == 3
    first_rect = ann_info["header_annot_rects"][0]
    assert 0.0 <= first_rect["y0"] < first_rect["y1"] <= 0.30

    # 3. Native page extraction must splice '712', '14', '12' directly into blank placeholders
    p1 = engine.extract_page_text(pdf_path, 1)
    assert "712/TB-BXD" in p1.raw_text.replace(" ", "")
    assert "14" in p1.raw_text and "12" in p1.raw_text
    assert "ngay 14 thang 12 nam 2026" in p1.raw_text.lower()

    # 4. overlaps_header_field_lines must match normalized header_annot_rects against PDF_TEXT layout
    layout1 = analyze_document_layout([p1])
    assert overlaps_header_field_lines(ann_info["header_annot_rects"], layout1) is True


# ---------------------------------------------------------------------------
# Phase 2: Standards Recognition & Naming + Eliminate Chinese 'Van ban' Bug
# ---------------------------------------------------------------------------
def test_chinese_and_english_standards_never_misnamed_as_cdkt_or_van_ban() -> None:
    # Screenshot 3 case: VB_48 TB 10093 2017.pdf previously misclassified as CDKT_Code for Design on Subsoil and.pdf
    assert is_standard_doc(
        doc_type="Chỉ dẫn kỹ thuật",
        doc_number=None,
        summary="Code for Design on Subsoil and Foundation of Railway Bridge and Culvert",
        file_name="VB_48 TB 10093 2017.pdf",
    )
    fn1 = build_standardized_filename(
        "VB_48 TB 10093 2017.pdf",
        doc_type="Chỉ dẫn kỹ thuật",
        doc_number=None,
        summary="Code for Design on Subsoil and Foundation of Railway Bridge and Culvert",
        document_language="TQ",
    )
    assert fn1.startswith("TB 10093-2017 ")
    assert fn1.endswith("(TQ).pdf")
    assert not fn1.startswith("CDKT_")
    assert " and (" not in fn1

    # Screenshot 2 case: VB_87 TB 10504 2018... previously misclassified as BCNCKT_Van ban.pdf
    fn2 = build_standardized_filename(
        "VB_87 TB 10504 2018 TB 10504 2018 2018.pdf",
        doc_type="Báo cáo nghiên cứu khả thi",
        doc_number=None,
        summary="铁路桥涵地基和基础设计规范",
        document_language="TQ",
    )
    assert fn2.startswith("TB 10504-2018 ")
    assert "Van ban" not in fn2
    assert fn2.endswith("(TQ).pdf")

    # Even with empty summary and duplicated filename code, never emit 'Van ban' or duplicated code
    fn3 = build_standardized_filename(
        "VB_87 TB 10504 2018 TB 10504 2018 2018.pdf",
        doc_type="Báo cáo nghiên cứu khả thi",
        doc_number=None,
        summary="",
        document_language="TQ",
    )
    assert fn3 == "TB 10504-2018 (TQ).pdf"

    # Bad fallback name 'BCNCKT_Van ban.pdf' must NEVER be treated as standardized
    assert is_standardized_filename("BCNCKT_Van ban.pdf") is False
    assert is_standardized_filename("TB 10093-2017 Quy pham thiet ke nen mong cau cong (TQ).pdf") is True


def test_doc_type_classifier_and_reconciler_detect_chinese_english_standards() -> None:
    p1 = PageContent(
        page_number=1,
        raw_text="UDC\n中华人民共和国行业标准\nTB 10093—2017\n铁路桥涵地基和基础设计规范\nCode for Design on Subsoil and Foundation of Railway Bridge and Culvert",
        text_source=TextSource.PDF_TEXT,
    )
    trace, _ = classify_doc_type(analyze_document_layout([p1]))
    assert trace.normalized_value == "Tiêu chuẩn"

    dt, grp = _reconcile_technical_dossier_fields(
        "Chỉ dẫn kỹ thuật",
        "Thiết kế",
        "Code for Design on Subsoil and Foundation of Railway Bridge and Culvert",
        doc_number=None,
    )
    assert dt == "Tiêu chuẩn"
    assert grp == "Thiết kế"


# ---------------------------------------------------------------------------
# Phase 3: Table / Summary Schedule Classification & Naming
# ---------------------------------------------------------------------------
def test_table_classification_and_chinese_table_naming() -> None:
    assert "Bang tong hop tieu chuan ky thuat chu yeu" in translate_common_cjk_title(
        "新建铁路老街-河内-海防线主要技术标准汇总表"
    )

    p1 = PageContent(
        page_number=1,
        raw_text="新建铁路老街-河内-海防线主要技术标准汇总表\n项目 | 标准 | 备注",
        text_source=TextSource.PDF_TEXT,
        page_width=1190.0,
        page_height=842.0,
    )
    hit = classify_engineering_document([p1], file_path="VB_3 3 A3.pdf")
    assert hit is not None
    assert hit.doc_type == "Bảng biểu"
    assert hit.doc_type_code == "BANG"

    assert is_table_doc("Báo cáo nghiên cứu khả thi", None, "新建铁路主要技术标准汇总表", "VB_3 3 A3.pdf")
    fn = build_standardized_filename(
        "VB_3 3 A3.pdf",
        doc_type="Bảng biểu",
        doc_number=None,
        summary="新建铁路主要技术标准汇总表",
        document_language="TQ",
    )
    assert fn.startswith("BANG_")
    assert "Van ban" not in fn
    assert "Tong hop tieu chuan ky thuat chu yeu" in fn
    assert fn.endswith("(TQ).pdf")
    assert is_standardized_filename(fn) is True


# ---------------------------------------------------------------------------
# Phase 4 & 5: Re-scan Name Mode in RenameView + Newly Discovered Sorting on Top
# ---------------------------------------------------------------------------
def _seed_db(tmp_path: Path) -> tuple[DatabaseManager, int, list[int]]:
    db = DatabaseManager(tmp_path / "test_v204.sqlite3")
    db.initialize()
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)

    folder = folder_repo.ensure_folder(WatchedFolder(path=str(tmp_path)))
    assert folder.id is not None
    now = datetime.now(timezone.utc)

    # Doc 1: Old doc discovered 10 days ago, recent issue_date 2026-12-15, already standardized
    f1 = tmp_path / "261215_CV_100-BXD_Cong van cu.pdf"
    f1.write_bytes(b"%PDF-1.4\n")
    d1 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(f1),
            folder_path=str(tmp_path),
            relative_path=f1.name,
            file_name=f1.name,
            file_size=10,
            mtime_ns=1,
            sha256="sha1",
            file_sync_state=FileSyncState.READY,
            page_count=1,
            pdf_type=PdfType.TEXT,
            text_quality_status=TextQualityStatus.GOOD,
            doc_type="Công văn",
            doc_number="100/BXD",
            issue_date="2026-12-15",
            summary="Cong van cu",
            review_status=ReviewStatus.AUTO_VERIFIED,
            first_seen_at=(now - timedelta(days=10)).isoformat(),
            content_extracted_at=(now - timedelta(days=10)).isoformat(),
        )
    )

    # Doc 2: Newly discovered 5 minutes ago, NO issue_date (Chinese table -> previously buried!)
    f2 = tmp_path / "VB_3 3 A3.pdf"
    f2.write_bytes(b"%PDF-1.4\n")
    d2 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(f2),
            folder_path=str(tmp_path),
            relative_path=f2.name,
            file_name=f2.name,
            file_size=10,
            mtime_ns=2,
            sha256="sha2",
            file_sync_state=FileSyncState.READY,
            page_count=1,
            pdf_type=PdfType.TEXT,
            text_quality_status=TextQualityStatus.GOOD,
            doc_type="Bảng biểu",
            issue_date=None,
            summary="Bảng tổng hợp tiêu chuẩn kỹ thuật chủ yếu",
            review_status=ReviewStatus.NEEDS_REVIEW,
            first_seen_at=(now - timedelta(minutes=5)).isoformat(),
            content_extracted_at=(now - timedelta(minutes=5)).isoformat(),
        )
    )

    # Doc 3: Newly discovered 1 minute ago (most recent!), old issue_date 2017-01-01 (Standard!)
    f3 = tmp_path / "VB_48 TB 10093 2017.pdf"
    f3.write_bytes(b"%PDF-1.4\n")
    d3 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(f3),
            folder_path=str(tmp_path),
            relative_path=f3.name,
            file_name=f3.name,
            file_size=10,
            mtime_ns=3,
            sha256="sha3",
            file_sync_state=FileSyncState.READY,
            page_count=1,
            pdf_type=PdfType.TEXT,
            text_quality_status=TextQualityStatus.GOOD,
            doc_type="Tiêu chuẩn",
            doc_number="TB 10093-2017",
            issue_date="2017-01-01",
            summary="Quy pham thiet ke nen mong cau cong duong sat",
            review_status=ReviewStatus.REVIEW_REQUIRED,
            first_seen_at=(now - timedelta(minutes=1)).isoformat(),
            content_extracted_at=(now - timedelta(minutes=1)).isoformat(),
        )
    )
    assert d1 and d2 and d3
    return db, folder.id, [int(d1), int(d2), int(d3)]


def test_newly_discovered_sorting_in_repo_and_review_queue(tmp_path: Path) -> None:
    db, _fid, (id_old, id_mid, id_newest) = _seed_db(tmp_path)
    doc_repo = DocumentRepository(db)
    review_svc = ReviewService(db)

    rows, total = doc_repo.query_documents(
        {}, sort_by="first_seen_at", sort_desc=True, page=1, page_size=50
    )
    assert total == 3
    assert [r.id for r in rows] == [id_newest, id_mid, id_old]

    q_rows, q_total, _ = review_svc.list_review_queue()
    assert q_total == 2
    # Most recently discovered file needing review is FIRST
    assert [r.id for r in q_rows] == [id_newest, id_mid]


def test_rename_view_rescan_modes_quick_selects_and_newest_first(tmp_path: Path, qtbot: pytest.FixtureRequest) -> None:
    from pdf_doc_manager.application.settings_service import SettingsService
    from pdf_doc_manager.config import AppConfig
    from pdf_doc_manager.ui.views.rename_view import RenameView

    db, _fid, (id_old, id_mid, id_newest) = _seed_db(tmp_path)
    cfg = AppConfig()
    cfg.paths.config_path = tmp_path / "config.json"
    doc_svc = DocumentService(db)
    settings_svc = SettingsService(db, cfg)

    view = RenameView(doc_svc, settings_svc)
    qtbot.addWidget(view)  # type: ignore[attr-defined]
    emitted: list[tuple[list[int], str]] = []
    view.rescan_names_requested.connect(lambda ids, mode: emitted.append((list(ids), str(mode))))

    with qtbot.waitSignal(view.data_loaded, timeout=5000):  # type: ignore[attr-defined]
        view.reload()

    # Newest discovered unrenamed file MUST be at row 0, then second-newest, then old renamed file
    assert [d.id for d in view._all_documents] == [id_newest, id_mid, id_old]

    # Targeted quick selectors work cleanly
    assert view.select_standards_all_pages() == 1
    assert [d.id for d in view.selected_documents_all_pages()] == [id_newest]

    assert view.select_tables_all_pages() == 1
    assert [d.id for d in view.selected_documents_all_pages()] == [id_mid]

    assert view.select_recent_discovered_all_pages(hours=24.0) == 2
    assert {d.id for d in view.selected_documents_all_pages()} == {id_newest, id_mid}

    # Re-scan emits exact doc IDs & mode and clears custom targets
    view._custom_targets[id_newest] = "manual_override.pdf"
    cnt = view.request_rescan_selected("AI_HIGH_DPI")
    assert cnt == 2
    assert id_newest not in view._custom_targets
    assert emitted == [([id_newest, id_mid], "AI_HIGH_DPI")]
    view.shutdown_async()
