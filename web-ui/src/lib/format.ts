export function formatDateVi(isoOrRaw: string | null | undefined): string {
  if (!isoOrRaw) return '—';
  const trimmed = isoOrRaw.trim();
  const isoMatch = /^(\d{4})-(\d{2})-(\d{2})/.exec(trimmed);
  if (isoMatch) {
    return `${isoMatch[3]}/${isoMatch[2]}/${isoMatch[1]}`;
  }
  return trimmed;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatPercent(score: number | null | undefined): string {
  if (score === null || score === undefined || Number.isNaN(score)) return '0%';
  const pct = score <= 1 ? Math.round(score * 100) : Math.round(score);
  return `${Math.max(0, Math.min(100, pct))}%`;
}

export type BadgeTone = 'verified' | 'warning' | 'danger' | 'neutral' | 'primary';

export function reviewStatusMeta(status: string | null | undefined): {
  label: string;
  tone: BadgeTone;
} {
  switch (status) {
    case 'HUMAN_VERIFIED':
      return { label: 'Đã duyệt', tone: 'verified' };
    case 'AUTO_VERIFIED':
      return { label: 'Đạt tự động', tone: 'verified' };
    case 'REVIEW_REQUIRED':
      return { label: 'Cần kiểm duyệt', tone: 'warning' };
    case 'NEEDS_REVIEW':
      return { label: 'Chờ kiểm duyệt', tone: 'warning' };
    case 'ERROR':
      return { label: 'Lỗi xử lý', tone: 'danger' };
    case 'SKIPPED_NON_TEXT':
      return { label: 'Tài liệu kỹ thuật', tone: 'neutral' };
    case 'IGNORED':
      return { label: 'Bỏ qua', tone: 'neutral' };
    default:
      return { label: status || 'Chưa rõ', tone: 'neutral' };
  }
}

export function pdfTypeLabel(pdfType: string | null | undefined): string {
  switch (pdfType) {
    case 'TEXT':
      return 'PDF Văn bản';
    case 'SCANNED':
      return 'PDF Scan';
    case 'HYBRID':
      return 'PDF Hỗn hợp';
    case 'ENCRYPTED':
      return 'Mã hóa';
    case 'CORRUPTED':
      return 'Lỗi tệp';
    default:
      return pdfType || 'Chưa rõ';
  }
}

export function syncStateMeta(state: string | null | undefined): {
  label: string;
  tone: BadgeTone;
} {
  switch (state) {
    case 'READY':
      return { label: 'Sẵn sàng', tone: 'verified' };
    case 'ONLINE_ONLY':
      return { label: 'Chỉ trên Cloud', tone: 'primary' };
    case 'SYNCING':
      return { label: 'Đang đồng bộ', tone: 'warning' };
    case 'LOCKED':
      return { label: 'Đang khóa', tone: 'warning' };
    case 'MISSING':
    case 'ERROR':
      return { label: 'Lỗi / Thiếu', tone: 'danger' };
    default:
      return { label: state || 'Không rõ', tone: 'neutral' };
  }
}

export const FIELD_LABELS_VI: Record<string, string> = {
  doc_number: 'Số hiệu',
  issue_date: 'Ngày ban hành',
  doc_type: 'Loại văn bản',
  issuer_name: 'Cơ quan ban hành',
  signer_name: 'Người ký',
  signer_title: 'Chức vụ',
  summary: 'Trích yếu',
  recipients_to: 'Nơi nhận',
  document_group: 'Nhóm hồ sơ',
  keywords: 'Từ khóa',
};
