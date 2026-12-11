"""Regression tests for v1.4.31 CAD extraction anti-stall & Stage 2 quota shield."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AiConfig, AppConfig
from pdf_doc_manager.constants import META_EXTRACTED_WITH_HEADER_OCR_KEY
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.header_field_gate import (
    evaluate_stage1_needs_header_zoom,
)
from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import HeaderOcrAnalyzer
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.pdf_factory import create_text_pdf


@pytest.mark.parametrize(
    "doc_type",
    [
        "Bản vẽ",
        "Hồ sơ thiết kế",
        "Báo cáo nghiên cứu khả thi",
        "Báo cáo nghiên cứu tiền khả thi",
        "Báo cáo khảo sát",
        "Chỉ dẫn kỹ thuật",
        "Dự toán / Bảng giá",
        "Chứng chỉ / CO-CQ",
        "Hồ sơ dự thầu",
        "Phi văn bản",
    ],
)
def test_stage2_header_zoom_skips_technical_dossiers_and_drawings(doc_type: str) -> None:
    res = SimpleNamespace(
        review_status=ReviewStatus.AUTO_VERIFIED,
        doc_number=None,
        issue_date=None,
        issuer_name="Viện Khảo sát Thiết kế số 4",
        doc_type=doc_type,
        summary="Bản vẽ mặt bằng hướng tuyến ga Lào Cai",
        field_traces={},
    )
    should_zoom, reasons = evaluate_stage1_needs_header_zoom(res)
    assert should_zoom is False
    assert reasons == ()


def test_stage2_header_zoom_still_triggers_for_official_letters() -> None:
    res = SimpleNamespace(
        review_status=ReviewStatus.REVIEW_REQUIRED,
        doc_number=None,
        issue_date="2026-05-10",
        issuer_name="BỘ XÂY DỰNG",
        doc_type="Công văn",
        summary="Về việc thẩm định thiết kế",
        field_traces={},
    )
    should_zoom, reasons = evaluate_stage1_needs_header_zoom(res)
    assert should_zoom is True
    assert "STAGE1_MISSING_DOC_NUMBER" in reasons


def test_header_ocr_skips_large_format_cad_sheets_and_drawings() -> None:
    cad_page = PageContent(
        page_number=1,
        raw_text="KCN ĐÔNG AN\nKCN Y CAN\nXã Lâm Giang\nPhường Yên Bái",
        text_source=TextSource.PDF_TEXT,
        page_width=2268.0,
        page_height=842.0,
    )
    empty_res = ExtractionResult(
        doc_type=None,
        review_status=ReviewStatus.REVIEW_REQUIRED,
    )
    should_cad, reasons_cad = HeaderOcrAnalyzer.should_run_header_ocr(
        cad_page,
        empty_res,
        has_signatures_or_annots=True,
    )
    assert should_cad is False
    assert reasons_cad == []

    a4_drawing_page = PageContent(
        page_number=1,
        raw_text="Drawing title block",
        text_source=TextSource.PDF_TEXT,
        page_width=595.0,
        page_height=842.0,
    )
    drawing_res = ExtractionResult(
        doc_type="Bản vẽ",
        review_status=ReviewStatus.AUTO_VERIFIED,
    )
    should_drw, _ = HeaderOcrAnalyzer.should_run_header_ocr(
        a4_drawing_page,
        drawing_res,
        has_signatures_or_annots=True,
    )
    assert should_drw is False


def test_tier1_non_admin_native_skips_header_ocr_and_marks_up_to_date(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "cad_maps"
    folder.mkdir()
    pdf_path = create_text_pdf(
        folder / "VB_2 2 CT LC 2.pdf",
        pages_text=[
            [
                "KCN DONG AN",
                "KCN Y CAN",
                "KCN PHIA NAM",
                "KCN THINH HUNG",
                "KCN AU LAU",
                "Xa Lam Giang",
                "Xa Tan Hop",
                "Phuong Nam Cuong",
                "Xa Bao Yen",
                "Xa Chieng Ken",
                "Phuong Van Phu",
                "Phuong Yen Bai",
                "Xa Quy Mong",
                "Xa Xuan Ai",
                "Xa Chau Que",
                "KCN Minh Quan",
                "KCN Au Lau Mo Rong",
                "Cum cong nghiep Dong An",
                "Cum cong nghiep Bao Hung",
                "Ban do mat bang huong tuyen duong sat Lao Cai Ha Noi Hai Phong doan qua tinh Lao Cai",
                "Ty le 1/10000 - To so 2 - Khu vuc ga va tuyen chinh KM45+000 den KM112+500",
            ]
        ],
        page_width=2268,
        page_height=842,
    )

    ScanService(initialized_db).scan_folder_path(folder)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    header_ocr_called = {"count": 0}
    orig_analyze = HeaderOcrAnalyzer.analyze_and_reconcile

    def _spy_analyze(self_a: Any, *args: Any, **kwargs: Any) -> Any:
        header_ocr_called["count"] += 1
        return orig_analyze(self_a, *args, **kwargs)

    monkeypatch.setattr(HeaderOcrAnalyzer, "analyze_and_reconcile", _spy_analyze)

    ai_cfg = AiConfig(enabled=True, api_keys=["test-key"], route_non_admin_text_to_vision=False)
    client = GeminiVisionClient(ai_cfg, http_post=lambda *_a, **_kw: (500, "should not be called"))

    ext_svc = ExtractionService(initialized_db)
    ext_svc.extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ai_config=ai_cfg,
        ai_client=client,
    )

    assert header_ocr_called["count"] == 0
    saved = repo.get_by_id(doc.id)
    assert saved is not None
    assert "TIER1_NON_ADMIN_NATIVE" in saved.review_reasons
    assert saved.pdf_metadata.get(META_EXTRACTED_WITH_HEADER_OCR_KEY) == "1"
    assert ext_svc.is_document_up_to_date(saved, require_header_ocr_pass=True) is True


def test_vision_ai_skips_stage2_and_sig_reopen_on_drawing(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = tmp_path / "cad_ai"
    folder.mkdir()
    pdf_path = create_text_pdf(
        folder / "VB_2 5 HT HN.pdf",
        pages_text=[["CAD MAP"]],
        page_width=2268,
        page_height=842,
    )

    ScanService(initialized_db).scan_folder_path(folder)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    api_calls = {"count": 0}
    sig_calls = {"count": 0}

    def fake_http(*_a: Any, **_kw: Any) -> tuple[int, str]:
        api_calls["count"] += 1
        body = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "is_administrative_document": False,
                                        "doc_number": "2024-TEDI-DS4",
                                        "issue_date": None,
                                        "doc_type": "Bản vẽ",
                                        "issuer_name": "TEDI",
                                        "summary": "Bản vẽ hướng tuyến Hà Nội",
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        return 200, json.dumps(body)

    eng = Pypdfium2Engine()
    orig_sigs = eng.get_digital_signatures

    def _spy_sigs(fp: Path) -> list[dict[str, str]]:
        sig_calls["count"] += 1
        return orig_sigs(fp)

    monkeypatch.setattr(eng, "get_digital_signatures", _spy_sigs)

    ai_cfg = AiConfig(
        enabled=True,
        api_keys=["test-key"],
        stage2_header_zoom_enabled=True,
        route_non_admin_text_to_vision=True,
    )
    client = GeminiVisionClient(ai_cfg, http_post=fake_http)

    ext_svc = ExtractionService(initialized_db)
    ext_svc.extract_document_with_ai(
        doc.id,
        ai_config=ai_cfg,
        ai_client=client,
        pdf_engine=eng,
        ocr_config=tmp_config.ocr,
    )

    # Exactly 1 Stage-1 AI call (no Stage-2 240-DPI re-render!) and 0 digital-signature PDF re-opens
    assert api_calls["count"] == 1
    assert sig_calls["count"] == 0
