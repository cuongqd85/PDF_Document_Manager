"""Unit & integration tests for v1.2.0 AI + Red-Stamp synergy, signature page lookup, and free-tier delay config."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import SUPPORTED_GEMINI_MODELS, AiConfig, AppConfig
from pdf_doc_manager.domain.enums import OcrStatus
from pdf_doc_manager.domain.models import BoundingBox, OcrPageResult, PageTextBlock
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiVisionClient,
    build_header_footer_composite_jpeg,
    select_footer_page_number,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _gemini_ok_body(payload: dict[str, object]) -> tuple[int, str]:
    return (
        200,
        json.dumps(
            {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}}
                ]
            },
            ensure_ascii=False,
        ),
    )


def test_v120_select_footer_page_before_appendix_and_composite_renders_page2(
    tmp_path: Path,
) -> None:
    """For >= 4-page PDFs with trailing appendices, select the signature page (Page 2) instead of last appendix page."""
    pdf_path = create_text_pdf(
        tmp_path / "14_qd_with_appendix.pdf",
        [
            [
                "UY BAN NHAN DAN TINH BAC NINH",
                "So: 14/QD-UBND",
                "QUYET DINH",
                "Ve viec phe duyet phuong an boi thuong GPMB.",
            ],
            [
                "Dieu 3. To chuc thuc hien.",
                "Noi nhan:",
                "- Nhu Dieu 3.",
                "TM. UY BAN NHAN DAN",
                "CHU TICH",
                "Vuong Quoc Tuan",
            ],
            ["PHU LUC I", "Bang thong ke dien tich thu hoi dat"],
            ["PHU LUC II", "Danh sach cac ho dan bi anh huong"],
            ["PHU LUC III", "Ban do vi tri"],
            ["PHU LUC IV", "So do ranh gioi du an"],
        ],
    )

    real_pdf = Pypdfium2Engine()
    rendered_pages: list[int] = []

    class _SpyPdfEngine:
        engine_name = "pypdfium2"

        def extract_page_text(self, fp: Path, page_number: int):
            return real_pdf.extract_page_text(fp, page_number)

        def render_page_bgr(self, fp: Path, page_number: int, dpi: int = 200):
            rendered_pages.append(page_number)
            return real_pdf.render_page_bgr(fp, page_number, dpi=dpi)

        def render_page_image(self, fp: Path, page_number: int, dpi: int = 200) -> bytes:
            rendered_pages.append(page_number)
            return real_pdf.render_page_image(fp, page_number, dpi=dpi)

    spy = _SpyPdfEngine()
    footer_pno = select_footer_page_number(spy, pdf_path, 6)  # type: ignore[arg-type]
    assert footer_pno == 2

    jpeg = build_header_footer_composite_jpeg(spy, pdf_path, 6, dpi=150)  # type: ignore[arg-type]
    assert rendered_pages == [1, 2]
    assert 6 not in rendered_pages
    arr = np.frombuffer(jpeg, dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape[0] > 100


def test_v120_ai_tier2_and_tier3_fallback_to_red_stamp_signer_and_honor_lock(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """When AI returns signer_name=None, Tier 2 & Tier 3 automatically invoke Red-Stamp Recovery and honor LOCK."""
    docs_dir = tmp_path / "ai_red_stamp"
    docs_dir.mkdir()
    pdf_path = create_image_only_pdf(docs_dir / "12_bqldads_da5.pdf", page_count=2)

    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    def ok_ai_no_signer(url: str, headers: dict[str, str], payload: dict, timeout: int):
        return _gemini_ok_body(
            {
                "is_administrative_document": True,
                "doc_number": "12/BQLDAĐS-DA5",
                "issue_date": "2026-01-06",
                "issue_date_raw": "ngày 06 tháng 01 năm 2026",
                "doc_type": "Công văn",
                "issuer_name": "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT",
                "signer_name": None,
                "signer_title": "PHÓ GIÁM ĐỐC",
                "summary": "V/v tình hình giải phóng mặt bằng",
                "recipients_to": "Ủy ban nhân dân tỉnh Bắc Ninh",
                "document_group": "GPMB",
            }
        )

    class _FakeRedStampOcr:
        engine_name = "tesseract"

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, image_bytes: bytes, page_number: int = 2, **kwargs) -> OcrPageResult:
            return OcrPageResult(
                page_number=page_number,
                text="KT. GIÁM ĐỐC\nPHÓ GIÁM ĐỐC\nNguyễn Khánh Tùng",
                mean_confidence=0.92,
                blocks=[
                    PageTextBlock(text="KT.", confidence=0.93, bbox=BoundingBox(60, 20, 100, 45, 500, 400)),
                    PageTextBlock(text="GIÁM", confidence=0.93, bbox=BoundingBox(105, 20, 160, 45, 500, 400)),
                    PageTextBlock(text="ĐỐC", confidence=0.93, bbox=BoundingBox(165, 20, 210, 45, 500, 400)),
                    PageTextBlock(text="PHÓ", confidence=0.92, bbox=BoundingBox(70, 55, 115, 80, 500, 400)),
                    PageTextBlock(text="GIÁM", confidence=0.92, bbox=BoundingBox(120, 55, 175, 80, 500, 400)),
                    PageTextBlock(text="ĐỐC", confidence=0.92, bbox=BoundingBox(180, 55, 230, 80, 500, 400)),
                    PageTextBlock(text="Nguyễn", confidence=0.90, bbox=BoundingBox(60, 180, 130, 210, 500, 400)),
                    PageTextBlock(text="Khánh", confidence=0.90, bbox=BoundingBox(135, 180, 195, 210, 500, 400)),
                    PageTextBlock(text="Tùng", confidence=0.90, bbox=BoundingBox(200, 180, 250, 210, 500, 400)),
                ],
                engine_name="tesseract",
                language="vie+eng",
                status=OcrStatus.SUCCESS,
            )

    ai_cfg = AiConfig(
        enabled=True,
        api_keys=["test-key"],
        model="gemini-3.5-flash-lite",
        ai_first_bypass=False,
    )
    client = GeminiVisionClient(ai_cfg, http_post=ok_ai_no_signer)
    fake_ocr = _FakeRedStampOcr()
    ext_svc = ExtractionService(initialized_db)

    # Tier 2 auto-routing: Gemini leaves signer_name=None -> Red-Stamp Recovery fills "Nguyễn Khánh Tùng"
    res2, _ = ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client,
        ocr_engine=fake_ocr,  # type: ignore[arg-type]
    )
    assert res2.signer_name == "Nguyễn Khánh Tùng"
    assert res2.signer_title == "PHÓ GIÁM ĐỐC"
    assert res2.field_traces["signer_name"].extraction_rule == "red_stamp_channel_recovery"

    # Tier 3 with LOCKED signer_name must preserve user value
    ReviewService(initialized_db).edit_field(doc.id, "signer_name", "Người dùng khóa", lock=True)
    ext_svc.extract_document_with_ai(
        doc.id,
        ai_config=ai_cfg,
        ai_client=client,
        ocr_config=tmp_config.ocr,
        ocr_engine=fake_ocr,  # type: ignore[arg-type]
    )
    saved = repo.get_by_id(doc.id)
    assert saved is not None
    assert saved.signer_name == "Người dùng khóa"
    assert saved.field_traces["signer_name"].is_locked is True


def test_v120_ai_config_delay_defaults_security_and_settings_view(
    tmp_path: Path,
    qtbot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AiConfig keeps api_keys=[] & enabled=True (safe offline fallback) by default with request_delay_seconds=2.0 and UI wiring."""
    cfg = AppConfig.create(base_dir=tmp_path / "cfg_v120", portable=False)
    assert cfg.ai.enabled is True
    assert cfg.ai.api_keys == []
    assert cfg.ai.request_delay_seconds == pytest.approx(2.0)
    assert "gemini-flash-lite-latest" in SUPPORTED_GEMINI_MODELS
    assert "gemini-2.5-flash-lite" in SUPPORTED_GEMINI_MODELS

    cfg.ai.request_delay_seconds = 3.5
    cfg.save()
    loaded = AppConfig.load(base_dir=tmp_path / "cfg_v120", portable=False)
    assert loaded.ai.request_delay_seconds == pytest.approx(3.5)
    assert loaded.ai.enabled is True
    assert loaded.ai.api_keys == []

    db = DatabaseManager(loaded.paths.db_path, config=loaded.database)
    db.initialize()
    try:
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
        view = SettingsView(SettingsService(db, loaded))
        qtbot.addWidget(view)
        items = [view.cmb_ai_model.itemText(i) for i in range(view.cmb_ai_model.count())]
        assert "gemini-flash-lite-latest" in items
        assert "gemini-2.5-flash-lite" in items
        assert view.spin_ai_delay.value() == pytest.approx(3.5)

        view.spin_ai_delay.setValue(2.0)
        view._save_settings()
        assert loaded.ai.request_delay_seconds == pytest.approx(2.0)
        assert AppConfig.load(base_dir=tmp_path / "cfg_v120", portable=False).ai.request_delay_seconds == pytest.approx(2.0)
    finally:
        db.close()


def test_v120_copyright_assets_qr_and_about_ui(tmp_path: Path, qtbot) -> None:
    """Copyright constants, license files, assets/donate_qr.png, Settings QR & MainWindow About dialog work cleanly."""
    from PIL import Image
    from PySide6.QtWidgets import QLabel

    from pdf_doc_manager.constants import (
        APP_AUTHOR,
        APP_COPYRIGHT,
        APP_COPYRIGHT_FULL,
        DONATE_ACCOUNT_OWNER,
        DONATE_SUGGESTED_NOTE,
    )
    from pdf_doc_manager.ui.main_window import MainWindow

    repo_root = Path(__file__).resolve().parents[2]
    assert APP_AUTHOR == "Nguyễn Hoàng Cường"
    assert APP_COPYRIGHT == "Copyright © 2026 Nguyễn Hoàng Cường"
    assert APP_COPYRIGHT_FULL == "Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved."

    qr_file = repo_root / "assets" / "donate_qr.png"
    assert qr_file.is_file()
    with Image.open(qr_file) as im:
        assert im.size[0] >= 180 and im.size[1] >= 180

    for doc_name, needle in (
        ("LICENSE", "Nguyễn Hoàng Cường"),
        ("THIRD_PARTY_LICENSES.txt", "PySide6"),
        ("GIOI_THIEU_VA_UNG_HO.txt", DONATE_ACCOUNT_OWNER),
    ):
        fpath = repo_root / doc_name
        assert fpath.is_file(), f"Missing {doc_name}"
        assert needle in fpath.read_text(encoding="utf-8")
    assert DONATE_SUGGESTED_NOTE in (repo_root / "GIOI_THIEU_VA_UNG_HO.txt").read_text(encoding="utf-8")

    cfg = AppConfig.create(base_dir=tmp_path / "ui_about", portable=False)
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        win = MainWindow(db, cfg)
        qtbot.addWidget(win)
        pix_settings = win.settings_view.lbl_donate_qr.pixmap()
        assert pix_settings is not None and not pix_settings.isNull()
        assert win.settings_view.lbl_donate_qr.width() == 260
        assert win.settings_view.lbl_donate_qr.height() == 260

        dlg = win.build_about_dialog()
        qtbot.addWidget(dlg)
        labels = dlg.findChildren(QLabel)
        assert any("Nguyễn Hoàng Cường" in lbl.text() for lbl in labels)
        assert any(lbl.pixmap() is not None and not lbl.pixmap().isNull() for lbl in labels)
        dlg.close()
        win.close()
    finally:
        db.close()
