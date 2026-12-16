-- =============================================================================
-- PDF Document Manager v2.0.5 - Query & Rename Performance Indexes
-- =============================================================================

-- Accelerate default "Newly discovered first" ordering across Catalog, Rename, and Review views
CREATE INDEX IF NOT EXISTS idx_documents_first_seen_id
    ON documents(first_seen_at DESC, id DESC);

-- Accelerate recent updates and alphabetical filename sorts
CREATE INDEX IF NOT EXISTS idx_documents_updated_at
    ON documents(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_documents_file_name
    ON documents(file_name);

-- Accelerate RenameView/Catalog `list_renamed_document_ids()` audit-log subquery
CREATE INDEX IF NOT EXISTS idx_audit_logs_doc_field_id
    ON document_audit_logs(document_id, field_name, id DESC);
