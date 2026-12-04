-- =============================================================================
-- PDF Document Manager v1.3.0 - Offline AI Deferred Queue & Network Recovery
-- =============================================================================

ALTER TABLE documents ADD COLUMN ai_status TEXT NOT NULL DEFAULT 'COMPLETED';

CREATE TABLE IF NOT EXISTS ai_pending_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL UNIQUE REFERENCES documents(id) ON DELETE CASCADE,
    folder_id INTEGER REFERENCES watched_folders(id) ON DELETE SET NULL,
    file_path TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT 'OFFLINE',
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    defer_auto_rename INTEGER NOT NULL DEFAULT 1,
    defer_auto_filing INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 10,
    enqueued_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    processed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_documents_ai_status
    ON documents(ai_status);
CREATE INDEX IF NOT EXISTS idx_ai_pending_queue_status
    ON ai_pending_queue(status, priority ASC, id ASC);
