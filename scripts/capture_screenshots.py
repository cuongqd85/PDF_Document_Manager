"""Generate 5 crisp 1280x800 PySide6 UI screenshots for v1.3.0 using strictly sanitized fictional data + selective Gaussian blur."""

from __future__ import annotations

import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# Ensure repo src/ is importable when executed directly
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from PySide6.QtCore import QCoreApplication, QPoint, Qt
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

from pdf_doc_manager.application.network_watcher import (
    AiPendingQueueManager,
    NetworkQueueStatusSnapshot,
)
from pdf_doc_manager.application.notification_service import NotificationService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import AI_STATUS_OCR_FALLBACK, OFFLINE_POLICY_DEFER_AI
from pdf_doc_manager.core.project_organizer import ProjectOrganizerService
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    ScanJobStatus,
    TextQualityStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    PageContent,
    ScanJobRecord,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
)
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.theme import apply_app_theme
from pdf_doc_manager.ui.workers.job_manager import JobProgressSnapshot

OUT_DIR = REPO_ROOT / "docs" / "screenshots"
TARGET_W = 1280
TARGET_H = 800


def _load_vn_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["timesbd.ttf", "arialbd.ttf", "segoeuib.ttf"]
        if bold
        else ["times.ttf", "arial.ttf", "segoeui.ttf"]
    )
    for fname in candidates:
        fp = win_fonts / fname
        if fp.is_file():
            try:
                return ImageFont.truetype(str(fp), size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _create_mock_vn_admin_pdf(
    dest: Path,
    *,
    issuer_top: str,
    issuer_main: str,
    doc_number: str,
    date_line: str,
    doc_type_title: str,
    summary_line: str,
    recipients: str,
    body_lines: list[str],
    signer_title: str,
    signer_name: str,
) -> Path:
    """Render an authentic-looking synthetic Vietnamese administrative PDF page (100% fictional data)."""
    w, h = 1240, 1754  # A4 @ 150 DPI
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    f_small = _load_vn_font(22, bold=False)
    f_small_b = _load_vn_font(22, bold=True)
    f_med = _load_vn_font(25, bold=False)
    f_med_b = _load_vn_font(25, bold=True)
    f_title = _load_vn_font(30, bold=True)

    # Top-left: Issuer
    draw.text((100, 95), issuer_top, fill=(20, 20, 20), font=f_small)
    draw.text((85, 130), issuer_main, fill=(15, 15, 15), font=f_small_b)
    draw.line([(170, 168), (470, 168)], fill=(30, 30, 30), width=2)
    draw.text((135, 185), f"Số: {doc_number}", fill=(20, 20, 20), font=f_med)

    # Top-right: National motto & place-date
    draw.text((610, 95), "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", fill=(15, 15, 15), font=f_small_b)
    draw.text((710, 130), "Độc lập - Tự do - Hạnh phúc", fill=(15, 15, 15), font=f_small_b)
    draw.line([(720, 168), (1040, 168)], fill=(30, 30, 30), width=2)
    draw.text((685, 185), date_line, fill=(25, 25, 25), font=f_med)

    # Title / Summary
    draw.text((460, 285), doc_type_title, fill=(15, 23, 42), font=f_title)
    draw.text((120, 345), summary_line, fill=(25, 25, 25), font=f_med_b)

    # Recipients
    draw.text((160, 415), f"Kính gửi: {recipients}", fill=(20, 20, 20), font=f_med_b)

    # Body paragraphs
    y = 490
    for line in body_lines:
        draw.text((120, y), line, fill=(30, 30, 30), font=f_med)
        y += 42

    # Footer: Nơi nhận (left) + Signature & red official stamp (right)
    footer_y = 1220
    draw.text((110, footer_y), "Nơi nhận:", fill=(20, 20, 20), font=f_small_b)
    for idx, rec in enumerate(["- Như trên;", "- Lưu: VT, Phòng KT-KH."]):
        draw.text((110, footer_y + 34 + idx * 30), rec, fill=(40, 40, 40), font=f_small)

    draw.text((740, footer_y), signer_title, fill=(15, 15, 15), font=f_med_b)
    cx, cy, r = 790, footer_y + 115, 78
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(210, 38, 48), width=5)
    draw.ellipse((cx - r + 10, cy - r + 10, cx + r - 10, cy + r - 10), outline=(210, 38, 48), width=2)
    draw.text((cx - 56, cy - 12), "BQLDA MẪU", fill=(210, 38, 48), font=f_small_b)
    draw.text((730, footer_y + 205), signer_name, fill=(15, 15, 15), font=f_med_b)

    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, "PDF", resolution=150.0)
    return dest


def apply_selective_gaussian_blur(
    image_path: Path,
    blur_boxes: list[tuple[int, int, int, int]],
    *,
    radius: float = 5.5,
) -> Path:
    """Apply selective Pillow `ImageFilter.GaussianBlur` over sensitive path/header/key regions."""
    if not blur_boxes:
        return image_path
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        w, h = rgb.size
        for x0, y0, x1, y1 in blur_boxes:
            cx0 = max(0, min(w - 1, int(x0)))
            cy0 = max(0, min(h - 1, int(y0)))
            cx1 = max(cx0 + 1, min(w, int(x1)))
            cy1 = max(cy0 + 1, min(h, int(y1)))
            region = rgb.crop((cx0, cy0, cx1, cy1))
            blurred = region.filter(ImageFilter.GaussianBlur(radius=radius))
            rgb.paste(blurred, (cx0, cy0))
        rgb.save(image_path, "PNG")
    return image_path


def _pump_events(app: QApplication, win: MainWindow, *, max_wait_s: float = 5.0) -> None:
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        app.processEvents()
        if not win.is_ui_loading():
            for _ in range(12):
                app.processEvents()
                time.sleep(0.015)
            return
        time.sleep(0.025)
    app.processEvents()


def _widget_rect_in_window(win: MainWindow, widget: QWidget, *, pad: int = 2) -> tuple[int, int, int, int]:
    """Compute exact pixel bounding box of a child widget relative to `win` for accurate selective blur."""
    tl = widget.mapTo(win, QPoint(0, 0))
    return (
        max(0, tl.x() - pad),
        max(0, tl.y() - pad),
        min(win.width(), tl.x() + widget.width() + pad),
        min(win.height(), tl.y() + widget.height() + pad),
    )


def _save_widget_png(
    widget: MainWindow,
    out_path: Path,
    *,
    blur_boxes: list[tuple[int, int, int, int]] | None = None,
) -> None:
    pix = widget.grab()
    if pix.width() != TARGET_W or pix.height() != TARGET_H:
        pix = pix.scaled(
            TARGET_W,
            TARGET_H,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    assert pix.save(str(out_path), "PNG"), f"Failed to save {out_path}"
    if blur_boxes:
        apply_selective_gaussian_blur(out_path, blur_boxes)


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    app = QApplication.instance() or QApplication(sys.argv)
    apply_app_theme(app, font_size_pt=10)  # type: ignore[arg-type]

    with tempfile.TemporaryDirectory(
        prefix="pdm_screenshots_v130_", ignore_cleanup_errors=True
    ) as tmp_str:
        tmp_root = Path(tmp_str)
        cfg = AppConfig.create(base_dir=tmp_root / "app_data", portable=True)
        cfg.ai.enabled = True
        cfg.ai.offline_policy = OFFLINE_POLICY_DEFER_AI
        cfg.ai.api_keys = [
            "AIzaSy_DEMO_KEY_01_SANITIZED_ONLY",
            "AIzaSy_DEMO_KEY_02_SANITIZED_ONLY",
            "AIzaSy_DEMO_KEY_03_SANITIZED_ONLY",
        ]
        cfg.ai.model = "gemini-3.8-flash"
        cfg.smart_filing.auto_filing_enabled = True
        cfg.smart_filing.confidence_threshold = 0.80
        cfg.automation.watch_enabled = False
        cfg.automation.inbox_dir = str(tmp_root / "Inbox_Mau")
        proj_dir_1 = tmp_root / "Kho_DuAn_Mau" / "DA-CAU-SH"
        proj_dir_2 = tmp_root / "Kho_DuAn_Mau" / "KDT-MOI"
        proj_dir_1.mkdir(parents=True, exist_ok=True)
        proj_dir_2.mkdir(parents=True, exist_ok=True)
        (tmp_root / "Inbox_Mau").mkdir(parents=True, exist_ok=True)
        cfg.automation.project_dirs = [str(proj_dir_1), str(proj_dir_2)]
        cfg.tray.sound_enabled = True
        cfg.tray.show_notifications = True
        cfg.ensure_directories()
        cfg.save()

        db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
        db.initialize()
        organizer = ProjectOrganizerService(db)
        folder_repo = FolderRepository(db)
        doc_repo = DocumentRepository(db)
        job_repo = JobRepository(db)

        # Strictly neutral fictional infrastructure projects
        p1 = organizer.setup_project_profile(
            code="DA-CAU-SH",
            name="Dự án Cầu Sông Hồng",
            root_archive_folder=proj_dir_1,
            keywords=["Cầu Sông Hồng", "Ban QLDA Hạ tầng Giao thông Mẫu", "DA-CAU-SH"],
            contract_prefixes=["XL-01", "TV-01", "SH-"],
            auto_filing_enabled=True,
            confidence_threshold=0.80,
            create_folders=True,
        )
        p2 = organizer.setup_project_profile(
            code="CT-BAC-NAM",
            name="Dự án Cao tốc Bắc Nam Đoạn Mẫu",
            root_archive_folder=tmp_root / "Kho_DuAn_Mau" / "CT-BAC-NAM",
            keywords=["Cao tốc Bắc Nam", "CT-BAC-NAM"],
            contract_prefixes=["CTBN-", "XL-02"],
            auto_filing_enabled=True,
            confidence_threshold=0.80,
            create_folders=True,
        )
        p3 = organizer.setup_project_profile(
            code="KDT-MOI",
            name="Dự án Hạ tầng Khu Đô thị Mới",
            root_archive_folder=proj_dir_2,
            keywords=["Khu Đô thị Mới", "KDT-MOI", "Công ty CP Xây dựng An Bình"],
            contract_prefixes=["KDT-", "XL-03"],
            auto_filing_enabled=True,
            confidence_threshold=0.80,
            create_folders=True,
        )
        assert p1.id and p2.id and p3.id

        now_iso = datetime.now(timezone.utc).isoformat()
        f1 = folder_repo.ensure_folder(
            WatchedFolder(
                path=str(proj_dir_1),
                display_name="Dự án Cầu Sông Hồng",
                project_name="Dự án Cầu Sông Hồng",
                project_code="DA-CAU-SH",
                is_google_drive=False,
                last_scanned_at=now_iso,
            )
        )
        f2 = folder_repo.ensure_folder(
            WatchedFolder(
                path=str(proj_dir_2),
                display_name="Dự án Hạ tầng Khu Đô thị Mới",
                project_name="Dự án Hạ tầng Khu Đô thị Mới",
                project_code="KDT-MOI",
                is_google_drive=True,
                last_scanned_at=now_iso,
            )
        )
        assert f1.id and f2.id

        sample_pdfs = [
            (
                f1.id,
                proj_dir_1 / "02_Thiet_ke_Du_toan_Tham_dinh" / "260518-BQLDA-128_Tham_dinh_thiet_ke_XL-01.pdf",
                {
                    "doc_number": "128/BQLDA-KT",
                    "issue_date": "2026-05-18",
                    "doc_type": "Công văn",
                    "issuer_name": "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                    "signer_name": "Nguyễn Văn Minh",
                    "signer_title": "GIÁM ĐỐC",
                    "summary": "V/v thẩm định hồ sơ thiết kế bản vẽ thi công Gói thầu XL-01 Dự án Cầu Sông Hồng",
                    "recipients_to": "Sở Xây dựng Mẫu; Công ty CP Xây dựng An Bình",
                    "project_id": p1.id,
                    "document_group": "Thiết kế",
                    "overall_confidence": 0.92,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                    "ai_status": "COMPLETED",
                },
            ),
            (
                f1.id,
                proj_dir_1 / "03_Dau_thau_Hop_dong" / "2026-04-22_QD_452-QD-UBND_Phe_duyet_goi_thau_XL-01.pdf",
                {
                    "doc_number": "452/QĐ-UBND",
                    "issue_date": "2026-04-22",
                    "doc_type": "Quyết định",
                    "issuer_name": "ỦY BAN NHÂN DÂN TỈNH MẪU",
                    "signer_name": "Trần Quốc Bảo",
                    "signer_title": "PHÓ CHỦ TỊCH",
                    "summary": "Phê duyệt kết quả lựa chọn nhà thầu Gói thầu XL-01 Dự án Cầu Sông Hồng",
                    "recipients_to": "Ban QLDA Hạ tầng Giao thông Mẫu; Công ty CP Xây dựng An Bình",
                    "project_id": p1.id,
                    "document_group": "Đấu thầu",
                    "overall_confidence": 0.96,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                    "ai_status": "COMPLETED",
                },
            ),
            (
                f1.id,
                proj_dir_1 / "07_Thanh_quyet_toan_Giai_ngan" / "260602-CV-215_De_nghi_thanh_toan_XL-01.pdf",
                {
                    "doc_number": "215/BQLDA-TC",
                    "issue_date": "2026-06-02",
                    "doc_type": "Công văn",
                    "issuer_name": "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                    "signer_name": "Lê Thị Hương",
                    "signer_title": "PHÓ GIÁM ĐỐC",
                    "summary": "V/v đề nghị thanh toán khối lượng hoàn thành đợt 2 Gói thầu XL-01",
                    "recipients_to": "Kho bạc Nhà nước khu vực Mẫu; Công ty CP Xây dựng An Bình",
                    "project_id": p1.id,
                    "document_group": "Tài chính/Thanh toán",
                    "overall_confidence": 0.94,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                    "ai_status": "COMPLETED",
                },
            ),
            (
                f1.id,
                proj_dir_1 / "06_Tien_do_Bao_cao_Giao_ban" / "2026-05-10_TB_89-TB-BQLDA_Giao_ban_tien_do.pdf",
                {
                    "doc_number": "89/TB-BQLDA",
                    "issue_date": "2026-05-10",
                    "doc_type": "Thông báo",
                    "issuer_name": "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                    "signer_name": "Nguyễn Văn Minh",
                    "signer_title": "GIÁM ĐỐC",
                    "summary": "Thông báo kết luận họp giao ban tiến độ thi công Dự án Cầu Sông Hồng tháng 5/2026",
                    "recipients_to": "Các phòng chuyên môn; Công ty CP Xây dựng An Bình",
                    "project_id": p1.id,
                    "document_group": "Báo cáo",
                    "overall_confidence": 0.95,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                    "ai_status": "COMPLETED",
                },
            ),
            (
                f1.id,
                proj_dir_1 / "04_Giai_phong_Mat_bang_Tai_dinh_cu" / "2026-03-15_TTr_64-TTr-BQLDA_Phuong_an_GPMB.pdf",
                {
                    "doc_number": "64/TTr-BQLDA",
                    "issue_date": "2026-03-15",
                    "doc_type": "Tờ trình",
                    "issuer_name": "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                    "signer_name": "Phạm Hoàng Nam",
                    "signer_title": "PHÓ GIÁM ĐỐC",
                    "summary": "Về việc trình phê duyệt điều chỉnh phương án bồi thường GPMB Dự án Cầu Sông Hồng",
                    "recipients_to": "Ủy ban nhân dân tỉnh Mẫu",
                    "project_id": p1.id,
                    "document_group": "GPMB",
                    "overall_confidence": 0.72,
                    "review_status": ReviewStatus.NEEDS_REVIEW,
                    "review_reasons": ["LOW_CONFIDENCE_SIGNER"],
                    "ai_status": AI_STATUS_OCR_FALLBACK,
                },
            ),
            (
                f2.id,
                proj_dir_2 / "05_Quan_ly_Chat_luong_Thi_cong" / "2026-05-25_BBNT_31-BB-NT_Nghiem_thu_coc_khoan_nhoi.pdf",
                {
                    "doc_number": "31/BB-NT",
                    "issue_date": "2026-05-25",
                    "doc_type": "Biên bản nghiệm thu",
                    "issuer_name": "CÔNG TY CP XÂY DỰNG AN BÌNH",
                    "signer_name": "Đỗ Văn Sơn",
                    "signer_title": "CHỈ HUY TRƯỞNG",
                    "summary": "Biên bản nghiệm thu hoàn thành hạng mục cọc khoan nhồi Khu Đô thị Mới",
                    "recipients_to": "Ban QLDA Hạ tầng Giao thông Mẫu; Tư vấn giám sát Mẫu",
                    "project_id": p3.id,
                    "document_group": "Chất lượng/Nghiệm thu",
                    "overall_confidence": 0.93,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                    "ai_status": "COMPLETED",
                },
            ),
            (
                f2.id,
                proj_dir_2 / "00_Inbox_Cho_phan_loai" / "scan_moi_mat_mang_01.pdf",
                {
                    "doc_number": None,
                    "issue_date": None,
                    "doc_type": None,
                    "issuer_name": None,
                    "signer_name": None,
                    "signer_title": None,
                    "summary": "Tệp scan mới đang chờ AI khi có mạng (hoãn đổi tên & xếp thư mục)",
                    "recipients_to": None,
                    "project_id": p3.id,
                    "document_group": None,
                    "overall_confidence": 0.0,
                    "review_status": ReviewStatus.NEEDS_REVIEW,
                    "review_reasons": ["PENDING_AI_OFFLINE"],
                    "ai_status": "PENDING_AI",
                },
            ),
            (
                f2.id,
                proj_dir_2 / "00_Inbox_Cho_phan_loai" / "scan_moi_mat_mang_02.pdf",
                {
                    "doc_number": None,
                    "issue_date": None,
                    "doc_type": None,
                    "issuer_name": None,
                    "signer_name": None,
                    "signer_title": None,
                    "summary": "Hồ sơ nghiệm thu Gói thầu XL-03 đang chờ AI trích xuất",
                    "recipients_to": None,
                    "project_id": p3.id,
                    "document_group": None,
                    "overall_confidence": 0.0,
                    "review_status": ReviewStatus.NEEDS_REVIEW,
                    "review_reasons": ["PENDING_AI_OFFLINE"],
                    "ai_status": "PENDING_AI",
                },
            ),
        ]

        doc_ids: list[int] = []
        for idx, (fid, pdf_path, meta) in enumerate(sample_pdfs, start=1):
            _create_mock_vn_admin_pdf(
                pdf_path,
                issuer_top="SỞ GIAO THÔNG XÂY DỰNG MẪU",
                issuer_main=meta["issuer_name"] or "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                doc_number=meta["doc_number"] or "00/BQLDA-MẪU",
                date_line="Hà Nội, ngày 18 tháng 05 năm 2026",
                doc_type_title=(meta["doc_type"] or "CÔNG VĂN").upper(),
                summary_line=meta["summary"] or "Văn bản mẫu quản lý dự án",
                recipients=meta["recipients_to"] or "Các đơn vị liên quan",
                body_lines=[
                    "Căn cứ Luật Xây dựng và các quy định hiện hành về quản lý đầu tư xây dựng;",
                    "Căn cứ tiến độ triển khai Gói thầu XL-01 Dự án Cầu Sông Hồng;",
                    f"1. Nội dung chính: {meta['summary']}.",
                    "2. Đề nghị Công ty CP Xây dựng An Bình phối hợp hoàn thiện hồ sơ đúng tiến độ",
                    "   và gửi về Ban QLDA Hạ tầng Giao thông Mẫu trước ngày 30/06/2026.",
                ],
                signer_title=meta["signer_title"] or "GIÁM ĐỐC",
                signer_name=meta["signer_name"] or "Nguyễn Văn Minh",
            )
            st = pdf_path.stat()
            rec = DocumentRecord(
                folder_id=fid,
                file_path=str(pdf_path.resolve()),
                folder_path=str(pdf_path.parent.resolve()),
                relative_path=pdf_path.name,
                file_name=pdf_path.name,
                file_size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                sha256=f"{idx:064x}",
                file_sync_state=FileSyncState.READY,
                page_count=3 if idx % 2 else 2,
                pdf_type=PdfType.SCANNED if idx in (1, 5, 7, 8) else PdfType.TEXT,
                pdf_engine="pypdfium2",
                text_quality_status=TextQualityStatus.GOOD,
                needs_ocr=False,
                doc_number=meta["doc_number"],
                doc_number_normalized=(meta["doc_number"] or "").upper() or None,
                issue_date=meta["issue_date"],
                issue_date_raw=meta["issue_date"],
                doc_type=meta["doc_type"],
                issuer_name=meta["issuer_name"],
                signer_name=meta["signer_name"],
                signer_title=meta["signer_title"],
                summary=meta["summary"],
                recipients_to=meta["recipients_to"],
                project_id=meta["project_id"],
                document_group=meta["document_group"],
                overall_confidence=meta["overall_confidence"],
                review_status=meta["review_status"],
                review_reasons=meta["review_reasons"],
                ai_status=meta["ai_status"],
                content_extracted_at=now_iso,
            )
            page = PageContent(
                page_number=1,
                raw_text=(
                    f"{meta['issuer_name'] or ''}\nSố: {meta['doc_number'] or ''}\n{meta['summary'] or ''}\n"
                    + (
                        "Phúc đáp Công văn số 128/BQLDA-KT; Căn cứ Quyết định số 452/QĐ-UBND."
                        if idx == 3
                        else "Căn cứ Quyết định số 452/QĐ-UBND ngày 22/04/2026 của UBND tỉnh Mẫu."
                        if idx == 1
                        else ""
                    )
                ),
                text_source=TextSource.AI_VISION,
                ocr_confidence=0.96,
            )
            saved_id = doc_repo.upsert_document(rec, pages=[page])
            doc_ids.append(saved_id)

        # Enqueue the 2 offline PENDING_AI documents
        q_mgr = AiPendingQueueManager(db)
        q_mgr.enqueue_document(doc_ids[6], reason="OFFLINE", defer_auto_rename=True, defer_auto_filing=True)
        q_mgr.enqueue_document(doc_ids[7], reason="OFFLINE", defer_auto_rename=True, defer_auto_filing=True)

        # Seed realistic smart filing history for Undo Move table
        organizer._record_filing_history(
            document_id=doc_ids[0],
            project_id=p1.id,
            project_code=p1.code,
            project_name=p1.name,
            subfolder_name="02_Thiet_ke_Du_toan_Tham_dinh",
            source_path=str(tmp_root / "Inbox_Mau" / "scan_128_thiet_ke.pdf"),
            dest_path=str(sample_pdfs[0][1]),
            source_file_name="scan_128_thiet_ke.pdf",
            dest_file_name="2026-05-18_CV_128-BQLDA-KT_Tham_dinh_thiet_ke_XL-01.pdf",
            action_type="MOVE",
            match_confidence=0.94,
            match_reason="Khớp tiền tố XL-01 | Khớp nhóm Thiết kế",
        )
        organizer._record_filing_history(
            document_id=doc_ids[2],
            project_id=p1.id,
            project_code=p1.code,
            project_name=p1.name,
            subfolder_name="07_Thanh_quyet_toan_Giai_ngan",
            source_path=str(tmp_root / "Inbox_Mau" / "cv_215_thanh_toan.pdf"),
            dest_path=str(sample_pdfs[2][1]),
            source_file_name="cv_215_thanh_toan.pdf",
            dest_file_name="2026-06-02_CV_215-BQLDA-TC_De_nghi_thanh_toan_XL-01.pdf",
            action_type="MOVE",
            match_confidence=0.96,
            match_reason="Khớp tiền tố XL-01 | Khớp nhóm Tài chính/Thanh toán",
        )

        # Executive summaries + reference chains
        doc_repo.update_executive_summary(
            doc_ids[0],
            executive_summary="Ban QLDA Hạ tầng Giao thông Mẫu đề nghị thẩm định hồ sơ thiết kế BVTC Gói thầu XL-01 Dự án Cầu Sông Hồng.",
            key_requests_or_decisions='["Thẩm định thiết kế BVTC Gói thầu XL-01", "Công ty CP Xây dựng An Bình hoàn thiện giải trình"]',
            deadlines_or_assignees='["Trước 30/06/2026 — Sở Xây dựng Mẫu & Ban QLDA"]',
            urgency_level="Khẩn",
            direction="Văn bản Đi",
            response_deadline="2026-06-30",
        )
        doc_repo.update_executive_summary(
            doc_ids[1],
            executive_summary="UBND tỉnh Mẫu phê duyệt kết quả lựa chọn nhà thầu Gói thầu XL-01 Dự án Cầu Sông Hồng.",
            key_requests_or_decisions='["Phê duyệt kết quả đấu thầu Gói thầu XL-01", "Ký kết hợp đồng với Công ty CP Xây dựng An Bình"]',
            deadlines_or_assignees='["Quý II/2026 — Ban QLDA Hạ tầng Giao thông Mẫu"]',
            urgency_level="Thường",
            direction="Văn bản Đến",
        )
        doc_repo.update_executive_summary(
            doc_ids[2],
            executive_summary="Đề nghị Kho bạc thanh toán khối lượng hoàn thành đợt 2 Gói thầu XL-01 theo biên bản nghiệm thu.",
            key_requests_or_decisions='["Thanh toán khối lượng hoàn thành đợt 2 Gói thầu XL-01"]',
            deadlines_or_assignees='["Trước 15/06/2026 — Kho bạc Nhà nước khu vực Mẫu"]',
            urgency_level="Hỏa tốc",
            direction="Văn bản Đi",
        )
        ReferenceLinker(db).relink_all_documents()

        # Scan job history
        j1 = ScanJobRecord(
            folder_id=f1.id,
            trigger_type="MANUAL",
            status=ScanJobStatus.COMPLETED,
            total_files=5,
            processed_files=5,
            new_files=5,
            duration_ms=4280,
            started_at="2026-06-05T08:15:00+00:00",
            finished_at="2026-06-05T08:15:04+00:00",
        )
        job_repo.create_job(j1)
        job_repo.finish_job(j1, status=ScanJobStatus.COMPLETED)

        j2 = ScanJobRecord(
            folder_id=f2.id,
            trigger_type="WATCHER",
            status=ScanJobStatus.COMPLETED,
            total_files=3,
            processed_files=3,
            new_files=3,
            duration_ms=3120,
            started_at="2026-06-05T09:30:10+00:00",
            finished_at="2026-06-05T09:30:13+00:00",
        )
        job_repo.create_job(j2)
        job_repo.finish_job(j2, status=ScanJobStatus.COMPLETED)

        notif = NotificationService(beep_fn=lambda: None)
        win = MainWindow(db, cfg, notification_service=notif)
        win.network_watcher.stop()
        win.resize(TARGET_W, TARGET_H)
        win.show()
        _pump_events(app, win)

        # Show live v1.3.0 Offline AI Queue Status Pill in top header
        win.apply_ai_queue_status(
            NetworkQueueStatusSnapshot(
                is_offline=True,
                gemini_ready=False,
                pending_count=2,
                is_draining=False,
                last_detail="Mất kết nối mạng tạm thời — đang chờ AI",
            )
        )

        # ------------------------------------------------------------------
        # 1. 01_main_documents.png (Danh mục + Offline AI Queue Pill + Requeue AI)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _pump_events(app, win)
        win.documents_view.model.set_document_checked(doc_ids[4], True)
        win.documents_view.model.set_document_checked(doc_ids[6], True)
        _pump_events(app, win)
        # Blur right-edge path area of table + header search strip lightly if needed
        _save_widget_png(
            win,
            OUT_DIR / "01_main_documents.png",
            blur_boxes=[(1185, 360, 1272, 680)],
        )

        # ------------------------------------------------------------------
        # 2. 02_scan_and_watcher.png (Quét thư mục & Giám sát tự động)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_FOLDERS)
        win.job_panel.on_job_started("Quét & trích xuất AI (3 Keys / 8 luồng): Dự án Cầu Sông Hồng")
        win.job_panel.on_progress(
            JobProgressSnapshot(
                title="Quét & trích xuất AI (3 Keys / 8 luồng)",
                total=8,
                completed=8,
                succeeded=6,
                failed=0,
                current_file="260518-BQLDA-128_Tham_dinh_thiet_ke_XL-01.pdf",
                status_text="Hoàn tất: 6 AI + 2 Chờ AI (Offline) | Watchdog + NetworkRecovery 30s đang bật",
                finished=True,
            )
        )
        win.job_panel.append_logs_batch(
            [
                "✓ 260518-BQLDA-128_Tham_dinh_thiet_ke_XL-01.pdf: 128/BQLDA-KT [AUTO_VERIFIED]",
                "✓ 2026-04-22_QD_452-QD-UBND_Phe_duyet_goi_thau_XL-01.pdf: 452/QĐ-UBND [AUTO_VERIFIED]",
                "⏳ scan_moi_mat_mang_01.pdf: Mất mạng -> đưa vào Hàng đợi Chờ AI (PENDING_AI, hoãn đổi tên).",
            ]
        )
        _pump_events(app, win)
        # Replace temp folder path cells with clean fictional paths & blur path column
        for r in range(win.folders_view.tbl_folders.rowCount()):
            it = win.folders_view.tbl_folders.item(r, 1)
            if it is not None:
                it.setText(
                    r"D:\Kho_DuAn_Mau\DA-CAU-SH" if r == 0 else r"G:\My Drive\Kho_DuAn_Mau\KDT-MOI"
                )
        _pump_events(app, win)
        tbl_box = _widget_rect_in_window(win, win.folders_view.tbl_folders)
        _save_widget_png(
            win,
            OUT_DIR / "02_scan_and_watcher.png",
            blur_boxes=[(tbl_box[0] + 180, tbl_box[1] + 28, tbl_box[0] + 490, tbl_box[1] + 100)],
        )

        # ------------------------------------------------------------------
        # 3. 03_review_split_view.png (Review & Liên kết VB 3 cột)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_REVIEW)
        _pump_events(app, win)
        win.review_view.open_document_by_id(doc_ids[0])
        _pump_events(app, win)
        time.sleep(0.20)
        _pump_events(app, win)
        _save_widget_png(
            win,
            OUT_DIR / "03_review_split_view.png",
            blur_boxes=[(450, 92, 870, 114)],
        )

        # ------------------------------------------------------------------
        # 4. 04_rename_preview.png (Tab Đổi tên & Cây Thư mục Dự án 9 thư mục + Undo Move)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_RENAME)
        _pump_events(app, win)
        win.rename_view.rad_archive_qlda.setChecked(True)
        win.rename_view.txt_target_dir.setText(r"D:\Kho_DuAn_Mau\DA-CAU-SH")
        idx_p1 = win.rename_view.smart_filing_panel.cmb_project.findData(p1.id)
        if idx_p1 >= 0:
            win.rename_view.smart_filing_panel.cmb_project.setCurrentIndex(idx_p1)
        win.rename_view.smart_filing_panel.lbl_project_root.setText(
            r"Kho lưu trữ: D:\Kho_DuAn_Mau\DA-CAU-SH"
        )
        _pump_events(app, win)
        box_target = _widget_rect_in_window(win, win.rename_view.txt_target_dir, pad=0)
        box_root = _widget_rect_in_window(win, win.rename_view.smart_filing_panel.lbl_project_root, pad=0)
        _save_widget_png(
            win,
            OUT_DIR / "04_rename_preview.png",
            blur_boxes=[box_target, box_root],
        )

        # ------------------------------------------------------------------
        # 5. 05_settings_multikey.png (Cài đặt Offline AI Deferred Policy & Dynamic Router)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump_events(app, win)
        win.settings_view.txt_inbox_dir.setText(r"D:\Kho_DuAn_Mau\Inbox_Cho_Xu_Ly")
        win.settings_view.txt_project_dirs.setPlainText(
            "D:\\Kho_DuAn_Mau\\DA-CAU-SH\nG:\\My Drive\\Kho_DuAn_Mau\\KDT-MOI"
        )
        win.settings_view.chk_watch_enabled.setChecked(True)
        win.settings_view.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
        win.settings_view.lbl_ai_status.setText(
            "Kết nối thành công tới gemini-3.8-flash (Auto Router • Chế độ Chờ AI khi mất mạng)."
        )
        scroll = win.settings_view.findChild(QScrollArea)
        if scroll is not None:
            scroll.verticalScrollBar().setValue(490)
        _pump_events(app, win)
        box_keys = _widget_rect_in_window(win, win.settings_view.txt_ai_keys, pad=0)
        _save_widget_png(
            win,
            OUT_DIR / "05_settings_multikey.png",
            blur_boxes=[box_keys],
        )

        win.close()
        QCoreApplication.processEvents()
        db.close()

    expected = [
        "01_main_documents.png",
        "02_scan_and_watcher.png",
        "03_review_split_view.png",
        "04_rename_preview.png",
        "05_settings_multikey.png",
    ]
    for name in expected:
        p = OUT_DIR / name
        sz = p.stat().st_size if p.is_file() else 0
        print(f"OK {p.relative_to(REPO_ROOT)} -> {sz:,} bytes")
        if sz <= 0:
            raise RuntimeError(f"Screenshot empty or missing: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
