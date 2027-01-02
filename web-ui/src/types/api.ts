export interface HealthResponse {
  status: string;
  app: string;
  version: string;
  db_ready: boolean;
  offline_only: boolean;
  capabilities: {
    pdf_render: boolean;
    extraction: boolean;
    excel_export: boolean;
    ocr_engine: string;
  };
}

export interface FieldTraceItem {
  field_name: string;
  raw_extracted_value: string | null;
  current_value: string | null;
  user_edited_value: string | null;
  normalized_value: string | null;
  source_page: number | null;
  confidence_score: number;
  extraction_method: string;
  text_source: string;
  review_status: string;
  is_locked: boolean;
  locked_at: string | null;
  updated_at: string;
}

export interface DocumentItem {
  id: number;
  folder_id: number;
  relative_path: string;
  file_name: string;
  file_size: number;
  file_sync_state: string;
  is_duplicate_content: boolean;
  duplicate_of_doc_id: number | null;
  page_count: number;
  pdf_type: string;
  text_quality_status: string;
  needs_ocr: boolean;
  char_count: number;
  word_count: number;
  ocr_engine: string | null;
  ocr_pages_count: number;
  doc_number: string | null;
  issue_date: string | null;
  issue_date_raw: string | null;
  doc_type: string | null;
  issuer_name: string | null;
  signer_name: string | null;
  signer_title: string | null;
  summary: string | null;
  recipients_to: string | null;
  project_id: number | null;
  project_name: string | null;
  document_group: string | null;
  keywords: string | null;
  executive_summary: string | null;
  key_requests_or_decisions: string | null;
  deadlines_or_assignees: string | null;
  urgency_level: string | null;
  direction: string | null;
  reply_status: string;
  response_deadline: string | null;
  ai_status: string;
  overall_confidence: number;
  field_confidences: Record<string, number>;
  review_status: string;
  review_reasons: string[];
  locked_fields: string[];
  notes: string | null;
  last_error_message: string | null;
  first_seen_at: string;
  last_scanned_at: string;
  updated_at: string;
  field_traces?: Record<string, FieldTraceItem>;
}

export interface PageContentItem {
  page_number: number;
  raw_text: string;
  normalized_text: string;
  text_source: string;
  ocr_confidence: number | null;
  page_width: number | null;
  page_height: number | null;
}

export interface AuditLogItem {
  id: number | null;
  document_id: number;
  field_name: string;
  action_type: string;
  old_value: string | null;
  new_value: string | null;
  changed_by: string;
  reason: string | null;
  created_at: string;
}

export interface DocumentDetailResponse {
  document: DocumentItem;
  pages: PageContentItem[];
  audit_logs: AuditLogItem[];
  project_name: string | null;
  folder_name: string | null;
  ocr_run?: {
    status: string;
    engine: string;
    total_pages: number;
    ocr_pages_count: number;
    cache_hits_count: number;
    failed_pages_count: number;
    processing_ms: number;
    error_message: string | null;
  };
}

export interface FolderSummary {
  id: number;
  path: string;
  display_name: string | null;
  project_name: string;
  project_code: string | null;
  effective_label: string;
  default_project_id: number | null;
  is_active: boolean;
  watch_realtime: boolean;
  is_google_drive: boolean;
  google_drive_mode: string;
  last_scanned_at: string | null;
  total_files: number;
  ready_files: number;
  syncing_files: number;
  online_only_files: number;
  locked_files: number;
  error_files: number;
  missing_files: number;
}

export interface ConsolidatedProject {
  project_key: string;
  project_name: string;
  project_code: string | null;
  scope_label: string;
  folder_ids: number[];
  folder_count: number;
  total_files: number;
  ready_files: number;
  online_only_files: number;
  error_files: number;
}

export interface ScanJobItem {
  id: number | null;
  folder_id: number | null;
  trigger_type: string;
  status: string;
  total_files: number;
  processed_files: number;
  skipped_files: number;
  new_files: number;
  updated_files: number;
  duplicate_files: number;
  online_only_files: number;
  error_files: number;
  started_at: string;
  finished_at: string | null;
  error_message: string | null;
}

export interface DashboardStatsResponse {
  total_docs: number;
  extracted_docs: number;
  needs_review_count: number;
  review_required_count: number;
  verified_count: number;
  error_count: number;
  unprocessed_count: number;
  ocr_done_docs: number;
  pdf_text_docs: number;
  pdf_scanned_docs: number;
  pdf_hybrid_docs: number;
  duplicate_docs: number;
  total_projects: number;
  total_folders: number;
  by_review_status: Record<string, number>;
  by_pdf_type: Record<string, number>;
  by_sync_state: Record<string, number>;
  by_doc_type: { label: string; count: number }[];
  by_project: { label: string; count: number }[];
  by_year: { label: string; count: number }[];
  recent_documents: DocumentItem[];
  recent_jobs: ScanJobItem[];
  consolidated_projects: ConsolidatedProject[];
}

export interface FilterOptionsResponse {
  doc_types: string[];
  issuers: string[];
  signers: string[];
  document_groups: string[];
  projects: { id: number; code: string; name: string; status: string; color_hex: string | null }[];
  folders: FolderSummary[];
}

export interface SearchHitItem {
  document: DocumentItem;
  project_name: string | null;
  snippet: string;
  matched_page: number;
}
