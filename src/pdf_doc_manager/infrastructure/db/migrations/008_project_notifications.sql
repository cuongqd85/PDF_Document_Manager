-- =============================================================================
-- PDF Document Manager v1.2.0 - Per-Folder Project Isolation & Dedicated Notifications
-- =============================================================================

ALTER TABLE watched_folders ADD COLUMN project_name TEXT;
ALTER TABLE watched_folders ADD COLUMN project_code TEXT;
ALTER TABLE watched_folders ADD COLUMN notify_new_docs INTEGER NOT NULL DEFAULT 1;
ALTER TABLE watched_folders ADD COLUMN notify_urgent INTEGER NOT NULL DEFAULT 1;
ALTER TABLE watched_folders ADD COLUMN notify_overdue_sla INTEGER NOT NULL DEFAULT 1;

-- Backfill existing folders so project_name cleanly defaults to display_name (folder base name)
UPDATE watched_folders
SET project_name = COALESCE(NULLIF(TRIM(display_name), ''), path)
WHERE project_name IS NULL OR TRIM(project_name) = '';

CREATE TABLE IF NOT EXISTS project_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER REFERENCES watched_folders(id) ON DELETE CASCADE,
    project_name TEXT NOT NULL,
    project_code TEXT,
    category TEXT NOT NULL DEFAULT 'NEW_DOCS',
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    new_docs_count INTEGER NOT NULL DEFAULT 0,
    urgent_count INTEGER NOT NULL DEFAULT 0,
    overdue_count INTEGER NOT NULL DEFAULT 0,
    due_soon_count INTEGER NOT NULL DEFAULT 0,
    document_ids_json TEXT NOT NULL DEFAULT '[]',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_watched_folders_project_code ON watched_folders(project_code);
CREATE INDEX IF NOT EXISTS idx_project_notifications_folder_read
    ON project_notifications(folder_id, is_read, created_at DESC);
