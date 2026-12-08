"""Subject / summary (Trích yếu nội dung) extractor for Vietnamese administrative docs."""

from __future__ import annotations

import re
from typing import Any

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import BoundingBox, FieldTrace, PageTextBlock
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    DocumentLayout,
    LineSpan,
    merge_bboxes,
    split_visual_line_columns,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    load_dictionary,
    normalize_inline_whitespace,
    to_matching_lower,
    to_matching_upper,
)

_VV_PREFIX_RE = re.compile(
    r"^(?:V/v|V[iIl1\|]v|V[ềe]\s+vi[ệe]c)\s*[:\.\-]?\s*(.+)$",
    re.IGNORECASE,
)
_EN_SUBJECT_RE = re.compile(r"^(?:Subject|Subj\.?|Re)\s*[:\.\-]\s*(.+)$", re.IGNORECASE)
_STOP_SUMMARY_RE = re.compile(
    r"^(?:K[ií]nh\s+g[uửư]i|C[ăa]n\s+c[ứu]|Th[ựư]c\s+hi[ệe]n|Theo\s+đ[ềe]\s+ngh[ịi]|"
    r"X[ée]t\s+|Đi[ềe]u\s+1\b|1\.\s|N[oơ]i\s+nh[aậ]n|K[ýy]\s+b[ởo]i|Th[ờo]i\s+gian\s+k[ýy]|"
    r"KT\.\s|TM\.\s|TL\.\s|TUQ\.\s|Q\.\s|"
    r"(?:PH[ÓO]\s+)?CH[ỦU]\s+T[ỊI]CH\b|(?:PH[ÓO]\s+)?T[ỔO]NG\s+GI[ÁA]M\s+Đ[ỐO]C\b|"
    r"(?:PH[ÓO]\s+)?GI[ÁA]M\s+Đ[ỐO]C\b|(?:PH[ÓO]\s+)?TR[ƯU][ỞO]NG\s+(?:BAN|PH[ÒO]NG)\b|"
    r"(?:PH[ÓO]\s+)?C[ỤU]C\s+TR[ƯU][ỞO]NG\b|B[ỘO]\s+TR[ƯU][ỞO]NG\b|TH[ỨU]\s+TR[ƯU][ỞO]NG\b|"
    r"(?:PH[ÓO]\s+)?CH[ÁA]NH\s+V[ĂA]N\s+PH[ÒO]NG\b|"
    r"C[ỘO]NG\s+H[ÒO]A\s+X[ÃA]|Đ[ỘO]C\s+L[ẬA]P\s*[-–]|"
    r"PH[ỤU]\s+L[ỤU]C(?:\s+(?:[IVX]+|\d+))?\s*$|"
    r"Dear\b|To\s*:|From\s*:|Cc\s*:|Attn\.?\s*:|Attention\s*:|Date\s*:|"
    r"Our\s+Ref|Your\s+Ref|Ref\.?\s*:|With\s+reference\s+to\b|We\s+refer\s+to\b|"
    r"Please\s+find\b|Pursuant\s+to\b|Sincerely\b|Yours\s+(?:faithfully|sincerely)\b)",
    re.IGNORECASE,
)
_KNOWN_PLACE_PREFIX = (
    r"(?:Hà\s+Nội|TP\.?\s*Hồ\s+Chí\s+Minh|TP\.?\s*HCM|Hồ\s+Chí\s+Minh|Đà\s+Nẵng|"
    r"Hải\s+Phòng|Cần\s+Thơ|Huế|Bắc\s+Ninh|Bắc\s+Giang|Lạng\s+Sơn|Vĩnh\s+Phúc|"
    r"Hưng\s+Yên|Hải\s+Dương|Quảng\s+Ninh|Thái\s+Nguyên|Phú\s+Thọ|Hà\s+Nam|"
    r"Nam\s+Định|Ninh\s+Bình|Thanh\s+Hóa|Nghệ\s+An|Hà\s+Tĩnh|Quảng\s+Bình|"
    r"Quảng\s+Trị|Quảng\s+Nam|Quảng\s+Ngãi|Bình\s+Định|Phú\s+Yên|Khánh\s+Hòa|"
    r"Đồng\s+Nai|Bình\s+Dương|Lào\s+Cai|Yên\s+Bái)"
)
_RIGHT_COLUMN_DATE_TAIL_RE = re.compile(
    rf"(?:(?:\s{{2,}}|(?<=[.;])\s+)[A-ZĐÀ-Ỹ][^\n,.;]{{1,30}}|(?:\s+|^){_KNOWN_PLACE_PREFIX}),\s*"
    r"ng[àaáảãạâầấ]y\s*\S{1,8}(?:\s+th[áaàảãạăâ]\S*\s*\d{1,2})?(?:\s+n[ăaằắẵặâ]\S*\s*\d{2,4})?\s*$",
    re.IGNORECASE,
)
# OCR-glued handwritten date noise leaked into summary ("ngàycõ5...", "Hà Nội, ngàycõ5 tháng 8 năm 2025")
_OCR_GARBLED_DATE_NOISE_RE = re.compile(
    rf"(?:{_KNOWN_PLACE_PREFIX},\s*)?"
    r"\bng[àaáảãạâầấ]y(?:[a-zđà-ỹ]{1,4}\d+\S*|[\._~`ˆ|]+\S*)"
    r"(?:\s+th[áaàảãạăâ]\S*(?:\s+\d{1,2})?)?"
    r"(?:\s+n[ăaằắẵặâ]\S*(?:\s+\d{2,4})?)?"
    r"[\.\s,;]*",
    re.IGNORECASE,
)
_DELEGATED_SIGNER_TAIL_RE = re.compile(
    r"[\s,.;:\-|]*(?:KT|TM|TL|TUQ|Q)\.\s*"
    r"(?:ỦY\s+BAN\s+NHÂN\s+DÂN|UỶ\s+BAN\s+NHÂN\s+DÂN|UBND|HỘI\s+ĐỒNG\s+NHÂN\s+DÂN|HĐND|"
    r"BỘ\s+TRƯỞNG|THỨ\s+TRƯỞNG|CHỦ\s+TỊCH|PHÓ\s+CHỦ\s+TỊCH|"
    r"TỔNG\s+GIÁM\s+ĐỐC|PHÓ\s+TỔNG\s+GIÁM\s+ĐỐC|GIÁM\s+ĐỐC|PHÓ\s+GIÁM\s+ĐỐC|"
    r"CỤC\s+TRƯỞNG|PHÓ\s+CỤC\s+TRƯỞNG|TRƯỞNG\s+BAN|PHÓ\s+TRƯỞNG\s+BAN|"
    r"CHÁNH\s+VĂN\s+PHÒNG|PHÓ\s+CHÁNH\s+VĂN\s+PHÒNG|TRƯỞNG\s+PHÒNG)\b.*$",
    re.IGNORECASE,
)
_UPPER_SIGNER_TITLE_TAIL_RE = re.compile(
    r"(?:\s+|\s*[.;|\-]\s*)"
    r"(?:(?:PHÓ\s+)?(?:TỔNG\s+GIÁM\s+ĐỐC|GIÁM\s+ĐỐC|CHỦ\s+TỊCH|BỘ\s+TRƯỞNG|"
    r"CỤC\s+TRƯỞNG|TRƯỞNG\s+BAN|TRƯỞNG\s+PHÒNG|CHÁNH\s+VĂN\s+PHÒNG)|THỨ\s+TRƯỞNG)"
    r"(?:\s*\((?:Đã\s+ký|Ký\s+tên)[^\)]*\))?\s*$"
)
_PUNCT_SIGNER_TITLE_TAIL_RE = re.compile(
    r"(?:[.;|]\s*)"
    r"(?:(?:Phó\s+)?(?:Tổng\s+Giám\s+đốc|Giám\s+đốc|Chủ\s+tịch|Bộ\s+trưởng|"
    r"Cục\s+trưởng|Trưởng\s+ban|Trưởng\s+phòng|Chánh\s+Văn\s+phòng)|Thứ\s+trưởng)"
    r"(?:\s*\((?:Đã\s+ký|Ký\s+tên)[^\)]*\))?\s*$",
    re.IGNORECASE,
)
_GARBAGE_CHAR_RE = re.compile(r"[|?=`~ˆ{}\[\]\\]|—{2,}|-{4,}|\.{4,}")
_PIPE_OR_COL_MERGE_RE = re.compile(r"\s+[|]\s+.*$")
_RIGHT_NOISE_TAIL_RE = re.compile(r"\s{2,}(?:[|?=~ˆ{}\[\]]+\S*(?:\s+\S+)*)$")

_INLINE_BODY_CLAUSE_TAIL_RE = re.compile(
    r"(?:(?:\s*[—–\-;|]\s*)|(?:\.\s+))"
    r"(?:C[ăa]n\s+c[ứu]|Th[ựư]c\s+hi[ệe]n|Theo\s+đ[ềe]\s+ngh[ịi]|X[ée]t\s+đ[ềe]\s+ngh[ịi]|"
    r"K[ií]nh\s+g[uửư]i|Đi[ềe]u\s+1\b|N[oơ]i\s+nh[aậ]n)\b.*$",
    re.IGNORECASE,
)

# Case-sensitive capitalized Vietnamese administrative verbs/openers
_CAP_ADMIN_OPENER_PATTERN = (
    r"(?:V/v|Về\s+việc|Phê\s+duyệt|Ban\s+hành|Điều\s+chỉnh|Bổ\s+sung|Chấp\s+thuận|"
    r"Thu\s+hồi|Giao\s+|Thành\s+lập|Kiện\s+toàn|Công\s+bố|Triển\s+khai|"
    r"Thẩm\s+định|Thẩm\s+tra|Hướng\s+dẫn|Đôn\s+đốc|Báo\s+cáo|Trình\s+duyệt|"
    r"Đề\s+nghị|Thông\s+báo|Xin\s+ý\s+kiến|Góp\s+ý|Tổ\s+chức|Kiểm\s+tra|"
    r"Nghiệm\s+thu|Thanh\s+toán|Quyết\s+toán|Bàn\s+giao|Ký\s+kết|Ủy\s+quyền|"
    r"Phân\s+công|Bổ\s+nhiệm|Miễn\s+nhiệm)"
)
_VALID_DOC_HEADING_PREFIX_RE = re.compile(
    r"^(?:V/v|Về\s+việc|Subject|Subj\.?|Re|QUYẾT\s+ĐỊNH|THÔNG\s+BÁO|TỜ\s+TRÌNH|"
    r"BÁO\s+CÁO|BIÊN\s+BẢN|KẾ\s+HOẠCH|HỢP\s+ĐỒNG|CÔNG\s+VĂN|CHỈ\s+THỊ|NGHỊ\s+QUYẾT|"
    r"HƯỚNG\s+DẪN|GIẤY\s+MỜI|PHƯƠNG\s+ÁN|CHƯƠNG\s+TRÌNH|PHỤ\s+LỤC|THUYẾT\s+MINH|"
    r"BẢN\s+TÍNH|BẢN\s+VẼ|DỰ\s+TOÁN|BẢNG\s+TIẾN\s+ĐỘ|CHỈ\s+DẪN\s+KỸ\s+THUẬT|"
    r"HỒ\s+SƠ\s+THIẾT\s+KẾ|THIẾT\s+KẾ)\b",
    re.IGNORECASE,
)
_OCR_NOISE_BEFORE_ADMIN_VERB_RE = re.compile(
    rf"^(?P<prefix>\S+(?:\s+\S+){{0,2}})\s+(?P<rest>{_CAP_ADMIN_OPENER_PATTERN}\b.+)$"
)
_MID_SENTENCE_TO_CAP_OPENER_RE = re.compile(
    rf"^[^A-ZĐÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ]"
    rf"[^\n]*?(?:[.;—–]\s+)(?P<rest>{_CAP_ADMIN_OPENER_PATTERN}\b.+)$"
)

_VN_DIACRITICS_SET = frozenset(
    "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
    "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
)
_KNOWN_ADMIN_ACRONYMS = frozenset(
    {
        "V/V", "GPMB", "UBND", "HĐND", "HDND", "BQLDA", "BQL", "QLDA", "PTQĐ", "PTQD",
        "TTPTQĐ", "TTPTQD", "TP", "TX", "QĐ", "QD", "TB", "CV", "TTR", "TT", "BC", "BB",
        "KH", "HĐ", "HD", "VN", "ODA", "RAMS", "PCCC", "KHLCNT", "HSMT", "KQLCNT",
        "TNHH", "CP", "BOT", "BT", "PPP", "GTVT", "BXD", "BTC", "BTNMT", "TVGS", "TVTK",
        "ĐS", "KTN", "HTKT", "XD", "KHKT", "CNTT", "ATM", "EPC", "ISO",
        "FIDIC", "MOM", "IPC", "VO", "EOT", "BOQ", "PMU", "CRE", "JV", "QA", "QC",
        "HSE", "NTC", "RFI", "NCR", "ITB", "RFP", "RFQ", "LOA", "NTP",
    }
)
# Common words where Tesseract drops or swaps tone/vowel marks on small/noisy scans
_OCR_SUSPECT_UNACCENTED_WORDS = frozenset(
    {
        "khan", "truong", "hoan", "thanh", "cong", "boi", "thuong", "duong",
        "sat", "cau", "du", "an", "cam", "ly", "giai", "phong", "mat", "bang",
        "dieu", "chinh", "phe", "duyet", "thao", "do", "chuyen", "tai", "san",
        "trinh", "ke", "hoach", "phuong", "tien", "nghiem", "quyet", "dinh",
    }
)
_VN_VOWELS_PLAIN = frozenset("aeiouyAEIOUY")


def count_vietnamese_diacritics(text: str) -> int:
    """Count Vietnamese accented characters in text."""
    return sum(1 for ch in text if ch in _VN_DIACRITICS_SET)


def _is_abnormal_summary_token(tok: str) -> bool:
    stripped = tok.strip(".,;:()\"'")
    if not stripped:
        return True
    if _GARBAGE_CHAR_RE.search(stripped):
        return True
    if not any(ch.isalnum() for ch in stripped):
        return True
    up = stripped.upper()
    if up in _KNOWN_ADMIN_ACRONYMS:
        return False
    # Route/milestone or measurement tokens like Km24+134, 2.614,2m2, CP01
    if any(ch.isdigit() for ch in stripped):
        return False
    plain = to_matching_upper(stripped)
    # Single-letter consonant noise or short all-uppercase nonsense outside known acronyms
    if len(plain) == 1 and plain not in ("A", "I", "O", "Y", "V"):
        return True
    if len(stripped) >= 2 and stripped.isupper() and plain not in _KNOWN_ADMIN_ACRONYMS:
        # e.g. 'IWU', 'AM', 'AO' from stamped box noise
        if not any(ch in _VN_DIACRITICS_SET for ch in stripped):
            return True
    # Pure ASCII word >= 2 chars without any vowel
    if not any(ch in _VN_VOWELS_PLAIN or ch in _VN_DIACRITICS_SET for ch in stripped):
        return True
    return False


def assess_summary_quality(
    text: str,
    *,
    text_source: TextSource = TextSource.OCR,
    line_confidences: list[float] | None = None,
    had_column_merge: bool = False,
) -> dict[str, Any]:
    """Assess whole-summary cleanliness, garbage tokens, OCR diacritics, and line confidence."""
    cleaned = (text or "").strip()
    tokens = [t for t in cleaned.split() if t]
    garbage_hits = _GARBAGE_CHAR_RE.findall(cleaned)
    abnormal_tokens = [t for t in tokens if _is_abnormal_summary_token(t)]
    abnormal_ratio = len(abnormal_tokens) / max(1, len(tokens))

    confs = [float(c) for c in (line_confidences or []) if c is not None]
    min_line_conf = min(confs) if confs else (1.0 if text_source == TextSource.PDF_TEXT else 0.75)
    mean_line_conf = (sum(confs) / len(confs)) if confs else min_line_conf

    suspect_ocr_accents = False
    has_any_vn_marks = count_vietnamese_diacritics(cleaned) > 0
    if text_source == TextSource.OCR and len(cleaned) >= 20 and (has_any_vn_marks or re.search(r"^(?:V/v|V[ềe]\s+vi[ệe]c)", cleaned, re.IGNORECASE)):
        plain_words = [
            re.sub(r"[^a-z]", "", to_matching_lower(t))
            for t in tokens
        ]
        # Words in summary that are known Vietnamese words missing expected diacritics (e.g. 'khan', 'sat', 'bôi')
        unaccented_suspects = 0
        for raw_tok, pword in zip(tokens, plain_words):
            if not pword or raw_tok.upper() in _KNOWN_ADMIN_ACRONYMS or any(c.isdigit() for c in raw_tok):
                continue
            if pword in _OCR_SUSPECT_UNACCENTED_WORDS and count_vietnamese_diacritics(raw_tok) == 0:
                unaccented_suspects += 1
        accented_words = sum(1 for t in tokens if count_vietnamese_diacritics(t) > 0)
        accented_ratio = accented_words / max(1, len(tokens))
        if unaccented_suspects >= 2 or accented_ratio < 0.25:
            suspect_ocr_accents = True

    has_garbage = bool(garbage_hits) or abnormal_ratio > 0.08
    reasons: list[str] = []
    if garbage_hits:
        reasons.append(f"garbage_chars({','.join(garbage_hits[:4])})")
    if abnormal_tokens:
        reasons.append(f"abnormal_tokens({','.join(abnormal_tokens[:4])})")
    if had_column_merge:
        reasons.append("column_merge_detected")
    if suspect_ocr_accents:
        reasons.append("suspect_ocr_accents")
    if text_source == TextSource.OCR and min_line_conf < 0.85:
        reasons.append(f"low_line_conf({min_line_conf:.2f})")

    return {
        "has_garbage": has_garbage,
        "has_column_merge": had_column_merge,
        "abnormal_ratio": round(abnormal_ratio, 4),
        "abnormal_tokens": abnormal_tokens,
        "suspect_ocr_accents": suspect_ocr_accents,
        "min_line_conf": round(min_line_conf, 4),
        "mean_line_conf": round(mean_line_conf, 4),
        "reasons": reasons,
    }


def _extract_left_column_text_and_blocks(
    ln: LineSpan,
    *,
    left_x_limit: float | None = None,
) -> tuple[str, list[PageTextBlock], float | None, bool, float | None]:
    """Isolate the left-column portion of a layout line when right-column stamp noise merged in."""
    if not ln.blocks or not ln.page_width or ln.page_width <= 0:
        # Fallback for text-only inputs without blocks: detect obvious pipe/right-side garbage split
        if _PIPE_OR_COL_MERGE_RE.search(ln.text) and _GARBAGE_CHAR_RE.search(ln.text):
            cleaned_fb = _PIPE_OR_COL_MERGE_RE.sub("", ln.text).strip()
            return cleaned_fb, [], ln.ocr_confidence, True, None
        if _RIGHT_NOISE_TAIL_RE.search(ln.text):
            cleaned_fb = _RIGHT_NOISE_TAIL_RE.sub("", ln.text).strip()
            return cleaned_fb, [], ln.ocr_confidence, True, None
        return ln.text, [], ln.ocr_confidence, False, None

    pw = float(ln.page_width)
    segs = split_visual_line_columns(ln.blocks, pw)
    if len(segs) <= 1 and left_x_limit is None:
        confs = [b.confidence for b in ln.blocks if b.confidence > 0]
        mean_c = round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence
        max_x1 = max((b.bbox.x1 for b in ln.blocks if b.bbox), default=None)
        return ln.text, list(ln.blocks), mean_c, False, max_x1

    threshold_x = left_x_limit if left_x_limit is not None else 0.60 * pw
    kept_blocks: list[PageTextBlock] = []
    dropped_any = False
    for idx, seg in enumerate(segs):
        seg_x0 = min(b.bbox.x0 for b in seg if b.bbox)
        seg_x1 = max(b.bbox.x1 for b in seg if b.bbox)
        if idx == 0 and seg_x0 < threshold_x and seg_x1 <= 0.64 * pw:
            kept_blocks.extend(seg)
        elif seg_x0 <= threshold_x and seg_x1 <= 0.64 * pw:
            kept_blocks.extend(seg)
        else:
            dropped_any = True

    if not kept_blocks:
        return ln.text, list(ln.blocks), ln.ocr_confidence, dropped_any, None

    if not dropped_any:
        confs = [b.confidence for b in kept_blocks if b.confidence > 0]
        mean_c = round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence
        max_x1 = max((b.bbox.x1 for b in kept_blocks if b.bbox), default=None)
        return ln.text, kept_blocks, mean_c, False, max_x1

    # Reconstruct left-column text faithfully from kept blocks in left-to-right order
    kept_text = " ".join(b.text.strip() for b in kept_blocks if b.text and b.text.strip())
    confs = [b.confidence for b in kept_blocks if b.confidence > 0]
    mean_c = round(sum(confs) / len(confs), 4) if confs else ln.ocr_confidence
    max_x1 = max((b.bbox.x1 for b in kept_blocks if b.bbox), default=None)
    return kept_text, kept_blocks, mean_c, True, max_x1


def strip_trailing_signer_titles(text: str) -> str:
    """Remove signer authority/role titles accidentally merged at the end of a summary."""
    s = (text or "").strip()
    if not s:
        return ""
    s = _DELEGATED_SIGNER_TAIL_RE.sub("", s).strip()
    for _ in range(3):
        m_punct = _PUNCT_SIGNER_TITLE_TAIL_RE.search(s)
        if m_punct and m_punct.start() >= 6:
            s = s[: m_punct.start()].strip()
            continue
        m_up = _UPPER_SIGNER_TITLE_TAIL_RE.search(s)
        if m_up and m_up.start() >= 6:
            prefix = s[: m_up.start()].strip()
            if any(ch.islower() for ch in prefix):
                s = prefix
                continue
        break
    return s.strip(" -|:,;")


def _strip_ocr_prefix_before_admin_verb(text: str) -> str:
    """Strip short OCR garbage tokens standing before an administrative verb (e.g. 'J Sâu Phê duyệt...' -> 'Phê duyệt...')."""
    s = (text or "").strip()
    if not s or _VALID_DOC_HEADING_PREFIX_RE.match(s):
        return s
    m = _OCR_NOISE_BEFORE_ADMIN_VERB_RE.match(s)
    if not m:
        return s
    prefix = m.group("prefix").strip()
    if len(prefix) > 18:
        return s
    toks = prefix.split()
    has_noise_tok = any(
        len(re.sub(r"[^A-Za-zÀ-ỹĐđ0-9]", "", t)) <= 1
        or any(ch.isdigit() for ch in t)
        or _GARBAGE_CHAR_RE.search(t) is not None
        or _is_abnormal_summary_token(t)
        for t in toks
    )
    if has_noise_tok:
        return m.group("rest").strip()
    return s


def _trim_or_reject_lowercase_fragment(
    text: str,
    *,
    allow_lowercase_start: bool = False,
) -> str:
    """Reject or trim mid-sentence OCR fragments ('hướng dẫn có liên quan. — Căn cứ...').

    When `allow_lowercase_start=True` (clean Vision AI output where the model omitted 'V/v '),
    preserve and capitalize valid lowercase subject phrases instead of discarding them.
    """
    s = (text or "").lstrip(" -–—|:;,.\"'(•")
    if not s:
        return ""
    m_recover = _MID_SENTENCE_TO_CAP_OPENER_RE.match(s)
    if m_recover:
        return m_recover.group("rest").strip()
    first_alpha = next((ch for ch in s if ch.isalpha()), None)
    if first_alpha is not None and first_alpha.islower():
        if allow_lowercase_start and len(s) >= 10 and len(s.split()) >= 2:
            idx = s.index(first_alpha)
            return s[:idx] + first_alpha.upper() + s[idx + 1 :]
        return ""
    return s


def clean_summary_ocr_artifacts(
    raw_text: str,
    *,
    allow_lowercase_start: bool = False,
) -> str:
    """Normalize whitespace, cut inline 'Căn cứ...', reject mid-sentence fragments & strip OCR prefix noise."""
    had_inline_body_cut = False
    lines: list[str] = []
    for raw_ln in (raw_text or "").splitlines():
        ln = _RIGHT_COLUMN_DATE_TAIL_RE.sub("", raw_ln).strip()
        ln = _OCR_GARBLED_DATE_NOISE_RE.sub(" ", ln).strip()
        if _INLINE_BODY_CLAUSE_TAIL_RE.search(ln):
            had_inline_body_cut = True
        ln = _INLINE_BODY_CLAUSE_TAIL_RE.sub("", ln).strip()
        if ln and not _STOP_SUMMARY_RE.match(ln):
            lines.append(ln)
    joined = normalize_inline_whitespace(" ".join(lines))
    joined = _RIGHT_COLUMN_DATE_TAIL_RE.sub("", joined).strip()
    joined = _OCR_GARBLED_DATE_NOISE_RE.sub(" ", joined)
    if _INLINE_BODY_CLAUSE_TAIL_RE.search(joined):
        had_inline_body_cut = True
    joined = _INLINE_BODY_CLAUSE_TAIL_RE.sub("", joined)
    joined = normalize_inline_whitespace(joined)
    joined = strip_trailing_signer_titles(joined)
    joined = re.sub(
        r"^(?:V\s*/\s*v|v\s*/\s*V|V[iIl1\|]v)\s*[:\.]?\s*",
        "V/v ",
        joined,
        flags=re.IGNORECASE,
    )
    joined = re.sub(
        r"^v([ềe]\s+vi[ệe]c)\b",
        r"V\1",
        joined,
    )
    joined = _strip_ocr_prefix_before_admin_verb(joined)
    joined = _trim_or_reject_lowercase_fragment(
        joined,
        allow_lowercase_start=(allow_lowercase_start and not had_inline_body_cut),
    )
    joined = re.sub(r"\s+([,.;:])", r"\1", joined)
    return joined.strip(" -|—–")


def extract_summary(
    layout: DocumentLayout,
    scorer: ConfidenceScorer | None = None,
) -> FieldTrace:
    """Extract subject/summary from 'V/v:' / 'Về việc' block or heading line, isolating left column."""
    scorer = scorer or ConfidenceScorer()
    nd30 = load_dictionary("doc_types_nd30.json")
    doc_type_uppers = {
        to_matching_upper(str(d["name"])) for d in nd30.get("doc_types", [])
    } | {
        "MINUTES OF MEETING",
        "CONTRACT AGREEMENT",
        "NOTICE TO PROCEED",
        "NOTICE",
        "REPORT",
        "CONTRACT",
        "LETTER",
    }

    search_lines = [
        ln for ln in layout.opening_body_lines if ln.page_number == 1 and ln.line_index < 20
    ]

    matched_lines: list[LineSpan] = []
    matched_texts: list[str] = []
    matched_blocks: list[PageTextBlock] = []
    line_confs: list[float] = []
    had_column_merge = False
    rule_name = "none"
    struct_conf = 0.0
    rule_conf = 0.0

    # 1. Explicit "V/v:" or "Về việc..."
    for idx, ln in enumerate(search_lines):
        m = _VV_PREFIX_RE.match(ln.text)
        if m:
            txt0, blks0, conf0, merged0, col_x1 = _extract_left_column_text_and_blocks(ln)
            matched_lines.append(ln)
            matched_texts.append(txt0)
            matched_blocks.extend(blks0)
            if conf0 is not None:
                line_confs.append(conf0)
            had_column_merge = had_column_merge or merged0

            x_limit = None
            if col_x1 is not None and ln.page_width:
                x_limit = max(col_x1 + 0.08 * ln.page_width, 0.56 * ln.page_width)
            elif ln.page_width:
                x_limit = 0.56 * ln.page_width

            for nxt in search_lines[idx + 1 : idx + 4]:
                if _STOP_SUMMARY_RE.match(nxt.text) or nxt.ascii_upper.startswith(("SO:", "SO ")):
                    break
                nxt_txt, nxt_blks, nxt_conf, merged_n, _ = _extract_left_column_text_and_blocks(
                    nxt, left_x_limit=x_limit
                )
                if _STOP_SUMMARY_RE.match(nxt_txt):
                    break
                if len(nxt_txt.split()) >= 2:
                    matched_lines.append(nxt)
                    matched_texts.append(nxt_txt)
                    matched_blocks.extend(nxt_blks)
                    if nxt_conf is not None:
                        line_confs.append(nxt_conf)
                    had_column_merge = had_column_merge or merged_n
                    if nxt_txt.endswith((".", ";")):
                        break
                else:
                    break
            rule_name = "regex_vv_ve_viec"
            struct_conf = 0.94
            rule_conf = 0.95
            break

    # 1b. English "Subject:" / "Re:"
    if not matched_lines:
        for idx, ln in enumerate(search_lines):
            m_en = _EN_SUBJECT_RE.match(ln.text)
            if m_en:
                txt0, blks0, conf0, merged0, _ = _extract_left_column_text_and_blocks(ln)
                m_en_clean = _EN_SUBJECT_RE.match(txt0)
                first_subj = (m_en_clean.group(1) if m_en_clean else m_en.group(1)).strip()
                matched_lines.append(ln)
                matched_texts.append(first_subj)
                matched_blocks.extend(blks0)
                if conf0 is not None:
                    line_confs.append(conf0)
                had_column_merge = had_column_merge or merged0
                for nxt in search_lines[idx + 1 : idx + 3]:
                    if _STOP_SUMMARY_RE.match(nxt.text) or nxt.ascii_upper.startswith(
                        ("OUR REF", "YOUR REF", "DATE:", "TO:", "ATTN:")
                    ):
                        break
                    nxt_txt, nxt_blks, nxt_conf, merged_n, _ = _extract_left_column_text_and_blocks(nxt)
                    if _STOP_SUMMARY_RE.match(nxt_txt) or len(nxt_txt.split()) < 2:
                        break
                    matched_lines.append(nxt)
                    matched_texts.append(nxt_txt)
                    matched_blocks.extend(nxt_blks)
                    if nxt_conf is not None:
                        line_confs.append(nxt_conf)
                    had_column_merge = had_column_merge or merged_n
                    if nxt_txt.endswith((".", ";")):
                        break
                rule_name = "regex_en_subject"
                struct_conf = 0.94
                rule_conf = 0.95
                break

    # 2. Inline heading + subject (e.g., "QUYẾT ĐỊNH phê duyệt dự án..." or line right below doc type)
    if not matched_lines:
        for idx, ln in enumerate(search_lines):
            up = ln.ascii_upper
            matched_type = next(
                (t for t in doc_type_uppers if up == t or up.startswith(t + " ")),
                None,
            )
            if matched_type is None:
                continue
            if len(up) > len(matched_type) + 6:
                matched_lines.append(ln)
                matched_texts.append(ln.text)
                matched_blocks.extend(ln.blocks)
                if ln.ocr_confidence is not None:
                    line_confs.append(ln.ocr_confidence)
                for nxt in search_lines[idx + 1 : idx + 3]:
                    if _STOP_SUMMARY_RE.match(nxt.text):
                        break
                    matched_lines.append(nxt)
                    matched_texts.append(nxt.text)
                    matched_blocks.extend(nxt.blocks)
                    if nxt.ocr_confidence is not None:
                        line_confs.append(nxt.ocr_confidence)
                    if nxt.text.endswith("."):
                        break
                rule_name = "doc_type_inline_summary"
                struct_conf = 0.90
                rule_conf = 0.90
                break
            else:
                for nxt in search_lines[idx + 1 : idx + 4]:
                    if _STOP_SUMMARY_RE.match(nxt.text):
                        break
                    if not matched_lines:
                        cleaned_probe = clean_summary_ocr_artifacts(nxt.text)
                        if not cleaned_probe:
                            continue
                    matched_lines.append(nxt)
                    matched_texts.append(nxt.text)
                    matched_blocks.extend(nxt.blocks)
                    if nxt.ocr_confidence is not None:
                        line_confs.append(nxt.ocr_confidence)
                    if nxt.text.endswith("."):
                        break
                if matched_lines:
                    rule_name = "below_doc_type_heading"
                    struct_conf = 0.92
                    rule_conf = 0.92
                    break

    raw_val = "\n".join(matched_texts).strip() if matched_lines else ""
    norm_val = clean_summary_ocr_artifacts(raw_val) if raw_val else ""

    if not matched_lines or not norm_val:
        src = layout.page_sources.get(1, TextSource.UNKNOWN)
        return FieldTrace(
            field_name="summary",
            raw_extracted_value=None,
            normalized_value=None,
            current_value=None,
            source_page=1,
            confidence_score=0.0,
            confidence_breakdown=scorer.build_breakdown(
                text_source=src,
                ocr_confidence=None,
                structure_confidence=0.0,
                rule_confidence=0.0,
                dictionary_fuzzy_confidence=0.0,
            ),
            extraction_method=ExtractionMethod.LAYOUT_ZONE,
            extraction_rule="none",
            text_source=src,
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )

    first_ln = matched_lines[0]
    src = first_ln.text_source

    quality = assess_summary_quality(
        norm_val,
        text_source=src,
        line_confidences=line_confs,
        had_column_merge=had_column_merge,
    )

    # Evaluate confidence across ALL summary lines, never trusting just the first line
    if line_confs and src == TextSource.OCR:
        eff_ocr_conf: float | None = round(
            min(quality["mean_line_conf"], 0.6 * quality["mean_line_conf"] + 0.4 * quality["min_line_conf"]),
            4,
        )
    else:
        eff_ocr_conf = first_ln.ocr_confidence

    dict_conf = 0.90 if len(norm_val) >= 12 else 0.55
    has_blocking = False
    has_soft = False
    if quality["has_garbage"]:
        rule_conf = min(rule_conf, 0.45)
        dict_conf = min(dict_conf, 0.35)
        struct_conf = min(struct_conf, 0.60)
        has_blocking = True
    elif quality["has_column_merge"] or quality["suspect_ocr_accents"] or (src == TextSource.OCR and quality["min_line_conf"] < 0.85):
        dict_conf = min(dict_conf, 0.72)
        rule_conf = min(rule_conf, 0.80)
        has_soft = True

    tight_bbox: BoundingBox | None = merge_bboxes(
        [b.bbox for b in matched_blocks if b.bbox is not None],
        page_width=first_ln.page_width,
        page_height=first_ln.page_height,
    ) or merge_bboxes(
        [ln.bbox for ln in matched_lines if ln.bbox is not None],
        page_width=first_ln.page_width,
        page_height=first_ln.page_height,
    )

    breakdown = scorer.build_breakdown(
        text_source=src,
        ocr_confidence=eff_ocr_conf,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=dict_conf,
    )
    status = scorer.classify_confidence(
        breakdown.combined_confidence,
        has_blocking_warning=has_blocking,
        has_soft_warning=has_soft,
    )

    return FieldTrace(
        field_name="summary",
        raw_extracted_value=raw_val,
        normalized_value=norm_val,
        current_value=norm_val,
        source_page=first_ln.page_number,
        bbox=tight_bbox,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.LAYOUT_ZONE,
        extraction_rule=rule_name,
        text_source=src,
        review_status=status,
    )
