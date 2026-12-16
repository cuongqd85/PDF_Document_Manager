"""SQLite repository for documents, pages, field traces, Field Locking, and FTS5 sync."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from pdf_doc_manager.constants import META_NEEDS_REEXTRACT_KEY, TRACKED_FIELD_NAMES
from pdf_doc_manager.domain.enums import (
    AuditActionType,
    ExtractionMethod,
    FileSyncState,
    PdfType,
    ReviewStatus,
    TextQualityStatus,
    TextSource,
    WarningCode,
)
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    BoundingBox,
    ConfidenceBreakdown,
    DocumentRecord,
    FieldTrace,
    PageContent,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("db.document_repo")

# Mapping between DocumentRecord attribute names and tracked field names
_RECORD_FIELD_ATTR_MAP: dict[str, str] = {
    "doc_number": "doc_number",
    "issue_date": "issue_date",
    "doc_type": "doc_type",
    "issuer_name": "issuer_name",
    "signer_name": "signer_name",
    "signer_title": "signer_title",
    "summary": "summary",
    "recipients_to": "recipients_to",
    "document_group": "document_group",
    "keywords": "keywords",
}


def strip_vietnamese_accents(text: str) -> str:
    """Convert Vietnamese text into lowercase/accent-stripped form for FTS5 search."""
    if not text:
        return ""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class DocumentRepository:
    """Persistence operations for documents, pages, field traces, and FTS5 index."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_document(
        row: sqlite3.Row,
        traces: dict[str, FieldTrace] | None = None,
    ) -> DocumentRecord:
        keys = set(row.keys())
        return DocumentRecord(
            id=int(row["id"]),
            folder_id=int(row["folder_id"]),
            file_path=str(row["file_path"]),
            folder_path=str(row["folder_path"]),
            relative_path=str(row["relative_path"]),
            file_name=str(row["file_name"]),
            file_size=int(row["file_size"]),
            mtime_ns=int(row["mtime_ns"]),
            sha256=str(row["sha256"]),
            is_duplicate_content=bool(row["is_duplicate_content"]),
            duplicate_of_doc_id=row["duplicate_of_doc_id"],
            file_sync_state=FileSyncState(str(row["file_sync_state"])),
            page_count=int(row["page_count"]),
            pdf_type=PdfType(str(row["pdf_type"])),
            pdf_engine=row["pdf_engine"],
            pdf_metadata=json.loads(row["pdf_metadata_json"] or "{}"),
            text_quality_status=TextQualityStatus(str(row["text_quality_status"])),
            needs_ocr=bool(row["needs_ocr"]),
            char_count=int(row["char_count"]),
            word_count=int(row["word_count"]),
            abnormal_char_ratio=float(row["abnormal_char_ratio"]),
            last_error_message=row["last_error_message"],
            ocr_engine=row["ocr_engine"],
            ocr_pages_count=int(row["ocr_pages_count"]),
            processing_ms=row["processing_ms"],
            doc_number=row["doc_number"],
            doc_number_normalized=row["doc_number_normalized"],
            issue_date=row["issue_date"],
            issue_date_raw=row["issue_date_raw"],
            doc_type=row["doc_type"],
            issuer_name=row["issuer_name"],
            issuer_id=row["issuer_id"],
            signer_name=row["signer_name"],
            signer_title=row["signer_title"],
            summary=row["summary"],
            recipients_to=row["recipients_to"],
            project_id=row["project_id"],
            project_match_source=row["project_match_source"],
            document_group=row["document_group"],
            keywords=row["keywords"],
            executive_summary=row["executive_summary"] if "executive_summary" in keys else None,
            key_requests_or_decisions=row["key_requests_or_decisions"] if "key_requests_or_decisions" in keys else None,
            deadlines_or_assignees=row["deadlines_or_assignees"] if "deadlines_or_assignees" in keys else None,
            urgency_level=row["urgency_level"] if "urgency_level" in keys else None,
            direction=row["direction"] if "direction" in keys else None,
            reply_status=(str(row["reply_status"]) if ("reply_status" in keys and row["reply_status"]) else "Chờ xử lý"),
            response_deadline=row["response_deadline"] if "response_deadline" in keys else None,
            summary_generated_at=row["summary_generated_at"] if "summary_generated_at" in keys else None,
            ai_status=(str(row["ai_status"]) if ("ai_status" in keys and row["ai_status"]) else "COMPLETED"),
            overall_confidence=float(row["overall_confidence"]),
            field_confidences=json.loads(row["field_confidences_json"] or "{}"),
            locked_fields=json.loads(row["locked_fields_json"] or "[]"),
            review_status=ReviewStatus(str(row["review_status"])),
            review_reasons=json.loads(row["review_reasons_json"] or "[]"),
            reviewed_at=row["reviewed_at"],
            notes=row["notes"],
            first_seen_at=str(row["first_seen_at"]),
            last_scanned_at=str(row["last_scanned_at"]),
            content_extracted_at=row["content_extracted_at"],
            updated_at=str(row["updated_at"]),
            field_traces=traces or {},
        )

    @staticmethod
    def _row_to_trace(row: sqlite3.Row) -> FieldTrace:
        bbox_raw = row["bbox_json"]
        bbox = None
        if bbox_raw:
            data = json.loads(bbox_raw)
            bbox = BoundingBox(
                x0=float(data["x0"]),
                y0=float(data["y0"]),
                x1=float(data["x1"]),
                y1=float(data["y1"]),
                page_width=data.get("page_width"),
                page_height=data.get("page_height"),
            )
        breakdown_raw = row["confidence_breakdown_json"] if "confidence_breakdown_json" in row.keys() else None
        breakdown_dict = (
            json.loads(breakdown_raw)
            if breakdown_raw and breakdown_raw != "{}"
            else {}
        )
        breakdown = (
            ConfidenceBreakdown.from_dict(breakdown_dict)
            if breakdown_dict
            else None
        )
        prep_profile = breakdown_dict.get("preprocessing_profile")
        raw_cands = breakdown_dict.get("candidates")
        candidates = raw_cands if isinstance(raw_cands, list) else []
        normalized_val = row["normalized_value"] if "normalized_value" in row.keys() else None
        extraction_rule = row["extraction_rule"] if "extraction_rule" in row.keys() else None
        trace_review = (
            ReviewStatus(str(row["review_status"]))
            if "review_status" in row.keys() and row["review_status"]
            else ReviewStatus.NEEDS_REVIEW
        )
        return FieldTrace(
            field_name=str(row["field_name"]),
            raw_extracted_value=row["raw_extracted_value"],
            normalized_value=normalized_val,
            user_edited_value=row["user_edited_value"],
            current_value=row["current_value"],
            source_page=row["source_page"],
            bbox=bbox,
            confidence_score=float(row["confidence_score"]),
            confidence_breakdown=breakdown,
            extraction_method=ExtractionMethod(str(row["extraction_method"])),
            extraction_rule=extraction_rule,
            text_source=TextSource(str(row["text_source"])),
            review_status=trace_review,
            is_locked=bool(row["is_locked"]),
            locked_at=row["locked_at"],
            updated_at=str(row["updated_at"]),
            preprocessing_profile=str(prep_profile) if prep_profile else None,
            candidates=candidates,
        )

    def _load_traces(
        self, conn: sqlite3.Connection, document_id: int
    ) -> dict[str, FieldTrace]:
        rows = conn.execute(
            "SELECT * FROM document_field_traces WHERE document_id = ?",
            (document_id,),
        ).fetchall()
        return {str(r["field_name"]): self._row_to_trace(r) for r in rows}

    def get_by_id(self, document_id: int) -> DocumentRecord | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                return None
            traces = self._load_traces(conn, document_id)
            return self._row_to_document(row, traces=traces)

    def get_by_path(self, file_path: str) -> DocumentRecord | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM documents WHERE file_path = ?",
                (file_path,),
            ).fetchone()
            if not row:
                return None
            traces = self._load_traces(conn, int(row["id"]))
            return self._row_to_document(row, traces=traces)

    def find_by_sha256(self, sha256: str) -> list[DocumentRecord]:
        if not sha256:
            return []
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE sha256 = ? ORDER BY id ASC",
                (sha256,),
            ).fetchall()
            return [
                self._row_to_document(r, traces=self._load_traces(conn, int(r["id"])))
                for r in rows
            ]

    def find_extracted_by_sha256(
        self,
        sha256: str,
        *,
        exclude_doc_id: int | None = None,
        require_ai: bool = False,
    ) -> DocumentRecord | None:
        """Return the highest-quality already-extracted document sharing the same SHA-256."""
        if not sha256:
            return None
        params: list[object] = [sha256]
        extra = ""
        if exclude_doc_id is not None:
            extra += " AND id != ?"
            params.append(int(exclude_doc_id))
        ai_engine_predicate = (
            "(ocr_engine LIKE 'gemini:%' OR ocr_engine LIKE 'groq:%' "
            "OR ocr_engine LIKE 'mistral:%' OR ocr_engine LIKE 'openrouter:%' "
            "OR ocr_engine LIKE 'ollama:%' OR ocr_engine LIKE 'openai_compatible:%' "
            "OR ocr_engine LIKE 'proxy:%')"
        )
        if require_ai:
            extra += f" AND {ai_engine_predicate}"
        with self.db.read_connection() as conn:
            row = conn.execute(
                f"""
                SELECT * FROM documents
                WHERE sha256 = ?
                  AND content_extracted_at IS NOT NULL
                  AND review_status NOT IN ('NEEDS_REVIEW', 'ERROR')
                  {extra}
                ORDER BY
                  CASE WHEN {ai_engine_predicate} THEN 0 ELSE 1 END,
                  overall_confidence DESC,
                  id ASC
                LIMIT 1
                """,
                params,
            ).fetchone()
            if not row:
                return None
            traces = self._load_traces(conn, int(row["id"]))
            return self._row_to_document(row, traces=traces)

    def list_by_folder(self, folder_id: int) -> list[DocumentRecord]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE folder_id = ? ORDER BY file_path ASC",
                (folder_id,),
            ).fetchall()
            return [self._row_to_document(r) for r in rows]

    def list_by_paths(self, file_paths: Iterable[str]) -> list[DocumentRecord]:
        """Fetch existing documents matching any exact file_path across all watched folders."""
        unique_paths = list(dict.fromkeys(p for p in file_paths if p))
        if not unique_paths:
            return []
        results: list[DocumentRecord] = []
        chunk_size = 400
        with self.db.read_connection() as conn:
            for start in range(0, len(unique_paths), chunk_size):
                chunk = unique_paths[start : start + chunk_size]
                placeholders = ", ".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT * FROM documents WHERE file_path IN ({placeholders})",
                    chunk,
                ).fetchall()
                results.extend(self._row_to_document(r) for r in rows)
        return results

    def repair_self_duplicates(self, file_paths: Iterable[str] | None = None) -> int:
        """Self-heal rows erroneously flagged as duplicates of themselves (duplicate_of_doc_id = id).

        Clears the impossible self-duplicate marker and flags `_needs_reextract = "1"` if core
        extracted metadata was wiped so the next extraction pass can recover it cleanly.
        """
        path_list = list(dict.fromkeys(p for p in file_paths if p)) if file_paths is not None else None
        if path_list is not None and not path_list:
            return 0
        now = _utc_now_iso()
        repaired = 0
        with self.db.transaction() as conn:
            rows: list[sqlite3.Row] = []
            if path_list is None:
                rows = conn.execute(
                    """
                    SELECT id, pdf_metadata_json, review_reasons_json,
                           doc_number, summary, issuer_name
                    FROM documents
                    WHERE duplicate_of_doc_id = id
                    """
                ).fetchall()
            else:
                chunk_size = 400
                for start in range(0, len(path_list), chunk_size):
                    chunk = path_list[start : start + chunk_size]
                    placeholders = ", ".join("?" for _ in chunk)
                    rows.extend(
                        conn.execute(
                            f"""
                            SELECT id, pdf_metadata_json, review_reasons_json,
                                   doc_number, summary, issuer_name
                            FROM documents
                            WHERE duplicate_of_doc_id = id
                              AND file_path IN ({placeholders})
                            """,
                            chunk,
                        ).fetchall()
                    )

            for row in rows:
                doc_id = int(row["id"])
                reasons_raw = json.loads(row["review_reasons_json"] or "[]")
                reasons = [
                    r for r in reasons_raw if r != WarningCode.DUPLICATE_CONTENT.value
                ]
                meta = json.loads(row["pdf_metadata_json"] or "{}")
                if (
                    not row["doc_number"]
                    and not row["summary"]
                    and not row["issuer_name"]
                ):
                    meta[META_NEEDS_REEXTRACT_KEY] = "1"
                conn.execute(
                    """
                    UPDATE documents
                    SET is_duplicate_content = 0,
                        duplicate_of_doc_id = NULL,
                        review_reasons_json = ?,
                        pdf_metadata_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(reasons, ensure_ascii=False),
                        json.dumps(meta, ensure_ascii=False),
                        now,
                        doc_id,
                    ),
                )
                repaired += 1
        if repaired:
            logger.info(
                "Đã tự động khắc phục %d bản ghi tự trùng lặp (duplicate_of_doc_id = id).",
                repaired,
            )
        return repaired

    def get_pages(self, document_id: int) -> list[PageContent]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                """
                SELECT page_number, extraction_method, raw_text, normalized_text, ocr_confidence
                FROM document_pages
                WHERE document_id = ?
                ORDER BY page_number ASC
                """,
                (document_id,),
            ).fetchall()
            result: list[PageContent] = []
            for r in rows:
                method = str(r["extraction_method"])
                text_src = (
                    TextSource.PDF_TEXT
                    if method == "TEXT"
                    else TextSource.OCR
                    if method == "OCR"
                    else TextSource.UNKNOWN
                )
                result.append(
                    PageContent(
                        page_number=int(r["page_number"]),
                        raw_text=r["raw_text"] or "",
                        normalized_text=r["normalized_text"] or "",
                        text_source=text_src,
                        ocr_confidence=r["ocr_confidence"],
                    )
                )
            return result

    @staticmethod
    def _compact_doc_number_query(text: str) -> str:
        """Compact spaces around '/' and '-' so '59 / TB-UBND' matches '59/TB-UBND'."""
        compact = re.sub(r"\s*([/\-])\s*", r"\1", (text or "").strip())
        return re.sub(r"\s+", " ", compact).strip()

    @staticmethod
    def _alnum_upper(text: str) -> str:
        return re.sub(r"[^A-Z0-9]+", "", strip_vietnamese_accents(text or "").upper())

    @staticmethod
    def _escape_like(value: str) -> str:
        return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

    def _sync_fts_in_tx(self, conn: sqlite3.Connection, document_id: int) -> None:
        row = conn.execute(
            """
            SELECT d.id, d.file_name, d.doc_number, d.doc_number_normalized, d.doc_type,
                   d.issuer_name, d.signer_name, d.summary, d.recipients_to,
                   d.document_group, d.keywords, p.name AS project_name
            FROM documents d
            LEFT JOIN projects p ON p.id = d.project_id
            WHERE d.id = ?
            """,
            (document_id,),
        ).fetchone()
        if not row:
            return

        raw_dn = str(row["doc_number"] or "").strip()
        norm_dn = str(row["doc_number_normalized"] or "").strip()
        compact_dn = self._compact_doc_number_query(raw_dn)
        alnum_raw = self._alnum_upper(raw_dn)
        alnum_norm = self._alnum_upper(norm_dn)
        dn_variants: list[str] = []
        for cand in (raw_dn, compact_dn, norm_dn, alnum_raw, alnum_norm):
            if cand and cand not in dn_variants:
                dn_variants.append(cand)
        fts_doc_number = " ".join(dn_variants)

        page_rows = conn.execute(
            "SELECT raw_text FROM document_pages WHERE document_id = ? ORDER BY page_number ASC",
            (document_id,),
        ).fetchall()
        full_text = "\n".join((r["raw_text"] or "") for r in page_rows)
        full_text_no_accent = strip_vietnamese_accents(
            "\n".join(
                filter(
                    None,
                    [
                        fts_doc_number,
                        row["file_name"],
                        row["doc_type"],
                        row["issuer_name"],
                        row["signer_name"],
                        row["summary"],
                        row["recipients_to"],
                        row["project_name"],
                        row["document_group"],
                        row["keywords"],
                        full_text,
                    ],
                )
            )
        )

        conn.execute("DELETE FROM documents_fts WHERE document_id = ?", (document_id,))
        conn.execute(
            """
            INSERT INTO documents_fts (
                document_id, doc_number, doc_type, issuer_name, signer_name,
                summary, recipients_to, project_name, document_group, keywords,
                full_text, full_text_no_accent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                document_id,
                fts_doc_number,
                row["doc_type"] or "",
                row["issuer_name"] or "",
                row["signer_name"] or "",
                row["summary"] or "",
                row["recipients_to"] or "",
                row["project_name"] or "",
                row["document_group"] or "",
                row["keywords"] or "",
                full_text,
                full_text_no_accent,
            ),
        )

    def _upsert_pages_in_tx(
        self,
        conn: sqlite3.Connection,
        document_id: int,
        pages: list[PageContent],
    ) -> None:
        conn.execute("DELETE FROM document_pages WHERE document_id = ?", (document_id,))
        for page in pages:
            method = (
                "TEXT"
                if page.text_source == TextSource.PDF_TEXT
                else "OCR"
                if page.text_source == TextSource.OCR
                else "SKIPPED"
            )
            norm = page.normalized_text or strip_vietnamese_accents(page.raw_text)
            conn.execute(
                """
                INSERT INTO document_pages (
                    document_id, page_number, extraction_method,
                    raw_text, normalized_text, ocr_confidence
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    page.page_number,
                    method,
                    page.raw_text,
                    norm,
                    page.ocr_confidence,
                ),
            )

    def _upsert_traces_in_tx(
        self,
        conn: sqlite3.Connection,
        document_id: int,
        traces: dict[str, FieldTrace],
        locked_fields: set[str],
    ) -> None:
        for field_name, trace in traces.items():
            bbox_json = (
                json.dumps(trace.bbox.to_dict()) if trace.bbox is not None else None
            )
            breakdown_payload: dict[str, Any] = (
                trace.confidence_breakdown.to_dict()
                if trace.confidence_breakdown is not None
                else {}
            )
            if trace.preprocessing_profile:
                breakdown_payload["preprocessing_profile"] = trace.preprocessing_profile
            if trace.candidates:
                breakdown_payload["candidates"] = trace.candidates
            breakdown_json = json.dumps(breakdown_payload, ensure_ascii=False) if breakdown_payload else "{}"
            existing = conn.execute(
                """
                SELECT is_locked, raw_extracted_value, user_edited_value, current_value, review_status
                FROM document_field_traces
                WHERE document_id = ? AND field_name = ?
                """,
                (document_id, field_name),
            ).fetchone()

            if existing and (existing["is_locked"] or field_name in locked_fields):
                # Strictly preserve raw_extracted_value (if present), user_edited_value, current_value & lock state
                conn.execute(
                    """
                    UPDATE document_field_traces
                    SET raw_extracted_value = COALESCE(raw_extracted_value, ?),
                        normalized_value = COALESCE(normalized_value, ?),
                        source_page = COALESCE(source_page, ?),
                        bbox_json = COALESCE(bbox_json, ?),
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE document_id = ? AND field_name = ?
                    """,
                    (
                        trace.raw_extracted_value,
                        trace.normalized_value,
                        trace.source_page,
                        bbox_json,
                        document_id,
                        field_name,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO document_field_traces (
                        document_id, field_name, raw_extracted_value, normalized_value,
                        user_edited_value, current_value, source_page,
                        bbox_json, confidence_score, confidence_breakdown_json,
                        extraction_method, extraction_rule, text_source,
                        review_status, is_locked, locked_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(document_id, field_name) DO UPDATE SET
                        raw_extracted_value = excluded.raw_extracted_value,
                        normalized_value = excluded.normalized_value,
                        user_edited_value = CASE
                            WHEN document_field_traces.user_edited_value IS NOT NULL
                            THEN document_field_traces.user_edited_value
                            ELSE excluded.user_edited_value
                        END,
                        current_value = CASE
                            WHEN document_field_traces.user_edited_value IS NOT NULL
                            THEN document_field_traces.current_value
                            ELSE excluded.current_value
                        END,
                        source_page = excluded.source_page,
                        bbox_json = excluded.bbox_json,
                        confidence_score = excluded.confidence_score,
                        confidence_breakdown_json = excluded.confidence_breakdown_json,
                        extraction_method = excluded.extraction_method,
                        extraction_rule = excluded.extraction_rule,
                        text_source = excluded.text_source,
                        review_status = CASE
                            WHEN document_field_traces.user_edited_value IS NOT NULL
                            THEN document_field_traces.review_status
                            ELSE excluded.review_status
                        END,
                        is_locked = excluded.is_locked,
                        locked_at = excluded.locked_at,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    """,
                    (
                        document_id,
                        field_name,
                        trace.raw_extracted_value,
                        trace.normalized_value,
                        trace.user_edited_value,
                        trace.current_value,
                        trace.source_page,
                        bbox_json,
                        trace.confidence_score,
                        breakdown_json,
                        trace.extraction_method.value,
                        trace.extraction_rule,
                        trace.text_source.value,
                        trace.review_status.value,
                        int(trace.is_locked),
                        trace.locked_at,
                    ),
                )

    def upsert_document(
        self,
        record: DocumentRecord,
        pages: list[PageContent] | None = None,
        *,
        sync_fts: bool = True,
        audit_entry: AuditLogEntry | None = None,
    ) -> int:
        """Insert or update a document atomically while respecting locked fields and FTS5."""
        with self.db.transaction() as conn:
            return self._upsert_document_in_tx(
                conn,
                record,
                pages=pages,
                sync_fts=sync_fts,
                audit_entry=audit_entry,
            )

    def upsert_documents_batch(
        self,
        items: list[tuple[DocumentRecord, list[PageContent] | None]],
        *,
        sync_fts: bool = True,
    ) -> list[int]:
        """Insert or update multiple documents in a single atomic SQLite transaction."""
        if not items:
            return []
        doc_ids: list[int] = []
        with self.db.transaction() as conn:
            for record, pages in items:
                doc_ids.append(
                    self._upsert_document_in_tx(
                        conn,
                        record,
                        pages=pages,
                        sync_fts=sync_fts,
                    )
                )
        return doc_ids

    def _upsert_document_in_tx(
        self,
        conn: sqlite3.Connection,
        record: DocumentRecord,
        pages: list[PageContent] | None = None,
        *,
        sync_fts: bool = True,
        audit_entry: AuditLogEntry | None = None,
    ) -> int:
        """Execute document upsert inside an active writer transaction."""
        now = _utc_now_iso()
        if True:
            existing = conn.execute(
                "SELECT * FROM documents WHERE file_path = ?",
                (record.file_path,),
            ).fetchone()

            if existing is None:
                cursor = conn.execute(
                    """
                    INSERT INTO documents (
                        folder_id, file_path, folder_path, relative_path, file_name,
                        file_size, mtime_ns, sha256, is_duplicate_content,
                        duplicate_of_doc_id, file_sync_state, page_count, pdf_type,
                        pdf_engine, pdf_metadata_json, text_quality_status, needs_ocr,
                        char_count, word_count, abnormal_char_ratio, last_error_message,
                        ocr_engine, ocr_pages_count, processing_ms,
                        doc_number, doc_number_normalized, issue_date, issue_date_raw,
                        doc_type, issuer_name, issuer_id, signer_name, signer_title,
                        summary, recipients_to, project_id, project_match_source,
                        document_group, keywords, overall_confidence,
                        field_confidences_json, locked_fields_json, review_status,
                        review_reasons_json, reviewed_at, notes,
                        first_seen_at, last_scanned_at, content_extracted_at, updated_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    (
                        record.folder_id,
                        record.file_path,
                        record.folder_path,
                        record.relative_path,
                        record.file_name,
                        record.file_size,
                        record.mtime_ns,
                        record.sha256,
                        int(record.is_duplicate_content),
                        record.duplicate_of_doc_id,
                        record.file_sync_state.value,
                        record.page_count,
                        record.pdf_type.value,
                        record.pdf_engine,
                        json.dumps(record.pdf_metadata, ensure_ascii=False),
                        record.text_quality_status.value,
                        int(record.needs_ocr),
                        record.char_count,
                        record.word_count,
                        record.abnormal_char_ratio,
                        record.last_error_message,
                        record.ocr_engine,
                        record.ocr_pages_count,
                        record.processing_ms,
                        record.doc_number,
                        record.doc_number_normalized,
                        record.issue_date,
                        record.issue_date_raw,
                        record.doc_type,
                        record.issuer_name,
                        record.issuer_id,
                        record.signer_name,
                        record.signer_title,
                        record.summary,
                        record.recipients_to,
                        record.project_id,
                        record.project_match_source,
                        record.document_group,
                        record.keywords,
                        record.overall_confidence,
                        json.dumps(record.field_confidences, ensure_ascii=False),
                        json.dumps(record.locked_fields, ensure_ascii=False),
                        record.review_status.value,
                        json.dumps(record.review_reasons, ensure_ascii=False),
                        record.reviewed_at,
                        record.notes,
                        record.first_seen_at or now,
                        record.last_scanned_at or now,
                        record.content_extracted_at,
                        now,
                    ),
                )
                doc_id = int(cursor.lastrowid)
                record.id = doc_id
                locked_set = set(record.locked_fields)
                if record.ai_status and record.ai_status != "COMPLETED":
                    cols = {
                        str(r["name"])
                        for r in conn.execute("PRAGMA table_info(documents)").fetchall()
                    }
                    if "ai_status" in cols:
                        conn.execute(
                            "UPDATE documents SET ai_status = ? WHERE id = ?",
                            (str(record.ai_status), doc_id),
                        )
            else:
                doc_id = int(existing["id"])
                record.id = doc_id
                locked_set = set(json.loads(existing["locked_fields_json"] or "[]"))
                locked_set.update(record.locked_fields)

                # Preserve locked metadata column values from existing row
                preserved: dict[str, object] = {}
                for field_name, attr_name in _RECORD_FIELD_ATTR_MAP.items():
                    if field_name in locked_set:
                        preserved[attr_name] = existing[attr_name]
                    else:
                        preserved[attr_name] = getattr(record, attr_name)

                project_id = (
                    existing["project_id"]
                    if "project" in locked_set
                    else record.project_id
                )

                conn.execute(
                    """
                    UPDATE documents
                    SET folder_id = ?, folder_path = ?, relative_path = ?, file_name = ?,
                        file_size = ?, mtime_ns = ?, sha256 = ?,
                        is_duplicate_content = ?, duplicate_of_doc_id = ?,
                        file_sync_state = ?, page_count = ?, pdf_type = ?,
                        pdf_engine = ?, pdf_metadata_json = ?,
                        text_quality_status = ?, needs_ocr = ?,
                        char_count = ?, word_count = ?, abnormal_char_ratio = ?,
                        last_error_message = ?, ocr_engine = ?, ocr_pages_count = ?,
                        processing_ms = ?,
                        doc_number = ?, doc_number_normalized = ?,
                        issue_date = ?, issue_date_raw = ?, doc_type = ?,
                        issuer_name = ?, issuer_id = ?, signer_name = ?, signer_title = ?,
                        summary = ?, recipients_to = ?, project_id = ?,
                        project_match_source = ?, document_group = ?, keywords = ?,
                        overall_confidence = ?, field_confidences_json = ?,
                        locked_fields_json = ?, review_status = ?,
                        review_reasons_json = ?, notes = ?,
                        last_scanned_at = ?, content_extracted_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        record.folder_id,
                        record.folder_path,
                        record.relative_path,
                        record.file_name,
                        record.file_size,
                        record.mtime_ns,
                        record.sha256,
                        int(record.is_duplicate_content),
                        record.duplicate_of_doc_id,
                        record.file_sync_state.value,
                        record.page_count,
                        record.pdf_type.value,
                        record.pdf_engine,
                        json.dumps(record.pdf_metadata, ensure_ascii=False),
                        record.text_quality_status.value,
                        int(record.needs_ocr),
                        record.char_count,
                        record.word_count,
                        record.abnormal_char_ratio,
                        record.last_error_message,
                        record.ocr_engine,
                        record.ocr_pages_count,
                        record.processing_ms,
                        preserved["doc_number"],
                        record.doc_number_normalized
                        if "doc_number" not in locked_set
                        else existing["doc_number_normalized"],
                        preserved["issue_date"],
                        record.issue_date_raw
                        if "issue_date" not in locked_set
                        else existing["issue_date_raw"],
                        preserved["doc_type"],
                        preserved["issuer_name"],
                        record.issuer_id
                        if "issuer_name" not in locked_set
                        else existing["issuer_id"],
                        preserved["signer_name"],
                        preserved["signer_title"],
                        preserved["summary"],
                        preserved["recipients_to"],
                        project_id,
                        record.project_match_source
                        if "project" not in locked_set
                        else existing["project_match_source"],
                        preserved["document_group"],
                        preserved["keywords"],
                        record.overall_confidence,
                        json.dumps(record.field_confidences, ensure_ascii=False),
                        json.dumps(sorted(locked_set), ensure_ascii=False),
                        existing["review_status"]
                        if existing["review_status"] == ReviewStatus.HUMAN_VERIFIED.value
                        else record.review_status.value,
                        json.dumps(record.review_reasons, ensure_ascii=False),
                        record.notes if record.notes is not None else existing["notes"],
                        record.last_scanned_at or now,
                        record.content_extracted_at or existing["content_extracted_at"],
                        now,
                        doc_id,
                    ),
                )
                if "ai_status" in set(existing.keys()) and record.ai_status:
                    conn.execute(
                        "UPDATE documents SET ai_status = ? WHERE id = ?",
                        (str(record.ai_status), doc_id),
                    )

            if pages is not None:
                self._upsert_pages_in_tx(conn, doc_id, pages)
            if record.field_traces:
                self._upsert_traces_in_tx(conn, doc_id, record.field_traces, locked_set)
            if sync_fts:
                self._sync_fts_in_tx(conn, doc_id)
            if audit_entry is not None:
                conn.execute(
                    """
                    INSERT INTO document_audit_logs (
                        document_id, field_name, action_type, old_value, new_value,
                        changed_by, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        audit_entry.document_id or doc_id,
                        audit_entry.field_name,
                        audit_entry.action_type.value,
                        audit_entry.old_value,
                        audit_entry.new_value,
                        audit_entry.changed_by,
                        audit_entry.reason,
                        audit_entry.created_at,
                    ),
                )
            return doc_id

    def touch_scanned(self, document_id: int, sync_state: FileSyncState = FileSyncState.READY) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET file_sync_state = ?, last_scanned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (sync_state.value, now, now, document_id),
            )

    def touch_scanned_many(
        self,
        document_ids: list[int],
        sync_state: FileSyncState = FileSyncState.READY,
    ) -> None:
        """Update last_scanned_at and sync state for multiple documents in one transaction."""
        if not document_ids:
            return
        now = _utc_now_iso()
        params = [(sync_state.value, now, now, int(doc_id)) for doc_id in document_ids]
        with self.db.transaction() as conn:
            conn.executemany(
                """
                UPDATE documents
                SET file_sync_state = ?, last_scanned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                params,
            )

    def reassign_folder_many(
        self,
        items: list[tuple[int, int, str, str, FileSyncState]],
    ) -> None:
        """Re-assign folder ownership and sync state without touching extracted metadata/OCR/pages."""
        if not items:
            return
        now = _utc_now_iso()
        params = [
            (
                int(folder_id),
                folder_path,
                relative_path,
                sync_state.value,
                now,
                now,
                int(doc_id),
            )
            for doc_id, folder_id, folder_path, relative_path, sync_state in items
        ]
        with self.db.transaction() as conn:
            conn.executemany(
                """
                UPDATE documents
                SET folder_id = ?, folder_path = ?, relative_path = ?,
                    file_sync_state = ?, last_scanned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                params,
            )

    def update_fingerprint_and_folder(
        self,
        document_id: int,
        *,
        folder_id: int,
        folder_path: str,
        relative_path: str,
        file_size: int,
        mtime_ns: int,
        sync_state: FileSyncState = FileSyncState.READY,
    ) -> None:
        """Update file size/mtime and folder ownership when SHA-256 is unchanged, preserving all metadata."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET folder_id = ?, folder_path = ?, relative_path = ?,
                    file_size = ?, mtime_ns = ?, file_sync_state = ?,
                    last_scanned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    int(folder_id),
                    folder_path,
                    relative_path,
                    int(file_size),
                    int(mtime_ns),
                    sync_state.value,
                    now,
                    now,
                    int(document_id),
                ),
            )

    def sync_fts_document(self, document_id: int) -> None:
        """Rebuild the FTS5 entry for a single document atomically."""
        with self.db.transaction() as conn:
            self._sync_fts_in_tx(conn, document_id)

    def sync_fts_missing_for_folder(self, folder_id: int) -> int:
        """Ensure every document in folder_id has an FTS5 row (idempotent safety net)."""
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT d.id
                FROM documents d
                LEFT JOIN documents_fts f ON f.document_id = d.id
                WHERE d.folder_id = ? AND f.document_id IS NULL
                """,
                (folder_id,),
            ).fetchall()
            for r in rows:
                self._sync_fts_in_tx(conn, int(r["id"]))
            return len(rows)

    def delete_documents(self, document_ids: list[int]) -> int:
        """Atomically delete documents and all related DB/FTS5 records without touching disk files."""
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        if not unique_ids:
            return 0
        deleted_total = 0
        with self.db.transaction() as conn:
            for start in range(0, len(unique_ids), 400):
                chunk = unique_ids[start : start + 400]
                placeholders = ", ".join("?" for _ in chunk)
                conn.execute(
                    f"UPDATE documents SET duplicate_of_doc_id = NULL WHERE duplicate_of_doc_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM documents_fts WHERE document_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM ocr_page_results WHERE document_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM ocr_runs WHERE document_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM document_field_traces WHERE document_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM document_audit_logs WHERE document_id IN ({placeholders})",
                    chunk,
                )
                conn.execute(
                    f"DELETE FROM document_pages WHERE document_id IN ({placeholders})",
                    chunk,
                )
                try:
                    conn.execute(
                        f"DELETE FROM document_references WHERE source_doc_id IN ({placeholders})",
                        chunk,
                    )
                    conn.execute(
                        f"UPDATE document_references SET target_doc_id = NULL WHERE target_doc_id IN ({placeholders})",
                        chunk,
                    )
                except sqlite3.OperationalError:
                    pass
                cur = conn.execute(
                    f"DELETE FROM documents WHERE id IN ({placeholders})",
                    chunk,
                )
                deleted_total += int(cur.rowcount or 0)
        return deleted_total

    def delete_document(self, document_id: int) -> bool:
        """Delete a single document from the SQLite database & FTS5 (never deletes source PDF)."""
        return self.delete_documents([document_id]) > 0

    def update_sync_state(
        self,
        document_id: int,
        sync_state: FileSyncState,
        note: str | None = None,
    ) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET file_sync_state = ?,
                    last_error_message = COALESCE(?, last_error_message),
                    last_scanned_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (sync_state.value, note, now, now, document_id),
            )

    def mark_moved(
        self,
        document_id: int,
        *,
        new_folder_id: int,
        new_file_path: str,
        new_folder_path: str,
        new_relative_path: str,
        new_file_name: str,
        file_size: int,
        mtime_ns: int,
    ) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET folder_id = ?, file_path = ?, folder_path = ?,
                    relative_path = ?, file_name = ?, file_size = ?,
                    mtime_ns = ?, file_sync_state = ?, last_scanned_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_folder_id,
                    new_file_path,
                    new_folder_path,
                    new_relative_path,
                    new_file_name,
                    file_size,
                    mtime_ns,
                    FileSyncState.READY.value,
                    now,
                    now,
                    document_id,
                ),
            )

    def mark_missing_not_in_paths(
        self, folder_id: int, active_paths: set[str], *, scan_root: str | None = None
    ) -> int:
        """Mark documents under folder_id not seen in active_paths as MISSING (non-destructive).

        When `scan_root` is given, documents whose file now lives OUTSIDE that root and still
        exists on disk (e.g. moved into a Ban QLDA archive folder) are NOT marked MISSING.
        """
        import os

        root_norm = (
            os.path.normcase(os.path.abspath(scan_root)).rstrip("\\/") + os.sep
            if scan_root
            else None
        )
        now = _utc_now_iso()
        missing_count = 0
        with self.db.transaction() as conn:
            rows = conn.execute(
                """
                SELECT id, file_path, file_sync_state
                FROM documents
                WHERE folder_id = ? AND file_sync_state != ?
                """,
                (folder_id, FileSyncState.MISSING.value),
            ).fetchall()
            for row in rows:
                fpath = str(row["file_path"])
                if fpath in active_paths:
                    continue
                if root_norm is not None:
                    fnorm = os.path.normcase(os.path.abspath(fpath))
                    if not fnorm.startswith(root_norm) and os.path.isfile(fpath):
                        continue
                conn.execute(
                    """
                    UPDATE documents
                    SET file_sync_state = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (FileSyncState.MISSING.value, now, int(row["id"])),
                )
                missing_count += 1
        return missing_count

    def lock_field(self, document_id: int, field_name: str) -> None:
        if field_name not in TRACKED_FIELD_NAMES:
            raise ValueError(f"Trường không hợp lệ để khóa: {field_name}")
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT locked_fields_json FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Không tìm thấy document #{document_id}")
            locked = set(json.loads(row["locked_fields_json"] or "[]"))
            locked.add(field_name)
            conn.execute(
                "UPDATE documents SET locked_fields_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(sorted(locked), ensure_ascii=False), now, document_id),
            )
            conn.execute(
                """
                UPDATE document_field_traces
                SET is_locked = 1, locked_at = ?, updated_at = ?
                WHERE document_id = ? AND field_name = ?
                """,
                (now, now, document_id, field_name),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, changed_by, reason
                ) VALUES (?, ?, ?, 'USER', 'Khóa trường dữ liệu')
                """,
                (document_id, field_name, AuditActionType.LOCK.value),
            )

    def unlock_field(self, document_id: int, field_name: str) -> None:
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT locked_fields_json FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Không tìm thấy document #{document_id}")
            locked = set(json.loads(row["locked_fields_json"] or "[]"))
            locked.discard(field_name)
            conn.execute(
                "UPDATE documents SET locked_fields_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(sorted(locked), ensure_ascii=False), now, document_id),
            )
            conn.execute(
                """
                UPDATE document_field_traces
                SET is_locked = 0, locked_at = NULL, updated_at = ?
                WHERE document_id = ? AND field_name = ?
                """,
                (now, document_id, field_name),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, changed_by, reason
                ) VALUES (?, ?, ?, 'USER', 'Mở khóa trường dữ liệu')
                """,
                (document_id, field_name, AuditActionType.UNLOCK.value),
            )

    def edit_field(
        self,
        document_id: int,
        field_name: str,
        new_value: str | None,
        *,
        lock: bool = True,
        changed_by: str = "USER",
        reason: str | None = None,
    ) -> None:
        """Update a field manually, record trace & audit log, and optionally lock it."""
        if field_name not in _RECORD_FIELD_ATTR_MAP:
            raise ValueError(f"Trường '{field_name}' chưa được hỗ trợ chỉnh sửa trực tiếp.")
        col_name = _RECORD_FIELD_ATTR_MAP[field_name]
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                f"SELECT {col_name} AS old_val, locked_fields_json FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Không tìm thấy document #{document_id}")
            old_val = row["old_val"]
            locked = set(json.loads(row["locked_fields_json"] or "[]"))
            if lock:
                locked.add(field_name)

            conn.execute(
                f"""
                UPDATE documents
                SET {col_name} = ?, locked_fields_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_value,
                    json.dumps(sorted(locked), ensure_ascii=False),
                    now,
                    document_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO document_field_traces (
                    document_id, field_name, raw_extracted_value, user_edited_value,
                    current_value, extraction_method, text_source, is_locked, locked_at
                ) VALUES (?, ?, ?, ?, ?, 'MANUAL', 'MANUAL', ?, ?)
                ON CONFLICT(document_id, field_name) DO UPDATE SET
                    user_edited_value = excluded.user_edited_value,
                    current_value = excluded.current_value,
                    is_locked = CASE WHEN excluded.is_locked = 1 THEN 1 ELSE document_field_traces.is_locked END,
                    locked_at = CASE WHEN excluded.is_locked = 1 THEN excluded.locked_at ELSE document_field_traces.locked_at END,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    document_id,
                    field_name,
                    old_val,
                    new_value,
                    new_value,
                    int(lock),
                    now if lock else None,
                ),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, old_value, new_value, changed_by, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    field_name,
                    AuditActionType.EDIT.value,
                    old_val,
                    new_value,
                    changed_by,
                    reason,
                ),
            )
            self._sync_fts_in_tx(conn, document_id)

    def restore_field_original(
        self,
        document_id: int,
        field_name: str,
        unlock: bool = False,
    ) -> None:
        if field_name not in _RECORD_FIELD_ATTR_MAP:
            raise ValueError(f"Trường '{field_name}' không hỗ trợ khôi phục.")
        col_name = _RECORD_FIELD_ATTR_MAP[field_name]
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            trace = conn.execute(
                """
                SELECT raw_extracted_value, current_value
                FROM document_field_traces
                WHERE document_id = ? AND field_name = ?
                """,
                (document_id, field_name),
            ).fetchone()
            if not trace:
                raise KeyError(
                    f"Không có dữ liệu gốc cho trường '{field_name}' của document #{document_id}"
                )
            raw_val = trace["raw_extracted_value"]
            old_val = trace["current_value"]

            doc_row = conn.execute(
                "SELECT locked_fields_json FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            locked = set(json.loads(doc_row["locked_fields_json"] or "[]")) if doc_row else set()
            if unlock:
                locked.discard(field_name)

            conn.execute(
                f"""
                UPDATE documents
                SET {col_name} = ?, locked_fields_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    raw_val,
                    json.dumps(sorted(locked), ensure_ascii=False),
                    now,
                    document_id,
                ),
            )
            conn.execute(
                """
                UPDATE document_field_traces
                SET user_edited_value = NULL,
                    current_value = raw_extracted_value,
                    is_locked = CASE WHEN ? = 1 THEN 0 ELSE is_locked END,
                    locked_at = CASE WHEN ? = 1 THEN NULL ELSE locked_at END,
                    updated_at = ?
                WHERE document_id = ? AND field_name = ?
                """,
                (int(unlock), int(unlock), now, document_id, field_name),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, old_value, new_value, changed_by, reason
                ) VALUES (?, ?, ?, ?, ?, 'USER', 'Khôi phục giá trị nhận dạng ban đầu')
                """,
                (
                    document_id,
                    field_name,
                    AuditActionType.RESTORE_ORIGINAL.value,
                    old_val,
                    raw_val,
                ),
            )
            self._sync_fts_in_tx(conn, document_id)

    def apply_ocr_page_updates(
        self,
        document_id: int,
        *,
        ocr_engine: str,
        ocr_pages: list[PageContent],
        needs_ocr: bool,
        sync_fts: bool = True,
    ) -> None:
        """Selectively update OCR'd pages, document OCR counters, and optionally FTS5 index."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            for page in ocr_pages:
                norm = page.normalized_text or strip_vietnamese_accents(page.raw_text)
                conn.execute(
                    """
                    INSERT INTO document_pages (
                        document_id, page_number, extraction_method,
                        raw_text, normalized_text, ocr_confidence
                    ) VALUES (?, ?, 'OCR', ?, ?, ?)
                    ON CONFLICT(document_id, page_number) DO UPDATE SET
                        extraction_method = 'OCR',
                        raw_text = excluded.raw_text,
                        normalized_text = excluded.normalized_text,
                        ocr_confidence = excluded.ocr_confidence
                    """,
                    (
                        document_id,
                        page.page_number,
                        page.raw_text,
                        norm,
                        page.ocr_confidence,
                    ),
                )

            ocr_count_row = conn.execute(
                """
                SELECT count(*) AS cnt FROM document_pages
                WHERE document_id = ? AND extraction_method = 'OCR'
                """,
                (document_id,),
            ).fetchone()
            ocr_pages_count = int(ocr_count_row["cnt"]) if ocr_count_row else len(ocr_pages)

            conn.execute(
                """
                UPDATE documents
                SET ocr_engine = ?, ocr_pages_count = ?, needs_ocr = ?, updated_at = ?
                WHERE id = ?
                """,
                (ocr_engine, ocr_pages_count, int(needs_ocr), now, document_id),
            )
            if sync_fts:
                self._sync_fts_in_tx(conn, document_id)

    def search_fts(self, query: str, limit: int = 50) -> list[int]:
        """Search documents via FTS5 (accented, unaccented, and compacted separators) and return IDs."""
        cleaned = (query or "").strip()
        if not cleaned:
            return []
        no_accent = strip_vietnamese_accents(cleaned)
        compact = self._compact_doc_number_query(cleaned)
        compact_no_acc = strip_vietnamese_accents(compact)
        alnum_q = self._alnum_upper(cleaned)
        exprs: list[str] = []
        for cand in (cleaned, no_accent, compact, compact_no_acc, alnum_q):
            ex = self._build_fts_expr(cand, field_scope="ALL")
            if ex and ex not in exprs:
                exprs.append(ex)
        if not exprs:
            return []
        match_expr = " OR ".join(f"({ex})" for ex in exprs) if len(exprs) > 1 else exprs[0]
        with self.db.read_connection() as conn:
            try:
                rows = conn.execute(
                    """
                    SELECT document_id
                    FROM documents_fts
                    WHERE documents_fts MATCH ?
                    ORDER BY bm25(documents_fts)
                    LIMIT ?
                    """,
                    (match_expr, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                fallback = '"' + no_accent.replace('"', '""') + '"'
                rows = conn.execute(
                    """
                    SELECT document_id
                    FROM documents_fts
                    WHERE documents_fts MATCH ?
                    ORDER BY bm25(documents_fts)
                    LIMIT ?
                    """,
                    (fallback, limit),
                ).fetchall()
            # Deduplicate preserving order
            seen: set[int] = set()
            result: list[int] = []
            for r in rows:
                doc_id = int(r["document_id"])
                if doc_id not in seen:
                    seen.add(doc_id)
                    result.append(doc_id)
            return result

    # ------------------------------------------------------------------
    # Phase 4 query, FTS5 search, review, project edit & statistics APIs
    # ------------------------------------------------------------------

    _SORT_COLUMNS: dict[str, str] = {
        "id": "d.id",
        "doc_number": "COALESCE(d.doc_number, '')",
        "issue_date": "COALESCE(d.issue_date, '')",
        "doc_type": "COALESCE(d.doc_type, '')",
        "issuer_name": "COALESCE(d.issuer_name, '')",
        "signer_name": "COALESCE(d.signer_name, '')",
        "summary": "COALESCE(d.summary, '')",
        "recipients_to": "COALESCE(d.recipients_to, '')",
        "project_id": "COALESCE(p.name, '')",
        "document_group": "COALESCE(d.document_group, '')",
        "review_status": "d.review_status",
        "file_name": "d.file_name",
        "file_path": "d.file_path",
        "overall_confidence": "d.overall_confidence",
        "urgency_level": "COALESCE(d.urgency_level, '')",
        "direction": "COALESCE(d.direction, '')",
        "reply_status": "COALESCE(d.reply_status, '')",
        "first_seen_at": "COALESCE(d.first_seen_at, '')",
        "mtime_ns": "d.mtime_ns",
        "updated_at": "d.updated_at",
    }

    _ACTIVE_RENAMED_EXISTS_SQL = (
        "EXISTS ("
        "SELECT 1 FROM document_audit_logs l "
        "WHERE l.document_id = d.id "
        "AND l.id = (SELECT MAX(l2.id) FROM document_audit_logs l2 "
        "WHERE l2.document_id = d.id AND l2.field_name = 'file_name') "
        "AND LOWER(COALESCE(l.new_value, '')) = LOWER(COALESCE(d.file_name, '')) "
        "AND COALESCE(l.reason, '') NOT LIKE 'Hoàn tác đổi tên%'"
        ")"
    )

    def list_renamed_document_ids(
        self, doc_ids: list[int] | None = None
    ) -> set[int]:
        """Return document IDs whose current `file_name` matches their latest non-undo rename log."""
        if doc_ids is not None and not doc_ids:
            return set()
        params: list[Any] = []
        id_clause = ""
        if doc_ids is not None:
            clean_ids = [int(i) for i in dict.fromkeys(doc_ids) if i is not None]
            if not clean_ids:
                return set()
            placeholders = ", ".join("?" for _ in clean_ids)
            id_clause = f"AND d.id IN ({placeholders})"
            params.extend(clean_ids)
        sql = f"""
            SELECT l.document_id
            FROM document_audit_logs l
            JOIN (
                SELECT document_id, MAX(id) AS max_id
                FROM document_audit_logs
                WHERE field_name = 'file_name'
                GROUP BY document_id
            ) latest ON latest.document_id = l.document_id AND latest.max_id = l.id
            JOIN documents d ON d.id = l.document_id
            WHERE LOWER(COALESCE(l.new_value, '')) = LOWER(COALESCE(d.file_name, ''))
              AND COALESCE(l.reason, '') NOT LIKE 'Hoàn tác đổi tên%'
              {id_clause}
        """
        with self.db.read_connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return {int(r["document_id"]) for r in rows}

    def query_documents(
        self,
        filters: dict[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int = 100,
        sort_by: str = "issue_date",
        sort_desc: bool = True,
    ) -> tuple[list[DocumentRecord], int]:
        """Filter, sort, and paginate catalog documents cleanly using SQLite indexes."""
        f = filters or {}
        clauses: list[str] = []
        params: list[Any] = []

        if f.get("project_id") is not None:
            proj_id = int(f["project_id"])
            if proj_id < 0:
                clauses.append("d.project_id IS NULL")
            else:
                clauses.append("d.project_id = ?")
                params.append(proj_id)

        for col in (
            "doc_type",
            "issuer_name",
            "signer_name",
            "document_group",
            "pdf_type",
            "file_sync_state",
            "urgency_level",
            "direction",
            "reply_status",
        ):
            val = f.get(col)
            if val:
                clauses.append(f"d.{col} = ?")
                params.append(str(val))

        raw_folder_ids = f.get("folder_ids")
        if isinstance(raw_folder_ids, (list, tuple, set)) and raw_folder_ids:
            clean_fids = [int(fid) for fid in raw_folder_ids if fid is not None]
            if clean_fids:
                placeholders = ", ".join("?" for _ in clean_fids)
                clauses.append(f"d.folder_id IN ({placeholders})")
                params.extend(clean_fids)
        elif f.get("folder_id") is not None:
            clauses.append("d.folder_id = ?")
            params.append(int(f["folder_id"]))

        if f.get("review_statuses"):
            statuses = [str(s) for s in f["review_statuses"] if s]
            if statuses:
                placeholders = ", ".join("?" for _ in statuses)
                clauses.append(f"d.review_status IN ({placeholders})")
                params.extend(statuses)
        elif f.get("review_status"):
            clauses.append("d.review_status = ?")
            params.append(str(f["review_status"]))

        if f.get("date_from"):
            clauses.append("d.issue_date >= ?")
            params.append(str(f["date_from"]))
        if f.get("date_to"):
            clauses.append("d.issue_date <= ?")
            params.append(str(f["date_to"]))

        ocr_state = f.get("ocr_state")
        if ocr_state == "OCR_DONE":
            clauses.append("d.ocr_pages_count > 0")
        elif ocr_state == "NEEDS_OCR":
            clauses.append("d.needs_ocr = 1")
        elif ocr_state == "NO_OCR":
            clauses.append("d.needs_ocr = 0 AND d.ocr_pages_count = 0")
        elif ocr_state in ("PENDING_AI", "OCR_FALLBACK", "FAILED_AI"):
            clauses.append("d.ai_status = ?")
            params.append(str(ocr_state))

        if f.get("ai_status"):
            clauses.append("d.ai_status = ?")
            params.append(str(f["ai_status"]))

        if f.get("has_warnings_only"):
            clauses.append("d.review_reasons_json != '[]'")
        if f.get("warning_code"):
            clauses.append("d.review_reasons_json LIKE ?")
            params.append(f'%"{f["warning_code"]}"%')
        if f.get("hide_duplicates"):
            clauses.append("d.is_duplicate_content = 0")

        rename_status = str(f.get("rename_status") or "").strip().upper()
        if rename_status == "RENAMED":
            clauses.append(
                f"(is_std_filename(d.file_name) = 1 OR {self._ACTIVE_RENAMED_EXISTS_SQL})"
            )
        elif rename_status == "UNRENAMED":
            clauses.append(
                f"(is_std_filename(d.file_name) = 0 AND NOT {self._ACTIVE_RENAMED_EXISTS_SQL})"
            )
        elif rename_status == "UNEXTRACTED":
            clauses.append(
                "("
                "d.content_extracted_at IS NULL "
                "OR d.ai_status IN ('PENDING_AI', 'FAILED_AI') "
                "OR ("
                "d.review_status NOT IN ('HUMAN_VERIFIED', 'SKIPPED_NON_TEXT') "
                "AND COALESCE(d.pdf_metadata_json, '') NOT LIKE '%\"_extracted_sha256\"%' "
                "AND COALESCE(d.pdf_metadata_json, '') NOT LIKE '%\"_extraction_pipeline_version\"%' "
                "AND TRIM(COALESCE(d.doc_number, '')) = '' "
                "AND TRIM(COALESCE(d.issue_date, '')) = '' "
                "AND TRIM(COALESCE(d.doc_type, '')) = '' "
                "AND TRIM(COALESCE(d.summary, '')) = '' "
                "AND TRIM(COALESCE(d.issuer_name, '')) = ''"
                ")"
                ")"
            )

        quick = str(f.get("quick_search") or "").strip()
        quick_scope = str(f.get("quick_search_scope") or "ALL").strip().upper()
        if quick_scope not in ("ALL", "DOC_NUMBER", "CONTENT"):
            quick_scope = "ALL"
        fts_param_idx: int | None = None
        if quick:
            fts_field_scope = (
                "doc_number"
                if quick_scope == "DOC_NUMBER"
                else ("CONTENT" if quick_scope == "CONTENT" else "ALL")
            )
            fts_quick_expr = self._build_quick_search_fts_expr(quick, field_scope=fts_field_scope)
            raw_like = f"%{self._escape_like(quick)}%"
            alnum_q = self._alnum_upper(quick)
            if quick_scope == "DOC_NUMBER":
                if alnum_q:
                    alnum_like = f"%{self._escape_like(alnum_q)}%"
                    clauses.append(
                        "("
                        "UPPER(REPLACE(REPLACE(REPLACE(COALESCE(d.doc_number_normalized, COALESCE(d.doc_number, '')), '/', ''), '-', ''), ' ', '')) LIKE ? ESCAPE '\\' OR "
                        "COALESCE(d.doc_number, '') LIKE ? ESCAPE '\\' OR "
                        "d.file_name LIKE ? ESCAPE '\\'"
                        ")"
                    )
                    params.extend([alnum_like, raw_like, raw_like])
                else:
                    clauses.append(
                        "(COALESCE(d.doc_number, '') LIKE ? ESCAPE '\\' OR d.file_name LIKE ? ESCAPE '\\')"
                    )
                    params.extend([raw_like, raw_like])
            elif quick_scope == "CONTENT":
                if fts_quick_expr:
                    fts_param_idx = len(params)
                    clauses.append(
                        "("
                        "d.id IN (SELECT document_id FROM documents_fts WHERE documents_fts MATCH ?) OR "
                        "COALESCE(d.summary, '') LIKE ? ESCAPE '\\' OR "
                        "COALESCE(d.executive_summary, '') LIKE ? ESCAPE '\\'"
                        ")"
                    )
                    params.extend([fts_quick_expr, raw_like, raw_like])
                else:
                    clauses.append(
                        "(COALESCE(d.summary, '') LIKE ? ESCAPE '\\' OR COALESCE(d.executive_summary, '') LIKE ? ESCAPE '\\')"
                    )
                    params.extend([raw_like, raw_like])
            elif fts_quick_expr:
                fts_param_idx = len(params)
                if alnum_q:
                    alnum_like = f"%{self._escape_like(alnum_q)}%"
                    clauses.append(
                        "("
                        "d.id IN (SELECT document_id FROM documents_fts WHERE documents_fts MATCH ?) OR "
                        "UPPER(REPLACE(REPLACE(REPLACE(COALESCE(d.doc_number_normalized, COALESCE(d.doc_number, '')), '/', ''), '-', ''), ' ', '')) LIKE ? ESCAPE '\\' OR "
                        "d.file_name LIKE ? ESCAPE '\\'"
                        ")"
                    )
                    params.extend([fts_quick_expr, alnum_like, raw_like])
                else:
                    clauses.append(
                        "("
                        "d.id IN (SELECT document_id FROM documents_fts WHERE documents_fts MATCH ?) OR "
                        "COALESCE(d.doc_number, '') LIKE ? ESCAPE '\\' OR "
                        "d.file_name LIKE ? ESCAPE '\\'"
                        ")"
                    )
                    params.extend([fts_quick_expr, raw_like, raw_like])
            else:
                clauses.append(
                    "(COALESCE(d.doc_number, '') LIKE ? ESCAPE '\\' OR d.file_name LIKE ? ESCAPE '\\')"
                )
                params.extend([raw_like, raw_like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sort_expr = self._SORT_COLUMNS.get(sort_by, "COALESCE(d.issue_date, '')")
        direction = "DESC" if sort_desc else "ASC"
        safe_page = max(1, int(page))
        safe_size = max(1, min(1000, int(page_size)))
        offset = (safe_page - 1) * safe_size

        base_from = "FROM documents d LEFT JOIN projects p ON p.id = d.project_id"
        with self.db.read_connection() as conn:
            if rename_status in ("RENAMED", "UNRENAMED"):
                from pdf_doc_manager.application.file_renamer import is_standardized_filename

                conn.create_function(
                    "is_std_filename",
                    1,
                    lambda name: 1 if (name and is_standardized_filename(str(name))) else 0,
                    deterministic=True,
                )
            try:
                total = int(
                    conn.execute(
                        f"SELECT COUNT(*) AS cnt {base_from} {where_sql}",
                        params,
                    ).fetchone()["cnt"]
                )
                rows = conn.execute(
                    f"""
                    SELECT d.*
                    {base_from}
                    {where_sql}
                    ORDER BY {sort_expr} {direction}, d.id DESC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, safe_size, offset],
                ).fetchall()
            except sqlite3.OperationalError:
                if fts_param_idx is not None:
                    fallback_params = list(params)
                    fallback_params[fts_param_idx] = (
                        '"' + strip_vietnamese_accents(quick).replace('"', '""') + '"'
                    )
                    total = int(
                        conn.execute(
                            f"SELECT COUNT(*) AS cnt {base_from} {where_sql}",
                            fallback_params,
                        ).fetchone()["cnt"]
                    )
                    rows = conn.execute(
                        f"""
                        SELECT d.*
                        {base_from}
                        {where_sql}
                        ORDER BY {sort_expr} {direction}, d.id DESC
                        LIMIT ? OFFSET ?
                        """,
                        [*fallback_params, safe_size, offset],
                    ).fetchall()
                else:
                    raise
            return [self._row_to_document(r) for r in rows], total

    def list_distinct_filter_values(self) -> dict[str, list[str]]:
        """Return distinct non-empty metadata values for UI filter dropdowns."""
        result: dict[str, list[str]] = {}
        with self.db.read_connection() as conn:
            for col in ("doc_type", "issuer_name", "signer_name", "document_group"):
                rows = conn.execute(
                    f"SELECT DISTINCT {col} AS val FROM documents WHERE {col} IS NOT NULL AND TRIM({col}) != '' ORDER BY {col} ASC"
                ).fetchall()
                result[col] = [str(r["val"]) for r in rows]
        return result

    _FTS_SPLIT_RE = re.compile(r"[/\\\-:,;*()\[\]{}?!\"'`~@#$%^&+=|<>._\s]+")

    @classmethod
    def _build_fts_expr(cls, text: str, field_scope: str = "ALL") -> str:
        tokens = [
            tok.strip()
            for tok in cls._FTS_SPLIT_RE.split(text or "")
            if tok and tok.strip()
        ]
        if not tokens:
            return ""
        # Prefix match per token supports partial Vietnamese keyword search
        expr = " AND ".join(f'"{tok}"*' for tok in tokens)
        allowed_scopes = {
            "doc_number",
            "doc_type",
            "issuer_name",
            "signer_name",
            "summary",
            "recipients_to",
            "project_name",
            "document_group",
        }
        if field_scope == "CONTENT":
            return f"{{summary keywords full_text full_text_no_accent}} : ({expr})"
        if field_scope in allowed_scopes:
            return f"{field_scope} : ({expr})"
        return expr

    @classmethod
    def _build_quick_search_fts_expr(cls, quick: str, *, field_scope: str = "ALL") -> str:
        cleaned = (quick or "").strip()
        if not cleaned:
            return ""
        no_accent = strip_vietnamese_accents(cleaned)
        compact = cls._compact_doc_number_query(cleaned)
        compact_no_acc = strip_vietnamese_accents(compact)
        alnum_q = cls._alnum_upper(cleaned)
        exprs: list[str] = []
        for cand in (cleaned, no_accent, compact, compact_no_acc, alnum_q):
            ex = cls._build_fts_expr(cand, field_scope=field_scope)
            if ex and ex not in exprs:
                exprs.append(ex)
        if not exprs:
            return ""
        return " OR ".join(f"({ex})" for ex in exprs) if len(exprs) > 1 else exprs[0]

    def search_fts_with_snippets(
        self,
        query: str,
        *,
        field_scope: str = "ALL",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Full-text FTS5 search (accented & accent-stripped) returning ranked hits with snippets."""
        cleaned = (query or "").strip()
        if not cleaned:
            return []

        no_accent = strip_vietnamese_accents(cleaned)
        compact = self._compact_doc_number_query(cleaned)
        compact_no_acc = strip_vietnamese_accents(compact)
        alnum_q = self._alnum_upper(cleaned)
        exprs: list[str] = []
        for cand in (cleaned, no_accent, compact, compact_no_acc, alnum_q):
            ex = self._build_fts_expr(cand, field_scope=field_scope)
            if ex and ex not in exprs:
                exprs.append(ex)
        if not exprs:
            return []

        combined_expr = " OR ".join(f"({ex})" for ex in exprs) if len(exprs) > 1 else exprs[0]

        safe_limit = max(1, min(500, int(limit)))
        sql = """
            SELECT d.*,
                   p.name AS project_name,
                   snippet(documents_fts, -1, '[', ']', ' ... ', 22) AS hit_snippet
            FROM documents_fts
            JOIN documents d ON d.id = documents_fts.document_id
            LEFT JOIN projects p ON p.id = d.project_id
            WHERE documents_fts MATCH ?
            ORDER BY bm25(documents_fts), d.id DESC
            LIMIT ?
        """
        with self.db.read_connection() as conn:
            try:
                rows = conn.execute(sql, (combined_expr, safe_limit)).fetchall()
            except sqlite3.OperationalError:
                fallback = '"' + no_accent.replace('"', '""') + '"'
                rows = conn.execute(sql, (fallback, safe_limit)).fetchall()

            unique_rows: list[sqlite3.Row] = []
            seen: set[int] = set()
            for r in rows:
                doc_id = int(r["id"])
                if doc_id in seen:
                    continue
                seen.add(doc_id)
                unique_rows.append(r)

            if not unique_rows:
                return []

            doc_ids = [int(r["id"]) for r in unique_rows]
            placeholders = ", ".join("?" for _ in doc_ids)
            like_raw = f"%{self._escape_like(cleaned.lower())}%"
            like_no_acc = f"%{self._escape_like(no_accent.lower())}%"
            like_compact_no_acc = f"%{self._escape_like(compact_no_acc.lower())}%"

            if like_compact_no_acc != like_no_acc:
                page_hits = conn.execute(
                    f"""
                    SELECT document_id, MIN(page_number) AS matched_page
                    FROM document_pages
                    WHERE document_id IN ({placeholders})
                      AND (
                          LOWER(COALESCE(raw_text, '')) LIKE ? ESCAPE '\\'
                          OR LOWER(COALESCE(normalized_text, '')) LIKE ? ESCAPE '\\'
                          OR LOWER(COALESCE(normalized_text, '')) LIKE ? ESCAPE '\\'
                      )
                    GROUP BY document_id
                    """,
                    [*doc_ids, like_raw, like_no_acc, like_compact_no_acc],
                ).fetchall()
            else:
                page_hits = conn.execute(
                    f"""
                    SELECT document_id, MIN(page_number) AS matched_page
                    FROM document_pages
                    WHERE document_id IN ({placeholders})
                      AND (
                          LOWER(COALESCE(raw_text, '')) LIKE ? ESCAPE '\\'
                          OR LOWER(COALESCE(normalized_text, '')) LIKE ? ESCAPE '\\'
                      )
                    GROUP BY document_id
                    """,
                    [*doc_ids, like_raw, like_no_acc],
                ).fetchall()

            matched_page_by_doc = {
                int(pr["document_id"]): int(pr["matched_page"]) for pr in page_hits
            }

            return [
                {
                    "document": self._row_to_document(r),
                    "project_name": r["project_name"],
                    "snippet": str(r["hit_snippet"] or ""),
                    "matched_page": matched_page_by_doc.get(int(r["id"]), 1) or 1,
                }
                for r in unique_rows
            ]

    def update_ai_status(self, document_id: int, ai_status: str) -> None:
        """Persist document `ai_status` (`PENDING_AI`, `PROCESSING_AI`, `COMPLETED`, `OCR_FALLBACK`, `FAILED_AI`)."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(documents)").fetchall()
            }
            if "ai_status" not in cols:
                return
            conn.execute(
                "UPDATE documents SET ai_status = ?, updated_at = ? WHERE id = ?",
                (str(ai_status), now, int(document_id)),
            )

    def update_review_status(
        self,
        document_id: int,
        status: ReviewStatus,
        *,
        note: str | None = None,
        changed_by: str = "USER",
    ) -> None:
        """Update document verification status and log an AuditActionType.VERIFY entry."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT review_status, notes FROM documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Không tìm thấy document #{document_id}")
            old_status = str(row["review_status"])
            new_note = note if note is not None else row["notes"]
            reviewed_at = now if status == ReviewStatus.HUMAN_VERIFIED else None

            conn.execute(
                """
                UPDATE documents
                SET review_status = ?, notes = ?, reviewed_at = COALESCE(?, reviewed_at), updated_at = ?
                WHERE id = ?
                """,
                (status.value, new_note, reviewed_at, now, document_id),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, old_value, new_value, changed_by, reason
                ) VALUES (?, 'review_status', ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    AuditActionType.VERIFY.value,
                    old_status,
                    status.value,
                    changed_by,
                    note or f"Cập nhật trạng thái kiểm duyệt -> {status.value}",
                ),
            )

    def mark_verified_batch(
        self,
        document_ids: list[int] | tuple[int, ...],
        *,
        lock_fields: list[str] | tuple[str, ...] | None = None,
        note: str | None = None,
        changed_by: str = "USER",
    ) -> int:
        """Atomically lock specified fields and mark all `document_ids` as HUMAN_VERIFIED in one SQLite transaction."""
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        if not unique_ids:
            return 0
        valid_locks = [f for f in (lock_fields or ()) if f in TRACKED_FIELD_NAMES]
        now = _utc_now_iso()
        eff_note = note or "Người dùng duyệt đạt hàng loạt từ giao diện kiểm duyệt"
        verified_count = 0

        with self.db.transaction() as conn:
            for doc_id in unique_ids:
                row = conn.execute(
                    "SELECT review_status, notes, locked_fields_json FROM documents WHERE id = ?",
                    (doc_id,),
                ).fetchone()
                if not row:
                    continue
                old_status = str(row["review_status"])
                locked = set(json.loads(row["locked_fields_json"] or "[]"))
                if valid_locks:
                    locked.update(valid_locks)
                    for fname in valid_locks:
                        conn.execute(
                            """
                            UPDATE document_field_traces
                            SET is_locked = 1, locked_at = ?, updated_at = ?
                            WHERE document_id = ? AND field_name = ?
                            """,
                            (now, now, doc_id, fname),
                        )
                conn.execute(
                    """
                    UPDATE documents
                    SET review_status = ?,
                        notes = COALESCE(?, notes),
                        locked_fields_json = ?,
                        reviewed_at = COALESCE(?, reviewed_at),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        ReviewStatus.HUMAN_VERIFIED.value,
                        eff_note,
                        json.dumps(sorted(locked), ensure_ascii=False),
                        now,
                        now,
                        doc_id,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO document_audit_logs (
                        document_id, field_name, action_type, old_value, new_value, changed_by, reason
                    ) VALUES (?, 'review_status', ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        AuditActionType.VERIFY.value,
                        old_status,
                        ReviewStatus.HUMAN_VERIFIED.value,
                        changed_by,
                        eff_note,
                    ),
                )
                verified_count += 1
        return verified_count

    def update_project(
        self,
        document_id: int,
        project_id: int | None,
        *,
        lock: bool = True,
        changed_by: str = "USER",
        reason: str | None = None,
    ) -> None:
        """Assign or clear document project manually, updating FieldTrace, FTS5, and AuditLog."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            doc_row = conn.execute(
                "SELECT d.project_id, p.name AS old_project_name, d.locked_fields_json "
                "FROM documents d LEFT JOIN projects p ON p.id = d.project_id WHERE d.id = ?",
                (document_id,),
            ).fetchone()
            if not doc_row:
                raise KeyError(f"Không tìm thấy document #{document_id}")

            new_project_name: str | None = None
            if project_id is not None:
                prow = conn.execute(
                    "SELECT name FROM projects WHERE id = ?", (project_id,)
                ).fetchone()
                if not prow:
                    raise KeyError(f"Không tìm thấy dự án #{project_id}")
                new_project_name = str(prow["name"])

            locked = set(json.loads(doc_row["locked_fields_json"] or "[]"))
            if lock:
                locked.add("project")

            conn.execute(
                """
                UPDATE documents
                SET project_id = ?, project_match_source = 'MANUAL',
                    locked_fields_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (project_id, json.dumps(sorted(locked), ensure_ascii=False), now, document_id),
            )
            conn.execute(
                """
                INSERT INTO document_field_traces (
                    document_id, field_name, raw_extracted_value, user_edited_value,
                    current_value, extraction_method, text_source, is_locked, locked_at
                ) VALUES (?, 'project', ?, ?, ?, 'MANUAL', 'MANUAL', ?, ?)
                ON CONFLICT(document_id, field_name) DO UPDATE SET
                    user_edited_value = excluded.user_edited_value,
                    current_value = excluded.current_value,
                    is_locked = CASE WHEN excluded.is_locked = 1 THEN 1 ELSE document_field_traces.is_locked END,
                    locked_at = CASE WHEN excluded.is_locked = 1 THEN excluded.locked_at ELSE document_field_traces.locked_at END,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    document_id,
                    doc_row["old_project_name"],
                    new_project_name,
                    new_project_name,
                    int(lock),
                    now if lock else None,
                ),
            )
            conn.execute(
                """
                INSERT INTO document_audit_logs (
                    document_id, field_name, action_type, old_value, new_value, changed_by, reason
                ) VALUES (?, 'project', ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    AuditActionType.EDIT.value,
                    doc_row["old_project_name"],
                    new_project_name,
                    changed_by,
                    reason or "Cập nhật dự án thủ công",
                ),
            )
            self._sync_fts_in_tx(conn, document_id)

    def list_by_ids(self, document_ids: list[int]) -> list[DocumentRecord]:
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        if not unique_ids:
            return []
        placeholders = ", ".join("?" for _ in unique_ids)
        with self.db.read_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM documents WHERE id IN ({placeholders})",
                unique_ids,
            ).fetchall()
            by_id = {int(r["id"]): self._row_to_document(r) for r in rows}
            return [by_id[did] for did in unique_ids if did in by_id]

    def update_executive_summary(
        self,
        document_id: int,
        *,
        executive_summary: str | None,
        key_requests_or_decisions: str | None,
        deadlines_or_assignees: str | None,
        urgency_level: str | None,
        direction: str | None,
        response_deadline: str | None = None,
        reply_status: str | None = None,
    ) -> None:
        """Persist v1.1.0 structured AI executive summary, urgency, direction & deadline."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET executive_summary = ?,
                    key_requests_or_decisions = ?,
                    deadlines_or_assignees = ?,
                    urgency_level = ?,
                    direction = ?,
                    response_deadline = COALESCE(?, response_deadline),
                    reply_status = COALESCE(?, reply_status),
                    summary_generated_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    executive_summary,
                    key_requests_or_decisions,
                    deadlines_or_assignees,
                    urgency_level,
                    direction,
                    response_deadline,
                    reply_status,
                    now,
                    now,
                    document_id,
                ),
            )
            self._sync_fts_in_tx(conn, document_id)

    def update_reply_status(
        self,
        document_id: int,
        reply_status: str,
        *,
        direction: str | None = None,
        urgency_level: str | None = None,
        response_deadline: str | None = None,
    ) -> None:
        """Update document correspondence reply status and optional direction/urgency."""
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE documents
                SET reply_status = ?,
                    direction = COALESCE(?, direction),
                    urgency_level = COALESCE(?, urgency_level),
                    response_deadline = COALESCE(?, response_deadline),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    reply_status,
                    direction,
                    urgency_level,
                    response_deadline,
                    now,
                    document_id,
                ),
            )

    def get_statistics(
        self,
        folder_id: int | None = None,
        *,
        folder_ids: list[int] | tuple[int, ...] | None = None,
    ) -> dict[str, Any]:
        """Compute real SQLite aggregations for Dashboard and Statistics screens (supports single or multi-folder project scope)."""
        clean_fids: list[int] = []
        if folder_ids:
            clean_fids = [int(fid) for fid in dict.fromkeys(folder_ids) if fid is not None]
        elif folder_id is not None:
            clean_fids = [int(folder_id)]

        if clean_fids:
            placeholders = ", ".join("?" for _ in clean_fids)
            params: tuple[Any, ...] = tuple(clean_fids)
            where_d = f"WHERE folder_id IN ({placeholders})"
            where_d_alias = f"WHERE d.folder_id IN ({placeholders})"
            and_d = f"AND folder_id IN ({placeholders})"
        else:
            params = ()
            where_d = ""
            where_d_alias = ""
            and_d = ""

        with self.db.read_connection() as conn:
            total_docs = int(
                conn.execute(f"SELECT COUNT(*) FROM documents {where_d}", params).fetchone()[0]
            )
            extracted_docs = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents WHERE content_extracted_at IS NOT NULL {and_d}",
                    params,
                ).fetchone()[0]
            )
            ocr_done_docs = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents WHERE ocr_pages_count > 0 {and_d}",
                    params,
                ).fetchone()[0]
            )
            needs_ocr_docs = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents WHERE needs_ocr = 1 {and_d}",
                    params,
                ).fetchone()[0]
            )
            duplicate_docs = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM documents WHERE is_duplicate_content = 1 {and_d}",
                    params,
                ).fetchone()[0]
            )
            if clean_fids:
                total_projects = 1
            else:
                proj_cnt = int(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0])
                wf_rows = conn.execute(
                    "SELECT project_name, display_name, path, project_code FROM watched_folders WHERE is_active = 1"
                ).fetchall()
                unified_keys: set[str] = set()
                for wr in wf_rows:
                    pname = str(wr["project_name"] or wr["display_name"] or "").strip()
                    pcode = str(wr["project_code"] or "").strip().upper()
                    key = pcode or pname.casefold() or str(wr["path"]).casefold()
                    unified_keys.add(key)
                unified_cnt = len(unified_keys)
                total_projects = max(proj_cnt, unified_cnt) if proj_cnt == 0 else proj_cnt

            def _group_counts(sql: str, q_params: tuple[Any, ...] = params) -> list[tuple[str, int]]:
                return [
                    (str(r[0]), int(r[1]))
                    for r in conn.execute(sql, q_params).fetchall()
                ]

            by_review = dict(
                _group_counts(f"SELECT review_status, COUNT(*) FROM documents {where_d} GROUP BY review_status")
            )
            by_pdf_type = dict(
                _group_counts(f"SELECT pdf_type, COUNT(*) FROM documents {where_d} GROUP BY pdf_type")
            )
            by_sync_state = dict(
                _group_counts(f"SELECT file_sync_state, COUNT(*) FROM documents {where_d} GROUP BY file_sync_state")
            )
            by_doc_type = _group_counts(
                f"SELECT COALESCE(NULLIF(TRIM(doc_type), ''), 'Chưa phân loại'), COUNT(*) FROM documents {where_d} GROUP BY 1 ORDER BY 2 DESC"
            )
            by_project = _group_counts(
                f"""
                SELECT COALESCE(
                    NULLIF(TRIM(p.name), ''),
                    NULLIF(TRIM(wf.project_name), ''),
                    NULLIF(TRIM(wf.display_name), ''),
                    'Chưa gán dự án'
                ), COUNT(*)
                FROM documents d
                LEFT JOIN projects p ON p.id = d.project_id
                LEFT JOIN watched_folders wf ON wf.id = d.folder_id
                {where_d_alias}
                GROUP BY 1
                ORDER BY 2 DESC
                """
            )
            by_issuer = _group_counts(
                f"SELECT COALESCE(NULLIF(TRIM(issuer_name), ''), 'Chưa xác định'), COUNT(*) FROM documents {where_d} GROUP BY 1 ORDER BY 2 DESC LIMIT 15"
            )
            by_group = _group_counts(
                f"SELECT COALESCE(NULLIF(TRIM(document_group), ''), 'Chưa phân nhóm'), COUNT(*) FROM documents {where_d} GROUP BY 1 ORDER BY 2 DESC"
            )
            by_year = _group_counts(
                f"SELECT COALESCE(NULLIF(SUBSTR(issue_date, 1, 4), ''), 'Không rõ'), COUNT(*) FROM documents {where_d} GROUP BY 1 ORDER BY 1 DESC"
            )
            by_month = _group_counts(
                f"SELECT SUBSTR(issue_date, 1, 7) AS ym, COUNT(*) FROM documents WHERE issue_date IS NOT NULL AND LENGTH(issue_date) >= 7 {and_d} GROUP BY ym ORDER BY ym DESC LIMIT 12"
            )
            by_month.reverse()

            recent_rows = conn.execute(
                f"SELECT * FROM documents {where_d} ORDER BY updated_at DESC, id DESC LIMIT 10",
                params,
            ).fetchall()

            return {
                "total_docs": total_docs,
                "extracted_docs": extracted_docs,
                "ocr_done_docs": ocr_done_docs,
                "needs_ocr_docs": needs_ocr_docs,
                "duplicate_docs": duplicate_docs,
                "total_projects": total_projects,
                "by_review_status": by_review,
                "by_pdf_type": by_pdf_type,
                "by_sync_state": by_sync_state,
                "by_doc_type": by_doc_type,
                "by_project": by_project,
                "by_issuer": by_issuer,
                "by_document_group": by_group,
                "by_year": by_year,
                "by_month": by_month,
                "recent_documents": [self._row_to_document(r) for r in recent_rows],
            }

    def list_contract_and_minutes_ids(
        self,
        *,
        folder_id: int | None = None,
        folder_ids: list[int] | tuple[int, ...] | None = None,
        include_non_admin: bool = False,
    ) -> list[int]:
        """Return IDs of READY documents matching Hợp đồng / Phụ lục hợp đồng / Biên bản (or non-admin) in scope."""
        from pdf_doc_manager.application.file_renamer import is_contract_or_minutes_doc

        clauses = [
            "file_sync_state = 'READY'",
            "pdf_type NOT IN ('ENCRYPTED', 'CORRUPTED')",
        ]
        params: list[object] = []
        clean_fids = [int(f) for f in dict.fromkeys(folder_ids or []) if f is not None]
        if clean_fids:
            ph = ",".join("?" for _ in clean_fids)
            clauses.append(f"folder_id IN ({ph})")
            params.extend(clean_fids)
        elif folder_id is not None:
            clauses.append("folder_id = ?")
            params.append(int(folder_id))

        sql = (
            "SELECT id, doc_type, file_name, review_status "
            f"FROM documents WHERE {' AND '.join(clauses)} "
            "ORDER BY COALESCE(issue_date, '') DESC, id DESC"
        )
        matched: list[int] = []
        with self.db.read_connection() as conn:
            for row in conn.execute(sql, params).fetchall():
                if is_contract_or_minutes_doc(
                    row["doc_type"],
                    row["file_name"],
                    include_non_admin=include_non_admin,
                    review_status=row["review_status"],
                ):
                    matched.append(int(row["id"]))
        return matched

    def repair_orphaned_metadata_from_traces(self) -> int:
        """Self-heal documents whose scalar metadata columns were cleared by a legacy force-rescan
        while their extracted `document_field_traces` (e.g. Gemini Vision AI 95%) remain intact.

        Returns the number of repaired documents. Safe & idempotent (0-cost when no orphans exist).
        """
        from pdf_doc_manager.infrastructure.extraction.doc_number_parser import normalize_doc_number

        repaired = 0
        now = _utc_now_iso()
        with self.db.transaction() as conn:
            orphan_rows = conn.execute(
                """
                SELECT d.id
                FROM documents d
                WHERE COALESCE(d.overall_confidence, 0.0) <= 0.01
                  AND TRIM(COALESCE(d.doc_number, '')) = ''
                  AND TRIM(COALESCE(d.issue_date, '')) = ''
                  AND TRIM(COALESCE(d.doc_type, '')) = ''
                  AND TRIM(COALESCE(d.summary, '')) = ''
                  AND TRIM(COALESCE(d.issuer_name, '')) = ''
                  AND EXISTS (
                      SELECT 1 FROM document_field_traces t
                      WHERE t.document_id = d.id
                        AND t.field_name IN ('doc_number', 'issue_date', 'doc_type', 'summary', 'issuer_name')
                        AND TRIM(COALESCE(t.current_value, t.normalized_value, t.raw_extracted_value, '')) != ''
                  )
                """
            ).fetchall()
            if not orphan_rows:
                return 0

            for orow in orphan_rows:
                did = int(orow["id"])
                traces = conn.execute(
                    "SELECT * FROM document_field_traces WHERE document_id = ?",
                    (did,),
                ).fetchall()
                tmap: dict[str, sqlite3.Row] = {str(t["field_name"]): t for t in traces}

                def _val(fname: str) -> str | None:
                    tr = tmap.get(fname)
                    if tr is None:
                        return None
                    v = (
                        tr["user_edited_value"]
                        or tr["current_value"]
                        or tr["normalized_value"]
                        or tr["raw_extracted_value"]
                    )
                    s = str(v).strip() if v is not None else ""
                    return s or None

                doc_num = _val("doc_number")
                doc_num_norm = normalize_doc_number(doc_num) if doc_num else None
                issue_dt_tr = tmap.get("issue_date")
                issue_dt = (
                    (issue_dt_tr["normalized_value"] or issue_dt_tr["current_value"])
                    if issue_dt_tr is not None
                    else None
                )
                issue_dt_raw = (
                    issue_dt_tr["raw_extracted_value"]
                    if issue_dt_tr is not None
                    else None
                )
                doc_type = _val("doc_type")
                issuer_name = _val("issuer_name")
                signer_name = _val("signer_name")
                signer_title = _val("signer_title")
                summary = _val("summary")
                recipients_to = _val("recipients_to")
                document_group = _val("document_group")

                if not any((doc_num, issue_dt, doc_type, issuer_name, summary)):
                    continue

                fconfs: dict[str, float] = {}
                key_scores: list[float] = []
                had_ai = False
                for fn in ("doc_number", "issue_date", "doc_type", "issuer_name", "signer_name", "summary", "recipients_to", "document_group"):
                    tr = tmap.get(fn)
                    if tr is None:
                        continue
                    sc = float(tr["confidence_score"] or 0.0)
                    fconfs[fn] = sc
                    if str(tr["text_source"] or "") == "AI_VISION":
                        had_ai = True
                    if fn in ("doc_number", "issue_date", "doc_type", "issuer_name", "summary") and sc > 0.0:
                        key_scores.append(sc)

                overall_conf = round(sum(key_scores) / len(key_scores), 4) if key_scores else 0.85
                has_core = bool(doc_type and (doc_num or summary))
                new_status = (
                    ReviewStatus.AUTO_VERIFIED.value
                    if (overall_conf >= 0.85 and has_core and issue_dt)
                    else ReviewStatus.NEEDS_REVIEW.value
                )
                conn.execute(
                    """
                    UPDATE documents
                    SET doc_number = ?, doc_number_normalized = ?,
                        issue_date = ?, issue_date_raw = ?,
                        doc_type = ?, issuer_name = ?,
                        signer_name = ?, signer_title = ?,
                        summary = ?, recipients_to = ?,
                        document_group = ?,
                        overall_confidence = ?,
                        field_confidences_json = ?,
                        review_status = ?,
                        review_reasons_json = CASE WHEN ? = 'AUTO_VERIFIED' THEN '[]' ELSE review_reasons_json END,
                        needs_ocr = CASE WHEN ? = 1 THEN 0 ELSE needs_ocr END,
                        ocr_engine = COALESCE(NULLIF(ocr_engine, ''), CASE WHEN ? = 1 THEN 'gemini:recovered' ELSE ocr_engine END),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        doc_num,
                        doc_num_norm,
                        str(issue_dt).strip() if issue_dt else None,
                        str(issue_dt_raw).strip() if issue_dt_raw else None,
                        doc_type,
                        issuer_name,
                        signer_name,
                        signer_title,
                        summary,
                        recipients_to,
                        document_group,
                        overall_conf,
                        json.dumps(fconfs, ensure_ascii=False),
                        new_status,
                        new_status,
                        1 if had_ai else 0,
                        1 if had_ai else 0,
                        now,
                        did,
                    ),
                )
                self._sync_fts_in_tx(conn, did)
                repaired += 1
        return repaired
