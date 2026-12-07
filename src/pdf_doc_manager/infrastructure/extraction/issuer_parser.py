"""Issuing agency (Cơ quan ban hành) extractor with stop-header filtering and bounded fuzzy matching."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from pdf_doc_manager.domain.confidence import ConfidenceScorer, FuzzyMatchTier
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import FieldTrace
from pdf_doc_manager.infrastructure.extraction.layout_zones import (
    DocumentLayout,
    LineSpan,
    merge_bboxes,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    load_dictionary,
    normalize_inline_whitespace,
    to_matching_upper,
)

_LOCALITY_CONTINUATION_RE = re.compile(
    r"^(?:TINH\s+|THANH\s+PHO\s+|TP[\.\s]+|HUYEN\s+|QUAN\s+|THI\s+XA\s+|TX[\.\s]+|XA\s+|PHUONG\s+|THI\s+TRAN\s+|TT[\.\s]+)"
)
_GOVERNING_AGENCY_RE = re.compile(
    r"^(?:BO\s+|UY\s+BAN\s+NHAN\s+DAN\b|UBND\b|TONG\s+CONG\s+TY\b|TAP\s+DOAN\b|TONG\s+CUC\b|"
    r"VIEN\s+HAN\s+LAM\b|DAI\s+HOC\b|CHINH\s+PHU\b|NGAN\s+HANG\b|NH\s+TMCP\b|KHO\s+BAC\s+NHA\s+NUOC\b|"
    r"LIEN\s+DANH\b|BAO\s+HIEM\b|QUY\s+)"
)
_SUBORDINATE_ISSUER_RE = re.compile(
    r"^(?:BAN\s*QUAN\s*LY\b|BQLDA\b|BAN\s+|SO\s+|CUC\s+|CHI\s+CUC\b|VAN\s+PHONG\b|PHONG\s+|"
    r"TRUNG\s+TAM\b|THANH\s+TRA\b|VIEN\s+|HOC\s+VIEN\b|CONG\s+TY\b|CHI\s+NHANH\b|TRUONG\s+|"
    r"BENH\s+VIEN\b|XI\s+NGHIEP\b|DOAN\s+|HOI\s+DONG\b|NGAN\s+HANG\b|NH\s+TMCP\b|LIEN\s+DANH\b|KHO\s+BAC\b)"
)

_NON_ISSUER_PREFIXES = (
    "SO:",
    "SO ",
    "S6:",
    "S6 ",
    "56:",
    "BI SO:",
    "BI SO ",
    "BI S6:",
    "KINH GUI",
    "VE VIEC",
    "V/V",
    "HA NOI,",
    "TP.",
    "NGAY ",
    "QUYET DINH",
    "CONG VAN",
    "TO TRINH",
    "THONG BAO",
    "BAO CAO",
    "BIEN BAN",
    "KE HOACH",
    "HOP DONG",
    "OUR REF",
    "YOUR REF",
    "REF:",
    "REF.",
    "LETTER NO",
    "CONTRACT NO",
    "MINUTES OF MEETING",
    "DATE:",
    "TO:",
    "ATTN:",
    "ATTENTION:",
    "SUBJECT:",
    "RE:",
)

_BLACKLISTED_ISSUER_PHRASES: tuple[str, ...] = (
    "DOC LAP",
    "TU DO",
    "HANH PHUC",
    "CONG HOA",
    "XA HOI CHU NGHIA",
    "SOCIALIST REPUBLIC OF VIETNAM",
    "INDEPENDENCE - FREEDOM - HAPPINESS",
    "KINH GUI",
    "KM24+",
    "DUONG SAT KEP",
    "DON DU THAU",
    "BANG LY LICH",
    "SAU KHI NGHIEN CUU",
    "GIA DU THAU",
    "CHUNG TOI DA",
    "E-HSMT",
)
_BLACKLISTED_PREFIXES: tuple[str, ...] = (
    "STT ",
    "VUONG MAC ",
    "MAC ",
    "CUA BO TRUONG",
    "CUA CHU TICH",
    "CUA THU TUONG",
    "HO SO ",
    "DANH MUC ",
    "TONG HOP ",
)

# v1.2.2: title / body opening words that terminate the issuer block ("nuốt dòng" guard).
_TITLE_STOP_PREFIXES: tuple[str, ...] = (
    "PHE DUYET",
    "QUYET DINH",
    "TO TRINH",
    "BAO CAO",
    "HO SO MOI THAU",
    "HO SO THIET KE",
    "HO SO DU THAU",
    "BUOC:",
    "BUOC :",
    "V/V",
    "VE VIEC",
    "DU AN",
    "TUYEN DUONG SAT",
    "DIA CHI",
)
_ISSUER_CUT_RE = re.compile(
    r"(?<![A-Z0-9])(?:"
    r"(?:PHE DUYET|QUYET DINH|TO TRINH|BAO CAO|HO SO MOI THAU|HO SO THIET KE|HO SO DU THAU|"
    r"V/V|VE VIEC|(?<!QUAN LY )(?<!QLY )(?<!TU VAN )DU AN|TUYEN DUONG SAT|DIA CHI|CHU TRUONG)(?![A-Z0-9])"
    r"|BUOC\s*:)"
)


def truncate_issuer_at_title_keywords(text: str | None) -> tuple[str, bool]:
    """Cut issuer text right before title/body opening keywords (PHÊ DUYỆT, QUYẾT ĐỊNH, V/V, DỰ ÁN...).

    Returns `(trimmed_text, was_cut)`. Keywords at the very start are left to the prefix blacklist.
    """
    raw = (text or "").strip()
    tokens = raw.split()
    if not tokens:
        return raw, False
    joined = ""
    starts: list[int] = []
    for tok in tokens:
        starts.append(len(joined))
        joined += to_matching_upper(tok) + " "
    for m in _ISSUER_CUT_RE.finditer(joined):
        pos = m.start()
        if pos <= 0:
            return raw, False
        tok_idx = 0
        for i, s in enumerate(starts):
            if s <= pos:
                tok_idx = i
        if tok_idx <= 0:
            return raw, False
        return " ".join(tokens[:tok_idx]).strip(" -|:,;'\""), True
    return raw, False

_MAU_SO_RE = re.compile(r"^MAU\s+SO\s+\d+\b", re.IGNORECASE)
_STANDALONE_DOC_TITLE_RE = re.compile(
    r"^(?:HOP\s+DONG|PHU\s+LUC\s+HOP\s+DONG|PHU\s+LUC|BIEN\s+BAN|TO\s+TRINH|BAO\s+CAO|THONG\s+BAO|QUYET\s+DINH|CONG\s+VAN|GIAY\s+MOI)[\.\s\(\)]*$",
    re.IGNORECASE,
)
_VN_AGENCY_UPPER_PREFIX_RE = re.compile(
    r"^(?:BO\s+|UY\s+BAN\s+NHAN\s+DAN\b|UBND\b|BAN\s+QUAN\s+LY\b|BQLDA\b|"
    r"CUC\s+|CHI\s+CUC\b|SO\s+|TONG\s+CUC\b|TONG\s+CONG\s+TY\b|TAP\s+DOAN\b|"
    r"CONG\s+TY\b|NGAN\s+HANG\b|NH\s+TMCP\b|KHO\s+BAC\b|LIEN\s+DANH\b|CHI\s+NHANH\b|"
    r"TRUNG\s+TAM\b|CHINH\s+PHU\b|THU\s+TUONG\b|VIEN\s+|VU\s+|THANH\s+TRA\b|"
    r"HUYEN\s+|TINH\s+|THANH\s+PHO\b|XA\s+|PHUONG\s+|PHONG\s+)",
    re.IGNORECASE,
)
_ABBREV_LEADING_RE: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*U[YỶ]\s+BAN\s+NH[AÂ]N\s+D[AÂ]N\b", re.IGNORECASE), "ỦY BAN NHÂN DÂN"),
    (re.compile(r"^\s*UBND\b", re.IGNORECASE), "ỦY BAN NHÂN DÂN"),
    (re.compile(r"^\s*BQLDAĐS\b", re.IGNORECASE), "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"),
    (re.compile(r"^\s*BQLDA\s+ĐƯỜNG\s+SẮT\b", re.IGNORECASE), "BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT"),
    (re.compile(r"^\s*(?:BGTVT|BỘ\s+GTVT)\b", re.IGNORECASE), "BỘ GIAO THÔNG VẬN TẢI"),
    (re.compile(r"^\s*BXD\b", re.IGNORECASE), "BỘ XÂY DỰNG"),
    (re.compile(r"^\s*CQLĐTXD\b", re.IGNORECASE), "CỤC QUẢN LÝ ĐẦU TƯ XÂY DỰNG"),
    (re.compile(r"^\s*CĐSVN\b", re.IGNORECASE), "CỤC ĐƯỜNG SẮT VIỆT NAM"),
    (re.compile(r"^\s*CĐBVN\b", re.IGNORECASE), "CỤC ĐƯỜNG BỘ VIỆT NAM"),
)
_BARE_CITY_ISSUER_MAP: dict[str, str] = {
    "THANH PHO HA NOI": "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI",
    "TP HA NOI": "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI",
    "TP. HA NOI": "ỦY BAN NHÂN DÂN THÀNH PHỐ HÀ NỘI",
    "THANH PHO HO CHI MINH": "ỦY BAN NHÂN DÂN THÀNH PHỐ HỒ CHÍ MINH",
    "TP HO CHI MINH": "ỦY BAN NHÂN DÂN THÀNH PHỐ HỒ CHÍ MINH",
    "TP. HO CHI MINH": "ỦY BAN NHÂN DÂN THÀNH PHỐ HỒ CHÍ MINH",
}
# OCR doc-number label noise glued into issuer_name: "S6:", "SỐ:", "BỊ SỐ:", "56:", "Số: 1405/BQLDAĐS-A3"
_LEADING_DOC_NUM_NOISE_RE = re.compile(
    r"^\s*(?:"
    r"(?:B[ỊIỈÌÍ]\s+|Đ[ỊI]\s+)?(?:S[ỐOÓỒỔỖỘÔ6]|5[ỐO6])(?:\s*/\s*K[ÝY]\s*HI[ỆE]U)?\s*[:\.\-]\s*"
    r"|(?:B[ỊIỈÌÍ]\s+)(?:S[ỐOÓỒỔỖỘÔ6]|5[ỐO6])\b\s*"
    r"|(?:S6|56)\s+(?=\d|/)"
    r")"
    r"(?:\d{1,6}(?:/\d{4})?\s*/\s*[A-ZĐa-zđ0-9\-\.]{2,25}\s*)?",
    re.IGNORECASE,
)
_TRAILING_SO_LABEL_RE = re.compile(
    r"(?:^|\s+)(?:"
    r"(?:B[ỊIỈÌÍ]\s+|Đ[ỊI]\s+)?(?:S[ỐOÓỒỔỖỘÔ6]|5[ỐO6])(?:\s*/\s*K[ÝY]\s*HI[ỆE]U)?\s*[:\.]\s*.*$"
    r"|(?:B[ỊIỈÌÍ]\s+)(?:S[ỐOÓỒỔỖỘÔ6]|5[ỐO6])\b.*$"
    r"|(?:S[ỐOÓỒỔỖỘÔ6]|SO|5[ỐO6])\s+\d{1,6}\s*/\s*[A-ZĐa-zđ0-9\-\.]{2,25}.*$"
    r"|(?:S6|56)\s*[:\.\-]?\s*(?:\d{1,6}|/).*$"
    r")",
    re.IGNORECASE,
)
_GLUED_DOC_NUMBER_TOKEN_RE = re.compile(
    r"(?:^|\s+)(?:\d{1,6}(?:/\d{4})?|[\._\-]{1,10})\s*/\s*[A-ZĐa-zđ][A-ZĐa-zđ0-9\.]{1,15}(?:\s*-\s*[A-ZĐa-zđ0-9\.]{1,15}){0,3}(?=\s|$)",
    re.IGNORECASE,
)
_HEADER_DOC_NUM_START_RE = re.compile(
    r"^(?:(?:BI\s+|DI\s+)?(?:SO|S6|5O|56)(?:\s*/\s*KY\s*HIEU)?\s*[:\.\-]|(?:BI\s+)(?:SO|S6)\b|(?:SO|S6|56)\s+(?:\d|/)|\d{1,6}/[A-ZĐ]+|(?:SO|S6)?\s*[:\.]?\s*[\._\s]*/[A-ZĐ]{2,})",
    re.IGNORECASE,
)


def strip_doc_number_from_issuer(text: str | None) -> str:
    """Remove 'S6:', 'SỐ:', 'BỊ SỐ:' and glued document numbers from issuer candidates."""
    s = normalize_inline_whitespace(text or "")
    if not s:
        return ""
    s = _TRAILING_SO_LABEL_RE.sub("", s).strip()
    s = _LEADING_DOC_NUM_NOISE_RE.sub("", s).strip()
    s = _GLUED_DOC_NUMBER_TOKEN_RE.sub(" ", s)
    return normalize_inline_whitespace(s).strip(" -|:,;._")
_GARBAGE_SYMBOL_RE = re.compile(r"[\\|~=*^<>{}]")
_KM_MARKER_RE = re.compile(r"\bKM\d+\+", re.IGNORECASE)
_DATE_TOKEN_RE = re.compile(r"\b(?:NGAY|THANG)\b")
_NAM_DATE_RE = re.compile(r"\bNAM\s+(?:19|20)\d{2}\b|\bNAM\s+\.{2,}")


def is_blacklisted_issuer(text: str | None) -> bool:
    """Return True when candidate issuer text is motto, date, CAD/table noise, or OCR garbage."""
    raw = normalize_inline_whitespace(text or "")
    if len(raw) < 3:
        return True
    if _GARBAGE_SYMBOL_RE.search(raw):
        return True

    tokens = raw.split()
    consec_single = 0
    single_count = 0
    short_alpha_tokens: list[int] = []
    for tok in tokens:
        clean_tok = tok.strip(".,;:!?()[]{}\"'/-_")
        if clean_tok:
            short_alpha_tokens.append(len(clean_tok))
        if len(clean_tok) == 1:
            single_count += 1
            consec_single += 1
            if consec_single >= 3:
                return True
        else:
            consec_single = 0
    if len(tokens) >= 4 and (single_count / len(tokens)) > 0.40:
        return True
    # Reject OCR fragment strings where every token is tiny (<= 2 chars, e.g. "an eS NS su :")
    if len(short_alpha_tokens) >= 3 and max(short_alpha_tokens) <= 2:
        return True
    # Reject gibberish sequences of short 2-3 char fragments (e.g. "Tại bi. gon ail yd any i")
    if (
        len(short_alpha_tokens) >= 4
        and (sum(short_alpha_tokens) / len(short_alpha_tokens)) < 2.8
        and max(short_alpha_tokens) <= 3
    ):
        return True

    alpha_total = sum(1 for ch in raw if ch.isalpha())
    non_ws = sum(1 for ch in raw if not ch.isspace())
    if non_ws > 0 and (alpha_total / non_ws) < 0.50:
        return True

    up = to_matching_upper(raw)
    if not up:
        return True
    if any(phrase in up for phrase in _BLACKLISTED_ISSUER_PHRASES):
        return True
    if up.startswith(_BLACKLISTED_PREFIXES) or _MAU_SO_RE.match(up) or _STANDALONE_DOC_TITLE_RE.match(up) or _KM_MARKER_RE.search(up):
        return True
    if _DATE_TOKEN_RE.search(up):
        return True

    # Block date/year phrases like "năm 2026" while preserving localities ("Huyện Lục Nam", "Cục ĐSVN")
    if _NAM_DATE_RE.search(up):
        return True
    return False


def normalize_issuer_name(
    raw_issuer: str | None,
    *,
    custom_issuers: list[dict[str, object]] | None = None,
) -> str | None:
    """Standardize Vietnamese agency names/abbreviations to consistent UPPERCASE and drop noise."""
    cleaned = strip_doc_number_from_issuer(raw_issuer)
    cleaned, _ = truncate_issuer_at_title_keywords(cleaned)
    cleaned = strip_doc_number_from_issuer(cleaned)
    if not cleaned or is_blacklisted_issuer(cleaned):
        return None

    up_initial = to_matching_upper(cleaned)
    if up_initial in _BARE_CITY_ISSUER_MAP:
        return _BARE_CITY_ISSUER_MAP[up_initial]

    for pat, repl in _ABBREV_LEADING_RE:
        if pat.match(cleaned):
            cleaned = pat.sub(repl, cleaned, count=1)
            break

    up = to_matching_upper(cleaned)
    if up in _BARE_CITY_ISSUER_MAP:
        return _BARE_CITY_ISSUER_MAP[up]
    issuer_dict = load_dictionary("common_issuers.json")
    entries = list(issuer_dict.get("issuers", []))
    if custom_issuers:
        entries.extend(custom_issuers)

    best_canon: str | None = None
    best_score = 0.0
    for item in entries:
        canon = str(item["canonical_name"])
        aliases = [to_matching_upper(canon)] + [
            to_matching_upper(str(a)) for a in item.get("aliases", [])  # type: ignore[union-attr]
        ]
        for alias_up in aliases:
            if not alias_up:
                continue
            sc = 100.0 if up == alias_up else float(fuzz.ratio(up, alias_up))
            if sc > best_score:
                best_score = sc
                best_canon = canon
        if best_score == 100.0:
            break

    if best_canon is not None and best_score >= 95.0:
        return best_canon.upper()

    return cleaned.upper()


def _strip_republic_suffix(line_text: str) -> str:
    """When two-column OCR merges Left Issuer and Right 'CỘNG HÒA...', trim the republic portion."""
    up = to_matching_upper(line_text)
    idx = up.find("CONG HOA")
    if idx > 0:
        return line_text[:idx].strip(" -|'\"_")
    idx2 = up.find("DOC LAP")
    if idx2 > 0:
        return line_text[:idx2].strip(" -|'\"_")
    return line_text.strip(" -|'\"_")


def extract_issuer(
    layout: DocumentLayout,
    *,
    custom_issuers: list[dict[str, object]] | None = None,
    scorer: ConfidenceScorer | None = None,
) -> FieldTrace:
    """Extract issuing agency from top header lines, avoiding Quốc hiệu / tiêu ngữ."""
    scorer = scorer or ConfidenceScorer()
    stop_dict = load_dictionary("stop_headers.json")
    stop_headers = [to_matching_upper(s) for s in stop_dict.get("stop_headers", [])]

    issuer_dict = load_dictionary("common_issuers.json")
    entries = list(issuer_dict.get("issuers", []))
    if custom_issuers:
        entries.extend(custom_issuers)

    # Search top lines on page 1 BEFORE "Số:" / "S6:" / "BỊ SỐ:" or blank "/SUFFIX" doc_number line
    p1_top: list[LineSpan] = []
    for ln in layout.header_lines:
        if ln.line_index >= 8:
            break
        up = ln.ascii_upper
        if (
            up.startswith(
                (
                    "SO:",
                    "SO ",
                    "OUR REF",
                    "YOUR REF",
                    "REF:",
                    "REF.",
                    "LETTER NO",
                    "DATE:",
                    "TO:",
                    "ATTN:",
                    "ATTENTION:",
                    "SUBJECT:",
                    "RE:",
                    "MINUTES OF MEETING",
                )
            )
            or _HEADER_DOC_NUM_START_RE.match(up)
        ):
            break
        cleaned = _strip_republic_suffix(ln.text)
        had_trailing_so = bool(_TRAILING_SO_LABEL_RE.search(cleaned))
        cleaned = strip_doc_number_from_issuer(cleaned)
        cleaned, cut_here = truncate_issuer_at_title_keywords(cleaned)
        cleaned = strip_doc_number_from_issuer(cleaned)
        cleaned_up = to_matching_upper(cleaned)
        if not cleaned_up:
            if cut_here or had_trailing_so:
                break
            continue
        if any(
            (cleaned_up == sh if sh == "VIET NAM" else sh in cleaned_up)
            for sh in stop_headers
        ):
            continue
        if cleaned_up.startswith(_TITLE_STOP_PREFIXES):
            break
        if cleaned_up.startswith(_NON_ISSUER_PREFIXES):
            continue
        if is_blacklisted_issuer(cleaned):
            if cut_here:
                break
            continue
        p1_top.append(
            LineSpan(
                page_number=ln.page_number,
                line_index=ln.line_index,
                text=cleaned,
                ascii_upper=cleaned_up,
                text_source=ln.text_source,
                ocr_confidence=ln.ocr_confidence,
                bbox=ln.bbox,
            )
        )
        if cut_here or had_trailing_so:
            break

    if not p1_top:
        src = layout.page_sources.get(1, TextSource.UNKNOWN)
        return FieldTrace(
            field_name="issuer_name",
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

    # Prefer direct issuing agency per Decree 30/2020/ND-CP when 2-level hierarchy appears:
    # Line 1 (+ optional locality line): governing agency (e.g. BO XAY DUNG, UBND TINH BAC NINH)
    # Line 2+: direct issuing subordinate unit (e.g. BAN QUAN LY DU AN DUONG SAT, SO..., CHI CUC...)
    subordinate_span: LineSpan | None = None
    if len(p1_top) >= 2:
        gov_end_idx = 0
        if (
            len(p1_top) >= 3
            and p1_top[0].ascii_upper.startswith(("UY BAN NHAN DAN", "UBND"))
            and _LOCALITY_CONTINUATION_RE.match(p1_top[1].ascii_upper)
        ):
            gov_end_idx = 1
        gov_up = p1_top[0].ascii_upper
        sub_idx = gov_end_idx + 1
        if _GOVERNING_AGENCY_RE.match(gov_up) and sub_idx < len(p1_top):
            cand_sub_up = p1_top[sub_idx].ascii_upper
            # Skip subordinate promotion when line 2 is merely a locality continuation of UBND (e.g. UBND + TINH BAC NINH)
            if not (
                gov_end_idx == 0
                and gov_up.startswith(("UY BAN NHAN DAN", "UBND", "HOI DONG NHAN DAN", "HDND"))
                and _LOCALITY_CONTINUATION_RE.match(cand_sub_up)
            ):
                is_subordinate = bool(_SUBORDINATE_ISSUER_RE.match(cand_sub_up))
                if not is_subordinate and gov_up.startswith(("BO ", "TONG CONG TY", "TAP DOAN", "TONG CUC")):
                    if not _LOCALITY_CONTINUATION_RE.match(cand_sub_up) and not cand_sub_up.startswith(
                        ("VAN TAI", "VA ", "DAU TU", "MOI TRUONG", "NONG THON", "CHINH PHU")
                    ):
                        is_subordinate = True
                if is_subordinate:
                    sub_lines = p1_top[sub_idx:]
                    joined_text = normalize_inline_whitespace(
                        " ".join(ln.text for ln in sub_lines if ln.text.strip())
                    )
                    joined_up = to_matching_upper(joined_text)
                    confs = [ln.ocr_confidence for ln in sub_lines if ln.ocr_confidence is not None]
                    subordinate_span = LineSpan(
                        page_number=sub_lines[0].page_number,
                        line_index=sub_lines[0].line_index,
                        text=joined_text,
                        ascii_upper=joined_up,
                        text_source=sub_lines[0].text_source,
                        ocr_confidence=(round(sum(confs) / len(confs), 4) if confs else None),
                        bbox=merge_bboxes(
                            [ln.bbox for ln in sub_lines if ln.bbox is not None],
                            page_width=sub_lines[0].page_width,
                            page_height=sub_lines[0].page_height,
                        ),
                        page_width=sub_lines[0].page_width,
                        page_height=sub_lines[0].page_height,
                    )

    direct_line = subordinate_span or p1_top[-1]
    combined_two = (
        f"{p1_top[-2].text} - {p1_top[-1].text}" if len(p1_top) >= 2 else p1_top[-1].text
    )

    best_canonical: str | None = None
    best_score = 0.0
    best_line = direct_line
    rule_name = "layout_header_left"

    dict_search_lines = [subordinate_span] if subordinate_span is not None else list(reversed(p1_top))
    for candidate_line in dict_search_lines:
        cand_up = candidate_line.ascii_upper
        for item in entries:
            canon = str(item["canonical_name"])
            aliases = [to_matching_upper(canon)] + [
                to_matching_upper(str(a)) for a in item.get("aliases", [])  # type: ignore[union-attr]
            ]
            for alias_up in aliases:
                if not alias_up:
                    continue
                if cand_up == alias_up:
                    score = 100.0
                else:
                    score = float(fuzz.ratio(cand_up, alias_up))
                if score > best_score:
                    best_score = score
                    best_canonical = canon
                    best_line = candidate_line
            if best_score == 100.0:
                break
        if best_score == 100.0:
            break

    tier = scorer.evaluate_fuzzy_tier(best_score)
    raw_val = normalize_inline_whitespace(best_line.text)
    result_bbox = best_line.bbox
    combined_is_umbrella_locality = False
    combined_is_multiline_org = False
    if subordinate_span is None and len(p1_top) >= 2:
        prev_up = p1_top[-2].ascii_upper
        last_up = p1_top[-1].ascii_upper
        if prev_up.startswith(("UY BAN NHAN DAN", "UBND", "HOI DONG NHAN DAN", "HDND", "BAN QUAN LY DU AN", "SO ", "PHONG ")) and (
            last_up.startswith(
                (
                    "TINH ",
                    "THANH PHO ",
                    "TP ",
                    "TP.",
                    "HUYEN ",
                    "QUAN ",
                    "THI XA ",
                    "TX ",
                    "TX.",
                    "XA ",
                    "PHUONG ",
                    "THI TRAN ",
                    "TT ",
                    "TT.",
                )
            )
        ):
            combined_is_umbrella_locality = True
        elif (
            prev_up in (
                "NGAN HANG TMCP",
                "NGAN HANG THUONG MAI CO PHAN",
                "NGAN HANG",
                "NH TMCP",
                "CONG TY CO PHAN",
                "CONG TY CP",
                "CONG TY TNHH",
                "CONG TY TRACH NHIEM HUU HAN",
                "CONG TY",
                "TONG CONG TY",
                "TAP DOAN",
                "LIEN DANH",
                "KHO BAC NHA NUOC",
            )
            or prev_up.startswith(("NGAN HANG TMCP ", "NGAN HANG THUONG MAI ", "CONG TY CO PHAN ", "CONG TY TNHH "))
        ) and not _SUBORDINATE_ISSUER_RE.match(last_up):
            # 2-line bank/corporate letterhead (e.g. "NGÂN HÀNG TMCP" + "VIỆT NAM THỊNH VƯỢNG")
            combined_is_multiline_org = True

    if tier == FuzzyMatchTier.STRONG and best_canonical is not None:
        normalized_val = best_canonical
        current_val = best_canonical
        rule_name = "dict_issuer_strong"
        dict_conf = best_score / 100.0
        rule_conf = 0.95
        struct_conf = 0.95
        soft_warn = False
    elif combined_is_multiline_org and tier == FuzzyMatchTier.REJECTED:
        combined_clean = normalize_inline_whitespace(f"{p1_top[-2].text} {p1_top[-1].text}")
        result_bbox = merge_bboxes(
            [b for b in (p1_top[-2].bbox, p1_top[-1].bbox) if b is not None],
            page_width=p1_top[-1].page_width,
            page_height=p1_top[-1].page_height,
        ) or best_line.bbox
        raw_val = combined_clean
        normalized_val = combined_clean
        current_val = combined_clean
        rule_name = "layout_header_two_line_org"
        dict_conf = 0.88
        rule_conf = 0.92
        struct_conf = 0.92
        soft_warn = False
    elif combined_is_umbrella_locality and tier == FuzzyMatchTier.REJECTED:
        combined_clean = f"{p1_top[-2].text} {p1_top[-1].text}".strip()
        standardized_combined = re.sub(r"\bUỶ BAN NHÂN DÂN\b", "ỦY BAN NHÂN DÂN", combined_clean)
        standardized_combined = re.sub(r"\bUỷ ban nhân dân\b", "Ủy ban nhân dân", standardized_combined)
        combined_up = to_matching_upper(combined_clean)
        result_bbox = merge_bboxes(
            [b for b in (p1_top[-2].bbox, p1_top[-1].bbox) if b is not None],
            page_width=p1_top[-1].page_width,
            page_height=p1_top[-1].page_height,
        ) or best_line.bbox
        dict_canon: str | None = None
        dict_score = 0.0
        for item in entries:
            canon = str(item["canonical_name"])
            aliases = [to_matching_upper(canon)] + [
                to_matching_upper(str(a)) for a in item.get("aliases", [])  # type: ignore[union-attr]
            ]
            for alias_up in aliases:
                if not alias_up:
                    continue
                sc = 100.0 if combined_up == alias_up else float(fuzz.ratio(combined_up, alias_up))
                if sc > dict_score:
                    dict_score = sc
                    dict_canon = canon
        if (
            dict_canon is not None
            and dict_score >= scorer.config.fuzzy_strong_min
            and p1_top[-1].ascii_upper.startswith(
                ("TINH ", "THANH PHO ", "TP ", "TP.", "HUYEN ", "QUAN ", "THI XA ", "XA ", "PHUONG ", "THI TRAN ")
            )
        ):
            raw_val = combined_clean
            normalized_val = dict_canon
            current_val = dict_canon
            rule_name = "dict_issuer_two_line_strong"
            dict_conf = dict_score / 100.0
        else:
            raw_val = combined_clean
            normalized_val = standardized_combined
            current_val = standardized_combined
            rule_name = "layout_header_two_line_agency"
            dict_conf = (
                0.90
                if p1_top[-1].ascii_upper.startswith(
                    ("TINH ", "THANH PHO ", "TP ", "TP.", "HUYEN ", "QUAN ", "THI XA ", "XA ", "PHUONG ", "THI TRAN ")
                )
                else 0.78
            )
        rule_conf = 0.92
        struct_conf = 0.92
        soft_warn = False
    elif tier == FuzzyMatchTier.SUGGESTION_REVIEW and best_canonical is not None:
        # 85-94: suggest canonical in normalized_value, keep raw in current_value or flag review
        normalized_val = best_canonical
        current_val = raw_val
        rule_name = "dict_issuer_fuzzy_suggest"
        dict_conf = best_score / 100.0
        rule_conf = 0.78
        struct_conf = 0.85
        soft_warn = True
    elif subordinate_span is not None:
        normalized_val = raw_val
        current_val = raw_val
        rule_name = "decree30_subordinate_issuer"
        dict_conf = 0.85 if len(raw_val) >= 6 else 0.50
        rule_conf = 0.90 if len(raw_val) >= 6 else 0.60
        struct_conf = 0.92
        soft_warn = False
    else:
        # < 85: do NOT auto-assign dictionary match; preserve raw extracted agency text
        normalized_val = raw_val
        current_val = raw_val
        rule_name = "layout_header_raw_only"
        dict_conf = 0.55 if len(raw_val) >= 5 else 0.30
        rule_conf = 0.78 if len(raw_val) >= 5 else 0.40
        struct_conf = 0.85
        soft_warn = True

    if is_blacklisted_issuer(current_val):
        src = best_line.text_source
        return FieldTrace(
            field_name="issuer_name",
            raw_extracted_value=None,
            normalized_value=None,
            current_value=None,
            source_page=best_line.page_number,
            confidence_score=0.0,
            confidence_breakdown=scorer.build_breakdown(
                text_source=src,
                ocr_confidence=None,
                structure_confidence=0.0,
                rule_confidence=0.0,
                dictionary_fuzzy_confidence=0.0,
            ),
            extraction_method=ExtractionMethod.LAYOUT_ZONE,
            extraction_rule="issuer_rejected_blacklist",
            text_source=src,
            review_status=ReviewStatus.REVIEW_REQUIRED,
        )

    canonical_clean = normalize_issuer_name(current_val, custom_issuers=custom_issuers)
    if canonical_clean is not None:
        if canonical_clean != current_val and canonical_clean in _BARE_CITY_ISSUER_MAP.values():
            dict_conf = max(dict_conf, 0.94)
            rule_conf = max(rule_conf, 0.90)
            soft_warn = False
        current_val = canonical_clean
        normalized_val = canonical_clean

    breakdown = scorer.build_breakdown(
        text_source=best_line.text_source,
        ocr_confidence=best_line.ocr_confidence,
        structure_confidence=struct_conf,
        rule_confidence=rule_conf,
        dictionary_fuzzy_confidence=dict_conf,
    )
    status = scorer.classify_confidence(
        breakdown.combined_confidence,
        has_soft_warning=soft_warn,
    )

    return FieldTrace(
        field_name="issuer_name",
        raw_extracted_value=raw_val if len(p1_top) == 1 or tier != FuzzyMatchTier.REJECTED else combined_two if best_score < 50 and not combined_is_umbrella_locality else raw_val,
        normalized_value=normalized_val,
        current_value=current_val,
        source_page=best_line.page_number,
        bbox=result_bbox,
        confidence_score=breakdown.combined_confidence,
        confidence_breakdown=breakdown,
        extraction_method=ExtractionMethod.DICTIONARY if tier != FuzzyMatchTier.REJECTED else ExtractionMethod.LAYOUT_ZONE,
        extraction_rule=rule_name,
        text_source=best_line.text_source,
        review_status=status,
    )
