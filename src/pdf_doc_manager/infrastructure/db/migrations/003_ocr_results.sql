-- =============================================================================
-- PDF Document Manager - Phase 2 Migration (OCR Runs, Page Results & Cache)
-- Preserves 001 and 002 intact.
-- =============================================================================

CREATE TABLE IF NOT EXISTS ocr_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    mode TEXT NOT NULL DEFAULT 'AUTO',
    language TEXT NOT NULL DEFAULT 'vie+eng',
    engine TEXT NOT NULL DEFAULT 'tesseract',
    engine_version TEXT NOT NULL DEFAULT '',
    dpi INTEGER NOT NULL DEFAULT 300,
    status TEXT NOT NULL DEFAULT 'SUCCESS',
    total_pages INTEGER NOT NULL DEFAULT 0,
    ocr_pages_count INTEGER NOT NULL DEFAULT 0,
    cache_hits_count INTEGER NOT NULL DEFAULT 0,
    failed_pages_count INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    processing_ms INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS ocr_page_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES ocr_runs(id) ON DELETE CASCADE,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    decision TEXT NOT NULL DEFAULT 'OCR_REQUIRED',
    text_source TEXT NOT NULL DEFAULT 'OCR',
    ocr_status TEXT NOT NULL DEFAULT 'SUCCESS',
    ocr_engine TEXT NOT NULL DEFAULT '',
    ocr_engine_version TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    dpi INTEGER NOT NULL DEFAULT 300,
    preprocessing_profile TEXT NOT NULL DEFAULT 'none',
    preprocessing_config_json TEXT NOT NULL DEFAULT '{}',
    original_pdf_text TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    final_text TEXT NOT NULL DEFAULT '',
    mean_confidence REAL,
    quality_status TEXT NOT NULL DEFAULT 'ACCEPTABLE',
    quality_score REAL NOT NULL DEFAULT 0.0,
    blocks_json TEXT NOT NULL DEFAULT '[]',
    from_cache INTEGER NOT NULL DEFAULT 0,
    processing_ms INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS ocr_cache (
    cache_key TEXT PRIMARY KEY,
    file_sha256 TEXT NOT NULL,
    page_number INTEGER NOT NULL,
    engine TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    language TEXT NOT NULL,
    dpi INTEGER NOT NULL,
    preprocessing_signature TEXT NOT NULL,
    ocr_config_signature TEXT NOT NULL,
    ocr_text TEXT NOT NULL,
    mean_confidence REAL NOT NULL DEFAULT 0.0,
    blocks_json TEXT NOT NULL DEFAULT '[]',
    quality_status TEXT NOT NULL DEFAULT 'ACCEPTABLE',
    quality_score REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_ocr_runs_doc ON ocr_runs(document_id);
CREATE INDEX IF NOT EXISTS idx_ocr_page_results_doc_page ON ocr_page_results(document_id, page_number, is_active);
CREATE INDEX IF NOT EXISTS idx_ocr_page_results_run ON ocr_page_results(run_id);
CREATE INDEX IF NOT EXISTS idx_ocr_cache_sha256 ON ocr_cache(file_sha256);
