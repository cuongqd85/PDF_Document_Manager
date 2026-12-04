"""Unit & integration tests for English & Bilingual (FIDIC / Letter / MoM) OCR & metadata extraction."""

from __future__ import annotations

import json
import re
from pathlib import Path

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrStatus, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import OcrPageResult, OcrRuntimeStatus, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    _ADMIN_VISION_PROMPT,
    GeminiVisionClient,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.non_admin_filter import (
    assess_page1_administrative,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.ocr.winrt_engine import (
    AutoOcrEngine,
    WinRtOcrEngine,
    is_likely_english_text,
)
from tests.fixtures.ocr_fixtures import create_clean_document_image_bytes
from tests.fixtures.pdf_factory import create_text_pdf


def test_english_fidic_consultant_letter_extraction(tmp_path: Path) -> None:
    """FIDIC international consultant letter extracts Ref, English date, To/Attn, Subject, Team Leader & Letter."""
    page1 = PageContent(
        page_number=1,
        raw_text=(
            "SYSTRA INTERNATIONAL CONSULTING JV\n"
            "Our Ref: CS-CL/LET/2026-042\n"
            "Your Ref: 125/BQLDADS-DA5\n"
            "Date: 15 November 2026\n"
            "To: Project Management Unit of Railways\n"
            "Attn: Mr. Tran Van Binh - Project Director\n"
            "Subject: Submission of Monthly Progress Report No. 12 and EOT Assessment\n"
            "Dear Mr. Director,\n"
            "Pursuant to Sub-Clause 4.21 of the FIDIC Conditions of Contract, please find attached\n"
            "the Monthly Progress Report covering construction activities in November 2026.\n"
            "Yours faithfully,\n"
            "John M. Smith\n"
            "Team Leader\n"
            "Cc: File, Head Office\n"
        ),
        text_source=TextSource.PDF_TEXT,
        page_width=595.0,
        page_height=842.0,
    )

    is_non_admin, reason = assess_page1_administrative(page1)
    assert is_non_admin is False, reason

    res = AdminDocumentExtractionPipeline().extract([page1], tmp_path / "fidic_letter.pdf")
    assert res.doc_number == "CS-CL/LET/2026-042"
    assert res.issue_date == "2026-11-15"
    assert res.doc_type == "Letter"
    assert "SYSTRA" in (res.issuer_name or "").upper()
    assert res.summary == "Submission of Monthly Progress Report No. 12 and EOT Assessment"
    assert res.recipients_to is not None
    assert "Project Management Unit of Railways" in res.recipients_to
    assert "Attn: Mr. Tran Van Binh" in res.recipients_to
    assert "Head Office" not in res.recipients_to
    assert res.signer_name == "John M. Smith"
    assert res.signer_title == "Team Leader"


def test_bilingual_minutes_of_meeting_and_english_date_variants(tmp_path: Path) -> None:
    """Bilingual English-Vietnamese MoM and US/dash dates (November 15, 2026 / 15-Nov-2026) extract cleanly."""
    mom_page = PageContent(
        page_number=1,
        raw_text=(
            "ASIA RAILWAY SUPERVISION CONSORTIUM\n"
            "Ref.: MOM-2026-11-05\n"
            "November 15, 2026\n"
            "MINUTES OF MEETING / BIÊN BẢN HỌP GIAO BAN\n"
            "To: Project Management Unit\n"
            "Attention: Dr. Le Van Hung - Deputy General Director\n"
            "Re: Site Handover Progress at Cam Ly Bridge Package XL-CL\n"
            "1. Review of site clearance status.\n"
            "Sincerely,\n"
            "Dr. Robert Chen\n"
            "Chief Resident Engineer\n"
        ),
        text_source=TextSource.PDF_TEXT,
        page_width=595.0,
        page_height=842.0,
    )
    res_mom = AdminDocumentExtractionPipeline().extract([mom_page], tmp_path / "mom.pdf")
    assert res_mom.doc_number == "MOM-2026-11-05"
    assert res_mom.issue_date == "2026-11-15"
    assert res_mom.doc_type == "Minutes of Meeting"
    assert res_mom.summary == "Site Handover Progress at Cam Ly Bridge Package XL-CL"
    assert res_mom.recipients_to is not None and "Project Management Unit" in res_mom.recipients_to
    assert res_mom.signer_name == "Dr. Robert Chen"
    assert res_mom.signer_title == "Chief Resident Engineer"

    # Dash abbreviated month + Letter No.: + Notice + Project Director
    notice_page = PageContent(
        page_number=1,
        raw_text=(
            "GLOBAL INFRASTRUCTURE CORP\n"
            "Letter No.: GIC-2026-88\n"
            "15-Nov-2026\n"
            "NOTICE TO PROCEED\n"
            "To: Civil Contractor JV\n"
            "Subject: Commencement Date for Package CP02\n"
            "Yours sincerely,\n"
            "David Brown\n"
            "Project Director\n"
        ),
        text_source=TextSource.PDF_TEXT,
        page_width=595.0,
        page_height=842.0,
    )
    res_notice = AdminDocumentExtractionPipeline().extract([notice_page], tmp_path / "notice.pdf")
    assert res_notice.doc_number == "GIC-2026-88"
    assert res_notice.issue_date == "2026-11-15"
    assert res_notice.doc_type == "Notice"
    assert res_notice.signer_name == "David Brown"
    assert res_notice.signer_title == "Project Director"

    # Check Report & Contract doc types and No.: / General Director / Deputy General Director
    for heading, expected_type, code, title in [
        ("MONTHLY PROGRESS REPORT", "Report", "No.: RPT-2026/09", "General Director"),
        ("CONTRACT AGREEMENT", "Contract", "No.: FIDIC-2026/01", "Deputy General Director"),
    ]:
        p = PageContent(
            page_number=1,
            raw_text=(
                f"INTERNATIONAL JV\n{code}\n15 November 2026\n{heading}\n"
                f"To: Employer Representative\nSubject: Project Execution Summary\n"
                f"Sincerely,\nMichael Taylor\n{title}\n"
            ),
            text_source=TextSource.PDF_TEXT,
            page_width=595.0,
            page_height=842.0,
        )
        out = AdminDocumentExtractionPipeline().extract([p], tmp_path / f"{expected_type}.pdf")
        assert out.doc_type == expected_type
        assert out.signer_name == "Michael Taylor"
        assert out.signer_title == title


def test_auto_ocr_prefers_winrt_en_us_for_english_and_keeps_tesseract_for_vietnamese() -> None:
    """AutoOcrEngine routes English docs directly to WinRT en-US and Vietnamese docs to Tesseract vie+eng."""
    assert is_likely_english_text("Our Ref: CS-CL/LET/2026-042\nSubject: Progress Report") is True
    assert is_likely_english_text("CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM\nSố: 12/QĐ-UBND") is False

    calls: list[tuple[str, str]] = []

    class _MockWinRt(WinRtOcrEngine):
        def _query_installed_languages(self):
            return True, ["en-US"], None

        def _recognize_bgra(self, bgra, language_tag: str):
            calls.append(("winrt", language_tag))
            return "Our Ref: CS-CL/LET/2026-042", []

    class _MockTess(TesseractOcrEngine):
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
            calls.append(("tesseract", language))
            return OcrPageResult(
                page_number=page_number,
                text="Số: 12/BQLDAĐS-DA5",
                mean_confidence=0.92,
                engine_name="tesseract",
                status=OcrStatus.SUCCESS,
            )

    auto = AutoOcrEngine(winrt_engine=_MockWinRt(), tesseract_engine=_MockTess())
    img_bytes = create_clean_document_image_bytes(["Our Ref: CS-CL/LET/2026-042"])

    res_en = auto.ocr_image(img_bytes, page_number=1, language="vie+eng", prefer_english=True)
    assert res_en.status == OcrStatus.SUCCESS
    assert res_en.engine_name == "winrt"

    res_vi = auto.ocr_image(img_bytes, page_number=1, language="vie+eng", prefer_english=False)
    assert res_vi.status == OcrStatus.SUCCESS
    assert res_vi.engine_name == "tesseract"
    assert calls == [("winrt", "en-US"), ("tesseract", "vie+eng")]


def test_bilingual_gemini_prompt_preserves_original_language_and_end_to_end_pdf(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    """Gemini prompt enforces non-translation; end-to-end FIDIC PDF scans & indexes via Tier 1 Fast Path."""
    assert "KHÔNG tự ý dịch" in _ADMIN_VISION_PROMPT
    assert "Minutes of Meeting" in _ADMIN_VISION_PROMPT
    assert "Team Leader" in _ADMIN_VISION_PROMPT
    assert "Project Director" in _ADMIN_VISION_PROMPT

    # Verify Gemini JSON bilingual preservation without translation
    def fake_http(url: str, headers: dict[str, str], payload: dict, timeout: int):
        return (
            200,
            json.dumps(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "is_administrative_document": True,
                                                "doc_number": "CS-CL/LET/2026-042",
                                                "issue_date": "2026-11-15",
                                                "issue_date_raw": "15 November 2026",
                                                "doc_type": "Letter",
                                                "issuer_name": "SYSTRA CONSULTING JV",
                                                "signer_name": "John M. Smith",
                                                "signer_title": "Team Leader",
                                                "summary": "Submission of Monthly Progress Report No. 12",
                                                "recipients_to": "Project Management Unit of Railways",
                                                "document_group": "Báo cáo",
                                            },
                                            ensure_ascii=False,
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                }
            ),
        )

    ai_data = GeminiVisionClient(
        tmp_config.ai.__class__(enabled=True, api_keys=["k1"]),
        http_post=fake_http,
    ).extract_metadata_from_image(b"\xff\xd8\xff", file_name="fidic.pdf", page_count=1)
    assert ai_data["doc_type"] == "Letter"
    assert ai_data["summary"] == "Submission of Monthly Progress Report No. 12"

    # End-to-end PDF creation -> ScanService -> ExtractionService -> SQLite + FTS5
    docs_dir = tmp_path / "en_docs"
    docs_dir.mkdir()
    pdf_path = create_text_pdf(
        docs_dir / "FIDIC_Letter_2026_042.pdf",
        [
            [
                "SYSTRA CONSULTING JV",
                "Our Ref: CS-CL/LET/2026-042",
                "Date: 15 November 2026",
                "To: Project Management Unit of Railways",
                "Attn: Mr. Tran Van Binh - Project Director",
                "Subject: Submission of Monthly Progress Report No. 12",
                "Dear Sir,",
                "Please find enclosed the report per FIDIC Sub-Clause 4.21.",
                "Yours faithfully,",
                "John M. Smith",
                "Team Leader",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(docs_dir)
    repo = DocumentRepository(initialized_db)
    doc = repo.get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    ext = ExtractionService(initialized_db)
    res, run = ext.extract_document_with_main_doc_ocr(doc.id, ocr_config=tmp_config.ocr)
    assert run is None  # Tier 1 Fast Path, 0 OCR
    assert res.review_status != ReviewStatus.SKIPPED_NON_TEXT
    assert res.doc_number == "CS-CL/LET/2026-042"
    assert res.issue_date == "2026-11-15"
    assert res.doc_type == "Letter"
    assert res.signer_name == "John M. Smith"
    assert res.signer_title == "Team Leader"
    assert doc.id in repo.search_fts("SYSTRA")
