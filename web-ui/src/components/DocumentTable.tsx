import { ArrowDown, ArrowUp, AlertTriangle, FileSearch } from 'lucide-react';
import { formatDateVi, reviewStatusMeta } from '../lib/format';
import type { DocumentItem } from '../types/api';
import { StatusBadge } from './StatusBadge';

export type TableDensity = 'compact' | 'comfortable';

interface DocumentTableProps {
  documents: DocumentItem[];
  selectedDocId: number | null;
  onSelectDoc: (docId: number) => void;
  sortBy: string;
  sortDesc: boolean;
  onSortChange: (column: string) => void;
  density: TableDensity;
  loading: boolean;
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (nextPage: number) => void;
}

const COLUMNS: { key: string; label: string; sortable: boolean; className?: string }[] = [
  { key: 'doc_number', label: 'Số hiệu', sortable: true, className: 'whitespace-nowrap w-28' },
  { key: 'issue_date', label: 'Ngày BH', sortable: true, className: 'whitespace-nowrap w-24' },
  { key: 'doc_type', label: 'Loại VB', sortable: true, className: 'whitespace-nowrap w-24' },
  { key: 'summary', label: 'Trích yếu / Tên tệp', sortable: false },
  { key: 'project_id', label: 'Dự án', sortable: false, className: 'whitespace-nowrap max-w-[128px]' },
  { key: 'review_status', label: 'Trạng thái', sortable: true, className: 'whitespace-nowrap w-28' },
];

export function DocumentTable({
  documents,
  selectedDocId,
  onSelectDoc,
  sortBy,
  sortDesc,
  onSortChange,
  density,
  loading,
  page,
  pageSize,
  total,
  onPageChange,
}: DocumentTableProps) {
  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  const handleRowKeyDown = (e: React.KeyboardEvent<HTMLTableRowElement>, index: number) => {
    if (e.key === 'ArrowDown' && index < documents.length - 1) {
      e.preventDefault();
      onSelectDoc(documents[index + 1].id);
    } else if (e.key === 'ArrowUp' && index > 0) {
      e.preventDefault();
      onSelectDoc(documents[index - 1].id);
    }
  };

  return (
    <div className="flex flex-col border-b border-light-outline-variant bg-light-surface min-h-[220px] max-h-[44vh]">
      <div
        tabIndex={0}
        role="region"
        aria-labelledby="doc-table-caption"
        className="flex-1 overflow-auto scroll-region"
      >
        <table
          className={`w-full border-collapse text-left ${
            density === 'compact' ? 'density-compact' : 'density-comfortable'
          }`}
        >
          <caption id="doc-table-caption" className="visually-hidden">
            Danh sách văn bản PDF đã lập chỉ mục
          </caption>
          <thead className="bg-light-surface-container border-b border-light-outline-variant sticky top-0 z-10">
            <tr>
              {COLUMNS.map((col) => {
                const isActiveSort = sortBy === col.key;
                const ariaSort = col.sortable
                  ? isActiveSort
                    ? sortDesc
                      ? 'descending'
                      : 'ascending'
                    : 'none'
                  : undefined;

                return (
                  <th
                    key={col.key}
                    scope="col"
                    aria-sort={ariaSort}
                    className={`px-2.5 text-[12px] font-semibold text-light-on-surface-variant ${col.className || ''}`}
                  >
                    {col.sortable ? (
                      <button
                        type="button"
                        onClick={() => onSortChange(col.key)}
                        className={`inline-flex items-center gap-1 hover:text-light-on-surface ${
                          isActiveSort ? 'text-light-primary' : ''
                        }`}
                      >
                        <span>{col.label}</span>
                        {isActiveSort &&
                          (sortDesc ? (
                            <ArrowDown className="w-3.5 h-3.5" aria-hidden="true" />
                          ) : (
                            <ArrowUp className="w-3.5 h-3.5" aria-hidden="true" />
                          ))}
                      </button>
                    ) : (
                      <span>{col.label}</span>
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-light-outline-variant">
            {loading && documents.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-8 text-center text-[13px] text-light-on-surface-variant">
                  Đang tải danh sách văn bản...
                </td>
              </tr>
            ) : documents.length === 0 ? (
              <tr>
                <td colSpan={6} className="px-4 py-10 text-center">
                  <div className="flex flex-col items-center gap-2 text-light-on-surface-variant">
                    <FileSearch className="w-6 h-6 opacity-60" aria-hidden="true" />
                    <span className="text-[13px] font-medium text-light-on-surface">
                      Không có văn bản nào khớp bộ lọc hiện tại
                    </span>
                    <span className="text-[12px]">
                      Thử xóa bộ lọc hoặc quét thư mục PDF để lập chỉ mục mới.
                    </span>
                  </div>
                </td>
              </tr>
            ) : (
              documents.map((doc, idx) => {
                const selected = doc.id === selectedDocId;
                const statusInfo = reviewStatusMeta(doc.review_status);
                const hasWarnings = (doc.review_reasons?.length || 0) > 0;

                return (
                  <tr
                    key={doc.id}
                    tabIndex={0}
                    aria-selected={selected}
                    onClick={() => onSelectDoc(doc.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        onSelectDoc(doc.id);
                      } else {
                        handleRowKeyDown(e, idx);
                      }
                    }}
                    className={`cursor-pointer transition-colors duration-state-change ${
                      selected
                        ? 'bg-light-primary-container text-light-on-primary-container'
                        : 'hover:bg-light-surface-container-low text-light-on-surface'
                    }`}
                  >
                    <td className="px-2.5 font-mono text-[12px] font-medium tabular-nums whitespace-nowrap">
                      {doc.doc_number || (
                        <span className="text-light-on-surface-variant italic font-body">Chưa rõ</span>
                      )}
                    </td>
                    <td className="px-2.5 font-mono text-[12px] tabular-nums text-light-on-surface-variant whitespace-nowrap">
                      {formatDateVi(doc.issue_date)}
                    </td>
                    <td className="px-2.5 text-[12px] whitespace-nowrap">
                      {doc.doc_type || '—'}
                    </td>
                    <td className="px-2.5 text-[13px] min-w-[140px] max-w-[260px]">
                      <div className="flex items-center gap-1.5 min-w-0">
                        {hasWarnings && (
                          <AlertTriangle
                            className="w-3.5 h-3.5 text-warning shrink-0"
                            aria-label="Có cảnh báo kiểm duyệt"
                          />
                        )}
                        <span className="truncate font-medium">
                          {doc.summary || doc.file_name}
                        </span>
                      </div>
                      {doc.summary && (
                        <div className="text-[11px] font-mono text-light-on-surface-variant truncate">
                          {doc.file_name}
                        </div>
                      )}
                    </td>
                    <td className="px-2.5 text-[12px] text-light-on-surface-variant truncate max-w-[128px]">
                      {doc.project_name || '—'}
                    </td>
                    <td className="px-2.5 whitespace-nowrap">
                      <StatusBadge tone={statusInfo.tone}>{statusInfo.label}</StatusBadge>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>

      {/* Pagination Footer */}
      {total > pageSize && (
        <div className="px-3 py-1.5 border-t border-light-outline-variant bg-light-surface-container-low flex items-center justify-between text-[12px] text-light-on-surface-variant">
          <span className="font-mono tabular-nums">
            Trang {page} / {totalPages} ({total} tệp)
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => onPageChange(page - 1)}
              className="px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface disabled:opacity-45 hover:bg-light-surface-container"
            >
              Trước
            </button>
            <button
              type="button"
              disabled={page >= totalPages}
              onClick={() => onPageChange(page + 1)}
              className="px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface disabled:opacity-45 hover:bg-light-surface-container"
            >
              Sau
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
