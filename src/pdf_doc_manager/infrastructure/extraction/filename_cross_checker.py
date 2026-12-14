"""Cross-check & backfill issue date / handwritten document number from archival file names (v1.3.1).

Supported archival patterns (Vietnamese administrative & railway project archive conventions):
  - ``[LoạiVB] [Số]-[KýHiệu]...`` e.g. ``VB 1322-DS-QLXD...`` -> ``1322/ĐS-QLXD``,
    ``VB 1405-BQLDADS-A3...`` -> ``1405/BQLDAĐS-A3``, ``QD 4498-QD-UBND...`` -> ``4498/QĐ-UBND``
  - ``YYYY-MM-DD [Số VB] [Cơ quan] [Trích yếu].pdf`` e.g. ``2024-11-05 429 QĐ-BQLDADS Phe duyet ...pdf``
  - ``YYYY-MM-DD_[LoạiVB]_[Số]-[KýHiệu]_...pdf``
  - ``YYYYMMDD-...`` (date only), e.g. ``20251202-UBND-BN- don doc tien do.pdf``
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, FieldTrace
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    compact_doc_number_separators,
    extract_standard_code,
    is_compact_date_digits,
    is_standard_code,
    is_valid_doc_number_structure,
    normalize_doc_number,
    split_leading_compact_date,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper

_ISO_PREFIX_RE = re.compile(
    r"^\s*((?:19|20)\d{2})[-._](0[1-9]|1[0-2])[-._](0[1-9]|[12]\d|3[01])(?!\d)[\s_\-\.]*(.*)$"
)
_LEADING_INDEX_RE = re.compile(r"^\s*\d{1,3}\.\s+")

# Type-prefixed archival names: "VB 1322-DS-QLXD...", "VB 1405-BQLDADS-A3...", "QD 4498-QD-UBND..."
_DOC_TYPE_PREFIX_RE = re.compile(
    r"^(VB|CV|QĐ|QD|TB|TTr|TTR|TT|BC|BB|GM|KH|HĐ|HD|NQ|CT|CĐ|CD|PA|ĐA|DA|KL|GP)"
    r"(?:[\s_\-]+(?:s[ốoó]\s*[:\.]?\s*)?|\s*[:\.]\s*)"
    r"(\d{1,5})(?:\s+|[-_/]|(?=[A-ZĐa-zđ]))+"
    r"([A-ZĐa-zđ]{2,16}(?:-[A-ZĐa-zđ0-9\.]{1,18}){0,4})",
    re.IGNORECASE,
)

# Direct or middle number + code:
# "429 QĐ-BQLDADS ...", "1322-DS-QLXD", "BDS-1704bqlda-da5...", "BDS-GM-4476bqlda-vp...", "665BQLDA-DA5..."
_MID_OR_HEAD_NUMBER_CODE_RE = re.compile(
    r"^(?P<tags>(?:[A-ZĐ]{2,12}[\s_\-]+){0,3})?"
    r"(?:S[ốoó]\s*[:\.]?\s*)?"
    r"(?P<num>\d{1,5})(?P<sep>\s+|[-_]+|(?=[A-ZĐa-zđ]))"
    r"(?P<code>[A-ZĐa-zđ]{2,16}(?:-[A-ZĐa-zđ0-9\.]{1,18}){0,4})",
    re.IGNORECASE,
)

# Agency (and optional doc-type) before bare number after a date prefix:
# "261117-BXD-1900...", "261117-BXD-QD-1900...", "261117-BDS-BXD-1900..."
_AGENCY_BEFORE_NUMBER_RE = re.compile(
    r"^(?P<pre>(?:[A-ZĐ]{2,12}[\s_\-]+){1,3})"
    r"(?P<num>\d{1,5})(?:[_-]?signed)?(?=$|[\s_\-\.])",
    re.IGNORECASE,
)

_PRESERVED_MIXED_CASE_CODES: frozenset[str] = frozenset({"TTr", "TTg", "CTr", "MoM"})

_NARRATIVE_FILENAME_WORDS: frozenset[str] = frozenset(
    {
        "VV",
        "V",
        "VE",
        "VIEC",
        "GUI",
        "BAO",
        "CAO",
        "DON",
        "DOC",
        "DE",
        "NGHI",
        "PHE",
        "DUYET",
        "TRINH",
        "XIN",
        "KIEN",
        "THOA",
        "THUAN",
        "CHAP",
        "THANH",
        "TOAN",
        "GOI",
        "THAU",
        "HOP",
        "GIAO",
        "TIEN",
        "KET",
        "QUA",
        "KIEM",
        "TRA",
        "GOP",
        "PHUONG",
        "TRIEN",
        "KHAI",
        "THUC",
        "HIEN",
        "MAT",
        "BANG",
        "TINH",
        "HINH",
        "BOI",
        "THUONG",
        "THIET",
        "CAU",
        "DUONG",
        "NGAY",
        "THANG",
        "NAM",
        "SIGNED",
        "SCAN",
        "FINAL",
        "DRAFT",
        "DINH",
        "KEM",
    }
)

_ROUTING_ONLY_TAGS: frozenset[str] = frozenset({"BDS", "CL", "GPMB", "VB", "CV"})

_SUFFIX_CODE_TO_DOC_TYPE: dict[str, str] = {
    "VB": "Công văn",
    "QĐ": "Quyết định",
    "QD": "Quyết định",
    "TTR": "Tờ trình",
    "TT": "Tờ trình",
    "TB": "Thông báo",
    "BC": "Báo cáo",
    "CV": "Công văn",
    "GM": "Giấy mời",
    "KH": "Kế hoạch",
    "BB": "Biên bản",
    "HĐ": "Hợp đồng",
    "HD": "Hợp đồng",
    "CĐ": "Công điện",
    "CD": "Công điện",
    "NQ": "Nghị quyết",
    "CT": "Chỉ thị",
    "KL": "Kết luận",
    "PA": "Phương án",
    "GP": "Giấy phép",
}

# Unambiguous Vietnamese administrative/railway abbreviations that lose 'Đ' in ASCII filenames
_UNACCENTED_SEGMENT_DIACRITICS: dict[str, str] = {
    "QD": "QĐ",
    "DS": "ĐS",
    "BQLDADS": "BQLDAĐS",
    "CDSVN": "CĐSVN",
    "DSVN": "ĐSVN",
    "CDBVN": "CĐBVN",
    "DBVN": "ĐBVN",
    "CQLDTXD": "CQLĐTXD",
    "HDND": "HĐND",
    "TTPTQD": "TTPTQĐ",
    "PTQD": "PTQĐ",
}


def restore_vn_doc_code_diacritics(
    raw_code: str,
    *,
    type_prefix: str | None = None,
) -> str:
    """Restore standard Vietnamese 'Đ' in unaccented filename doc-number suffixes.

    Examples:
      - ``DS-QLXD`` -> ``ĐS-QLXD``
      - ``BQLDADS-A3`` -> ``BQLDAĐS-A3``
      - ``QD-UBND`` -> ``QĐ-UBND``
    """
    segments = [seg.strip() for seg in (raw_code or "").strip().split("-") if seg.strip()]
    if not segments:
        return raw_code
    t_up = (type_prefix or "").strip().upper()
    out: list[str] = []
    for idx, seg in enumerate(segments):
        up = seg.upper()
        mapped = _UNACCENTED_SEGMENT_DIACRITICS.get(up)
        if mapped is not None:
            out.append(mapped)
        elif idx == 0 and up == "CD" and t_up in ("CD", "CĐ", ""):
            out.append("CĐ")
        elif idx == 0 and up == "HD" and t_up in ("HD", "HĐ"):
            out.append("HĐ")
        elif up == "ND" and idx + 1 < len(segments) and segments[idx + 1].upper() == "CP":
            out.append("NĐ")
        elif seg in _PRESERVED_MIXED_CASE_CODES:
            out.append(seg)
        else:
            out.append(up if (seg.isupper() or seg.islower() or t_up) else seg)
    return "-".join(out)


def _is_narrative_segment(seg: str) -> bool:
    """Return True if `seg` is a human-readable Vietnamese/English title word rather than a doc symbol."""
    if not seg:
        return True
    # Vietnamese vowel diacritics (excluding Đ/đ) never appear in Decree-30 symbol codes
    if any(ord(ch) > 127 and ch not in ("Đ", "đ") for ch in seg):
        return True
    up = seg.upper()
    if up in _NARRATIVE_FILENAME_WORDS:
        return True
    # Title-Case words like "Gui", "Phe", "Bao", "Trinh" (except TTr/TTg/CTr/MoM) mark start of summary
    if (
        seg not in _PRESERVED_MIXED_CASE_CODES
        and len(seg) >= 3
        and seg[0].isupper()
        and seg[1:].isalpha()
        and seg[1:].islower()
    ):
        return True
    return False


def _clean_code_segments(raw_code: str) -> list[str]:
    """Extract clean symbol segments, stripping glued `signed` and stopping before narrative words."""
    kept: list[str] = []
    for raw_seg in (raw_code or "").strip().split("-"):
        seg = raw_seg.strip(" ._")
        if not seg:
            break
        if len(seg) > 6 and seg.lower().endswith("signed"):
            seg = re.sub(r"(?i)[_-]?signed$", "", seg).strip(" ._")
        if not seg or _is_narrative_segment(seg):
            break
        kept.append(seg)
    return kept


def _extract_doc_type_hint_from_tags(tags_raw: str | None) -> str | None:
    if not tags_raw:
        return None
    for tok in re.split(r"[\s_\-]+", tags_raw.strip()):
        if not tok:
            continue
        mapped = _SUFFIX_CODE_TO_DOC_TYPE.get(tok.upper())
        if mapped and tok.upper() not in ("VB", "CV"):
            return mapped
    return None


@dataclass(frozen=True, slots=True)
class FilenameMetadata:
    """Metadata hints parsed from an archival file name."""

    issue_date: str | None = None
    issue_date_raw: str | None = None
    doc_number: str | None = None
    doc_type_hint: str | None = None
    style: str = "none"


def _format_number_part(num_str: str) -> str:
    stripped = num_str.strip()
    if len(stripped) <= 2:
        return str(int(stripped)) if not stripped.startswith("0") else stripped
    return str(int(stripped))


def parse_filename_metadata(file_name: str | Path | None) -> FilenameMetadata:
    """Parse archival names (`[LoạiVB] [Số]-[KýHiệu]...`, `YYYY-MM-DD ...`, `YYYYMMDD-...`, `YYMMDD-...`)."""
    name = unicodedata.normalize("NFC", Path(str(file_name or "")).name)
    stem = re.sub(r"\.(?:pdf|docx?)$", "", name, flags=re.IGNORECASE).strip()
    if not stem:
        return FilenameMetadata()

    cleaned_stem = _LEADING_INDEX_RE.sub("", stem).strip()
    if not cleaned_stem:
        return FilenameMetadata()

    iso_date: str | None = None
    raw_date: str | None = None
    style = "none"
    rest = cleaned_stem

    m_iso = _ISO_PREFIX_RE.match(cleaned_stem)
    if m_iso:
        style = "iso"
        y, mo, d, rest = (
            int(m_iso.group(1)),
            int(m_iso.group(2)),
            int(m_iso.group(3)),
            m_iso.group(4),
        )
        try:
            iso_date = date(y, mo, d).isoformat()
            raw_date = f"{d:02d}/{mo:02d}/{y}"
        except ValueError:
            return FilenameMetadata()
    else:
        comp_iso, comp_raw, comp_rest = split_leading_compact_date(cleaned_stem)
        if comp_iso is not None:
            style = "compact"
            iso_date = comp_iso
            raw_date = comp_raw
            rest = comp_rest

    tail = rest.strip()
    doc_number: str | None = None
    doc_type_hint: str | None = None

    # 0. Technical standard / norm filenames (e.g. "TB 10001-2016 Quy pham...", "VB_24 TB 10035 2018.pdf", "1_TB 10001-2016...", "TCVN 11823-2017...")
    # Must run BEFORE _DOC_TYPE_PREFIX_RE so "TB 10001-2016" is never misread as "10001/2016" (Thông báo) or "1/TB".
    if tail:
        tail_no_idx = re.sub(
            r"^(?:(?:VB|CV|HS|TC)[\s_\-]+)?\d{1,4}[\s_\-\.]+(?=[A-Za-z])",
            "",
            tail,
            flags=re.IGNORECASE,
        ).strip()
        std_cand = extract_standard_code(tail_no_idx[:48])
        if std_cand:
            # Verify the standard code actually starts at/near the head of the filename (not buried in a letter subject)
            head_norm = re.sub(r"[\s_\-]+", "", tail_no_idx[:24]).upper()
            std_norm = re.sub(r"[\s_\-]+", "", std_cand).upper()
            if head_norm.startswith(std_norm[: min(6, len(std_norm))]):
                doc_number = std_cand
                doc_type_hint = "Quy chuẩn" if std_cand.upper().startswith("QCVN") else "Tiêu chuẩn"
                style = "standard_code"

    # 1. Explicit [LoạiVB] [Số]-[KýHiệu]... (standalone or after ISO/YYYYMMDD/YYMMDD date)
    mt = _DOC_TYPE_PREFIX_RE.match(tail) if doc_number is None else None
    if mt:
        type_tok, num_part, raw_code_part = mt.group(1), mt.group(2), mt.group(3)
        segs = _clean_code_segments(raw_code_part)
        if segs and not is_compact_date_digits(num_part):
            code_part = "-".join(segs)
            restored_code = restore_vn_doc_code_diacritics(code_part, type_prefix=type_tok)
            candidate = f"{_format_number_part(num_part)}/{restored_code}"
            valid, score = is_valid_doc_number_structure(candidate)
            if valid and score >= 0.80:
                doc_number = compact_doc_number_separators(candidate)
                doc_type_hint = _SUFFIX_CODE_TO_DOC_TYPE.get(type_tok.upper())
                if style == "none":
                    style = "type_prefixed"

    # 2. Direct or middle [OptionalTags] [Số][glued or -/ ] [KýHiệu-PhòngBan]
    #    Handles "260518-BDS-1704bqlda-da5...", "20251217-BDS-GM-4476bqlda-vp...",
    #    "2024-11-05 429 QĐ-BQLDADS...", "665BQLDA-DA5_CL.pdf"
    if doc_number is None and tail:
        mn = _MID_OR_HEAD_NUMBER_CODE_RE.match(tail)
        if mn:
            tags_raw = mn.group("tags") or ""
            num_part = mn.group("num")
            sep_part = mn.group("sep") or ""
            raw_code_part = mn.group("code")
            tag_tokens = [t for t in re.split(r"[\s_\-]+", tags_raw.strip()) if t]
            tags_ok = all(not _is_narrative_segment(t) for t in tag_tokens)
            segs = _clean_code_segments(raw_code_part)
            glued = sep_part == ""
            # Require >=2 hyphenated segments (e.g. BQLDA-DA5, QĐ-BQLDADS), OR glued code (e.g. 1900bxd)
            if (
                tags_ok
                and not is_compact_date_digits(num_part)
                and (len(segs) >= 2 or (len(segs) == 1 and glued))
            ):
                code_part = "-".join(segs)
                hint_from_tags = _extract_doc_type_hint_from_tags(tags_raw)
                # Preserve exact mixed/unrestored ASCII on plain ISO filenames when 'Đ' is already present
                if "Đ" in code_part.upper():
                    formatted_code = "-".join(
                        s if s in _PRESERVED_MIXED_CASE_CODES else (s.upper() if s.islower() else s)
                        for s in segs
                    )
                elif style == "iso" and not tags_raw and not any(s.islower() for s in segs):
                    formatted_code = code_part
                else:
                    formatted_code = restore_vn_doc_code_diacritics(code_part)
                candidate = f"{_format_number_part(num_part)}/{formatted_code}"
                valid, score = is_valid_doc_number_structure(candidate)
                if valid and score >= 0.84:
                    doc_number = compact_doc_number_separators(candidate)
                    doc_type_hint = hint_from_tags
                    if style == "none":
                        style = "number_code"

    # 3. Agency (and optional doc-type) before bare number after date prefix:
    #    e.g. "261117-BXD-1900..." -> "1900/BXD", "261117-BXD-QD-1900..." -> "1900/QĐ-BXD"
    if doc_number is None and style != "none" and tail:
        ma = _AGENCY_BEFORE_NUMBER_RE.match(tail)
        if ma:
            pre_tokens = [t for t in re.split(r"[\s_\-]+", ma.group("pre").strip()) if t]
            num_part = ma.group("num")
            if (
                pre_tokens
                and not is_compact_date_digits(num_part)
                and all(not _is_narrative_segment(t) for t in pre_tokens)
            ):
                # Strip pure routing tags (like BDS-) when followed by a real agency code
                agency_tokens = list(pre_tokens)
                while len(agency_tokens) > 1 and agency_tokens[0].upper() in _ROUTING_ONLY_TAGS:
                    agency_tokens.pop(0)

                type_hint: str | None = None
                if (
                    len(agency_tokens) >= 2
                    and agency_tokens[-1].upper() in _SUFFIX_CODE_TO_DOC_TYPE
                    and agency_tokens[-1].upper() not in ("VB", "CV")
                ):
                    dtype_tok = agency_tokens[-1]
                    ag_tok = agency_tokens[-2]
                    type_hint = _SUFFIX_CODE_TO_DOC_TYPE.get(dtype_tok.upper())
                    built_code = restore_vn_doc_code_diacritics(
                        f"{dtype_tok.upper()}-{ag_tok.upper()}",
                        type_prefix=dtype_tok,
                    )
                elif (
                    len(agency_tokens) >= 2
                    and agency_tokens[0].upper() in _SUFFIX_CODE_TO_DOC_TYPE
                    and agency_tokens[0].upper() not in ("VB", "CV")
                ):
                    dtype_tok = agency_tokens[0]
                    ag_tok = agency_tokens[1]
                    type_hint = _SUFFIX_CODE_TO_DOC_TYPE.get(dtype_tok.upper())
                    built_code = restore_vn_doc_code_diacritics(
                        f"{dtype_tok.upper()}-{ag_tok.upper()}",
                        type_prefix=dtype_tok,
                    )
                else:
                    ag_tok = agency_tokens[-1]
                    built_code = restore_vn_doc_code_diacritics(ag_tok.upper())

                candidate = f"{_format_number_part(num_part)}/{built_code}"
                valid, score = is_valid_doc_number_structure(candidate)
                if valid and score >= 0.80:
                    doc_number = compact_doc_number_separators(candidate)
                    doc_type_hint = type_hint

    if iso_date is None and doc_number is None:
        return FilenameMetadata()

    return FilenameMetadata(
        issue_date=iso_date,
        issue_date_raw=raw_date,
        doc_number=doc_number,
        doc_type_hint=doc_type_hint,
        style=style,
    )


def _trace(
    field_name: str,
    *,
    raw: str,
    normalized: str,
    current: str,
    rule: str,
    scorer: ConfidenceScorer,
) -> FieldTrace:
    bd = scorer.build_breakdown(
        text_source=TextSource.UNKNOWN,
        ocr_confidence=None,
        structure_confidence=0.94,
        rule_confidence=0.95,
        dictionary_fuzzy_confidence=0.92,
    )
    return FieldTrace(
        field_name=field_name,
        raw_extracted_value=raw,
        normalized_value=normalized,
        current_value=current,
        source_page=1,
        confidence_score=bd.combined_confidence,
        confidence_breakdown=bd,
        extraction_method=ExtractionMethod.PATH_RULE,
        extraction_rule=rule,
        text_source=TextSource.UNKNOWN,
        review_status=ReviewStatus.AUTO_VERIFIED,
    )


def _split_num_and_suffix(doc_num: str | None) -> tuple[str, str]:
    if not doc_num or "/" not in doc_num:
        return (doc_num or "").strip(), ""
    left, right = doc_num.split("/", 1)
    return left.strip(), right.strip()


def _fold_doc_suffix(suffix: str | None) -> str:
    if not suffix:
        return ""
    folded = to_matching_upper(suffix)
    return re.sub(r"[^A-Z0-9\-\./]", "", folded)


def _count_vn_marks(text: str) -> int:
    return sum(1 for ch in (text or "") if ord(ch) > 127)


def apply_filename_cross_check(
    result: ExtractionResult,
    file_name: str | Path | None,
    *,
    locked_fields: set[str] | frozenset[str] | None = None,
    scorer: ConfidenceScorer | None = None,
) -> tuple[ExtractionResult, list[str]]:
    """Backfill/reconcile issue_date and blurry handwritten doc_number against the archival file name.

    Returns `(result, changed_fields)`; never touches locked fields or non-administrative results.
    """
    changed: list[str] = []
    if result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
        return result, changed
    meta = parse_filename_metadata(file_name)
    if meta.issue_date is None and meta.doc_number is None:
        return result, changed
    locked = set(locked_fields or ())
    scorer = scorer or ConfidenceScorer()

    if meta.issue_date and not result.issue_date and "issue_date" not in locked:
        result.issue_date = meta.issue_date
        result.issue_date_raw = meta.issue_date_raw
        result.field_traces["issue_date"] = _trace(
            "issue_date",
            raw=meta.issue_date_raw or meta.issue_date,
            normalized=meta.issue_date,
            current=meta.issue_date,
            rule=f"filename_issue_date({meta.style})",
            scorer=scorer,
        )
        changed.append("issue_date")

    # Guard against any 6/8-digit YYMMDD/YYYYMMDD date prefix accidentally glued onto result.doc_number
    if result.doc_number and "doc_number" not in locked and not meta.doc_number:
        cur_num_only, _ = _split_num_and_suffix(result.doc_number)
        if cur_num_only.isdigit() and is_compact_date_digits(cur_num_only):
            cleaned_num = compact_doc_number_separators(result.doc_number)
            if cleaned_num:
                result.doc_number = cleaned_num
                result.doc_number_normalized = normalize_doc_number(cleaned_num)
            else:
                result.doc_number = None
                result.doc_number_normalized = None
                result.field_traces.pop("doc_number", None)
            changed.append("doc_number")

    if meta.doc_number and "doc_number" not in locked:
        fn_disp = meta.doc_number
        fn_norm = normalize_doc_number(fn_disp)
        fn_num, fn_suffix = _split_num_and_suffix(fn_disp)
        fn_suffix_fold = _fold_doc_suffix(fn_suffix)

        cur_disp = result.doc_number
        cur_norm = result.doc_number_normalized or (
            normalize_doc_number(cur_disp) if cur_disp else None
        )
        cur_num, cur_suffix = _split_num_and_suffix(cur_disp or cur_norm)
        cur_suffix_fold = _fold_doc_suffix(cur_suffix)

        new_disp: str | None = None
        rule_used = "filename_doc_number"

        # Never overwrite a valid extracted standard code (e.g. "TB 10001-2016") with a non-standard filename guess (e.g. "1/TB")
        if cur_disp and is_standard_code(cur_disp) and meta.style != "standard_code":
            new_disp = None
        elif not cur_norm:
            new_disp = fn_disp
        elif meta.style == "standard_code":
            if not (cur_disp and is_standard_code(cur_disp)):
                new_disp = fn_disp
                rule_used = "filename_standard_code"
        elif cur_num != fn_num:
            # Handwritten number mismatch! Check if OCR/AI read matching (or more specific) suffix
            if cur_suffix_fold and fn_suffix_fold and (
                cur_suffix_fold == fn_suffix_fold
                or cur_suffix_fold.startswith(fn_suffix_fold + "-")
            ):
                if cur_suffix_fold == fn_suffix_fold:
                    chosen_suffix = (
                        cur_suffix
                        if _count_vn_marks(cur_suffix) > _count_vn_marks(fn_suffix)
                        else fn_suffix
                    )
                else:
                    # Preserve extra sub-department tail while keeping Đ from filename prefix if needed
                    chosen_suffix = cur_suffix
                    if _count_vn_marks(fn_suffix) > _count_vn_marks(cur_suffix[: len(fn_suffix)]):
                        chosen_suffix = fn_suffix + cur_suffix[len(fn_suffix) :]
                new_disp = compact_doc_number_separators(f"{fn_num}/{chosen_suffix}")
                rule_used = "filename_handwritten_number_fix"
            else:
                new_disp = fn_disp
        elif (
            cur_suffix_fold == fn_suffix_fold
            and _count_vn_marks(fn_suffix) > _count_vn_marks(cur_suffix)
        ):
            # Same numeric prefix, upgrade ASCII OCR suffix (e.g. 1322/DS-QLXD -> 1322/ĐS-QLXD)
            new_disp = fn_disp
            rule_used = "filename_doc_number_diacritic_fix"

        if new_disp is not None:
            new_norm = normalize_doc_number(new_disp)
            result.doc_number = new_disp
            result.doc_number_normalized = new_norm
            result.field_traces["doc_number"] = _trace(
                "doc_number",
                raw=cur_disp or new_disp,
                normalized=new_norm,
                current=new_disp,
                rule=rule_used,
                scorer=scorer,
            )
            changed.append("doc_number")

        if not result.doc_type and "doc_type" not in locked:
            eff_norm = result.doc_number_normalized or fn_norm
            code = eff_norm.split("/", 1)[-1].split("-", 1)[0].upper()
            mapped = _SUFFIX_CODE_TO_DOC_TYPE.get(code) or meta.doc_type_hint
            if mapped:
                result.doc_type = mapped
                result.field_traces["doc_type"] = _trace(
                    "doc_type",
                    raw=mapped,
                    normalized=mapped,
                    current=mapped,
                    rule="filename_doc_number_suffix",
                    scorer=scorer,
                )
                changed.append("doc_type")
    return result, changed
