-- Migration 006: Persist explicit scan job duration_ms for detailed scan history timing.

ALTER TABLE scan_jobs ADD COLUMN duration_ms INTEGER;
