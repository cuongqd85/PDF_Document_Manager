"""Unit tests for SQLite schema migration runner."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager


def test_migrations_create_expected_tables_and_columns(
    initialized_db: DatabaseManager,
) -> None:
    tables = set(initialized_db.list_tables())
    expected_tables = {
        "schema_migrations",
        "projects",
        "project_aliases",
        "watched_folders",
        "issuers",
        "documents",
        "document_pages",
        "document_field_traces",
        "documents_fts",
        "document_audit_logs",
        "scan_jobs",
        "scan_job_items",
        "app_settings",
        "ocr_runs",
        "ocr_page_results",
        "ocr_cache",
        "pending_excel_exports",
    }
    assert expected_tables.issubset(tables)

    with initialized_db.read_connection() as conn:
        doc_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(documents)").fetchall()
        }
        trace_cols = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(document_field_traces)"
            ).fetchall()
        }
        job_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(scan_jobs)").fetchall()
        }

    assert {
        "file_sync_state",
        "folder_path",
        "pdf_engine",
        "recipients_to",
        "document_group",
        "keywords",
        "pdf_metadata_json",
        "text_quality_status",
        "needs_ocr",
        "char_count",
        "word_count",
        "abnormal_char_ratio",
        "last_error_message",
    }.issubset(doc_cols)

    assert {
        "duplicate_files",
        "syncing_files",
        "missing_files",
        "last_processed_path",
        "error_message",
        "duration_ms",
    }.issubset(job_cols)

    assert {
        "raw_extracted_value",
        "normalized_value",
        "user_edited_value",
        "source_page",
        "bbox_json",
        "confidence_score",
        "confidence_breakdown_json",
        "extraction_method",
        "extraction_rule",
        "text_source",
        "review_status",
        "is_locked",
    }.issubset(trace_cols)


def test_migrations_are_idempotent(tmp_config: AppConfig) -> None:
    db = DatabaseManager(db_path=tmp_config.paths.db_path, config=tmp_config.database)
    try:
        first_applied = db.initialize()
        second_applied = db.initialize()
        assert first_applied == ["001", "002", "003", "004", "005", "006", "007", "008", "009", "010", "011"]
        assert second_applied == []
    finally:
        db.close()


def test_migration_004_preserves_existing_db_data(tmp_path: Path) -> None:
    """Upgrade an existing 001-003 database containing data to 004 without data loss."""
    import shutil
    from pdf_doc_manager.infrastructure.db.migrator import DEFAULT_MIGRATIONS_DIR

    pre_mig_dir = tmp_path / "pre_004_migrations"
    pre_mig_dir.mkdir()
    for name in (
        "001_initial_schema.sql",
        "002_phase1_scan_and_quality.sql",
        "003_ocr_results.sql",
    ):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, pre_mig_dir / name)

    db_file = tmp_path / "existing.db"
    db_old = DatabaseManager(db_path=db_file, migrations_dir=pre_mig_dir)
    try:
        assert db_old.initialize() == ["001", "002", "003"]
        with db_old.transaction() as conn:
            conn.execute("INSERT INTO watched_folders (path) VALUES (?)", ("C:/LegacyDocs",))
            conn.execute(
                """
                INSERT INTO documents (
                    folder_id, file_path, folder_path, relative_path,
                    file_name, file_size, mtime_ns, sha256, recipients_to
                ) VALUES (1, 'C:/LegacyDocs/a.pdf', 'C:/LegacyDocs', 'a.pdf', 'a.pdf', 10, 1, 'abc', 'Bộ Xây dựng')
                """
            )
            conn.execute(
                """
                INSERT INTO document_field_traces (
                    document_id, field_name, raw_extracted_value, user_edited_value,
                    current_value, is_locked
                ) VALUES (1, 'recipients_to', 'Bộ Xây dựng', 'Bộ Xây dựng (đã khóa)', 'Bộ Xây dựng (đã khóa)', 1)
                """
            )
    finally:
        db_old.close()

    # Now copy 004 migration and run upgrade on existing DB
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "004_field_trace_enrichment.sql",
        pre_mig_dir / "004_field_trace_enrichment.sql",
    )
    db_new = DatabaseManager(db_path=db_file, migrations_dir=pre_mig_dir)
    try:
        assert db_new.initialize() == ["004"]
        ok, _ = db_new.check_integrity()
        assert ok is True
        with db_new.read_connection() as conn:
            row = conn.execute(
                "SELECT raw_extracted_value, user_edited_value, is_locked, review_status FROM document_field_traces WHERE document_id = 1"
            ).fetchone()
            assert row is not None
            assert row["raw_extracted_value"] == "Bộ Xây dựng"
            assert row["user_edited_value"] == "Bộ Xây dựng (đã khóa)"
            assert row["is_locked"] == 1
            assert row["review_status"] == "NEEDS_REVIEW"
    finally:
        db_new.close()


def test_custom_incremental_migration_applied_in_order(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "001_base.sql").write_text(
        """
        CREATE TABLE IF NOT EXISTS documents_fts_dummy (id INTEGER PRIMARY KEY);
        CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(document_id UNINDEXED, content);
        """,
        encoding="utf-8",
    )
    (mig_dir / "002_extra.sql").write_text(
        "CREATE TABLE IF NOT EXISTS custom_meta (k TEXT PRIMARY KEY, v TEXT);",
        encoding="utf-8",
    )

    db = DatabaseManager(db_path=tmp_path / "custom.db", migrations_dir=mig_dir)
    try:
        applied = db.initialize()
        assert applied == ["001", "002"]
        assert "custom_meta" in db.list_tables()
    finally:
        db.close()
