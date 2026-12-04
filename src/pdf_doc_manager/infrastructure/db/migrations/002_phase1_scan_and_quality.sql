-- =============================================================================
-- PDF Document Manager - Phase 1 Migration
-- Adds PDF metadata, text quality metrics, and expanded scan job counters
-- =============================================================================

ALTER TABLE documents ADD COLUMN pdf_metadata_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE documents ADD COLUMN text_quality_status TEXT NOT NULL DEFAULT 'UNKNOWN';
ALTER TABLE documents ADD COLUMN needs_ocr INTEGER NOT NULL DEFAULT 0;
ALTER TABLE documents ADD COLUMN char_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE documents ADD COLUMN word_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE documents ADD COLUMN abnormal_char_ratio REAL NOT NULL DEFAULT 0.0;
ALTER TABLE documents ADD COLUMN last_error_message TEXT;

ALTER TABLE scan_jobs ADD COLUMN duplicate_files INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_jobs ADD COLUMN syncing_files INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_jobs ADD COLUMN missing_files INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scan_jobs ADD COLUMN last_processed_path TEXT;
ALTER TABLE scan_jobs ADD COLUMN error_message TEXT;

CREATE INDEX IF NOT EXISTS idx_documents_needs_ocr ON documents(needs_ocr);
CREATE INDEX IF NOT EXISTS idx_documents_text_quality ON documents(text_quality_status);
