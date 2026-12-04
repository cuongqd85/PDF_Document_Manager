"""Unit & integration tests for P2 speed optimizations: WinRT OCR, Signed Fast Path, Multi-Key Parallel AI."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import SUPPORTED_OCR_ENGINES, AiConfig, AppConfig, OcrConfig
from pdf_doc_manager.domain.enums import ExtractionMethod, OcrStatus, TextSource
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrPageResult,
    OcrRuntimeStatus,
    PageTextBlock,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    ApiKeyRotator,
    GeminiVisionClient,
    select_footer_page_number,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.ocr.winrt_engine import AutoOcrEngine, WinRtOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.ocr_fixtures import create_clean_document_image_bytes
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _ok_gemini_json(payload: dict[str, object]) -> tuple[int, str]:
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


def test_p2_winrt_engine_english_and_strict_vietnamese_check() -> None:
    """WinRtOcrEngine runs real in-memory OCR on Windows en-US and enforces 'vi' pack check for vie+eng."""
    if sys.platform != "win32":
        pytest.skip("Windows-only WinRT OCR test")

    eng = WinRtOcrEngine()
    status = eng.check_status(force_refresh=True)
    assert status.engine_name == "winrt"
    assert status.is_installed is True
    assert status.has_eng is True

    # Real in-memory English OCR smoke test
    img = np.full((120, 460, 3), 255, dtype=np.uint8)
    cv2.putText(img, "DOCUMENT 1234", (20, 75), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2, cv2.LINE_AA)
    ok, enc = cv2.imencode(".png", img)
    assert ok
    res_eng = eng.ocr_image(enc.tobytes(), page_number=1, language="eng")
    assert res_eng.status == OcrStatus.SUCCESS
    assert "DOCUMENT" in res_eng.text.upper()
    assert len(res_eng.blocks) >= 1

    # Strictly disallow English-only WinRT on Vietnamese requests when 'vi' pack is absent
    mock_no_vi = WinRtOcrEngine()
    mock_no_vi._query_installed_languages = lambda: (True, ["en-US"], None)  # type: ignore[method-assign]
    assert mock_no_vi.is_available("eng") is True
    assert mock_no_vi.is_available("vie+eng") is False
    res_unavail = mock_no_vi.ocr_image(enc.tobytes(), page_number=1, language="vie+eng")
    assert res_unavail.status == OcrStatus.ENGINE_UNAVAILABLE

    # Mock installed vi-VN WinRT pack
    mock_with_vi = WinRtOcrEngine()
    mock_with_vi._query_installed_languages = lambda: (True, ["vi-VN", "en-US"], None)  # type: ignore[method-assign]
    mock_with_vi._recognize_bgra = lambda bgra, tag: (  # type: ignore[method-assign]
        "Số: 12/BQLDAĐS-DA5",
        [("Số:", 10.0, 10.0, 30.0, 16.0), ("12/BQLDAĐS-DA5", 45.0, 10.0, 140.0, 16.0)],
    )
    assert mock_with_vi.is_available("vie+eng") is True
    res_vi = mock_with_vi.ocr_image(enc.tobytes(), page_number=1, language="vie+eng")
    assert res_vi.status == OcrStatus.SUCCESS
    assert res_vi.engine_name == "winrt"
    assert "12/BQLDAĐS-DA5" in res_vi.text
    assert len(res_vi.blocks) == 2


def test_p2_auto_ocr_engine_fallback_to_tesseract() -> None:
    """AutoOcrEngine falls back smoothly to Tesseract when WinRT lacks 'vi' or fails mid-call."""
    class _StubTesseract(TesseractOcrEngine):
        def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
            return OcrRuntimeStatus(
                engine_name="tesseract",
                is_installed=True,
                is_ready=True,
                version="5.5.3",
                available_languages=["eng", "vie"],
                has_vie=True,
                has_eng=True,
            )

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, image_bytes: bytes, page_number: int = 1, language: str = "vie+eng", **kwargs) -> OcrPageResult:
            return OcrPageResult(
                page_number=page_number,
                text="TESSERACT FALLBACK OK",
                mean_confidence=0.91,
                engine_name="tesseract",
                engine_version="5.5.3",
                language=language,
                status=OcrStatus.SUCCESS,
            )

    # Case 1: WinRT missing 'vi' -> Auto falls back to Tesseract
    winrt_no_vi = WinRtOcrEngine()
    winrt_no_vi._query_installed_languages = lambda: (True, ["en-US"], None)  # type: ignore[method-assign]
    auto1 = AutoOcrEngine(winrt_engine=winrt_no_vi, tesseract_engine=_StubTesseract())
    assert auto1.engine_name == "tesseract"
    st1 = auto1.check_status()
    assert st1.is_ready is True
    assert "fallback" in (st1.version or "").lower()
    r1 = auto1.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert r1.status == OcrStatus.SUCCESS
    assert r1.text == "TESSERACT FALLBACK OK"

    # Case 2: WinRT claims ready but raises error on recognition -> Auto falls back to Tesseract
    winrt_err = WinRtOcrEngine()
    winrt_err._query_installed_languages = lambda: (True, ["vi-VN", "en-US"], None)  # type: ignore[method-assign]
    winrt_err._recognize_bgra = lambda bgra, tag: (_ for _ in ()).throw(RuntimeError("WinRT crash"))  # type: ignore[method-assign]
    auto2 = AutoOcrEngine(winrt_engine=winrt_err, tesseract_engine=_StubTesseract())
    assert auto2.engine_name == "winrt"
    r2 = auto2.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert r2.status == OcrStatus.SUCCESS
    assert r2.text == "TESSERACT FALLBACK OK"


def test_p2_ocr_engine_config_factory_and_settings_ui(
    tmp_path: Path,
    qtbot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OcrConfig supports ('auto', 'winrt', 'tesseract') with SettingsView selector & persistence."""
    assert SUPPORTED_OCR_ENGINES == ("auto", "winrt", "tesseract")
    cfg = AppConfig.create(base_dir=tmp_path / "app_cfg", portable=False)
    assert cfg.ocr.engine == "auto"

    assert isinstance(OcrEngineFactory.create(OcrConfig(engine="auto")), AutoOcrEngine)
    assert isinstance(OcrEngineFactory.create(OcrConfig(engine="winrt")), WinRtOcrEngine)
    assert isinstance(OcrEngineFactory.create(OcrConfig(engine="tesseract")), TesseractOcrEngine)

    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
        view = SettingsView(SettingsService(db, cfg))
        qtbot.addWidget(view)

        labels = [view.cmb_ocr_engine.itemText(i) for i in range(view.cmb_ocr_engine.count())]
        data_vals = [view.cmb_ocr_engine.itemData(i) for i in range(view.cmb_ocr_engine.count())]
        assert labels == ["Tự động: Ưu tiên Windows OCR", "Windows OCR", "Tesseract 5"]
        assert data_vals == ["auto", "winrt", "tesseract"]
        assert view.cmb_ocr_engine.currentData() == "auto"

        # Switch to Tesseract 5, save, and verify persisted config
        view.cmb_ocr_engine.setCurrentIndex(2)
        view._save_settings()
        assert cfg.ocr.engine == "tesseract"
        loaded = AppConfig.load(base_dir=tmp_path / "app_cfg", portable=False)
        assert loaded.ocr.engine == "tesseract"
        assert loaded.ocr.engine == "tesseract"
        assert view.lbl_donate_qr.pixmap() is not None
    finally:
        db.close()


def test_p2_signed_pdf_with_header_annot_and_valid_metadata_stays_tier1_fast_path(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clean _signed.pdf with header_annot_count=1 and valid doc_number + issuer stays at Tier 1 Fast Path."""
    docs_dir = tmp_path / "signed_tier1"
    docs_dir.mkdir()
    signed_pdf = create_text_pdf(
        docs_dir / "20260729-3674bqlda-da5_signed.pdf",
        [
            [
                "BO XAY DUNG",
                "BAN QUAN LY DU AN DUONG SAT",
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "So: 3674/BQLDADS-DA5",
                "Ha Noi, ngay 31 thang 10 nam 2025",
                "Bao cao tinh hinh thuc hien cong tac giai phong mat bang du an.",
            ]
        ],
    )
    blank_annot_pdf = create_text_pdf(
        docs_dir / "blank_annot.pdf",
        [
            [
                "UY BAN NHAN DAN XA CAM LY",
                "So:   /TB-UBND",
                "Cam Ly, ngay 12 thang 11 nam 2026",
                "THONG BAO thu hoi dat.",
            ]
        ],
    )

    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    d_signed = repo.get_by_path(str(signed_pdf.resolve()))
    d_blank = repo.get_by_path(str(blank_annot_pdf.resolve()))
    assert d_signed and d_signed.id and d_blank and d_blank.id

    class _HeaderAnnotPdfEngine(Pypdfium2Engine):
        def inspect_page_annotations(self, file_path: Path, page_number: int = 1) -> dict:
            return {
                "signature_count": 1,
                "annot_count": 2,
                "header_annot_count": 1,
                "page_width": 595.0,
                "page_height": 842.0,
                "annot_rects": [],
            }

    ai_calls = {"signed": 0, "blank": 0}
    ocr_calls = {"count": 0}

    def fake_http(url: str, headers: dict[str, str], payload: dict, timeout: int):
        prompt_text = payload["contents"][0]["parts"][0]["text"]
        if "signed.pdf" in prompt_text:
            ai_calls["signed"] += 1
        else:
            ai_calls["blank"] += 1
        return _ok_gemini_json(
            {
                "is_administrative_document": True,
                "doc_number": "59/TB-UBND",
                "issue_date": "2026-11-12",
                "doc_type": "Thông báo",
                "issuer_name": "ỦY BAN NHÂN DÂN XÃ CẨM LÝ",
                "signer_name": "Phạm Trí Nam",
                "signer_title": "CHỦ TỊCH",
                "summary": "Thông báo thu hồi đất",
                "recipients_to": None,
                "document_group": "GPMB",
            }
        )

    class _NoOcrExpected:
        engine_name = "tesseract"

        def check_status(self):
            return OcrRuntimeStatus(engine_name="tesseract", is_installed=True, is_ready=True, version="5.5.3")

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, *args, **kwargs):
            ocr_calls["count"] += 1
            raise AssertionError("OCR should NOT run on clean signed Tier 1 Fast Path")

    ai_cfg = AiConfig(enabled=True, api_keys=["k1"], model="gemini-3.5-flash-lite")
    client = GeminiVisionClient(ai_cfg, http_post=fake_http)
    ext = ExtractionService(initialized_db)
    pdf_eng = _HeaderAnnotPdfEngine()

    res_signed, run_signed = ext.extract_document_with_main_doc_ocr(
        d_signed.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client,
        pdf_engine=pdf_eng,
        ocr_engine=_NoOcrExpected(),  # type: ignore[arg-type]
    )
    assert run_signed is None
    assert ai_calls["signed"] == 0
    assert ocr_calls["count"] == 0
    assert res_signed.doc_number_normalized == "3674/BQLDADS-DA5"
    assert "ĐƯỜNG SẮT" in (res_signed.issuer_name or "").upper() or "DUONG SAT" in (res_signed.issuer_name or "").upper()

    # Blank doc number placeholder with header annotation MUST still go to Tier 2 AI
    res_blank, _ = ext.extract_document_with_main_doc_ocr(
        d_blank.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client,
        pdf_engine=pdf_eng,
        ocr_engine=_NoOcrExpected(),  # type: ignore[arg-type]
    )
    assert ai_calls["blank"] == 1
    assert res_blank.doc_number == "59/TB-UBND"


def test_p2_round_robin_rotator_and_parallel_multi_key_ai_folder(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """ApiKeyRotator rotates Round-Robin from request #1 and extract_folder fans out across min(keys, 3) workers."""
    rotator = ApiKeyRotator(["key-1", "key-2", "key-3"])
    first_picks = [rotator.acquire_ordered_candidates()[0][0] for _ in range(6)]
    assert first_picks == [1, 2, 3, 1, 2, 3]

    ai_cfg_1 = AiConfig(enabled=True, api_keys=["k1"])
    ai_cfg_2 = AiConfig(enabled=True, api_keys=["k1", "k2"])
    ai_cfg_4 = AiConfig(enabled=True, api_keys=["k1", "k2", "k3", "k4"])
    assert ai_cfg_1.recommended_workers() == 4
    assert ai_cfg_2.recommended_workers() == 6
    assert ai_cfg_4.recommended_workers() == 8

    docs_dir = tmp_path / "parallel_ai_docs"
    docs_dir.mkdir()
    for i in range(6):
        create_image_only_pdf(docs_dir / f"scan_{i + 1}.pdf", page_count=1)

    scan_job = ScanService(initialized_db).scan_folder_path(docs_dir)
    assert scan_job.folder_id is not None

    lock = threading.Lock()
    active_calls = {"cur": 0, "max": 0}
    used_keys: list[str] = []

    def concurrent_http(url: str, headers: dict[str, str], payload: dict, timeout: int):
        used_keys.append(headers["x-goog-api-key"])
        with lock:
            active_calls["cur"] += 1
            active_calls["max"] = max(active_calls["max"], active_calls["cur"])
        time.sleep(0.08)
        with lock:
            active_calls["cur"] -= 1
        return _ok_gemini_json(
            {
                "is_administrative_document": True,
                "doc_number": "100/CV-BXD",
                "issue_date": "2026-06-01",
                "doc_type": "Công văn",
                "issuer_name": "BỘ XÂY DỰNG",
                "signer_name": "Nguyễn Danh Huy",
                "signer_title": "THỨ TRƯỞNG",
                "summary": "V/v triển khai dự án",
                "recipients_to": "UBND tỉnh",
                "document_group": "GPMB",
            }
        )

    client = GeminiVisionClient(ai_cfg_4, http_post=concurrent_http)
    assert client.recommended_workers() == 8
    assert client.effective_per_key_delay_seconds() == pytest.approx(0.8)

    outcomes = ExtractionService(initialized_db).extract_folder(
        scan_job.folder_id,
        auto_ocr_main=True,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg_4,
        ai_client=client,
    )
    assert len(outcomes) == 6
    assert active_calls["max"] >= 2
    assert set(used_keys) >= {"k1", "k2", "k3"}


def test_p2_scanned_multipage_red_seal_footer_detection(tmp_path: Path) -> None:
    """For scanned >= 4 page PDFs with empty text layer, select_footer_page_number locates Page 2 red stamp."""
    img_paths: list[Path] = []
    for pno in range(1, 5):
        img = Image.new("RGB", (600, 800), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        if pno == 2:
            # Red circular official seal in right-half signature block on Page 2
            draw.ellipse((350, 420, 470, 540), outline=(215, 25, 25), width=12)
            draw.rectangle((365, 455, 455, 505), fill=(210, 20, 20))
        img_p = tmp_path / f"page_{pno}.png"
        img.save(img_p)
        img_paths.append(img_p)

    imgs = [Image.open(p) for p in img_paths]
    pdf_path = tmp_path / "scanned_with_appendix.pdf"
    imgs[0].save(pdf_path, save_all=True, append_images=imgs[1:])
    for im in imgs:
        im.close()

    pdf_eng = Pypdfium2Engine()
    detected = select_footer_page_number(pdf_eng, pdf_path, 4)
    assert detected == 2
