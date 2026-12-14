"""Unit tests for Technical Standard / Norm (Tiêu chuẩn / Quy chuẩn / Quy phạm) classification & smart naming."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    fit_filename_to_path_limit,
    is_standard_doc,
    is_standardized_filename,
    resolve_ban_qlda_archive_subfolder,
)
from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import ExtractionResult, PageContent
from pdf_doc_manager.domain.validation import DocumentCrossValidator, is_technical_dossier_doc_type
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _reconcile_technical_dossier_fields,
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_doc_number,
    extract_standard_code,
    format_standard_code_for_filename,
    is_standard_code,
    is_valid_doc_number_structure,
)
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import classify_doc_type
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout


def test_standard_code_parser_and_formatter() -> None:
    """Standard codes (TB, TB/T, Q/CR, GB, TCVN, QCVN, 22 TCN, ISO, EN) are recognized without colliding with Thông báo."""
    assert extract_standard_code("TB 10001-2016") == "TB 10001-2016"
    assert extract_standard_code("TB10001-2016") == "TB 10001-2016"
    assert extract_standard_code("TB/T 3193-2016") == "TB/T 3193-2016"
    assert extract_standard_code("Q/CR 9211-2015") == "Q/CR 9211-2015"
    assert extract_standard_code("GB/T 50010-2010") == "GB/T 50010-2010"
    assert extract_standard_code("TCVN 11823-1:2017") == "TCVN 11823-1:2017"
    assert extract_standard_code("QCVN 02:2022/BXD") == "QCVN 02:2022/BXD"
    assert extract_standard_code("22 TCN 272-05") == "22 TCN 272-05"
    assert extract_standard_code("ISO 9001:2015") == "ISO 9001:2015"
    assert extract_standard_code("EN 50126-1:2017") == "EN 50126-1:2017"

    assert is_standard_code("TB 10001-2016") is True
    assert is_standard_code("TCVN 9362:2012") is True
    assert is_standard_code("QCVN 02:2022/BXD") is True

    # Must NEVER confuse Vietnamese Thông báo / Quyết định with a technical standard code!
    assert is_standard_code("1/TB") is False
    assert is_standard_code("125/TB-UBND") is False
    assert is_standard_code("TB 125-UBND") is False
    assert is_standard_code("125/QĐ-BGTVT") is False
    assert extract_standard_code("Số: 125/TB-BQLDAĐS về việc họp") is None

    # Valid doc_number structure accepts standards with colons/spaces
    ok, score = is_valid_doc_number_structure("TB 10001-2016")
    assert ok and score >= 0.90
    ok2, score2 = is_valid_doc_number_structure("QCVN 02:2022/BXD")
    assert ok2 and score2 >= 0.90

    # Windows-safe filename code formatting
    assert format_standard_code_for_filename("TB 10001-2016") == "TB 10001-2016"
    assert format_standard_code_for_filename("TB/T 3193-2016") == "TB-T 3193-2016"
    assert format_standard_code_for_filename("Q/CR 9211-2015") == "Q-CR 9211-2015"
    assert format_standard_code_for_filename("TCVN 11823-1:2017") == "TCVN 11823-1-2017"
    assert format_standard_code_for_filename("QCVN 02:2022/BXD") == "QCVN 02-2022-BXD"


def test_tb_10001_2016_smart_naming_exact_format() -> None:
    """TB 10001-2016 Quy phạm thiết kế nền đường sắt renames cleanly with language tag (VN)/(TQ)/(EN)."""
    name = build_standardized_filename(
        "1. TB 10001-2016 Quy pham thiet ke nen duong sat.pdf",
        issue_date="2026-12-20",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10001-2016",
        issuer_name="CỤC ĐƯỜNG SẮT QUỐC GIA",
        summary="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert name == "TB 10001-2016 Quy pham thiet ke nen duong sat (VN).pdf"
    assert is_standardized_filename(name) is True
    # Old v2.0.1/v2.0.2 standard filenames without (TQ)/(VN)/(EN) stay eligible for adding language tag
    assert is_standardized_filename("TB 10001-2016 Quy pham thiet ke nen duong sat.pdf") is False

    # Duplicate code in summary is not repeated
    name_dedup = build_standardized_filename(
        "scan_001.pdf",
        issue_date="2016-12-20",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10001-2016",
        summary="TB 10001-2016 Quy phạm thiết kế nền đường sắt",
    )
    assert name_dedup == "TB 10001-2016 Quy pham thiet ke nen duong sat (VN).pdf"

    # Legacy DB record recovery: doc_number was garbled as "1/TB" and doc_type as "Quyết định",
    # but filename still contains "TB 10001-2016" and summary is "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT"
    name_recovered = build_standardized_filename(
        "1_TB 10001-2016_Quy_pham.pdf",
        issue_date="2026-12-20",
        doc_type="Quyết định",
        doc_number="1/TB",
        summary="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert name_recovered == "TB 10001-2016 Quy pham thiet ke nen duong sat (VN).pdf"


def test_other_standards_smart_naming_and_standardized_check() -> None:
    """Vietnamese (TCVN/QCVN), Chinese (TB/T, Q/CR, GB/T), and International (ISO/EN) standards format with (VN)/(TQ)/(EN)."""
    tcvn = build_standardized_filename(
        "tcvn11823.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TCVN 11823-1:2017",
        summary="Thiết kế cầu đường bộ - Phần 1: Yêu cầu chung",
    )
    assert tcvn == "TCVN 11823-1-2017 Thiet ke cau duong bo Phan 1 Yeu cau chung (VN).pdf"
    assert is_standardized_filename(tcvn) is True

    qcvn = build_standardized_filename(
        "qcvn02.pdf",
        doc_type="Quy chuẩn",
        doc_number="QCVN 02:2022/BXD",
        summary="Quy chuẩn kỹ thuật quốc gia về số liệu điều kiện tự nhiên dùng trong xây dựng",
    )
    assert qcvn.startswith("QCVN 02-2022-BXD Quy chuan ky thuat quoc gia")
    assert qcvn.endswith(" (VN).pdf")
    assert is_standardized_filename(qcvn) is True

    tbt = build_standardized_filename(
        "tbt3193.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TB/T 3193-2016",
        summary="Điều kiện kỹ thuật thi công đường sắt",
    )
    assert tbt == "TB-T 3193-2016 Dieu kien ky thuat thi cong duong sat (VN).pdf"
    assert is_standardized_filename(tbt) is True

    qcr = build_standardized_filename(
        "qcr9211.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="Q/CR 9211-2015",
        summary="Quy phạm thiết kế kết cấu bê tông đường sắt",
        document_language="TQ",
    )
    assert qcr == "Q-CR 9211-2015 Quy pham thiet ke ket cau be tong duong sat (TQ).pdf"
    assert is_standardized_filename(qcr) is True

    en_std = build_standardized_filename(
        "en50126.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="EN 50126-1:2017",
        summary="Railway Applications Specification and Demonstration of RAMS",
    )
    assert en_std == "EN 50126-1-2017 Railway Applications Specification and Demonstration of RAMS (EN).pdf"
    assert is_standardized_filename(en_std) is True

    # Vietnamese diacritics in filename must still be flagged as NOT standardized so it gets renamed to ASCII
    assert is_standardized_filename("TB 10001-2016 Quy phạm thiết kế nền đường sắt (VN).pdf") is False

    # Regular Thông báo (administrative notice) is NOT hijacked into standard naming
    tb_admin = build_standardized_filename(
        "scan_tb.pdf",
        issue_date="2026-07-22",
        doc_type="Thông báo",
        doc_number="125/TB-BQLDAĐS",
        summary="Thông báo kết luận cuộc họp tiến độ dự án",
    )
    assert tb_admin.startswith("260722_125-TB-BQLDADS_")
    assert is_standard_doc("Thông báo", "125/TB-BQLDAĐS", "Thông báo kết luận cuộc họp") is False

    # Archive subfolder routing for standards
    assert resolve_ban_qlda_archive_subfolder(doc_type="Tiêu chuẩn", summary="Quy phạm thiết kế nền đường sắt") == "02_Thiet_ke_Du_toan"
    assert resolve_ban_qlda_archive_subfolder(doc_type="Quy chuẩn", summary="Quy chuẩn kỹ thuật quốc gia") == "02_Thiet_ke_Du_toan"


def test_filename_cross_checker_preserves_standard_codes() -> None:
    """filename_cross_checker recognizes TB 10001-2016 as Tiêu chuẩn and never overwrites it with 1/TB."""
    meta = parse_filename_metadata("TB 10001-2016 Quy pham thiet ke nen duong sat.pdf")
    assert meta.doc_number == "TB 10001-2016"
    assert meta.doc_type_hint == "Tiêu chuẩn"
    assert meta.style == "standard_code"

    meta_idx = parse_filename_metadata("1_TB 10001-2016 Quy pham thiet ke nen duong sat.pdf")
    assert meta_idx.doc_number == "TB 10001-2016"
    assert meta_idx.doc_type_hint == "Tiêu chuẩn"
    assert meta_idx.style == "standard_code"

    meta_qcvn = parse_filename_metadata("QCVN 02-2022-BXD So lieu dieu kien tu nhien.pdf")
    assert meta_qcvn.doc_number == "QCVN 02-2022-BXD"
    assert meta_qcvn.doc_type_hint == "Quy chuẩn"

    # Never overwrite an AI-extracted standard code with a bogus non-standard filename guess
    res = ExtractionResult(
        doc_number="TB 10001-2016",
        doc_number_normalized="TB10001-2016",
        doc_type="Tiêu chuẩn",
        summary="Quy phạm thiết kế nền đường sắt",
    )
    res_out, _ = apply_filename_cross_check(res, "1-TB-Quy-pham.pdf")
    assert res_out.doc_number == "TB 10001-2016"


def test_offline_and_ai_reconciliation_for_standards() -> None:
    """Offline extractor & AI reconciler classify TB 10001-2016 as Tiêu chuẩn while preserving real Quyết định."""
    # 1. Offline extraction on cover page text matching user's screenshot
    cover_text = (
        "UDC Tiêu chuẩn công nghiệp của Cộng hoà Nhân Dân Trung Hoa TB\n"
        "TB 10001-2016\n"
        "J447-2016\n"
        "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT\n"
        "Ban hành ngày 20/12/2016   Thực hiện ngày 01/04/2017\n"
    )
    layout = analyze_document_layout(
        [PageContent(page_number=1, raw_text=cover_text, text_source=TextSource.PDF_TEXT)]
    )
    dn_trace = extract_doc_number(layout)
    assert dn_trace.current_value == "TB 10001-2016"

    dt_trace, has_conflict = classify_doc_type(
        layout,
        doc_number_normalized=dn_trace.normalized_value,
        summary_text="QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
    )
    assert dt_trace.current_value == "Tiêu chuẩn"
    assert has_conflict is False

    # 2. AI Vision reconciler repairs misclassified "Quyết định" on TB 10001-2016 -> "Tiêu chuẩn"
    rec_type, rec_grp = _reconcile_technical_dossier_fields(
        "Quyết định",
        "Pháp lý",
        "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
        doc_number="TB 10001-2016",
    )
    assert rec_type == "Tiêu chuẩn"

    # Real Quyết định promulgating a standard MUST remain Quyết định
    qd_type, _ = _reconcile_technical_dossier_fields(
        "Quyết định",
        "Pháp lý",
        "Quy phạm thiết kế nền đường sắt",
        doc_number="1234/QĐ-BGTVT",
    )
    assert qd_type == "Quyết định"

    # 3. Full AI payload conversion + validation (optional issue_date/signer for standards)
    assert is_technical_dossier_doc_type("Tiêu chuẩn") is True
    assert is_technical_dossier_doc_type("Quy chuẩn") is True
    ai_res = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": "TB10001-2016",
            "issue_date": None,
            "doc_type": "Quyết định",
            "issuer_name": "Cục Đường sắt Quốc gia",
            "summary": "QUY PHẠM THIẾT KẾ NỀN ĐƯỜNG SẮT",
            "document_group": "Khác",
        },
        file_path=Path("TB 10001-2016.pdf"),
        page_count=277,
    )
    assert ai_res.doc_number == "TB 10001-2016"
    assert ai_res.doc_type == "Tiêu chuẩn"
    assert ai_res.document_group == "Thiết kế"
    validated = DocumentCrossValidator().validate(ai_res)
    assert "MISSING_OR_INVALID_DATE" not in validated.warning_codes
    assert "MISSING_DOC_NUMBER" not in validated.warning_codes


def test_v202_em_dash_space_year_dual_code_and_boilerplate_edge_cases() -> None:
    """Reproduces every edge case from the 88-PDF railway standard batch screenshot."""
    # 1. Unicode em-dash + paired PJ code: "TB 10002—2017 / PJ 460—2017"
    assert extract_standard_code("TB 10002—2017 / PJ 460—2017") == "TB 10002-2017"
    assert is_standard_code("TB 10002—2017 / PJ 460—2017") is True
    name_tb2 = build_standardized_filename(
        "VB_2 TB 100002 2017.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10002—2017 / PJ 460—2017",
        summary="QUY PHẠM THIẾT KẾ CẦU VÀ CỐNG ĐƯỜNG SẮT",
    )
    assert name_tb2 == "TB 10002-2017 Quy pham thiet ke cau va cong duong sat (VN).pdf"
    assert is_standardized_filename(name_tb2) is True

    # 2. Space-separated year in filename when doc_number is missing: "VB_24 TB 10035 2018.pdf"
    assert extract_standard_code("VB_24 TB 10035 2018") == "TB 10035-2018"
    assert extract_standard_code("VB_27 TB10041 2018") == "TB 10041-2018"
    meta_vb24 = parse_filename_metadata("VB_24 TB 10035 2018.pdf")
    assert meta_vb24.doc_number == "TB 10035-2018"
    assert meta_vb24.doc_type_hint == "Tiêu chuẩn"
    name_vb24 = build_standardized_filename(
        "VB_24 TB 10035 2018.pdf",
        doc_type="Tiêu chuẩn",
        doc_number=None,
        summary="Quy phạm Thiết kế Kết cấu Nền đất Đường sắt Đặc biệt",
    )
    assert name_vb24 == "TB 10035-2018 Quy pham Thiet ke Ket cau Nen dat Duong sat Dac biet (VN).pdf"
    assert is_standardized_filename(name_vb24) is True

    # 3. "Quy chuẩn / Tiêu chuẩn" + Chinese industry boilerplate must NEVER turn into "QCVN Tieu chuan nganh..."
    name_vb3 = build_standardized_filename(
        "VB_3 TB 10003 2016.pdf",
        doc_type="Quy chuẩn / Tiêu chuẩn",
        doc_number=None,
        summary="Tiêu chuẩn ngành của nước Cộng hòa Nhân dân Trung Hoa — TB Quy phạm thiết kế hầm đường sắt",
    )
    assert name_vb3 == "TB 10003-2016 Quy pham thiet ke ham duong sat (VN).pdf"
    assert is_standardized_filename(name_vb3) is True

    # 4. Do NOT corrupt "thiết kế cơ sở bảo trì" into "TKCS bao tri" inside standard titles!
    name_vb21 = build_standardized_filename(
        "VB_21 TB 10028 2016.pdf",
        doc_type="Tiêu chuẩn",
        doc_number="TB 10028-2016",
        summary="Quy phạm thiết kế cơ sở bảo trì đoàn tàu điện động lực",
    )
    assert "TKCS" not in name_vb21
    assert name_vb21 == "TB 10028-2016 Quy pham thiet ke co so bao tri doan tau dien dong luc (VN).pdf"

    # 5. AI payload with em-dash + secondary PJ code normalizes cleanly to "TB 10002-2017"
    ai_res = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": "TB 10002—2017 / PJ 460—2017",
            "issue_date": "2017-01-02",
            "doc_type": "Tiêu chuẩn",
            "issuer_name": "CỤC ĐƯỜNG SẮT NHÀ NƯỚC",
            "summary": "QUY PHẠM THIẾT KẾ CẦU VÀ CỐNG ĐƯỜNG SẮT",
            "document_group": "Thiết kế",
            "document_language": "VN",
        },
        file_path=Path("VB_2 TB 100002 2017.pdf"),
        page_count=331,
    )
    assert ai_res.doc_number == "TB 10002-2017"
    assert ai_res.doc_type == "Tiêu chuẩn"
    assert ai_res.document_language == "VN"


def test_v203_standard_language_tags_tq_vn_en_and_long_path_preservation() -> None:
    """Standards append (TQ)/(VN)/(EN) from AI document_language or folder path (Ban tieng Trung) without truncation."""
    # 1. AI Vision detects Chinese cover ("中华人民共和国行业标准 TB 10504—2018") while translating summary to Vietnamese
    ai_cn = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": True,
            "doc_number": "TB 10504—2018",
            "doc_type": "Tiêu chuẩn",
            "summary": "Phương pháp lập hồ sơ nghiên cứu tiền khả thi, khả thi và thiết kế dự án xây dựng đường sắt",
            "document_group": "Thiết kế",
            "document_language": "TQ",
        },
        file_path=Path(r"E:\Docs\Tieu chuan ky thuat\Ban tieng Trung\VB_67 TB 10504 2018.pdf"),
        page_count=472,
    )
    assert ai_cn.doc_number == "TB 10504-2018"
    assert ai_cn.document_language == "TQ"
    cn_name = build_standardized_filename(
        "VB_67 TB 10504 2018.pdf",
        doc_type=ai_cn.doc_type,
        doc_number=ai_cn.doc_number,
        summary=ai_cn.summary,
        document_language=ai_cn.document_language,
        source_path=Path(r"E:\Docs\Tieu chuan ky thuat\Ban tieng Trung\VB_67 TB 10504 2018.pdf"),
    )
    assert cn_name.startswith("TB 10504-2018 Phuong phap lap ho so nghien cuu tien kha thi")
    assert cn_name.endswith(" (TQ).pdf")
    assert is_standardized_filename(cn_name) is True

    # 2. Previously renamed v2.0.2 file in "Ban tieng Trung" gets " (TQ)" immediately without re-running AI or duplicating code
    upgrade_cn = build_standardized_filename(
        "TB 10020-2017 Tieu chuan thiet ke cong trinh phong chong thien tai.pdf",
        source_path=Path(
            r"E:\Docs\Tieu chuan ky thuat\Ban tieng Trung\TB 10020-2017 Tieu chuan thiet ke cong trinh phong chong thien tai.pdf"
        ),
    )
    assert upgrade_cn == "TB 10020-2017 Tieu chuan thiet ke cong trinh phong chong thien tai (TQ).pdf"
    assert is_standardized_filename(upgrade_cn) is True

    # 3. Re-renaming a file that already ends with (TQ) never produces "(TQ) (TQ)"
    re_cn = build_standardized_filename(
        upgrade_cn,
        doc_type="Tiêu chuẩn",
        doc_number="TB 10020-2017",
        summary="Tiêu chuẩn thiết kế công trình phòng chống thiên tai (TQ)",
        document_language="TQ",
    )
    assert re_cn == upgrade_cn
    assert "(TQ) (TQ)" not in re_cn

    # 4. fit_filename_to_path_limit preserves trailing " (TQ)" even in deeply nested Windows directories!
    deep_dir = Path("E:/" + "/".join(["VeryLongSubfolderName"] * 8))
    fitted = fit_filename_to_path_limit(deep_dir, cn_name, limit=250)
    assert fitted.endswith(" (TQ).pdf")
    assert len(str(deep_dir)) + 1 + len(fitted) + 4 <= 250


def test_v202_adhoc_rename_uses_fast_page_count_and_page1_only_for_thick_standards(
    tmp_path: Path,
    initialized_db,
) -> None:
    """AdHocRenameService uses O(1) get_page_count (never full inspect_document) and renders Page 1 only."""
    from PIL import Image
    import io
    from pdf_doc_manager.application.adhoc_rename_service import AdHocFileItem, AdHocRenameService
    from pdf_doc_manager.config import AiConfig, AutoRenameConfig

    db = initialized_db
    pdf_file = tmp_path / "VB_2 TB 100002 2017.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")

    buf = io.BytesIO()
    Image.new("RGB", (600, 800), color=(255, 255, 255)).save(buf, format="PNG")
    dummy_png = buf.getvalue()

    class _SpyPdfEngine:
        def __init__(self) -> None:
            self.inspect_called = False
            self.page_count_called = False
            self.rendered_pages: list[int] = []

        def get_page_count(self, file_path: Path) -> int:
            self.page_count_called = True
            return 331

        def inspect_document(self, file_path: Path):  # pragma: no cover - must NOT be called!
            self.inspect_called = True
            raise AssertionError("inspect_document must not be called when get_page_count exists!")

        def render_page_image(self, file_path: Path, page_number: int = 1, dpi: int = 150, **kwargs) -> bytes:
            self.rendered_pages.append(int(page_number))
            return dummy_png

    class _StubAiClient:
        def is_configured(self) -> bool:
            return True

        def extract_metadata_from_image(self, jpeg_bytes: bytes, **kwargs) -> dict[str, object]:
            return {
                "is_administrative_document": True,
                "doc_number": "TB 10002—2017 / PJ 460—2017",
                "doc_type": "Tiêu chuẩn",
                "summary": "QUY PHẠM THIẾT KẾ CẦU VÀ CỐNG ĐƯỜNG SẮT",
                "document_language": "VN",
            }

    spy = _SpyPdfEngine()
    svc = AdHocRenameService(db, pdf_engine=spy)  # type: ignore[arg-type]
    item = AdHocFileItem(file_path=pdf_file)
    svc.extract_and_propose_item(
        item,
        rename_config=AutoRenameConfig(),
        ai_config=AiConfig(enabled=True, api_keys=["AIzaSyDummyKeyForTest1234567890"]),
        use_ai=True,
        high_dpi_full_page=False,
        ai_client=_StubAiClient(),
        pdf_engine=spy,  # type: ignore[arg-type]
    )
    assert spy.page_count_called is True
    assert spy.inspect_called is False
    assert spy.rendered_pages == [1]  # NEVER renders page 331 or interior pages!
    assert item.page_count == 331
    assert item.document_language == "VN"
    assert item.proposed_name == "TB 10002-2017 Quy pham thiet ke cau va cong duong sat (VN).pdf"

