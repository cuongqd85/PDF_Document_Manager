"""Generate 5 crisp 1280x800 real PySide6 UI screenshots using isolated mock Vietnamese data."""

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

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QScrollArea

from pdf_doc_manager.application.document_service import RenamePreviewItem
from pdf_doc_manager.application.notification_service import NotificationService
from pdf_doc_manager.config import AppConfig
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
    Project,
    ScanJobRecord,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
    JobRepository,
    ProjectRepository,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.theme import apply_app_theme
from pdf_doc_manager.ui.views.documents_view import RenamePreviewDialog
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
    """Render an authentic-looking synthetic Vietnamese administrative PDF page (zero real data)."""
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
    draw.line([(170, 168), (430, 168)], fill=(30, 30, 30), width=2)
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
    # Synthetic red circular seal
    cx, cy, r = 790, footer_y + 115, 78
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(210, 38, 48), width=5)
    draw.ellipse((cx - r + 10, cy - r + 10, cx + r - 10, cy + r - 10), outline=(210, 38, 48), width=2)
    draw.text((cx - 52, cy - 12), "BQLDA MẪU", fill=(210, 38, 48), font=f_small_b)
    draw.text((730, footer_y + 205), signer_name, fill=(15, 15, 15), font=f_med_b)

    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, "PDF", resolution=150.0)
    return dest


def _pump_events(app: QApplication, win: MainWindow, *, max_wait_s: float = 5.0) -> None:
    deadline = time.monotonic() + max_wait_s
    while time.monotonic() < deadline:
        app.processEvents()
        if not win.is_ui_loading():
            # Let queued UI paints settle
            for _ in range(12):
                app.processEvents()
                time.sleep(0.015)
            return
        time.sleep(0.025)
    app.processEvents()


def _save_widget_png(widget: MainWindow, out_path: Path) -> None:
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


def _composite_modal_over_window(
    win: MainWindow,
    dialog: RenamePreviewDialog,
    out_path: Path,
) -> None:
    base_pix = win.grab()
    if base_pix.width() != TARGET_W or base_pix.height() != TARGET_H:
        base_pix = base_pix.scaled(
            TARGET_W,
            TARGET_H,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    dlg_pix = dialog.grab()
    composed = QPixmap(base_pix)
    painter = QPainter(composed)
    painter.fillRect(composed.rect(), QColor(15, 23, 42, 110))
    dx = max(0, (composed.width() - dlg_pix.width()) // 2)
    dy = max(0, (composed.height() - dlg_pix.height()) // 2)
    painter.drawPixmap(dx, dy, dlg_pix)
    painter.end()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    assert composed.save(str(out_path), "PNG"), f"Failed to save {out_path}"


def main() -> int:
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    app = QApplication.instance() or QApplication(sys.argv)
    apply_app_theme(app, font_size_pt=10)  # type: ignore[arg-type]

    with tempfile.TemporaryDirectory(
        prefix="pdm_screenshots_", ignore_cleanup_errors=True
    ) as tmp_str:
        tmp_root = Path(tmp_str)
        cfg = AppConfig.create(base_dir=tmp_root / "app_data", portable=True)
        cfg.ai.enabled = True
        cfg.ai.api_keys = [
            "AIzaSy_MOCK_PROJECT_KEY_01_DEMO_ONLY",
            "AIzaSy_MOCK_PROJECT_KEY_02_DEMO_ONLY",
            "AIzaSy_MOCK_PROJECT_KEY_03_DEMO_ONLY",
        ]
        cfg.ai.model = "gemini-3.8-flash"
        cfg.automation.watch_enabled = False
        cfg.automation.inbox_dir = str(tmp_root / "Downloads_Inbox")
        proj_dir_1 = tmp_root / "HoSo_DuAn_Hạ_Tầng_Mẫu"
        proj_dir_2 = tmp_root / "Drive_HoSo_PhapLy_Mẫu"
        proj_dir_1.mkdir(parents=True, exist_ok=True)
        proj_dir_2.mkdir(parents=True, exist_ok=True)
        (tmp_root / "Downloads_Inbox").mkdir(parents=True, exist_ok=True)
        cfg.automation.project_dirs = [str(proj_dir_1), str(proj_dir_2)]
        cfg.tray.sound_enabled = True
        cfg.tray.show_notifications = True
        cfg.ensure_directories()
        cfg.save()

        db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
        db.initialize()
        proj_repo = ProjectRepository(db)
        folder_repo = FolderRepository(db)
        doc_repo = DocumentRepository(db)
        job_repo = JobRepository(db)

        p1_name = "Dự án Nâng cấp Hạ tầng Giao thông Mẫu"
        p2_name = "Dự án Xây dựng Cầu Vượt Khu Công nghiệp"
        p3_name = "Hồ sơ Pháp lý & Quản lý Dự án 2026"
        p1_id = proj_repo.upsert_project(Project(code="DA-HT01", name=p1_name))
        p2_id = proj_repo.upsert_project(Project(code="DA-CT02", name=p2_name))
        p3_id = proj_repo.upsert_project(Project(code="DA-PL03", name=p3_name))
        assert p1_id and p2_id and p3_id

        now_iso = datetime.now(timezone.utc).isoformat()
        f1 = folder_repo.ensure_folder(
            WatchedFolder(
                path=r"D:\HoSo_DuAn_Mau\DuAn_HaTang_01",
                display_name="HoSo_DuAn_Ha_Tang_Mau",
                is_google_drive=False,
                last_scanned_at=now_iso,
            )
        )
        f2 = folder_repo.ensure_folder(
            WatchedFolder(
                path=r"G:\My Drive\HoSo_PhapLy_Mau",
                display_name="GoogleDrive_HoSo_PhapLy_Mau",
                is_google_drive=True,
                last_scanned_at=now_iso,
            )
        )
        assert f1.id and f2.id

        # Create realistic synthetic Vietnamese PDFs for preview & records
        sample_pdfs = [
            (
                f1.id,
                proj_dir_1 / "260518-BQLDA-128_Tham_dinh_ho_so_thiet_ke.pdf",
                {
                    "doc_number": "128/BQLDA-KT",
                    "issue_date": "2026-05-18",
                    "doc_type": "Công văn",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Nguyễn Văn An",
                    "signer_title": "GIÁM ĐỐC",
                    "summary": "V/v thẩm định hồ sơ thiết kế bản vẽ thi công hạng mục nền đường giai đoạn 1",
                    "recipients_to": "Sở Xây dựng; Tư vấn thiết kế công trình",
                    "project_id": p1_id,
                    "project_name": p1_name,
                    "document_group": "Thiết kế",
                    "overall_confidence": 0.72,
                    "review_status": ReviewStatus.NEEDS_REVIEW,
                    "review_reasons": ["LOW_CONFIDENCE_SIGNER"],
                },
            ),
            (
                f1.id,
                proj_dir_1 / "2026-04-22_QD_452-QD-UBND_Phe_duyet_du_toan_goi_thau_so_03.pdf",
                {
                    "doc_number": "452/QĐ-UBND",
                    "issue_date": "2026-04-22",
                    "doc_type": "Quyết định",
                    "issuer_name": "ỦY BAN NHÂN DÂN TỈNH MẪU",
                    "signer_name": "Trần Minh Bình",
                    "signer_title": "PHÓ CHỦ TỊCH",
                    "summary": "Phê duyệt dự toán và kế hoạch lựa chọn nhà thầu gói thầu số 03",
                    "recipients_to": "Ban Quản lý dự án Mẫu; Sở Tài chính",
                    "project_id": p1_id,
                    "project_name": p1_name,
                    "document_group": "Đấu thầu",
                    "overall_confidence": 0.96,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
            (
                f1.id,
                proj_dir_1 / "260602-CV-215_De_nghi_thanh_toan_khoi_luong_dot_2.pdf",
                {
                    "doc_number": "215/BQLDA-TC",
                    "issue_date": "2026-06-02",
                    "doc_type": "Công văn",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Lê Thị Chi",
                    "signer_title": "PHÓ GIÁM ĐỐC",
                    "summary": "V/v đề nghị thanh toán khối lượng hoàn thành đợt 2 hợp đồng xây lắp",
                    "recipients_to": "Kho bạc Nhà nước khu vực; Nhà thầu thi công",
                    "project_id": p2_id,
                    "project_name": p2_name,
                    "document_group": "Tài chính/Thanh toán",
                    "overall_confidence": 0.94,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
            (
                f1.id,
                proj_dir_1 / "2026-05-10_TB_89-TB-BQLDA_Ket_luan_hop_giao_ban_tien_do.pdf",
                {
                    "doc_number": "89/TB-BQLDA",
                    "issue_date": "2026-05-10",
                    "doc_type": "Thông báo",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Nguyễn Văn An",
                    "signer_title": "GIÁM ĐỐC",
                    "summary": "Thông báo kết luận cuộc họp giao ban kiểm điểm tiến độ thi công tháng 5/2026",
                    "recipients_to": "Các phòng chuyên môn; Tư vấn giám sát",
                    "project_id": p2_id,
                    "project_name": p2_name,
                    "document_group": "Thi công",
                    "overall_confidence": 0.95,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
            (
                f2.id,
                proj_dir_2 / "2026-03-15_TTr_64-TTr-BQLDA_Trinh_phe_duyet_dieu_chinh_GPMB.pdf",
                {
                    "doc_number": "64/TTr-BQLDA",
                    "issue_date": "2026-03-15",
                    "doc_type": "Tờ trình",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Phạm Quốc Dũng",
                    "signer_title": "PHÓ GIÁM ĐỐC",
                    "summary": "Về việc trình phê duyệt điều chỉnh phương án bồi thường giải phóng mặt bằng",
                    "recipients_to": "Ủy ban nhân dân tỉnh Mẫu",
                    "project_id": p1_id,
                    "project_name": p1_name,
                    "document_group": "GPMB",
                    "overall_confidence": 0.68,
                    "review_status": ReviewStatus.REVIEW_REQUIRED,
                    "review_reasons": ["MISSING_SIGNER_STAMP"],
                },
            ),
            (
                f2.id,
                proj_dir_2 / "2026-05-25_BB_31-BB-NT_Nghiem_thu_hoan_thanh_hang_muc_mong.pdf",
                {
                    "doc_number": "31/BB-NT",
                    "issue_date": "2026-05-25",
                    "doc_type": "Biên bản",
                    "issuer_name": "HỘI ĐỒNG NGHIỆM THU CƠ SỞ",
                    "signer_name": "Đỗ Hải Đăng",
                    "signer_title": "CHỦ TỊCH HỘI ĐỒNG",
                    "summary": "Biên bản nghiệm thu hoàn thành hạng mục cọc khoan nhồi trụ T1-T4",
                    "recipients_to": "Chủ đầu tư; Tư vấn giám sát; Nhà thầu thi công",
                    "project_id": p2_id,
                    "project_name": p2_name,
                    "document_group": "Chất lượng/Nghiệm thu",
                    "overall_confidence": 0.93,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
            (
                f2.id,
                proj_dir_2 / "2026-02-19_BC_17-BC-BQLDA_Bao_cao_giam_sat_danh_gia_dau_tu.pdf",
                {
                    "doc_number": "17/BC-BQLDA",
                    "issue_date": "2026-02-19",
                    "doc_type": "Báo cáo",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Nguyễn Văn An",
                    "signer_title": "GIÁM ĐỐC",
                    "summary": "Báo cáo giám sát, đánh giá thực hiện đầu tư dự án Quý I năm 2026",
                    "recipients_to": "Sở Kế hoạch và Đầu tư",
                    "project_id": p3_id,
                    "project_name": p3_name,
                    "document_group": "Báo cáo",
                    "overall_confidence": 0.97,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
            (
                f2.id,
                proj_dir_2 / "260605-GM-44_Hop_thong_qua_phuong_an_an_toan_giao_thong.pdf",
                {
                    "doc_number": "44/GM-BQLDA",
                    "issue_date": "2026-06-05",
                    "doc_type": "Giấy mời",
                    "issuer_name": "BAN QUẢN LÝ DỰ ÁN MẪU",
                    "signer_name": "Lê Thị Chi",
                    "signer_title": "PHÓ GIÁM ĐỐC",
                    "summary": "Mời họp thống nhất phương án tổ chức đảm bảo an toàn giao thông khi thi công",
                    "recipients_to": "Cảnh sát giao thông; Ban An toàn giao thông",
                    "project_id": p3_id,
                    "project_name": p3_name,
                    "document_group": "An toàn/RAMS",
                    "overall_confidence": 0.91,
                    "review_status": ReviewStatus.AUTO_VERIFIED,
                    "review_reasons": [],
                },
            ),
        ]

        doc_ids: list[int] = []
        for idx, (fid, pdf_path, meta) in enumerate(sample_pdfs, start=1):
            _create_mock_vn_admin_pdf(
                pdf_path,
                issuer_top="BỘ XÂY DỰNG",
                issuer_main=meta["issuer_name"],
                doc_number=meta["doc_number"],
                date_line=f"Hà Nội, ngày {meta['issue_date'][8:10]} tháng {meta['issue_date'][5:7]} năm {meta['issue_date'][:4]}",
                doc_type_title=meta["doc_type"].upper(),
                summary_line=meta["summary"],
                recipients=meta["recipients_to"],
                body_lines=[
                    "Căn cứ Luật Xây dựng và các quy định hiện hành về quản lý đầu tư xây dựng;",
                    "Căn cứ hồ sơ thiết kế và kế hoạch triển khai dự án năm 2026;",
                    f"1. Nội dung chính: {meta['summary']}.",
                    "2. Đề nghị các đơn vị liên quan phối hợp rà soát, hoàn thiện hồ sơ đúng tiến độ",
                    "   và gửi kết quả về Ban Quản lý dự án Mẫu trước ngày 30/06/2026.",
                ],
                signer_title=meta["signer_title"],
                signer_name=meta["signer_name"],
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
                pdf_type=PdfType.SCANNED if idx in (1, 5) else PdfType.TEXT,
                pdf_engine="pypdfium2",
                text_quality_status=TextQualityStatus.GOOD,
                needs_ocr=False,
                doc_number=meta["doc_number"],
                doc_number_normalized=meta["doc_number"].upper(),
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
                content_extracted_at=now_iso,
            )
            page = PageContent(
                page_number=1,
                raw_text=(
                    f"{meta['issuer_name']}\nSố: {meta['doc_number']}\n{meta['summary']}\n"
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

        # Populate realistic v1.1.0 Executive Summaries, Urgency, Direction & Reference Chains
        doc_repo.update_executive_summary(
            doc_ids[0],
            executive_summary="Ban QLDA đề nghị Sở Xây dựng thẩm định hồ sơ thiết kế BVTC hạng mục nền đường giai đoạn 1 để kịp tiến độ khởi công.",
            key_requests_or_decisions='["Thẩm định hồ sơ thiết kế BVTC nền đường GĐ1", "Tư vấn thiết kế hoàn thiện giải trình"]',
            deadlines_or_assignees='["Trước 30/06/2026 — Sở Xây dựng & Tư vấn thiết kế"]',
            urgency_level="Khẩn",
            direction="Văn bản Đến",
            response_deadline="2026-06-30",
        )
        doc_repo.update_executive_summary(
            doc_ids[1],
            executive_summary="UBND tỉnh phê duyệt dự toán và kế hoạch lựa chọn nhà thầu gói thầu số 03 làm cơ sở tổ chức đấu thầu rộng rãi.",
            key_requests_or_decisions='["Phê duyệt dự toán gói thầu số 03", "Giao Ban QLDA tổ chức lựa chọn nhà thầu"]',
            deadlines_or_assignees='["Quý II/2026 — Ban QLDA Mẫu & Sở Tài chính"]',
            urgency_level="Thường",
            direction="Văn bản Đến",
        )
        doc_repo.update_executive_summary(
            doc_ids[2],
            executive_summary="Ban QLDA đề nghị Kho bạc thanh toán khối lượng hoàn thành đợt 2 hợp đồng xây lắp theo hồ sơ nghiệm thu đã duyệt.",
            key_requests_or_decisions='["Thanh toán khối lượng hoàn thành đợt 2", "Đối chiếu bảo lãnh tạm ứng"]',
            deadlines_or_assignees='["Trước 15/06/2026 — Kho bạc Nhà nước khu vực"]',
            urgency_level="Hỏa tốc",
            direction="Văn bản Đi",
        )
        from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker

        ReferenceLinker(db).relink_all_documents()

        # Seed realistic recent ScanJob history records
        j1 = ScanJobRecord(
            folder_id=f1.id,
            trigger_type="MANUAL",
            status=ScanJobStatus.COMPLETED,
            total_files=4,
            processed_files=4,
            new_files=4,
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
            total_files=4,
            processed_files=4,
            new_files=4,
            duration_ms=5120,
            started_at="2026-06-05T09:30:10+00:00",
            finished_at="2026-06-05T09:30:15+00:00",
        )
        job_repo.create_job(j2)
        job_repo.finish_job(j2, status=ScanJobStatus.COMPLETED)

        notif = NotificationService(beep_fn=lambda: None)
        win = MainWindow(db, cfg, notification_service=notif)
        win.resize(TARGET_W, TARGET_H)
        win.show()
        _pump_events(app, win)

        # Prepare real rename recommendations via DocumentService
        rename_recs = win.doc_service.build_rename_recommendations(
            doc_ids, cfg.auto_rename
        )

        # ------------------------------------------------------------------
        # 1. 01_main_documents.png (Danh mục văn bản + [✓] + Tổng hợp ý chính AI)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        win._pending_rename_recommendations = list(rename_recs)
        win._sync_rename_recommendation_banners()
        _pump_events(app, win)
        win.documents_view.model.set_document_checked(doc_ids[0], True)
        win.documents_view.model.set_document_checked(doc_ids[2], True)
        _pump_events(app, win)
        _save_widget_png(win, OUT_DIR / "01_main_documents.png")

        # ------------------------------------------------------------------
        # 2. 02_scan_and_watcher.png (Quét thư mục & Giám sát tự động)
        # ------------------------------------------------------------------
        win.watcher_recommend_banner.setVisible(False)
        win.navigate_to(MainWindow.IDX_FOLDERS)
        win.job_panel.on_job_started("Quét & trích xuất AI (3 Keys / 8 luồng): HoSo_DuAn_Ha_Tang_Mau")
        win.job_panel.on_progress(
            JobProgressSnapshot(
                title="Quét & trích xuất AI (3 Keys / 8 luồng)",
                total=8,
                completed=8,
                succeeded=8,
                failed=0,
                current_file="260605-GM-44_Hop_thong_qua_phuong_an_an_toan_giao_thong.pdf",
                status_text="Hoàn tất: 8/8 văn bản (4.3s • 0.54s/tệp) | Watchdog + Polling 30s đang bật",
                finished=True,
            )
        )
        win.job_panel.append_logs_batch(
            [
                "✓ 260518-BQLDA-128_Tham_dinh_ho_so_thiet_ke.pdf: 128/BQLDA-KT [NEEDS_REVIEW]",
                "✓ 2026-04-22_QD_452-QD-UBND_Phe_duyet_du_toan_goi_thau_so_03.pdf: 452/QĐ-UBND [AUTO_VERIFIED]",
                "✓ 260602-CV-215_De_nghi_thanh_toan_khoi_luong_dot_2.pdf: 215/BQLDA-TC [AUTO_VERIFIED]",
                "✓ Kết thúc batch: 8 thành công, 0 lỗi (AI Hybrid 140 DPI Keep-Alive).",
            ]
        )
        _pump_events(app, win)
        _save_widget_png(win, OUT_DIR / "02_scan_and_watcher.png")

        # ------------------------------------------------------------------
        # 3. 03_review_split_view.png (Review & Liên kết VB 3 cột)
        # ------------------------------------------------------------------
        win.navigate_to(MainWindow.IDX_REVIEW)
        _pump_events(app, win)
        win.review_view.open_document_by_id(doc_ids[0])
        _pump_events(app, win)
        time.sleep(0.25)
        _pump_events(app, win)
        _save_widget_png(win, OUT_DIR / "03_review_split_view.png")

        # ------------------------------------------------------------------
        # 4. 04_rename_preview.png (Tab riêng Đổi tên & Lưu trữ Ban QLDA)
        # ------------------------------------------------------------------
        win.watcher_recommend_banner.setVisible(False)
        win.navigate_to(MainWindow.IDX_RENAME)
        _pump_events(app, win)
        win.rename_view.rad_archive_qlda.setChecked(True)
        win.rename_view.txt_target_dir.setText(r"D:\Kho_Luu_Tru_Ban_QLDA_2026")
        win.rename_view.chk_tok_issuer.setChecked(True)
        _pump_events(app, win)
        _save_widget_png(win, OUT_DIR / "04_rename_preview.png")

        # ------------------------------------------------------------------
        # 5. 05_settings_multikey.png (Cài đặt Dynamic Router & Auto Key Wizard)
        # ------------------------------------------------------------------
        win.watcher_recommend_banner.setVisible(False)
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump_events(app, win)
        win.settings_view.txt_inbox_dir.setText(r"C:\Users\Demo\Downloads")
        win.settings_view.txt_project_dirs.setPlainText(
            "D:\\HoSo_DuAn_Mau\\DuAn_HaTang_01\nG:\\My Drive\\HoSo_PhapLy_Mau"
        )
        win.settings_view.chk_watch_enabled.setChecked(True)
        win.settings_view.lbl_ai_status.setStyleSheet("color: #137333; font-weight: 600;")
        win.settings_view.lbl_ai_status.setText(
            "Kết nối thành công tới gemini-3.8-flash (Auto Router • Key #1/3 • tối đa 8 luồng song song)."
        )
        # Scroll SettingsView so Group 2B (AI Dynamic Router + Auto Key Wizard) is centered
        scroll = win.settings_view.findChild(QScrollArea)
        if scroll is not None:
            scroll.verticalScrollBar().setValue(460)
        _pump_events(app, win)
        _save_widget_png(win, OUT_DIR / "05_settings_multikey.png")

        win.close()
        QCoreApplication.processEvents()
        db.close()

    # Verify all 5 files exist and are non-empty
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
