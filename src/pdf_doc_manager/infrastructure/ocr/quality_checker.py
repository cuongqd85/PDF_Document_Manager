"""Multi-criteria quality evaluator for OCR text output."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from pdf_doc_manager.domain.enums import OcrQualityStatus
from pdf_doc_manager.domain.models import OcrQualityReport
from pdf_doc_manager.infrastructure.pdf.text_quality import (
    _MOJIBAKE_HINT_CHARS,
    _VIETNAMESE_EXTRA_CHARS,
    _is_standard_text_char,
)


@dataclass(slots=True)
class OcrQualityConfig:
    """Configurable thresholds for evaluating OCR output quality."""

    min_acceptable_chars: int = 12
    min_good_chars: int = 45
    min_good_words: int = 8
    min_good_confidence: float = 0.78
    min_acceptable_confidence: float = 0.55
    min_alnum_ratio: float = 0.40
    max_abnormal_ratio_good: float = 0.08
    max_abnormal_ratio_acceptable: float = 0.16
    max_single_char_word_ratio: float = 0.45
    max_mojibake_ratio: float = 0.08


class OcrQualityChecker:
    """Evaluates OCR output quality using confidence, Vietnamese/Latin ratio, and noise checks."""

    def __init__(self, config: OcrQualityConfig | None = None) -> None:
        self.config = config or OcrQualityConfig()

    def evaluate(
        self,
        text: str,
        *,
        mean_confidence: float = 0.0,
        language: str = "vie+eng",
    ) -> OcrQualityReport:
        normalized = unicodedata.normalize("NFC", text or "")
        char_count = len(normalized)
        non_ws_chars = [c for c in normalized if not c.isspace()]
        non_ws_count = len(non_ws_chars)
        raw_words = [w for w in normalized.split() if w]
        words = [w for w in raw_words if any(ch.isalnum() for ch in w)]
        word_count = len(words)

        if non_ws_count == 0:
            return OcrQualityReport(
                status=OcrQualityStatus.FAILED,
                char_count=char_count,
                non_whitespace_char_count=0,
                word_count=0,
                vietnamese_char_ratio=0.0,
                alphanumeric_ratio=0.0,
                abnormal_char_ratio=0.0,
                invalid_char_ratio=0.0,
                mean_confidence=round(mean_confidence, 4),
                score=0.0,
                needs_retry=True,
                reasons=["OCR không nhận diện được ký tự nào."],
            )

        vi_count = sum(1 for c in non_ws_chars if c in _VIETNAMESE_EXTRA_CHARS)
        alnum_count = sum(1 for c in non_ws_chars if c.isalnum())
        replacement_count = normalized.count("\ufffd")
        control_count = sum(
            1
            for c in normalized
            if unicodedata.category(c) == "Cc" and c not in ("\n", "\r", "\t")
        )
        abnormal_count = sum(
            1
            for c in non_ws_chars
            if (not _is_standard_text_char(c)) or (0xE000 <= ord(c) <= 0xF8FF)
        ) + control_count
        mojibake_count = sum(1 for c in non_ws_chars if c in _MOJIBAKE_HINT_CHARS)

        vi_ratio = vi_count / non_ws_count
        alnum_ratio = alnum_count / non_ws_count
        abnormal_ratio = abnormal_count / non_ws_count
        invalid_ratio = (replacement_count + control_count) / non_ws_count
        mojibake_ratio = mojibake_count / non_ws_count

        single_char_words = sum(1 for w in raw_words if len(w) == 1 and not w.isdigit())
        single_char_word_ratio = single_char_words / max(len(raw_words), 1)

        reasons: list[str] = []
        status = OcrQualityStatus.GOOD
        needs_retry = False

        if (
            replacement_count >= 3
            or invalid_ratio >= 0.05
            or mojibake_ratio >= self.config.max_mojibake_ratio
        ):
            status = OcrQualityStatus.LOW_QUALITY
            needs_retry = True
            reasons.append("Văn bản OCR có dấu hiệu lỗi bảng mã hoặc ký tự không hợp lệ.")
        elif non_ws_count < self.config.min_acceptable_chars or word_count < 3:
            status = OcrQualityStatus.LOW_QUALITY
            needs_retry = True
            reasons.append(f"Kết quả OCR quá ít nội dung ({non_ws_count} ký tự, {word_count} từ).")
        elif (
            abnormal_ratio > self.config.max_abnormal_ratio_acceptable
            or alnum_ratio < self.config.min_alnum_ratio
            or (
                len(raw_words) >= 6
                and single_char_word_ratio > self.config.max_single_char_word_ratio
            )
        ):
            status = OcrQualityStatus.LOW_QUALITY
            needs_retry = True
            reasons.append(
                f"Tỷ lệ ký tự bất thường/nhận dạng rời rạc cao (abnormal={abnormal_ratio:.1%}, alnum={alnum_ratio:.1%})."
            )
        elif mean_confidence < self.config.min_acceptable_confidence:
            status = OcrQualityStatus.REVIEW_REQUIRED
            needs_retry = True
            reasons.append(f"Độ tin cậy OCR thấp ({mean_confidence:.2f}).")
        elif (
            non_ws_count < self.config.min_good_chars
            or word_count < self.config.min_good_words
            or mean_confidence < self.config.min_good_confidence
            or abnormal_ratio > self.config.max_abnormal_ratio_good
        ):
            status = OcrQualityStatus.ACCEPTABLE
            needs_retry = False
            reasons.append("Chất lượng OCR ở mức chấp nhận được, khuyến nghị đối chiếu nếu cần.")
        else:
            reasons.append("Chất lượng OCR đạt chuẩn tốt.")

        if "vie" in language and non_ws_count >= 50 and vi_count == 0 and alnum_ratio > 0.7:
            reasons.append("Chưa thấy dấu tiếng Việt trong văn bản OCR (có thể là trang tiếng Anh hoặc mất dấu).")

        clean_score = max(0.0, 1.0 - abnormal_ratio * 2.5 - mojibake_ratio * 2.0)
        length_score = min(1.0, non_ws_count / max(self.config.min_good_chars, 1))
        conf_score = max(0.0, min(1.0, mean_confidence))
        score = round(0.45 * conf_score + 0.35 * clean_score + 0.20 * length_score, 4)

        return OcrQualityReport(
            status=status,
            char_count=char_count,
            non_whitespace_char_count=non_ws_count,
            word_count=word_count,
            vietnamese_char_ratio=round(vi_ratio, 4),
            alphanumeric_ratio=round(alnum_ratio, 4),
            abnormal_char_ratio=round(abnormal_ratio, 4),
            invalid_char_ratio=round(invalid_ratio, 4),
            mean_confidence=round(mean_confidence, 4),
            score=score,
            needs_retry=needs_retry,
            reasons=reasons,
        )
