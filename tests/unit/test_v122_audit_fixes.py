"""Unit tests for PDF Document Manager v1.2.2 fixes (header lock, issuer cut, filename cross-check,
bid dossier tagging, subst-aware Google Drive Stream detection, default Gemini model)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.config import DEFAULT_GEMINI_MODEL, AiConfig
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, PageContent
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import extract_doc_number
from pdf_doc_manager.infrastructure.extraction.doc_type_classifier import (
    BID_DOC_TYPE,
    apply_bid_dossier_override,
    detect_bid_dossier,
)
from pdf_doc_manager.infrastructure.extraction.filename_cross_checker import (
    apply_filename_cross_check,
    parse_filename_metadata,
)
from pdf_doc_manager.infrastructure.extraction.issuer_parser import (
    extract_issuer,
    is_blacklisted_issuer,
    normalize_issuer_name,
    truncate_issuer_at_title_keywords,
)
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    is_bid_folder_segment,
    is_bid_form_text,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    is_network_or_cloud_stream_path,
    resolve_subst_target,
)


def _layout(text: str):
    page = PageContent(page_number=1, raw_text=text, text_source=TextSource.PDF_TEXT)
    return analyze_document_layout([page])


# ---------------------------------------------------------------------------
# 1. Header lock (doc_number / issue_date) & issuer cut
# ---------------------------------------------------------------------------
def test_header_lock_ignores_cited_doc_number_and_date_after_kinh_gui() -> None:
    text = (
        "BỘ XÂY DỰNG\n"
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
        "Độc lập - Tự do - Hạnh phúc\n"
        "Kính gửi: Ban Quản lý dự án\n"
        "Thực hiện Quyết định số 219/QĐ-TTg ngày 17 tháng 2 năm 2022\n"
        "Số: 888/BXD-KHTC\n"
        "Hà Nội, ngày 5 tháng 3 năm 2024\n"
    )
    layout = _layout(text)
    assert layout.header_locked is True
    texts = [ln.text for ln in layout.number_date_lines()]
    assert all("Kính gửi" not in t and "219/QĐ-TTg" not in t for t in texts)
    assert extract_doc_number(layout).current_value is None
    assert extract_issue_date(layout).current_value is None


def test_header_lock_still_reads_number_and_date_above_body() -> None:
    text = (
        "BỘ XÂY DỰNG\n"
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
        "Số: 888/BXD-KHTC\n"
        "Hà Nội, ngày 5 tháng 3 năm 2024\n"
        "V/v đề nghị báo cáo\n"
        "Căn cứ Quyết định số 219/QĐ-TTg ngày 17 tháng 2 năm 2022\n"
    )
    layout = _layout(text)
    assert extract_doc_number(layout).current_value == "888/BXD-KHTC"
    assert extract_issue_date(layout).current_value == "2024-03-05"


def test_issuer_truncated_before_title_keywords() -> None:
    cut, was_cut = truncate_issuer_at_title_keywords(
        "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT PHÊ DUYỆT HỒ SƠ THIẾT KẾ"
    )
    assert was_cut is True
    assert cut == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert truncate_issuer_at_title_keywords("CỤC ĐƯỜNG SẮT VIỆT NAM V/v xin ý kiến")[0] == (
        "CỤC ĐƯỜNG SẮT VIỆT NAM"
    )
    assert truncate_issuer_at_title_keywords("BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT")[1] is False
    assert normalize_issuer_name("BỘ XÂY DỰNG QUYẾT ĐỊNH về việc phê duyệt") == "BỘ XÂY DỰNG"


def test_issuer_blocks_bid_sentence_fragments() -> None:
    assert is_blacklisted_issuer("Sau khi nghiên cứu E-HSMT, chúng tôi")
    assert is_blacklisted_issuer("tổng hợp giá dự thầu kèm theo.")
    assert is_blacklisted_issuer("HỒ SƠ MỜI THẦU")
    assert normalize_issuer_name("Sau khi nghiên cứu E-HSMT, chúng tôi") is None


def test_extract_issuer_stops_before_title_lines() -> None:
    text = (
        "BỘ GIAO THÔNG VẬN TẢI\n"
        "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
        "QUYẾT ĐỊNH\n"
        "Phê duyệt hồ sơ thiết kế Dự án cầu đường sắt Cẩm Lý\n"
    )
    trace = extract_issuer(_layout(text))
    assert trace.current_value is not None
    assert "PHÊ DUYỆT" not in trace.current_value.upper()
    assert "CẨM LÝ" not in trace.current_value.upper()


# ---------------------------------------------------------------------------
# 2. FilenameMetadataCrossChecker
# ---------------------------------------------------------------------------
def test_parse_filename_metadata_iso_style() -> None:
    meta = parse_filename_metadata("2024-11-05 429 QĐ-BQLDADS Phe duyet ke hoach.pdf")
    assert meta.issue_date == "2024-11-05"
    assert meta.doc_number == "429/QĐ-BQLDADS"
    assert meta.style == "iso"


def test_parse_filename_metadata_compact_and_plain_names() -> None:
    compact = parse_filename_metadata("20251202-UBND-BN- don doc tien do.pdf")
    assert compact.issue_date == "2025-12-02"
    assert compact.doc_number is None
    assert parse_filename_metadata("Bao cao tien do.pdf").issue_date is None
    assert parse_filename_metadata("2024-13-45 12 CV-ABC.pdf").issue_date is None


def test_filename_cross_check_fills_missing_date_and_number() -> None:
    res = ExtractionResult(review_status=ReviewStatus.REVIEW_REQUIRED)
    res, changed = apply_filename_cross_check(res, "2024-11-05 429 QĐ-BQLDADS Phe duyet.pdf")
    assert res.issue_date == "2024-11-05"
    assert res.doc_number == "429/QĐ-BQLDADS"
    assert res.doc_number_normalized == "429/QĐ-BQLDADS"
    assert res.doc_type == "Quyết định"
    assert {"issue_date", "doc_number", "doc_type"} <= set(changed)
    assert res.field_traces["doc_number"].extraction_rule == "filename_doc_number"


def test_filename_cross_check_overrides_cited_number_but_keeps_matching_one() -> None:
    wrong = ExtractionResult(
        doc_number="219/QĐ-TTg",
        doc_number_normalized="219/QĐ-TTG",
        issue_date="2022-02-17",
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    wrong, changed = apply_filename_cross_check(wrong, "2024-11-05 429 QĐ-BQLDADS Phe duyet.pdf")
    assert wrong.doc_number == "429/QĐ-BQLDADS"
    assert wrong.issue_date == "2022-02-17"  # existing date is never overwritten
    assert "doc_number" in changed

    same = ExtractionResult(
        doc_number="429/QĐ-BQLDADS-DA5",
        doc_number_normalized="429/QĐ-BQLDADS-DA5",
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    same, changed2 = apply_filename_cross_check(same, "2024-11-05 429 QĐ-BQLDADS Phe duyet.pdf")
    assert same.doc_number == "429/QĐ-BQLDADS-DA5"
    assert "doc_number" not in changed2


def test_filename_cross_check_respects_locked_fields_and_non_text() -> None:
    res = ExtractionResult(review_status=ReviewStatus.REVIEW_REQUIRED)
    res, changed = apply_filename_cross_check(
        res,
        "2024-11-05 429 QĐ-BQLDADS Phe duyet.pdf",
        locked_fields={"issue_date", "doc_number"},
    )
    assert res.issue_date is None and res.doc_number is None and not changed

    skipped = ExtractionResult(review_status=ReviewStatus.SKIPPED_NON_TEXT)
    skipped, changed2 = apply_filename_cross_check(skipped, "2024-11-05 429 QĐ-BQLDADS.pdf")
    assert skipped.issue_date is None and not changed2


# ---------------------------------------------------------------------------
# 3. Hồ sơ dự thầu, subst-aware cloud detection, default model
# ---------------------------------------------------------------------------
def test_bid_form_and_folder_detection() -> None:
    assert is_bid_form_text("ĐƠN DỰ THẦU\nKính gửi: Ban Quản lý")
    assert is_bid_form_text("BẢNG CÂN ĐỐI KẾ TOÁN năm 2022")
    assert is_bid_folder_segment("HSMT") and is_bid_folder_segment("HSDT - Nha thau")
    assert not is_bid_folder_segment("Buoc CBDA")
    assert detect_bid_dossier(Path(r"D:\X\HSMT\a.pdf"), "") == "bid_folder"
    assert detect_bid_dossier(Path(r"D:\X\Buoc CBDA\a.pdf"), "SƠ YẾU LÝ LỊCH") == "bid_form_phrase"
    assert detect_bid_dossier(Path(r"D:\X\Buoc CBDA\a.pdf"), "QUYẾT ĐỊNH") is None


def test_bid_form_page_clears_birth_year_number_and_date() -> None:
    res = ExtractionResult(
        doc_number="12/1985",
        doc_number_normalized="12/1985",
        issue_date="1985-06-12",
        doc_type="Bằng",
        keywords=["Bằng"],
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    res, changed = apply_bid_dossier_override(
        res,
        file_path=Path(r"D:\X\HSMT\Bang tot nghiep ky su.pdf"),
        page1_text="BẰNG TỐT NGHIỆP ĐẠI HỌC\nSinh ngày 12 tháng 6 năm 1985",
    )
    assert changed is True
    assert res.doc_type == BID_DOC_TYPE == "Hồ sơ dự thầu"
    assert res.doc_number is None and res.issue_date is None
    assert res.field_traces["doc_type"].extraction_rule == "bid_dossier_bid_form_phrase"
    assert res.keywords[0] == BID_DOC_TYPE


def test_bid_folder_keeps_strong_administrative_header() -> None:
    res = ExtractionResult(
        doc_number="429/QĐ-BQLDADS",
        doc_number_normalized="429/QĐ-BQLDADS",
        issue_date="2024-11-05",
        doc_type="Quyết định",
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    res2, changed = apply_bid_dossier_override(
        res, file_path=Path(r"D:\X\HSMT\qd.pdf"), page1_text="QUYẾT ĐỊNH"
    )
    assert changed is False and res2.doc_type == "Quyết định"


def test_bid_folder_without_strong_header_is_tagged() -> None:
    res = ExtractionResult(
        doc_number="5/2020",
        doc_number_normalized="5/2020",
        issue_date="2020-05-01",
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    res, changed = apply_bid_dossier_override(
        res, file_path=Path(r"D:\X\HSDT\hop dong tuong tu.pdf"), page1_text="Hợp đồng tương tự"
    )
    assert changed is True and res.doc_type == BID_DOC_TYPE
    assert res.doc_number is None and res.issue_date is None


def test_subst_drive_detected_as_google_drive_stream_via_query_dos_device() -> None:
    target = r"\??\G:\.shortcut-targets-by-id\1-0zH6mEwubYIIpVgSWy6IdNPgbIHb6T2\11. Cam Ly"

    def fake_query(drive: str) -> str | None:
        return target if drive.upper() == "X:" else r"\Device\HarddiskVolume3"

    real = resolve_subst_target(Path("X:\\Buoc CBDA\\a.pdf"), fake_query)
    assert real is not None
    assert str(real).startswith(r"G:\.shortcut-targets-by-id")
    assert str(real).endswith(r"11. Cam Ly\Buoc CBDA\a.pdf")
    assert is_network_or_cloud_stream_path(Path("X:\\"), fake_query) is True
    assert resolve_subst_target(Path("Y:\\"), fake_query) is None


def test_subst_drive_to_local_folder_is_not_cloud_stream() -> None:
    def fake_query(drive: str) -> str | None:
        return r"\??\C:\Projects\Docs" if drive.upper() == "X:" else None

    assert is_network_or_cloud_stream_path(Path("X:\\"), fake_query) is False


def test_default_gemini_model_is_gemini_35_flash() -> None:
    assert DEFAULT_GEMINI_MODEL == "gemini-flash-lite-latest"
    assert AiConfig().model == "gemini-flash-lite-latest"
    assert AiConfig().enabled is True and AiConfig().api_keys == []
