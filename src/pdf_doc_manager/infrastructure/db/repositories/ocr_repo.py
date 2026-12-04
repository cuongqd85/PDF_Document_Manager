"""SQLite repository for OCR runs, page OCR history, and page-level OCR cache."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from pdf_doc_manager.domain.enums import OcrMode, OcrStatus
from pdf_doc_manager.domain.models import (
    OcrCacheEntry,
    OcrPageExecutionResult,
    OcrRunRecord,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.ocr.cache import serialize_blocks


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OcrRepository:
    """Single-Writer SQLite persistence for ocr_runs, ocr_page_results, and ocr_cache."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> OcrRunRecord:
        return OcrRunRecord(
            id=int(row["id"]),
            document_id=int(row["document_id"]),
            mode=OcrMode(str(row["mode"])),
            language=str(row["language"]),
            engine=str(row["engine"]),
            engine_version=str(row["engine_version"]),
            dpi=int(row["dpi"]),
            status=OcrStatus(str(row["status"])),
            total_pages=int(row["total_pages"]),
            ocr_pages_count=int(row["ocr_pages_count"]),
            cache_hits_count=int(row["cache_hits_count"]),
            failed_pages_count=int(row["failed_pages_count"]),
            retry_count=int(row["retry_count"]),
            processing_ms=int(row["processing_ms"]),
            error_message=row["error_message"],
            started_at=str(row["started_at"]),
            finished_at=row["finished_at"],
        )

    def create_run(self, run: OcrRunRecord) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO ocr_runs (
                    document_id, mode, language, engine, engine_version, dpi,
                    status, total_pages, ocr_pages_count, cache_hits_count,
                    failed_pages_count, retry_count, processing_ms,
                    error_message, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.document_id,
                    run.mode.value,
                    run.language,
                    run.engine,
                    run.engine_version,
                    run.dpi,
                    run.status.value,
                    run.total_pages,
                    run.ocr_pages_count,
                    run.cache_hits_count,
                    run.failed_pages_count,
                    run.retry_count,
                    run.processing_ms,
                    run.error_message,
                    run.started_at,
                    run.finished_at,
                ),
            )
            run_id = int(cursor.lastrowid)
            run.id = run_id
            return run_id

    def get_run(self, run_id: int) -> OcrRunRecord | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM ocr_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs_for_document(self, document_id: int) -> list[OcrRunRecord]:
        with self.db.read_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ocr_runs WHERE document_id = ? ORDER BY id DESC",
                (document_id,),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def update_run(self, run: OcrRunRecord) -> None:
        if run.id is None:
            raise ValueError("OcrRunRecord.id không được rỗng khi cập nhật.")
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE ocr_runs
                SET engine_version = ?, status = ?, total_pages = ?,
                    ocr_pages_count = ?, cache_hits_count = ?,
                    failed_pages_count = ?, retry_count = ?,
                    processing_ms = ?, error_message = ?, finished_at = ?
                WHERE id = ?
                """,
                (
                    run.engine_version,
                    run.status.value,
                    run.total_pages,
                    run.ocr_pages_count,
                    run.cache_hits_count,
                    run.failed_pages_count,
                    run.retry_count,
                    run.processing_ms,
                    run.error_message,
                    run.finished_at or _utc_now_iso(),
                    run.id,
                ),
            )

    def save_page_attempt(
        self,
        document_id: int,
        run_id: int,
        attempt: OcrPageExecutionResult,
        *,
        mark_active: bool = True,
    ) -> int:
        """Persist an OCR page attempt while retaining all previous attempts in history."""
        blocks_json = serialize_blocks(attempt.blocks)
        q_status = attempt.ocr_quality.status.value if attempt.ocr_quality else "ACCEPTABLE"
        q_score = attempt.ocr_quality.score if attempt.ocr_quality else 0.0

        with self.db.transaction() as conn:
            if mark_active and attempt.is_active:
                conn.execute(
                    """
                    UPDATE ocr_page_results
                    SET is_active = 0
                    WHERE document_id = ? AND page_number = ? AND is_active = 1
                    """,
                    (document_id, attempt.page_number),
                )

            cursor = conn.execute(
                """
                INSERT INTO ocr_page_results (
                    run_id, document_id, page_number, attempt_number, is_active,
                    decision, text_source, ocr_status, ocr_engine, ocr_engine_version,
                    language, dpi, preprocessing_profile, preprocessing_config_json,
                    original_pdf_text, ocr_text, final_text, mean_confidence,
                    quality_status, quality_score, blocks_json, from_cache,
                    processing_ms, error_message
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    run_id,
                    document_id,
                    attempt.page_number,
                    attempt.attempt_number,
                    int(mark_active and attempt.is_active),
                    attempt.decision.value,
                    attempt.text_source.value,
                    attempt.ocr_status.value,
                    attempt.ocr_engine,
                    attempt.ocr_engine_version,
                    attempt.language,
                    attempt.dpi,
                    attempt.preprocessing_profile,
                    attempt.preprocessing_config_json,
                    attempt.original_pdf_text,
                    attempt.ocr_text,
                    attempt.final_text,
                    attempt.mean_confidence,
                    q_status,
                    q_score,
                    blocks_json,
                    int(attempt.from_cache),
                    attempt.processing_ms,
                    attempt.error_message,
                ),
            )
            return int(cursor.lastrowid)

    def list_page_history(
        self,
        document_id: int,
        page_number: int | None = None,
    ) -> list[dict[str, object]]:
        with self.db.read_connection() as conn:
            if page_number is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM ocr_page_results
                    WHERE document_id = ? AND page_number = ?
                    ORDER BY id ASC
                    """,
                    (document_id, page_number),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM ocr_page_results
                    WHERE document_id = ?
                    ORDER BY page_number ASC, id ASC
                    """,
                    (document_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _row_to_cache_entry(row: sqlite3.Row) -> OcrCacheEntry:
        return OcrCacheEntry(
            cache_key=str(row["cache_key"]),
            file_sha256=str(row["file_sha256"]),
            page_number=int(row["page_number"]),
            engine=str(row["engine"]),
            engine_version=str(row["engine_version"]),
            language=str(row["language"]),
            dpi=int(row["dpi"]),
            preprocessing_signature=str(row["preprocessing_signature"]),
            ocr_config_signature=str(row["ocr_config_signature"]),
            ocr_text=str(row["ocr_text"]),
            mean_confidence=float(row["mean_confidence"]),
            blocks_json=str(row["blocks_json"]),
            quality_status=str(row["quality_status"]),
            quality_score=float(row["quality_score"]),
            created_at=str(row["created_at"]),
        )

    def get_cache(self, cache_key: str) -> OcrCacheEntry | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM ocr_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            return self._row_to_cache_entry(row) if row else None

    def find_cache_entry(
        self,
        *,
        file_sha256: str,
        page_number: int,
        engine: str,
        engine_version: str,
        language: str,
        dpi: int,
        ocr_config_signature: str,
        profile_prefixes: tuple[str, ...] | None = None,
    ) -> OcrCacheEntry | None:
        """Lookup a valid ocr_cache row using indexed pre-render attributes."""
        if not file_sha256:
            return None
        params: list[object] = [
            file_sha256,
            page_number,
            engine,
            engine_version,
            language,
            dpi,
            ocr_config_signature,
        ]
        prefix_sql = ""
        if profile_prefixes:
            like_clauses: list[str] = []
            for p in profile_prefixes:
                escaped = p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like_clauses.append("preprocessing_signature LIKE ? ESCAPE '\\'")
                params.append(f"{escaped}%")
            prefix_sql = f" AND ({' OR '.join(like_clauses)})"

        sql = (
            "SELECT * FROM ocr_cache "
            "WHERE file_sha256 = ? AND page_number = ? AND engine = ? "
            "AND engine_version = ? AND language = ? AND dpi = ? "
            "AND ocr_config_signature = ?"
            f"{prefix_sql} "
            "ORDER BY created_at DESC LIMIT 1"
        )
        with self.db.read_connection() as conn:
            row = conn.execute(sql, params).fetchone()
            return self._row_to_cache_entry(row) if row else None

    def put_cache(self, entry: OcrCacheEntry) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ocr_cache (
                    cache_key, file_sha256, page_number, engine, engine_version,
                    language, dpi, preprocessing_signature, ocr_config_signature,
                    ocr_text, mean_confidence, blocks_json, quality_status, quality_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    ocr_text = excluded.ocr_text,
                    mean_confidence = excluded.mean_confidence,
                    blocks_json = excluded.blocks_json,
                    quality_status = excluded.quality_status,
                    quality_score = excluded.quality_score,
                    created_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (
                    entry.cache_key,
                    entry.file_sha256,
                    entry.page_number,
                    entry.engine,
                    entry.engine_version,
                    entry.language,
                    entry.dpi,
                    entry.preprocessing_signature,
                    entry.ocr_config_signature,
                    entry.ocr_text,
                    entry.mean_confidence,
                    entry.blocks_json,
                    entry.quality_status,
                    entry.quality_score,
                ),
            )

    def clear_cache(self, *, file_sha256: str | None = None) -> int:
        with self.db.transaction() as conn:
            if file_sha256 is not None:
                cur = conn.execute(
                    "DELETE FROM ocr_cache WHERE file_sha256 = ?",
                    (file_sha256,),
                )
            else:
                cur = conn.execute("DELETE FROM ocr_cache")
            return int(cur.rowcount or 0)
