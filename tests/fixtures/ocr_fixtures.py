"""Synthetic image and hybrid PDF fixture generators for Phase 2 OCR tests."""

from __future__ import annotations

import io
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from tests.fixtures.pdf_factory import create_text_pdf


def _get_font(size: int = 28) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def create_clean_document_image_bytes(
    lines: list[str] | None = None,
    *,
    width: int = 1240,
    height: int = 700,
    font_size: int = 32,
) -> bytes:
    """Create a crisp black-on-white document PNG image with optional Vietnamese text."""
    text_lines = lines or [
        "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM",
        "Số: 125/QĐ-UBND - Hà Nội, ngày 15 tháng 05 năm 2026",
        "QUYẾT ĐỊNH PHÊ DUYỆT DỰ ÁN ĐẦU TƯ XÂY DỰNG",
        "Kính gửi: Bộ Xây dựng; Ban Quản lý dự án Hạ tầng Mẫu.",
    ]
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = _get_font(font_size)
    y = 60
    for line in text_lines:
        draw.text((60, y), line, fill=(15, 15, 15), font=font)
        y += int(font_size * 1.8)

    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


def create_blank_image_bytes(width: int = 800, height: int = 600) -> bytes:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


def create_noisy_blurry_skewed_image_bytes(
    *,
    skew_deg: float = 3.5,
    add_red_stamp: bool = True,
    low_res: bool = False,
) -> bytes:
    """Create a degraded scan-like PNG (skewed, noisy, blurry, optional red stamp)."""
    base_png = create_clean_document_image_bytes(
        width=620 if low_res else 1240,
        height=380 if low_res else 700,
        font_size=18 if low_res else 32,
    )
    arr = np.frombuffer(base_png, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    assert bgr is not None

    if add_red_stamp:
        h, w = bgr.shape[:2]
        cv2.circle(bgr, (int(w * 0.35), int(h * 0.40)), 70, (35, 35, 225), 5)
        cv2.circle(bgr, (int(w * 0.35), int(h * 0.40)), 52, (35, 35, 225), 2)

    # Slight rotation to simulate scanner skew
    h, w = bgr.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), skew_deg, 1.0)
    bgr = cv2.warpAffine(bgr, mat, (w, h), borderValue=(245, 245, 245))

    # Blur & salt-pepper/Gaussian noise
    bgr = cv2.GaussianBlur(bgr, (5, 5), 1.1)
    rng = np.random.default_rng(42)
    noise = rng.normal(0, 14, bgr.shape).astype(np.int16)
    noisy = np.clip(bgr.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    ok, enc = cv2.imencode(".png", noisy)
    assert ok
    return enc.tobytes()


def create_hybrid_pdf(output_path: Path) -> Path:
    """Create a 2-page PDF: page 1 has good native text, page 2 is an image-only scan page."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Build page 1 text PDF and page 2 image PDF, then merge via pypdfium2
    import pypdfium2 as pdfium

    p1_path = output_path.with_name(output_path.stem + "_p1_tmp.pdf")
    p2_path = output_path.with_name(output_path.stem + "_p2_tmp.pdf")
    create_text_pdf(
        p1_path,
        pages_text=[
            [
                "UY BAN NHAN DAN THANH PHO HA NOI - VAN BAN CHINH THUC",
                "So 125/QD-UBND Ha Noi ngay 15 thang 05 nam 2026.",
                "Quyet dinh phe duyet du an dau tu xay dung he thong ha tang giao thong do thi.",
                "Kinh gui Bo Xay dung va Ban Quan ly du an giao thong thanh pho Ha Noi.",
            ]
        ],
    )
    scan_png = create_clean_document_image_bytes(
        lines=["TRANG 2 SCAN: CHỮ KÝ VÀ DẤU ĐỎ XÁC NHẬN"]
    )
    img = Image.open(io.BytesIO(scan_png))
    try:
        img.save(p2_path, "PDF", resolution=150.0)
    finally:
        img.close()

    merged = pdfium.PdfDocument.new()
    src1 = pdfium.PdfDocument(str(p1_path))
    src2 = pdfium.PdfDocument(str(p2_path))
    try:
        merged.import_pages(src1)
        merged.import_pages(src2)
        merged.save(str(output_path))
    finally:
        src1.close()
        src2.close()
        merged.close()
        p1_path.unlink(missing_ok=True)
        p2_path.unlink(missing_ok=True)
    return output_path


def create_scan_pdf_from_image(
    output_path: Path,
    image_bytes_list: list[bytes],
) -> Path:
    """Create a 1-page or multi-page image-only PDF from PNG bytes."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.open(io.BytesIO(b)).convert("RGB") for b in image_bytes_list]
    try:
        images[0].save(
            output_path,
            "PDF",
            save_all=True,
            append_images=images[1:],
            resolution=200.0,
        )
    finally:
        for img in images:
            img.close()
    return output_path


def create_validation_pdf_suite(root_dir: Path) -> dict[str, Path]:
    """Create an isolated 7-file suite covering all Phase 2 OCR validation scenarios."""
    root_dir.mkdir(parents=True, exist_ok=True)
    suite: dict[str, Path] = {}

    # 1. PDF có text tốt
    suite["good_text"] = create_text_pdf(
        root_dir / "01_good_text.pdf",
        pages_text=[
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So: 125/QD-UBND Ha Noi, ngay 15 thang 05 nam 2026.",
                "QUYET DINH phe duyet du an dau tu xay dung tuyen giao thong do thi mau.",
                "Kinh gui: Bo Xay dung; Ban Quan ly du an Ha tang Mau; Cac don vi lien quan.",
            ]
        ],
    )

    # 2. PDF scan trắng đen tiếng Việt có dấu, số/ký hiệu, ngày tháng, cơ quan, Kính gửi
    bw_png = create_clean_document_image_bytes(
        lines=[
            "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI",
            "Số: 45/CV-BQLDA - Hà Nội, ngày 20 tháng 05 năm 2026",
            "Kính gửi: Bộ Xây dựng;",
            "Ban Quản lý dự án Hạ tầng Mẫu; Sở Giao thông Vận tải.",
            "Về việc đề nghị thẩm định hồ sơ thiết kế kỹ thuật dự án trọng điểm.",
        ]
    )
    arr = np.frombuffer(bw_png, dtype=np.uint8)
    gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
    assert gray is not None
    _, bw_enc = cv2.imencode(".png", gray)
    suite["scan_bw"] = create_scan_pdf_from_image(
        root_dir / "02_scan_bw_vietnamese.pdf", [bw_enc.tobytes()]
    )

    # 3. PDF scan màu có dấu đỏ (mực đỏ bán trong suốt đè lên số văn bản và chữ ký)
    red_base_png = create_clean_document_image_bytes(
        lines=[
            "BỘ GIAO THÔNG VẬN TẢI",
            "Số: 268/QĐ-BGTVT - Ngày 18 tháng 06 năm 2026",
            "Kính gửi: Cục Đường bộ Việt Nam; Ban Quản lý dự án 2.",
            "QUYẾT ĐỊNH phê duyệt điều chỉnh tiến độ dự án.",
            "Thứ trưởng: Nguyễn Văn An",
        ]
    )
    red_bgr = cv2.imdecode(np.frombuffer(red_base_png, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert red_bgr is not None
    # Vẽ dấu đỏ trên lớp overlay rồi hòa trộn dạng mực bán trong suốt (multiply) như con dấu thật
    stamp_layer = np.full_like(red_bgr, 255)
    cv2.circle(stamp_layer, (260, 145), 55, (55, 55, 235), 4)
    cv2.circle(stamp_layer, (260, 145), 38, (55, 55, 235), 2)
    cv2.circle(stamp_layer, (300, 320), 50, (55, 55, 235), 4)
    red_bgr = ((red_bgr.astype(np.float32) * stamp_layer.astype(np.float32)) / 255.0).astype(np.uint8)
    ok_red, red_enc = cv2.imencode(".png", red_bgr)
    assert ok_red
    suite["scan_red_stamp"] = create_scan_pdf_from_image(
        root_dir / "03_scan_color_red_stamp.pdf", [red_enc.tobytes()]
    )

    # 4. PDF scan bị nghiêng 3.5 độ
    skew_base = create_clean_document_image_bytes(
        lines=[
            "SỞ XÂY DỰNG THÀNH PHỐ HỒ CHÍ MINH",
            "Số: 88/TB-SXD - Ngày 12 tháng 04 năm 2026",
            "Kính gửi: Ủy ban nhân dân các quận, huyện.",
            "Thông báo kết quả kiểm tra công tác nghiệm thu công trình.",
        ]
    )
    skew_bgr = cv2.imdecode(np.frombuffer(skew_base, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert skew_bgr is not None
    sh, sw = skew_bgr.shape[:2]
    smat = cv2.getRotationMatrix2D((sw / 2.0, sh / 2.0), 3.5, 1.0)
    skew_bgr = cv2.warpAffine(skew_bgr, smat, (sw, sh), borderValue=(250, 250, 250))
    ok_skew, skew_enc = cv2.imencode(".png", skew_bgr)
    assert ok_skew
    suite["scan_skewed"] = create_scan_pdf_from_image(
        root_dir / "04_scan_skewed.pdf", [skew_enc.tobytes()]
    )

    # 5. PDF scan mờ, độ phân giải thấp và chữ nhỏ
    low_res_png = create_noisy_blurry_skewed_image_bytes(
        skew_deg=1.5, add_red_stamp=False, low_res=True
    )
    suite["scan_blurry_low_res"] = create_scan_pdf_from_image(
        root_dir / "05_scan_blurry_low_res.pdf", [low_res_png]
    )

    # 6. PDF hybrid (trang 1 text tốt, trang 2 scan)
    suite["hybrid"] = create_hybrid_pdf(root_dir / "06_hybrid_2pages.pdf")

    # 7. PDF scan nhiều trang (3 trang) tiếng Việt có dấu
    p1 = create_clean_document_image_bytes(
        lines=[
            "BỘ KẾ HOẠCH VÀ ĐẦU TƯ",
            "Số: 309/TTr-BKHĐT - Hà Nội, ngày 05 tháng 03 năm 2026",
            "TỜ TRÌNH THẨM ĐỊNH CHỦ TRƯƠNG ĐẦU TƯ",
            "Kính gửi: Thủ tướng Chính phủ; Văn phòng Chính phủ.",
        ]
    )
    p2 = create_clean_document_image_bytes(
        lines=[
            "TRANG 2: NỘI DUNG CHI TIẾT QUY MÔ DỰ ÁN",
            "Tổng mức đầu tư dự kiến: 1.250 tỷ đồng từ ngân sách trung ương.",
            "Thời gian thực hiện dự án: giai đoạn 2026 - 2029.",
        ]
    )
    p3 = create_clean_document_image_bytes(
        lines=[
            "TRANG 3: KIẾN NGHỊ VÀ TỔ CHỨC THỰC HIỆN",
            "Đề nghị các bộ, ngành phối hợp triển khai đúng tiến độ.",
            "Bộ trưởng: Trần Minh Tuấn",
        ]
    )
    suite["multipage_scan"] = create_scan_pdf_from_image(
        root_dir / "07_scan_multipage_vietnamese.pdf", [p1, p2, p3]
    )
    return suite
