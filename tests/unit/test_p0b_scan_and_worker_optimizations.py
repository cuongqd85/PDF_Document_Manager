"""Unit & integration-style tests for P0-B scan OCR & worker concurrency optimizations."""

from __future__ import annotations

import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import OcrMode
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.ocr.header_ocr_analyzer import HeaderOcrAnalyzer
from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine
from tests.fixtures.ocr_fixtures import create_clean_document_image_bytes
from tests.fixtures.pdf_factory import create_text_pdf


def test_render_page_bgr_matches_png_and_releases_file_handle(tmp_path: Path) -> None:
    """render_page_bgr must return owned uint8 3-ch BGR matching render_page_image and unlock PDF on Windows."""
    pdf_path = create_text_pdf(
        tmp_path / "bgr_test.pdf",
        pages_text=[["ỦY BAN NHÂN DÂN TỈNH BẮC NINH", "Số: 8291/UBND-KTN"]],
    )
    eng = Pypdfium2Engine()
    bgr = eng.render_page_bgr(pdf_path, 1, dpi=200)
    png = eng.render_page_image(pdf_path, 1, dpi=200)
    decoded = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_COLOR)

    assert bgr.dtype == np.uint8
    assert bgr.ndim == 3 and bgr.shape[2] == 3
    assert decoded is not None and bgr.shape == decoded.shape
    assert float(np.mean(np.abs(bgr.astype(np.int16) - decoded.astype(np.int16)))) < 0.01

    # Confirm zero leaked PDF handles on Windows
    pdf_path.unlink()
    assert not pdf_path.exists()


@pytest.mark.real_tesseract
def test_scanned_pdf_renders_page1_only_once_across_phase2_and_header_ocr(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scanned PDF must render page 1 at most ONCE across MainDocumentOcrOrchestrator + HeaderOcrAnalyzer."""
    ocr_engine = TesseractOcrEngine(
        tesseract_cmd=tmp_config.ocr.tesseract_cmd,
        tessdata_dir=tmp_config.ocr.tessdata_dir,
    )
    if not ocr_engine.is_available("vie+eng"):
        pytest.skip("Tesseract vie+eng chưa cài đặt.")

    pdf_dir = tmp_path / "scan_once"
    pdf_dir.mkdir()
    pdf_path = pdf_dir / "scan_once.pdf"

    img = Image.new("RGB", (1654, 2339), "white")
    draw = ImageDraw.Draw(img)
    font_path = Path(r"C:\Windows\Fonts\arialbd.ttf")
    font = ImageFont.truetype(str(font_path), 28) if font_path.is_file() else ImageFont.load_default()
    draw.text((140, 120), "ỦY BAN NHÂN DÂN TỈNH BẮC NINH", fill="black", font=font)
    draw.text((140, 230), "Số: 8291/UBND-KTN", fill="black", font=font)
    draw.ellipse([75, 210, 138, 273], outline=(215, 35, 35), width=3)
    draw.text((800, 230), "Bắc Ninh, ngày 29 tháng 7 năm 2026", fill="black", font=font)
    draw.text((120, 340), "V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Cẩm Lý.", fill="black", font=font)
    draw.text((120, 440), "Kính gửi: Sở Tài chính.", fill="black", font=font)
    img.save(pdf_path, "PDF", resolution=200.0)

    ScanService(initialized_db).scan_folder_path(pdf_dir)
    doc = DocumentRepository(initialized_db).get_by_path(str(pdf_path.resolve()))
    assert doc is not None and doc.id is not None

    render_calls = {"bgr": 0, "png": 0}
    orig_bgr = Pypdfium2Engine.render_page_bgr
    orig_png = Pypdfium2Engine.render_page_image

    def counted_bgr(self_e, file_path, page_number, dpi=300):
        render_calls["bgr"] += 1
        return orig_bgr(self_e, file_path, page_number, dpi=dpi)

    def counted_png(self_e, file_path, page_number, dpi=300):
        render_calls["png"] += 1
        return orig_png(self_e, file_path, page_number, dpi=dpi)

    monkeypatch.setattr(Pypdfium2Engine, "render_page_bgr", counted_bgr)
    monkeypatch.setattr(Pypdfium2Engine, "render_page_image", counted_png)

    res, run = ExtractionService(initialized_db).extract_document_with_main_doc_ocr(
        doc.id,
        ocr_config=tmp_config.ocr,
        ocr_mode=OcrMode.AUTO,
    )

    assert run is not None
    assert (render_calls["bgr"] + render_calls["png"]) == 1
    assert res.doc_number_normalized == "8291/UBND-KTN"
    assert res.issue_date == "2026-07-29"


def test_global_tesseract_semaphore_caps_concurrent_subprocesses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Global TesseractOcrEngine semaphore must keep active OCR subprocesses <= bounded limit (<= 4)."""
    fake_exe = tmp_path / "tesseract.exe"
    fake_exe.write_bytes(b"stub")
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "vie.traineddata").write_bytes(b"vie")
    (tessdata / "eng.traineddata").write_bytes(b"eng")

    orig_limit = TesseractOcrEngine.get_max_concurrent_ocr()
    TesseractOcrEngine.set_max_concurrent_ocr(2)
    try:
        engine = TesseractOcrEngine(
            tesseract_cmd=str(fake_exe), tessdata_dir=str(tessdata)
        )
        tsv = (
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
            "5\t1\t1\t1\t1\t1\t10\t10\t40\t20\t95\tTest\n"
        ).encode("utf-8")

        state_lock = threading.Lock()
        active = {"cur": 0, "peak": 0}

        def fake_run(args, *, input_bytes=None, timeout=30):
            if "--version" in args:
                return subprocess.CompletedProcess(args, 0, b"tesseract 5.5.3\n", b"")
            if "--list-langs" in args:
                return subprocess.CompletedProcess(
                    args, 0, b"List of available languages (2):\neng\nvie\n", b""
                )
            with state_lock:
                active["cur"] += 1
                if active["cur"] > active["peak"]:
                    active["peak"] = active["cur"]
            time.sleep(0.05)
            with state_lock:
                active["cur"] -= 1
            return subprocess.CompletedProcess(args, 0, tsv, b"")

        monkeypatch.setattr(engine, "_run_subprocess", fake_run)
        img_bytes = create_clean_document_image_bytes(["Test"])

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(
                pool.map(lambda _: engine.ocr_image(img_bytes, page_number=1, language="vie"), range(10))
            )

        assert all(r.text == "Test" for r in results)
        assert 1 <= active["peak"] <= 2
        assert TesseractOcrEngine.set_max_concurrent_ocr(99) == 4
    finally:
        TesseractOcrEngine.set_max_concurrent_ocr(orig_limit)


def test_summary_prepare_passes_runs_at_most_three_complementary_profiles() -> None:
    """Summary region preprocessing/OCR passes must be capped at 3 complementary profiles (no 2x duplicate)."""
    analyzer = HeaderOcrAnalyzer(
        pdf_engine=Pypdfium2Engine(),
        ocr_engine=TesseractOcrEngine(),
        preprocessor=ImagePreprocessor(),
    )
    full_bgr = np.full((2400, 1700, 3), 255, dtype=np.uint8)
    # Place mock text blocks for V/v summary in left column
    full_bgr[750:900, 150:800] = (20, 20, 20)
    from pdf_doc_manager.domain.enums import TextSource
    from pdf_doc_manager.domain.models import BoundingBox, FieldTrace

    page1 = PageContent(page_number=1, raw_text="V/v test\nKính gửi: A", text_source=TextSource.OCR, page_width=1700, page_height=2400)
    cur_summ = FieldTrace(
        field_name="summary",
        current_value="V/v test",
        bbox=BoundingBox(150, 740, 820, 920, 1700, 2400),
    )
    crop_bbox, passes_red = analyzer._prepare_summary_passes(
        full_bgr, page1, cur_summ, full_w=1700, full_h=2400, has_red_ink=True
    )
    assert crop_bbox is not None
    assert len(passes_red) == 3
    assert [p[2] for p in passes_red] == ["summary:none", "summary:upscale_sharpen", "summary:red_stamp"]

    _, passes_bw = analyzer._prepare_summary_passes(
        full_bgr, page1, cur_summ, full_w=1700, full_h=2400, has_red_ink=False
    )
    assert len(passes_bw) == 3
    assert [p[2] for p in passes_bw] == ["summary:none", "summary:grayscale_contrast", "summary:upscale_sharpen"]
