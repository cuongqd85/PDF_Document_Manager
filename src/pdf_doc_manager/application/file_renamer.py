"""Standardized administrative & engineering file renamer and Ban QLDA archive filer (v1.1.0).

Supports customizable naming tokens (`[Ngày]`, `[Loại VB]`, `[Số hiệu]`, `[Cơ quan]`, `[Trích yếu]`)
and 3 save modes:
  1. `IN_PLACE`: Rename directly in the original folder (updating SQLite + FTS5 + AuditLog).
  2. `COPY_TO_FOLDER`: Copy & rename to a target folder (original files untouched).
  3. `ARCHIVE_BAN_QLDA`: Copy or Move into standard Ban QLDA archive subfolders:
     `01_Phap_ly`, `02_Thiet_ke_Du_toan`, `03_Dau_thau_Hop_dong`,
     `04_Thi_cong_QLCL`, `05_Thanh_quyet_toan`, `06_GPMB`.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

from pdf_doc_manager.config import AutoRenameConfig
from pdf_doc_manager.constants import (
    ALL_RENAME_TOKENS,
    BAN_QLDA_ARCHIVE_FOLDERS,
    DEFAULT_RENAME_TOKENS,
    META_EXTRACTED_SHA256_KEY,
    META_PIPELINE_VERSION_KEY,
    RENAME_DATE_FMT_DOT,
    RENAME_DATE_FMT_ISO,
    RENAME_DATE_FMT_YYMMDD,
    RENAME_DATE_FMT_YYYYMMDD,
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
    SAVE_MODE_ARCHIVE_BAN_QLDA,
    SAVE_MODE_COPY_TO_FOLDER,
    SAVE_MODE_IN_PLACE,
    SUPPORTED_RENAME_DATE_FORMATS,
    SUPPORTED_RENAME_SEPARATORS,
)
from pdf_doc_manager.domain.models import ExtractionResult
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    extract_standard_code,
    format_standard_code_for_filename,
    is_standard_code,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    detect_document_language,
    strip_accents,
    to_matching_upper,
)
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    strip_windows_long_path_prefix,
    to_windows_long_path,
)

# Matches both legacy ISO (`2026-07-22_CV_...`) and compact Option A (`260722_CV_...`, `20260722_...`, `26.07.22_...`).
# Deliberately EXCLUDES placeholder `0000-00-00` from valid standardized filenames so legacy
# `0000-00-00_PLHD_...` / `0000-00-00_BB_...` files stay flagged as needing rename/re-extraction.
_STANDARD_DATE_PREFIX_VALID = (
    r"(?:"
    r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12]\d|3[01])"
    r")"
)
_STANDARD_DATE_PREFIX = (
    r"(?:"
    r"(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])|"
    r"0000-00-00|"
    r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])|"
    r"\d{2}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12]\d|3[01])"
    r")"
)
_DESIGN_STAGE_PREFIXES_RE = r"(?:HSTKKT|TKBVTC|TKCS|HSTK|BCNCKT|BCNCTKT|BCKTKT|BCKS|KS|CDKT|BV|BT|DT|BANG|BTH)"
_GENERIC_FALLBACK_VAN_BAN_RE = re.compile(
    r"(?:^|[_\-\s])Van[_\-\s]ban(?:\s*\([A-Z\-]+\))?\.(?:pdf|docx?)$",
    re.IGNORECASE,
)
_CONSULTANT_ARCHIVE_CODE_RE = re.compile(
    r"^(?:\d{2,4}-[A-Za-z]{2,8}-\d{2,5}(?:-[A-Za-z0-9\.]{1,8})*|"
    r"[A-Za-z]{3,8}-\d{2,5}(?:-[A-Za-z0-9\.]{1,8})+|"
    r"[A-Za-z]{3,8}\d{1,4}-\d{1,5}(?:-[A-Za-z0-9\.]{1,8})*)$",
    re.IGNORECASE,
)
_LEGACY_KHONGSO_RE = re.compile(r"(?:^|[_\-\s\.])KhongSo(?=$|[_\-\s\.])", re.IGNORECASE)
_LEGACY_PVB_EMBEDDED_RE = re.compile(r"(?:[_\-]PVB(?:[_\-\.]|$))", re.IGNORECASE)
_LEGACY_DATED_DESIGN_RE = re.compile(
    rf"^{_STANDARD_DATE_PREFIX_VALID}[_ ](?:HSTK|HSTKKT|TKKT|TKBVTC|TKCS|BCKS|KS|BCNCKT|BCNCTKT|BCKTKT|BV|CDKT|BT|DT|HS)[_ ]",
    re.IGNORECASE,
)
_LEGACY_UNOPTIMIZED_DESIGN_STEM_RE = re.compile(
    r"^(?:HSTK|BV)[_ ](?:Ho[\-_ ]so[\-_ ]thiet[\-_ ]ke|Thiet[\-_ ]ke[\-_ ](?:ky[\-_ ]thuat|ban[\-_ ]ve[\-_ ]thi[\-_ ]cong|co[\-_ ]so)|"
    r"Buoc[\-_ ]thiet[\-_ ]ke|Quyen[\-_ ])",
    re.IGNORECASE,
)
_STANDARD_FILENAME_RE = re.compile(
    rf"^(?:{_STANDARD_DATE_PREFIX_VALID}_[A-Za-z0-9\-\.]{{1,40}}_[A-Za-z0-9][A-Za-z0-9\-\. _]*\.(?:pdf|docx?)|"
    rf"{_STANDARD_DATE_PREFIX_VALID} (?:[A-Z]{{2,6}} )?\d{{1,6}}-[A-Z0-9\-\.]{{2,30}} [A-Z][A-Za-z0-9\- ]+\.(?:pdf|docx?)|"
    rf"(?:PLHD|HD)_[A-Za-z0-9\-\.]{{1,40}}_[A-Za-z0-9][A-Za-z0-9\-\. _]*\.(?:pdf|docx?)|"
    rf"{_DESIGN_STAGE_PREFIXES_RE}_[A-Za-z0-9][A-Za-z0-9\-\. ]*(?:_[A-Za-z0-9][A-Za-z0-9\-\. ]*)*(?: \((?:TQ-VN|EN-VN|TQ-EN|TQ|VN|EN|JP|KR|FR|DE|RU)\))?\.(?:pdf|docx?)|"
    rf"{_DESIGN_STAGE_PREFIXES_RE} [A-Za-z0-9][A-Za-z0-9\- ]+\.(?:pdf|docx?)|"
    rf"(?:TC|QC|QCVN) [A-Z][A-Za-z0-9\- ]+ \((?:TQ-VN|EN-VN|TQ-EN|TQ|VN|EN|JP|KR|FR|DE|RU)\)\.(?:pdf|docx?))$",
)

_STANDARD_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "TIEU CHUAN",
        "TIEU CHUAN KY THUAT",
        "TIEU CHUAN QUOC GIA",
        "TIEU CHUAN CONG NGHIEP",
        "TIEU CHUAN / QUY CHUAN",
        "QUY CHUAN / TIEU CHUAN",
        "QUY CHUAN",
        "QUY CHUAN KY THUAT",
        "QUY PHAM",
        "STANDARD",
        "TECHNICAL STANDARD",
    }
)
_STANDARD_TITLE_CUE_RE = re.compile(
    r"^(?:QUY\s+PHAM\s+(?:THIET\s+KE|THI\s+CONG|NGHIEM\s+THU|KHAO\s+SAT)|"
    r"TIEU\s+CHUAN\s+(?:QUOC\s+GIA|CONG\s+NGHIEP|KY\s+THUAT|CO\s+SO|NGANH)|"
    r"QUY\s+CHUAN\s+(?:KY\s+THUAT|QUOC\s+GIA)|"
    r"CODE\s+FOR\s+(?:DESIGN|CONSTRUCTION|ACCEPTANCE|INVESTIGATION|SURVEY)\b|"
    r"STANDARD\s+FOR\s+(?:DESIGN|CONSTRUCTION|ACCEPTANCE|QUALITY|TESTING)\b|"
    r"TECHNICAL\s+CODE\s+FOR\b|"
    r"DESIGN\s+SPECIFICATION\s+FOR\b)",
    re.IGNORECASE,
)
_STANDARD_CJK_CUE_RE = re.compile(
    r"(?:中华人民共和国(?:行业|国家)标准|企业标准|设计规范|施工规范|验收标准|技术规范|暂行规定|技术条件)"
)
_TABLE_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BANG BIEU",
        "BANG TONG HOP",
        "BIEU BANG",
        "BANG THONG KE",
        "BANG THONG SO",
        "BANG THONG SO KY THUAT",
        "BANG SO SANH",
        "BIEU TONG HOP",
        "DANH MUC HO SO",
        "DANH MUC BAN VE",
        "SUMMARY TABLE",
        "TECHNICAL TABLE",
    }
)
_TABLE_SUMMARY_CUE_RE = re.compile(
    r"^(?:BANG\s+(?:TONG\s+HOP|THONG\s+KE|THONG\s+SO|SO\s+SANH|KE\b|CHI\s+TIET|DANH\s+MUC)|"
    r"BIEU\s+(?:TONG\s+HOP|THONG\s+KE|CHI\s+TIET)|"
    r"SUMMARY\s+TABLE\b|TECHNICAL\s+(?:STANDARD|PARAMETER)S?\s+TABLE\b)",
    re.IGNORECASE,
)
_TABLE_CJK_CUE_RE = re.compile(r"(?:汇总表|统计表|一览表|明细表|对照表|技术标准表|参数表|工程量表)")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

# Ordered longest-first Chinese railway/civil engineering glossary for offline title fallback (never "Van ban")
_CJK_TECH_GLOSSARY: tuple[tuple[str, str], ...] = (
    ("主要技术标准汇总表", "Bang tong hop tieu chuan ky thuat chu yeu"),
    ("技术标准汇总表", "Bang tong hop tieu chuan ky thuat"),
    ("主要工程数量汇总表", "Bang tong hop khoi luong cong trinh chu yeu"),
    ("工程数量汇总表", "Bang tong hop khoi luong cong trinh"),
    ("工程数量表", "Bang khoi luong cong trinh"),
    ("铁路桥涵地基和基础设计规范", "Quy pham thiet ke nen mong cau cong duong sat"),
    ("铁路桥涵设计规范", "Quy pham thiet ke cau cong duong sat"),
    ("铁路路基设计规范", "Quy pham thiet ke nen duong sat"),
    ("铁路隧道设计规范", "Quy pham thiet ke ham duong sat"),
    ("铁路线路设计规范", "Quy pham thiet ke tuyen duong sat"),
    ("铁路轨道设计规范", "Quy pham thiet ke ket cau tang tren duong sat"),
    ("高速铁路设计规范", "Quy pham thiet ke duong sat toc do cao"),
    ("城际铁路设计规范", "Quy pham thiet ke duong sat lien do thi"),
    ("铁路工程地质勘察规范", "Quy pham khao sat dia chat cong trinh duong sat"),
    ("铁路工程抗震设计规范", "Quy pham thiet ke khang chan cong trinh duong sat"),
    ("铁路工程水文勘测设计规范", "Quy pham khao sat thiet ke thuy van duong sat"),
    ("铁路电力牵引供电设计规范", "Quy pham thiet ke cap dien suc keo duong sat"),
    ("铁路信号设计规范", "Quy pham thiet ke tin hieu duong sat"),
    ("铁路通信设计规范", "Quy pham thiet ke thong tin duong sat"),
    ("铁路给水排水设计规范", "Quy pham thiet ke cap thoat nuoc duong sat"),
    ("铁路站场设计规范", "Quy pham thiet ke ga duong sat"),
    ("中华人民共和国行业标准", ""),
    ("中华人民共和国国家标准", ""),
    ("新建铁路", "Duong sat xay moi"),
    ("汇总表", "Bang tong hop"),
    ("统计表", "Bang thong ke"),
    ("一览表", "Bang ke"),
    ("明细表", "Bang chi tiet"),
    ("对照表", "Bang so sanh"),
    ("参数表", "Bang thong so"),
    ("设计规范", "Quy pham thiet ke"),
    ("施工规范", "Quy pham thi cong"),
    ("验收标准", "Tieu chuan nghiem thu"),
    ("技术规范", "Quy pham ky thuat"),
    ("技术标准", "Tieu chuan ky thuat"),
    ("技术条件", "Dieu kien ky thuat"),
    ("地基和基础", "nen mong"),
    ("桥涵", "cau cong"),
    ("路基", "nen duong"),
    ("隧道", "ham"),
    ("轨道", "ray va ta vet"),
    ("线路", "tuyen"),
    ("站场", "ga"),
    ("铁路", "duong sat"),
    ("桥梁", "cau"),
    ("涵洞", "cong"),
    ("地质", "dia chat"),
    ("勘察", "khao sat"),
    ("施工", "thi cong"),
    ("设计", "thiet ke"),
    ("标准", "tieu chuan"),
    ("规范", "quy pham"),
)


def translate_common_cjk_title(text: str | None) -> str:
    """Translate common Chinese railway/civil engineering titles into clean ASCII Vietnamese when AI hasn't translated."""
    raw = (text or "").strip()
    if not raw or not _CJK_CHAR_RE.search(raw):
        return ""
    work = raw
    matched_phrases: list[str] = []
    for zh, vi in _CJK_TECH_GLOSSARY:
        if zh in work:
            if vi and vi.lower() not in " ".join(matched_phrases).lower():
                matched_phrases.append(vi)
            work = work.replace(zh, " ")
    if not matched_phrases:
        return ""
    lead_hits = [
        p for p in matched_phrases
        if p.lower().startswith(("bang ", "quy pham ", "tieu chuan ", "dieu kien "))
    ]
    other_hits = [p for p in matched_phrases if p not in lead_hits]
    ordered = lead_hits + other_hits
    combined = " ".join(ordered)
    return re.sub(r"\s+", " ", combined).strip()
_STANDARD_COVER_BOILERPLATE_RE = re.compile(
    r"^(?:UDC\s+)?(?:"
    r"Tieu\s+chuan\s+(?:cong\s+nghiep|nganh|quoc\s+gia)\s+(?:cua\s+)?(?:nuoc\s+)?(?:Cong\s+hoa\s+Nhan\s+Dan\s+Trung\s+Hoa|Viet\s+Nam)"
    r")[\s:,\-–—]*(?:(?:TB|GB)\b[\s:,\-–—]*)?",
    re.IGNORECASE,
)
_ASCII_STD_TITLE_WITH_LANG_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9\- ]+ \((?:TQ-VN|EN-VN|TQ-EN|TQ|VN|EN|JP|KR|FR|DE|RU)\)$"
)
_TRAILING_STD_LANG_TAG_RE = re.compile(
    r"\s*\((?:TQ-VN|EN-VN|TQ-EN|CN-VN|TQ|CN|VN|EN|JP|KR|FR|DE|RU)\)\s*$",
    re.IGNORECASE,
)

_APPRAISAL_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BAO CAO THAM DINH",
        "BAO CAO KET QUA THAM DINH",
        "THONG BAO THAM DINH",
        "THONG BAO KET QUA THAM DINH",
        "VAN BAN THAM DINH",
    }
)
_APPRAISAL_SUMMARY_CUE_RE = re.compile(
    r"^(?:BAO\s+CAO\s+(?:KET\s+QUA\s+)?THAM\s+DINH|"
    r"THONG\s+BAO\s+(?:KET\s+QUA\s+)?THAM\s+DINH|"
    r"VAN\s+BAN\s+THAM\s+DINH)\b",
    re.IGNORECASE,
)

_DESIGN_DOSSIER_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "HO SO THIET KE",
        "HO SO THIET KE KY THUAT",
        "HO SO THIET KE BAN VE THI CONG",
        "HO SO THIET KE CO SO",
        "THIET KE KY THUAT",
        "THIET KE BAN VE THI CONG",
        "THIET KE CO SO",
        "THUYET MINH THIET KE",
        "THUYET MINH",
        "BAN VE",
        "BAN VE THIET KE",
        "BAN VE THI CONG",
        "CHI DAN KY THUAT",
        "BAN TINH",
        "BANG TINH",
        "BAN TINH KET CAU",
        "DU TOAN",
        "DU TOAN / BANG GIA",
        "BANG GIA",
    }
)
_SURVEY_DOSSIER_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BAO CAO KHAO SAT",
        "HO SO KHAO SAT",
        "KHAO SAT",
        "KHAO SAT DIA CHAT",
        "KHAO SAT DIA HINH",
        "KHAO SAT THUY VAN",
        "NHIEM VU KHAO SAT",
    }
)
_FEASIBILITY_DOSSIER_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BAO CAO NGHIEN CUU KHA THI",
        "BAO CAO NGHIEN CUU TIEN KHA THI",
        "BAO CAO KINH TE - KY THUAT",
        "BAO CAO KINH TE KY THUAT",
    }
)
_DESIGN_GENERIC_FALLBACK_TYPES: frozenset[str] = frozenset(
    {"", "HS", "HO SO", "VB", "VAN BAN", "PHI VAN BAN"}
)
_DESIGN_CONTENT_CUE_RE = re.compile(
    r"(?:HO[\s_\-]+SO[\s_\-]+THIET[\s_\-]+KE|"
    r"THIET[\s_\-]+KE[\s_\-]+(?:KY[\s_\-]+THUAT|BAN[\s_\-]+VE[\s_\-]+THI[\s_\-]+CONG|CO[\s_\-]+SO)|"
    r"CHI[\s_\-]+DAN[\s_\-]+KY[\s_\-]+THUAT|"
    r"BAN[G]?[\s_\-]+TINH[\s_\-]+KET[\s_\-]+CAU|"
    r"(?:^|[^A-Z0-9])(?:HSTKKT|TKBVTC|TKKT|TKCS|HSTK|BVTC|CDKT)(?:[^A-Z0-9]|$))",
    re.IGNORECASE,
)
_SURVEY_CONTENT_CUE_RE = re.compile(
    r"(?:BAO[\s_\-]+CAO[\s_\-]+KHAO[\s_\-]+SAT|HO[\s_\-]+SO[\s_\-]+KHAO[\s_\-]+SAT|"
    r"KHAO[\s_\-]+SAT[\s_\-]+(?:DIA[\s_\-]+CHAT|DIA[\s_\-]+HINH|THUY[\s_\-]+VAN)|"
    r"(?:^|[^A-Z0-9])(?:BCKS|KS)(?:[^A-Z0-9]|$))",
    re.IGNORECASE,
)

_CONTRACT_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {"HOP DONG", "PHU LUC HOP DONG", "CONTRACT"}
)
_MINUTES_DOC_TYPE_UPPERS: frozenset[str] = frozenset(
    {
        "BIEN BAN",
        "BIEN BAN LAM VIEC",
        "BIEN BAN NGHIEM THU",
        "BIEN BAN BAN GIAO",
        "BIEN BAN KIEM TRA",
        "BIEN BAN HOP",
        "MINUTES OF MEETING",
    }
)
_CONTRACT_MINUTES_FILENAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:"
    r"PLHD|PL[\-_ ]?HD|PHU\s*LUC\s*HOP\s*DONG|HOP\s*DONG|"
    r"HDMB|HDTC|HDTV|HDXL|HDKT|"
    r"BIEN\s*BAN|BBNT|BBLV|BBBG|BBKT|BBH|BB|HD"
    r")(?:[^A-Z0-9]|$)",
    re.IGNORECASE,
)


_TECHNICAL_DOSSIER_FILENAME_RE = re.compile(
    r"(?:^|[^A-Z0-9])(?:"
    r"BCNCKT|BCNCTKT|BCKTKT|BCKS|BCTT|HSTK|HSTKKT|TKCS|TKKT|TKBVTC|BVTC|BTD|CDKT|HSMT|HSDT|BPTC|"
    r"BV|DT|TM|BT|"
    r"THUYET[\-_ ]?MINH|BAN[G]?[\-_ ]?TINH|BAN[\-_ ]?VE|DU[\-_ ]?TOAN|TIEN[\-_ ]?DO|"
    r"KHAO[\-_ ]?SAT|THAM[\-_ ]?TRA|TAP[\-_ ]?(?:I|II|III|IV|V|\d+)|QUYEN[\-_ ]?(?:I|II|III|IV|V|\d+)"
    r")(?:[^A-Z0-9]|$)",
    re.IGNORECASE,
)


def is_standard_doc(
    doc_type: str | None = None,
    doc_number: str | None = None,
    summary: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True for technical standards & norms (Tiêu chuẩn / Quy chuẩn / Quy phạm: TB, GB, Q/CR, TCVN, QCVN, ISO...)."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _STANDARD_DOC_TYPE_UPPERS:
        return True
    if doc_number and is_standard_code(doc_number):
        return True
    # Defense in depth: catch standards whose doc_type was misclassified as Quyết định/Thông báo/empty
    # (without a real Decree-30 slash-agency number like 125/QĐ-BGTVT) when summary or filename carries a standard cue.
    num_raw = (doc_number or "").strip()
    is_admin_slash_number = bool(
        num_raw
        and "/" in num_raw
        and any(
            tok in num_raw.upper()
            for tok in ("/QD", "/QĐ", "/CV", "/TTR", "/BC", "/NQ", "/CT", "/TT", "/HD", "/HĐ")
        )
    )
    if not is_admin_slash_number:
        raw_sum = (summary or "").strip()
        sum_up = to_matching_upper(raw_sum)
        if sum_up and _STANDARD_TITLE_CUE_RE.search(sum_up):
            return True
        if raw_sum and _STANDARD_CJK_CUE_RE.search(raw_sum):
            return True
        if raw_sum and extract_standard_code(raw_sum[:64]):
            return True
        _std_override_eligible_types = (
            "",
            "VB",
            "VAN BAN",
            "PHI VAN BAN",
            "HS",
            "HO SO",
            "CHI DAN KY THUAT",
            "BAO CAO NGHIEN CUU KHA THI",
            "BAO CAO NGHIEN CUU TIEN KHA THI",
            "BAO CAO KINH TE - KY THUAT",
            "BAO CAO KINH TE KY THUAT",
            "HO SO THIET KE",
            "THUYET MINH",
            "BAN VE",
            "BAO CAO",
            "BANG BIEU",
        )
        if file_name and up_type in _std_override_eligible_types:
            stem = Path(str(file_name)).stem
            stem_no_idx = re.sub(
                r"^(?:(?:VB|CV|HS|TC|CDKT|BCNCKT|HSTK)[\s_\-]+)?\d{1,4}[\s_\-\.]+",
                "",
                stem,
                flags=re.IGNORECASE,
            ).strip()
            std_from_name = extract_standard_code(stem_no_idx[:64]) or extract_standard_code(stem[:64])
            if std_from_name:
                return True
    return False


def is_table_doc(
    doc_type: str | None = None,
    doc_number: str | None = None,
    summary: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True for engineering tables / summary schedules (Bảng biểu / Bảng tổng hợp / 汇总表)."""
    if is_standard_doc(doc_type, doc_number, summary, file_name):
        return False
    up_type = to_matching_upper(doc_type or "")
    if up_type in _TABLE_DOC_TYPE_UPPERS:
        return True
    num_raw = (doc_number or "").strip()
    if num_raw and "/" in num_raw:
        return False
    if up_type in (
        "",
        "VB",
        "VAN BAN",
        "PHI VAN BAN",
        "HS",
        "HO SO",
        "BAO CAO NGHIEN CUU KHA THI",
        "BAO CAO NGHIEN CUU TIEN KHA THI",
        "HO SO THIET KE",
        "THUYET MINH",
    ):
        raw_sum = (summary or "").strip()
        sum_up = to_matching_upper(raw_sum)
        if sum_up and _TABLE_SUMMARY_CUE_RE.search(sum_up):
            return True
        if raw_sum and _TABLE_CJK_CUE_RE.search(raw_sum):
            return True
    return False


def is_design_dossier_doc(
    doc_type: str | None = None,
    summary: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True for design dossiers (HSTKKT, TKBVTC, TKCS, Bản vẽ, Chỉ dẫn kỹ thuật, Bảng tính, Dự toán)."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _DESIGN_DOSSIER_DOC_TYPE_UPPERS:
        return True
    if up_type in _DESIGN_GENERIC_FALLBACK_TYPES:
        probe = to_matching_upper(
            f"{summary or ''} {Path(str(file_name)).stem if file_name else ''}"
        )
        if probe and _DESIGN_CONTENT_CUE_RE.search(probe):
            return True
    return False


def is_survey_dossier_doc(
    doc_type: str | None = None,
    summary: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True for engineering survey dossiers (Báo cáo khảo sát / Hồ sơ khảo sát / BCKS / KS)."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _SURVEY_DOSSIER_DOC_TYPE_UPPERS:
        return True
    if up_type in _DESIGN_GENERIC_FALLBACK_TYPES:
        probe = to_matching_upper(
            f"{summary or ''} {Path(str(file_name)).stem if file_name else ''}"
        )
        if probe and _SURVEY_CONTENT_CUE_RE.search(probe):
            return True
    return False


def is_appraisal_doc(
    doc_type: str | None = None,
    summary: str | None = None,
) -> bool:
    """Return True for administrative appraisal reports/notices (Báo cáo / Thông báo kết quả thẩm định -> BCTD)."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _APPRAISAL_DOC_TYPE_UPPERS:
        return True
    if up_type in (
        "",
        "BAO CAO",
        "THONG BAO",
        "CONG VAN",
        "BAO CAO NGHIEN CUU KHA THI",
        "BAO CAO NGHIEN CUU TIEN KHA THI",
        "BAO CAO KINH TE - KY THUAT",
        "BAO CAO KINH TE KY THUAT",
        "HO SO THIET KE",
    ):
        sum_up = to_matching_upper(summary or "")
        if sum_up and _APPRAISAL_SUMMARY_CUE_RE.search(sum_up):
            return True
    return False


def is_design_or_survey_dossier_doc(
    doc_type: str | None = None,
    summary: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True for design, survey, or feasibility dossiers (HSTKKT, TKBVTC, TKCS, BCKS, BCNCKT, BCKTKT)."""
    if is_appraisal_doc(doc_type, summary):
        return False
    up_type = to_matching_upper(doc_type or "")
    if up_type in _FEASIBILITY_DOSSIER_DOC_TYPE_UPPERS:
        return True
    return is_design_dossier_doc(doc_type, summary, file_name) or is_survey_dossier_doc(
        doc_type, summary, file_name
    )


def is_technical_dossier_doc(
    doc_type: str | None = None,
    file_name: str | Path | None = None,
) -> bool:
    """Return True when a document is a technical/engineering/bid dossier (cover page style)."""
    from pdf_doc_manager.domain.validation import is_technical_dossier_doc_type

    if is_technical_dossier_doc_type(doc_type):
        return True
    if file_name:
        stem_up = to_matching_upper(Path(str(file_name)).stem)
        if _TECHNICAL_DOSSIER_FILENAME_RE.search(stem_up):
            return True
    return False


def is_contract_or_minutes_doc(
    doc_type: str | None = None,
    file_name: str | Path | None = None,
    *,
    include_non_admin: bool = False,
    review_status: object | None = None,
) -> bool:
    """Return True when a document is a Contract, Addendum (PLHĐ), Minutes (Biên bản), or optionally non-admin."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _CONTRACT_DOC_TYPE_UPPERS or up_type in _MINUTES_DOC_TYPE_UPPERS:
        return True
    if include_non_admin:
        if up_type == "PHI VAN BAN":
            return True
        rev_val = (
            review_status.value
            if hasattr(review_status, "value")
            else str(review_status or "")
        )
        if rev_val == "SKIPPED_NON_TEXT":
            return True
    if file_name:
        stem_up = to_matching_upper(Path(str(file_name)).stem)
        if _CONTRACT_MINUTES_FILENAME_RE.search(stem_up):
            return True
        if include_non_admin and (
            stem_up.startswith("0000-00-00") or "_PVB_" in f"_{stem_up}_"
        ):
            return True
    return False


def is_standardized_filename(file_name: str | Path) -> bool:
    """Return True if `file_name` matches a current standardized naming format.

    Rejects legacy `KhongSo`/`PVB` placeholders, dated design/survey dossiers (`241105_HSTK_...`,
    `240422_BCKS_...`, `2024-01-01_HSTK_...`), design/survey dossiers with leading consultant archive codes
    (`HSTK_24-HECO-045-H.C_...`, `HSTK_CTTH01-16_...`), and unoptimized legacy `HSTK_Ho-so-thiet-ke...` /
    `HSTK_Quyen-ii-4...` stems so they stay eligible for clean re-standardization.
    """
    name = Path(str(file_name)).name
    if not name:
        return False
    if _LEGACY_KHONGSO_RE.search(name):
        return False
    if _LEGACY_PVB_EMBEDDED_RE.search(name):
        return False
    if _LEGACY_DATED_DESIGN_RE.match(name):
        return False
    if _LEGACY_UNOPTIMIZED_DESIGN_STEM_RE.match(name):
        return False
    if _GENERIC_FALLBACK_VAN_BAN_RE.search(name):
        return False
    # Recognize standardized technical standard filenames with language tag:
    # e.g. "TB 10001-2016 Quy pham thiet ke nen duong sat (VN).pdf", "TB 10504-2018 ... (TQ).pdf"
    ext_low = Path(name).suffix.lower()
    if ext_low in (".pdf", ".doc", ".docx"):
        stem_chk = Path(name).stem
        std_head = extract_standard_code(stem_chk[:48])
        if std_head:
            fmt_std = format_standard_code_for_filename(std_head)
            if fmt_std and stem_chk.startswith(fmt_std + " "):
                rest_title = stem_chk[len(fmt_std) + 1 :].strip()
                if rest_title and _ASCII_STD_TITLE_WITH_LANG_RE.fullmatch(rest_title):
                    return True
    if not _STANDARD_FILENAME_RE.match(name):
        return False
    stem = Path(name).stem
    parts = stem.split("_")
    if (
        len(parts) >= 3
        and parts[0].upper()
        in {
            "HSTKKT",
            "TKBVTC",
            "TKCS",
            "HSTK",
            "BCNCKT",
            "BCNCTKT",
            "BCKTKT",
            "BCKS",
            "KS",
            "CDKT",
            "BV",
            "BT",
            "DT",
        }
        and _CONSULTANT_ARCHIVE_CODE_RE.match(parts[1])
    ):
        return False
    return True


def is_document_renamed(
    file_name: str | Path,
    *,
    doc_id: int | None = None,
    renamed_doc_ids: set[int] | frozenset[int] | None = None,
) -> bool:
    """Return True if a document is already renamed/standardized (by filename pattern or active rename history)."""
    if is_standardized_filename(file_name):
        return True
    if doc_id is not None and renamed_doc_ids and int(doc_id) in renamed_doc_ids:
        return True
    return False


def is_document_unextracted(doc: object) -> bool:
    """Return True if a document has not yet completed metadata extraction or is awaiting/failed AI."""
    if getattr(doc, "content_extracted_at", None) is None:
        return True
    ai_status = str(getattr(doc, "ai_status", "COMPLETED") or "COMPLETED").upper()
    if ai_status in ("PENDING_AI", "FAILED_AI"):
        return True
    rev = getattr(doc, "review_status", None)
    rev_val = rev.value if hasattr(rev, "value") else str(rev or "")
    if rev_val in ("HUMAN_VERIFIED", "SKIPPED_NON_TEXT"):
        return False
    meta = getattr(doc, "pdf_metadata", None) or {}
    if isinstance(meta, dict) and (
        META_EXTRACTED_SHA256_KEY in meta or META_PIPELINE_VERSION_KEY in meta
    ):
        return False
    has_any_field = any(
        bool(str(getattr(doc, attr, "") or "").strip())
        for attr in ("doc_number", "issue_date", "doc_type", "summary", "issuer_name")
    )
    return not has_any_field


_LEADING_STD_DATE_RE = re.compile(rf"^{_STANDARD_DATE_PREFIX}[_ ]+")


def _strip_standard_prefix(stem: str, *, doc_type_code: str | None = None) -> str:
    """Strip a previously-generated `DATE_TYPE_NUMBER_` or repeated `TYPE_` prefix from a filename stem.

    Used only as the summary fallback so re-standardizing `2026-11-20_VB_KhongSo_BC_Nguon_tien`,
    `241105_HSTK_24-HECO-045-H.C_Quyen-ii-1-...`, `0000-00-00_PVB_KhongSo_...`, or legacy
    `VB_VB-VB-885-GN-dot-3` never embeds stale date/type/number/KhongSo prefixes repeatedly.
    """
    raw = (stem or "").strip()
    if not raw:
        return raw
    known_codes = {c.upper() for c in _DOC_TYPE_CODE_MAP.values()} | {
        "VB",
        "HS",
        "PVB",
        "HSTKKT",
        "TKKT",
        "BVTC",
    }
    target_code = (doc_type_code or "").strip().upper()

    def _is_removable_doc_num_part(part: str) -> bool:
        up_p = part.upper()
        if up_p in ("KHONGSO", "PVB"):
            return True
        if re.fullmatch(r"\d{1,6}-[A-Za-z0-9\-\.]+", part):
            return True
        if _CONSULTANT_ARCHIVE_CODE_RE.match(part):
            return True
        return False

    m = _LEADING_STD_DATE_RE.match(raw)
    if m:
        rest = raw[m.end():]
        parts = [p for p in re.split(r"[_ ]+", rest) if p]
        code_set = known_codes | ({target_code} if target_code else set())
        if len(parts) > 1 and parts[0].upper() in code_set:
            first_code = parts[0].upper()
            while len(parts) > 1 and parts[0].upper() == first_code:
                parts = parts[1:]
        while len(parts) > 1 and _is_removable_doc_num_part(parts[0]):
            parts = parts[1:]
        cleaned = "_".join(parts).strip("_- ")
        return cleaned or raw

    # No date prefix: strip consecutive leading known doc-type codes (including stale/repeated codes
    # like `BCKS_BCKS-BCKS-BCKS-Tap-II-...` or `HSTK_24-HECO-045-H.C_Quyen-ii-4-...`).
    all_codes = sorted(
        (known_codes | ({target_code} if target_code else set()) | {"PVB", "KHONGSO"}),
        key=len,
        reverse=True,
    )
    if all_codes:
        codes_alt = "|".join(re.escape(c) for c in all_codes)
        pat = re.compile(rf"^(?:(?:{codes_alt})[_\-\s]+)+", re.IGNORECASE)
        stripped = pat.sub("", raw).strip("_- ")
        if stripped:
            parts = [p for p in re.split(r"[_ ]+", stripped) if p]
            while len(parts) > 1 and _is_removable_doc_num_part(parts[0]):
                parts = parts[1:]
            cleaned = "_".join(parts).strip("_- ")
            return cleaned or stripped
    return raw


_DOC_TYPE_CODE_MAP: dict[str, str] = {
    "QUYET DINH": "QD",
    "CONG VAN": "CV",
    "TO TRINH": "TTr",
    "THONG BAO": "TB",
    "BAO CAO": "BC",
    "BAO CAO NGHIEN CUU KHA THI": "BCNCKT",
    "BAO CAO NGHIEN CUU TIEN KHA THI": "BCNCTKT",
    "BAO CAO KINH TE - KY THUAT": "BCKTKT",
    "BAO CAO KINH TE KY THUAT": "BCKTKT",
    "BAO CAO KHAO SAT": "BCKS",
    "HO SO KHAO SAT": "BCKS",
    "KHAO SAT": "BCKS",
    "KHAO SAT DIA CHAT": "BCKS",
    "KHAO SAT DIA HINH": "BCKS",
    "KHAO SAT THUY VAN": "BCKS",
    "NHIEM VU KHAO SAT": "BCKS",
    "BAO CAO THAM DINH": "BCTD",
    "BAO CAO KET QUA THAM DINH": "BCTD",
    "THONG BAO THAM DINH": "BCTD",
    "THONG BAO KET QUA THAM DINH": "BCTD",
    "VAN BAN THAM DINH": "BCTD",
    "BAO CAO THAM TRA": "BCTT",
    "BIEN BAN": "BB",
    "BIEN BAN LAM VIEC": "BBLV",
    "BIEN BAN NGHIEM THU": "BBNT",
    "BIEN BAN BAN GIAO": "BBBG",
    "BIEN BAN KIEM TRA": "BBKT",
    "BIEN BAN HOP": "BBH",
    "HOP DONG": "HD",
    "PHU LUC HOP DONG": "PLHD",
    "PHU LUC": "PL",
    "BAN VE": "BV",
    "BANG BIEU": "BANG",
    "BANG TONG HOP": "BANG",
    "BIEU BANG": "BANG",
    "BANG THONG KE": "BANG",
    "BANG THONG SO": "BANG",
    "BANG THONG SO KY THUAT": "BANG",
    "BANG SO SANH": "BANG",
    "BIEU TONG HOP": "BANG",
    "SUMMARY TABLE": "BANG",
    "TECHNICAL TABLE": "BANG",
    "CHI DAN KY THUAT": "CDKT",
    "DU TOAN / BANG GIA": "DT",
    "DU TOAN": "DT",
    "BANG GIA": "DT",
    "CHUNG CHI / CO-CQ": "CC",
    "CHUNG CHI": "CC",
    "GIAY MOI": "GM",
    "GIAY UY QUYEN": "GUQ",
    "KE HOACH": "KH",
    "CONG DIEN": "CD",
    "NGHI QUYET": "NQ",
    "CHI THI": "CT",
    "HUONG DAN": "HDN",
    "THONG TU": "TT",
    "CHUONG TRINH": "CTr",
    "HO SO DU THAU": "HSDT",
    "HO SO MOI THAU": "HSMT",
    "HO SO THIET KE": "HSTK",
    "HO SO THIET KE KY THUAT": "HSTKKT",
    "HO SO THIET KE BAN VE THI CONG": "TKBVTC",
    "HO SO THIET KE CO SO": "TKCS",
    "THIET KE CO SO": "TKCS",
    "THIET KE KY THUAT": "HSTKKT",
    "THIET KE BAN VE THI CONG": "TKBVTC",
    "THUYET MINH THIET KE": "HSTK",
    "THUYET MINH": "TM",
    "BAN TINH": "BT",
    "BANG TINH": "BT",
    "BAN TINH KET CAU": "BT",
    "BANG TIEN DO": "BTD",
    "TIEN DO THI CONG": "BTD",
    "TIEN DO TONG THE": "BTD",
    "BIEN PHAP THI CONG": "BPTC",
    "TIEU CHUAN": "TC",
    "TIEU CHUAN KY THUAT": "TC",
    "TIEU CHUAN QUOC GIA": "TC",
    "TIEU CHUAN CONG NGHIEP": "TC",
    "TIEU CHUAN / QUY CHUAN": "TC",
    "QUY CHUAN / TIEU CHUAN": "TC",
    "QUY CHUAN": "QC",
    "QUY CHUAN KY THUAT": "QC",
    "QUY PHAM": "QP",
    "LETTER": "LET",
    "MINUTES OF MEETING": "MoM",
    "REPORT": "RPT",
    "NOTICE": "NTC",
    "CONTRACT": "CTR",
}

_SUMMARY_LEAD_RE = re.compile(
    r"^(?:V/v|Ve\s+viec|Subject|Re)\s*[:\.\-]?\s*",
    re.IGNORECASE,
)
_SUMMARY_FILLER_LEAD_RE = re.compile(
    r"^(?:ve\s+cong\s+tac|ve\s+tinh\s+hinh|tinh\s+hinh\s+thuc\s+hien|bao\s+cao\s+tinh\s+hinh)\s+",
    re.IGNORECASE,
)
_TEMPLATE_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")
_NON_TOKEN_CHARS_RE = re.compile(r"[^A-Za-z0-9\-]+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")
_MULTI_DASH_RE = re.compile(r"-+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_ISSUER_SHORT_MAP: tuple[tuple[str, str], ...] = (
    ("CUC QUAN LY DAU TU XAY DUNG", "CQLXD"),
    ("CUC QUAN LY XAY DUNG VA CHAT LUONG CONG TRINH GIAO THONG", "CQLXD"),
    ("CUC QUAN LY HOAT DONG XAY DUNG", "CQLHDXD"),
    ("CUC GIAM DINH NHA NUOC", "CGDNN"),
    ("BAN QUAN LY DU AN DUONG SAT", "BQLDADS"),
    ("BAN QUAN LY DU AN", "BQLDA"),
    ("UY BAN NHAN DAN", "UBND"),
    ("BO XAY DUNG", "BXD"),
    ("BO GIAO THONG VAN TAI", "BGTVT"),
    ("BO TAI CHINH", "BTC"),
    ("BO KE HOACH VA DAU TU", "BKHĐT"),
    ("SO XAY DUNG", "SXD"),
    ("SO TAI CHINH", "STC"),
    ("SO GIAO THONG VAN TAI", "SGTVT"),
    ("CUC DUONG SAT", "CDSVN"),
    ("KHO BAC NHA NUOC", "KBNN"),
    ("NGAN HANG TMCP", "NH"),
    ("NGAN HANG", "NH"),
)


def _slug_doc_type(doc_type: str | None) -> str:
    up = to_matching_upper(doc_type or "")
    if not up:
        return "VB"
    if up in _DOC_TYPE_CODE_MAP:
        return _DOC_TYPE_CODE_MAP[up]
    ascii_words = [w for w in re.split(r"[^A-Za-z0-9]+", strip_accents(doc_type or "")) if w]
    if not ascii_words:
        return "VB"
    if len(ascii_words) == 1:
        return ascii_words[0][:12]
    return "".join(w[0].upper() for w in ascii_words[:5])


def _slug_doc_number(doc_number: str | None, *, omit_empty: bool = True) -> str:
    raw = strip_accents(doc_number or "").strip()
    if not raw:
        return "" if omit_empty else "KhongSo"
    cleaned = raw.replace("/", "-").replace("\\", "-")
    cleaned = re.sub(r"[^A-Za-z0-9\-\.]+", "-", cleaned)
    cleaned = _MULTI_DASH_RE.sub("-", cleaned).strip("-.")
    if not cleaned:
        return "" if omit_empty else "KhongSo"
    return cleaned[:36]


def _doc_number_contains_type_code(doc_type_code: str, doc_number_slug: str) -> bool:
    """Return True when `doc_number_slug` already embeds `doc_type_code` (e.g. `125-QD-UBND` has `QD`)."""
    tc = re.sub(r"[^A-Za-z0-9]+", "", doc_type_code or "").upper()
    if not tc or not doc_number_slug:
        return False
    segments = [seg.upper() for seg in re.split(r"[^A-Za-z0-9]+", doc_number_slug) if seg]
    return tc in segments


_STAKEHOLDER_BRAND_MAP: tuple[tuple[str, str], ...] = (
    ("BAN QUAN LY DU AN", "Ban"),
    ("BAN QLDA", "Ban"),
    ("BQLDA", "Ban"),
    ("CHU DAU TU", "Ban"),
    ("VIET NAM THINH VUONG", "VPB"),
    ("VPBANK", "VPB"),
    ("VPB", "VPB"),
    ("VIETINBANK", "Vietin"),
    ("NGAN HANG TMCP CONG THUONG", "Vietin"),
    ("CONG THUONG VIET NAM", "Vietin"),
    ("DAU TU VA PHAT TRIEN", "BIDV"),
    ("BIDV", "BIDV"),
    ("NGOAI THUONG", "VCB"),
    ("VIETCOMBANK", "VCB"),
    ("AGRIBANK", "Agribank"),
    ("NONG NGHIEP VA PHAT TRIEN NONG THON", "Agribank"),
    ("NGAN HANG QUAN DOI", "MB"),
    ("MBBANK", "MB"),
    ("TECHCOMBANK", "TCB"),
    ("KY THUONG", "TCB"),
    ("NGAN HANG A CHAU", "ACB"),
    ("TIEN PHONG", "TPB"),
    ("TPBANK", "TPB"),
    ("SAI GON HA NOI", "SHB"),
    ("TU VAN GIAM SAT", "TVGS"),
    ("TVGS", "TVGS"),
    ("TU VAN THIET KE", "TVTK"),
    ("TVTK", "TVTK"),
    ("TU VAN THAM TRA", "TVTT"),
    ("TVTT", "TVTT"),
    ("UY BAN NHAN DAN", "UBND"),
    ("UBND", "UBND"),
    ("BO XAY DUNG", "BXD"),
    ("BO GIAO THONG VAN TAI", "BGTVT"),
    ("CUC QUAN LY DAU TU XAY DUNG", "CQLXD"),
    ("CUC QUAN LY HOAT DONG XAY DUNG", "CQLHDXD"),
    ("CUC GIAM DINH NHA NUOC", "CGDNN"),
    ("CUC DUONG SAT", "CDS"),
    ("KHO BAC NHA NUOC", "KBNN"),
    ("NGAN HANG", "NH"),
)

_ORG_PREFIX_STRIP_RE = re.compile(
    r"^(?:"
    r"BEN\s+[AB]\s*(?:\([^\)]*\))?\s*[:\-]?\s*|"
    r"NHA\s+THAU\s*(?:THI\s+CONG|CUNG\s+CAP|TU\s+VAN)?\s*[:\-]?\s*|"
    r"CONG\s+TY\s+CO\s+PHAN\s+TAP\s+DOAN\s+|"
    r"CONG\s+TY\s+CO\s+PHAN\s+|CONG\s+TY\s+CP\s+|CTY\s+CP\s+|CTCP\s+|"
    r"CONG\s+TY\s+TRACH\s+NHIEM\s+HUU\s+HAN\s+MOT\s+THANH\s+VIEN\s+|"
    r"CONG\s+TY\s+TRACH\s+NHIEM\s+HUU\s+HAN\s+|"
    r"CONG\s+TY\s+TNHH\s+MOT\s+THANH\s+VIEN\s+|"
    r"CONG\s+TY\s+TNHH\s+MTV\s+|CONG\s+TY\s+TNHH\s+|CTY\s+TNHH\s+|"
    r"TONG\s+CONG\s+TY\s+|TAP\s+DOAN\s+|LIEN\s+DANH\s+|CONG\s+TY\s+"
    r")+",
    re.IGNORECASE,
)
_ORG_FILLER_LEAD_RE = re.compile(
    r"^(?:DAU\s+TU\s+VA\s+XAY\s+DUNG\s+|XAY\s+DUNG\s+VA\s+THUONG\s+MAI\s+|"
    r"XAY\s+DUNG\s+GIAO\s+THONG\s+|XAY\s+DUNG\s+CONG\s+TRINH\s+|XAY\s+DUNG\s+|"
    r"DAU\s+TU\s+VA\s+|THUONG\s+MAI\s+VA\s+DICH\s+VU\s+|THUONG\s+MAI\s+|"
    r"DICH\s+VU\s+|SAN\s+XUAT\s+|XUAT\s+NHAP\s+KHAU\s+|DAU\s+TU\s+|PHAT\s+TRIEN\s+|"
    r"TU\s+VAN\s+THIET\s+KE\s+|TU\s+VAN\s+GIAM\s+SAT\s+|TU\s+VAN\s+|VAT\s+LIEU\s+)+",
    re.IGNORECASE,
)
_SUMMARY_PARTIES_CLAUSE_RE = re.compile(
    r"\bgi[ữư]a\s+(?P<p1>[^.;\n]+?)\s+v[àa]\s+(?P<p2>[^.;\n]+)",
    re.IGNORECASE,
)
_MINUTES_WITH_PARTY_RE = re.compile(
    r"\b(?:l[àa]m\s+vi[ệe]c|h[ọo]p|trao\s+đ[ổo]i)\s+v[ớo]i\s+(?P<party>[^.,;:\n]+?)(?=\s+(?:v[ềe]\b|t[ạa]i\b|ng[àa]y\b)|$)",
    re.IGNORECASE,
)
_PRESERVE_UPPER_ACRONYMS: frozenset[str] = frozenset(
    {
        "GPMB", "TKKT", "HSTKKT", "TKBVTC", "TKCS", "BPTC", "HSMT", "HSDT", "HSTK", "BCNCKT", "BCNCTKT", "BCKTKT",
        "BCKS", "BCTT", "BCTD", "CQLXD", "CQLHDXD", "CGDNN", "BQLDA", "BQLDADS", "CDKT",
        "TT", "BT", "CT", "PCT", "KHLCNT", "QLCL", "ATGT", "PCCC", "HDXL", "SXD", "SGTVT",
        "STC", "STNMT", "BKHDT", "BTNMT", "BNNPTNT", "LCHNHP", "NCKT", "FSDI", "CREEC", "CRDC",
        "V1", "V2", "V3", "V4", "V5", "V6", "CT1", "CT2", "CT3", "CT4", "CT5",
        "TVGS", "TVTK", "TVTT", "UBND", "HDND", "BXD", "BGTVT", "BTC", "KBNN", "CDS",
        "CDSVN", "VAT", "BIM", "CAD", "FIDIC", "RAMS", "SLA", "VPB", "BIDV",
        "VCB", "MB", "ACB", "TCB", "SHB", "TPB", "TEDI", "QD", "CV", "BB", "BBLV",
        "BBNT", "BBBG", "BBKT", "BBH", "HD", "PLHD", "PL", "BC", "TB", "GM", "KH",
        "XL", "TV", "NT", "NH", "KM", "BCTC", "TGDA", "CLVH", "VN", "QLCL", "TM", "BT", "BV", "BTD", "DT",
        "TCVN", "QCVN", "TCXD", "TCXDVN", "TCCS", "TCN", "ISO", "IEC", "UIC", "ASTM", "BTCT", "BTCTDUL",
        "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X",
        "QI", "QII", "QIII", "QIV", "QV", "QVI", "QVII", "QVIII", "QIX", "QX",
    }
)
_PRESERVE_MIXED_ACRONYMS: dict[str, str] = {
    "TTG": "TTg",
    "PTTG": "PTTg",
    "TTR": "TTr",
}
_DANGLING_TAIL_WORDS: frozenset[str] = frozenset(
    {
        "cho", "cua", "va", "ve", "tai", "theo", "voi", "cac", "tu", "den",
        "trong", "tren", "duoi", "ngay", "so", "de", "la", "nhu", "bi", "duoc",
        "nham", "gom", "buoi", "pham", "viec", "thuc", "ban", "giai", "tuyen",
        # English connectors/prepositions/articles so English titles never end mid-phrase ("...Subsoil and.pdf")
        "and", "or", "of", "for", "on", "in", "to", "with", "by", "from",
        "the", "a", "an", "at", "as", "into", "about", "under", "over",
    }
)
# Longest-match-first Vietnamese administrative & Ban QLDA shorthand table for concise, full-meaning summaries.
_SUMMARY_SHORTHAND_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"\b{pat}\b", re.IGNORECASE), repl)
    for pat, repl in (
        # Executive titles + Ministries / Committees
        (r"pho\s+thu\s+tuong\s+chinh\s+phu", "PTTg"),
        (r"pho\s+thu\s+tuong", "PTTg"),
        (r"thu\s+tuong\s+chinh\s+phu", "TTg"),
        (r"bo\s+truong\s+bo\s+giao\s+thong\s+van\s+tai", "BT BGTVT"),
        (r"bo\s+truong\s+bo\s+xay\s+dung", "BT BXD"),
        (r"thu\s+truong\s+bo\s+giao\s+thong\s+van\s+tai", "TT BGTVT"),
        (r"thu\s+truong\s+bo\s+xay\s+dung", "TT BXD"),
        (r"thu\s+truong", "TT"),
        (r"pho\s+chu\s+tich\s+(?:uy\s+ban\s+nhan\s+dan|ubnd)", "PCT UBND"),
        (r"chu\s+tich\s+(?:uy\s+ban\s+nhan\s+dan|ubnd)", "CT UBND"),
        # Ministries, Departments, Agencies
        (r"bo\s+nong\s+nghiep\s+va\s+phat\s+trien\s+nong\s+thon", "BNNPTNT"),
        (r"bo\s+tai\s+nguyen\s+va\s+moi\s+truong", "BTNMT"),
        (r"bo\s+ke\s+hoach\s+va\s+dau\s+tu", "BKHDT"),
        (r"bo\s+giao\s+thong\s+van\s+tai", "BGTVT"),
        (r"bo\s+xay\s+dung", "BXD"),
        (r"bo\s+tai\s+chinh", "BTC"),
        (r"cuc\s+quan\s+ly\s+xay\s+dung\s+va\s+chat\s+luong\s+cong\s+trinh\s+giao\s+thong", "CQLXD"),
        (r"cuc\s+quan\s+ly\s+dau\s+tu\s+xay\s+dung", "CQLXD"),
        (r"cuc\s+quan\s+ly\s+hoat\s+dong\s+xay\s+dung", "CQLHDXD"),
        (r"cuc\s+giam\s+dinh\s+nha\s+nuoc", "CGDNN"),
        (r"cuc\s+duong\s+sat\s+viet\s+nam", "CDSVN"),
        (r"ban\s+quan\s+ly\s+du\s+an\s+duong\s+sat", "BQLDADS"),
        (r"ban\s+quan\s+ly\s+du\s+an", "BQLDA"),
        (r"so\s+tai\s+nguyen\s+va\s+moi\s+truong", "STNMT"),
        (r"so\s+giao\s+thong\s+van\s+tai", "SGTVT"),
        (r"so\s+xay\s+dung", "SXD"),
        (r"so\s+tai\s+chinh", "STC"),
        (r"uy\s+ban\s+nhan\s+dan", "UBND"),
        (r"hoi\s+dong\s+nhan\s+dan", "HDND"),
        (r"kho\s+bac\s+nha\s+nuoc", "KBNN"),
        # Construction / Ban QLDA core phrases
        (r"giai\s+phong\s+mat\s+bang", "GPMB"),
        (r"ho\s+so\s+thiet\s+ke\s+ban\s+ve\s+thi\s+cong", "TKBVTC"),
        (r"ho\s+so\s+thiet\s+ke\s+ky\s+thuat", "HSTKKT"),
        (r"ho\s+so\s+thiet\s+ke\s+co\s+so", "TKCS"),
        (r"thiet\s+ke\s+ban\s+ve\s+thi\s+cong", "TKBVTC"),
        (r"thiet\s+ke\s+ky\s+thuat", "TKKT"),
        (r"thiet\s+ke\s+co\s+so", "TKCS"),
        (r"bao\s+cao\s+nghien\s+cuu\s+tien\s+kha\s+thi", "BCNCTKT"),
        (r"bao\s+cao\s+nghien\s+cuu\s+kha\s+thi", "BCNCKT"),
        (r"bao\s+cao\s+kinh\s+te\s*[\-\s]+\s*ky\s+thuat", "BCKTKT"),
        (r"ke\s+hoach\s+lua\s+chon\s+nha\s+thau", "KHLCNT"),
        (r"ho\s+so\s+moi\s+thau", "HSMT"),
        (r"ho\s+so\s+du\s+thau", "HSDT"),
        (r"tu\s+van\s+giam\s+sat", "TVGS"),
        (r"tu\s+van\s+thiet\s+ke", "TVTK"),
        (r"tu\s+van\s+tham\s+tra", "TVTT"),
        (r"bien\s+phap\s+thi\s+cong", "BPTC"),
        (r"quan\s+ly\s+chat\s+luong", "QLCL"),
        (r"an\s+toan\s+giao\s+thong", "ATGT"),
        (r"phong\s+chay\s+chua\s+chay", "PCCC"),
        # Railway project LCHNHP shorthands
        (r"(?:tuyen|du\s+an)\s+duong\s+sat\s+lao\s+cai\s*[\-\s]+\s*ha\s+noi\s*[\-\s]+\s*hai\s+phong", "duong sat LCHNHP"),
        (r"lao\s+cai\s*[\-\s]+\s*ha\s+noi\s*[\-\s]+\s*hai\s+phong", "LCHNHP"),
        (r"trong\s+giai\s+doan\s+nghien\s+cuu\s+kha\s+thi", "giai doan NCKT"),
    )
)


def _compress_summary_shorthands(ascii_txt: str) -> str:
    """Abbreviate verbose Vietnamese administrative titles/agencies/construction terms to pack fuller meaning."""
    out = ascii_txt
    for rx, repl in _SUMMARY_SHORTHAND_REPLACEMENTS:
        out = rx.sub(repl, out)
    return out
_DOC_TYPE_REDUNDANT_PREFIX_RE: dict[str, re.Pattern[str]] = {
    "BBLV": re.compile(r"^(?:bien\s+ban\s+lam\s+viec|lam\s+viec|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBNT": re.compile(r"^(?:bien\s+ban\s+nghiem\s+thu|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBBG": re.compile(r"^(?:bien\s+ban\s+ban\s+giao|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBKT": re.compile(r"^(?:bien\s+ban\s+kiem\s+tra|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BBH": re.compile(r"^(?:bien\s+ban\s+hop|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BB": re.compile(r"^(?:bien\s+ban\s+(?:lam\s+viec|nghiem\s+thu|ban\s+giao|kiem\s+tra|hop)|bien\s+ban)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "QD": re.compile(r"^(?:quyet\s+dinh)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "TTR": re.compile(r"^(?:to\s+trinh)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "TB": re.compile(r"^(?:thong\s+bao)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BC": re.compile(r"^(?:bao\s+cao)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "GM": re.compile(r"^(?:giay\s+moi)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "CV": re.compile(r"^(?:cong\s+van)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "HD": re.compile(r"^(?:hop\s+dong)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "PLHD": re.compile(r"^(?:phu\s+luc\s+hop\s+dong|phu\s+luc)\s*(?:ve\s+viec|ve|v/v)?\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCNCKT": re.compile(r"^(?:bao\s+cao\s+nghien\s+cuu\s+kha\s+thi|bcnckt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCNCTKT": re.compile(r"^(?:bao\s+cao\s+nghien\s+cuu\s+tien\s+kha\s+thi|bcnctkt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCKTKT": re.compile(r"^(?:bao\s+cao\s+kinh\s+te\s*\-?\s*ky\s+thuat|bcktkt)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCKS": re.compile(r"^(?:bao\s+cao\s+khao\s+sat|bcks)\s*[:\.\-]?\s*", re.IGNORECASE),
    "BCTD": re.compile(
        r"^(?:bao\s+cao\s+ket\s+qua|thong\s+bao\s+ket\s+qua|bao\s+cao|thong\s+bao|van\s+ban)\s+(?=tham\s+dinh\b)",
        re.IGNORECASE,
    ),
    "BCTT": re.compile(r"^(?:bao\s+cao\s+tham\s+tra|bctt)\s*[:\.\-]?\s*", re.IGNORECASE),
}
_PROJECT_TAIL_STRIP_RE = re.compile(
    r"\s+(?:thuoc|cua|tai)\s+du\s+an\b.*$",
    re.IGNORECASE,
)


def _trim_on_word_boundary(text: str, max_len: int) -> str:
    """Shorten `text` to <= `max_len` without slicing inside a word or number token (e.g. `2352` -> `235`)."""
    s = (text or "").strip(" _-.")
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    # If the very next char is a separator, `cut` already ends cleanly at a word boundary
    if max_len < len(s) and s[max_len] in "_- .":
        result = cut.rstrip(" _-.") or cut
    else:
        # Walk back to the last separator if it keeps >= 50% of budget
        last_sep = max(cut.rfind("-"), cut.rfind("_"), cut.rfind(" "))
        if last_sep >= max(6, int(max_len * 0.5)):
            trimmed = cut[:last_sep].rstrip(" _-.")
            result = trimmed or cut.rstrip(" _-.") or cut
        else:
            result = cut.rstrip(" _-.") or cut
    # Strip trailing dangling prepositions/connectors after trimming (e.g. "...Subsoil and" -> "...Subsoil")
    for _ in range(2):
        m_tail = re.search(r"([_\- ])([A-Za-z0-9]+)$", result)
        if not m_tail:
            break
        if m_tail.group(2).lower() in _DANGLING_TAIL_WORDS and m_tail.start() >= 10:
            result = result[: m_tail.start()].rstrip(" _-.")
        else:
            break
    return result or cut.rstrip(" _-.") or cut


def _resolve_minutes_code(
    doc_type: str | None,
    summary: str | None,
    fallback_stem: str = "",
) -> str:
    """Resolve specific Minutes code (`BBLV`, `BBNT`, `BBBG`, `BBKT`, `BBH`, or `BB`) to avoid redundant text."""
    up_type = to_matching_upper(doc_type or "")
    if up_type in _DOC_TYPE_CODE_MAP and _DOC_TYPE_CODE_MAP[up_type] != "BB":
        return _DOC_TYPE_CODE_MAP[up_type]
    probe = to_matching_upper(f"{summary or ''} {fallback_stem or ''}")
    if "NGHIEM THU" in probe or "BBNT" in probe:
        return "BBNT"
    if "LAM VIEC" in probe or "BBLV" in probe:
        return "BBLV"
    if "BAN GIAO" in probe or "BBBG" in probe:
        return "BBBG"
    if "KIEM TRA" in probe or "BBKT" in probe:
        return "BBKT"
    if "BIEN BAN HOP" in probe or "HOP GIAO BAN" in probe or "BBH" in probe:
        return "BBH"
    return "BB"


_DESIGN_STEP_EXPLICIT_TKBVTC_RE = re.compile(
    r"\bBUOC\s*[:\-]?\s*(?:HO\s+SO\s+)?(?:THIET\s+KE\s+|TK\s+)?(?:BAN\s+VE\s+THI\s+CONG|TKBVTC|BVTC)\b"
)
_DESIGN_STEP_EXPLICIT_TKKT_RE = re.compile(
    r"\bBUOC\s*[:\-]?\s*(?:HO\s+SO\s+)?(?:THIET\s+KE\s+KY\s+THUAT|HSTKKT|TKKT)\b"
)
_DESIGN_STEP_EXPLICIT_TKCS_RE = re.compile(
    r"\bBUOC\s*[:\-]?\s*(?:HO\s+SO\s+)?(?:THIET\s+KE\s+CO\s+SO|HSTKCS|TKCS)\b"
)
_DESIGN_TKBVTC_RE = re.compile(
    r"(?:THIET\s+KE\s+BAN\s+VE\s+THI\s+CONG|TK\s+BAN\s+VE\s+THI\s+CONG|BAN\s+VE\s+THI\s+CONG|"
    r"(?:^|[^A-Z0-9])(?:HSTKBVTC|TKBVTC|BVTC)(?:[^A-Z0-9]|$))"
)
_DESIGN_TKKT_RE = re.compile(
    r"(?:THIET\s+KE\s+KY\s+THUAT|(?:^|[^A-Z0-9])(?:HSTKKT|TKKT)(?:[^A-Z0-9]|$))"
)
_DESIGN_TKCS_RE = re.compile(
    r"(?:THIET\s+KE\s+CO\s+SO|(?:^|[^A-Z0-9])(?:HSTKCS|TKCS)(?:[^A-Z0-9]|$))"
)

_DESIGN_QUYEN_RE = re.compile(
    r"(?:^|[\s_\-:,\(\[]+)"
    r"(?:"
    r"Quyen[\s_\-\.:]+(?P<qnum>(?:(?:IX|IV|V?I{1,3}|X)|\d{1,2}[A-Za-z]?)(?:[\.\-/]\d{1,2}[A-Za-z]?){0,2})"
    r"|Q\.?(?P<qshort>(?:IX|IV|V?I{1,3}|X|\d{1,2}[A-Za-z]?)(?:[\.\-/]\d{1,2}[A-Za-z]?){0,2})"
    r")"
    r"(?=$|[\s_\-:,\.\)\]]+)",
    re.IGNORECASE,
)
_DESIGN_TAP_RE = re.compile(
    r"(?:^|[\s_\-:,\(\[]+)"
    r"Tap[\s_\-\.:]+(?P<tnum>(?:IX|IV|V?I{1,3}|X|\d{1,2}[A-Za-z]?)(?:[\.\-/]\d{1,2}[A-Za-z]?){0,1})"
    r"(?=$|[\s_\-:,\.\)\]]+)",
    re.IGNORECASE,
)
_DESIGN_INLINE_CODE_NOISE_RE = re.compile(
    r"\b(?:\d{2,4}-[A-Za-z]{2,8}-\d{2,5}(?:-[A-Za-z0-9\.]{1,8})*|"
    r"[A-Za-z]{3,8}-\d{2,5}(?:-[A-Za-z0-9\.]{1,8})+|"
    r"[A-Za-z]{3,8}\d{1,4}-\d{1,5}(?:-[A-Za-z0-9\.]{1,8})*)\b",
    re.IGNORECASE,
)
_STRAY_PLACEHOLDER_TOKEN_RE = re.compile(r"\b(?:KhongSo|PVB)\b", re.IGNORECASE)
_DESIGN_PAREN_STEP_RE = re.compile(
    r"\(\s*(?:Buoc\s*[:\-]?\s*)?(?:Ho\s+so\s+)?(?:"
    r"Thiet\s+ke\s+(?:ban\s+ve\s+thi\s+cong|ky\s+thuat|co\s+so)|"
    r"TK\s+ban\s+ve\s+thi\s+cong|Ban\s+ve\s+thi\s+cong|"
    r"HSTKKT|TKBVTC|TKKT|TKCS|BVTC|HSTK"
    r")\s*\)",
    re.IGNORECASE,
)
_DESIGN_BUOC_PHRASE_RE = re.compile(
    r"(?:^|[\s\-–—:,;]+)(?:Buoc\s*[:\-]?\s*)(?:Ho\s+so\s+)?(?:"
    r"Thiet\s+ke\s+(?:ban\s+ve\s+thi\s+cong|ky\s+thuat|co\s+so)|"
    r"TK\s+ban\s+ve\s+thi\s+cong|Ban\s+ve\s+thi\s+cong|"
    r"HSTKKT|TKBVTC|TKKT|TKCS|BVTC|HSTK"
    r")\b",
    re.IGNORECASE,
)
_DESIGN_STAGE_BOILERPLATE_RE = re.compile(
    r"\b(?:"
    r"Ho\s+so\s+thiet\s+ke\s+(?:buoc\s+)?(?:thiet\s+ke\s+)?(?:ban\s+ve\s+thi\s+cong|ky\s+thuat|co\s+so)|"
    r"Ho\s+so\s+thiet\s+ke|"
    r"Thiet\s+ke\s+ban\s+ve\s+thi\s+cong|"
    r"TK\s+ban\s+ve\s+thi\s+cong|"
    r"Thiet\s+ke\s+ky\s+thuat|"
    r"Thiet\s+ke\s+co\s+so|"
    r"HSTKKT|TKBVTC|TKKT|TKCS|HSTK|BVTC"
    r")\b",
    re.IGNORECASE,
)
_DESIGN_DRAWING_BOILERPLATE_RE = re.compile(
    r"\bBan\s+ve\s+(?:thiet\s+ke|thi\s+cong)\b",
    re.IGNORECASE,
)
_DESIGN_LEAD_FILLER_RE = re.compile(
    r"^(?:Hang\s+muc|Du\s+an|Cong\s+trinh)\s*[:\.\-]?\s*",
    re.IGNORECASE,
)
_DESIGN_PAREN_PROJECT_RE = re.compile(
    r"\(\s*(?:Thuoc\s+)?(?:Du\s+an|Cong\s+trinh)\b[^\)]*\)",
    re.IGNORECASE,
)


def _normalize_vol_number(raw_num: str) -> str:
    segs = [s.strip().upper() for s in re.split(r"[\.\-/_]+", raw_num or "") if s.strip()]
    return "-".join(segs)


def _resolve_design_stage_code(
    doc_type: str | None,
    summary: str | None,
    fallback_stem: str = "",
) -> str:
    """Resolve concise design stage prefix (`HSTKKT`, `TKBVTC`, `TKCS`, or fallback `HSTK`/`CDKT`/`BT`/`BV`/`DT`)."""
    up_type = to_matching_upper(doc_type or "")
    up_sum = to_matching_upper(summary or "")
    up_fb = to_matching_upper((fallback_stem or "").replace("_", " ").replace("-", " "))

    # 1. Explicit "Bước: ..." clause in summary or filename has highest fidelity
    for txt in (up_sum, up_fb):
        if not txt:
            continue
        if _DESIGN_STEP_EXPLICIT_TKBVTC_RE.search(txt):
            return "TKBVTC"
        if _DESIGN_STEP_EXPLICIT_TKKT_RE.search(txt):
            return "HSTKKT"
        if _DESIGN_STEP_EXPLICIT_TKCS_RE.search(txt):
            return "TKCS"

    # 2. Explicit stage in doc_type itself
    if up_type in ("THIET KE BAN VE THI CONG", "HO SO THIET KE BAN VE THI CONG"):
        return "TKBVTC"
    if up_type in ("THIET KE KY THUAT", "HO SO THIET KE KY THUAT"):
        return "HSTKKT"
    if up_type in ("THIET KE CO SO", "HO SO THIET KE CO SO"):
        return "TKCS"

    # 3. General stage mention in summary, then fallback stem
    for txt in (up_sum, up_fb):
        if not txt:
            continue
        if _DESIGN_TKBVTC_RE.search(txt):
            return "TKBVTC"
        if _DESIGN_TKKT_RE.search(txt):
            return "HSTKKT"
        if _DESIGN_TKCS_RE.search(txt):
            return "TKCS"

    # 4. No design stage mentioned -> clean type code
    if up_type == "CHI DAN KY THUAT":
        return "CDKT"
    if up_type in ("BAN TINH", "BANG TINH", "BAN TINH KET CAU"):
        return "BT"
    if up_type in ("DU TOAN", "DU TOAN / BANG GIA", "BANG GIA"):
        return "DT"
    if up_type in ("BAN VE", "BAN VE THIET KE", "BAN VE THI CONG"):
        return "BV"
    if up_type == "THUYET MINH" and "THIET KE" not in f"{up_sum} {up_fb}":
        return "TM"
    return "HSTK"


def _extract_design_volume_tag(text: str | None) -> tuple[str, str]:
    """Extract compact volume/book tag (`QI`, `QII-1`, `Tap-I`, `Tap-II-Q1`) and return `(tag, remaining_text)`."""
    ascii_txt = strip_accents(text or "").strip()
    if not ascii_txt:
        return "", ""

    q_num = ""
    t_num = ""
    work = ascii_txt

    m_q = _DESIGN_QUYEN_RE.search(work)
    if m_q:
        raw_q = m_q.group("qnum") or m_q.group("qshort") or ""
        # Require uppercase Q for shorthand (`QI`, `QII-1`, `Q1`) so lowercase prose words never misfire
        if m_q.group("qshort") and "Q" not in m_q.group(0):
            m_q = None
        else:
            q_num = _normalize_vol_number(raw_q)
            work = (work[: m_q.start()] + " " + work[m_q.end() :]).strip()

    m_t = _DESIGN_TAP_RE.search(work)
    if m_t:
        t_num = _normalize_vol_number(m_t.group("tnum") or "")
        work = (work[: m_t.start()] + " " + work[m_t.end() :]).strip()

    tag = ""
    if t_num and q_num:
        if q_num == t_num or q_num.startswith(f"{t_num}-"):
            tag = f"Q{q_num}"
        else:
            tag = f"Tap-{t_num}-Q{q_num}"
    elif q_num:
        tag = f"Q{q_num}"
    elif t_num:
        tag = f"Tap-{t_num}"

    work = re.sub(r"\s+", " ", work).strip(" _-:;,./")
    return tag, work


def _clean_design_content_summary(
    text: str | None,
    *,
    stage_code: str,
    has_volume_tag: bool,
) -> str:
    """Strip redundant stage/drawing/project boilerplate from a design dossier title while keeping core items."""
    ascii_txt = strip_accents(text or "").strip()
    if not ascii_txt:
        return ""
    ascii_txt = _SUMMARY_LEAD_RE.sub("", ascii_txt).strip()
    ascii_txt = _DESIGN_INLINE_CODE_NOISE_RE.sub(" ", ascii_txt)
    ascii_txt = _STRAY_PLACEHOLDER_TOKEN_RE.sub(" ", ascii_txt)
    ascii_txt = _DESIGN_PAREN_STEP_RE.sub(" ", ascii_txt)
    ascii_txt = _DESIGN_PAREN_PROJECT_RE.sub(" ", ascii_txt)
    ascii_txt = _DESIGN_BUOC_PHRASE_RE.sub(" ", ascii_txt)
    # Normalize separators to spaces so multi-word regexes also match hyphen/underscore stems
    work = re.sub(r"[_\-\s]+", " ", ascii_txt).strip(" :;,./")

    def _word_count(s: str) -> int:
        return len([w for w in re.split(r"[^A-Za-z0-9]+", s) if w])

    # Remove redundant stage phrases (e.g. "Ho so thiet ke", "Thiet ke ky thuat", "TKBVTC")
    no_stage = _DESIGN_STAGE_BOILERPLATE_RE.sub(" ", work)
    no_stage = re.sub(r"\s+", " ", no_stage).strip(" :;,./")
    if _word_count(no_stage) >= 1:
        work = no_stage
    else:
        return ""

    # Remove redundant "Ban ve thiet ke" / "Ban ve thi cong" (or leading "Ban ve" when volume tag / BV already sets context)
    if has_volume_tag or stage_code == "BV":
        cand = _DESIGN_DRAWING_BOILERPLATE_RE.sub(" ", work)
        cand = re.sub(r"\s+", " ", cand).strip(" :;,./")
        if _word_count(cand) >= 2:
            work = cand
        cand2 = re.sub(r"^Ban\s+ve\s+", "", work, flags=re.IGNORECASE).strip(" :;,./")
        if _word_count(cand2) >= 2:
            work = cand2
    else:
        work = _DESIGN_DRAWING_BOILERPLATE_RE.sub("Ban ve", work)
        work = re.sub(r"\s+", " ", work).strip(" :;,./")

    # Strip redundant leading "Chi dan ky thuat" ONLY when stage_code itself is CDKT and substantive item remains
    if stage_code == "CDKT":
        cand = re.sub(r"^Chi\s+dan\s+ky\s+thuat\s*", "", work, flags=re.IGNORECASE).strip(" :;,./")
        if _word_count(cand) >= 2:
            work = cand
    elif stage_code == "BT":
        cand = re.sub(r"^Ban[g]?\s+tinh\s*", "", work, flags=re.IGNORECASE).strip(" :;,./")
        if _word_count(cand) >= 2:
            work = cand

    # Strip leading generic wrappers ("Hang muc:", "Du an ...", "Cong trinh ...") when item name remains
    for _ in range(2):
        cand = _DESIGN_LEAD_FILLER_RE.sub("", work).strip(" :;,./")
        if cand != work and _word_count(cand) >= 2:
            work = cand
        else:
            break

    # Strip trailing "thuoc du an ..." / "cua du an ..."
    cand_proj = _PROJECT_TAIL_STRIP_RE.sub("", work).strip(" :;,./")
    if _word_count(cand_proj) >= 2:
        work = cand_proj

    # Clean dangling standalone "buoc" left after stage stripping
    cand_buoc = re.sub(r"(?:^|\s)buoc(?:\s|$)", " ", work, flags=re.IGNORECASE)
    cand_buoc = re.sub(r"\s+", " ", cand_buoc).strip(" :;,./")
    if _word_count(cand_buoc) >= 1:
        work = cand_buoc

    return work.strip(" :;,./")


def _shorten_contract_party(raw_party: str) -> str:
    """Turn a stakeholder/company/bank name into a crisp tag (e.g. 'Ban', 'VPB', 'TVGS', 'Alpha', 'MienTrung')."""
    raw = strip_accents(raw_party or "").strip(" .,:;-–—")
    if not raw:
        return ""
    cleaned = re.sub(r"\([^\)]*\)", " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .,:;-–—")
    up = to_matching_upper(cleaned)
    # 1. Brand / standard Ban QLDA stakeholder codes (Ban, VPB, BIDV, TVGS, UBND...)
    for phrase, abbr in _STAKEHOLDER_BRAND_MAP:
        if re.search(rf"(?:^|[^A-Z0-9]){re.escape(phrase)}(?:[^A-Z0-9]|$)", up):
            return abbr
    # 2. Parenthesized uppercase acronym like '(TEDI)' (ignoring generic role labels)
    for m_par in re.finditer(r"\(([A-Za-z0-9\-]{2,12})\)", raw):
        token = m_par.group(1).strip()
        if token.upper() not in ("BENA", "BENB", "MUA", "BAN", "CDT", "NT") and any(
            ch.isupper() for ch in token
        ):
            return token
    stripped = _ORG_PREFIX_STRIP_RE.sub("", up).strip()
    if stripped:
        filler_trimmed = _ORG_FILLER_LEAD_RE.sub("", stripped).strip()
        if len([w for w in re.split(r"[^A-Za-z0-9]+", filler_trimmed) if w]) >= 1:
            stripped = filler_trimmed
    core = stripped or up
    words = [w for w in re.split(r"[^A-Za-z0-9]+", core) if w]
    if not words:
        return ""
    picked = words[:3]
    parts: list[str] = []
    for w in picked:
        if w.upper() in _PRESERVE_UPPER_ACRONYMS:
            parts.append(w.upper())
        else:
            parts.append(w[:1].upper() + w[1:].lower())
    tag = "".join(parts)
    return tag[:16]


def _extract_contract_parties_slug(
    issuer_name: str | None,
    summary: str | None,
    *,
    fallback_stem: str = "",
    max_parties: int = 3,
) -> tuple[str, bool]:
    """Extract compact stakeholder list ('Ban-VPB-MienTrung', 'SongHong-MinhPhat'). Returns `(slug, has_multi)`."""
    raw_parties: list[str] = []
    if issuer_name:
        cleaned_iss = re.sub(r"\s+", " ", issuer_name).strip()
        split_parts = re.split(
            r"\s*(?:[,;]|[-–—&/]|\bv[àa]\b)\s*",
            cleaned_iss,
            flags=re.IGNORECASE,
        )
        split_parts = [p.strip(" .,:;-–—") for p in split_parts if p and p.strip(" .,:;-–—")]
        if len(split_parts) >= 2:
            raw_parties = split_parts[:max_parties]

    if len(raw_parties) < 2 and summary:
        m = _SUMMARY_PARTIES_CLAUSE_RE.search(summary)
        if m:
            p1 = m.group("p1").strip(" .,:;-–—")
            p2 = m.group("p2").strip(" .,:;-–—")
            if p1 and p2:
                raw_parties = [p1, p2]

    if not raw_parties:
        for src_txt in (summary or "", fallback_stem.replace("_", " ")):
            m_with = _MINUTES_WITH_PARTY_RE.search(src_txt)
            if m_with:
                party_txt = m_with.group("party").strip(" .,:;-–—")
                if party_txt:
                    if issuer_name:
                        raw_parties = [issuer_name, party_txt]
                    else:
                        raw_parties = [party_txt]
                    break

    if not raw_parties and issuer_name:
        raw_parties = [issuer_name]

    tags: list[str] = []
    seen_low: set[str] = set()
    for p in raw_parties:
        t = _shorten_contract_party(p)
        if t and t.lower() not in seen_low:
            seen_low.add(t.lower())
            tags.append(t)
        if len(tags) >= max_parties:
            break

    if len(tags) >= 2:
        joined = "-".join(tags)
        return _trim_on_word_boundary(joined, 38), True
    if len(tags) == 1:
        return tags[0][:24], False
    return "", False


def _strip_doc_type_from_contract_number(type_code: str, doc_num_slug: str) -> str:
    """Remove redundant embedded `PLHD`/`HD` segment from contract number when leading type is already printed."""
    if not doc_num_slug:
        return ""
    segs = [s for s in doc_num_slug.split("-") if s]
    tc = type_code.upper()
    drop_set = {tc}
    if tc == "HD":
        drop_set.update({"HDMB", "HDTC", "HDTV", "HDXL", "HDKT"})
    filtered = [s for s in segs if s.upper() not in drop_set]
    return "-".join(filtered) if filtered else doc_num_slug


_CN_PINYIN_NUM_MAP: dict[str, int] = {
    "YI": 1, "ER": 2, "SAN": 3, "SI": 4, "WU": 5, "LIU": 6, "QI": 7, "BA": 8, "JIU": 9, "SHI": 10,
    "SHIYI": 11, "SHIER": 12, "SHISAN": 13, "SHISI": 14, "SHIWU": 15, "SHILIU": 16,
    "SHIQI": 17, "SHIBA": 18, "SHIJIU": 19, "ERSHI": 20, "ERSHIYI": 21, "ERSHIER": 22,
    "ERSHISAN": 23, "ERSHISI": 24, "ERSHIWU": 25,
}
_CN_HANZI_NUM_MAP: dict[str, int] = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    "十一": 11, "十二": 12, "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17,
    "十八": 18, "十九": 19, "二十": 20, "二十一": 21, "二十二": 22, "二十三": 23, "二十四": 24, "二十五": 25,
}
_CN_PINYIN_YUAN_RE = re.compile(r"(YI|ER|SAN|SI|WU|LIU)YUAN", re.IGNORECASE)
_CN_PINYIN_GONGSI_RE = re.compile(
    r"(ERSHI(?:YI|ER|SAN|SI|WU)|SHI(?:YI|ER|SAN|SI|WU|LIU|QI|BA|JIU)?|YI|ER|SAN|SI|WU|LIU|QI|BA|JIU)GONGSI",
    re.IGNORECASE,
)
_CN_PINYIN_JU_RE = re.compile(
    r"(ERSHI(?:YI|ER|SAN|SI|WU)|SHI(?:YI|ER|SAN|SI|WU|LIU|QI|BA|JIU)?|YI|ER|SAN|SI|WU|LIU|QI|BA|JIU)JU",
    re.IGNORECASE,
)
_CN_DOC_SEQ_RE = re.compile(r"[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*(\d{1,6})\s*号?")


def _resolve_cn_railway_org_code(
    doc_number: str | None = None,
    issuer_name: str | None = None,
) -> str:
    """Resolve compact Vietnamese code (`V4`, `V2`, `CT3`, `Cuc3`...) for Chinese railway institutes/companies."""
    raw_combined = f"{doc_number or ''} {issuer_name or ''}"
    up_ascii = to_matching_upper(raw_combined)

    # 1. Design Institutes: Viện Khảo sát và Thiết kế số N / Tứ Viện / SIYUAN / FSDI / 四院 -> V1..V6
    m_v_vn = re.search(
        r"\bVIEN\s+(?:KHAO\s+SAT\s+(?:VA\s+)?)?THIET\s+KE\s+(?:SO\s+)?(\d{1,2})\b",
        up_ascii,
    )
    if m_v_vn:
        return f"V{int(m_v_vn.group(1))}"
    for phrase, code in (
        ("NHAT VIEN", "V1"),
        ("NHI VIEN", "V2"),
        ("TAM VIEN", "V3"),
        ("TU VIEN", "V4"),
        ("NGU VIEN", "V5"),
        ("FSDI", "V4"),
        ("CREEC", "V2"),
        ("CRDC", "V3"),
    ):
        if re.search(rf"(?:^|[^A-Z0-9]){phrase}(?:[^A-Z0-9]|$)", up_ascii):
            return code
    m_py_y = _CN_PINYIN_YUAN_RE.search(up_ascii)
    if m_py_y:
        n = _CN_PINYIN_NUM_MAP.get(m_py_y.group(1).upper())
        if n:
            return f"V{n}"
    m_hz_y = re.search(r"第?([一二三四五六])(?:勘察设计)?院", raw_combined)
    if m_hz_y:
        n = _CN_HANZI_NUM_MAP.get(m_hz_y.group(1))
        if n:
            return f"V{n}"

    # 2. Engineering Companies: Công ty (Hữu hạn Tập đoàn ...) số N / SANGONGSI / 三公司 -> CT1..CT25
    m_ct_vn = re.search(
        r"\bCONG\s+TY\s+(?:HUU\s+HAN\s+)?(?:TAP\s+DOAN\s+)?(?:DUONG\s+SAT\s+TRUNG\s+QUOC\s+)?(?:XAY\s+DUNG\s+)?(?:SO\s+)?(\d{1,2})\b",
        up_ascii,
    )
    if m_ct_vn:
        return f"CT{int(m_ct_vn.group(1))}"
    m_py_gs = _CN_PINYIN_GONGSI_RE.search(up_ascii)
    if m_py_gs:
        n = _CN_PINYIN_NUM_MAP.get(m_py_gs.group(1).upper())
        if n:
            return f"CT{n}"
    m_hz_gs = re.search(r"([一二三四五六七八九十]{1,3}|\d{1,2})公司", raw_combined)
    if m_hz_gs:
        tok = m_hz_gs.group(1)
        n = int(tok) if tok.isdigit() else _CN_HANZI_NUM_MAP.get(tok)
        if n:
            return f"CT{n}"

    # 3. Engineering Bureaus: Cục số N / Tập đoàn Cục N / SANJU / 中铁三局 -> Cuc1..Cuc25
    m_cuc_vn = re.search(
        r"\b(?:TAP\s+DOAN\s+)?CUC\s+(?:SO\s+)?(\d{1,2})\b",
        up_ascii,
    )
    if m_cuc_vn:
        return f"Cuc{int(m_cuc_vn.group(1))}"
    m_py_ju = _CN_PINYIN_JU_RE.search(up_ascii)
    if m_py_ju:
        n = _CN_PINYIN_NUM_MAP.get(m_py_ju.group(1).upper())
        if n:
            return f"Cuc{n}"
    m_hz_ju = re.search(r"中铁([一二三四五六七八九十]{1,3}|\d{1,2})局", raw_combined)
    if m_hz_ju:
        tok = m_hz_ju.group(1)
        n = int(tok) if tok.isdigit() else _CN_HANZI_NUM_MAP.get(tok)
        if n:
            return f"Cuc{n}"

    return ""


def _compact_cn_bilingual_doc_number(
    raw_doc_number: str | None,
    doc_num_slug: str,
    issuer_name: str | None,
) -> str:
    """Turn verbose bilingual CN-VN doc numbers like `068/2026/SIYUANLAOHEHAIYAN` or `四院老河海研〔2026〕068号`
    into crisp Vietnamese shorthand (`068-V4`, `012-V2`, `005-CT3`, `018-Cuc3`) for filenames while preserving
    full original numbers in SQLite/Excel. Standard Vietnamese numbers (e.g. `2591/BQLDA-DA5`) are untouched."""
    raw = (raw_doc_number or "").strip()
    if not raw and not doc_num_slug:
        return doc_num_slug
    org_code = _resolve_cn_railway_org_code(raw, issuer_name)
    if not org_code:
        return doc_num_slug

    raw_up = to_matching_upper(raw)
    has_cn_chars = bool(re.search(r"[\u4e00-\u9fff]", raw))
    has_cn_pinyin_or_code = bool(
        _CN_PINYIN_YUAN_RE.search(raw_up)
        or _CN_PINYIN_GONGSI_RE.search(raw_up)
        or _CN_PINYIN_JU_RE.search(raw_up)
        or re.search(r"(?:^|[^A-Z0-9])(?:FSDI|CREEC|CRDC)(?:[^A-Z0-9]|$)", raw_up)
    )
    is_bare_num_or_year = bool(re.fullmatch(r"\d{1,6}(?:[\-/](?:19|20)\d{2})?", doc_num_slug))
    if not (has_cn_chars or has_cn_pinyin_or_code or is_bare_num_or_year):
        return doc_num_slug

    # Extract sequence number (e.g. "068" from "068/2026/SIYUANLAOHEHAIYAN" or "四院老河海研〔2026〕068号")
    m_cn_seq = _CN_DOC_SEQ_RE.search(raw)
    if m_cn_seq:
        return f"{m_cn_seq.group(1)}-{org_code}"
    m_lead = re.match(r"^(\d{1,6})(?:[\-/]|$)", doc_num_slug)
    if m_lead:
        return f"{m_lead.group(1)}-{org_code}"
    return doc_num_slug


def _slug_issuer(issuer_name: str | None, *, omit_empty: bool = True) -> str:
    raw = strip_accents(issuer_name or "").strip()
    if not raw:
        return "" if omit_empty else "CoQuan"
    cn_org = _resolve_cn_railway_org_code(None, issuer_name)
    if cn_org:
        return cn_org
    up = to_matching_upper(raw)
    for phrase, abbr in _ISSUER_SHORT_MAP:
        if phrase in up:
            return strip_accents(abbr)
    words = [w for w in re.split(r"[^A-Za-z0-9]+", raw) if w]
    if not words:
        return "" if omit_empty else "CoQuan"
    if len(words) <= 2:
        return "_".join(words)[:24]
    # Compact acronym for long agency names
    acronym = "".join(w[0].upper() for w in words[:8] if w)
    return acronym[:16] or ("" if omit_empty else "CoQuan")


def _normalize_summary_word_casing(words: list[str]) -> list[str]:
    """Convert noisy ALL-CAPS multi-word prose into clean Sentence case while preserving acronyms/codes."""
    alpha_words = [w for w in words if any(ch.isalpha() for ch in w)]
    if len(alpha_words) < 3:
        return words
    alpha_chars = [ch for w in alpha_words for ch in w if ch.isalpha()]
    if len(alpha_chars) < 10:
        return words
    upper_ratio = sum(1 for ch in alpha_chars if ch.isupper()) / len(alpha_chars)
    if upper_ratio < 0.65:
        return words
    normalized: list[str] = []
    for w in words:
        up = w.upper()
        if up in _PRESERVE_MIXED_ACRONYMS:
            normalized.append(_PRESERVE_MIXED_ACRONYMS[up])
        elif up in _PRESERVE_UPPER_ACRONYMS or (any(ch.isdigit() for ch in w) and any(ch.isalpha() for ch in w)):
            normalized.append(up)
        else:
            normalized.append(w.lower())
    return normalized


def _slug_summary(
    summary: str | None,
    fallback_stem: str,
    max_words: int = 14,
    *,
    word_separator: str = " ",
    doc_type_code: str | None = None,
    compress_shorthands: bool = True,
) -> str:
    sep = word_separator if word_separator in SUPPORTED_RENAME_SEPARATORS else " "
    raw_summary = (summary or "").strip()
    ascii_txt = strip_accents(raw_summary).strip()
    ascii_txt = _SUMMARY_LEAD_RE.sub("", ascii_txt).strip()
    if ascii_txt and doc_type_code:
        rx = _DOC_TYPE_REDUNDANT_PREFIX_RE.get(doc_type_code.upper())
        if rx is not None:
            deduped = rx.sub("", ascii_txt).strip()
            if len([w for w in re.split(r"[^A-Za-z0-9]+", deduped) if w]) >= 2:
                ascii_txt = deduped
    if ascii_txt:
        trimmed_filler = _SUMMARY_FILLER_LEAD_RE.sub("", ascii_txt).strip()
        if len([w for w in re.split(r"[^A-Za-z0-9]+", trimmed_filler) if w]) >= 4:
            ascii_txt = trimmed_filler
        trimmed_proj = _PROJECT_TAIL_STRIP_RE.sub("", ascii_txt).strip(" ,;:-")
        if len([w for w in re.split(r"[^A-Za-z0-9]+", trimmed_proj) if w]) >= 3:
            ascii_txt = trimmed_proj
        if compress_shorthands:
            ascii_txt = _compress_summary_shorthands(ascii_txt)
    # If summary had ONLY CJK / non-Latin characters, translate common technical phrases before falling back
    latin_words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_txt) if w]
    if not latin_words and raw_summary and _CJK_CHAR_RE.search(raw_summary):
        cjk_translated = translate_common_cjk_title(raw_summary)
        if cjk_translated:
            ascii_txt = cjk_translated
            latin_words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_txt) if w]
    if not latin_words:
        fb_raw = (fallback_stem or "").strip()
        if fb_raw and _CJK_CHAR_RE.search(fb_raw):
            fb_trans = translate_common_cjk_title(fb_raw)
            ascii_txt = fb_trans or strip_accents(fb_raw).strip()
        else:
            ascii_txt = strip_accents(fb_raw).strip()
    ascii_txt = _STRAY_PLACEHOLDER_TOKEN_RE.sub(" ", ascii_txt).strip()
    words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_txt) if w]
    if not words:
        return "Van-ban" if sep == "-" else ("Van ban" if sep == " " else "Van_ban")
    words = _normalize_summary_word_casing(words)
    # Restore uppercase Roman numerals (`Tap-viii` -> `Tap-VIII`, `Quyen-ii` -> `Quyen-II`, `Phan-iii` -> `Phan-III`)
    _roman_set = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"}
    _roman_leads = {"tap", "quyen", "phan", "muc", "luc", "chuong", "goi"}
    for idx in range(1, len(words)):
        if words[idx - 1].lower() in _roman_leads and words[idx].upper() in _roman_set:
            words[idx] = words[idx].upper()
    limit_words = max(3, int(max_words or 14))
    selected = words[:limit_words]
    was_truncated = len(words) > limit_words
    # Allow up to +2 grace words to avoid chopping a capitalized proper noun (e.g. "Le Hong" -> "Le Hong Vinh", "Cam" -> "Cam Ly")
    # or an incomplete 2-word core phrase ("trong pham" -> "trong pham vi GPMB").
    grace_used = 0
    while was_truncated and grace_used < 2 and len(selected) < len(words):
        nxt = words[len(selected)]
        prev = selected[-1]
        is_proper_cont = bool(prev[:1].isupper() and nxt[:1].isupper() and prev.upper() not in _PRESERVE_UPPER_ACRONYMS)
        is_phrase_cont = (prev.lower() == "pham" and nxt.lower() == "vi") or (
            prev.lower() == "vi" and nxt.upper() in ("GPMB", "TKBVTC", "TKKT", "BCNCKT")
        )
        if is_proper_cont or is_phrase_cont:
            selected.append(nxt)
            grace_used += 1
        else:
            break
    # If truncation landed right on "va" (e.g. "mo vat lieu va | bai do thai"), complete the paired phrase (up to 3 words)
    if len(words) > len(selected) and selected and selected[-1].lower() == "va":
        rem = words[len(selected) :]
        take: list[str] = []
        for w in rem[:3]:
            if w.lower() in _DANGLING_TAIL_WORDS:
                break
            take.append(w)
        if len(take) >= 2 and len(" ".join(selected + take)) <= 78:
            selected.extend(take)
    # Strip trailing dangling prepositions/connectors if truncated so filename never ends mid-clause
    if len(words) > len(selected):
        while len(selected) > 4 and selected[-1].lower() in _DANGLING_TAIL_WORDS:
            selected.pop()
    if selected:
        selected[0] = selected[0][:1].upper() + selected[0][1:]
    joined = sep.join(selected)
    if sep == "_":
        joined = _NON_TOKEN_CHARS_RE.sub("_", joined)
        return _MULTI_UNDERSCORE_RE.sub("_", joined).strip("_") or "Van_ban"
    if sep == " ":
        joined = re.sub(r"[^A-Za-z0-9\- ]+", " ", joined)
        return _MULTI_SPACE_RE.sub(" ", joined).strip(" -_") or "Van ban"
    joined = re.sub(r"[^A-Za-z0-9\-]+", "-", joined)
    return _MULTI_DASH_RE.sub("-", joined).strip("-") or "Van-ban"


def _parse_iso_date_obj(issue_date: str | None) -> date | None:
    raw = (issue_date or "").strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _slug_issue_date(
    issue_date: str | None,
    *,
    date_format: str = RENAME_DATE_FMT_YYMMDD,
    omit_empty: bool = True,
) -> str:
    fmt = (date_format or RENAME_DATE_FMT_YYMMDD).strip().upper()
    if fmt not in SUPPORTED_RENAME_DATE_FORMATS:
        fmt = RENAME_DATE_FMT_YYMMDD
    parsed = _parse_iso_date_obj(issue_date)
    if parsed is not None:
        if fmt == RENAME_DATE_FMT_YYMMDD:
            return parsed.strftime("%y%m%d")
        if fmt == RENAME_DATE_FMT_YYYYMMDD:
            return parsed.strftime("%Y%m%d")
        if fmt == RENAME_DATE_FMT_DOT:
            return parsed.strftime("%y.%m.%d")
        return parsed.isoformat()
    if omit_empty:
        return ""
    if fmt == RENAME_DATE_FMT_YYMMDD:
        return "000000"
    if fmt == RENAME_DATE_FMT_YYYYMMDD:
        return "00000000"
    if fmt == RENAME_DATE_FMT_DOT:
        return "00.00.00"
    return "0000-00-00"


def sanitize_target_filename(filename: str, *, fallback_ext: str = ".pdf") -> str:
    """Sanitize a user-edited target filename for Windows safety and preserve extension."""
    cleaned = Path(filename.strip()).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", cleaned).strip(" .")
    if not cleaned:
        cleaned = f"Van_ban{fallback_ext}"
    if not Path(cleaned).suffix:
        cleaned = f"{cleaned}{fallback_ext}"
    return cleaned


# Classic Windows MAX_PATH is 260 chars (incl. drive + NUL). Keep generated full paths <= 250 so
# Explorer, Office, Adobe Reader, Zalo, backup tools... can still open the renamed files.
MAX_SAFE_FULL_PATH = 250
_SUFFIX_RESERVE = 4  # room for `_1` .. `_99` anti-collision suffixes


def fit_filename_to_path_limit(
    dest_dir: Path | str,
    filename: str,
    *,
    limit: int = MAX_SAFE_FULL_PATH,
) -> str:
    """Shorten `filename` (keeping its extension) so `dest_dir/filename` stays within `limit` chars.

    Returns the name unchanged when it already fits, or when the folder path itself is so deep that
    fewer than 12 characters would remain (the caller then reports a clear 'path too long' error).
    """
    dir_len = len(str(dest_dir).rstrip("\\/")) + 1
    if dir_len + len(filename) + _SUFFIX_RESERVE <= limit:
        return filename
    ext = Path(filename).suffix
    stem = filename[: len(filename) - len(ext)] if ext else filename
    avail = limit - dir_len - len(ext) - _SUFFIX_RESERVE
    if avail < 12:
        return filename
    m_lang = _TRAILING_STD_LANG_TAG_RE.search(stem)
    if m_lang and avail > len(m_lang.group(0)) + 10:
        lang_tail = m_lang.group(0).rstrip()
        base_stem = stem[: m_lang.start()].rstrip(" _-.")
        trimmed = _trim_on_word_boundary(base_stem, avail - len(lang_tail))
        return f"{trimmed}{lang_tail}{ext}"
    trimmed = _trim_on_word_boundary(stem, avail)
    return f"{trimmed}{ext}"


def _is_path_too_long_error(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and getattr(exc, "winerror", None) in (3, 206)


def _path_too_long_message(dest_dir: Path) -> str:
    return (
        f"Đường dẫn quá dài so với giới hạn 260 ký tự của Windows (thư mục dài {len(str(dest_dir))} ký tự). "
        "Hãy rút ngắn tên thư mục chứa hoặc chọn Chế độ 2/3 với thư mục đích ngắn hơn."
    )


def _cleanup_rendered_stem(stem: str) -> str:
    """Collapse duplicate adjacent separators left behind when optional placeholders are empty."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"[_ ]+-[_ ]+|_-\s*|\s*-_", "_", cleaned)
    cleaned = re.sub(r"_\s+|\s+_", "_", cleaned)
    cleaned = cleaned.strip(" _-.")
    return cleaned or "Van_ban"


def build_standardized_filename(
    original_name: str | Path,
    *,
    issue_date: str | None = None,
    doc_type: str | None = None,
    doc_number: str | None = None,
    issuer_name: str | None = None,
    summary: str | None = None,
    document_language: str | None = None,
    source_path: str | Path | None = None,
    tokens: Sequence[str] | None = None,
    max_summary_words: int | None = None,
    max_name_length: int | None = None,
    date_format: str | None = None,
    field_separator: str | None = None,
    summary_separator: str | None = None,
    dedupe_doc_type: bool | None = None,
    omit_empty_placeholders: bool | None = None,
    custom_template: str | None = None,
    rename_config: AutoRenameConfig | None = None,
) -> str:
    """Build compact Option A or personally customized filename from metadata + AutoRenameConfig.

    Option A defaults:
    - Date format: `YYMMDD` (6 chars, e.g. `260722`)
    - Field separator: `_`, summary word joiner: `-`, max summary words: `8`
    - Deduplicate `doc_type` when embedded in `doc_number` (e.g. `125-QD-UBND` drops leading `QD_`)
    - Omit empty placeholders (`000000` / `KhongSo`) automatically
    - Supports full personal `custom_template` using `{date}`, `{doc_type}`, `{doc_number}`,
      `{issuer}`, `{summary}`, `{yyyy}`, `{yy}`, `{mm}`, `{dd}` (and Vietnamese aliases `{ngay}`,
      `{loai}`, `{so}`, `{co_quan}`, `{trich_yeu}`).
    """
    orig_path = Path(str(original_name))
    ext = orig_path.suffix.lower() or ".pdf"

    eff_tokens = (
        tokens
        if tokens is not None
        else (rename_config.tokens if rename_config is not None else DEFAULT_RENAME_TOKENS)
    )
    active_tokens = [t for t in eff_tokens if t in ALL_RENAME_TOKENS] or list(DEFAULT_RENAME_TOKENS)

    eff_date_fmt = (
        date_format
        if date_format is not None
        else (rename_config.date_format if rename_config is not None else RENAME_DATE_FMT_YYMMDD)
    )
    eff_field_sep = (
        field_separator
        if field_separator is not None
        else (rename_config.field_separator if rename_config is not None else "_")
    )
    if eff_field_sep not in SUPPORTED_RENAME_SEPARATORS:
        eff_field_sep = "_"

    eff_summary_sep = (
        summary_separator
        if summary_separator is not None
        else (rename_config.summary_separator if rename_config is not None else " ")
    )
    if eff_summary_sep not in SUPPORTED_RENAME_SEPARATORS:
        eff_summary_sep = " "

    eff_max_words = (
        max_summary_words
        if max_summary_words is not None
        else (rename_config.max_summary_words if rename_config is not None else 14)
    )
    eff_max_len = (
        max_name_length
        if max_name_length is not None
        else (rename_config.max_name_length if rename_config is not None else 120)
    )
    eff_dedupe = (
        dedupe_doc_type
        if dedupe_doc_type is not None
        else (rename_config.dedupe_doc_type if rename_config is not None else True)
    )
    eff_omit_empty = (
        omit_empty_placeholders
        if omit_empty_placeholders is not None
        else (rename_config.omit_empty_placeholders if rename_config is not None else True)
    )
    eff_template = (
        custom_template
        if custom_template is not None
        else (rename_config.custom_template if rename_config is not None else "")
    ).strip()

    date_slug = _slug_issue_date(
        issue_date, date_format=eff_date_fmt, omit_empty=eff_omit_empty
    )
    up_doc_type = to_matching_upper(doc_type or "")
    doc_type_slug = _slug_doc_type(doc_type)
    stem_fallback = _strip_standard_prefix(orig_path.stem, doc_type_code=doc_type_slug)
    if up_doc_type in _MINUTES_DOC_TYPE_UPPERS:
        doc_type_slug = _resolve_minutes_code(doc_type, summary, stem_fallback)
        stem_fallback = _strip_standard_prefix(orig_path.stem, doc_type_code=doc_type_slug)
    doc_num_slug = _slug_doc_number(doc_number, omit_empty=eff_omit_empty)
    if not eff_template and doc_num_slug and doc_num_slug != "KhongSo":
        doc_num_slug = _compact_cn_bilingual_doc_number(doc_number, doc_num_slug, issuer_name)
    issuer_slug = _slug_issuer(issuer_name, omit_empty=eff_omit_empty)
    summary_slug = _slug_summary(
        summary,
        stem_fallback,
        max_words=eff_max_words,
        word_separator=eff_summary_sep,
        doc_type_code=doc_type_slug,
    )

    # Anti-duplication: omit doc_type if doc_number already embeds the exact type code (e.g. 125-QD-UBND)
    if eff_dedupe and doc_num_slug and _doc_number_contains_type_code(doc_type_slug, doc_num_slug):
        doc_type_slug = ""

    cap = max(45, int(eff_max_len or 120))

    # Smart Technical Standard / Norm (Tiêu chuẩn / Quy chuẩn / Quy phạm) naming:
    # Format: `<STD_CODE> <Clean Title>` (e.g. `TB 10001-2016 Quy pham thiet ke nen duong sat.pdf`,
    # `TCVN 11823-2017 Thiet ke cau duong bo.pdf`, `QCVN 02-2022-BXD So lieu dieu kien tu nhien.pdf`).
    # Omits date prefix because the standard code already embeds its issue year.
    if not eff_template and is_standard_doc(doc_type, doc_number, summary, orig_path.name):
        raw_std_code = (
            extract_standard_code(doc_number)
            or extract_standard_code(summary)
            or extract_standard_code(orig_path.stem)
        )
        if raw_std_code:
            std_prefix = format_standard_code_for_filename(raw_std_code)
        else:
            std_prefix = (
                "QCVN"
                if up_doc_type in ("QUY CHUAN", "QUY CHUAN KY THUAT")
                else "TC"
            )

        raw_std_title = (summary or "").strip()
        if not raw_std_title:
            raw_std_title = orig_path.stem
            # Strip leading list index like "1. " or "VB_24 " (keep the standard code intact for clean dedup below)
            raw_std_title = re.sub(
                r"^\s*(?:(?:VB|CV|HS|TC|CDKT|BCNCKT|HSTK)[\s_\-]+)?\d{1,4}[\s_\-\.]+",
                "",
                raw_std_title,
                flags=re.IGNORECASE,
            ).strip()
            if not extract_standard_code(raw_std_title[:56]):
                raw_std_title = _strip_standard_prefix(raw_std_title, doc_type_code=doc_type_slug)

        ascii_std_title = strip_accents(raw_std_title).strip()
        if raw_std_title and _CJK_CHAR_RE.search(raw_std_title):
            latin_std_words = [w for w in re.split(r"[^A-Za-z0-9]+", ascii_std_title) if w]
            if not latin_std_words:
                cjk_std = translate_common_cjk_title(raw_std_title)
                if cjk_std:
                    ascii_std_title = cjk_std
        # Strip verbose cover boilerplate like "UDC Tieu chuan nganh cua nuoc Cong hoa Nhan Dan Trung Hoa — TB" if title remains
        if ascii_std_title:
            stripped_bp = _STANDARD_COVER_BOILERPLATE_RE.sub("", ascii_std_title).strip(" :,-")
            if len([w for w in re.split(r"[^A-Za-z0-9]+", stripped_bp) if w]) >= 2:
                ascii_std_title = stripped_bp
        # Remove duplicate leading standard code(s) (and optional secondary code like "/ PJ 460-2017" or repeated years) from title
        if raw_std_code and ascii_std_title:
            for _ in range(3):
                code_in_title = extract_standard_code(ascii_std_title[:56])
                if not code_in_title:
                    break
                code_tokens = [
                    re.escape(tok) for tok in re.split(r"[\s/\-:_]+", code_in_title) if tok
                ]
                norm_pat = r"[\s/\-:_\u2010-\u2015\u2212]*".join(code_tokens)
                stripped_code_title = re.sub(
                    rf"^\s*{norm_pat}(?:\s*[/,;]\s*[A-Z]{{1,4}}\s*[\-\u2010-\u2015\u2212]?\s*\d{{1,6}}(?:[:\-\u2010-\u2015\u2212]\d{{2,4}})?)?[\s:,\-–—]*",
                    "",
                    ascii_std_title,
                    count=1,
                    flags=re.IGNORECASE,
                ).strip()
                if stripped_code_title == ascii_std_title:
                    break
                ascii_std_title = stripped_code_title
            # Strip stray repeated year tokens left over from duplicated filenames like "TB 10504 2018 2018"
            ascii_std_title = re.sub(r"^(?:(?:19|20)\d{2}[\s\-_]*)+$", "", ascii_std_title).strip()
            ascii_std_title = re.sub(r"^(?:(?:19|20)\d{2}[\s\-_]+)+", "", ascii_std_title).strip()

        # Remove any existing trailing language tag like "(TQ)" / "(VN)" / "(EN)" before re-appending canonical tag
        if ascii_std_title:
            ascii_std_title = _TRAILING_STD_LANG_TAG_RE.sub("", ascii_std_title).strip(" :,-")

        lang_tag = detect_document_language(
            explicit_lang=document_language,
            summary=summary,
            issuer_name=issuer_name,
            source_path=source_path or original_name,
            std_code=raw_std_code,
        )
        lang_suffix = f" ({lang_tag})" if lang_tag else ""

        std_title_slug = ""
        if ascii_std_title and any(re.split(r"[^A-Za-z0-9]+", ascii_std_title)):
            cand_slug = _slug_summary(
                ascii_std_title,
                "",
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=None,
                compress_shorthands=False,
            )
            if cand_slug.lower() not in ("van ban", "van_ban", "van-ban"):
                std_title_slug = cand_slug
        if std_title_slug:
            avail_title = max(12, cap - len(std_prefix) - 1 - len(lang_suffix) - len(ext))
            if len(std_title_slug) > avail_title:
                std_title_slug = _trim_on_word_boundary(std_title_slug, avail_title) or "Tieu chuan"
            joined = f"{std_prefix} {std_title_slug}{lang_suffix}".strip()
        else:
            joined = f"{std_prefix}{lang_suffix}".strip()
        if len(joined) + len(ext) > cap:
            if lang_suffix and cap - len(ext) - len(lang_suffix) >= 12:
                base_part = joined[: -len(lang_suffix)].rstrip(" _-.")
                joined = f"{_trim_on_word_boundary(base_part, cap - len(ext) - len(lang_suffix))}{lang_suffix}"
            else:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Table / Summary Schedule (Bảng biểu / Bảng tổng hợp -> BANG_) naming:
    # Format: `BANG_<Clean Table Title> [(TQ)].pdf` — never falls back to `BCNCKT_Van ban.pdf`.
    if not eff_template and is_table_doc(doc_type, doc_number, summary, orig_path.name):
        lead_code = "BANG"
        raw_tbl_title = (summary or "").strip()
        if raw_tbl_title and _CJK_CHAR_RE.search(raw_tbl_title):
            latin_tbl_words = [w for w in re.split(r"[^A-Za-z0-9]+", strip_accents(raw_tbl_title)) if w]
            if not latin_tbl_words:
                cjk_tbl = translate_common_cjk_title(raw_tbl_title)
                if cjk_tbl:
                    raw_tbl_title = cjk_tbl
        cleaned_tbl = strip_accents(raw_tbl_title).strip()
        # Avoid redundant "BANG_Bang tong hop..." -> "BANG_Tong hop..."
        dedup_tbl = re.sub(
            r"^(?:Bang|Bieu)\s+(?=(?:tong\s+hop|thong\s+ke|thong\s+so|so\s+sanh|ke\b|chi\s+tiet|danh\s+muc|khoi\s+luong|tieu\s+chuan))",
            "",
            cleaned_tbl,
            flags=re.IGNORECASE,
        ).strip(" :,-")
        if len([w for w in re.split(r"[^A-Za-z0-9]+", dedup_tbl) if w]) >= 2:
            cleaned_tbl = dedup_tbl
        lang_tag = detect_document_language(
            explicit_lang=document_language,
            summary=summary,
            issuer_name=issuer_name,
            source_path=source_path or original_name,
            std_code=None,
        )
        # Only append language suffix for foreign/bilingual tables (e.g. TQ, EN, TQ-VN)
        lang_suffix = f" ({lang_tag})" if lang_tag and lang_tag != "VN" else ""
        tbl_slug = _slug_summary(
            cleaned_tbl,
            stem_fallback,
            max_words=eff_max_words,
            word_separator=eff_summary_sep,
            doc_type_code=lead_code,
            compress_shorthands=True,
        )
        if tbl_slug.lower() in ("van ban", "van_ban", "van-ban"):
            tbl_slug = "Bang bieu ky thuat"
        avail_tbl = max(12, cap - len(lead_code) - 1 - len(lang_suffix) - len(ext))
        if len(tbl_slug) > avail_tbl:
            tbl_slug = _trim_on_word_boundary(tbl_slug, avail_tbl) or "Bang bieu"
        joined = f"{lead_code}{eff_field_sep}{tbl_slug}{lang_suffix}".strip()
        if len(joined) + len(ext) > cap:
            if lang_suffix and cap - len(ext) - len(lang_suffix) >= 12:
                base_part = joined[: -len(lang_suffix)].rstrip(" _-.")
                joined = f"{_trim_on_word_boundary(base_part, cap - len(ext) - len(lang_suffix))}{lang_suffix}"
            else:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Appraisal Report / Notice (Báo cáo / Thông báo kết quả thẩm định -> BCTD) naming:
    # Always KEEP date prefix + compact `{so}-BCTD-{co_quan}` (or `BCTD-{co_quan}` when unnumbered) + clean summary
    # starting with `Tham dinh ...` (NEVER hijacked into BCNCKT/HSTK without date!).
    if not eff_template and is_appraisal_doc(doc_type, summary):
        appraisal_agency = _slug_issuer(issuer_name, omit_empty=True)
        num_lead = ""
        if doc_num_slug:
            segs = [s for s in re.split(r"[\-/]+", doc_num_slug) if s]
            if segs and re.fullmatch(r"\d{1,6}[A-Za-z]?", segs[0]):
                num_lead = segs[0]
                if not appraisal_agency:
                    for cand_seg in segs[1:]:
                        if cand_seg.upper() not in ("BCTD", "TBTD", "BC", "TB", "TD"):
                            appraisal_agency = cand_seg.upper()
                            break
            elif not appraisal_agency:
                for cand_seg in segs:
                    if cand_seg.upper() not in ("BCTD", "TBTD", "BC", "TB", "TD"):
                        appraisal_agency = cand_seg.upper()
                        break

        if num_lead and appraisal_agency:
            bctd_tag = f"{num_lead}-BCTD-{appraisal_agency}"
        elif appraisal_agency:
            bctd_tag = f"BCTD-{appraisal_agency}"
        elif num_lead:
            bctd_tag = f"{num_lead}-BCTD"
        else:
            bctd_tag = "BCTD"

        appraisal_summary = _slug_summary(
            summary,
            stem_fallback,
            max_words=eff_max_words,
            word_separator=eff_summary_sep,
            doc_type_code="BCTD",
        )
        fixed_parts = [p for p in (date_slug, bctd_tag) if p]
        if appraisal_summary:
            fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
            avail_summary = max(12, cap - fixed_len)
            if len(appraisal_summary) > avail_summary:
                appraisal_summary = _trim_on_word_boundary(appraisal_summary, avail_summary) or "Tham dinh"
            fixed_parts.append(appraisal_summary)
        joined = eff_field_sep.join(fixed_parts) if fixed_parts else bctd_tag
        if len(joined) + len(ext) > cap:
            joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Minutes (BBLV / BBNT / BBBG / BBKT / BBH / BB) naming when using default tokens:
    # Include date + specific code (BBLV/BBNT/...) + concise stakeholders (Ban-VPB-MienTrung, Ban-TVGS-Alpha) + topic (no redundant "Bien-ban-lam-viec").
    if not eff_template and up_doc_type in _MINUTES_DOC_TYPE_UPPERS:
        parties_slug, has_multi_parties = _extract_contract_parties_slug(
            issuer_name,
            summary,
            fallback_stem=stem_fallback,
            max_parties=3,
        )
        # Preserve explicit [Cơ quan] token behavior (e.g. BQLDADS) when caller explicitly chose [Cơ quan] for a single agency
        if not (RENAME_TOKEN_ISSUER in active_tokens and not has_multi_parties):
            clean_min_sum = summary or ""
            if parties_slug and clean_min_sum:
                trimmed_min = _SUMMARY_PARTIES_CLAUSE_RE.sub("", clean_min_sum).strip(" ,;:-–—.")
                trimmed_min = _MINUTES_WITH_PARTY_RE.sub("", trimmed_min).strip(" ,;:-–—.")
                if len([w for w in re.split(r"[^A-Za-z0-9]+", strip_accents(trimmed_min)) if w]) >= 2:
                    clean_min_sum = trimmed_min
            min_summary_slug = _slug_summary(
                clean_min_sum,
                stem_fallback,
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=doc_type_slug or "BB",
            )
            fixed_parts = [p for p in (date_slug, doc_type_slug, doc_num_slug, parties_slug) if p]
            if min_summary_slug:
                fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
                avail_summary = max(12, cap - fixed_len)
                if len(min_summary_slug) > avail_summary:
                    min_summary_slug = _trim_on_word_boundary(min_summary_slug, avail_summary) or "BB"
                fixed_parts.append(min_summary_slug)
            joined = eff_field_sep.join(fixed_parts) if fixed_parts else (doc_type_slug or "BB")
            if len(joined) + len(ext) > cap:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
            candidate = f"{joined}{ext}"
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Contract / Addendum (PLHĐ / HĐ) naming when using default tokens (no custom template):
    # Omit date prefix and highlight `PLHD` / `HD` + number + concise stakeholders + clean subject ("về việc gì").
    if not eff_template and up_doc_type in _CONTRACT_DOC_TYPE_UPPERS:
        parties_slug, has_two_parties = _extract_contract_parties_slug(
            issuer_name,
            summary,
            fallback_stem=stem_fallback,
            max_parties=3,
        )
        use_contract_layout = (
            up_doc_type == "PHU LUC HOP DONG"
            or has_two_parties
            or not date_slug
        )
        if use_contract_layout:
            lead_code = "PLHD" if up_doc_type == "PHU LUC HOP DONG" else "HD"
            clean_num = _strip_doc_type_from_contract_number(lead_code, doc_num_slug)
            clean_sum_src = summary or ""
            if parties_slug and clean_sum_src:
                # Strip verbose "giữa Công ty A và Công ty B" from summary so parties aren't duplicated
                trimmed_sum = _SUMMARY_PARTIES_CLAUSE_RE.sub("", clean_sum_src).strip(" ,;:-–—.")
                # Also strip trailing "ký ngày DD tháng MM năm YYYY" inside referenced parent contract phrase
                trimmed_sum = re.sub(
                    r"\s+k[ýy]\s+ng[àa]y\s+\d{1,2}.*$",
                    "",
                    trimmed_sum,
                    flags=re.IGNORECASE,
                ).strip(" ,;:-–—.")
                if len(trimmed_sum) >= 10:
                    clean_sum_src = trimmed_sum
            contract_summary_slug = _slug_summary(
                clean_sum_src,
                stem_fallback,
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=lead_code,
            )
            fixed_parts = [p for p in (lead_code, clean_num, parties_slug) if p]
            if contract_summary_slug:
                fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
                avail_summary = max(12, cap - fixed_len)
                if len(contract_summary_slug) > avail_summary:
                    contract_summary_slug = _trim_on_word_boundary(
                        contract_summary_slug, avail_summary
                    ) or "HD"
                fixed_parts.append(contract_summary_slug)
            joined = eff_field_sep.join(fixed_parts) if fixed_parts else lead_code
            if len(joined) + len(ext) > cap:
                joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
            candidate = f"{joined}{ext}"
            return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Design Dossier (HSTKKT / TKBVTC / TKCS / Bản vẽ / Chỉ dẫn kỹ thuật / Bảng tính / Dự toán) naming:
    # Omit date & KhongSo/consultant codes; lead with concise stage (HSTKKT / TKBVTC) + volume tag (QI, QII-1...) + core item.
    if not eff_template and is_design_dossier_doc(doc_type, summary, orig_path.name):
        stage_code = _resolve_design_stage_code(doc_type, summary, stem_fallback)
        raw_content_src = (summary or "").strip() or stem_fallback
        volume_tag, stripped_vol_txt = _extract_design_volume_tag(raw_content_src)
        if not volume_tag and summary and stem_fallback:
            volume_tag, _ = _extract_design_volume_tag(stem_fallback)
        cleaned_content = _clean_design_content_summary(
            stripped_vol_txt,
            stage_code=stage_code,
            has_volume_tag=bool(volume_tag),
        )
        if not cleaned_content and summary and stem_fallback:
            fb_vol, fb_rest = _extract_design_volume_tag(stem_fallback)
            if not volume_tag and fb_vol:
                volume_tag = fb_vol
            cleaned_content = _clean_design_content_summary(
                fb_rest,
                stage_code=stage_code,
                has_volume_tag=bool(volume_tag),
            )
        if cleaned_content:
            content_slug = _slug_summary(
                cleaned_content,
                "",
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=stage_code,
            )
        elif not volume_tag:
            content_slug = _slug_summary(
                "Ho so thiet ke",
                "",
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=stage_code,
            )
        else:
            content_slug = ""
        fixed_parts = [p for p in (stage_code, volume_tag) if p]
        if content_slug:
            fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
            avail_summary = max(12, cap - fixed_len)
            if len(content_slug) > avail_summary:
                content_slug = _trim_on_word_boundary(content_slug, avail_summary) or stage_code
            fixed_parts.append(content_slug)
        joined = eff_field_sep.join(fixed_parts) if fixed_parts else (stage_code or "HSTK")
        if len(joined) + len(ext) > cap:
            joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Survey Dossier (Báo cáo khảo sát / Hồ sơ khảo sát — BCKS / KS) naming:
    # Omit date & KhongSo/consultant codes; lead with BCKS + optional volume tag (QI, Tap-I...) + survey topic.
    if not eff_template and is_survey_dossier_doc(doc_type, summary, orig_path.name):
        stage_code = "BCKS"
        raw_content_src = (summary or "").strip() or stem_fallback
        volume_tag, stripped_vol_txt = _extract_design_volume_tag(raw_content_src)
        if not volume_tag and summary and stem_fallback:
            volume_tag, _ = _extract_design_volume_tag(stem_fallback)
        cleaned_survey = strip_accents(stripped_vol_txt or "").strip()
        cleaned_survey = _DESIGN_INLINE_CODE_NOISE_RE.sub(" ", cleaned_survey)
        cleaned_survey = _STRAY_PLACEHOLDER_TOKEN_RE.sub(" ", cleaned_survey)
        cleaned_survey = _DESIGN_PAREN_STEP_RE.sub(" ", cleaned_survey)
        cleaned_survey = _DESIGN_PAREN_PROJECT_RE.sub(" ", cleaned_survey)
        cleaned_survey = _DESIGN_BUOC_PHRASE_RE.sub(" ", cleaned_survey)
        cleaned_survey = re.sub(r"[_\-\s]+", " ", cleaned_survey).strip(" :;,./")
        dedup_survey = re.sub(
            r"^(?:Bao\s+cao\s+khao\s+sat|Ho\s+so\s+khao\s+sat|BCKS|KS)\s*[:\.\-]?\s*",
            "",
            cleaned_survey,
            flags=re.IGNORECASE,
        ).strip(" :;,./")
        if len([w for w in re.split(r"[^A-Za-z0-9]+", dedup_survey) if w]) >= 2:
            cleaned_survey = dedup_survey
        cleaned_survey = _PROJECT_TAIL_STRIP_RE.sub("", cleaned_survey).strip(" :;,./")
        content_slug = (
            _slug_summary(
                cleaned_survey,
                stem_fallback,
                max_words=eff_max_words,
                word_separator=eff_summary_sep,
                doc_type_code=stage_code,
            )
            if cleaned_survey or not volume_tag
            else ""
        )
        fixed_parts = [p for p in (stage_code, volume_tag) if p]
        if content_slug:
            fixed_len = sum(len(p) for p in fixed_parts) + len(fixed_parts) + len(ext)
            avail_summary = max(12, cap - fixed_len)
            if len(content_slug) > avail_summary:
                content_slug = _trim_on_word_boundary(content_slug, avail_summary) or stage_code
            fixed_parts.append(content_slug)
        joined = eff_field_sep.join(fixed_parts) if fixed_parts else stage_code
        if len(joined) + len(ext) > cap:
            joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    # Smart Feasibility / Pre-FS / Economic-Technical Dossier (BCNCKT / BCNCTKT / BCKTKT) naming:
    # Omit date & KhongSo/consultant codes while preserving Tap/Phu-luc structure in summary.
    if not eff_template and up_doc_type in _FEASIBILITY_DOSSIER_DOC_TYPE_UPPERS:
        lead_code = _slug_doc_type(doc_type)
        cleaned_fs = strip_accents((summary or "").strip() or stem_fallback)
        cleaned_fs = _DESIGN_INLINE_CODE_NOISE_RE.sub(" ", cleaned_fs)
        cleaned_fs = _STRAY_PLACEHOLDER_TOKEN_RE.sub(" ", cleaned_fs)
        cleaned_fs = re.sub(r"\s+", " ", cleaned_fs).strip(" :;,./")
        fs_summary_slug = _slug_summary(
            cleaned_fs,
            stem_fallback,
            max_words=eff_max_words,
            word_separator=eff_summary_sep,
            doc_type_code=lead_code,
        )
        fixed_parts = [lead_code]
        if fs_summary_slug:
            fixed_len = len(lead_code) + 1 + len(ext)
            avail_summary = max(12, cap - fixed_len)
            if len(fs_summary_slug) > avail_summary:
                fs_summary_slug = _trim_on_word_boundary(fs_summary_slug, avail_summary) or lead_code
            fixed_parts.append(fs_summary_slug)
        joined = eff_field_sep.join(fixed_parts)
        if len(joined) + len(ext) > cap:
            joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
        candidate = f"{joined}{ext}"
        return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)

    if eff_template:
        parsed_dt = _parse_iso_date_obj(issue_date)
        yyyy = parsed_dt.strftime("%Y") if parsed_dt else ("" if eff_omit_empty else "0000")
        yy = parsed_dt.strftime("%y") if parsed_dt else ("" if eff_omit_empty else "00")
        mm = parsed_dt.strftime("%m") if parsed_dt else ("" if eff_omit_empty else "00")
        dd = parsed_dt.strftime("%d") if parsed_dt else ("" if eff_omit_empty else "00")

        def _render_tpl(sum_val: str) -> str:
            mapping = {
                "date": date_slug,
                "ngay": date_slug,
                "doc_type": doc_type_slug,
                "loai": doc_type_slug,
                "doc_number": doc_num_slug,
                "so": doc_num_slug,
                "issuer": issuer_slug,
                "co_quan": issuer_slug,
                "summary": sum_val,
                "trich_yeu": sum_val,
                "yyyy": yyyy,
                "yy": yy,
                "mm": mm,
                "dd": dd,
            }
            rendered = _TEMPLATE_PLACEHOLDER_RE.sub(
                lambda m: mapping.get(m.group(1).lower(), ""),
                eff_template,
            )
            return _cleanup_rendered_stem(rendered)

        stem_candidate = _render_tpl(summary_slug)
        if len(stem_candidate) + len(ext) > cap and summary_slug:
            overflow = len(stem_candidate) + len(ext) - cap
            trimmed_sum = summary_slug[: max(8, len(summary_slug) - overflow)].rstrip(" _-.")
            stem_candidate = _render_tpl(trimmed_sum)
        if len(stem_candidate) + len(ext) > cap:
            stem_candidate = stem_candidate[: max(12, cap - len(ext))].rstrip(" _-.")
        return f"{stem_candidate}{ext}"

    token_values: dict[str, str] = {
        RENAME_TOKEN_DATE: date_slug,
        RENAME_TOKEN_DOC_TYPE: doc_type_slug,
        RENAME_TOKEN_DOC_NUMBER: doc_num_slug,
        RENAME_TOKEN_ISSUER: issuer_slug,
        RENAME_TOKEN_SUMMARY: summary_slug,
    }

    non_summary_parts = [
        token_values[t]
        for t in active_tokens
        if t != RENAME_TOKEN_SUMMARY and token_values.get(t)
    ]
    if RENAME_TOKEN_SUMMARY in active_tokens and token_values.get(RENAME_TOKEN_SUMMARY):
        fixed_len = sum(len(p) for p in non_summary_parts) + len(non_summary_parts) + len(ext)
        avail_summary = max(10, cap - fixed_len)
        s_part = token_values[RENAME_TOKEN_SUMMARY]
        if len(s_part) > avail_summary:
            s_part = _trim_on_word_boundary(s_part, avail_summary) or "VB"
        token_values[RENAME_TOKEN_SUMMARY] = s_part

    parts = [token_values[t] for t in active_tokens if token_values.get(t)]
    joined = eff_field_sep.join(parts) if parts else "Van_ban"
    if len(joined) + len(ext) > cap:
        joined = _trim_on_word_boundary(joined, max(12, cap - len(ext)))
    candidate = f"{joined}{ext}"
    candidate = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", candidate)
    return candidate


def resolve_ban_qlda_archive_subfolder(
    *,
    doc_type: str | None = None,
    document_group: str | None = None,
    summary: str | None = None,
) -> str:
    """Map document metadata to one of the 6 standard Ban QLDA archive folders."""
    grp = to_matching_upper(document_group or "")
    dtype = to_matching_upper(doc_type or "")
    sum_up = to_matching_upper(summary or "")

    # 06_GPMB
    if (
        "GPMB" in grp
        or "GIAI PHONG MAT BANG" in sum_up
        or "BOI THUONG" in sum_up
        or "TAI DINH CU" in sum_up
    ):
        return "06_GPMB"

    # 05_Thanh_quyet_toan
    if (
        "TAI CHINH" in grp
        or "THANH TOAN" in grp
        or "QUYET TOAN" in grp
        or "THANH TOAN" in sum_up
        or "QUYET TOAN" in sum_up
        or "TAM UNG" in sum_up
        or "GIAI NGAN" in sum_up
    ):
        return "05_Thanh_quyet_toan"

    # 03_Dau_thau_Hop_dong
    if (
        "DAU THAU" in grp
        or "HOP DONG" in grp
        or dtype in ("HOP DONG", "PHU LUC HOP DONG", "HO SO MOI THAU", "HO SO DU THAU", "CONTRACT")
        or "LUA CHON NHA THAU" in sum_up
        or "HSMT" in sum_up
        or "HSDT" in sum_up
    ):
        return "03_Dau_thau_Hop_dong"

    # 04_Thi_cong_QLCL
    if (
        "THI CONG" in grp
        or "CHAT LUONG" in grp
        or "NGHIEM THU" in grp
        or "AN TOAN" in grp
        or "RAMS" in grp
        or dtype in ("BIEN BAN NGHIEM THU", "CHUNG CHI / CO-CQ")
        or "NGHIEM THU" in sum_up
        or "CO-CQ" in sum_up
    ):
        return "04_Thi_cong_QLCL"

    # 02_Thiet_ke_Du_toan
    if (
        "KHAO SAT" in grp
        or "THIET KE" in grp
        or "THAM TRA" in grp
        or "THAM DINH" in grp
        or dtype in (
            "HO SO THIET KE",
            "HO SO THIET KE KY THUAT",
            "HO SO THIET KE BAN VE THI CONG",
            "HO SO THIET KE CO SO",
            "THIET KE KY THUAT",
            "THIET KE BAN VE THI CONG",
            "THIET KE CO SO",
            "THUYET MINH THIET KE",
            "THUYET MINH",
            "BAN VE",
            "BAN VE THIET KE",
            "BAN VE THI CONG",
            "CHI DAN KY THUAT",
            "BAN TINH",
            "BANG TINH",
            "BAN TINH KET CAU",
            "DU TOAN",
            "DU TOAN / BANG GIA",
            "BANG GIA",
            "BAO CAO KHAO SAT",
            "BAO CAO THAM TRA",
            "TIEU CHUAN",
            "TIEU CHUAN KY THUAT",
            "TIEU CHUAN QUOC GIA",
            "TIEU CHUAN CONG NGHIEP",
            "TIEU CHUAN / QUY CHUAN",
            "QUY CHUAN / TIEU CHUAN",
            "QUY CHUAN",
            "QUY CHUAN KY THUAT",
            "QUY PHAM",
        )
        or "THIET KE" in sum_up
        or "DU TOAN" in sum_up
        or "KHAO SAT" in sum_up
    ):
        return "02_Thiet_ke_Du_toan"

    # 01_Phap_ly (default for Quyết định, Pháp lý, Quản lý dự án, Công văn chung)
    return BAN_QLDA_ARCHIVE_FOLDERS[0]


def _lp(path: Path | str) -> str:
    """Return Windows extended-length path (`\\\\?\\...`) for paths >= 240 chars so MAX_PATH (260) never breaks I/O."""
    return to_windows_long_path(path)


def _is_file_safe(path: Path | str) -> bool:
    try:
        return os.path.isfile(_lp(path))
    except OSError:
        return False


def _path_exists_safe(path: Path | str) -> bool:
    try:
        return os.path.exists(_lp(path))
    except OSError:
        return False


def _stat_safe(path: Path | str) -> os.stat_result:
    return os.stat(_lp(path))


def _makedirs_safe(path: Path | str) -> None:
    os.makedirs(_lp(path), exist_ok=True)


def _move_file_safe(src: Path, dest: Path) -> None:
    import time as _time

    lp_src = _lp(src)
    lp_dest = _lp(dest)
    last_exc: OSError | None = None
    for attempt in range(4):
        try:
            # os.rename is atomic on the same volume and never silently overwrites on Windows
            os.rename(lp_src, lp_dest)
            return
        except PermissionError as exc:
            last_exc = exc
            _time.sleep(0.06 * (attempt + 1))
            continue
        except OSError:
            shutil.move(lp_src, lp_dest)
            return
    if last_exc is not None:
        shutil.move(lp_src, lp_dest)


def _copy_file_safe(src: Path, dest: Path) -> None:
    shutil.copy2(_lp(src), _lp(dest))


def _sha256_file_safe(path: Path | str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(_lp(path), "rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def resolve_live_source_path(
    source_path: Path | str,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    excluded_paths: set[str] | frozenset[str] | None = None,
) -> Path | None:
    """Resolve `source_path` safely on Windows (including >260-char paths, NFC/NFD accents, and optional SHA-256 sibling recovery)."""
    clean_src = Path(strip_windows_long_path_prefix(str(source_path)))
    if _is_file_safe(clean_src):
        return clean_src

    parent = clean_src.parent
    if not _path_exists_safe(parent):
        return None

    target_nfc = unicodedata.normalize("NFC", clean_src.name).casefold()
    excluded_norm = {
        os.path.normcase(strip_windows_long_path_prefix(os.path.abspath(p)))
        for p in (excluded_paths or ())
    }
    sha_want = (expected_sha256 or "").strip().lower()
    size_candidates: list[Path] = []

    try:
        with os.scandir(_lp(parent)) as it:
            for entry in it:
                try:
                    if not entry.is_file():
                        continue
                except OSError:
                    continue
                cand_path = Path(strip_windows_long_path_prefix(entry.path))
                if unicodedata.normalize("NFC", entry.name).casefold() == target_nfc:
                    return cand_path
                if sha_want and entry.name.lower().endswith((".pdf", ".doc", ".docx")):
                    cand_norm = os.path.normcase(strip_windows_long_path_prefix(os.path.abspath(str(cand_path))))
                    if cand_norm in excluded_norm:
                        continue
                    try:
                        st_sz = int(entry.stat().st_size)
                    except OSError:
                        continue
                    if expected_size is None or st_sz == int(expected_size):
                        size_candidates.append(cand_path)
    except OSError:
        return None

    if sha_want and len(size_candidates) <= 64:
        for cand_path in size_candidates:
            if _sha256_file_safe(cand_path) == sha_want:
                return cand_path
    return None


def _same_path_or_file(path_a: Path, path_b: Path) -> bool:
    if os.path.normcase(strip_windows_long_path_prefix(os.path.abspath(str(path_a)))) == os.path.normcase(
        strip_windows_long_path_prefix(os.path.abspath(str(path_b)))
    ):
        return True
    try:
        if _path_exists_safe(path_a) and _path_exists_safe(path_b):
            return os.path.samefile(_lp(path_a), _lp(path_b))
    except OSError:
        pass
    return False


def _files_have_identical_content(path_a: Path, path_b: Path) -> bool:
    try:
        if not (_is_file_safe(path_a) and _is_file_safe(path_b)):
            return False
        if _stat_safe(path_a).st_size != _stat_safe(path_b).st_size:
            return False
        ha = hashlib.sha256()
        hb = hashlib.sha256()
        with open(_lp(path_a), "rb") as fa, open(_lp(path_b), "rb") as fb:
            while True:
                ca = fa.read(65536)
                cb = fb.read(65536)
                if not ca and not cb:
                    break
                if ca != cb:
                    return False
                ha.update(ca)
                hb.update(cb)
        return ha.digest() == hb.digest()
    except OSError:
        return False


def _unique_destination(
    dest_dir: Path,
    desired_name: str,
    source_path: Path,
    *,
    allow_numeric_suffix: bool = True,
) -> Path:
    _makedirs_safe(dest_dir)
    cand = dest_dir / desired_name
    if _same_path_or_file(cand, source_path):
        return source_path
    if not _path_exists_safe(cand):
        return cand
    if not allow_numeric_suffix or _files_have_identical_content(cand, source_path):
        return source_path
    stem = Path(desired_name).stem
    ext = Path(desired_name).suffix
    idx = 1
    while True:
        alt = dest_dir / f"{stem}_{idx}{ext}"
        if _same_path_or_file(alt, source_path):
            return source_path
        if not _path_exists_safe(alt):
            return alt
        idx += 1


@dataclass(slots=True)
class FileOperationPlanItem:
    """Single user-editable rename/archive plan row."""

    doc_id: int
    source_path: Path
    target_filename: str
    archive_subfolder: str = "01_Phap_ly"
    selected: bool = True


@dataclass(slots=True)
class FileOperationOutcome:
    """Result for one executed rename/copy/archive operation."""

    doc_id: int
    source_path: Path
    dest_path: Path | None
    action: str  # "RENAMED" | "COPIED" | "MOVED" | "SKIPPED" | "ERROR"
    message: str = ""
    db_path_changed: bool = False


def execute_file_operation(
    item: FileOperationPlanItem,
    *,
    save_mode: str = SAVE_MODE_IN_PLACE,
    target_root: Path | None = None,
    archive_action: str = "COPY",
) -> FileOperationOutcome:
    """Execute one file rename, copy-to-folder, or Ban QLDA archive filing operation safely (incl. Windows >260-char paths)."""
    raw_src = Path(strip_windows_long_path_prefix(str(item.source_path)))
    resolved_src = resolve_live_source_path(raw_src)
    if resolved_src is None:
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=raw_src,
            dest_path=None,
            action="ERROR",
            message=(
                f"Không tìm thấy tệp gốc trên ổ đĩa (có thể đã bị xóa/di chuyển ngoài phần mềm — "
                f"hãy bấm 'Quét lại thư mục'): {raw_src}"
            ),
        )
    src = resolved_src

    safe_name = sanitize_target_filename(item.target_filename, fallback_ext=src.suffix.lower() or ".pdf")
    mode = (save_mode or SAVE_MODE_IN_PLACE).strip().upper()
    act = (archive_action or "COPY").strip().upper()

    try:
        return _execute_file_operation_inner(
            item, src, safe_name, mode, act, target_root
        )
    except OSError as exc:
        if _is_path_too_long_error(exc):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=None,
                action="ERROR",
                message=_path_too_long_message(src.parent if mode == SAVE_MODE_IN_PLACE else Path(target_root or src.parent)),
            )
        raise


def _execute_file_operation_inner(
    item: FileOperationPlanItem,
    src: Path,
    safe_name: str,
    mode: str,
    act: str,
    target_root: Path | None,
) -> FileOperationOutcome:
    if mode == SAVE_MODE_IN_PLACE:
        dest_dir = src.parent
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tên tệp không đổi hoặc đã tồn tại bản trùng nội dung.",
            )
        _move_file_safe(src, dest_path)
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="RENAMED",
            message=f"{src.name} -> {dest_path.name}",
            db_path_changed=True,
        )

    if target_root is None:
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=None,
            action="ERROR",
            message="Vui lòng chọn thư mục đích cho chế độ sao chép / lưu trữ.",
        )

    if mode == SAVE_MODE_COPY_TO_FOLDER:
        dest_dir = Path(target_root)
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tệp đích trùng tệp nguồn.",
            )
        _copy_file_safe(src, dest_path)
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="COPIED",
            message=f"Đã sao chép tới {dest_path}",
            db_path_changed=False,
        )

    if mode == SAVE_MODE_ARCHIVE_BAN_QLDA:
        sub = item.archive_subfolder.strip() or BAN_QLDA_ARCHIVE_FOLDERS[0]
        dest_dir = Path(target_root) / sub
        safe_name = fit_filename_to_path_limit(dest_dir, safe_name)
        dest_path = _unique_destination(dest_dir, safe_name, src)
        if _same_path_or_file(dest_path, src):
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=src,
                action="SKIPPED",
                message="Tệp đã nằm sẵn trong thư mục lưu trữ đích.",
            )
        if act == "MOVE":
            _move_file_safe(src, dest_path)
            return FileOperationOutcome(
                doc_id=item.doc_id,
                source_path=src,
                dest_path=dest_path,
                action="MOVED",
                message=f"Đã di chuyển vào {sub}/{dest_path.name}",
                db_path_changed=True,
            )
        _copy_file_safe(src, dest_path)
        return FileOperationOutcome(
            doc_id=item.doc_id,
            source_path=src,
            dest_path=dest_path,
            action="COPIED",
            message=f"Đã sao chép vào {sub}/{dest_path.name}",
            db_path_changed=False,
        )

    return FileOperationOutcome(
        doc_id=item.doc_id,
        source_path=src,
        dest_path=None,
        action="ERROR",
        message=f"Chế độ lưu không hợp lệ: {mode}",
    )


def rename_or_move_document(
    source_path: Path,
    result: ExtractionResult,
    *,
    rename_config: AutoRenameConfig | None = None,
    target_dir: Path | None = None,
    force_rename: bool = False,
) -> Path:
    """Move and/or rename `source_path` safely without overwriting or duplicating `_1`, `_2`.

    - When `rename_config.allows_auto()` is False (default) and `force_rename` is False,
      the original filename is strictly preserved.
    - Anti-duplication: If `source_path.name` already matches a standardized pattern,
      it is NEVER renamed again and NEVER receives `_1`, `_2` suffixes.
    """
    cfg = rename_config or AutoRenameConfig()
    src = Path(strip_windows_long_path_prefix(str(source_path)))
    dest_folder = Path(strip_windows_long_path_prefix(str(target_dir))) if target_dir is not None else src.parent
    same_folder = os.path.normcase(os.path.abspath(str(dest_folder))) == os.path.normcase(
        os.path.abspath(str(src.parent))
    )

    already_standard = is_standardized_filename(src.name)
    should_rename = force_rename or cfg.allows_auto()

    if already_standard:
        if same_folder:
            return src
        desired_name = src.name
        dest_cand = dest_folder / desired_name
        _makedirs_safe(dest_folder)
        if _same_path_or_file(dest_cand, src):
            return src
        if _path_exists_safe(dest_cand):
            # Never append _1, _2 onto an already-standardized file
            return src
        _move_file_safe(src, dest_cand)
        return dest_cand

    if should_rename:
        desired_name = build_standardized_filename(
            src.name,
            issue_date=result.issue_date,
            doc_type=result.doc_type,
            doc_number=result.doc_number,
            issuer_name=result.issuer_name,
            summary=result.summary,
            document_language=result.document_language,
            source_path=src,
            rename_config=cfg,
        )
    else:
        desired_name = src.name

    desired_name = fit_filename_to_path_limit(dest_folder, desired_name)
    dest_path = _unique_destination(dest_folder, desired_name, src)
    if _same_path_or_file(dest_path, src):
        return src

    _move_file_safe(src, dest_path)
    return dest_path
