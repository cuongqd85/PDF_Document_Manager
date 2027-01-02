import { CheckCircle2, Clock, FileCheck, FileWarning, FolderTree, ScanText } from 'lucide-react';
import { formatDateVi } from '../lib/format';
import type { DashboardStatsResponse } from '../types/api';
import { StatusBadge } from './StatusBadge';

interface OverviewPanelProps {
  stats: DashboardStatsResponse | null;
  loading: boolean;
  onOpenCatalog: () => void;
  onOpenReview: () => void;
  onSelectDoc: (docId: number) => void;
}

export function OverviewPanel({
  stats,
  loading,
  onOpenCatalog,
  onOpenReview,
  onSelectDoc,
}: OverviewPanelProps) {
  if (loading && !stats) {
    return (
      <div className="p-6 text-[13px] text-light-on-surface-variant">
        Đang tổng hợp số liệu từ cơ sở dữ liệu...
      </div>
    );
  }

  if (!stats) return null;

  const kpis = [
    {
      label: 'Tổng số văn bản',
      value: stats.total_docs,
      sub: `${stats.total_projects} dự án · ${stats.total_folders} thư mục`,
      icon: FileCheck,
      tone: 'text-light-primary bg-light-primary-container',
      onClick: onOpenCatalog,
    },
    {
      label: 'Đã kiểm duyệt',
      value: stats.verified_count,
      sub: `${stats.extracted_docs} tệp đã trích xuất`,
      icon: CheckCircle2,
      tone: 'text-verified bg-verified-container',
      onClick: onOpenCatalog,
    },
    {
      label: 'Chờ kiểm duyệt',
      value: stats.needs_review_count,
      sub: `${stats.review_required_count} cần ưu tiên`,
      icon: Clock,
      tone: 'text-warning bg-warning-container',
      onClick: onOpenReview,
    },
    {
      label: 'Đã OCR / Scan',
      value: stats.ocr_done_docs,
      sub: `${stats.pdf_scanned_docs} PDF scan · ${stats.error_count} lỗi`,
      icon: ScanText,
      tone: 'text-light-secondary bg-light-surface-container',
      onClick: onOpenCatalog,
    },
  ];

  const maxDocType = Math.max(1, ...stats.by_doc_type.map((d) => d.count));

  return (
    <div className="flex-1 overflow-y-auto scroll-region p-5 flex flex-col gap-6 bg-light-surface-container-low">
      {/* KPI Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
        {kpis.map((k) => {
          const Icon = k.icon;
          return (
            <button
              key={k.label}
              type="button"
              onClick={k.onClick}
              className="p-4 rounded-md bg-light-surface border border-light-outline-variant text-left hover:border-light-primary transition-colors duration-state-change flex items-start justify-between gap-3"
            >
              <div>
                <div className="text-[12px] font-medium text-light-on-surface-variant">{k.label}</div>
                <div className="mt-1 font-mono text-[22px] font-semibold text-light-on-surface tabular-nums">
                  {k.value}
                </div>
                <div className="mt-1 text-[11px] text-light-on-surface-variant">{k.sub}</div>
              </div>
              <div className={`w-9 h-9 rounded-md flex items-center justify-center shrink-0 ${k.tone}`}>
                <Icon className="w-4 h-4" aria-hidden="true" />
              </div>
            </button>
          );
        })}
      </div>

      {/* Breakdown + Recent Documents */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <section className="p-4 rounded-md bg-light-surface border border-light-outline-variant flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <h2 className="font-headline text-[14px] font-semibold text-light-on-surface flex items-center gap-1.5">
              <FolderTree className="w-4 h-4 text-light-primary" aria-hidden="true" />
              <span>Phân bố theo loại văn bản</span>
            </h2>
            <span className="font-mono text-[11px] text-light-on-surface-variant tabular-nums">
              Top {Math.min(8, stats.by_doc_type.length)}
            </span>
          </div>
          {stats.by_doc_type.length === 0 ? (
            <p className="text-[12px] text-light-on-surface-variant py-4">
              Chưa có dữ liệu phân loại văn bản.
            </p>
          ) : (
            <div className="flex flex-col gap-2">
              {stats.by_doc_type.slice(0, 8).map((row) => (
                <div key={row.label} className="flex flex-col gap-1">
                  <div className="flex items-center justify-between text-[12px]">
                    <span className="truncate font-medium text-light-on-surface">{row.label}</span>
                    <span className="font-mono tabular-nums text-light-on-surface-variant">{row.count}</span>
                  </div>
                  <div className="h-1.5 rounded-full bg-light-surface-container overflow-hidden">
                    <div
                      className="h-full rounded-full bg-light-primary"
                      style={{ width: `${Math.round((row.count / maxDocType) * 100)}%` }}
                    />
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="p-4 rounded-md bg-light-surface border border-light-outline-variant flex flex-col gap-3">
          <div className="flex items-center justify-between">
            <h2 className="font-headline text-[14px] font-semibold text-light-on-surface flex items-center gap-1.5">
              <FileWarning className="w-4 h-4 text-warning" aria-hidden="true" />
              <span>Văn bản cập nhật gần đây</span>
            </h2>
            <button
              type="button"
              onClick={onOpenCatalog}
              className="text-[12px] font-medium text-light-primary hover:underline"
            >
              Xem tất cả
            </button>
          </div>
          {stats.recent_documents.length === 0 ? (
            <p className="text-[12px] text-light-on-surface-variant py-4">
              Chưa có văn bản nào trong kho.
            </p>
          ) : (
            <ul className="divide-y divide-light-outline-variant">
              {stats.recent_documents.slice(0, 6).map((d) => (
                <li key={d.id}>
                  <button
                    type="button"
                    onClick={() => {
                      onSelectDoc(d.id);
                      onOpenCatalog();
                    }}
                    className="w-full py-2 text-left flex items-center justify-between gap-2 hover:bg-light-surface-container-low px-1 rounded"
                  >
                    <div className="min-w-0">
                      <div className="text-[13px] font-medium text-light-on-surface truncate">
                        {d.summary || d.file_name}
                      </div>
                      <div className="text-[11px] font-mono text-light-on-surface-variant">
                        {d.doc_number || 'Chưa rõ số'} · {formatDateVi(d.issue_date)}
                      </div>
                    </div>
                    <StatusBadge tone={d.needs_ocr ? 'warning' : 'verified'}>
                      {d.pdf_type}
                    </StatusBadge>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}
