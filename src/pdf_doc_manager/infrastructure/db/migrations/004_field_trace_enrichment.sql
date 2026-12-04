-- =============================================================================
-- PDF Document Manager - Phase 3 Migration (Field Traceability Enrichment)
-- Strictly ADD COLUMN only; preserves migrations 001, 002, and 003 intact.
-- =============================================================================

ALTER TABLE document_field_traces ADD COLUMN normalized_value TEXT;
ALTER TABLE document_field_traces ADD COLUMN extraction_rule TEXT;
ALTER TABLE document_field_traces ADD COLUMN review_status TEXT NOT NULL DEFAULT 'NEEDS_REVIEW';
ALTER TABLE document_field_traces ADD COLUMN confidence_breakdown_json TEXT NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS idx_field_traces_review_status ON document_field_traces(review_status);
