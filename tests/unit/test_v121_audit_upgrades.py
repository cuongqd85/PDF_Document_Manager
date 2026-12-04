"""Comprehensive unit & integration tests for PDF Document Manager v1.2.1 upgrades."""

from __future__ import annotations

import builtins
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from pdf_doc_manager import app as app_mod
from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.main_doc_ocr_orchestrator import (
    MainDocumentOcrOrchestrator,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AppConfig, OcrConfig
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    OcrStatus,
    PdfType,
    ReviewStatus,
    TextSource,
)
from pdf_doc_manager.domain.models import (
    DocumentRecord,
    OcrPageResult,
    OcrRuntimeStatus,
    PageContent,
    PdfDocumentInfo,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    select_footer_page_number,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.issuer_parser import normalize_issuer_name
from pdf_doc_manager.infrastructure.extraction.main_document_boundary_detector import (
    MainDocumentBoundaryDetector,
)
from pdf_doc_manager.infrastructure.ocr.pipeline import (
    PdfOcrPipeline,
    is_table_or_drawing_page,
)
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import (
    Pypdfium2Engine,
    _clean_human_signature_name,
    _extract_der_oid_strings,
    _extract_raw_pdf_sig_signers,
    extract_digital_signature_signers,
)
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    is_network_or_cloud_stream_path,
    normalize_scan_root,
    strip_windows_long_path_prefix,
    to_windows_long_path,
)
from pdf_doc_manager.ui.views.settings_view import (
    API_KEY_STUDIO_URL,
    ApiKeyGuideDialog,
    SettingsView,
)


def _make_blank_scan_pdf(path: Path, page_count: int) -> Path:
    img = Image.new("RGB", (600, 800), color="white")
    pages = [img.copy() for _ in range(page_count)]
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:])
    return path


class _CountingFakePdfEngine:
    def __init__(self, page_count: int) -> None:
        self.page_count = page_count

    def inspect_document(self, file_path: Path) -> PdfDocumentInfo:
        return PdfDocumentInfo(
            file_path=file_path,
            page_count=self.page_count,
            pdf_type=PdfType.SCANNED,
            engine_name="fake",
        )

    def extract_all_pages(self, file_path: Path) -> list[PageContent]:
        return [
            PageContent(page_number=i, raw_text="", text_source=TextSource.UNKNOWN)
            for i in range(1, self.page_count + 1)
        ]

    def render_page_image(self, file_path: Path, page_number: int, dpi: int = 300) -> bytes:
        return b"PNG"


class _CountingFakeOcrEngine:
    def __init__(self, page_texts: dict[int, tuple[str, float]] | None = None) -> None:
        self.calls: list[int] = []
        self._page_texts = page_texts or {}

    @property
    def engine_name(self) -> str:
        return "fake_ocr"

    def check_status(self, *, force_refresh: bool = False) -> OcrRuntimeStatus:
        return OcrRuntimeStatus(
            engine_name="fake_ocr",
            is_installed=True,
            is_ready=True,
            version="1.0",
            has_vie=True,
            has_eng=True,
            available_languages=["vie", "eng"],
        )

    def is_available(self, language: str = "vie+eng") -> bool:
        return True

    def ocr_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int = 1,
        language: str = "vie+eng",
        cancellation_token=None,
    ) -> OcrPageResult:
        self.calls.append(page_number)
        txt, conf = self._page_texts.get(
            page_number,
            ("BỘ XÂY DỰNG\nBẢNG KHỐI LƯỢNG TỔNG HỢP STT 1 2 3 4 5", 0.90),
        )
        return OcrPageResult(
            page_number=page_number,
            status=OcrStatus.SUCCESS,
            engine_name="fake_ocr",
            engine_version="1.0",
            language=language,
            text=txt,
            mean_confidence=conf,
        )


def test_v121_ocr_page_cap_and_table_retry_cap(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    pdf_path = _make_blank_scan_pdf(tmp_path / "thick_table_30p.pdf", page_count=30)
    repo = DocumentRepository(initialized_db)
    from pdf_doc_manager.domain.models import WatchedFolder
    from pdf_doc_manager.infrastructure.db.repositories import FolderRepository

    f = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="tmp")
    )
    doc = DocumentRecord(
        folder_id=f.id or 1,
        file_path=str(pdf_path),
        folder_path=str(tmp_path),
        relative_path=pdf_path.name,
        file_name=pdf_path.name,
        file_size=pdf_path.stat().st_size,
        mtime_ns=123,
        sha256="a" * 64,
        file_sync_state=FileSyncState.READY,
        page_count=30,
        pdf_type=PdfType.SCANNED,
        needs_ocr=True,
    )
    repo.upsert_document(doc, pages=[PageContent(page_number=i, raw_text="") for i in range(1, 31)])

    fake_ocr = _CountingFakeOcrEngine(
        {
            1: ("BỘ XÂY DỰNG\nBẢNG TỔNG HỢP KHỐI LƯỢNG HẠNG MỤC", 0.90),
        }
    )
    cfg = OcrConfig(
        engine="tesseract",
        max_retries=2,
        max_ocr_pages_per_doc=8,
        enable_preprocessing=False,
        enable_cache=False,
    )
    orch = MainDocumentOcrOrchestrator(
        initialized_db,
        ocr_config=cfg,
        pdf_engine=_CountingFakePdfEngine(30),
        ocr_engine=fake_ocr,
    )
    _, boundary, run = orch.prepare_main_document_pages(doc)
    assert run is not None
    assert run.ocr_pages_count <= 8
    assert boundary.stopped_early_ocr is True

    # Table/drawing low-confidence page should cap retries at max_retries=1 (<=2 attempts total)
    low_table_ocr = _CountingFakeOcrEngine(
        {1: ("BAN VE MAT BANG TY LE 1:500 STT 1 2 3 4 5", 0.30)}
    )
    pipe = PdfOcrPipeline(
        pdf_engine=_CountingFakePdfEngine(1),
        ocr_engine=low_table_ocr,
        ocr_config=OcrConfig(max_retries=3, enable_preprocessing=False, enable_cache=False),
    )
    assert is_table_or_drawing_page("BAN VE MAT BANG TY LE 1:500", None) is True
    attempts = pipe.process_single_page(
        pdf_path,
        PageContent(page_number=1, raw_text=""),
        total_pages=1,
        file_sha256="b" * 64,
    )
    assert len(attempts) == 2
    assert len(low_table_ocr.calls) == 2


def test_v121_boundary_detector_o1_122_pages() -> None:
    detector = MainDocumentBoundaryDetector(max_scan_pages=25)
    pages = [
        PageContent(
            page_number=i,
            raw_text=f"Chương mục hồ sơ mời thầu trang {i}. Yêu cầu kỹ thuật gói thầu xây lắp.",
            text_source=TextSource.PDF_TEXT,
        )
        for i in range(1, 123)
    ]
    t0 = time.perf_counter()
    for k in range(1, len(pages) + 1):
        dec = detector.evaluate_prefix(pages[:k], total_pages=122)
        if dec.should_stop:
            break
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert dec.should_stop is True
    assert dec.boundary.main_pages == list(range(1, 26))
    assert dec.boundary.skipped_pages == list(range(26, 123))


def test_v121_windows_long_path_subst_and_drive_stream_skip(tmp_path: Path) -> None:
    if os.name == "nt":
        short_p = r"F:\Docs\a.pdf"
        long_p = "F:\\" + ("a" * 245) + "\\file.pdf"
        assert to_windows_long_path(short_p) == short_p
        prefixed = to_windows_long_path(long_p)
        assert prefixed.startswith("\\\\?\\")
        assert strip_windows_long_path_prefix(prefixed) == long_p

    # normalize_scan_root must NOT call Path.resolve() (which destroys subst X:\)
    with patch.object(Path, "resolve", side_effect=AssertionError("resolve must not be called")):
        norm = normalize_scan_root(tmp_path)
        assert str(norm) == os.path.abspath(str(tmp_path))

    assert is_network_or_cloud_stream_path(Path(r"G:\My Drive\DuAn\test.pdf")) is True
    assert is_network_or_cloud_stream_path(Path(r"G:\.shortcut-targets-by-id\123\CamLy")) is True
    assert is_network_or_cloud_stream_path(Path(r"\\fileserver\share\test.pdf")) is True

    sample = tmp_path / "stream_sim.pdf"
    sample.write_bytes(b"%PDF-1.4\n%%EOF")
    checker = FileReadinessChecker(stability_probe_delay_seconds=0.0)
    with patch.object(builtins, "open", side_effect=AssertionError("Should not open stream file")):
        state, sz, _, _ = checker.classify(sample, probe_read=False)
    assert state == FileSyncState.READY
    assert sz == sample.stat().st_size


def test_v121_expanded_footer_search_and_digital_sig_recovery(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    pages = [
        PageContent(page_number=i, raw_text=f"Điều {i}. Nội dung quyết định.", text_source=TextSource.PDF_TEXT)
        for i in range(1, 26)
    ]
    pages[8] = PageContent(
        page_number=9,
        raw_text="Nơi nhận:\n- Như Điều 3;\nKT. BỘ TRƯỞNG\nTHỨ TRƯỞNG\nNguyễn Danh Huy",
        text_source=TextSource.PDF_TEXT,
    )
    footer_pno = select_footer_page_number(
        Pypdfium2Engine(), tmp_path / "dummy.pdf", page_count=25, pages=pages
    )
    assert footer_pno == 9

    # Human name filter & X.509 DER CN / raw /Sig dict recovery
    assert _clean_human_signature_name("Nguyễn Danh Huy") == "Nguyễn Danh Huy"
    assert _clean_human_signature_name("VNPT-CA Root Certification Authority") is None
    assert _clean_human_signature_name("BAN QUAN LY DU AN DUONG SAT") is None

    der_name = "Nguyễn Văn An".encode("utf-8")
    fake_der = b"\x30\x20\x06\x03\x55\x04\x03\x0c" + bytes([len(der_name)]) + der_name
    assert _extract_der_oid_strings(fake_der, b"\x06\x03\x55\x04\x03") == ["Nguyễn Văn An"]

    raw_pdf = (
        b"%PDF-1.4\n1 0 obj\n<< /Type /Sig /Filter /Adobe.PPKLite /Name (Tr\xc3\xa2n Thi\xe1\xbb\x87n C\xe1\xba\xa3nh) /Reason (K\xc3\xbd duy\xe1\xbb\x87t) >>\nendobj\n%%EOF"
    )
    parsed_raw = _extract_raw_pdf_sig_signers(raw_pdf)
    assert len(parsed_raw) == 1
    assert parsed_raw[0]["signer_name"] == "Trân Thiện Cảnh"

    # Integration with ExtractionService when text lacks human name
    sig_pdf = _make_blank_scan_pdf(tmp_path / "signed_only.pdf", page_count=2)
    with sig_pdf.open("ab") as fh:
        fh.write(
            b"\n% Fake Sig Obj\n<< /Type /Sig /SubFilter /adbe.pkcs7.detached /Name (B\xc3\xb9i Kh\xe1\xba\xafc \xc4\x90i\xe1\xbb\x87p) >>\n"
        )
    assert extract_digital_signature_signers(sig_pdf)[0]["signer_name"] == "Bùi Khắc Điệp"

    from pdf_doc_manager.domain.models import WatchedFolder
    from pdf_doc_manager.infrastructure.db.repositories import FolderRepository

    f = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="sig")
    )
    repo = DocumentRepository(initialized_db)
    doc = DocumentRecord(
        folder_id=f.id or 1,
        file_path=str(sig_pdf),
        folder_path=str(tmp_path),
        relative_path=sig_pdf.name,
        file_name=sig_pdf.name,
        file_size=sig_pdf.stat().st_size,
        mtime_ns=456,
        sha256="c" * 64,
        file_sync_state=FileSyncState.READY,
        page_count=1,
        pdf_type=PdfType.TEXT,
    )
    repo.upsert_document(
        doc,
        pages=[
            PageContent(
                page_number=1,
                raw_text=(
                    "BỘ XÂY DỰNG\nBAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT\n"
                    "Số: 1805/TTr-BQLDAĐS\nHà Nội, ngày 10 tháng 05 năm 2024\n"
                    "TỜ TRÌNH\nVề việc phê duyệt dự án.\nNơi nhận: Bộ Xây dựng.\nKT. GIÁM ĐỐC\nPHÓ GIÁM ĐỐC\n"
                ),
                text_source=TextSource.PDF_TEXT,
            )
        ],
    )
    ext = ExtractionService(initialized_db)
    res = ext.extract_document(doc.id, pdf_engine=Pypdfium2Engine())
    assert res.signer_name == "Bùi Khắc Điệp"
    assert res.field_traces["signer_name"].extraction_rule == "pdf_digital_signature_sig"


def test_v121_issuer_normalization_and_noise_blacklist() -> None:
    assert normalize_issuer_name("Ban Quản lý dự án Đường sắt") == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert normalize_issuer_name("BQLDAĐS") == "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"
    assert normalize_issuer_name("UBND TỈNH BẮC GIANG") == "ỦY BAN NHÂN DÂN TỈNH BẮC GIANG"
    assert normalize_issuer_name("BGTVT") == "BỘ GIAO THÔNG VẬN TẢI"
    assert normalize_issuer_name("BỘ XÂY DỰNG") == "BỘ XÂY DỰNG"
    assert normalize_issuer_name("SYSTRA CONSULTING JV") == "SYSTRA CONSULTING JV"
    assert normalize_issuer_name("SOCIALIST REPUBLIC OF VIETNAM") is None
    assert normalize_issuer_name("MẪU SỐ 02. ĐƠN DỰ THẦU(1)") is None


def test_v121_sha256_inheritance_and_lock_preservation(
    tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    p1 = tmp_path / "orig.pdf"
    p2 = tmp_path / "copy.pdf"
    content = b"%PDF-1.4\n% duplicate content test\n%%EOF"
    p1.write_bytes(content)
    p2.write_bytes(content)

    from pdf_doc_manager.constants import (
        EXTRACTION_PIPELINE_VERSION,
        META_EXTRACTED_SHA256_KEY,
        META_PIPELINE_VERSION_KEY,
    )
    from pdf_doc_manager.domain.models import WatchedFolder
    from pdf_doc_manager.infrastructure.db.repositories import FolderRepository

    f = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path), display_name="dup")
    )
    repo = DocumentRepository(initialized_db)
    sha = "d" * 64
    d1 = DocumentRecord(
        folder_id=f.id or 1,
        file_path=str(p1),
        folder_path=str(tmp_path),
        relative_path="orig.pdf",
        file_name="orig.pdf",
        file_size=len(content),
        mtime_ns=1,
        sha256=sha,
        file_sync_state=FileSyncState.READY,
        page_count=2,
        pdf_type=PdfType.SCANNED,
        ocr_engine="gemini:gemini-3.5-flash-lite",
        ocr_pages_count=2,
        doc_number="12/BQLDAĐS-DA5",
        doc_number_normalized="12/BQLDAĐS-DA5",
        issue_date="2026-01-06",
        doc_type="Công văn",
        issuer_name="BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT",
        signer_name="Lê Hoàng Hà",
        summary="V/v giải phóng mặt bằng",
        overall_confidence=0.95,
        review_status=ReviewStatus.AUTO_VERIFIED,
        content_extracted_at="2026-11-29T00:00:00Z",
        pdf_metadata={
            META_EXTRACTED_SHA256_KEY: sha,
            META_PIPELINE_VERSION_KEY: EXTRACTION_PIPELINE_VERSION,
        },
    )
    d2 = DocumentRecord(
        folder_id=f.id or 1,
        file_path=str(p2),
        folder_path=str(tmp_path),
        relative_path="copy.pdf",
        file_name="copy.pdf",
        file_size=len(content),
        mtime_ns=1,
        sha256=sha,
        is_duplicate_content=True,
        file_sync_state=FileSyncState.READY,
        page_count=2,
        pdf_type=PdfType.SCANNED,
        needs_ocr=True,
        summary="Tóm tắt đã khóa tay",
        locked_fields=["summary"],
    )
    repo.upsert_document(d1, pages=[PageContent(page_number=1, raw_text="orig")])
    repo.upsert_document(d2, pages=[PageContent(page_number=1, raw_text="")])

    ext = ExtractionService(initialized_db)
    res, run = ext.extract_document_with_main_doc_ocr(d2.id)
    assert run is None
    assert res.doc_number == "12/BQLDAĐS-DA5"
    assert res.signer_name == "Lê Hoàng Hà"
    assert res.summary == "Tóm tắt đã khóa tay"
    saved_d2 = repo.get_by_id(d2.id)
    assert saved_d2 is not None
    assert saved_d2.pdf_metadata.get("_inherited_from_doc_id") == str(d1.id)
    assert saved_d2.ocr_engine == "gemini:gemini-3.5-flash-lite"


def test_v121_cli_enable_ai_env_and_export_excel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "cli_data"
    docs_dir = tmp_path / "cli_docs"
    docs_dir.mkdir(parents=True)
    excel_out = tmp_path / "out.xlsx"

    import pypdfium2 as pdfium
    pdf_doc = pdfium.PdfDocument.new()
    pdf_doc.new_page(595, 842)
    pdf_doc.save(docs_dir / "sample.pdf")
    pdf_doc.close()

    monkeypatch.setenv("GEMINI_API_KEYS", "ENV_TEST_KEY_1,ENV_TEST_KEY_2")
    captured_ai_keys: list[str] = []

    def _fake_extract_folder(self, folder_id, **kwargs):
        ai_cfg = kwargs.get("ai_config")
        if ai_cfg is not None:
            captured_ai_keys.extend(ai_cfg.api_keys)
        return []

    monkeypatch.setattr(ExtractionService, "extract_folder", _fake_extract_folder)

    rc = app_mod.main(
        [
            "--data-dir",
            str(data_dir),
            "--scan-folder",
            str(docs_dir),
            "--extract-folder",
            str(docs_dir),
            "--auto-ocr-main",
            "--enable-ai",
            "--export-excel",
            str(excel_out),
        ]
    )
    assert rc == 0
    assert captured_ai_keys == ["ENV_TEST_KEY_1", "ENV_TEST_KEY_2"]
    assert excel_out.is_file()
    wb = openpyxl.load_workbook(excel_out, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    assert len(rows) == 2

    # Ensure env key was never written to persisted config.json
    cfg_path = data_dir / "config.json"
    if cfg_path.exists():
        assert "ENV_TEST_KEY_1" not in cfg_path.read_text(encoding="utf-8")


def test_v121_api_key_guide_button_dialog_and_docs(
    tmp_path: Path, qtbot
) -> None:
    guide_file = Path(__file__).resolve().parents[2] / "HUONG_DAN_THEM_API_NHANH.txt"
    assert guide_file.is_file()
    guide_txt = guide_file.read_text(encoding="utf-8")
    assert API_KEY_STUDIO_URL in guide_txt
    assert "Round-Robin" in guide_txt
    assert "ai.enabled = True" in guide_txt
    assert "api_keys = []" in guide_txt

    cfg = AppConfig.create(base_dir=tmp_path / "ui_cfg", portable=False)
    cfg.ensure_directories()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    try:
        view = SettingsView(SettingsService(db, cfg), BackupService(db, cfg))
        qtbot.addWidget(view)
        assert view.btn_api_key_guide.text() == "Hướng dẫn lấy API Key (Miễn phí)"

        dlg = ApiKeyGuideDialog(view)
        qtbot.addWidget(dlg)
        dlg.btn_copy_link.click()
        cb = QApplication.clipboard()
        assert cb is not None and cb.text() == API_KEY_STUDIO_URL
    finally:
        db.close()
