-- =============================================================================
-- PDF Document Manager - v1.3.0 Migration (Pending Excel Export Queue)
-- Queues auto-appended Excel rows when the target workbook is open/locked.
-- =============================================================================

CREATE TABLE IF NOT EXISTS pending_excel_exports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    excel_path TEXT NOT NULL,
    document_path TEXT NOT NULL,
    row_payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    next_retry_at REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pending_excel_next_retry
    ON pending_excel_exports(next_retry_at, id);
