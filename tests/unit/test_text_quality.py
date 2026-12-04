"""Unit tests for TextQualityChecker heuristics."""

from __future__ import annotations

from pdf_doc_manager.domain.enums import TextQualityStatus
from pdf_doc_manager.infrastructure.pdf.text_quality import (
    TextQualityChecker,
    TextQualityConfig,
)


def test_good_vietnamese_administrative_text() -> None:
    sample = (
        "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI\n"
        "Số: 125/QĐ-UBND\n"
        "QUYẾT ĐỊNH\n"
        "Về việc phê duyệt dự án đầu tư xây dựng tuyến đường sắt đô thị.\n"
        "Kính gửi: Bộ Xây dựng; Ban Quản lý dự án Đường sắt.\n"
        "Căn cứ Luật Xây dựng ngày 18 tháng 6 năm 2014 và các quy định hiện hành, "
        "Chủ tịch Ủy ban nhân dân thành phố quyết định phê duyệt dự án."
    )
    checker = TextQualityChecker()
    report = checker.evaluate_text(sample, page_count=1)

    assert report.status == TextQualityStatus.GOOD
    assert report.needs_ocr is False
    assert report.word_count >= 25
    assert report.abnormal_char_ratio < 0.05
    assert report.score > 0.75


def test_empty_text_recommends_ocr() -> None:
    checker = TextQualityChecker()
    report = checker.evaluate_text("   \n\t  ", page_count=2)

    assert report.status == TextQualityStatus.EMPTY
    assert report.needs_ocr is True
    assert report.char_count > 0
    assert report.non_whitespace_char_count == 0


def test_very_sparse_text_suspected_image_only() -> None:
    checker = TextQualityChecker()
    report = checker.evaluate_text("1 / 2", page_count=3)

    assert report.status == TextQualityStatus.IMAGE_ONLY_SUSPECTED
    assert report.needs_ocr is True


def test_low_text_density_on_multipage_doc() -> None:
    checker = TextQualityChecker()
    report = checker.evaluate_text("Trang bìa hồ sơ số 01.", page_count=5)

    assert report.status == TextQualityStatus.LOW_TEXT
    assert report.needs_ocr is True


def test_encoding_error_mojibake_and_replacement_chars() -> None:
    checker = TextQualityChecker()

    replacement_text = "Quy\ufffd\ufffd\ufffd\ufffd đ\ufffdnh s\ufffd 125/QĐ-UBND"
    rep_report = checker.evaluate_text(replacement_text, page_count=1)
    assert rep_report.status == TextQualityStatus.ENCODING_ERROR
    assert rep_report.needs_ocr is True
    assert rep_report.replacement_char_count >= 3

    tcvn3_mojibake = "Céng hßa x· héi chñ nghÜa ViÖt Nam ¸µ¶·¹ ¨»¾¼½Æ ©ÇÊÈÉË"
    moj_report = checker.evaluate_text(tcvn3_mojibake, page_count=1)
    assert moj_report.status == TextQualityStatus.ENCODING_ERROR
    assert moj_report.needs_ocr is True


def test_abnormal_symbol_characters_flagged() -> None:
    checker = TextQualityChecker()
    garbage = "@@@ ### $$$ ^^^ &&& *** ~~~ \uE001\uE002\uE003\uE004\uE005 abc"
    report = checker.evaluate_text(garbage, page_count=1)

    assert report.status == TextQualityStatus.ABNORMAL_CHARACTERS
    assert report.needs_ocr is True
    assert report.alphanumeric_ratio < 0.35

    pua_heavy = "Van ban \uE001\uE002\uE003\uE004\uE005\uE006\uE007\uE008 test"
    pua_report = checker.evaluate_text(pua_heavy, page_count=1)
    assert pua_report.status == TextQualityStatus.ABNORMAL_CHARACTERS
    assert pua_report.needs_ocr is True
    assert pua_report.abnormal_char_ratio > 0.20


def test_custom_thresholds_adjustable() -> None:
    custom = TextQualityChecker(
        TextQualityConfig(min_good_chars_per_page=10, min_good_words_total=3)
    )
    report = custom.evaluate_text("Công văn số 10/CV.", page_count=1)
    assert report.status == TextQualityStatus.GOOD
    assert report.needs_ocr is False
