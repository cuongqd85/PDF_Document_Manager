"""Unit tests for OcrQualityChecker across Vietnamese, English, noisy, and empty outputs."""

from __future__ import annotations

from pdf_doc_manager.domain.enums import OcrQualityStatus
from pdf_doc_manager.infrastructure.ocr.quality_checker import (
    OcrQualityChecker,
    OcrQualityConfig,
)


def test_good_vietnamese_ocr_output() -> None:
    checker = OcrQualityChecker()
    text = (
        "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
        "Số: 125/QĐ-UBND\n"
        "QUYẾT ĐỊNH phê duyệt dự án đầu tư xây dựng công trình giao thông.\n"
        "Kính gửi: Bộ Xây dựng; Ban Quản lý dự án Đường sắt."
    )
    report = checker.evaluate(text, mean_confidence=0.92, language="vie+eng")
    assert report.status == OcrQualityStatus.GOOD
    assert report.needs_retry is False
    assert report.vietnamese_char_ratio > 0.05
    assert report.score > 0.80


def test_good_english_ocr_output() -> None:
    checker = OcrQualityChecker()
    text = (
        "MINISTRY OF CONSTRUCTION - PROJECT MANAGEMENT UNIT\n"
        "Decision No. 125/QD-BXD dated May 15, 2026 on approval of technical design."
    )
    report = checker.evaluate(text, mean_confidence=0.89, language="eng")
    assert report.status == OcrQualityStatus.GOOD
    assert report.needs_retry is False


def test_empty_and_too_short_ocr_output() -> None:
    checker = OcrQualityChecker()

    empty_rep = checker.evaluate("   \n ", mean_confidence=0.0)
    assert empty_rep.status == OcrQualityStatus.FAILED
    assert empty_rep.needs_retry is True

    short_rep = checker.evaluate("12/QĐ", mean_confidence=0.85)
    assert short_rep.status == OcrQualityStatus.LOW_QUALITY
    assert short_rep.needs_retry is True


def test_abnormal_encoding_and_low_confidence_outputs() -> None:
    checker = OcrQualityChecker()

    bad_enc = checker.evaluate("Quy\ufffd\ufffd\ufffd đ\ufffdnh s\ufffd 125/QĐ", mean_confidence=0.70)
    assert bad_enc.status == OcrQualityStatus.LOW_QUALITY
    assert bad_enc.needs_retry is True

    garbage = checker.evaluate("@@@ ### \uE001\uE002\uE003\uE004\uE005\uE006 x", mean_confidence=0.60)
    assert garbage.status == OcrQualityStatus.LOW_QUALITY
    assert garbage.needs_retry is True

    low_conf = checker.evaluate(
        "Quyết định phê duyệt dự án đầu tư xây dựng công trình hạ tầng kỹ thuật khu vực.",
        mean_confidence=0.42,
    )
    assert low_conf.status == OcrQualityStatus.REVIEW_REQUIRED
    assert low_conf.needs_retry is True


def test_configurable_thresholds() -> None:
    strict = OcrQualityChecker(OcrQualityConfig(min_good_confidence=0.95))
    rep = strict.evaluate(
        "Quyết định phê duyệt dự án đầu tư xây dựng tuyến đường sắt đô thị số 1.",
        mean_confidence=0.88,
    )
    assert rep.status == OcrQualityStatus.ACCEPTABLE
    assert rep.needs_retry is False
