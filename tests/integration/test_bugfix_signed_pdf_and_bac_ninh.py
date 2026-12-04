"""Real pypdfium2 + Tesseract 5 integration tests for all 14 PDF scenarios & UBND Bac Ninh sample."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.search_service import SearchService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode, PdfType, ReviewStatus, WarningCode
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.date_parser import format_date_ddmmyyyy
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from tests.fixtures.pdf_factory import create_text_pdf

pytestmark = pytest.mark.real_tesseract


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_font(size: int = 24, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\tahomabd.ttf"]
        if bold
        else [r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\tahoma.ttf"]
    )
    for fp in candidates:
        if Path(fp).is_file():
            return ImageFont.truetype(fp, size=size)
    return ImageFont.load_default()


def _render_bac_ninh_two_col_scan_page(
    *,
    doc_number_text: str = "Số: 8291/UBND-KTN",
    date_text: str = "Bắc Ninh, ngày 29 tháng 7 năm 2026",
    red_stamp_on_number: bool = True,
    red_stamp_near_date: bool = True,
    add_digital_sig_panel: bool = True,
    blank_text_layer_header: bool = False,
) -> Image.Image:
    """Build a crisp 1654x2339 (~200 DPI A4) Vietnamese 2-column administrative page image."""
    w, h = 1654, 2339
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    f_reg = _load_font(28)
    f_bold = _load_font(28, bold=True)
    f_small = _load_font(25)

    # Top 2-column official header
    if not blank_text_layer_header:
        draw.text((140, 110), "ỦY BAN NHÂN DÂN", fill="black", font=f_bold)
        draw.text((160, 152), "TỈNH BẮC NINH", fill="black", font=f_bold)
        draw.line([(170, 200), (370, 200)], fill="black", width=2)

    draw.text((760, 110), "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", fill="black", font=f_bold)
    draw.text((880, 152), "Độc lập - Tự do - Hạnh phúc", fill="black", font=f_bold)
    draw.line([(890, 200), (1290, 200)], fill="black", width=2)

    # Doc number & Date (optionally stamped in red ink as happens in signed eOffice PDFs)
    num_color = (205, 25, 25) if blank_text_layer_header else (15, 15, 15)
    date_color = (205, 25, 25) if blank_text_layer_header else (15, 15, 15)
    draw.text((145, 235), doc_number_text, fill=num_color, font=f_bold)
    draw.text((790, 235), date_text, fill=date_color, font=f_small)

    # Red round seal near bottom or slightly touching corner without erasing text
    if red_stamp_on_number:
        draw.ellipse([75, 215, 138, 278], outline=(215, 35, 35), width=3)
    if red_stamp_near_date:
        draw.ellipse([1420, 215, 1500, 295], outline=(215, 35, 35), width=3)

    if not blank_text_layer_header:
        draw.text(
            (110, 340),
            "V/v khẩn trương hoàn thành công tác bồi thường GPMB",
            fill="black",
            font=f_bold,
        )
        draw.text(
            (165, 382),
            "dự án cầu đường sắt Cẩm Lý.",
            fill="black",
            font=f_bold,
        )
        draw.text(
            (210, 465),
            "Kính gửi: Sở Tài chính; Ban QLDA Giao thông tỉnh Bắc Ninh.",
            fill="black",
            font=f_reg,
        )
        y = 560
        body_lines = [
            "Thực hiện Công văn số 2591/UBND-KTN ngày 22/7/2026 của Chủ tịch UBND tỉnh",
            "Bắc Ninh về việc đẩy nhanh tiến độ giải phóng mặt bằng các dự án trọng điểm;",
            "Chủ tịch UBND tỉnh yêu cầu các cơ quan, đơn vị khẩn trương hoàn thành trước ngày 15/8/2026.",
            "Cơ quan thực hiện chịu trách nhiệm toàn diện trước Chủ tịch UBND tỉnh.",
        ]
        for ln in body_lines:
            draw.text((110, y), ln, fill="black", font=f_reg)
            y += 46

        draw.text((110, 940), "Nơi nhận:", fill="black", font=f_bold)
        draw.text((110, 982), "- Như trên;", fill="black", font=f_small)
        draw.text((110, 1020), "- Lưu: VT, KTN.", fill="black", font=f_small)
        draw.text((1020, 940), "KT. CHỦ TỊCH", fill="black", font=f_bold)
        draw.text((1000, 982), "PHÓ CHỦ TỊCH", fill="black", font=f_bold)
        draw.text((1010, 1140), "Đào Quang Khải", fill="black", font=f_bold)

    if add_digital_sig_panel:
        draw.rectangle([900, 1220, 1520, 1380], outline=(200, 30, 30), width=3)
        draw.text((920, 1235), "Ký bởi: UBND tỉnh Bắc Ninh", fill=(200, 30, 30), font=f_small)
        draw.text((920, 1275), "Cơ quan: Văn phòng UBND tỉnh Bắc Ninh", fill=(200, 30, 30), font=f_small)
        draw.text((920, 1315), "Thời gian ký: 30/07/2026 09:45:12", fill=(200, 30, 30), font=f_small)

    return img


def _build_pdf_with_text_layer_plus_red_stamp_header(out_path: Path) -> None:
    """Create a hybrid PDF where body has clean PDF_TEXT layer, header has blank 'Số: .../UBND-KTN'
    and a stamped red overlay image holds real '8291/UBND-KTN' and 'Bắc Ninh, ngày 29 tháng 7 năm 2026'.
    """
    # Step 1: Create PDF text layer via PIL/pypdfium2? Use raw PDF builder from pdf_factory style with Form XObject or overlay:
    # Even simpler & 100% realistic PDF: embed an image via minimal PDF writer that has BOTH the Content text operators AND an inline/XObject stamp OR use pypdfium2 read-only after creating via standard PDF objects!
    raw_img = _render_bac_ninh_two_col_scan_page(
        doc_number_text="Số: 8291/UBND-KTN",
        date_text="Bắc Ninh, ngày 29 tháng 7 năm 2026",
        red_stamp_on_number=True,
        red_stamp_near_date=True,
        add_digital_sig_panel=True,
        blank_text_layer_header=True,
    )
    # Crop just top header PNG/JPEG RGB stream + full page PDF with invisible/stamped text layer
    w, h = raw_img.size  # 1654 x 2339 -> in PDF pts: 595 x 842
    rgb_bytes = raw_img.tobytes()

    body_text_lines = [
        "UY BAN NHAN DAN TINH BAC NINH",
        "So: ....../UBND-KTN",
        "Bac Ninh, ngay ... thang ... nam 2026",
        "V/v khan truong hoan thanh cong tac boi thuong GPMB du an cau duong sat Cam Ly.",
        "Kinh gui: So Tai chinh; Ban QLDA Giao thong tinh Bac Ninh.",
        "Thuc hien Cong van so 2591/UBND-KTN ngay 22/7/2026 cua Chu tich UBND tinh.",
        "Noi nhan:",
        "- Nhu tren; - Luu: VT.",
        "Ky boi: UBND tinh Bac Ninh",
        "Thoi gian ky: 30/07/2026 09:45:12",
    ]
    text_ops = ["BT", "/F1 11 Tf", "50 790 Td"]
    for idx, line in enumerate(body_text_lines):
        if idx > 0:
            text_ops.append("0 -18 Td")
        esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        text_ops.append(f"({esc}) Tj")
    text_ops.append("ET")
    # Paint white backdrop only? No! Paint image ON TOP so visual page shows the crisp stamped header + body!
    stream_ops = (
        "\n".join(text_ops)
        + f"\nq\n595 0 0 842 0 0 cm\n/Im1 Do\nQ\n"
    ).encode("latin-1")

    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> /XObject << /Im1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        (
            f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length {len(rgb_bytes)} >>\nstream\n".encode("ascii")
            + rgb_bytes
            + b"\nendstream"
        ),
        (
            f"<< /Length {len(stream_ops)} >>\nstream\n".encode("ascii")
            + stream_ops
            + b"\nendstream"
        ),
    ]
    chunks: list[bytes] = [b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"]
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(sum(len(c) for c in chunks))
        chunks.append(f"{idx} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref_pos = sum(len(c) for c in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")]
    for off in offsets[1:]:
        xref.append(f"{off:010d} 00000 n \n".encode("ascii"))
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode("ascii")
    out_path.write_bytes(b"".join(chunks + xref + [trailer]))


def test_real_bac_ninh_scanned_multipage_with_appendix_and_citations(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """Section 14 + Section 13 (scan, red stamp, citations 2591 & 22/7/2026, two-column, appendix)."""
    ocr_engine = OcrEngineFactory.create(tmp_config.ocr)
    if not ocr_engine.is_available("vie+eng"):
        pytest.skip("Tesseract vie+eng chưa cài đặt.")

    pdf_dir = tmp_path / "bac_ninh_scan"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "8291_UBND_KTN_scan.pdf"

    page1 = _render_bac_ninh_two_col_scan_page(
        doc_number_text="Số: 8291/UBND-KTN",
        date_text="Bắc Ninh, ngày 29 tháng 7 năm 2026",
        red_stamp_on_number=True,
        red_stamp_near_date=True,
        add_digital_sig_panel=True,
    )
    # Page 2 & Page 3: Appendix table/drawing -> should trigger early-stop boundary at page 2 and skip OCR for page 3
    page2 = Image.new("RGB", (1654, 2339), "white")
    draw2 = ImageDraw.Draw(page2)
    f_b = _load_font(34, bold=True)
    draw2.text((620, 140), "PHỤ LỤC I", fill="black", font=f_b)
    draw2.text((400, 220), "DANH MỤC BẢN VẼ VÀ KHỐI LƯỢNG GPMB", fill="black", font=f_b)

    page3 = Image.new("RGB", (1654, 2339), "white")
    draw3 = ImageDraw.Draw(page3)
    draw3.text((600, 140), "PHỤ LỤC II - BẢN VẼ CẦU ĐƯỜNG SẮT", fill="black", font=f_b)

    page1.save(pdf_path, "PDF", save_all=True, append_images=[page2, page3], resolution=200.0)
    sha_before = _sha256(pdf_path)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    ext_svc = ExtractionService(initialized_db)
    res, run = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ocr_mode=OcrMode.AUTO,
    )

    # Exact Section 14 assertions
    assert res.doc_number_normalized == "8291/UBND-KTN"
    assert "8221" not in (res.doc_number_normalized or "")
    assert "2591" not in (res.doc_number_normalized or "")
    assert res.issue_date == "2026-07-29"
    assert format_date_ddmmyyyy(res.issue_date) == "29/07/2026"
    assert res.doc_type == "Công văn"
    assert res.issuer_name is not None and "BẮC NINH" in res.issuer_name.upper()
    assert res.summary is not None
    assert "bồi thường" in res.summary.lower() and "cẩm lý" in res.summary.lower()
    assert "Nơi nhận" not in res.summary

    # Boundary & OCR early-stop
    assert res.boundary is not None
    assert res.boundary.main_pages == [1]
    assert res.boundary.skipped_pages == [2, 3]
    assert res.boundary.stopped_early_ocr is True

    # Traceability
    dn_tr = res.field_traces["doc_number"]
    assert dn_tr.candidates
    assert dn_tr.bbox is not None
    assert dn_tr.confidence_breakdown is not None

    # DB integrity, FTS5 search, Lock preservation, Excel Export & Backup
    assert len(SearchService(initialized_db).search("Cam Ly", limit=10)) >= 1
    ReviewService(initialized_db).edit_field(doc.id, "doc_number", "8291/UBND-KTN", lock=True)
    ext_svc.extract_document(doc.id, enable_header_ocr=True, ocr_config=tmp_config.ocr)
    assert DocumentRepository(initialized_db).get_by_id(doc.id).doc_number == "8291/UBND-KTN"  # type: ignore[union-attr]

    xlsx = ExcelExportService(initialized_db).export(
        ExcelExportRequest(output_path=tmp_path / "out.xlsx", export_all=True)
    )
    assert xlsx.exported_count == 1
    bkp = BackupService(initialized_db, tmp_config).create_backup(tmp_path / "bkp.zip")
    assert BackupService(initialized_db, tmp_config).verify_backup(bkp.zip_path).is_valid is True

    assert initialized_db.check_integrity() == (True, ["ok"])
    assert _sha256(pdf_path) == sha_before


def test_real_digitally_signed_pdf_with_incomplete_header_text_recovers_number_and_date(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """Section 13 Case 6 & Lỗi 2: Good body text layer + missing header text -> Header OCR recovers 8291 & 29/07/2026."""
    ocr_engine = OcrEngineFactory.create(tmp_config.ocr)
    if not ocr_engine.is_available("vie+eng"):
        pytest.skip("Tesseract vie+eng chưa cài đặt.")

    pdf_dir = tmp_path / "signed_hybrid"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "8291_signed_missing_header_text.pdf"
    _build_pdf_with_text_layer_plus_red_stamp_header(pdf_path)
    sha_before = _sha256(pdf_path)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    ext_svc = ExtractionService(initialized_db)
    res, _ = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ocr_mode=OcrMode.AUTO,
    )

    assert res.doc_number_normalized == "8291/UBND-KTN"
    assert res.issue_date == "2026-07-29"
    assert format_date_ddmmyyyy(res.issue_date) == "29/07/2026"
    assert res.field_traces["doc_number"].candidates
    assert res.field_traces["issue_date"].candidates
    assert _sha256(pdf_path) == sha_before


def test_real_signed_text_pdf_preserves_header_and_ignores_signature_timestamp(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """Section 13 Case 4 & 13: Signed text PDF extracts header date 29/07/2026, not signature timestamp or body date."""
    pdf_dir = tmp_path / "signed_text"
    pdf_dir.mkdir()
    pdf_path = create_text_pdf(
        pdf_dir / "signed_text_doc.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "Doc lap - Tu do - Hanh phuc",
                "So: 8291/UBND-KTN",
                "Bac Ninh, ngay 29 thang 7 nam 2026",
                "V/v khan truong hoan thanh cong tac boi thuong GPMB du an cau duong sat Cam Ly",
                "Kinh gui: So Tai chinh; Ban Quan ly du an.",
                "Thuc hien Cong van so 2591/UBND-KTN ngay 22/7/2026.",
                "Noi nhan:",
                "- Nhu tren; - Luu: VT.",
                "Ky boi: UBND tinh Bac Ninh",
                "Thoi gian ky: 30/07/2026 14:22:05",
            ]
        ],
    )
    sha_before = _sha256(pdf_path)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    ext_svc = ExtractionService(initialized_db)
    res, _ = ext_svc.extract_document_with_main_doc_ocr(doc.id, ocr_config=tmp_config.ocr)

    assert res.doc_number_normalized == "8291/UBND-KTN"
    assert res.issue_date == "2026-07-29"
    assert res.doc_type == "Công văn"
    assert _sha256(pdf_path) == sha_before


def test_real_doc_number_with_red_stamp_overlap_is_recovered(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """Section 13 Case 7 & 8: Doc number & issue date partially overlapped/touched by red stamp ink."""
    ocr_engine = OcrEngineFactory.create(tmp_config.ocr)
    if not ocr_engine.is_available("vie+eng"):
        pytest.skip("Tesseract vie+eng chưa cài đặt.")

    pdf_dir = tmp_path / "red_overlap"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "red_overlap_8291.pdf"

    img = _render_bac_ninh_two_col_scan_page(
        doc_number_text="Số: 8291/UBND-KTN",
        date_text="Bắc Ninh, ngày 29 tháng 7 năm 2026",
        red_stamp_on_number=False,
        red_stamp_near_date=False,
        add_digital_sig_panel=False,
    )
    # Draw thin transparent-like red rings overlapping top/bottom of number and date region
    draw = ImageDraw.Draw(img)
    draw.arc([165, 210, 420, 295], start=0, end=360, fill=(220, 30, 30), width=2)
    draw.arc([810, 210, 1220, 295], start=0, end=360, fill=(220, 30, 30), width=2)
    img.save(pdf_path, "PDF", resolution=200.0)
    sha_before = _sha256(pdf_path)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    ext_svc = ExtractionService(initialized_db)
    res, _ = ext_svc.extract_document_with_main_doc_ocr(doc.id, ocr_config=tmp_config.ocr)

    assert res.doc_number_normalized == "8291/UBND-KTN"
    assert res.issue_date == "2026-07-29"
    assert _sha256(pdf_path) == sha_before
