"""Enhanced Non-Standard Engineering Document Classifier for Construction Ban QLDA workflows.

Accurately classifies and extracts metadata for:
- Hợp đồng (HĐ)
- Phụ lục hợp đồng (PLHĐ)
- Bản vẽ (BV) — reading bottom-right title blocks on landscape sheets to extract drawing code (`doc_number`) & title (`summary`)
- Chỉ dẫn kỹ thuật (CDKT)
- Dự toán / Bảng giá (DT)
- Hồ sơ mời thầu (HSMT) / Hồ sơ dự thầu (HSDT)
- Báo cáo khảo sát (BCKS) / Báo cáo thẩm tra (BCTT)
- Biên bản nghiệm thu (BBNT)
- Chứng chỉ / CO-CQ (CC)
- Plus custom user-defined classification rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from pdf_doc_manager.domain.confidence import ConfidenceScorer
from pdf_doc_manager.domain.enums import ExtractionMethod, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import ExtractionResult, FieldTrace, PageContent
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)

# Standard Decree 30 administrative types that should NOT be overridden by incidental body keywords
_STRICT_ADMIN_TYPES: frozenset[str] = frozenset(
    {
        "Quyết định",
        "Công văn",
        "Thông báo",
        "Tờ trình",
        "Nghị quyết",
        "Chỉ thị",
        "Giấy mời",
        "Công điện",
        "Kế hoạch",
        "Contract",
        "Letter",
        "Minutes of Meeting",
        "Notice",
        "Report",
    }
)


@dataclass(slots=True)
class CustomClassificationRule:
    """User-defined document classification rule persisted in config.json."""

    name: str
    code: str
    keywords: list[str] = field(default_factory=list)
    filename_patterns: list[str] = field(default_factory=list)
    dossier_group: str = "Khác"
    archive_folder: str | None = None
    priority: int = 10

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CustomClassificationRule | None:
        name = str(raw.get("name") or "").strip()
        code = str(raw.get("code") or "").strip()
        if not name:
            return None
        kws = [str(k).strip() for k in (raw.get("keywords") or []) if str(k).strip()]
        fps = [str(p).strip() for p in (raw.get("filename_patterns") or []) if str(p).strip()]
        return cls(
            name=name,
            code=code or name[:6].upper(),
            keywords=kws,
            filename_patterns=fps,
            dossier_group=str(raw.get("dossier_group") or "Khác").strip() or "Khác",
            archive_folder=(str(raw["archive_folder"]).strip() if raw.get("archive_folder") else None),
            priority=int(raw.get("priority", 10) or 10),
        )


@dataclass(slots=True)
class EngineeringClassificationResult:
    """Outcome of classifying a non-standard construction / engineering document."""

    doc_type: str
    doc_type_code: str
    document_group: str
    doc_number: str | None = None
    summary: str | None = None
    confidence: float = 0.90
    rule_name: str = ""
    is_landscape_drawing: bool = False
    is_custom_rule: bool = False


# Drawing title block regex patterns (Vietnamese & English engineering sheets)
_DRAWING_CODE_LABELED_RE = re.compile(
    r"(?:KÝ\s*HIỆU\s*(?:BẢN\s*VẼ)?|SỐ\s*HIỆU\s*(?:BẢN\s*VẼ)?|MÃ\s*(?:BẢN\s*VẼ|BV)|"
    r"KY\s*HIEU\s*(?:BAN\s*VE)?|SO\s*HIEU\s*(?:BAN\s*VE)?|MA\s*(?:BAN\s*VE|BV)|"
    r"DRAWING\s*(?:NO\.?|CODE|NUMBER)|DWG\.?\s*NO\.?|SH\.?\s*NO\.?)"
    r"\s*[:\.\-]?\s*([A-Z0-9][A-Z0-9\-/\.]{1,28})",
    re.IGNORECASE,
)

_DRAWING_CODE_STANDALONE_RE = re.compile(
    r"\b((?:BV|KC|KT|GT|DD|CT|TD|TN|MB|MC|TDH|TKKT|BVTC|TKBVTC|CS|EL|ME|ST|AR|CV|S|A|C|M|E)"
    r"[-/][A-Z0-9]{1,8}(?:[-/][A-Z0-9]{1,8}){0,2})\b",
    re.IGNORECASE,
)

_DRAWING_TITLE_LABELED_RE = re.compile(
    r"(?:TÊN\s*BẢN\s*VẼ|TEN\s*BAN\s*VE|DRAWING\s*TITLE|NỘI\s*DUNG\s*BẢN\s*VẼ|NOI\s*DUNG\s*BAN\s*VE)\s*[:\-]\s*(.+)",
    re.IGNORECASE,
)

_DRAWING_TITLE_CUE_RE = re.compile(
    r"^(?:MẶT\s*BẰNG|MAT\s*BANG|MẶT\s*CẮT|MAT\s*CAT|MẶT\s*ĐỨNG|MAT\s*DUNG|"
    r"TRẮC\s*DỌC|TRAC\s*DOC|TRẮC\s*NGANG|TRAC\s*NGANG|BÌNH\s*ĐỒ|BINH\s*DO|"
    r"CHI\s*TIẾT|CHI\s*TIET|BỐ\s*TRÍ|BO\s*TRI|SƠ\s*ĐỒ|SO\s*DO|KẾT\s*CẤU|KET\s*CAU|"
    r"GENERAL\s+LAYOUT|PLAN\s+AND\s+PROFILE|CROSS\s+SECTION|STRUCTURAL\s+DETAIL)\b.+",
    re.IGNORECASE,
)

_CONTRACT_NUM_RE = re.compile(
    r"(?:HỢP\s*ĐỒNG(?:\s*(?:XÂY\s*LẮP|TƯ\s*VẤN|THI\s*CÔNG|TRỌN\s*GÓI|KINH\s*TẾ))?|"
    r"PHỤ\s*LỤC\s*HỢP\s*ĐỒNG|CONTRACT\s*(?:NO\.?|NUMBER)|ADDENDUM\s*NO\.?)"
    r"\s*(?:SỐ|SO|NO\.?)?\s*[:\.\-]?\s*([A-Z0-9][A-Z0-9Đ/\-\.]{2,34})",
    re.IGNORECASE,
)

_CERT_NUM_RE = re.compile(
    r"(?:CHỨNG\s*CHỈ|CHUNG\s*CHI|CERTIFICATE\s*NO\.?|CO/?CQ\s*NO\.?|SỐ|NO\.?)\s*[:\.\-]?\s*"
    r"([A-Z0-9][A-Z0-9/\-\.]{3,32})",
    re.IGNORECASE,
)


def is_landscape_page(page: PageContent) -> bool:
    """Return True if PDF page dimensions are landscape (`width > height * 1.15`)."""
    pw = float(page.page_width or 0.0)
    ph = float(page.page_height or 0.0)
    return pw > 0.0 and ph > 0.0 and (pw > ph * 1.15)


def extract_landscape_drawing_title_block(
    page: PageContent,
) -> tuple[str | None, str | None]:
    """Read bottom-right title block (`x >= 45%`, `y >= 55%`) on landscape drawing sheets.

    Returns `(drawing_code_as_doc_number, drawing_title_as_summary)`.
    """
    pw = float(page.page_width or 0.0)
    ph = float(page.page_height or 0.0)

    # 1. Collect bottom-right positioned text blocks when available
    title_block_lines: list[str] = []
    if page.blocks and pw > 0.0 and ph > 0.0:
        br_blocks = []
        for blk in page.blocks:
            if blk.bbox is None:
                continue
            bx0 = blk.bbox.x0
            by0 = blk.bbox.y0
            if bx0 >= 0.45 * pw and by0 >= 0.55 * ph:
                br_blocks.append((by0, bx0, blk.text))
        br_blocks.sort(key=lambda item: (round(item[0] / 8.0), item[1]))
        title_block_lines = [
            normalize_inline_whitespace(t) for _, _, t in br_blocks if normalize_inline_whitespace(t)
        ]

    all_lines = [
        normalize_inline_whitespace(ln)
        for ln in (page.raw_text or "").splitlines()
        if normalize_inline_whitespace(ln)
    ]
    search_sources = [title_block_lines, all_lines] if title_block_lines else [all_lines]

    drawing_code: str | None = None
    drawing_title: str | None = None

    for lines in search_sources:
        joined = "\n".join(lines)
        if drawing_code is None:
            m_lbl = _DRAWING_CODE_LABELED_RE.search(joined)
            if m_lbl:
                cand = m_lbl.group(1).strip(" .,:;-")
                if any(ch.isdigit() for ch in cand):
                    drawing_code = cand.upper()
        if drawing_code is None:
            for ln in lines:
                m_std = _DRAWING_CODE_STANDALONE_RE.search(ln)
                if m_std:
                    cand = m_std.group(1).strip(" .,:;-")
                    if any(ch.isdigit() for ch in cand):
                        drawing_code = cand.upper()
                        break

        if drawing_title is None:
            for idx, ln in enumerate(lines):
                m_t = _DRAWING_TITLE_LABELED_RE.search(ln)
                if m_t:
                    val = normalize_inline_whitespace(m_t.group(1)).strip(" :;-")
                    if not val and idx + 1 < len(lines):
                        val = lines[idx + 1]
                    if len(val) >= 4:
                        drawing_title = val
                        break
        if drawing_title is None:
            for ln in lines:
                if _DRAWING_TITLE_CUE_RE.match(ln) and len(ln) >= 6:
                    drawing_title = ln
                    break
        if drawing_code and drawing_title:
            break

    return drawing_code, drawing_title


def _match_custom_rules(
    custom_rules: Sequence[CustomClassificationRule | dict[str, Any]],
    *,
    head_upper: str,
    full_upper: str,
    path_upper: str,
) -> EngineeringClassificationResult | None:
    parsed_rules: list[CustomClassificationRule] = []
    for r in custom_rules:
        if isinstance(r, CustomClassificationRule):
            parsed_rules.append(r)
        elif isinstance(r, dict):
            obj = CustomClassificationRule.from_dict(r)
            if obj is not None:
                parsed_rules.append(obj)
    parsed_rules.sort(key=lambda item: item.priority, reverse=True)

    for rule in parsed_rules:
        for pat in rule.filename_patterns:
            pat_up = to_matching_upper(pat)
            if pat_up and pat_up in path_upper:
                return EngineeringClassificationResult(
                    doc_type=rule.name,
                    doc_type_code=rule.code,
                    document_group=rule.dossier_group,
                    confidence=0.94,
                    rule_name=f"custom_rule_filename:{rule.code}",
                    is_custom_rule=True,
                )
        for kw in rule.keywords:
            kw_up = to_matching_upper(kw)
            if not kw_up:
                continue
            if kw_up in head_upper or kw_up in full_upper:
                return EngineeringClassificationResult(
                    doc_type=rule.name,
                    doc_type_code=rule.code,
                    document_group=rule.dossier_group,
                    confidence=0.92 if kw_up in head_upper else 0.86,
                    rule_name=f"custom_rule_keyword:{rule.code}",
                    is_custom_rule=True,
                )
    return None


def classify_engineering_document(
    pages: Sequence[PageContent],
    file_path: Path | str | None = None,
    *,
    custom_rules: Sequence[CustomClassificationRule | dict[str, Any]] | None = None,
    existing_doc_type: str | None = None,
    existing_doc_number: str | None = None,
    existing_summary: str | None = None,
) -> EngineeringClassificationResult | None:
    """Classify non-standard Ban QLDA construction/engineering documents and custom user rules."""
    p1 = next((p for p in pages if p.page_number == 1), pages[0] if pages else None)
    p1_raw = (p1.raw_text or "") if p1 else ""
    all_raw = "\n".join((p.raw_text or "") for p in pages[:3])

    head_lines = [ln.strip() for ln in p1_raw.splitlines() if ln.strip()][:18]
    head_upper = to_matching_upper("\n".join(head_lines))
    full_upper = to_matching_upper(all_raw[:6000])
    fname = Path(str(file_path)).name if file_path else ""
    path_upper = to_matching_upper(str(file_path or ""))
    fname_upper = to_matching_upper(fname)

    # 0. Custom user-defined rules always run first (highest precedence when configured)
    if custom_rules:
        custom_hit = _match_custom_rules(
            custom_rules,
            head_upper=head_upper,
            full_upper=full_upper,
            path_upper=path_upper,
        )
        if custom_hit is not None:
            return custom_hit

    # Guard: If document is already a clear Decree 30 administrative letter/decision with formal cues,
    # only override if heading explicitly indicates an engineering subtype (e.g., Biên bản nghiệm thu).
    has_strict_admin_type = bool(existing_doc_type and existing_doc_type in _STRICT_ADMIN_TYPES)
    has_vv_header = bool(re.search(r"(?:^|\n)\s*(?:V/V|VE VIEC)\s*[:\.]?", head_upper))

    # 1. Phụ lục hợp đồng (PLHĐ) — check before Hợp đồng
    if (
        "PHU LUC HOP DONG" in head_upper
        or "CONTRACT ADDENDUM" in head_upper
        or "ADDENDUM TO CONTRACT" in head_upper
        or (not has_strict_admin_type and ("PLHD" in fname_upper or "PHU LUC HOP DONG" in fname_upper))
    ):
        num_m = _CONTRACT_NUM_RE.search(p1_raw)
        return EngineeringClassificationResult(
            doc_type="Phụ lục hợp đồng",
            doc_type_code="PLHĐ",
            document_group="Hợp đồng",
            doc_number=(existing_doc_number or (num_m.group(1).strip() if num_m else None)),
            summary=existing_summary,
            confidence=0.95,
            rule_name="engineering_plhd",
        )

    # 2. Hợp đồng (HĐ)
    if not has_strict_admin_type and not has_vv_header and (
        re.search(
            r"(?:^|\n)\s*HOP DONG(?:\s+(?:XAY LAP|TU VAN|THI CONG|TRON GOI|KINH TE|MUA SAM|CUNG CAP|EPC|FIDIC))?",
            head_upper,
        )
        or "CONTRACT AGREEMENT" in head_upper
        or re.search(r"\bHD(?:XL|TV|KT|TC)?[-_\s]?\d{1,4}\b", fname_upper)
        or "HDXL" in fname_upper
        or "HOP DONG" in fname_upper
    ):
        num_m = _CONTRACT_NUM_RE.search(p1_raw)
        return EngineeringClassificationResult(
            doc_type="Hợp đồng",
            doc_type_code="HĐ",
            document_group="Hợp đồng",
            doc_number=(existing_doc_number or (num_m.group(1).strip() if num_m else None)),
            summary=existing_summary,
            confidence=0.94,
            rule_name="engineering_hd",
        )

    # 3. Biên bản nghiệm thu (BBNT) — refines generic "Biên bản" too
    if (
        "BIEN BAN NGHIEM THU" in head_upper
        or "NGHIEM THU CONG VIEC XAY DUNG" in head_upper
        or "NGHIEM THU HOAN THANH" in head_upper
        or "INSPECTION AND ACCEPTANCE" in head_upper
        or (not has_strict_admin_type and ("BBNT" in fname_upper or "NGHIEM THU" in fname_upper))
    ):
        return EngineeringClassificationResult(
            doc_type="Biên bản nghiệm thu",
            doc_type_code="BBNT",
            document_group="Chất lượng/Nghiệm thu",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.95,
            rule_name="engineering_bbnt",
        )

    # 4. Báo cáo khảo sát (BCKS)
    if (
        "BAO CAO KHAO SAT" in head_upper
        or "KHAO SAT DIA CHAT" in head_upper
        or "KHAO SAT DIA HINH" in head_upper
        or "GEOTECHNICAL INVESTIGATION REPORT" in head_upper
        or "TOPOGRAPHICAL SURVEY REPORT" in head_upper
        or (not has_strict_admin_type and "BCKS" in fname_upper)
    ):
        return EngineeringClassificationResult(
            doc_type="Báo cáo khảo sát",
            doc_type_code="BCKS",
            document_group="Khảo sát",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.94,
            rule_name="engineering_bcks",
        )

    # 5. Báo cáo thẩm tra (BCTT)
    if (
        "BAO CAO THAM TRA" in head_upper
        or "BAO CAO KET QUA THAM TRA" in head_upper
        or "THAM TRA THIET KE" in head_upper
        or "THAM TRA DU TOAN" in head_upper
        or "DESIGN VERIFICATION REPORT" in head_upper
        or (not has_strict_admin_type and "BCTT" in fname_upper)
    ):
        return EngineeringClassificationResult(
            doc_type="Báo cáo thẩm tra",
            doc_type_code="BCTT",
            document_group="Thẩm tra/Thẩm định",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.94,
            rule_name="engineering_bctt",
        )

    # 6. Chỉ dẫn kỹ thuật (CDKT)
    if not has_strict_admin_type and not has_vv_header and (
        "CHI DAN KY THUAT" in head_upper
        or "TECHNICAL SPECIFICATION" in head_upper
        or "CDKT" in fname_upper
        or "CHI DAN KY THUAT" in fname_upper
    ):
        return EngineeringClassificationResult(
            doc_type="Chỉ dẫn kỹ thuật",
            doc_type_code="CDKT",
            document_group="Thiết kế",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.93,
            rule_name="engineering_cdkt",
        )

    # 7. Dự toán / Bảng giá (DT)
    if not has_strict_admin_type and not has_vv_header and (
        "DU TOAN XAY DUNG" in head_upper
        or "BANG TONG HOP DU TOAN" in head_upper
        or "TONG DU TOAN" in head_upper
        or "BANG GIA DU THAU" in head_upper
        or "BOQ" in head_upper
        or "BILL OF QUANTITIES" in head_upper
        or re.search(r"(?:^|\n)\s*DU TOAN\b", head_upper)
        or re.search(r"\b(?:DT|DU TOAN|BOQ)\b", fname_upper)
    ):
        return EngineeringClassificationResult(
            doc_type="Dự toán / Bảng giá",
            doc_type_code="DT",
            document_group="Thiết kế",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.92,
            rule_name="engineering_dt",
        )

    # 8. Hồ sơ mời thầu (HSMT)
    if not has_strict_admin_type and not has_vv_header and (
        "HO SO MOI THAU" in head_upper
        or "E-HSMT" in head_upper
        or "BIDDING DOCUMENT" in head_upper
        or "HSMT" in fname_upper
    ):
        return EngineeringClassificationResult(
            doc_type="Hồ sơ mời thầu",
            doc_type_code="HSMT",
            document_group="Đấu thầu",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.93,
            rule_name="engineering_hsmt",
        )

    # 9. Hồ sơ dự thầu (HSDT)
    if not has_strict_admin_type and not has_vv_header and (
        "HO SO DU THAU" in head_upper
        or "E-HSDT" in head_upper
        or "HO SO DE XUAT KY THUAT" in head_upper
        or "HO SO DE XUAT TAI CHINH" in head_upper
        or "HSDT" in fname_upper
    ):
        return EngineeringClassificationResult(
            doc_type="Hồ sơ dự thầu",
            doc_type_code="HSDT",
            document_group="Đấu thầu",
            doc_number=existing_doc_number,
            summary=existing_summary,
            confidence=0.93,
            rule_name="engineering_hsdt",
        )

    # 10. Chứng chỉ / CO-CQ (CC)
    if not has_strict_admin_type and not has_vv_header and (
        "CHUNG CHI XUAT XUONG" in head_upper
        or "CHUNG CHI CHAT LUONG" in head_upper
        or "CERTIFICATE OF ORIGIN" in head_upper
        or "CERTIFICATE OF QUALITY" in head_upper
        or "MILL TEST CERTIFICATE" in head_upper
        or "CO/CQ" in head_upper
        or "CO-CQ" in head_upper
        or "CO_CQ" in fname_upper
        or "COCQ" in fname_upper
        or "CHUNG CHI" in head_upper
    ):
        cert_m = _CERT_NUM_RE.search(p1_raw)
        return EngineeringClassificationResult(
            doc_type="Chứng chỉ / CO-CQ",
            doc_type_code="CC",
            document_group="Chất lượng/Nghiệm thu",
            doc_number=(existing_doc_number or (cert_m.group(1).strip() if cert_m else None)),
            summary=existing_summary,
            confidence=0.92,
            rule_name="engineering_cocq",
        )

    # 10a. Bảng tiến độ (BTD) — construction schedules, master schedules, Gantt charts
    has_schedule_head = any(
        cue in head_upper
        for cue in (
            "BANG TIEN DO",
            "TIEN DO THI CONG",
            "TIEN DO TONG THE",
            "TIEN DO CHI TIET",
            "BIEU DO TIEN DO",
            "KE HOACH TIEN DO",
            "TIEN DO THUC HIEN",
            "TIEN DO DU AN",
            "MASTER SCHEDULE",
            "CONSTRUCTION SCHEDULE",
            "WORK SCHEDULE",
            "GANTT",
        )
    )
    has_schedule_fname = bool(
        re.search(r"\b(?:BTD|TDTC|TIEN[\s_\-]?DO|SCHEDULE|GANTT)\b", fname_upper)
        or "TIEN DO" in fname_upper
    )
    if not has_strict_admin_type and not has_vv_header and (has_schedule_head or has_schedule_fname):
        sched_summary = existing_summary
        if not sched_summary:
            for ln in head_lines:
                up_ln = to_matching_upper(ln)
                if any(
                    k in up_ln
                    for k in ("TIEN DO", "SCHEDULE", "GANTT", "BIEU DO")
                ) and len(ln) >= 6:
                    sched_summary = ln[:220]
                    break
        return EngineeringClassificationResult(
            doc_type="Bảng tiến độ",
            doc_type_code="BTD",
            document_group="Thi công",
            doc_number=existing_doc_number,
            summary=sched_summary,
            confidence=0.93 if has_schedule_head else 0.87,
            rule_name="engineering_schedule",
        )

    # 10a2. Bảng biểu / Bảng tổng hợp kỹ thuật (BANG) — A3/A4 engineering summary tables, parameter tables, lists (VN/CN/EN)
    # Never classify a formal Standard cover (TB/GB/TCVN/设计规范) as a table.
    _std_cover_cues = (
        "TIEU CHUAN CONG NGHIEP",
        "TIEU CHUAN QUOC GIA",
        "QUY PHAM THIET KE",
        "CODE FOR DESIGN",
    )
    _is_std_cover = any(c in head_upper for c in _std_cover_cues) or any(
        zh in p1_raw[:800] for zh in ("中华人民共和国行业标准", "中华人民共和国国家标准", "设计规范", "施工规范")
    )
    _table_cjk_cues = ("汇总表", "统计表", "一览表", "明细表", "对照表", "技术标准表", "参数表", "工程量表")
    _table_vn_en_cues = (
        "BANG TONG HOP",
        "BANG THONG KE",
        "BANG THONG SO",
        "BANG SO SANH",
        "BIEU TONG HOP",
        "BIEU THONG KE",
        "BANG CHI TIET KHOI LUONG",
        "DANH MUC BAN VE",
        "SUMMARY TABLE",
        "TECHNICAL PARAMETERS TABLE",
        "TECHNICAL STANDARDS TABLE",
    )
    has_table_head = (not _is_std_cover) and (
        any(cue in head_upper for cue in _table_vn_en_cues)
        or any(zh in "\n".join(head_lines[:10]) for zh in _table_cjk_cues)
    )
    if not has_strict_admin_type and not has_vv_header and has_table_head:
        tbl_summary = existing_summary
        if not tbl_summary:
            for ln in head_lines[:10]:
                up_ln = to_matching_upper(ln)
                if (
                    any(k in up_ln for k in ("BANG ", "BIEU ", "DANH MUC", "TABLE"))
                    or any(zh in ln for zh in _table_cjk_cues)
                ) and len(ln.strip()) >= 4:
                    tbl_summary = ln.strip()[:220]
                    break
        return EngineeringClassificationResult(
            doc_type="Bảng biểu",
            doc_type_code="BANG",
            document_group="Thiết kế",
            doc_number=existing_doc_number,
            summary=tbl_summary,
            confidence=0.92,
            rule_name="engineering_table_schedule",
        )

    # 10b. Hồ sơ thiết kế (HSTK) — design dossiers, TKKT, TKBVTC, TKCS, thuyết minh thiết kế
    # Note: pure single-sheet landscape CAD drawings with explicit "BẢN VẼ" / "TỶ LỆ 1:" fall through to rule 11 (Bản vẽ).
    landscape = is_landscape_page(p1) if p1 is not None else False
    has_design_dossier_head = any(
        cue in head_upper
        for cue in (
            "HO SO THIET KE",
            "THUYET MINH THIET KE",
            "THUYET MINH TINH TOAN",
            "THUYET MINH TONG HOP",
            "THIET KE KY THUAT",
            "THIET KE CO SO",
            "THIET KE BAN VE THI CONG",
            "HO SO HOAN CONG",
            "TECHNICAL DESIGN",
            "DETAILED DESIGN",
            "BASIC DESIGN",
            "DESIGN REPORT",
        )
    )
    has_design_dossier_fname = bool(
        re.search(r"\b(?:HSTK|TKKT|TKBVTC|TKCS|THUYET[\s_\-]?MINH|THIET[\s_\-]?KE)\b", fname_upper)
        or "HO SO THIET KE" in fname_upper
        or "THUYET MINH" in fname_upper
    )
    is_pure_cad_sheet = (
        landscape
        and ("TY LE 1:" in full_upper or "TY LE: 1:" in full_upper or "KHUNG TEN" in full_upper)
        and "THUYET MINH" not in head_upper
        and "HO SO THIET KE" not in head_upper
    )
    if (
        not has_strict_admin_type
        and not has_vv_header
        and not is_pure_cad_sheet
        and (has_design_dossier_head or has_design_dossier_fname)
    ):
        design_summary = existing_summary
        if not design_summary:
            for ln in head_lines:
                up_ln = to_matching_upper(ln)
                if any(
                    k in up_ln
                    for k in ("THIET KE", "THUYET MINH", "HOAN CONG", "DESIGN")
                ) and len(ln) >= 6:
                    design_summary = ln[:220]
                    break
        return EngineeringClassificationResult(
            doc_type="Hồ sơ thiết kế",
            doc_type_code="HSTK",
            document_group="Thiết kế",
            doc_number=existing_doc_number,
            summary=design_summary,
            confidence=0.93 if has_design_dossier_head else 0.87,
            rule_name="engineering_design_dossier",
        )

    # 11. Bản vẽ (BV) — landscape sheet or explicit drawing/title block signals
    has_drawing_cue = any(
        cue in full_upper
        for cue in (
            "BAN VE",
            "KHUNG TEN",
            "KY HIEU BAN VE",
            "TEN BAN VE",
            "TY LE 1:",
            "TY LE: 1:",
            "MAT BANG",
            "MAT CAT",
            "TRAC DOC",
            "TRAC NGANG",
            "DRAWING NO",
            "DRAWING TITLE",
            "BVTC",
        )
    ) or bool(re.search(r"\b(?:BV|BVTC|TKBVTC|BAN VE)\b", fname_upper))

    if p1 is not None and not has_strict_admin_type and not has_vv_header and (
        has_drawing_cue or landscape
    ):
        dwg_code, dwg_title = extract_landscape_drawing_title_block(p1)
        if has_drawing_cue or dwg_code or dwg_title:
            return EngineeringClassificationResult(
                doc_type="Bản vẽ",
                doc_type_code="BV",
                document_group="Thiết kế",
                doc_number=dwg_code or existing_doc_number,
                summary=dwg_title or existing_summary,
                confidence=0.92 if (dwg_code or dwg_title) else 0.84,
                rule_name="engineering_drawing_title_block" if landscape else "engineering_drawing",
                is_landscape_drawing=landscape,
            )

    return None


def apply_engineering_classification(
    result: ExtractionResult,
    *,
    pages: Sequence[PageContent],
    file_path: Path | str | None = None,
    custom_rules: Sequence[CustomClassificationRule | dict[str, Any]] | None = None,
    scorer: ConfidenceScorer | None = None,
) -> tuple[ExtractionResult, bool]:
    """Enrich `ExtractionResult` with non-standard Ban QLDA engineering classification & title-block metadata."""
    if result.review_status == ReviewStatus.SKIPPED_NON_TEXT:
        return result, False

    scorer = scorer or ConfidenceScorer()
    hit = classify_engineering_document(
        pages,
        file_path,
        custom_rules=custom_rules,
        existing_doc_type=result.doc_type,
        existing_doc_number=result.doc_number,
        existing_summary=result.summary,
    )
    if hit is None:
        return result, False

    src = pages[0].text_source if pages else TextSource.UNKNOWN
    bd = scorer.build_breakdown(
        text_source=src,
        ocr_confidence=pages[0].ocr_confidence if pages else None,
        structure_confidence=hit.confidence,
        rule_confidence=hit.confidence,
        dictionary_fuzzy_confidence=hit.confidence,
    )

    result.doc_type = hit.doc_type
    result.field_traces["doc_type"] = FieldTrace(
        field_name="doc_type",
        raw_extracted_value=hit.doc_type,
        normalized_value=hit.doc_type,
        current_value=hit.doc_type,
        source_page=1,
        confidence_score=bd.combined_confidence,
        confidence_breakdown=bd,
        extraction_method=ExtractionMethod.REGEX,
        extraction_rule=hit.rule_name,
        text_source=src,
        review_status=ReviewStatus.AUTO_VERIFIED,
    )

    if hit.document_group and (not result.document_group or result.document_group == "Khác" or hit.is_custom_rule):
        result.document_group = hit.document_group
        result.field_traces["document_group"] = FieldTrace(
            field_name="document_group",
            raw_extracted_value=hit.document_group,
            normalized_value=hit.document_group,
            current_value=hit.document_group,
            source_page=1,
            confidence_score=bd.combined_confidence,
            confidence_breakdown=bd,
            extraction_method=ExtractionMethod.REGEX,
            extraction_rule=hit.rule_name,
            text_source=src,
            review_status=ReviewStatus.AUTO_VERIFIED,
        )

    if hit.doc_number and (not result.doc_number or hit.is_landscape_drawing):
        result.doc_number = hit.doc_number
        result.doc_number_normalized = hit.doc_number.upper()
        result.field_traces["doc_number"] = FieldTrace(
            field_name="doc_number",
            raw_extracted_value=hit.doc_number,
            normalized_value=hit.doc_number.upper(),
            current_value=hit.doc_number,
            source_page=1,
            confidence_score=bd.combined_confidence,
            confidence_breakdown=bd,
            extraction_method=ExtractionMethod.REGEX,
            extraction_rule=hit.rule_name,
            text_source=src,
            review_status=ReviewStatus.AUTO_VERIFIED,
        )

    if hit.summary and (not result.summary or hit.is_landscape_drawing):
        result.summary = hit.summary
        result.field_traces["summary"] = FieldTrace(
            field_name="summary",
            raw_extracted_value=hit.summary,
            normalized_value=hit.summary,
            current_value=hit.summary,
            source_page=1,
            confidence_score=bd.combined_confidence,
            confidence_breakdown=bd,
            extraction_method=ExtractionMethod.REGEX,
            extraction_rule=hit.rule_name,
            text_source=src,
            review_status=ReviewStatus.AUTO_VERIFIED,
        )

    for kw in (hit.doc_type, hit.doc_type_code, hit.document_group):
        if kw and kw not in result.keywords:
            result.keywords.append(kw)
    return result, True
