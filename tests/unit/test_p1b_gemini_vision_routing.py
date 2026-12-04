"""Unit and integration tests for P1-B Gemini Vision API & Smart 3-Tier Routing."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AppConfig, parse_api_keys
from pdf_doc_manager.domain.enums import (
    ExtractionMethod,
    OcrMode,
    ReviewStatus,
    TextSource,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiVisionClient,
    build_header_footer_composite_jpeg,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from pdf_doc_manager.ui.views.review_view import ReviewView
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _sha256_upper(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def _fake_gemini_response_body(payload_dict: dict[str, object]) -> str:
    return json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps(payload_dict, ensure_ascii=False)}]
                    }
                }
            ]
        },
        ensure_ascii=False,
    )


def test_p1b_aiconfig_defaults_key_parsing_and_persistence(tmp_path: Path) -> None:
    """AiConfig defaults to AI Hybrid enabled=True (safe offline fallback with api_keys=[]), model gemini-3.5-flash."""
    cfg = AppConfig.create(base_dir=tmp_path / "app", portable=False)
    assert cfg.ai.enabled is True
    assert cfg.ai.model == "gemini-flash-lite-latest"
    assert cfg.ai.api_keys == []

    keys = parse_api_keys("key-a, key-b\nkey-a; key-c\n  ")
    assert keys == ["key-a", "key-b", "key-c"]

    cfg.ai.enabled = True
    cfg.ai.api_keys = keys
    cfg.ai.model = "gemini-4-hydrogen"
    cfg_path = cfg.save()

    loaded = AppConfig.load(base_dir=tmp_path / "app", portable=False)
    assert loaded.ai.enabled is True
    assert loaded.ai.api_keys == ["key-a", "key-b", "key-c"]
    assert loaded.ai.model == "gemini-4-hydrogen"

    # Backward compatibility when persisted config.json predates 'ai' section
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw.pop("ai", None)
    cfg_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    compat = AppConfig.load(base_dir=tmp_path / "app", portable=False)
    assert compat.ai.enabled is True
    assert compat.ai.api_keys == []
    assert compat.ai.model == "gemini-flash-lite-latest"


def test_p1b_composite_header_footer_jpeg_builder(tmp_path: Path) -> None:
    """Header (40% top P1) + Footer (40% bottom last page) crop produces 1 compact JPEG and leaves PDF unchanged."""
    pdf_1p = create_text_pdf(
        tmp_path / "one_page.pdf",
        [["BO XAY DUNG", "BAN QUAN LY DU AN DUONG SAT", "So: 12/BQLDADS-DA5"]],
    )
    pdf_4p = create_image_only_pdf(tmp_path / "four_pages.pdf", page_count=4)
    sha_before = _sha256_upper(pdf_4p)

    pdf_engine = Pypdfium2Engine()
    jpg1 = build_header_footer_composite_jpeg(pdf_engine, pdf_1p, 1, dpi=150)
    jpg4 = build_header_footer_composite_jpeg(pdf_engine, pdf_4p, 4, dpi=150)

    img1 = cv2.imdecode(np.frombuffer(jpg1, dtype=np.uint8), cv2.IMREAD_COLOR)
    img4 = cv2.imdecode(np.frombuffer(jpg4, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert img1 is not None and img1.shape[0] > 40 and img1.shape[1] >= 400
    assert img4 is not None and img4.shape[0] > 40 and img4.shape[1] >= 400
    assert _sha256_upper(pdf_4p) == sha_before


def test_p1b_gemini_client_structured_json_429_rotation_and_connection() -> None:
    """GeminiVisionClient automatically rotates keys on HTTP 429 and verifies API connectivity."""
    seen_keys: list[str] = []

    def fake_http_post(url: str, headers: dict[str, str], payload: dict, timeout: int):
        used_key = headers["x-goog-api-key"]
        seen_keys.append(used_key)
        assert "gemini-flash-lite-latest:generateContent" in url
        if used_key == "key-rate-limited":
            return 429, '{"error": {"message": "Quota exceeded"}}'
        return 200, _fake_gemini_response_body(
            {
                "is_administrative_document": True,
                "doc_number": "12 /BQLDAĐS-DA5",
                "issue_date": "2026-01-06",
                "issue_date_raw": "ngày 06 tháng 01 năm 2026",
                "doc_type": "Công văn",
                "issuer_name": "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT",
                "signer_name": "Nguyễn Hữu Tín",
                "signer_title": "PHÓ GIÁM ĐỐC",
                "summary": "V/v phối hợp hoàn thiện hồ sơ giải phóng mặt bằng",
                "recipients_to": "UBND tỉnh Bắc Ninh",
                "document_group": "GPMB",
            }
        )

    ai_cfg = AiConfig(
        enabled=True,
        api_keys=["key-rate-limited", "key-good-backup"],
        model="gemini-flash-lite-latest",
    )
    client = GeminiVisionClient(ai_cfg, http_post=fake_http_post)
    conn = client.test_connection()
    assert conn.ok is True
    assert conn.working_key_index == 2
    assert seen_keys == ["key-rate-limited", "key-good-backup"]

    seen_keys.clear()
    data = client.extract_metadata_from_image(b"\xff\xd8\xff", file_name="12.pdf", page_count=3)
    assert data["doc_number"] == "12 /BQLDAĐS-DA5"
    assert data["issuer_name"] == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    # Cooldown remembers key-rate-limited was throttled and jumps straight to key-good-backup
    assert seen_keys == ["key-good-backup"]


def test_p1b_smart_3tier_routing_and_lock_preservation(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Smart 3-Tier: Tier1 skips AI; Tier2 uses Gemini & preserves LOCKs; offline/error falls back to Tesseract."""
    docs_dir = tmp_path / "docs_3tier"
    docs_dir.mkdir()

    # Clean Tier 1 native text PDF
    tier1_pdf = create_text_pdf(
        docs_dir / "tier1_clean.pdf",
        [
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "So: 125/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "QUYET DINH phe duyet du an dau tu xay dung tuyen duong sat.",
            ]
        ],
    )
    # Tier 2 scanned PDF (image-only, 4 pages)
    tier2_scan_pdf = create_image_only_pdf(docs_dir / "tier2_scan_4p.pdf", page_count=4)
    # Tier 2 fallback PDF
    tier2_fallback_pdf = create_image_only_pdf(docs_dir / "tier2_fallback_2p.pdf", page_count=2)

    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    d1 = repo.get_by_path(str(tier1_pdf.resolve()))
    d2 = repo.get_by_path(str(tier2_scan_pdf.resolve()))
    d3 = repo.get_by_path(str(tier2_fallback_pdf.resolve()))
    assert d1 and d1.id and d2 and d2.id and d3 and d3.id

    # Lock 'summary' on d2 before running AI so Field Locking is guaranteed honored
    repo.edit_field(d2.id, "summary", "Trích yếu đã được người dùng khóa", lock=True)

    ai_calls = {"count": 0}
    ocr_calls = {"count": 0}

    def forbid_tesseract(*args, **kwargs):
        ocr_calls["count"] += 1
        raise AssertionError("Tesseract must NOT run for Tier 1 clean text or Tier 2 AI online path")

    monkeypatch.setattr(TesseractOcrEngine, "ocr_image", forbid_tesseract)

    def ok_gemini_http(url: str, headers: dict[str, str], payload: dict, timeout: int):
        ai_calls["count"] += 1
        return 200, _fake_gemini_response_body(
            {
                "is_administrative_document": True,
                "doc_number": "12 /BQLDAĐS-DA5",
                "issue_date": "2026-01-06",
                "issue_date_raw": "ngày 06 tháng 01 năm 2026",
                "doc_type": "Công văn",
                "issuer_name": "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT",
                "signer_name": "Nguyễn Hữu Tín",
                "signer_title": "PHÓ GIÁM ĐỐC",
                "summary": "V/v bị ghi đè nếu mất LOCK",
                "recipients_to": "UBND tỉnh Bắc Ninh",
                "document_group": "GPMB",
            }
        )

    ai_cfg = AiConfig(enabled=True, api_keys=["test-ai-key"], model="gemini-2.5-flash")
    client_ok = GeminiVisionClient(ai_cfg, http_post=ok_gemini_http)
    ext_svc = ExtractionService(initialized_db)

    # 1. Tier 1 Clean PDF -> 0 AI calls, 0 Tesseract
    res1, _ = ext_svc.extract_document_with_main_doc_ocr(
        d1.id, ocr_config=tmp_config.ocr, ai_config=ai_cfg, ai_client=client_ok
    )
    assert ai_calls["count"] == 0
    assert ocr_calls["count"] == 0
    assert res1.doc_number_normalized == "125/QĐ-UBND"

    # 2. Tier 2 Scan PDF + AI enabled -> 1 Gemini call, 0 Tesseract, LOCKED summary preserved
    res2, run2 = ext_svc.extract_document_with_main_doc_ocr(
        d2.id, ocr_config=tmp_config.ocr, ai_config=ai_cfg, ai_client=client_ok
    )
    assert run2 is None
    assert ai_calls["count"] == 1
    assert ocr_calls["count"] == 0
    assert res2.doc_number_normalized == "12/BQLDAĐS-DA5"
    assert res2.issuer_name == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    saved_d2 = repo.get_by_id(d2.id)
    assert saved_d2 is not None
    assert saved_d2.doc_number == "12/BQLDAĐS-DA5"
    assert saved_d2.summary == "Trích yếu đã được người dùng khóa"
    assert saved_d2.field_traces["doc_number"].extraction_method == ExtractionMethod.AI_VISION
    assert saved_d2.field_traces["doc_number"].text_source == TextSource.AI_VISION
    fts_ids = repo.search_fts("BQLDAĐS")
    assert d2.id in fts_ids

    # 3. Tier 2 API failure -> smooth fallback to Offline Tesseract pipeline without exception
    def failing_http(url: str, headers: dict[str, str], payload: dict, timeout: int):
        return 503, "Service Unavailable"

    client_fail = GeminiVisionClient(ai_cfg, http_post=failing_http)
    fallback_spy = {"ocr": 0}

    class _FallbackOcrEngine:
        engine_name = "fallback-tesseract"

        def check_status(self):
            from pdf_doc_manager.domain.models import OcrRuntimeStatus

            return OcrRuntimeStatus(engine_name="fallback-tesseract", is_installed=True, is_ready=True, version="5.5.3")

        def is_available(self, language: str = "vie+eng") -> bool:
            return True

        def ocr_image(self, image_bytes: bytes, *, page_number: int = 1, psm: int | None = None, **kwargs):
            from pdf_doc_manager.domain.enums import OcrStatus
            from pdf_doc_manager.domain.models import OcrPageResult

            fallback_spy["ocr"] += 1
            return OcrPageResult(
                page_number=page_number,
                text="ỦY BAN NHÂN DÂN TỈNH BẮC NINH\nSố: 99/CV-UBND\nV/v xử lý fallback offline\n",
                mean_confidence=0.90,
                status=OcrStatus.SUCCESS,
                engine_name="fallback-tesseract",
            )

    res3, run3 = ext_svc.extract_document_with_main_doc_ocr(
        d3.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client_fail,
        ocr_engine=_FallbackOcrEngine(),
        offline_policy="IMMEDIATE_OCR",
    )
    assert fallback_spy["ocr"] >= 1
    assert run3 is not None
    assert res3.doc_number_normalized == "99/CV-UBND"

    # 4. Tier 3 explicit manual AI re-extract upgrades REVIEW_REQUIRED doc while keeping LOCK
    repo.edit_field(d3.id, "issuer_name", "Cơ quan đã khóa tay", lock=True)
    res3_ai = ext_svc.extract_document_with_ai(
        d3.id, ai_config=ai_cfg, ai_client=client_ok
    )
    assert res3_ai.doc_number_normalized == "12/BQLDAĐS-DA5"
    saved_d3 = repo.get_by_id(d3.id)
    assert saved_d3 is not None
    assert saved_d3.issuer_name == "Cơ quan đã khóa tay"
    assert saved_d3.doc_number == "12/BQLDAĐS-DA5"


def test_p1b_qt_ui_ai_settings_and_review_buttons(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Qt UI exposes Gemini AI controls in SettingsView and AI re-extract actions in ReviewView."""
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    cfg = AppConfig.create(base_dir=tmp_path / "qt_app", portable=False)
    cfg.ensure_directories()
    settings_svc = SettingsService(initialized_db, cfg)
    settings_view = SettingsView(settings_svc)
    qtbot.addWidget(settings_view)

    assert settings_view.chk_ai_enabled.isChecked() is True
    assert settings_view.cmb_ai_model.currentText() == "gemini-flash-lite-latest"

    settings_view.chk_ai_enabled.setChecked(True)
    settings_view.cmb_ai_model.setCurrentText("gemini-4-hydrogen")
    settings_view.txt_ai_keys.setPlainText("AIza-key-1\nAIza-key-2")
    settings_view._save_settings()

    assert cfg.ai.enabled is True
    assert cfg.ai.model == "gemini-4-hydrogen"
    assert cfg.ai.api_keys == ["AIza-key-1", "AIza-key-2"]

    # ReviewView shows both single-doc & batch AI buttons and emits document IDs cleanly
    docs_dir = tmp_path / "qt_docs"
    docs_dir.mkdir()
    pdf_p = create_image_only_pdf(docs_dir / "review_scan.pdf", page_count=1)
    ScanService(initialized_db).scan_folder_path(docs_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_p.resolve()))
    assert doc and doc.id is not None

    # Mark REVIEW_REQUIRED so it enters Review queue
    doc.review_status = ReviewStatus.REVIEW_REQUIRED
    DocumentRepository(initialized_db).upsert_document(doc, pages=None)

    review_view = ReviewView(
        DocumentService(initialized_db),
        ReviewService(initialized_db),
        settings_svc.list_projects,
    )
    qtbot.addWidget(review_view)
    review_view.reload()
    qtbot.waitUntil(lambda: not review_view.is_loading(), timeout=5000)

    emitted: list[list[int]] = []
    review_view.ai_extract_requested.connect(emitted.append)
    assert review_view.btn_ai_reextract.isEnabled() is True
    assert review_view.btn_ai_reextract_batch.isEnabled() is True

    review_view.btn_ai_reextract.click()
    review_view.btn_ai_reextract_batch.click()
    assert emitted == [[doc.id], [doc.id]]
