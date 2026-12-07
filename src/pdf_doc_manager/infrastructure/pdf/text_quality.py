"""Heuristic quality analyzer for native text extracted from PDF documents."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from pdf_doc_manager.domain.enums import TextQualityStatus
from pdf_doc_manager.domain.models import PageContent, TextQualityReport

# Common Vietnamese Unicode characters (Latin + Latin Extended-A/B + Latin Extended Additional)
_VIETNAMESE_EXTRA_CHARS = frozenset(
    "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
    "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
)

# Typical TCVN3 / VNI mojibake fragments (must never overlap valid UTF-8 Vietnamese letters)
_MOJIBAKE_HINT_CHARS = (
    frozenset("¸µ¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑªÒÕÓÔÖ«×ÝØÜÞßãáâä¬äëîïñöøûüþ")
    - _VIETNAMESE_EXTRA_CHARS
)

# In-word broken font diacritic marks such as "B~c", "C~ng", "ph~", "d^n", "h|a"
_CORRUPT_INWORD_MARK_RE = re.compile(
    r"(?:[A-Za-zÀ-ỹ][~`^|]+[A-Za-zÀ-ỹ]|[A-Za-zÀ-ỹ]{2,}[~`|](?=\s|$|[.,;:!?]))"
)

# Broken CMap tokens containing glued I/ or trailing slash inside a word (e.g. "BANQUANLYDI/", "DUONGSAT/")
_CORRUPT_TRAILING_SLASH_RE = re.compile(r"\b[A-Za-z]{4,}/(?=\s|$|[.,;:!?A-Za-z])")

# Fused uppercase Vietnamese admin phrases missing spaces (e.g. "BANQUANLYDUAN", "CONGHOAXAHOI")
_FUSED_VN_UPPER_RE = re.compile(
    r"\b[A-Z]{10,}(?:BANQUANLY|CONGHOA|UYBAN|QUYETDINH|GIAOTHONG|XAYDUNG|THONGBAO|CONGVAN|DUONGSAT|CHUNGHIA|NHANDAN|VIETNAM)[A-Z/]*\b"
    r"|\b(?:BANQUANLY|CONGHOA|UYBAN|QUYETDINH|GIAOTHONG|XAYDUNG|THONGBAO|CONGVAN|DUONGSAT|CHUNGHIA|NHANDAN|VIETNAM)[A-Z]{2,}[A-Z/]*\b"
)

# VNI tone-digit-in-word signatures (e.g. "Co6ng", "va8n", "d9i5nh", "tha1ng", "na8m")
_VNI_WORD_RE = re.compile(
    r"\b(?:[A-Za-z]*[aeiouyAEIOUY][1-9][A-Za-z]{1,6}|[dD]9[aeiouyAEIOUY][A-Za-z]{1,6})\b"
)

# Mangled Vietnamese uppercase admin agency / locality phrases due to broken PDF font CMaps
_CORRUPT_ADMIN_PHRASE_RE = re.compile(
    r"(?:\bBAN\s+QUAN\s+(?:IS|L[0-9]|1[SY]|LY\s+DV)\b|\bDV\s+AN\b|\bQUAN\s+IS\b|\bCHU\s+T1CH\b)",
    re.IGNORECASE,
)

_URL_SCHEME_RE = re.compile(r"(?:https?|ftp|file)://", re.IGNORECASE)

# Digital signature overlay metadata lines (VGCA, VNPT-CA, Viettel-CA, BKAV-CA, Adobe)
# commonly stamped onto image-only scanned Vietnamese administrative PDFs.
_SIG_OVERLAY_LINE_RE = re.compile(
    r"^\s*(?:"
    r"ng[uư][oờơ]i\s+k[yý]\s*[:\-]|"
    r"k[yý]\s+b[oởơ]i\s*[:\-]|"
    r"th[oờơ]i\s+gian\s+k[yý]\s*[:\-]|"
    r"ng[aà]y\s+k[yý]\s*[:\-]|"
    r"c[oơ]\s+quan\s*[:\-]|"
    r"t[oổ]\s+ch[uứ]c\s*[:\-]|"
    r"[dđ][oơ]n\s+v[iị]\s*[:\-]|"
    r"ch[uứ]c\s+v[uụ]\s*[:\-]|"
    r"email\s*[:\-]|"
    r"vgca\b|"
    r"ban\s+c[oơ]\s+y[eế]u\b|"
    r"ch[uứ]ng\s+th[uư]\s+s[oố]\b|"
    r"digitally\s+signed\s+by\b|"
    r"signature\s+(?:not\s+)?valid\b|"
    r"(?:reason|location|date)\s*[:\-]"
    r")",
    re.IGNORECASE,
)


def strip_digital_signature_overlay(text: str) -> tuple[str, int]:
    """Strip digital-signature certificate stamp lines; return `(remaining_text, removed_count)`."""
    if not text:
        return "", 0
    kept: list[str] = []
    removed = 0
    for raw_ln in text.splitlines():
        s = raw_ln.strip()
        if not s:
            continue
        if _SIG_OVERLAY_LINE_RE.match(s):
            removed += 1
            continue
        kept.append(s)
    return "\n".join(kept), removed

_VN_HINT_TERMS: tuple[str, ...] = (
    "CONG HOA",
    "UY BAN",
    "QUYET DINH",
    "CONG VAN",
    "THONG BAO",
    "TO TRINH",
    "BAO CAO",
    "KINH GUI",
    "BAN QUAN LY",
    "BAN QUAN",
    "DUONG SAT",
    "BO XAY DUNG",
    "BO GIAO THONG",
    "TINH BAC",
    "XA CAM LY",
    "HUYEN LUC NAM",
    "MAT BANG",
    "GPMB",
    "VE VIEC",
    "CAN CU",
    "NOI NHAN",
    "DU AN",
    "NGAY",
    "THANG",
    "NAM",
    "TINH",
    "HUYEN",
    "PHUONG",
    "BANQUANLY",
    "CONGHOA",
    "UYBAN",
)


@dataclass(slots=True)
class TextQualityConfig:
    """Tunable heuristic thresholds for evaluating extracted PDF text quality."""

    min_good_chars_per_page: int = 80
    min_good_words_total: int = 12
    min_low_text_chars: int = 10
    max_abnormal_ratio_good: float = 0.08
    max_abnormal_ratio_warning: float = 0.20
    min_alnum_ratio: float = 0.35
    encoding_error_replacement_threshold: int = 3
    encoding_error_mojibake_ratio: float = 0.12
    encoding_error_mojibake_min_ratio: float = 0.03
    encoding_error_mojibake_min_count: int = 3
    min_words_for_partial_vn_accent_check: int = 25
    min_words_for_unaccented_vn_check: int = 120
    min_vn_accent_word_ratio: float = 0.12


def _is_standard_text_char(ch: str) -> bool:
    """Return True if char is expected in clean Vietnamese/English administrative documents."""
    if ch.isspace():
        return True
    if ch.isascii() and (ch.isalnum() or ch in ".,;:!?()[]{}/\\-_+*=&%$#@'\"~`<>|^"):
        return True
    if ch in _VIETNAMESE_EXTRA_CHARS:
        return True
    if ch in {"–", "—", "…", "•", "“", "”", "‘", "’", "°", "§", "₫", "€", "£"}:
        return True
    cat = unicodedata.category(ch)
    # Combining marks used in NFD Vietnamese text
    if cat in {"Mn", "Mc"}:
        return True
    # General Unicode letters/numbers (e.g. accented Latin variants) outside PUA
    if cat.startswith(("L", "N")) and ord(ch) < 0xE000:
        return True
    return False


class TextQualityChecker:
    """Evaluates native PDF text quality using tunable heuristics (no OCR execution)."""

    def __init__(self, config: TextQualityConfig | None = None) -> None:
        self.config = config or TextQualityConfig()

    def evaluate_pages(
        self,
        pages: list[PageContent],
        page_count: int | None = None,
    ) -> TextQualityReport:
        """Evaluate combined text extracted from PDF pages and recommend OCR if needed."""
        total_pages = max(page_count or len(pages), 1)
        combined = "\n".join(p.raw_text for p in pages if p.raw_text)
        return self.evaluate_text(combined, page_count=total_pages)

    def evaluate_text(self, text: str, page_count: int = 1) -> TextQualityReport:
        """Evaluate raw extracted text string using multi-factor heuristics."""
        normalized = unicodedata.normalize("NFC", text or "")
        total_chars = len(normalized)
        non_ws_chars = [c for c in normalized if not c.isspace()]
        non_ws_count = len(non_ws_chars)
        words = [w for w in normalized.split() if any(ch.isalnum() for ch in w)]
        word_count = len(words)

        if non_ws_count == 0:
            return TextQualityReport(
                status=TextQualityStatus.EMPTY,
                char_count=total_chars,
                non_whitespace_char_count=0,
                word_count=0,
                abnormal_char_count=0,
                abnormal_char_ratio=0.0,
                replacement_char_count=0,
                alphanumeric_ratio=0.0,
                needs_ocr=True,
                score=0.0,
                reasons=["Không trích xuất được ký tự văn bản nào (PDF rỗng hoặc chỉ có ảnh)."],
            )

        replacement_count = normalized.count("\ufffd")
        control_count = sum(
            1
            for c in normalized
            if unicodedata.category(c) == "Cc" and c not in ("\n", "\r", "\t")
        )
        pua_count = sum(1 for c in non_ws_chars if 0xE000 <= ord(c) <= 0xF8FF)
        mojibake_count = sum(1 for c in non_ws_chars if c in _MOJIBAKE_HINT_CHARS)
        abnormal_count = sum(
            1
            for c in non_ws_chars
            if (not _is_standard_text_char(c))
            or (0xE000 <= ord(c) <= 0xF8FF)
        ) + control_count

        alnum_count = sum(1 for c in non_ws_chars if c.isalnum())
        abnormal_ratio = abnormal_count / non_ws_count
        mojibake_ratio = mojibake_count / non_ws_count
        alnum_ratio = alnum_count / non_ws_count

        # Legacy Vietnamese font / broken CMap heuristics (TCVN3, VNI, fused tokens, broken accents)
        clean_for_corrupt = _URL_SCHEME_RE.sub(" ", normalized)
        corrupt_inword_hits = len(_CORRUPT_INWORD_MARK_RE.findall(clean_for_corrupt))
        corrupt_slash_hits = len(_CORRUPT_TRAILING_SLASH_RE.findall(clean_for_corrupt))
        fused_upper_hits = len(_FUSED_VN_UPPER_RE.findall(clean_for_corrupt))
        corrupt_phrase_hits = len(_CORRUPT_ADMIN_PHRASE_RE.findall(clean_for_corrupt))
        corrupt_font_hits = (
            corrupt_inword_hits + corrupt_slash_hits + fused_upper_hits + corrupt_phrase_hits
        )
        vni_hits = len(_VNI_WORD_RE.findall(clean_for_corrupt))

        vn_accent_words = sum(
            1 for w in words if any(ch in _VIETNAMESE_EXTRA_CHARS for ch in w)
        )
        vn_accent_word_ratio = vn_accent_words / max(word_count, 1)
        upper_no_marks = (
            "".join(
                ch
                for ch in unicodedata.normalize(
                    "NFD", normalized.replace("đ", "d").replace("Đ", "D")
                )
                if unicodedata.category(ch) != "Mn"
            )
            .upper()
        )
        vn_hint_hits = sum(1 for term in _VN_HINT_TERMS if term in upper_no_marks)

        corrupt_font_detected = bool(
            corrupt_font_hits >= 2
            or corrupt_phrase_hits >= 1
            or vni_hits >= 2
            or ((corrupt_font_hits >= 1 or vni_hits >= 1) and vn_accent_word_ratio < 0.25)
            or (
                mojibake_count >= self.config.encoding_error_mojibake_min_count
                and mojibake_ratio >= self.config.encoding_error_mojibake_min_ratio
            )
            or (
                word_count >= self.config.min_words_for_partial_vn_accent_check
                and vn_accent_words > 0
                and vn_hint_hits >= 2
                and vn_accent_word_ratio < self.config.min_vn_accent_word_ratio
            )
            or (
                word_count >= self.config.min_words_for_unaccented_vn_check
                and vn_hint_hits >= 4
                and vn_accent_word_ratio < self.config.min_vn_accent_word_ratio
            )
        )

        reasons: list[str] = []
        status = TextQualityStatus.GOOD
        needs_ocr = False

        # 1. Encoding / font CMap corruption detection
        if (
            replacement_count >= self.config.encoding_error_replacement_threshold
            or (replacement_count / non_ws_count) >= 0.05
            or mojibake_ratio >= self.config.encoding_error_mojibake_ratio
            or corrupt_font_detected
        ):
            status = TextQualityStatus.ENCODING_ERROR
            needs_ocr = True
            if corrupt_font_detected:
                reasons.append(
                    "Phát hiện text layer lỗi font/hỏng bảng mã TCVN3/VNI hoặc thiếu dấu UTF-8; chuyển sang OCR."
                )
            else:
                reasons.append(
                    "Phát hiện dấu hiệu lỗi bảng mã hoặc hỏng font ToUnicode CMap."
                )
        # 2. High abnormal / symbol / garbage character ratio
        elif (
            abnormal_ratio > self.config.max_abnormal_ratio_warning
            or alnum_ratio < self.config.min_alnum_ratio
        ):
            status = TextQualityStatus.ABNORMAL_CHARACTERS
            needs_ocr = True
            reasons.append(
                f"Tỷ lệ ký tự bất thường cao ({abnormal_ratio:.1%}) hoặc tỷ lệ chữ/số thấp ({alnum_ratio:.1%})."
            )
        # 3. Nearly empty / image-only PDF
        elif (
            non_ws_count < self.config.min_low_text_chars
            and word_count < 3
        ):
            status = TextQualityStatus.IMAGE_ONLY_SUSPECTED
            needs_ocr = True
            reasons.append(
                "Văn bản có quá ít ký tự trên toàn tài liệu, nghi ngờ PDF scan hoặc chỉ chứa ảnh."
            )
        # 3b. Digital-signature overlay text ONLY on top of a scanned image PDF (e.g. VGCA stamp)
        elif (
            (sig_info := strip_digital_signature_overlay(normalized))[1] >= 2
            and (
                sum(1 for c in sig_info[0] if not c.isspace()) < 80
                or len([w for w in sig_info[0].split() if any(ch.isalnum() for ch in w)]) < 12
            )
        ):
            status = TextQualityStatus.LOW_TEXT
            needs_ocr = True
            reasons.append(
                f"Chỉ chứa lớp text chữ ký số (VGCA/CA, {sig_info[1]} dòng) trên nền ảnh scan; cần OCR/Vision AI."
            )

        # 4. Sparse text relative to page count or low word density
        elif (
            (non_ws_count / max(page_count, 1)) < self.config.min_good_chars_per_page
            or word_count < self.config.min_good_words_total
        ):
            status = TextQualityStatus.LOW_TEXT
            # Low text might be a very short valid memo or a scanned doc with only a header/stamp text
            needs_ocr = (
                word_count < self.config.min_good_words_total
                or abnormal_ratio > self.config.max_abnormal_ratio_good
            )
            reasons.append(
                f"Mật độ text thấp ({non_ws_count} ký tự / {page_count} trang, {word_count} từ)."
            )
        elif abnormal_ratio > self.config.max_abnormal_ratio_good:
            status = TextQualityStatus.ABNORMAL_CHARACTERS
            needs_ocr = True
            reasons.append(
                f"Có nhiều ký tự lạ ({abnormal_ratio:.1%}), khuyến nghị kiểm tra bằng OCR."
            )
        else:
            reasons.append("Chất lượng text trích xuất đạt chuẩn.")

        # Heuristic quality score in [0.0, 1.0]
        density_factor = min(
            1.0,
            (non_ws_count / max(page_count, 1)) / max(self.config.min_good_chars_per_page, 1),
        )
        clean_factor = max(0.0, 1.0 - abnormal_ratio * 2.5 - mojibake_ratio * 2.0)
        score = round(max(0.0, min(1.0, 0.4 * density_factor + 0.6 * clean_factor)), 4)

        return TextQualityReport(
            status=status,
            char_count=total_chars,
            non_whitespace_char_count=non_ws_count,
            word_count=word_count,
            abnormal_char_count=abnormal_count,
            abnormal_char_ratio=round(abnormal_ratio, 4),
            replacement_char_count=replacement_count,
            alphanumeric_ratio=round(alnum_ratio, 4),
            needs_ocr=needs_ocr,
            score=score,
            reasons=reasons,
        )
