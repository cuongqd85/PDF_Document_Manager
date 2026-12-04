-- =============================================================================
-- PDF Document Manager v1.1.0 - Executive Summary, Direction/Urgency, Reply Tracking & Reference Chains
-- =============================================================================

ALTER TABLE documents ADD COLUMN executive_summary TEXT;
ALTER TABLE documents ADD COLUMN key_requests_or_decisions TEXT;
ALTER TABLE documents ADD COLUMN deadlines_or_assignees TEXT;
ALTER TABLE documents ADD COLUMN urgency_level TEXT;
ALTER TABLE documents ADD COLUMN direction TEXT;
ALTER TABLE documents ADD COLUMN reply_status TEXT NOT NULL DEFAULT 'Chờ xử lý';
ALTER TABLE documents ADD COLUMN response_deadline TEXT;
ALTER TABLE documents ADD COLUMN summary_generated_at TEXT;

CREATE TABLE IF NOT EXISTS document_references (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    target_doc_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    cited_doc_number TEXT NOT NULL,
    cited_doc_number_normalized TEXT NOT NULL,
    relation_type TEXT NOT NULL DEFAULT 'CAN_CU',
    citation_context TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (source_doc_id, cited_doc_number_normalized, relation_type)
);

CREATE INDEX IF NOT EXISTS idx_documents_urgency ON documents(urgency_level);
CREATE INDEX IF NOT EXISTS idx_documents_direction ON documents(direction);
CREATE INDEX IF NOT EXISTS idx_documents_reply_status ON documents(reply_status);
CREATE INDEX IF NOT EXISTS idx_doc_refs_source ON document_references(source_doc_id);
CREATE INDEX IF NOT EXISTS idx_doc_refs_target ON document_references(target_doc_id);
CREATE INDEX IF NOT EXISTS idx_doc_refs_cited_norm ON document_references(cited_doc_number_normalized);
