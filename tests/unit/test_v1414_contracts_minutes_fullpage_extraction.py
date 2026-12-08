"""Unit & UI tests for v1.4.14: Contracts / Addenda (PLHĐ) / Minutes (Biên bản) full-page high-DPI extraction & naming."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.file_renamer import (
    build_standardized_filename,
    is_contract_or_minutes_doc,
    is_standardized_filename,
)
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.config import AiConfig
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import DocumentRecord, PageContent, WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _ADMIN_VISION_PROMPT,
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    build_full_page1_high_dpi_jpeg,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.infrastructure.extraction.date_parser import extract_issue_date
from pdf_doc_manager.infrastructure.extraction.layout_zones import analyze_document_layout
from pdf_doc_manager.infrastructure.extraction.pipeline import AdminDocumentExtractionPipeline
from pdf_doc_manager.ui.views.review_view import ReviewView


class _FakeTallPdfEngine:
    """Renders a tall Page 1 with dark content in BOTH top half and lower half."""

    def render_page_bgr(self, file_path: Path, page_number: int, dpi: int = 150) -> np.ndarray:
        bgr = np.full((1120, 800, 3), 255, dtype=np.uint8)
        # Top header text block
        bgr[80:140, 120:680] = (20, 20, 20)
        # Lower-half signing date + Bên A / Bên B marker
        bgr[720:960, 100:700] = (15, 15, 15)
        return bgr

    def render_page_image(self, file_path: Path, page_number: int, dpi: int = 150) -> bytes:
        ok, enc = cv2.imencode(".png", self.render_page_bgr(file_path, page_number, dpi=dpi))
        assert ok
        return enc.tobytes()


def test_date_parser_extracts_minutes_and_contract_signing_date_without_breaking_admin_rule() -> None:
    """Biên bản / PLHĐ extract 'Hôm nay, ngày ...' ONLY when opted-in (pipeline passes flag for BB/HĐ/PLHĐ)."""
    plhd_page = PageContent(
        page_number=1,
        raw_text=(
            "PHỤ LỤC HỢP ĐỒNG\n"
            "Số: 1508/PLHĐ/SH-MP\n"
            "Về việc điều chỉnh nội dung Hợp đồng mua bán vật liệu số 289/2025/HĐMB/SH-MP "
            "ký ngày 28 tháng 09 năm 2025 giữa Công ty TNHH MTV Minh Phát và Công ty CP Xây dựng Sông Hồng.\n"
            "PHẦN I. CÁC CĂN CỨ KÝ KẾT PHỤ LỤC HỢP ĐỒNG:\n"
            "- Căn cứ Bộ luật Dân sự số 91/2015/QH13 ngày 24/11/2015;\n"
            "- Căn cứ Hợp đồng mua bán vật liệu số 289/2025/HĐMB/SH-MP ký ngày 28 tháng 09 năm 2025;\n"
            "PHẦN II. CÁC ĐIỀU KHOẢN VÀ ĐIỀU KIỆN KÝ PHỤ LỤC HỢP ĐỒNG.\n"
            "Hôm nay, ngày 15 tháng 08 năm 2026 tại Văn phòng Công ty TNHH MTV Minh Phát, chúng tôi gồm các bên:\n"
            "BÊN A (BÊN MUA): CÔNG TY CP TẬP ĐOÀN XÂY DỰNG SÔNG HỒNG\n"
            "BÊN B (BÊN BÁN): CÔNG TY TNHH MTV MINH PHÁT\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    layout = analyze_document_layout([plhd_page])
    # Default administrative mode stays strict (None)
    assert extract_issue_date(layout).current_value is None
    # Opt-in Contract/Minutes mode picks 2026-08-15 and IGNORES cited 2015-11-24 and 2025-09-28!
    tr = extract_issue_date(layout, allow_contract_or_minutes_date=True)
    assert tr.current_value == "2026-08-15"
    assert tr.extraction_rule == "regex_vn_minutes_or_contract_date"

    # Full pipeline automatically extracts meeting date for Biên bản làm việc!
    bb_page = PageContent(
        page_number=1,
        raw_text=(
            "CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\n"
            "Độc lập - Tự do - Hạnh phúc\n"
            "BIÊN BẢN LÀM VIỆC\n"
            "Về việc kiểm tra hiện trường gói thầu xây lắp số 02\n"
            "Căn cứ Quyết định số 12/QĐ-BXD ngày 05 tháng 01 năm 2025;\n"
            "Hôm nay, vào hồi 09 giờ 00 ngày 22 tháng 08 năm 2026 tại công trường dự án, các bên thống nhất:\n"
        ),
        text_source=TextSource.PDF_TEXT,
    )
    pipe = AdminDocumentExtractionPipeline()
    res = pipe.extract([bb_page], Path("bien_ban_lam_viec.pdf"))
    assert res.doc_type == "Biên bản"
    assert res.issue_date == "2026-08-22"


def test_plhd_and_contract_smart_naming_and_legacy_0000_00_00_flag() -> None:
    """PLHĐ/HĐ omit date prefix and include PLHD/HD + number + Bên A-Bên B + clean subject; 0000-00-00 is unstandardized."""
    # Legacy placeholder date must NOT be treated as already standardized
    assert is_standardized_filename("0000-00-00_PLHD_1508-PLHD-SH-MP_Dieu_chinh.pdf") is False
    assert is_standardized_filename("0000-00-00_BB_KhongSo_Lam_viec.pdf") is False

    plhd_name = build_standardized_filename(
        "0000-00-00_PLHD_1508-PLHD-SH-MP_Dieu_chinh_noi_dung.pdf",
        issue_date="2026-08-15",
        doc_type="Phụ lục hợp đồng",
        doc_number="1508/PLHĐ/SH-MP",
        issuer_name="Công ty CP Tập đoàn Xây dựng Sông Hồng - Công ty TNHH MTV Minh Phát",
        summary=(
            "Về việc điều chỉnh nội dung Hợp đồng mua bán vật liệu số 289/2025/HĐMB/SH-MP "
            "ký ngày 28 tháng 09 năm 2025 giữa Công ty TNHH MTV Minh Phát và Công ty CP Xây dựng Sông Hồng."
        ),
    )
    assert plhd_name.startswith("PLHD_1508-SH-MP_XDSongHong-MinhPhat_")
    assert "0000-00-00" not in plhd_name
    assert "260815" not in plhd_name
    assert "Dieu-chinh-noi-dung-Hop-dong-mua-ban" in plhd_name
    assert is_standardized_filename(plhd_name) is True

    # Even if issuer_name is empty, extract parties from summary "giữa ... và ..."
    plhd_from_summary = build_standardized_filename(
        "scan_plhd.pdf",
        issue_date=None,
        doc_type="Phụ lục hợp đồng",
        doc_number="02/PLHĐ",
        issuer_name=None,
        summary="Về việc gia hạn tiến độ thi công giữa Ban Quản lý dự án Đường sắt và Công ty TNHH An Bình",
    )
    assert plhd_from_summary.startswith("PLHD_02_BQLDADS-AnBinh_")
    assert is_standardized_filename(plhd_from_summary) is True

    # Biên bản keeps its extracted meeting date prefix
    bb_name = build_standardized_filename(
        "0000-00-00_BB_KhongSo_Lam_viec_du_an.pdf",
        issue_date="2026-08-22",
        doc_type="Biên bản",
        doc_number=None,
        summary="Làm việc kiểm tra hiện trường gói thầu số 02",
    )
    assert bb_name.startswith("260822_BB_Lam-viec-kiem-tra-hien-truong")
    assert is_standardized_filename(bb_name) is True

    assert is_contract_or_minutes_doc("Phụ lục hợp đồng", "abc.pdf") is True
    assert is_contract_or_minutes_doc("Biên bản nghiệm thu", "abc.pdf") is True
    assert is_contract_or_minutes_doc(None, "0000-00-00_PLHD_1508.pdf") is True
    assert is_contract_or_minutes_doc("Công văn", "260815_CV_123-BQLDA_Bao-cao.pdf") is False


def test_full_page1_high_dpi_jpeg_preserves_lower_half_and_prompt_rules(tmp_path: Path) -> None:
    """build_full_page1_high_dpi_jpeg keeps full Page 1 (not top-35% crop) and Vision prompt enforces contract/minutes rules."""
    pdf_path = tmp_path / "plhd.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 dummy")
    jpg = build_full_page1_high_dpi_jpeg(_FakeTallPdfEngine(), pdf_path)  # type: ignore[arg-type]
    arr = np.frombuffer(jpg, dtype=np.uint8)
    bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    assert bgr is not None
    # Aspect ratio of full Page 1 (h > w), unlike cropped header strips (h < w)
    assert bgr.shape[0] > bgr.shape[1]
    assert len(jpg) <= 220_000

    # Vision prompt retains both legacy ND30 guardrails AND new Biên bản/Hợp đồng/PLHĐ rules
    assert "x >= 45%" in _ADMIN_VISION_PROMPT
    assert "y <= 38%" in _ADMIN_VISION_PROMPT
    assert "Căn cứ" in _ADMIN_VISION_PROMPT
    assert "J Sâu Phê duyệt" in _ADMIN_VISION_PROMPT
    assert "RIÊNG ĐỐI VỚI Biên bản" in _ADMIN_VISION_PROMPT
    assert "Bên A - Bên B" in _ADMIN_VISION_PROMPT

    # allow_non_admin_metadata=True preserves useful title/summary on explicit high-DPI scan
    res = build_extraction_result_from_ai_payload(
        {
            "is_administrative_document": False,
            "doc_type": "Hồ sơ thiết kế",
            "summary": "Thuyết minh biện pháp thi công cầu vượt đường sắt",
        },
        file_path=pdf_path,
        page_count=2,
        allow_non_admin_metadata=True,
    )
    assert res.review_status != ReviewStatus.SKIPPED_NON_TEXT
    assert res.summary == "Thuyết minh biện pháp thi công cầu vượt đường sắt"


def test_extraction_service_high_dpi_full_page_and_review_view_batch_rescan(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """ExtractionService uses full-page high-DPI on demand; ReviewView discovers & emits batch HĐ/PLHĐ/Biên bản rescan."""
    app = QApplication.instance() or QApplication([])
    folder_repo = FolderRepository(initialized_db)
    doc_repo = DocumentRepository(initialized_db)

    folder_dir = tmp_path / "DuAnMau"
    folder_dir.mkdir()
    folder = folder_repo.ensure_folder(
        WatchedFolder(path=str(folder_dir), display_name="Dự án mẫu")
    )
    assert folder.id is not None

    f_plhd = folder_dir / "0000-00-00_PLHD_1508-PLHD-SH-MP_Dieu_chinh.pdf"
    f_bb = folder_dir / "0000-00-00_BB_KhongSo_Lam_viec.pdf"
    f_cv = folder_dir / "260815_CV_120-BQLDA_Bao-cao.pdf"
    for fp in (f_plhd, f_bb, f_cv):
        fp.write_bytes(b"%PDF-1.4 dummy")

    d_plhd = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(folder_dir),
            relative_path=f_plhd.name,
            file_path=str(f_plhd),
            file_name=f_plhd.name,
            file_size=14,
            mtime_ns=1,
            sha256="a" * 64,
            page_count=2,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            doc_type="Phụ lục hợp đồng",
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )
    )
    d_bb = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(folder_dir),
            relative_path=f_bb.name,
            file_path=str(f_bb),
            file_name=f_bb.name,
            file_size=14,
            mtime_ns=2,
            sha256="b" * 64,
            page_count=2,
            pdf_type=PdfType.SCANNED,
            file_sync_state=FileSyncState.READY,
            doc_type="Biên bản",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )
    doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(folder_dir),
            relative_path=f_cv.name,
            file_path=str(f_cv),
            file_name=f_cv.name,
            file_size=14,
            mtime_ns=3,
            sha256="c" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_type="Công văn",
            review_status=ReviewStatus.AUTO_VERIFIED,
        )
    )

    # 1. Repository finds BOTH PLHĐ (REVIEW_REQUIRED) and Biên bản (AUTO_VERIFIED), excluding Công văn
    cm_ids = doc_repo.list_contract_and_minutes_ids(folder_id=folder.id)
    assert set(cm_ids) == {d_plhd, d_bb}

    # 2. ExtractionService with high_dpi_full_page=True sends full Page 1 JPEG (h > w) and tags +fullp1
    seen_shapes: list[tuple[int, int]] = []

    class _FakeAiClient:
        last_used_provider = "gemini"
        last_used_model = "gemini-2.5-flash"
        proxy_client = None

        def is_configured(self) -> bool:
            return True

        def extract_metadata_from_image(
            self,
            jpeg_bytes: bytes,
            **kwargs: Any,
        ) -> dict[str, Any]:
            arr = np.frombuffer(jpeg_bytes, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            assert img is not None
            seen_shapes.append((img.shape[0], img.shape[1]))
            return {
                "is_administrative_document": True,
                "doc_number": "1508/PLHĐ/SH-MP",
                "issue_date": "2026-08-15",
                "issue_date_raw": "ngày 15 tháng 08 năm 2026",
                "doc_type": "Phụ lục hợp đồng",
                "issuer_name": "Công ty CP Tập đoàn Xây dựng Sông Hồng - Công ty TNHH MTV Minh Phát",
                "summary": "Điều chỉnh nội dung Hợp đồng mua bán vật liệu số 289/2025",
            }

    ext_svc = ExtractionService(initialized_db)
    res = ext_svc.extract_document_with_ai(
        d_plhd,
        ai_config=AiConfig(enabled=True, api_keys=["fake-key"]),
        ai_client=_FakeAiClient(),  # type: ignore[arg-type]
        pdf_engine=_FakeTallPdfEngine(),  # type: ignore[arg-type]
        high_dpi_full_page=True,
    )
    assert len(seen_shapes) == 1
    assert seen_shapes[0][0] > seen_shapes[0][1]  # Full Page 1 portrait aspect ratio
    assert res.issue_date == "2026-08-15"
    updated = doc_repo.get_by_id(d_plhd)
    assert updated is not None
    assert "+fullp1" in (updated.ocr_engine or "")

    # 3. ReviewView exposes full-page single button & batch HĐ/PLHĐ/Biên bản rescan signal
    doc_svc = DocumentService(initialized_db)
    rev_svc = ReviewService(initialized_db)
    view = ReviewView(doc_svc, rev_svc, lambda: [])
    emitted: list[list[int]] = []
    view.high_dpi_ai_extract_requested.connect(lambda ids: emitted.append(list(ids)))
    view.set_scope_folder_id(folder.id)

    ids = view._rescan_contracts_and_minutes_ai(silent=True)
    assert set(ids) == {d_plhd, d_bb}
    assert emitted and set(emitted[0]) == {d_plhd, d_bb}

    view.shutdown_async()
    view.close()
    app.processEvents()
