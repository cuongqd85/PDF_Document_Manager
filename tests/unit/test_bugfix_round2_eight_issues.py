"""Unit tests covering the 8 specific Bug Fix Round 2 issues (no architecture changes)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.document_service import DocumentFilter
from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import (
    BoundingBox,
    DocumentRecord,
    ExtractionResult,
    FieldTrace,
    PageContent,
    PageTextBlock,
    WatchedFolder,
)
from pdf_doc_manager.domain.validation import DocumentCrossValidator
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.infrastructure.extraction.dossier_group_classifier import (
    classify_dossier_group,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import extract_issuer
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.recipients_parser import (
    extract_recipients_kinh_gui,
)
from pdf_doc_manager.infrastructure.extraction.signer_parser import extract_signer
from pdf_doc_manager.infrastructure.extraction.summary_parser import (
    assess_summary_quality,
    extract_summary,
)


def _blk(
    text: str,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    conf: float = 0.95,
    pw: float = 2482.0,
    ph: float = 3509.0,
) -> PageTextBlock:
    return PageTextBlock(
        text=text,
        confidence=conf,
        bbox=BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1, page_width=pw, page_height=ph),
    )


def test_p0_summary_garbage_blocks_and_column_isolation() -> None:
    # 1. Even with high line-1 confidence, garbage chars in summary must NEVER be AUTO_VERIFIED
    q = assess_summary_quality(
        "V/v khan trương hoàn thành công | ?IWU AM eu 8 tác bôi thường GPMB dự án câu = eo đường sat Cam Ly AO:",
        text_source=TextSource.OCR,
        line_confidences=[0.95, 0.45, 0.60],
    )
    assert q["has_garbage"] is True
    assert "|" in str(q["reasons"])

    # 2. With 2D word blocks, right-side CÔNG VĂN ĐẾN stamp noise is separated by x-gap cleanly
    blocks = [
        _blk("V/v", 420, 541, 494, 577, 0.88),
        _blk("khẩn", 509, 541, 604, 598, 0.93),
        _blk("trương", 618, 547, 752, 588, 0.97),
        _blk("hoàn", 765, 542, 861, 579, 0.97),
        _blk("thành", 876, 542, 985, 579, 0.97),
        _blk("công", 999, 544, 1097, 600, 0.96),
        _blk("|", 1866, 550, 1868, 552, 0.14),
        _blk("?IWU", 2106, 548, 2147, 585, 0.06),
        _blk("AM", 2192, 544, 2231, 601, 0.01),
        _blk("tác", 432, 599, 488, 635, 0.97),
        _blk("bồi", 502, 599, 563, 636, 0.91),
        _blk("thường", 581, 600, 722, 646, 0.96),
        _blk("GPMB", 736, 601, 874, 657, 0.92),
        _blk("=", 2182, 643, 2219, 661, 0.83),
        _blk("eo", 2346, 617, 2454, 663, 0.38),
        _blk("đường", 570, 658, 699, 703, 0.94),
        _blk("sắt", 713, 660, 767, 694, 0.95),
        _blk("Cẩm", 780, 659, 874, 705, 0.96),
        _blk("Lý", 888, 659, 942, 705, 0.97),
        _blk("AO", 1958, 669, 2026, 701, 0.34),
    ]
    page = PageContent(
        page_number=1,
        raw_text=(
            "V/v khẩn trương hoàn thành công | ?IWU AM\n"
            "tác bồi thường GPMB = eo\n"
            "đường sắt Cẩm Lý AO\n"
            "Kính gửi: Sở Tài chính.\n"
        ),
        text_source=TextSource.OCR,
        ocr_confidence=0.90,
        blocks=blocks,
        page_width=2482.0,
        page_height=3509.0,
    )
    tr = extract_summary(analyze_document_layout([page]))
    assert tr.current_value == "V/v khẩn trương hoàn thành công tác bồi thường GPMB đường sắt Cẩm Lý"
    assert "| ?IWU" not in tr.current_value
    assert "= eo" not in tr.current_value
    assert "AO" not in tr.current_value
    assert tr.bbox is not None
    assert tr.bbox.x1 <= 1150.0
    assert tr.bbox.y1 <= 720.0
    # Had column merge detected -> requires review instead of silent AUTO_VERIFIED
    assert tr.review_status != ReviewStatus.AUTO_VERIFIED

    # 3. Synthetic garbage without column blocks -> REVIEW_REQUIRED
    bad_page = PageContent(
        page_number=1,
        raw_text="V/v khan ?IWU = eo AO\nKính gửi: Ban QLDA.\n",
        text_source=TextSource.OCR,
        ocr_confidence=0.94,
    )
    bad_tr = extract_summary(analyze_document_layout([bad_page]))
    assert bad_tr.review_status == ReviewStatus.REVIEW_REQUIRED

    # 4. Native PDF_TEXT keeps exact wording (including 'phạm vị') without rewriting
    txt_page = PageContent(
        page_number=1,
        raw_text=(
            "UỶ BAN NHÂN DÂN\nXÃ CẨM LÝ\nSố: 59/TB-UBND\nTHÔNG BÁO\n"
            "Về việc tháo dỡ, di chuyển tài sản trên đất trong phạm vị giải phóng mặt bằng.\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    txt_tr = extract_summary(analyze_document_layout([txt_page]))
    assert "phạm vị" in (txt_tr.current_value or "")
    assert txt_tr.review_status == ReviewStatus.AUTO_VERIFIED


def test_p1_issuer_commune_ward_township_support_preserving_province() -> None:
    for line2, expected in [
        ("XÃ CẨM LÝ", "ỦY BAN NHÂN DÂN XÃ CẨM LÝ"),
        ("PHƯỜNG TRẦN NGUYÊN HÃN", "ỦY BAN NHÂN DÂN PHƯỜNG TRẦN NGUYÊN HÃN"),
        ("THỊ TRẤN ĐỒI NGÔ", "ỦY BAN NHÂN DÂN THỊ TRẤN ĐỒI NGÔ"),
    ]:
        layout = analyze_document_layout(
            [
                PageContent(
                    page_number=1,
                    raw_text=f"UỶ BAN NHÂN DÂN\n{line2}\nSố: 59/TB-UBND\n",
                    text_source=TextSource.PDF_TEXT,
                )
            ]
        )
        tr = extract_issuer(layout)
        assert tr.current_value == expected
        assert tr.review_status == ReviewStatus.AUTO_VERIFIED

    # Province still resolves to canonical dictionary name
    bn_layout = analyze_document_layout(
        [
            PageContent(
                page_number=1,
                raw_text="ỦY BAN NHÂN DÂN\nTỈNH BẮC NINH\nSố: 8291/UBND-KTN\n",
                text_source=TextSource.OCR,
                ocr_confidence=0.94,
            )
        ]
    )
    bn_tr = extract_issuer(bn_layout)
    assert bn_tr.current_value == "ỦY BAN NHÂN DÂN TỈNH BẮC NINH"


def test_p1_warning_missing_doc_number_cleared_when_recovered_keeping_other_warnings() -> None:
    validator = DocumentCrossValidator(ConfidenceScorer())
    res = ExtractionResult(
        doc_number="59/TB-UBND",
        doc_number_normalized="59/TB-UBND",
        issue_date="2026-11-12",
        summary="Về việc tháo dỡ, di chuyển tài sản.",
        warning_codes=[
            WarningCode.MISSING_DOC_NUMBER.value,
            WarningCode.DOC_TYPE_CONFLICT.value,
        ],
        field_traces={
            "doc_number": FieldTrace(
                field_name="doc_number",
                current_value="59/TB-UBND",
                normalized_value="59/TB-UBND",
                confidence_score=0.99,
                review_status=ReviewStatus.AUTO_VERIFIED,
            ),
            "issue_date": FieldTrace(
                field_name="issue_date",
                current_value="2026-11-12",
                normalized_value="2026-11-12",
                confidence_score=0.99,
                review_status=ReviewStatus.AUTO_VERIFIED,
            ),
            "summary": FieldTrace(
                field_name="summary",
                current_value="Về việc tháo dỡ, di chuyển tài sản.",
                normalized_value="Về việc tháo dỡ, di chuyển tài sản.",
                confidence_score=0.95,
                review_status=ReviewStatus.AUTO_VERIFIED,
            ),
        },
    )
    out = validator.validate(res)
    assert WarningCode.MISSING_DOC_NUMBER.value not in out.warning_codes
    assert WarningCode.DOC_TYPE_CONFLICT.value in out.warning_codes
    assert out.review_status == ReviewStatus.REVIEW_REQUIRED


def test_p1_recipients_stops_before_ubnd_body_sentence_and_cleans_stamp() -> None:
    blocks = [
        _blk("Kính", 877, 786, 989, 828, 0.96),
        _blk("gửi:", 1006, 787, 1096, 840, 0.96),
        _blk("|", 1850, 780, 1854, 830, 0.25),
        _blk("sige", 1897, 800, 1962, 840, 0.25),
        _blk("ALL", 1993, 800, 2079, 840, 0.29),
        _blk("-", 390, 860, 405, 868, 0.95),
        _blk("Ban", 415, 855, 480, 890, 0.96),
        _blk("Quản", 490, 855, 580, 890, 0.96),
        _blk("lý", 590, 855, 625, 890, 0.96),
        _blk("dự", 635, 855, 675, 890, 0.96),
        _blk("án", 685, 855, 725, 890, 0.96),
        _blk("Đường", 735, 855, 835, 890, 0.96),
        _blk("sắt;", 845, 855, 905, 890, 0.96),
        _blk("-", 1860, 865, 1875, 870, 0.40),
        _blk("----", 1900, 865, 2100, 872, 0.20),
        _blk("-", 390, 910, 405, 918, 0.95),
        _blk("UBND", 415, 905, 520, 940, 0.96),
        _blk("các", 530, 905, 590, 940, 0.96),
        _blk("xã:", 600, 905, 650, 940, 0.96),
        _blk("Lục", 660, 905, 720, 940, 0.96),
        _blk("Nam,", 730, 905, 810, 940, 0.96),
        _blk("Bắc", 820, 905, 880, 940, 0.96),
        _blk("Lũng,", 890, 905, 975, 940, 0.96),
        _blk("Cẩm", 985, 905, 1060, 940, 0.96),
        _blk("Lý;", 1070, 905, 1120, 940, 0.96),
        _blk("-", 390, 960, 405, 968, 0.95),
        _blk("Chi", 415, 955, 470, 990, 0.96),
        _blk("nhánh", 480, 955, 580, 990, 0.96),
        _blk("Trung", 590, 955, 690, 990, 0.96),
        _blk("tâm", 700, 955, 760, 990, 0.96),
        _blk("PTQĐ", 770, 955, 870, 990, 0.96),
        _blk("Lục", 880, 955, 940, 990, 0.96),
        _blk("Nam.", 950, 955, 1020, 990, 0.96),
    ]
    page = PageContent(
        page_number=1,
        raw_text=(
            "Kính gửi: | sige ALL\n"
            "- Ban Quản lý dự án Đường sắt; - ----\n"
            "- UBND các xã: Lục Nam, Bắc Lũng, Cẩm Lý;\n"
            "- Chi nhánh Trung tâm PTQĐ Lục Nam.\n"
            "UBND tỉnh tiếp tục nhận được Công văn số 2591/BQLDAĐS-DA5 ngày 22/7/2026.\n"
        ),
        text_source=TextSource.OCR,
        ocr_confidence=0.92,
        blocks=blocks,
        page_width=2482.0,
        page_height=3509.0,
    )
    tr, end_uncertain = extract_recipients_kinh_gui(analyze_document_layout([page]))
    assert end_uncertain is False
    expected = (
        "- Ban Quản lý dự án Đường sắt;\n"
        "- UBND các xã: Lục Nam, Bắc Lũng, Cẩm Lý;\n"
        "- Chi nhánh Trung tâm PTQĐ Lục Nam."
    )
    assert tr.current_value == expected
    assert "UBND tỉnh tiếp tục" not in (tr.current_value or "")
    assert "sige" not in (tr.current_value or "")


def test_p1_signer_extracted_for_both_noi_nhan_above_and_two_col_footer() -> None:
    # Case 1: Cam Ly TEXT PDF where TM. ỦY BAN NHÂN DÂN / CHỦ TỊCH / Phạm Trí Nam appears after Nơi nhận
    cl_pages = [
        PageContent(
            page_number=1,
            raw_text="UỶ BAN NHÂN DÂN\nXÃ CẨM LÝ\nSố: 59/TB-UBND\nTHÔNG BÁO\nVề việc tháo dỡ.\n",
            text_source=TextSource.PDF_TEXT,
        ),
        PageContent(
            page_number=2,
            raw_text=(
                "Nơi nhận:\n"
                "- Hộ gia đình ông Phạm Quang Hùng;\n"
                "- Lưu: VT, PKT.\n"
                "TM. ỦY BAN NHÂN DÂN\n"
                "CHỦ TỊCH\n"
                "Phạm Trí Nam\n"
            ),
            text_source=TextSource.PDF_TEXT,
        ),
    ]
    tr_cl, title_cl = extract_signer(analyze_document_layout(cl_pages))
    assert tr_cl.current_value == "Phạm Trí Nam"
    assert title_cl == "CHỦ TỊCH"

    # Case 2: Bac Ninh OCR two-column footer with blocks
    bn_blocks = [
        _blk("Noi", 400, 2550, 460, 2585, 0.90),
        _blk("nhận:", 470, 2550, 560, 2585, 0.90),
        _blk("TL.", 1520, 2550, 1590, 2585, 0.93),
        _blk("CHỦ", 1605, 2550, 1710, 2585, 0.94),
        _blk("TỊCH", 1725, 2550, 1830, 2585, 0.94),
        _blk("-", 390, 2605, 403, 2609, 0.90),
        _blk("KT.", 1477, 2605, 1573, 2646, 0.93),
        _blk("CHÁNH", 1590, 2605, 1730, 2646, 0.93),
        _blk("VĂN", 1745, 2605, 1850, 2646, 0.93),
        _blk("PHÒNG", 1865, 2605, 2040, 2646, 0.93),
        _blk("PCT", 410, 2640, 496, 2720, 0.80),
        _blk("Phan", 737, 2640, 828, 2720, 0.96),
        _blk("Thế", 848, 2640, 910, 2720, 0.85),
        _blk("Tuấn", 924, 2680, 1016, 2720, 0.70),
        _blk("PHÓ", 1461, 2673, 1586, 2714, 0.93),
        _blk("CHÁNH", 1605, 2673, 1821, 2741, 0.92),
        _blk("VĂN", 1837, 2675, 1960, 2715, 0.97),
        _blk("PHÒNG", 1978, 2676, 2193, 2717, 0.97),
        _blk("Nguyễn", 1505, 3080, 1758, 3146, 0.75),
        _blk("Trung", 1777, 3094, 1935, 3146, 0.97),
        _blk("Trực", 1952, 3095, 2077, 3147, 0.97),
    ]
    bn_page = PageContent(
        page_number=1,
        raw_text=(
            "ỦY BAN NHÂN DÂN\nTỈNH BẮC NINH\nSố: 8291/UBND-KTN\nBắc Ninh, ngày 29 tháng 7 năm 2026\n"
            "V/v GPMB.\n"
            "Noi nhận: TL. CHỦ TỊCH\nKT. CHÁNH VĂN PHÒNG\nPCT Phan Thế Tuấn PHÓ CHÁNH VĂN PHÒNG\n"
            "Nguyễn Trung Trực\n"
        ),
        text_source=TextSource.OCR,
        ocr_confidence=0.90,
        blocks=bn_blocks,
        page_width=2482.0,
        page_height=3509.0,
    )
    tr_bn, title_bn = extract_signer(analyze_document_layout([bn_page]))
    assert tr_bn.current_value == "Nguyễn Trung Trực"
    assert title_bn == "PHÓ CHÁNH VĂN PHÒNG"
    assert "Phan Thế Tuấn" not in (tr_bn.current_value or "")


def test_p2_bbox_stays_tight_on_header_line_without_footer_expansion() -> None:
    blocks = [
        _blk("ỦY", 504, 260, 581, 308),
        _blk("BAN", 596, 271, 708, 309),
        _blk("NHÂN", 725, 260, 883, 309),
        _blk("DÂN", 898, 260, 1011, 310),
        _blk("TỈNH", 550, 321, 687, 370),
        _blk("BẮC", 702, 322, 814, 372),
        _blk("NINH", 830, 335, 970, 372),
        _blk("Bắc", 1280, 469, 1369, 522),
        _blk("Ninh,", 1383, 480, 1507, 529),
        _blk("ngày", 1529, 482, 1642, 535),
        _blk("29", 1670, 481, 1730, 522),
        _blk("tháng", 1761, 482, 1894, 536),
        _blk("7", 1914, 484, 1939, 524),
        _blk("năm", 1953, 484, 2050, 525),
        _blk("2026", 2069, 485, 2188, 526),
        # Footer contains "tỉnh" and "7" which previously caused bbox to stretch to y=2821!
        _blk("UBND", 484, 2745, 613, 2777),
        _blk("tỉnh", 629, 2745, 708, 2779),
        _blk("7", 800, 2799, 820, 2821),
    ]
    page = PageContent(
        page_number=1,
        raw_text="ỦY BAN NHÂN DÂN\nTỈNH BẮC NINH\nBắc Ninh, ngày 29 tháng 7 năm 2026\n",
        text_source=TextSource.OCR,
        ocr_confidence=0.95,
        blocks=blocks,
        page_width=2482.0,
        page_height=3509.0,
    )
    res = AdminDocumentExtractionPipeline().extract([page], Path("bbox_test.pdf"))
    dt_bbox = res.field_traces["issue_date"].bbox
    iss_bbox = res.field_traces["issuer_name"].bbox
    assert dt_bbox is not None and (dt_bbox.y1 - dt_bbox.y0) < 150.0
    assert iss_bbox is not None and (iss_bbox.y1 - iss_bbox.y0) < 200.0


def test_p2_quick_search_and_fts_handle_spaced_doc_number_variants(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    folder = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="Test")
    )
    repo = DocumentRepository(initialized_db)

    d1 = DocumentRecord(
        folder_id=folder.id,
        file_path=str(tmp_path / "cam_ly.pdf"),
        folder_path=str(tmp_path),
        relative_path="cam_ly.pdf",
        file_name="cam_ly.pdf",
        file_size=1234,
        mtime_ns=1,
        sha256="a" * 64,
        doc_number="59 /TB-UBND",
        doc_number_normalized="59/TB-UBND",
        doc_type="Thông báo",
        issuer_name="ỦY BAN NHÂN DÂN XÃ CẨM LÝ",
        summary="Về việc giải phóng mặt bằng",
    )
    d2 = DocumentRecord(
        folder_id=folder.id,
        file_path=str(tmp_path / "bac_ninh.pdf"),
        folder_path=str(tmp_path),
        relative_path="bac_ninh.pdf",
        file_name="bac_ninh.pdf",
        file_size=1234,
        mtime_ns=1,
        sha256="b" * 64,
        doc_number="8291 /UBND-KTN",
        doc_number_normalized="8291/UBND-KTN",
        doc_type="Công văn",
        issuer_name="Ủy ban nhân dân tỉnh Bắc Ninh",
        summary="V/v khẩn trương hoàn thành GPMB",
    )
    id1 = repo.upsert_document(d1, pages=[PageContent(1, "Nội dung Cẩm Lý", TextSource.PDF_TEXT)])
    id2 = repo.upsert_document(d2, pages=[PageContent(1, "Nội dung Bắc Ninh", TextSource.OCR, 0.90)])

    for q in ("59/TB-UBND", "59 /TB-UBND", "59 / TB-UBND"):
        recs, total = repo.query_documents(DocumentFilter(quick_search=q).to_repo_dict())
        assert total == 1 and recs[0].id == id1
        assert id1 in repo.search_fts(q)
        assert any(hit["document"].id == id1 for hit in repo.search_fts_with_snippets(q))

    for q in ("8291/UBND-KTN", "8291 / UBND-KTN"):
        recs, total = repo.query_documents(DocumentFilter(quick_search=q).to_repo_dict())
        assert total == 1 and recs[0].id == id2
        assert id2 in repo.search_fts(q)


def test_p2_dossier_group_classifies_gpmb_over_bqlda_mentions() -> None:
    full_text = (
        "V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Cẩm Lý\n"
        "Kính gửi: Ban Quản lý dự án Đường sắt.\n"
        "UBND tỉnh nhận được Công văn của Ban Quản lý dự án Đường sắt.\n"
        "1. Phối hợp với Ban Quản lý dự án Đường sắt đảm bảo tiến độ.\n"
        "2. Đề nghị Ban Quản lý dự án Đường sắt thực hiện GPMB theo tiến độ.\n"
    )
    tr = classify_dossier_group(
        summary_text="V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Cẩm Lý",
        doc_type="Công văn",
        file_path=Path("20260729-UBND_BN-8291-GPMB.pdf"),
        full_text=full_text,
        text_source=TextSource.OCR,
        ocr_confidence=0.90,
    )
    assert tr.current_value == "GPMB"
