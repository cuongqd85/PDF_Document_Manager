"""Unit tests for TesseractOcrEngine, OcrEngineFactory, and language/installation checks."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.enums import OcrStatus
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.ocr.tesseract_engine import TesseractOcrEngine
from tests.fixtures.ocr_fixtures import (
    create_blank_image_bytes,
    create_clean_document_image_bytes,
)


def test_ocr_engine_factory_valid_and_invalid() -> None:
    engine = OcrEngineFactory.create(OcrConfig(engine="tesseract"))
    assert engine.engine_name == "tesseract"

    with pytest.raises(ValueError):
        OcrEngineFactory.create(OcrConfig(engine="unsupported_ocr"))


def test_tesseract_not_installed_reports_unavailable_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)
    engine = TesseractOcrEngine(
        tesseract_cmd=str(tmp_path / "missing_tesseract.exe"),
        tessdata_dir=str(tmp_path / "missing_tessdata"),
    )
    # Bypass fallback discovery by monkeypatching _resolve_executable
    monkeypatch.setattr(engine, "_resolve_executable", lambda: None)

    status = engine.check_status()
    assert status.is_installed is False
    assert status.is_ready is False
    assert "tesseract.exe" in status.missing_requirements
    assert status.install_guidance is not None
    assert engine.is_available("vie+eng") is False

    res = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert res.status == OcrStatus.ENGINE_UNAVAILABLE
    assert res.text == ""
    assert res.error_message is not None


def test_tesseract_missing_vietnamese_traineddata_fails_readiness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_exe = tmp_path / "tesseract.exe"
    fake_exe.write_bytes(b"stub")
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "eng.traineddata").write_bytes(b"eng")  # Only eng, no vie

    engine = TesseractOcrEngine(
        tesseract_cmd=str(fake_exe),
        tessdata_dir=str(tessdata),
    )

    def fake_run(args, *, input_bytes=None, timeout=30):
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, b"tesseract v5.4.0.20240606\n", b"")
        if "--list-langs" in args:
            return subprocess.CompletedProcess(args, 0, b"List of available languages (1):\neng\n", b"")
        raise AssertionError(f"Unexpected call: {args}")

    monkeypatch.setattr(engine, "_run_subprocess", fake_run)

    status = engine.check_status()
    assert status.is_installed is True
    assert status.version == "5.4.0.20240606"
    assert status.has_eng is True
    assert status.has_vie is False
    assert status.is_ready is False
    assert "vie.traineddata" in status.missing_requirements
    assert engine.is_available("eng") is True
    assert engine.is_available("vie") is False
    assert engine.is_available("vie+eng") is False

    res = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert res.status == OcrStatus.ENGINE_UNAVAILABLE


def test_tesseract_ocr_vie_eng_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_exe = tmp_path / "tesseract.exe"
    fake_exe.write_bytes(b"stub")
    tessdata = tmp_path / "tessdata"
    tessdata.mkdir()
    (tessdata / "vie.traineddata").write_bytes(b"vie")
    (tessdata / "eng.traineddata").write_bytes(b"eng")

    engine = TesseractOcrEngine(
        tesseract_cmd=str(fake_exe),
        tessdata_dir=str(tessdata),
    )

    sample_tsv_vie = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t60\t60\t80\t24\t95\tQuyết\n"
        "5\t1\t1\t1\t1\t2\t150\t60\t70\t24\t93\tđịnh\n"
        "5\t1\t1\t1\t2\t1\t60\t100\t75\t24\t92\tKính\n"
        "5\t1\t1\t1\t2\t2\t145\t100\t65\t24\t91\tgửi:\n"
        "5\t1\t1\t1\t2\t3\t220\t100\t45\t24\t90\tBộ\n"
        "5\t1\t1\t1\t2\t4\t275\t100\t55\t24\t94\tXây\n"
        "5\t1\t1\t1\t2\t5\t340\t100\t65\t24\t93\tdựng\n"
    )
    sample_tsv_eng = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t50\t50\t90\t22\t96\tProject\n"
        "5\t1\t1\t1\t1\t2\t150\t50\t95\t22\t94\tCharter\n"
    )
    empty_tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"

    mode_flag = {"behaviour": "ok"}

    def fake_run(args, *, input_bytes=None, timeout=30):
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, b"tesseract 5.3.3\n", b"")
        if "--list-langs" in args:
            return subprocess.CompletedProcess(args, 0, b"List of available languages (2):\neng\nvie\n", b"")
        if mode_flag["behaviour"] == "timeout":
            raise subprocess.TimeoutExpired(cmd=args, timeout=timeout)
        if mode_flag["behaviour"] == "error_exit":
            return subprocess.CompletedProcess(args, 1, b"", b"Error opening data file")
        if mode_flag["behaviour"] == "empty":
            return subprocess.CompletedProcess(args, 0, empty_tsv.encode("utf-8"), b"")

        lang_idx = args.index("-l") + 1
        lang_val = args[lang_idx]
        if lang_val == "eng":
            return subprocess.CompletedProcess(args, 0, sample_tsv_eng.encode("utf-8"), b"")
        return subprocess.CompletedProcess(args, 0, sample_tsv_vie.encode("utf-8"), b"")

    monkeypatch.setattr(engine, "_run_subprocess", fake_run)

    # 1. Valid Vietnamese + English + mixed
    assert engine.is_available("vie+eng") is True
    res_vie = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie")
    assert res_vie.status == OcrStatus.SUCCESS
    assert res_vie.engine_version == "5.3.3"
    assert "Quyết định" in res_vie.text
    assert "Kính gửi: Bộ Xây dựng" in res_vie.text
    assert res_vie.mean_confidence > 0.90
    assert len(res_vie.blocks) == 7
    assert res_vie.blocks[0].bbox is not None

    res_eng = engine.ocr_image(create_clean_document_image_bytes(["Project Charter"]), page_number=1, language="eng")
    assert res_eng.status == OcrStatus.SUCCESS
    assert res_eng.text == "Project Charter"

    res_mix = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie+eng")
    assert res_mix.status == OcrStatus.SUCCESS
    assert res_mix.language == "vie+eng"

    # 2. Empty image bytes & blank OCR result
    res_empty_bytes = engine.ocr_image(b"", page_number=1, language="vie")
    assert res_empty_bytes.status == OcrStatus.FAILED

    mode_flag["behaviour"] = "empty"
    res_blank = engine.ocr_image(create_blank_image_bytes(), page_number=1, language="vie")
    assert res_blank.status == OcrStatus.SUCCESS
    assert res_blank.text == ""

    # 3. Timeout & non-zero exit handling
    mode_flag["behaviour"] = "timeout"
    res_timeout = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie")
    assert res_timeout.status == OcrStatus.FAILED
    assert "timeout" in (res_timeout.error_message or "").lower()

    mode_flag["behaviour"] = "error_exit"
    res_err = engine.ocr_image(create_clean_document_image_bytes(), page_number=1, language="vie")
    assert res_err.status == OcrStatus.FAILED
    assert "mã lỗi 1" in (res_err.error_message or "")
