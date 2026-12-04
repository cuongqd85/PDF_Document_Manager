"""Unit tests for MainDocumentBoundaryDetector and main-doc-only extraction scoping (9.1-9.7)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.extraction.main_document_boundary_detector import (
    MainDocumentBoundaryDetector,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)


def _page(num: int, text: str, *, source: TextSource = TextSource.PDF_TEXT, ocr_conf: float | None = None) -> PageContent:
    return PageContent(
        page_number=num,
        raw_text=text,
        text_source=source,
        ocr_confidence=ocr_conf,
    )


def test_9_1_single_page_main_document_no_spurious_warnings() -> None:
    pages = [
        _page(
            1,
            (
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 120/QĐ-UBND\n"
                "Hà Nội, ngày 10 tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc phê duyệt báo cáo nghiên cứu khả thi\n"
                "Điều 1. Phê duyệt dự án.\n"
                "CHỦ TỊCH\n"
                "Trần Văn Bình\n"
                "Nơi nhận:\n"
                "- Lưu: VT.\n"
            ),
        )
    ]
    detector = MainDocumentBoundaryDetector()
    boundary = detector.detect(pages)

    assert boundary.start_page == 1
    assert boundary.end_page == 1
    assert boundary.main_pages == [1]
    assert boundary.skipped_pages == []
    assert boundary.is_uncertain is False
    assert boundary.confidence == 1.0

    result = AdminDocumentExtractionPipeline().extract(pages, Path("single.pdf"))
    assert result.doc_number == "120/QĐ-UBND"
    assert result.signer_name == "Trần Văn Bình"
    assert WarningCode.MAIN_DOCUMENT_BOUNDARY_UNCERTAIN.value not in result.warning_codes


def test_9_2_multipage_main_5_pages_plus_appendix_page_6() -> None:
    pages = [
        _page(
            1,
            (
                "BỘ GIAO THÔNG VẬN TẢI\n"
                "Số: 500/QĐ-BGTVT\n"
                "Hà Nội, ngày 12 tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc phê duyệt thiết kế kỹ thuật tuyến metro số 2\n"
                "Điều 1. Quy mô đầu tư xây dựng công trình.\n"
                "Xây dựng tuyến đường sắt đô thị theo tiêu chuẩn kỹ thuật.\n"
            ),
        ),
        _page(
            2,
            "Điều 2. Tổ chức thực hiện nhiệm vụ khảo sát địa chất và thiết kế.\n"
            "Các đơn vị tư vấn chịu trách nhiệm tuân thủ quy chuẩn kỹ thuật hiện hành.\n",
        ),
        _page(
            3,
            "Điều 3. Phương án bố trí mặt bằng nhà ga và kết cấu hạ tầng chạy tàu.\n"
            "Ban Quản lý dự án phối hợp chặt chẽ với địa phương.\n",
        ),
        _page(
            4,
            "Điều 4. Kinh phí thực hiện và kiểm soát chất lượng nghiệm thu.\n"
            "Nguồn vốn ngân sách nhà nước được phân bổ theo kế hoạch.\n",
        ),
        _page(
            5,
            (
                "Điều 5. Điều khoản thi hành và hiệu lực áp dụng.\n"
                "Các cơ quan liên quan chịu trách nhiệm thi hành Quyết định này.\n"
                "THỨ TRƯỞNG\n"
                "Nguyễn Quốc Hùng\n"
                "Nơi nhận:\n"
                "- Bộ trưởng (để b/c);\n"
                "- Lưu: VT, KH.\n"
            ),
        ),
        _page(
            6,
            (
                "PHỤ LỤC I\n"
                "(Kèm theo Quyết định số 500/QĐ-BGTVT ngày 12/05/2026)\n"
                "DANH MỤC BẢNG KÊ KHỐI LƯỢNG\n"
                "STT | Hạng mục | Đơn vị tính\n"
            ),
        ),
    ]

    result = AdminDocumentExtractionPipeline().extract(pages, Path("main5_app6.pdf"))
    assert result.boundary is not None
    assert result.boundary.main_pages == [1, 2, 3, 4, 5]
    assert result.boundary.attachment_start_page == 6
    assert result.boundary.attachment_kind == "APPENDIX"
    assert result.boundary.skipped_pages == [6]
    assert result.signer_name == "Nguyễn Quốc Hùng"
    assert result.doc_number == "500/QĐ-BGTVT"


def test_9_3_main_3_pages_plus_appendix_4_to_20_never_leaks_appendix_metadata() -> None:
    pages = [
        _page(
            1,
            (
                "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                "Số: 33/CV-BQLDAĐS\n"
                "Hà Nội, ngày 14 tháng 05 năm 2026\n"
                "V/v góp ý phương án giải phóng mặt bằng\n"
                "Kính gửi: Ủy ban nhân dân Quận Đống Đa.\n"
                "Ban Quản lý dự án đề nghị xem xét nội dung dưới đây.\n"
            ),
        ),
        _page(
            2,
            "2. Phạm vi ranh giới thu hồi đất phục vụ thi công nhà ga ngầm.\n"
            "Các mốc giới đã được cắm ngoài thực địa theo hồ sơ.\n",
        ),
        _page(
            3,
            (
                "Đề nghị Quý cơ quan phối hợp triển khai đúng tiến độ.\n"
                "Trân trọng cảm ơn./.\n"
                "GIÁM ĐỐC\n"
                "Phạm Đức Thắng\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu: VT.\n"
            ),
        ),
        _page(
            4,
            (
                "PHỤ LỤC\n"
                "(Kèm theo Công văn số 33/CV-BQLDAĐS)\n"
                "BẢNG TỔNG HỢP SỐ LIỆU\n"
                "GIÁM ĐỐC TƯ VẤN\n"
                "Lê Sai Người Ký\n"
            ),
        ),
    ]
    for pnum in range(5, 21):
        pages.append(_page(pnum, f"STT | Hạng mục phụ lục trang {pnum} | Khối lượng | Ghi chú"))

    result = AdminDocumentExtractionPipeline().extract(pages, Path("app4_20.pdf"))
    assert result.boundary is not None
    assert result.boundary.main_pages == [1, 2, 3]
    assert result.boundary.skipped_pages == list(range(4, 21))
    assert result.signer_name == "Phạm Đức Thắng"
    assert result.doc_number == "33/CV-BQLDAĐS"


def test_9_4_main_4_pages_plus_drawings_5_to_30() -> None:
    pages = [
        _page(
            1,
            (
                "SỞ XÂY DỰNG HÀ NỘI\n"
                "Số: 88/TB-SXD\n"
                "Hà Nội, ngày 15 tháng 05 năm 2026\n"
                "THÔNG BÁO\n"
                "Về việc thẩm định thiết kế bản vẽ thi công\n"
                "Kính gửi: Ban Quản lý dự án.\n"
            ),
        ),
        _page(2, "2. Nội dung kiểm tra kết cấu công trình cầu cạn và nhà ga.\n" * 3),
        _page(3, "3. Yêu cầu hoàn thiện hồ sơ trước khi khởi công xây dựng.\n" * 3),
        _page(
            4,
            (
                "Thông báo có hiệu lực kể từ ngày ban hành.\n"
                "PHÓ GIÁM ĐỐC\n"
                "Vũ Minh Tuấn\n"
                "Nơi nhận:\n"
                "- Lưu: VT.\n"
            ),
        ),
    ]
    for pnum in range(5, 31):
        pages.append(
            _page(
                pnum,
                f"BẢN VẼ THI CÔNG\nMẶT BẰNG TUYẾN ĐƯỜNG SẮT\nTỶ LỆ 1:500\nSỐ HIỆU BẢN VẼ: BV-{pnum}",
            )
        )

    result = AdminDocumentExtractionPipeline().extract(pages, Path("drawings_30.pdf"))
    assert result.boundary is not None
    assert result.boundary.main_pages == [1, 2, 3, 4]
    assert result.boundary.attachment_start_page == 5
    assert result.boundary.attachment_kind == "DRAWING"
    assert result.boundary.skipped_pages == list(range(5, 31))
    assert result.signer_name == "Vũ Minh Tuấn"


def test_9_5_cong_van_plus_attachment_plus_second_doc() -> None:
    pages = [
        _page(
            1,
            (
                "BỘ TÀI CHÍNH\n"
                "Số: 101/CV-BTC\n"
                "Hà Nội, ngày 02 tháng 05 năm 2026\n"
                "V/v bố trí kế hoạch vốn thanh toán dự án đường sắt\n"
                "Kính gửi: Bộ Giao thông vận tải.\n"
                "Căn cứ Luật Đầu tư công và các quy định hiện hành.\n"
            ),
        ),
        _page(
            2,
            (
                "Bộ Tài chính thông báo để Bộ Giao thông vận tải triển khai thực hiện.\n"
                "THỨ TRƯỞNG\n"
                "Hoàng Thị Mai\n"
                "Nơi nhận:\n"
                "- Như trên;\n"
                "- Lưu: VT.\n"
            ),
        ),
        _page(
            3,
            (
                "TÀI LIỆU KÈM THEO\n"
                "DANH MỤC HỒ SƠ GIẢI NGÂN\n"
                "(Kèm theo Công văn số 101/CV-BTC)\n"
            ),
        ),
    ]
    for pnum in range(4, 9):
        pages.append(_page(pnum, f"Trang hồ sơ đính kèm {pnum}: Hóa đơn thanh toán"))
    # Pages 9..15: completely separate second decision
    pages.append(
        _page(
            9,
            (
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 999/QĐ-BXD\n"
                "Hà Nội, ngày 20 tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc ban hành tiêu chuẩn khác\n"
            ),
        )
    )
    for pnum in range(10, 16):
        pages.append(_page(pnum, f"Nội dung văn bản thứ hai trang {pnum}"))

    result = AdminDocumentExtractionPipeline().extract(pages, Path("cv_att_doc2.pdf"))
    assert result.boundary is not None
    assert result.boundary.main_pages == [1, 2]
    assert result.boundary.attachment_start_page == 3
    assert result.boundary.attachment_kind == "ATTACHMENT"
    assert result.boundary.skipped_pages == list(range(3, 16))
    # Strictly first Công văn metadata, NEVER 999/QĐ-BXD
    assert result.doc_number == "101/CV-BTC"
    assert result.doc_type == "Công văn"
    assert result.signer_name == "Hoàng Thị Mai"


def test_9_6_uncertain_boundary_marks_review_required_no_guessing() -> None:
    pages = [
        _page(
            1,
            (
                "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
                "Số: 210/CV-UBND\n"
                "Hà Nội, ngày 18 tháng 05 năm 2026\n"
                "V/v kiểm tra hiện trạng tuyến\n"
            ),
            source=TextSource.OCR,
            ocr_conf=0.90,
        ),
        _page(
            2,
            "DANH MỤC\nNội dung không rõ là tiếp tục văn bản hay phụ lục.\n" * 4,
            source=TextSource.OCR,
            ocr_conf=0.45,  # low OCR quality triggers uncertainty
        ),
    ]

    result = AdminDocumentExtractionPipeline().extract(pages, Path("uncertain.pdf"))
    assert result.boundary is not None
    assert result.boundary.is_uncertain is True
    assert 2 in result.boundary.uncertain_pages
    assert WarningCode.MAIN_DOCUMENT_BOUNDARY_UNCERTAIN.value in result.warning_codes
    assert result.review_status == ReviewStatus.REVIEW_REQUIRED


def test_9_7_long_main_document_12_pages_not_truncated_by_mid_doc_title_mention() -> None:
    pages = [
        _page(
            1,
            (
                "BỘ GIAO THÔNG VẬN TẢI\n"
                "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
                "Độc lập - Tự do - Hạnh phúc\n"
                "Số: 777/QĐ-BGTVT\n"
                "Hà Nội, ngày 22 tháng 05 năm 2026\n"
                "QUYẾT ĐỊNH\n"
                "Về việc phê duyệt quy chế vận hành an toàn đường sắt đô thị\n"
                "Điều 1. Phạm vi điều chỉnh và đối tượng áp dụng.\n"
            ),
        )
    ]
    for pnum in range(2, 12):
        # Page 5 contains a mention of a title inside prose; must NOT trigger premature cutoff
        extra = (
            "Giám đốc Ban Quản lý dự án có trách nhiệm rà soát định kỳ hồ sơ an toàn.\n"
            if pnum == 5
            else ""
        )
        pages.append(
            _page(
                pnum,
                (
                    f"Điều {pnum}. Quy định chi tiết về công tác kiểm tra và báo cáo kỹ thuật.\n"
                    f"{extra}"
                    f"Trang {pnum}/12 - Các đơn vị trực thuộc tổ chức thực hiện nghiêm túc.\n"
                    f"Bảo đảm chất lượng và tiến độ dự án theo đúng quy định của pháp luật.\n"
                ),
            )
        )
    pages.append(
        _page(
            12,
            (
                "Điều 12. Quyết định này có hiệu lực kể từ ngày ký ban hành.\n"
                "Các đơn vị liên quan chịu trách nhiệm thi hành Quyết định này.\n"
                "BỘ TRƯỞNG\n"
                "Đặng Văn Khoa\n"
                "Nơi nhận:\n"
                "- Thủ tướng Chính phủ;\n"
                "- Lưu: VT.\n"
            ),
        )
    )

    result = AdminDocumentExtractionPipeline().extract(pages, Path("long12.pdf"))
    assert result.boundary is not None
    assert result.boundary.main_pages == list(range(1, 13))
    assert result.boundary.skipped_pages == []
    assert result.boundary.is_uncertain is False
    assert result.signer_name == "Đặng Văn Khoa"
