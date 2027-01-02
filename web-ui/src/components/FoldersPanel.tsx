import { Cloud, FolderPlus, HardDrive, RefreshCw } from 'lucide-react';
import { formatDateVi } from '../lib/format';
import type { FolderSummary, ScanJobItem } from '../types/api';
import { StatusBadge } from './StatusBadge';

interface FoldersPanelProps {
  folders: FolderSummary[];
  jobs: ScanJobItem[];
  onOpenAddModal: () => void;
  onScanFolder: (folderId: number) => void;
  onSelectFolderScope: (folderId: number, label: string) => void;
  scanning: boolean;
}

export function FoldersPanel({
  folders,
  jobs,
  onOpenAddModal,
  onScanFolder,
  onSelectFolderScope,
  scanning,
}: FoldersPanelProps) {
  return (
    <div className="flex-1 overflow-y-auto scroll-region p-5 flex flex-col gap-5 bg-light-surface-container-low">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-headline text-[16px] font-semibold text-light-on-surface">
            Thư mục theo dõi &amp; Google Drive
          </h2>
          <p className="text-[12px] text-light-on-surface-variant">
            Quản lý các thư mục cục bộ hoặc Google Drive được lập chỉ mục vào kho PDF.
          </p>
        </div>
        <button
          type="button"
          onClick={onOpenAddModal}
          className="inline-flex items-center gap-1.5 px-3 py-2 rounded bg-light-primary text-light-on-primary text-[13px] font-medium hover:opacity-90"
        >
          <FolderPlus className="w-4 h-4" aria-hidden="true" />
          <span>Thêm thư mục quét</span>
        </button>
      </div>

      {/* Folder Cards */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        {folders.map((f) => (
          <article
            key={f.id}
            className="p-4 rounded-md bg-light-surface border border-light-outline-variant flex flex-col gap-3"
          >
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-1.5">
                  {f.is_google_drive ? (
                    <Cloud className="w-4 h-4 text-light-primary shrink-0" aria-hidden="true" />
                  ) : (
                    <HardDrive className="w-4 h-4 text-light-on-surface-variant shrink-0" aria-hidden="true" />
                  )}
                  <h3 className="font-headline text-[14px] font-semibold text-light-on-surface truncate">
                    {f.effective_label}
                  </h3>
                </div>
                <p className="mt-0.5 font-mono text-[11px] text-light-on-surface-variant break-all">
                  {f.path}
                </p>
              </div>
              <StatusBadge tone={f.is_active ? 'verified' : 'neutral'}>
                {f.is_active ? 'Đang bật' : 'Tạm tắt'}
              </StatusBadge>
            </div>

            <div className="grid grid-cols-4 gap-2 text-center bg-light-surface-container-low rounded p-2 font-mono text-[11px] tabular-nums">
              <div>
                <div className="text-light-on-surface-variant">Tổng</div>
                <div className="font-semibold text-light-on-surface">{f.total_files}</div>
              </div>
              <div>
                <div className="text-light-on-surface-variant">Sẵn sàng</div>
                <div className="font-semibold text-verified">{f.ready_files}</div>
              </div>
              <div>
                <div className="text-light-on-surface-variant">Cloud</div>
                <div className="font-semibold text-light-primary">{f.online_only_files}</div>
              </div>
              <div>
                <div className="text-light-on-surface-variant">Lỗi</div>
                <div className="font-semibold text-danger">{f.error_files + f.missing_files}</div>
              </div>
            </div>

            <div className="flex items-center justify-between gap-2 pt-1">
              <span className="text-[11px] text-light-on-surface-variant font-mono">
                Quét gần nhất: {formatDateVi(f.last_scanned_at)}
              </span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => onSelectFolderScope(f.id, f.project_name)}
                  className="px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium hover:bg-light-surface-container"
                >
                  Xem văn bản
                </button>
                <button
                  type="button"
                  disabled={scanning}
                  onClick={() => onScanFolder(f.id)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-light-primary-container text-light-on-primary-container text-[12px] font-medium hover:opacity-90 disabled:opacity-50"
                >
                  <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
                  <span>Quét lại</span>
                </button>
              </div>
            </div>
          </article>
        ))}

        {folders.length === 0 && (
          <div className="col-span-full p-8 rounded-md bg-light-surface border border-light-outline-variant text-center text-[13px] text-light-on-surface-variant">
            Chưa có thư mục nào được theo dõi. Nhấn &ldquo;Thêm thư mục quét&rdquo; để bắt đầu.
          </div>
        )}
      </div>

      {/* Recent Scan Jobs */}
      {jobs.length > 0 && (
        <section className="p-4 rounded-md bg-light-surface border border-light-outline-variant">
          <h3 className="font-headline text-[14px] font-semibold text-light-on-surface mb-3">
            Lịch sử quét thư mục gần đây
          </h3>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[12px]">
              <thead className="border-b border-light-outline-variant text-light-on-surface-variant">
                <tr>
                  <th scope="col" className="py-1.5 pr-3">ID</th>
                  <th scope="col" className="py-1.5 pr-3">Nguồn</th>
                  <th scope="col" className="py-1.5 pr-3">Trạng thái</th>
                  <th scope="col" className="py-1.5 pr-3">Tổng / Mới / Cập nhật</th>
                  <th scope="col" className="py-1.5">Thời gian</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-light-outline-variant font-mono tabular-nums">
                {jobs.slice(0, 8).map((j, idx) => (
                  <tr key={j.id ?? idx}>
                    <td className="py-1.5 pr-3">#{j.id}</td>
                    <td className="py-1.5 pr-3 font-body">{j.trigger_type}</td>
                    <td className="py-1.5 pr-3">
                      <StatusBadge
                        tone={
                          j.status === 'COMPLETED'
                            ? 'verified'
                            : j.status === 'FAILED'
                              ? 'danger'
                              : 'warning'
                        }
                      >
                        {j.status}
                      </StatusBadge>
                    </td>
                    <td className="py-1.5 pr-3">
                      {j.total_files} / +{j.new_files} / ~{j.updated_files}
                    </td>
                    <td className="py-1.5">{formatDateVi(j.started_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
