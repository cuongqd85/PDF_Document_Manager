"""Unit tests for v1.4.28: Bilingual Chinese-Vietnamese LCHNHP railway correspondence
(Viện 4 / V4, Viện 2 / V2, Công ty 3 / CT3, Cục 3 / Cuc3, Số văn bản, last-page CN/VN dates)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_standardized_filename,
)
from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    build_full_page1_high_dpi_jpeg,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine


def test_bilingual_cn_vn_offline_extraction_so_van_ban_and_last_page_dates() -> None:
    """Offline pipeline extracts 'Số văn bản: 068/2026/SIYUANLAOHEHAIYAN' and last-page CN/VN dates."""
    pipe = AdminDocumentExtractionPipeline()
    ts = list(TextSource)[0]

    p1 = (
        "中铁第四勘察设计院集团有限公司\n"
        "CÔNG TY HỮU HẠN TẬP ĐOÀN VIỆN KHẢO SÁT VÀ THIẾT KẾ SỐ 4 ĐƯỜNG SẮT TRUNG QUỐC\n"
        "Ban Hỗ trợ lập Dự án nghiên cứu khả thi Tuyến đường sắt Lào Cai – Hà Nội – Hải Phòng\n"
        "四院老河海研〔2026〕068号\n"
        "Số văn bản: 068/2026/SIYUANLAOHEHAIYAN\n"
        "CÔNG VĂN\n"
        "V/v: Cung cấp kết quả sơ bộ lựa chọn vị trí mỏ vật liệu và bãi đổ thải trong giai đoạn "
        "nghiên cứu khả thi Dự án đường sắt Lào Cai – Hà Nội – Hải Phòng\n"
        "Kính gửi: Ban Quản lý Dự án Đường sắt Việt Nam\n"
    )
    p2_arabic = "Trân trọng cảm ơn!\n2026年3月15日\n"
    res = pipe.extract(
        [
            PageContent(page_number=1, raw_text=p1, text_source=ts),
            PageContent(page_number=2, raw_text=p2_arabic, text_source=ts),
        ],
        Path("lchnhp_068.pdf"),
    )
    assert res.doc_number == "068/2026/SIYUANLAOHEHAIYAN"
    assert res.issue_date == "2026-03-15"
    assert res.doc_type == "Công văn"

    # Also supports Hanzi numeral date on last page ("二〇二六年三月十五日")
    p2_hanzi = "中铁第四勘察设计院集团有限公司\n二〇二六年三月十五日\n"
    res_hz = pipe.extract(
        [
            PageContent(page_number=1, raw_text=p1, text_source=ts),
            PageContent(page_number=2, raw_text=p2_hanzi, text_source=ts),
        ],
        Path("lchnhp_068_hz.pdf"),
    )
    assert res_hz.issue_date == "2026-03-15"

    # Chinese-only doc number fallback when Vietnamese line is absent
    p1_cn_only = "中铁二院工程集团有限责任公司\n二院老河海研〔2026〕012号\nCÔNG VĂN\nV/v: Báo cáo hướng tuyến\n"
    res_cn = pipe.extract(
        [
            PageContent(page_number=1, raw_text=p1_cn_only, text_source=ts),
            PageContent(page_number=2, raw_text="Ngày 02 tháng 04 năm 2026\n", text_source=ts),
        ],
        Path("lchnhp_012.pdf"),
    )
    assert res_cn.doc_number == "二院老河海研〔2026〕012号"
    assert res_cn.issue_date == "2026-04-02"


def test_compact_v4_v2_ct3_cuc3_naming_and_lchnhp_shorthand() -> None:
    """Compact Option-2 naming maps Viện 4 -> V4, Viện 2 -> V2, Công ty 3 -> CT3, Cục 3 -> Cuc3 cleanly."""
    # 1. Viện 4 (SIYUANLAOHEHAIYAN) -> 068-V4 + complete "mo vat lieu va bai do thai"
    f_v4 = build_standardized_filename(
        "scan.pdf",
        issue_date="2026-03-15",
        doc_type="Công văn",
        doc_number="068/2026/SIYUANLAOHEHAIYAN",
        issuer_name="Công ty Hữu hạn Tập đoàn Viện Khảo sát và Thiết kế số 4 Đường sắt Trung Quốc",
        summary=(
            "V/v: Cung cấp kết quả sơ bộ lựa chọn vị trí mỏ vật liệu và bãi đổ thải "
            "trong giai đoạn nghiên cứu khả thi Dự án đường sắt Lào Cai – Hà Nội – Hải Phòng"
        ),
    )
    assert f_v4 == "260315_CV_068-V4_Cung cap ket qua so bo lua chon vi tri mo vat lieu va bai do thai.pdf"
    assert is_standardized_filename(f_v4) is True

    # 2. Viện 2 (ERYUAN / CREEC) -> 012-V2 + LCHNHP shorthand
    f_v2 = build_standardized_filename(
        "scan.pdf",
        issue_date="2026-04-02",
        doc_type="Công văn",
        doc_number="012/2026/ERYUANLAOHEHAIYAN",
        issuer_name="Viện Khảo sát và Thiết kế số 2 Đường sắt Trung Quốc",
        summary="V/v cung cấp hồ sơ hướng tuyến đoạn ga Lào Cai dự án đường sắt Lào Cai - Hà Nội - Hải Phòng",
    )
    assert f_v2 == "260402_CV_012-V2_Cung cap ho so huong tuyen doan ga Lao Cai duong sat LCHNHP.pdf"
    assert is_standardized_filename(f_v2) is True

    # 3. Công ty 3 (SANGONGSI / Công ty số 3) -> 005-CT3
    f_ct3 = build_standardized_filename(
        "scan.pdf",
        issue_date="2026-05-10",
        doc_type="Công văn",
        doc_number="005/2026/SANGONGSI",
        issuer_name="Công ty số 3 Đường sắt Trung Quốc",
        summary="V/v đề nghị bàn giao mặt bằng thi công cầu vượt sông",
    )
    assert f_ct3 == "260510_CV_005-CT3_De nghi ban giao mat bang thi cong cau vuot song.pdf"
    assert is_standardized_filename(f_ct3) is True

    # 4. Cục 3 (中铁三局 / Tập đoàn Cục 3) -> 018-Cuc3
    f_cuc3 = build_standardized_filename(
        "scan.pdf",
        issue_date="2026-06-01",
        doc_type="Công văn",
        doc_number="中铁三局〔2026〕018号",
        issuer_name="Tập đoàn Cục 3 Đường sắt Trung Quốc",
        summary="V/v kế hoạch huy động thiết bị thi công gói thầu XL-01",
    )
    assert f_cuc3 == "260601_CV_018-Cuc3_Ke hoach huy dong thiet bi thi cong goi thau XL 01.pdf"
    assert is_standardized_filename(f_cuc3) is True

    # 5. Standard Vietnamese doc numbers remain 100% unaffected
    f_vn = build_standardized_filename(
        "scan.pdf",
        issue_date="2024-04-26",
        doc_type="Quyết định",
        doc_number="491/QĐ-BGTVT",
        issuer_name="Bộ Giao thông vận tải",
        summary="Phê duyệt Dự án cầu đường sắt Cẩm Lý",
    )
    assert f_vn == "240426_491-QD-BGTVT_Phe duyet Du an cau duong sat Cam Ly.pdf"


def test_full_page1_high_dpi_with_last_page_footer_stitches_2page_pdf(tmp_path: Path) -> None:
    """When include_last_page_footer=True on a 2-page PDF, bottom signature strip of page 2 is appended."""
    pdf_path = tmp_path / "bilingual_2p.pdf"
    p1 = Image.new("RGB", (400, 600), "white")
    p2 = Image.new("RGB", (400, 600), "white")
    p1.save(pdf_path, "PDF", save_all=True, append_images=[p2])

    eng = create_pdf_engine()
    jpg_p1 = build_full_page1_high_dpi_jpeg(eng, pdf_path, page_count=2, include_last_page_footer=False)
    jpg_both = build_full_page1_high_dpi_jpeg(eng, pdf_path, page_count=2, include_last_page_footer=True)
    assert len(jpg_p1) > 100 and len(jpg_both) > 100
    import io

    h1 = Image.open(io.BytesIO(jpg_p1)).height
    h2 = Image.open(io.BytesIO(jpg_both)).height
    assert h2 > h1
