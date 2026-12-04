-- =============================================================================
-- PDF Document Manager v1.3.0 - Smart Project Folder Architecture & Auto-Filing
-- =============================================================================

ALTER TABLE projects ADD COLUMN keywords_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE projects ADD COLUMN contract_prefixes_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE projects ADD COLUMN root_archive_folder TEXT;
ALTER TABLE projects ADD COLUMN auto_filing_enabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE projects ADD COLUMN confidence_threshold REAL NOT NULL DEFAULT 0.80;

ALTER TABLE watched_folders ADD COLUMN root_archive_folder TEXT;
ALTER TABLE watched_folders ADD COLUMN project_keywords_json TEXT NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS project_filing_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    subfolder_name TEXT NOT NULL,
    display_label TEXT NOT NULL,
    doc_types_json TEXT NOT NULL DEFAULT '[]',
    dossier_groups_json TEXT NOT NULL DEFAULT '[]',
    keywords_json TEXT NOT NULL DEFAULT '[]',
    priority INTEGER NOT NULL DEFAULT 100,
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (project_id, subfolder_name)
);

CREATE TABLE IF NOT EXISTS smart_filing_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    project_code TEXT,
    project_name TEXT,
    subfolder_name TEXT NOT NULL,
    source_path TEXT NOT NULL,
    dest_path TEXT NOT NULL,
    source_file_name TEXT NOT NULL,
    dest_file_name TEXT NOT NULL,
    action_type TEXT NOT NULL DEFAULT 'MOVE',
    match_confidence REAL NOT NULL DEFAULT 0.0,
    match_reason TEXT,
    is_undone INTEGER NOT NULL DEFAULT 0,
    undone_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_project_filing_rules_proj
    ON project_filing_rules(project_id, priority ASC);
CREATE INDEX IF NOT EXISTS idx_smart_filing_history_doc
    ON smart_filing_history(document_id, is_undone, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_smart_filing_history_created
    ON smart_filing_history(created_at DESC);
