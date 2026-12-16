"""Document Reference & Reply Chain Linker with automatic Ban QLDA response status tracking (v1.1.0).

Extracts cited document numbers from Vietnamese & English administrative texts:
- `PHUC_DAP`: Phúc đáp / Trả lời / Hồi đáp công văn số ... / Reply to Letter No. ...
- `CAN_CU`: Căn cứ / Thực hiện / Theo đề nghị tại Quyết định/Công văn/Tờ trình số ...
- `KEM_THEO`: Kèm theo / Đính kèm / Ban hành kèm theo ...

Persists links in SQLite `document_references`, resolves parent/child matches across documents,
and auto-marks incoming documents as `Đã trả lời` when a matching outgoing reply exists
(or `Quá hạn` when a response deadline has elapsed without reply).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pdf_doc_manager.constants import (
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_PENDING,
    REPLY_STATUS_REPLIED,
)
from pdf_doc_manager.infrastructure.ai.model_router import TaskType
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories.document_repo import (
    DocumentRepository,
    strip_vietnamese_accents,
)
from pdf_doc_manager.infrastructure.extraction.doc_number_parser import (
    compact_doc_number_separators,
    extract_standard_code,
    normalize_doc_number,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("infrastructure.extraction.reference_linker")

REL_CAN_CU = "CAN_CU"
REL_PHUC_DAP = "PHUC_DAP"
REL_KEM_THEO = "KEM_THEO"
REL_DIEU_CHINH = "DIEU_CHINH"
REL_LIEN_QUAN = "LIEN_QUAN"

RELATION_LABELS_VI: dict[str, str] = {
    REL_PHUC_DAP: "Phúc đáp / Trả lời",
    REL_DIEU_CHINH: "Điều chỉnh / Thay thế / Bổ sung",
    REL_CAN_CU: "Căn cứ pháp lý / Dẫn chiếu",
    REL_KEM_THEO: "Kèm theo / Đính kèm",
    REL_LIEN_QUAN: "Văn bản liên quan",
}

# Vietnamese & English administrative document number token (must contain digits + slash or hyphen)
_DOC_NUM_TOKEN_RE = re.compile(
    r"(?<![A-Z0-9])(\d{1,6}\s*/\s*[A-ZĐ0-9][A-ZĐ0-9\-/\.]{1,28})(?![A-Z0-9])",
    re.IGNORECASE,
)

_EN_REF_TOKEN_RE = re.compile(
    r"(?:Letter\s+No\.?|Ref\.?\s*No\.?|Contract\s+No\.?)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/\.]{3,32})",
    re.IGNORECASE,
)

# Chinese red-header document numbers: e.g. "四院老河海研〔2026〕068号"
_CN_REF_TOKEN_RE = re.compile(
    r"([\u4e00-\u9fff]{2,14}\s*[〔\[\(（]\s*(?:19|20)\d{2}\s*[〕\]\)）]\s*\d{1,6}\s*号)"
)

# Contract / Addendum explicit numbers (including non-slash forms like "HĐ-TV-01/2026" or "11-2026-HDTV")
_CONTRACT_REF_TOKEN_RE = re.compile(
    r"(?:H[ợo]p\s+đ[ồo]ng(?:\s+(?:t[ưu]\s+v[ấa]n|x[âa]y\s+l[ắa]p|thi\s+c[ôo]ng|tr[ọo]n\s+g[óo]i))?|"
    r"Ph[ụu]\s+l[ụu]c\s+h[ợo]p\s+đ[ồo]ng)\s*(?:s[ốo]|No\.?)\s*[:\.\-]?\s*"
    r"([A-Z0-9][A-Z0-9Đ/\-\.]{2,34})",
    re.IGNORECASE,
)

_DIEU_CHINH_CUES: tuple[str, ...] = (
    "DIEU CHINH",
    "THAY THE",
    "SUA DOI",
    "BO SUNG",
    "BAI BO",
    "HUY BO",
    "AMENDING",
    "SUPERSEDING",
    "REPLACING",
    "SUPERCEDE",
)

_PHUC_DAP_CUES: tuple[str, ...] = (
    "PHUC DAP",
    "TRA LOI",
    "HOI DAP",
    "PHAN HOI",
    "REPLY TO",
    "IN RESPONSE TO",
    "YOUR REF",
    "FURTHER TO YOUR LETTER",
)

_KEM_THEO_CUES: tuple[str, ...] = (
    "KEM THEO",
    "DINH KEM",
    "BAN HANH KEM THEO",
    "ATTACHED TO",
    "ENCLOSED WITH",
)

_CAN_CU_CUES: tuple[str, ...] = (
    "CAN CU",
    "THUC HIEN",
    "THEO DE NGHI TAI",
    "THEO VAN BAN",
    "THEO CONG VAN",
    "THEO QUYET DINH",
    "THEO THONG BAO",
    "THEO TO TRINH",
    "PURSUANT TO",
    "ACCORDING TO",
)

_DATE_LIKE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4}$")

REFERENCE_AI_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "citations": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "cited_doc_number": {"type": "STRING"},
                    "relation_type": {
                        "type": "STRING",
                        "enum": [REL_PHUC_DAP, REL_DIEU_CHINH, REL_CAN_CU, REL_KEM_THEO, REL_LIEN_QUAN],
                    },
                    "context": {"type": "STRING"},
                },
                "required": ["cited_doc_number", "relation_type"],
            },
        }
    },
    "required": ["citations"],
}


@dataclass(slots=True)
class ExtractedCitation:
    """One cited document number extracted from document body/summary text."""

    cited_doc_number: str
    cited_doc_number_normalized: str
    relation_type: str = REL_CAN_CU
    context: str = ""


@dataclass(slots=True)
class LinkedDocumentEntry:
    """Resolved or unresolved citation link displayed in ReviewView's Reference Chain pane."""

    link_id: int
    source_doc_id: int
    target_doc_id: int | None
    cited_doc_number: str
    relation_type: str
    context: str
    role: str  # "PARENT_REF" | "CHILD_REPLY"
    linked_doc_id: int | None = None
    linked_doc_number: str | None = None
    linked_doc_type: str | None = None
    linked_issue_date: str | None = None
    linked_issuer: str | None = None
    linked_summary: str | None = None
    linked_direction: str | None = None
    linked_reply_status: str | None = None


@dataclass(slots=True)
class ReferenceChainSummary:
    """Complete parent/child correspondence chain for a single document."""

    document_id: int
    parent_references: list[LinkedDocumentEntry] = field(default_factory=list)
    child_replies: list[LinkedDocumentEntry] = field(default_factory=list)
    unresolved_citations: list[LinkedDocumentEntry] = field(default_factory=list)


def _alnum_key(doc_num: str | None) -> str:
    return re.sub(r"[^A-Z0-9]+", "", strip_vietnamese_accents(doc_num or "").upper())


def _classify_relation_from_context(context_before: str) -> str:
    up = to_matching_upper(context_before)
    if any(cue in up for cue in _PHUC_DAP_CUES):
        return REL_PHUC_DAP
    if any(cue in up for cue in _DIEU_CHINH_CUES):
        return REL_DIEU_CHINH
    if any(cue in up for cue in _KEM_THEO_CUES):
        return REL_KEM_THEO
    if any(cue in up for cue in _CAN_CU_CUES):
        return REL_CAN_CU
    return REL_LIEN_QUAN


def _clean_cited_number(raw: str) -> tuple[str, str] | None:
    cleaned = raw.strip(" .,;:()[]{}\"'")
    if not cleaned or _DATE_LIKE_RE.match(cleaned):
        return None
    # Preserve Chinese red-header numbers intact (e.g. "四院老河海研〔2026〕068号")
    if _CN_REF_TOKEN_RE.fullmatch(cleaned):
        compact_cn = re.sub(r"\s+", "", cleaned)
        return compact_cn, compact_cn
    # Preserve technical standard codes intact (e.g. "TB 10093-2017", "TCVN 11823-2017")
    std_code = extract_standard_code(cleaned)
    if std_code and len(cleaned) <= 40:
        return std_code, std_code.upper()
    # Reject ratio/scale tokens like 1/500 or pure numeric fractions
    if re.match(r"^\d+/\d+$", cleaned):
        return None
    disp = compact_doc_number_separators(cleaned)
    norm = normalize_doc_number(disp)
    if not disp or not norm:
        return None
    # Must contain at least one letter (to avoid dates/fractions) and one digit
    if not (any(ch.isalpha() for ch in norm) and any(ch.isdigit() for ch in norm)):
        return None
    return disp, norm


def extract_document_citations(
    text: str | None,
    *,
    own_doc_number: str | None = None,
) -> list[ExtractedCitation]:
    """Extract all cited document numbers (`Căn cứ`, `Phúc đáp / Trả lời`, `Kèm theo`) from text."""
    if not text or not text.strip():
        return []

    own_alnum = _alnum_key(own_doc_number)
    citations: list[ExtractedCitation] = []
    seen: set[tuple[str, str]] = set()

    # Split into logical clauses/lines to keep relation classification accurate per citation
    segments = re.split(r"[\n;]+", text)
    for seg in segments:
        line = normalize_inline_whitespace(seg)
        if not line:
            continue
        # Skip standalone header "Số: <own>" lines unless they also contain a citation cue
        seg_up = to_matching_upper(line)
        is_header_own_line = seg_up.startswith(("SO:", "SO ")) and not any(
            c in seg_up for c in (*_PHUC_DAP_CUES, *_DIEU_CHINH_CUES, *_CAN_CU_CUES, *_KEM_THEO_CUES)
        )

        matches: list[tuple[int, int, str]] = []
        for m in _DOC_NUM_TOKEN_RE.finditer(line):
            matches.append((m.start(), m.end(), m.group(1)))
        for m in _EN_REF_TOKEN_RE.finditer(line):
            matches.append((m.start(), m.end(), m.group(1)))
        for m in _CN_REF_TOKEN_RE.finditer(line):
            matches.append((m.start(), m.end(), m.group(1)))
        for m in _CONTRACT_REF_TOKEN_RE.finditer(line):
            matches.append((m.start(1), m.end(1), m.group(1)))
        # Technical standards cited in text (e.g. "theo tiêu chuẩn TB 10093-2017 / TCVN 11823-2017")
        if any(kw in seg_up for kw in ("TIEU CHUAN", "QUY CHUAN", "QUY PHAM", "STANDARD", "CODE", "TCVN", "QCVN")):
            std_hit = extract_standard_code(line)
            if std_hit:
                idx_s = line.upper().find(std_hit.split()[0].upper())
                matches.append((max(0, idx_s), min(len(line), max(0, idx_s) + len(std_hit)), std_hit))

        for start, end, raw_tok in matches:
            cleaned = _clean_cited_number(raw_tok)
            if cleaned is None:
                continue
            disp, norm = cleaned
            tok_alnum = _alnum_key(norm)
            if own_alnum and tok_alnum == own_alnum:
                continue
            if is_header_own_line:
                continue

            prefix_ctx = line[max(0, start - 110) : start]
            rel_type = _classify_relation_from_context(prefix_ctx)
            # If the full segment starts with a cue (e.g., second cited doc after "và"), inherit it
            if rel_type == REL_LIEN_QUAN:
                rel_type = _classify_relation_from_context(line[:end])
            # Ignore stray doc-number-like tokens with no legal/admin citation context
            if rel_type == REL_LIEN_QUAN and not any(
                w in to_matching_upper(prefix_ctx)
                for w in ("SO ", "SO:", "CONG VAN", "QUYET DINH", "TO TRINH", "THONG BAO", "VAN BAN", "HOP DONG", "BIEN BAN", "LETTER", "REF")
            ):
                continue

            key = (tok_alnum, rel_type)
            if key in seen:
                continue
            seen.add(key)
            snippet = line[max(0, start - 60) : min(len(line), end + 70)].strip()
            citations.append(
                ExtractedCitation(
                    cited_doc_number=disp,
                    cited_doc_number_normalized=norm,
                    relation_type=rel_type,
                    context=snippet,
                )
            )
    return citations


def extract_citations_with_ai(
    ai_client: Any,
    text: str,
    *,
    own_doc_number: str | None = None,
) -> list[ExtractedCitation]:
    """Optional AI-assisted reference chain extraction routed via `reference_chain_analysis`."""
    if ai_client is None or not getattr(ai_client, "is_configured", lambda: False)():
        return []
    prompt = (
        "Hãy trích xuất toàn bộ các số hiệu văn bản được viện dẫn trong tài liệu sau "
        f"(KHÔNG bao gồm số hiệu của chính văn bản này: {own_doc_number or 'không rõ'}).\n"
        "Phân loại relation_type:\n"
        "- PHUC_DAP: văn bản này phúc đáp / trả lời / hồi đáp văn bản được viện dẫn.\n"
        "- CAN_CU: căn cứ pháp lý, thực hiện theo, theo đề nghị tại văn bản được viện dẫn.\n"
        "- KEM_THEO: ban hành kèm theo / đính kèm.\n"
        "- LIEN_QUAN: dẫn chiếu liên quan khác.\n\n"
        f"Nội dung:\n{text[:8000]}"
    )
    try:
        data = ai_client.generate_structured_json(
            prompt,
            REFERENCE_AI_SCHEMA,
            task_type=TaskType.REFERENCE_CHAIN_ANALYSIS,
        )
    except Exception as exc:
        logger.warning("Phân tích chuỗi liên kết bằng AI lỗi: %s", exc)
        return []

    own_alnum = _alnum_key(own_doc_number)
    out: list[ExtractedCitation] = []
    for item in data.get("citations") or []:
        if not isinstance(item, dict):
            continue
        cleaned = _clean_cited_number(str(item.get("cited_doc_number") or ""))
        if cleaned is None:
            continue
        disp, norm = cleaned
        if own_alnum and _alnum_key(norm) == own_alnum:
            continue
        rel = str(item.get("relation_type") or REL_CAN_CU).strip().upper()
        if rel not in (REL_PHUC_DAP, REL_DIEU_CHINH, REL_CAN_CU, REL_KEM_THEO, REL_LIEN_QUAN):
            rel = REL_LIEN_QUAN
        out.append(
            ExtractedCitation(
                cited_doc_number=disp,
                cited_doc_number_normalized=norm,
                relation_type=rel,
                context=normalize_inline_whitespace(str(item.get("context") or "")),
            )
        )
    return out


class ReferenceLinker:
    """SQLite-backed correspondence & legal reference graph manager."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)

    def _build_doc_lookup_in_tx(self, conn: sqlite3.Connection) -> tuple[dict[str, int], dict[str, int]]:
        exact_map: dict[str, int] = {}
        alnum_map: dict[str, int] = {}
        rows = conn.execute(
            "SELECT id, doc_number, doc_number_normalized FROM documents WHERE doc_number IS NOT NULL OR doc_number_normalized IS NOT NULL"
        ).fetchall()
        for r in rows:
            did = int(r["id"])
            for raw_val in (r["doc_number_normalized"], r["doc_number"]):
                if not raw_val:
                    continue
                norm = normalize_doc_number(compact_doc_number_separators(str(raw_val)))
                if norm and norm not in exact_map:
                    exact_map[norm] = did
                ak = _alnum_key(str(raw_val))
                if ak and ak not in alnum_map:
                    alnum_map[ak] = did
        return exact_map, alnum_map

    def _refresh_reply_statuses_in_tx(
        self,
        conn: sqlite3.Connection,
        *,
        today: date | None = None,
    ) -> dict[str, int]:
        """Auto-mark incoming/parent documents as `Đã trả lời` when a reply exists, or `Quá hạn` if overdue."""
        ref_today = (today or date.today()).isoformat()
        marked_replied = 0
        marked_overdue = 0

        # 1. Any target_doc_id cited via PHUC_DAP OR cited by an outgoing 'Văn bản Đi' -> 'Đã trả lời'
        replied_rows = conn.execute(
            """
            SELECT DISTINCT r.target_doc_id AS doc_id
            FROM document_references r
            JOIN documents src ON src.id = r.source_doc_id
            JOIN documents tgt ON tgt.id = r.target_doc_id
            WHERE r.target_doc_id IS NOT NULL
              AND r.source_doc_id != r.target_doc_id
              AND (
                  r.relation_type = 'PHUC_DAP'
                  OR (
                      src.direction = 'Văn bản Đi'
                      AND COALESCE(tgt.direction, 'Văn bản Đến') != 'Văn bản Đi'
                  )
              )
            """
        ).fetchall()
        replied_ids = [int(row["doc_id"]) for row in replied_rows]
        if replied_ids:
            placeholders = ", ".join("?" for _ in replied_ids)
            cur = conn.execute(
                f"""
                UPDATE documents
                SET reply_status = ?
                WHERE id IN ({placeholders})
                  AND COALESCE(reply_status, '') != ?
                """,
                [REPLY_STATUS_REPLIED, *replied_ids, REPLY_STATUS_REPLIED],
            )
            marked_replied = int(cur.rowcount or 0)

        # 2. Pending documents with past response_deadline -> 'Quá hạn'
        cur_od = conn.execute(
            """
            UPDATE documents
            SET reply_status = ?
            WHERE COALESCE(reply_status, ?) = ?
              AND response_deadline IS NOT NULL
              AND LENGTH(TRIM(response_deadline)) >= 10
              AND SUBSTR(TRIM(response_deadline), 1, 10) < ?
            """,
            (REPLY_STATUS_OVERDUE, REPLY_STATUS_PENDING, REPLY_STATUS_PENDING, ref_today),
        )
        marked_overdue = int(cur_od.rowcount or 0)
        return {"marked_replied": marked_replied, "marked_overdue": marked_overdue}

    def index_document_references(
        self,
        document_id: int,
        *,
        text: str | None = None,
        own_doc_number: str | None = None,
        ai_client: Any | None = None,
        today: date | None = None,
        refresh_statuses: bool = True,
    ) -> list[ExtractedCitation]:
        """Extract citations for `document_id`, link matching SQLite records, and update reply statuses."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            return []

        effective_own = own_doc_number if own_doc_number is not None else doc.doc_number
        if text is None:
            pages = self.doc_repo.get_pages(document_id)
            parts = [doc.summary or "", *(p.raw_text or "" for p in pages[:6])]
            effective_text = "\n".join(p for p in parts if p)
        else:
            effective_text = text

        citations = extract_document_citations(effective_text, own_doc_number=effective_own)
        if ai_client is not None:
            seen_keys = {(_alnum_key(c.cited_doc_number_normalized), c.relation_type) for c in citations}
            for ai_c in extract_citations_with_ai(ai_client, effective_text, own_doc_number=effective_own):
                k = (_alnum_key(ai_c.cited_doc_number_normalized), ai_c.relation_type)
                if k not in seen_keys:
                    seen_keys.add(k)
                    citations.append(ai_c)

        with self.db.transaction() as conn:
            exact_map, alnum_map = self._build_doc_lookup_in_tx(conn)
            conn.execute(
                "DELETE FROM document_references WHERE source_doc_id = ?",
                (document_id,),
            )
            for cit in citations:
                tgt_id = exact_map.get(cit.cited_doc_number_normalized) or alnum_map.get(
                    _alnum_key(cit.cited_doc_number_normalized)
                )
                if tgt_id == document_id:
                    continue
                conn.execute(
                    """
                    INSERT OR REPLACE INTO document_references (
                        source_doc_id, target_doc_id, cited_doc_number,
                        cited_doc_number_normalized, relation_type, citation_context
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        tgt_id,
                        cit.cited_doc_number,
                        cit.cited_doc_number_normalized,
                        cit.relation_type,
                        cit.context,
                    ),
                )

            # Back-link: if earlier documents cited THIS document's number before it existed in DB
            own_norm = (
                normalize_doc_number(compact_doc_number_separators(effective_own))
                if effective_own
                else None
            )
            own_ak = _alnum_key(effective_own)
            if own_norm or own_ak:
                unresolved = conn.execute(
                    "SELECT id, source_doc_id, cited_doc_number_normalized FROM document_references WHERE target_doc_id IS NULL"
                ).fetchall()
                for row in unresolved:
                    if int(row["source_doc_id"]) == document_id:
                        continue
                    c_norm = str(row["cited_doc_number_normalized"] or "")
                    if (own_norm and c_norm == own_norm) or (own_ak and _alnum_key(c_norm) == own_ak):
                        conn.execute(
                            "UPDATE document_references SET target_doc_id = ? WHERE id = ?",
                            (document_id, int(row["id"])),
                        )

            if refresh_statuses:
                self._refresh_reply_statuses_in_tx(conn, today=today)

        return citations

    def relink_documents(
        self,
        doc_ids: list[int] | None = None,
        *,
        folder_ids: list[int] | None = None,
        today: date | None = None,
    ) -> dict[str, int]:
        """Re-index citations for selected `doc_ids`, a scoped project's `folder_ids`, or all indexed documents."""
        if doc_ids is not None:
            target_ids = [int(d) for d in dict.fromkeys(doc_ids) if d is not None]
        elif folder_ids:
            clean_fids = [int(fid) for fid in dict.fromkeys(folder_ids) if fid is not None]
            placeholders = ",".join("?" for _ in clean_fids)
            with self.db.read_connection() as conn:
                target_ids = [
                    int(r["id"])
                    for r in conn.execute(
                        f"SELECT id FROM documents WHERE folder_id IN ({placeholders}) ORDER BY id ASC",
                        tuple(clean_fids),
                    ).fetchall()
                ]
        else:
            with self.db.read_connection() as conn:
                target_ids = [
                    int(r["id"])
                    for r in conn.execute("SELECT id FROM documents ORDER BY id ASC").fetchall()
                ]

        total_citations = 0
        for did in target_ids:
            cits = self.index_document_references(did, today=today, refresh_statuses=False)
            total_citations += len(cits)
        with self.db.transaction() as conn:
            status_stats = self._refresh_reply_statuses_in_tx(conn, today=today)
            resolved_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM document_references WHERE target_doc_id IS NOT NULL"
                ).fetchone()[0]
            )
        return {
            "documents_scanned": len(target_ids),
            "citations_extracted": total_citations,
            "links_resolved": resolved_cnt,
            **status_stats,
        }

    def relink_all_documents(
        self,
        *,
        folder_ids: list[int] | None = None,
        today: date | None = None,
    ) -> dict[str, int]:
        """Re-index citations for all indexed documents (or scoped `folder_ids`) and refresh links & reply statuses."""
        return self.relink_documents(None, folder_ids=folder_ids, today=today)

    def get_reference_chain(self, document_id: int) -> ReferenceChainSummary:
        """Load both outgoing citations (parents) and incoming replies/citations (children) for `document_id`."""
        parents: list[LinkedDocumentEntry] = []
        unresolved: list[LinkedDocumentEntry] = []
        children: list[LinkedDocumentEntry] = []

        with self.db.read_connection() as conn:
            out_rows = conn.execute(
                """
                SELECT r.id AS link_id, r.source_doc_id, r.target_doc_id,
                       r.cited_doc_number, r.relation_type, r.citation_context,
                       d.doc_number, d.doc_type, d.issue_date, d.issuer_name,
                       d.summary, d.direction, d.reply_status
                FROM document_references r
                LEFT JOIN documents d ON d.id = r.target_doc_id
                WHERE r.source_doc_id = ?
                ORDER BY CASE r.relation_type
                    WHEN 'PHUC_DAP' THEN 0
                    WHEN 'CAN_CU' THEN 1
                    WHEN 'KEM_THEO' THEN 2
                    ELSE 3 END, r.id ASC
                """,
                (document_id,),
            ).fetchall()
            for r in out_rows:
                entry = LinkedDocumentEntry(
                    link_id=int(r["link_id"]),
                    source_doc_id=int(r["source_doc_id"]),
                    target_doc_id=r["target_doc_id"],
                    cited_doc_number=str(r["cited_doc_number"]),
                    relation_type=str(r["relation_type"]),
                    context=str(r["citation_context"] or ""),
                    role="PARENT_REF",
                    linked_doc_id=int(r["target_doc_id"]) if r["target_doc_id"] is not None else None,
                    linked_doc_number=r["doc_number"],
                    linked_doc_type=r["doc_type"],
                    linked_issue_date=r["issue_date"],
                    linked_issuer=r["issuer_name"],
                    linked_summary=r["summary"],
                    linked_direction=r["direction"],
                    linked_reply_status=r["reply_status"],
                )
                if entry.linked_doc_id is not None:
                    parents.append(entry)
                else:
                    unresolved.append(entry)

            in_rows = conn.execute(
                """
                SELECT r.id AS link_id, r.source_doc_id, r.target_doc_id,
                       r.cited_doc_number, r.relation_type, r.citation_context,
                       d.doc_number, d.doc_type, d.issue_date, d.issuer_name,
                       d.summary, d.direction, d.reply_status
                FROM document_references r
                JOIN documents d ON d.id = r.source_doc_id
                WHERE r.target_doc_id = ?
                ORDER BY CASE r.relation_type
                    WHEN 'PHUC_DAP' THEN 0
                    WHEN 'KEM_THEO' THEN 1
                    ELSE 2 END, COALESCE(d.issue_date, '') DESC, r.id ASC
                """,
                (document_id,),
            ).fetchall()
            for r in in_rows:
                children.append(
                    LinkedDocumentEntry(
                        link_id=int(r["link_id"]),
                        source_doc_id=int(r["source_doc_id"]),
                        target_doc_id=int(r["target_doc_id"]),
                        cited_doc_number=str(r["cited_doc_number"]),
                        relation_type=str(r["relation_type"]),
                        context=str(r["citation_context"] or ""),
                        role="CHILD_REPLY",
                        linked_doc_id=int(r["source_doc_id"]),
                        linked_doc_number=r["doc_number"],
                        linked_doc_type=r["doc_type"],
                        linked_issue_date=r["issue_date"],
                        linked_issuer=r["issuer_name"],
                        linked_summary=r["summary"],
                        linked_direction=r["direction"],
                        linked_reply_status=r["reply_status"],
                    )
                )

        return ReferenceChainSummary(
            document_id=document_id,
            parent_references=parents,
            child_replies=children,
            unresolved_citations=unresolved,
        )


def _format_iso_date_vn(iso_date: str | None) -> str:
    raw = (iso_date or "").strip()[:10]
    if len(raw) == 10 and raw[4] == "-" and raw[7] == "-":
        return f"ngày {raw[8:10]}/{raw[5:7]}/{raw[0:4]}"
    return ""


def _clean_summary_for_citation(summary: str | None) -> str:
    s = normalize_inline_whitespace(summary or "").strip(" .;,:")
    if not s:
        return ""
    s = re.sub(r"^(?:V/v|V[ềe]\s+vi[ệe]c)\s*[:\.\-]?\s*", "", s, flags=re.IGNORECASE).strip()
    if s and s[:1].isupper() and len(s) > 1 and s[1:2].islower():
        s = s[:1].lower() + s[1:]
    return s


def format_decree30_citation_clauses(
    current_doc: Any,
    chain: ReferenceChainSummary | None = None,
) -> str:
    """Format Decree-30 'Căn cứ ...' lines for current doc + linked parent/child references (ready to paste into Word)."""
    lines: list[str] = []
    seen: set[str] = set()

    def _add_clause(
        doc_type: str | None,
        doc_num: str | None,
        issue_date: str | None,
        issuer: str | None,
        summary: str | None,
    ) -> None:
        num = (doc_num or "").strip()
        key = _alnum_key(num) or (summary or "").strip().lower()[:60]
        if not key or key in seen:
            return
        seen.add(key)
        dtype = (doc_type or "Văn bản").strip()
        parts: list[str] = [f"- Căn cứ {dtype}"]
        if num:
            parts.append(f"số {num}")
        d_txt = _format_iso_date_vn(issue_date)
        if d_txt:
            parts.append(d_txt)
        iss = (issuer or "").strip()
        if iss:
            parts.append(f"của {iss}")
        s_clean = _clean_summary_for_citation(summary)
        if s_clean:
            parts.append(f"về việc {s_clean}")
        lines.append(" ".join(parts) + ";")

    if current_doc is not None:
        _add_clause(
            getattr(current_doc, "doc_type", None),
            getattr(current_doc, "doc_number", None),
            getattr(current_doc, "issue_date", None),
            getattr(current_doc, "issuer_name", None),
            getattr(current_doc, "summary", None),
        )

    if chain is not None:
        for entry in chain.parent_references:
            _add_clause(
                entry.linked_doc_type,
                entry.linked_doc_number or entry.cited_doc_number,
                entry.linked_issue_date,
                entry.linked_issuer,
                entry.linked_summary,
            )
        for entry in chain.child_replies:
            _add_clause(
                entry.linked_doc_type,
                entry.linked_doc_number or entry.cited_doc_number,
                entry.linked_issue_date,
                entry.linked_issuer,
                entry.linked_summary,
            )
        for entry in chain.unresolved_citations:
            if entry.cited_doc_number:
                _add_clause("Văn bản", entry.cited_doc_number, None, None, None)

    return "\n".join(lines)
