-- =============================================================================
-- PDF Document Manager - Initial SQLite Schema (Phase 0 Foundation)
-- Compatible with SQLite 3.35+ (WAL + Foreign Keys + FTS5)
-- =============================================================================

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    color_hex TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS project_aliases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    alias_text TEXT NOT NULL,
    alias_normalized TEXT NOT NULL,
    match_source TEXT NOT NULL DEFAULT 'BOTH',
    priority INTEGER NOT NULL DEFAULT 10
);

CREATE TABLE IF NOT EXISTS watched_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,
    display_name TEXT,
    default_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    watch_realtime INTEGER NOT NULL DEFAULT 1,
    is_google_drive INTEGER NOT NULL DEFAULT 0,
    google_drive_mode TEXT NOT NULL DEFAULT 'UNKNOWN',
    exclude_patterns_json TEXT NOT NULL DEFAULT '[]',
    last_scanned_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS issuers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    canonical_name TEXT NOT NULL UNIQUE,
    short_name TEXT,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER NOT NULL REFERENCES watched_folders(id) ON DELETE RESTRICT,
    file_path TEXT NOT NULL UNIQUE,
    folder_path TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    is_duplicate_content INTEGER NOT NULL DEFAULT 0,
    duplicate_of_doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    file_sync_state TEXT NOT NULL DEFAULT 'READY',
    file_modified_at TEXT,

    page_count INTEGER NOT NULL DEFAULT 0,
    pdf_type TEXT NOT NULL DEFAULT 'UNKNOWN',
    pdf_engine TEXT,
    ocr_engine TEXT,
    ocr_pages_count INTEGER NOT NULL DEFAULT 0,
    processing_ms INTEGER,

    doc_number TEXT,
    doc_number_normalized TEXT,
    issue_date TEXT,
    issue_date_raw TEXT,
    doc_type TEXT,
    issuer_name TEXT,
    issuer_id INTEGER REFERENCES issuers(id) ON DELETE SET NULL,
    signer_name TEXT,
    signer_title TEXT,
    summary TEXT,
    recipients_to TEXT,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    project_match_source TEXT,
    document_group TEXT,
    keywords TEXT,

    overall_confidence REAL NOT NULL DEFAULT 0.0,
    field_confidences_json TEXT NOT NULL DEFAULT '{}',
    locked_fields_json TEXT NOT NULL DEFAULT '[]',
    review_status TEXT NOT NULL DEFAULT 'NEEDS_REVIEW',
    review_reasons_json TEXT NOT NULL DEFAULT '[]',
    reviewed_at TEXT,
    notes TEXT,

    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_scanned_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    content_extracted_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS document_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    extraction_method TEXT NOT NULL,
    raw_text TEXT,
    normalized_text TEXT,
    ocr_confidence REAL,
    has_warning INTEGER NOT NULL DEFAULT 0,
    UNIQUE (document_id, page_number)
);

CREATE TABLE IF NOT EXISTS document_field_traces (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    raw_extracted_value TEXT,
    user_edited_value TEXT,
    current_value TEXT,
    source_page INTEGER,
    bbox_json TEXT,
    confidence_score REAL NOT NULL DEFAULT 0.0,
    extraction_method TEXT NOT NULL DEFAULT 'UNKNOWN',
    text_source TEXT NOT NULL DEFAULT 'UNKNOWN',
    is_locked INTEGER NOT NULL DEFAULT 0,
    locked_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (document_id, field_name)
);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    document_id UNINDEXED,
    doc_number,
    doc_type,
    issuer_name,
    signer_name,
    summary,
    recipients_to,
    project_name,
    document_group,
    keywords,
    full_text,
    full_text_no_accent,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS document_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    action_type TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    changed_by TEXT NOT NULL DEFAULT 'SYSTEM',
    reason TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS scan_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER REFERENCES watched_folders(id) ON DELETE SET NULL,
    trigger_type TEXT NOT NULL DEFAULT 'MANUAL',
    status TEXT NOT NULL DEFAULT 'RUNNING',
    total_files INTEGER NOT NULL DEFAULT 0,
    processed_files INTEGER NOT NULL DEFAULT 0,
    skipped_files INTEGER NOT NULL DEFAULT 0,
    new_files INTEGER NOT NULL DEFAULT 0,
    updated_files INTEGER NOT NULL DEFAULT 0,
    online_only_files INTEGER NOT NULL DEFAULT 0,
    locked_files INTEGER NOT NULL DEFAULT 0,
    error_files INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS scan_job_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES scan_jobs(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_sync_state TEXT NOT NULL DEFAULT 'READY',
    action TEXT NOT NULL,
    error_code TEXT,
    error_message TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Core indexes
CREATE INDEX IF NOT EXISTS idx_project_aliases_norm ON project_aliases(alias_normalized);
CREATE INDEX IF NOT EXISTS idx_documents_sha256 ON documents(sha256);
CREATE INDEX IF NOT EXISTS idx_documents_folder_sync ON documents(folder_id, file_sync_state);
CREATE INDEX IF NOT EXISTS idx_documents_review_status ON documents(review_status);
CREATE INDEX IF NOT EXISTS idx_documents_issue_date ON documents(issue_date);
CREATE INDEX IF NOT EXISTS idx_documents_doc_type ON documents(doc_type);
CREATE INDEX IF NOT EXISTS idx_documents_project_id ON documents(project_id);
CREATE INDEX IF NOT EXISTS idx_documents_doc_number_norm ON documents(doc_number_normalized);
CREATE INDEX IF NOT EXISTS idx_documents_doc_group ON documents(document_group);
CREATE INDEX IF NOT EXISTS idx_field_traces_doc ON document_field_traces(document_id);
CREATE INDEX IF NOT EXISTS idx_audit_logs_doc ON document_audit_logs(document_id);
CREATE INDEX IF NOT EXISTS idx_scan_job_items_job ON scan_job_items(job_id);
