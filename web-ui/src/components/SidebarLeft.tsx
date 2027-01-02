import { useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Folder,
  FolderOpen,
  FolderSync,
  LayoutDashboard,
  PanelLeftClose,
  CheckSquare,
  SlidersHorizontal,
  X,
} from 'lucide-react';
import type { ConsolidatedProject, FolderSummary } from '../types/api';

export type NavView = 'overview' | 'catalog' | 'review' | 'folders';

interface SidebarLeftProps {
  activeView: NavView;
  onSelectView: (view: NavView) => void;
  totalDocs: number;
  needsReviewCount: number;
  projects: ConsolidatedProject[];
  folders: FolderSummary[];
  selectedFolderIds: number[];
  onSelectFolderScope: (folderIds: number[], label: string | null) => void;
  docTypes: string[];
  selectedDocType: string;
  onChangeDocType: (v: string) => void;
  selectedReviewStatus: string;
  onChangeReviewStatus: (v: string) => void;
  selectedPdfType: string;
  onChangePdfType: (v: string) => void;
  hasWarningsOnly: boolean;
  onToggleWarningsOnly: (v: boolean) => void;
  onCollapseDesktop: () => void;
  mobileOpen: boolean;
  onCloseMobile: () => void;
}

export function SidebarLeft({
  activeView,
  onSelectView,
  totalDocs,
  needsReviewCount,
  projects,
  folders,
  selectedFolderIds,
  onSelectFolderScope,
  docTypes,
  selectedDocType,
  onChangeDocType,
  selectedReviewStatus,
  onChangeReviewStatus,
  selectedPdfType,
  onChangePdfType,
  hasWarningsOnly,
  onToggleWarningsOnly,
  onCollapseDesktop,
  mobileOpen,
  onCloseMobile,
}: SidebarLeftProps) {
  const [treeOpen, setTreeOpen] = useState(true);
  const [expandedProjects, setExpandedProjects] = useState<Record<string, boolean>>({});

  const toggleProj = (key: string) => {
    setExpandedProjects((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const isAllScope = selectedFolderIds.length === 0;

  const content = (
    <div className="flex h-full flex-col bg-light-surface-container-low text-light-on-surface">
      {/* Header & KPI Pill */}
      <div className="px-3 py-3 border-b border-light-outline-variant flex items-center justify-between gap-2 bg-light-surface">
        <div className="flex items-center gap-2 min-w-0">
          <div className="w-7 h-7 rounded-md bg-light-primary text-light-on-primary flex items-center justify-center shrink-0">
            <FileText className="w-4 h-4" aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <div className="font-headline text-[13px] font-semibold leading-tight text-light-on-surface">
              PDF Document Manager
            </div>
            <div className="mt-1 flex items-center gap-1.5">
              <span className="inline-flex items-center px-2 py-0.5 rounded-full bg-light-primary-container text-light-on-primary-container font-mono text-[11px] font-medium tabular-nums">
                {totalDocs} tệp · {needsReviewCount} chờ
              </span>
            </div>
          </div>
        </div>
        <button
          type="button"
          onClick={mobileOpen ? onCloseMobile : onCollapseDesktop}
          aria-label={mobileOpen ? 'Đóng menu điều hướng' : 'Thu gọn thanh bên trái'}
          className="inline-flex items-center justify-center w-8 h-8 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container hover:text-light-on-surface shrink-0 transition-colors duration-state-change"
        >
          {mobileOpen ? (
            <X className="w-4 h-4" aria-hidden="true" />
          ) : (
            <PanelLeftClose className="w-4 h-4" aria-hidden="true" />
          )}
        </button>
      </div>

      {/* Scrollable Navigation + Tree + Filters */}
      <div className="flex-1 overflow-y-auto scroll-region px-3 py-4 flex flex-col gap-5">
        {/* Main Navigation */}
        <nav aria-label="Điều hướng chính" className="flex flex-col gap-1">
          <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-light-on-surface-variant">
            Không gian làm việc
          </div>
          {[
            { id: 'overview' as const, label: 'Tổng quan', icon: LayoutDashboard, badge: null },
            { id: 'catalog' as const, label: 'Kho văn bản', icon: FileText, badge: totalDocs },
            {
              id: 'review' as const,
              label: 'Hàng đợi kiểm duyệt',
              icon: CheckSquare,
              badge: needsReviewCount,
              warn: needsReviewCount > 0,
            },
            { id: 'folders' as const, label: 'Thư mục quét', icon: FolderSync, badge: folders.length },
          ].map((item) => {
            const Icon = item.icon;
            const active = activeView === item.id;
            return (
              <button
                key={item.id}
                type="button"
                aria-current={active ? 'page' : undefined}
                onClick={() => {
                  onSelectView(item.id);
                  if (mobileOpen) onCloseMobile();
                }}
                className={`w-full flex items-center justify-between px-2.5 py-2 rounded text-[13px] font-medium transition-colors duration-state-change ${
                  active
                    ? 'bg-light-primary-container text-light-on-primary-container'
                    : 'text-light-on-surface-variant hover:bg-light-surface-container hover:text-light-on-surface'
                }`}
              >
                <span className="flex items-center gap-2 min-w-0">
                  <Icon className="w-4 h-4 shrink-0" aria-hidden="true" />
                  <span className="truncate">{item.label}</span>
                </span>
                {item.badge !== null && (
                  <span
                    className={`px-2 py-0.5 rounded-full font-mono text-[11px] tabular-nums ${
                      item.warn
                        ? 'bg-warning-container text-on-warning-container'
                        : active
                          ? 'bg-light-surface text-light-on-primary-container'
                          : 'bg-light-surface-container text-light-on-surface-variant'
                    }`}
                  >
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Project & Watched Folder Tree */}
        <section aria-label="Dự án và thư mục quét" className="flex flex-col gap-1.5 border-t border-light-outline-variant pt-4">
          <button
            type="button"
            aria-expanded={treeOpen}
            onClick={() => setTreeOpen((v) => !v)}
            className="flex items-center justify-between px-2 py-1 text-left text-[11px] font-semibold uppercase tracking-wider text-light-on-surface-variant hover:text-light-on-surface"
          >
            <span>Dự án &amp; Thư mục</span>
            {treeOpen ? (
              <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
            ) : (
              <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
            )}
          </button>

          {treeOpen && (
            <div className="flex flex-col gap-1">
              <button
                type="button"
                onClick={() => onSelectFolderScope([], null)}
                className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded text-[12px] text-left transition-colors duration-state-change ${
                  isAllScope
                    ? 'bg-light-surface border border-light-outline-variant text-light-primary font-semibold'
                    : 'text-light-on-surface-variant hover:bg-light-surface-container hover:text-light-on-surface'
                }`}
              >
                <span className="flex items-center gap-1.5 truncate">
                  <FolderOpen className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
                  <span className="truncate">Tất cả thư mục</span>
                </span>
                <span className="font-mono text-[11px] tabular-nums">{totalDocs}</span>
              </button>

              {projects.map((proj) => {
                const isProjSelected =
                  proj.folder_ids.length > 0 &&
                  proj.folder_ids.length === selectedFolderIds.length &&
                  proj.folder_ids.every((id) => selectedFolderIds.includes(id));
                const projFolders = folders.filter((f) => proj.folder_ids.includes(f.id));
                const isExpanded = Boolean(expandedProjects[proj.project_key]);

                return (
                  <div key={proj.project_key} className="flex flex-col gap-0.5">
                    <div className="flex items-center gap-0.5">
                      {projFolders.length > 1 ? (
                        <button
                          type="button"
                          aria-label={`Mở rộng ${proj.project_name}`}
                          aria-expanded={isExpanded}
                          onClick={() => toggleProj(proj.project_key)}
                          className="p-1 rounded text-light-on-surface-variant hover:bg-light-surface-container"
                        >
                          {isExpanded ? (
                            <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                          ) : (
                            <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
                          )}
                        </button>
                      ) : (
                        <span className="w-5 shrink-0" />
                      )}
                      <button
                        type="button"
                        onClick={() => onSelectFolderScope(proj.folder_ids, proj.project_name)}
                        className={`flex-1 min-w-0 flex items-center justify-between px-2 py-1.5 rounded text-[12px] text-left transition-colors duration-state-change ${
                          isProjSelected
                            ? 'bg-light-surface border border-light-outline-variant text-light-primary font-semibold'
                            : 'text-light-on-surface hover:bg-light-surface-container'
                        }`}
                      >
                        <span className="flex items-center gap-1.5 min-w-0">
                          <Folder className="w-3.5 h-3.5 text-light-primary shrink-0" aria-hidden="true" />
                          <span className="truncate">{proj.project_name}</span>
                        </span>
                        <span className="font-mono text-[11px] text-light-on-surface-variant tabular-nums ml-1">
                          {proj.total_files}
                        </span>
                      </button>
                    </div>

                    {isExpanded && projFolders.length > 1 && (
                      <div className="ml-5 pl-2 border-l border-light-outline-variant flex flex-col gap-0.5">
                        {projFolders.map((fld) => {
                          const fldSelected =
                            selectedFolderIds.length === 1 && selectedFolderIds[0] === fld.id;
                          return (
                            <button
                              key={fld.id}
                              type="button"
                              onClick={() =>
                                onSelectFolderScope([fld.id], fld.display_name || fld.project_name)
                              }
                              className={`w-full flex items-center justify-between px-2 py-1 rounded text-[12px] text-left ${
                                fldSelected
                                  ? 'bg-light-primary-container text-light-on-primary-container font-medium'
                                  : 'text-light-on-surface-variant hover:bg-light-surface-container'
                              }`}
                            >
                              <span className="truncate">{fld.display_name || fld.path}</span>
                              <span className="font-mono text-[11px] tabular-nums ml-1">
                                {fld.total_files}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}

              {projects.length === 0 && (
                <p className="px-2.5 py-2 text-[12px] text-light-on-surface-variant">
                  Chưa có thư mục quét nào. Chọn tab <strong>Thư mục quét</strong> để thêm.
                </p>
              )}
            </div>
          )}
        </section>

        {/* Compact Metadata Filters */}
        <section aria-label="Bộ lọc nhanh" className="flex flex-col gap-3 border-t border-light-outline-variant pt-4">
          <div className="px-2 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-light-on-surface-variant">
            <SlidersHorizontal className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Bộ lọc nhanh</span>
          </div>

          <div className="px-2 flex flex-col gap-1">
            <label htmlFor="filter-doc-type" className="text-[12px] font-medium text-light-on-surface">
              Loại văn bản
            </label>
            <select
              id="filter-doc-type"
              value={selectedDocType}
              onChange={(e) => onChangeDocType(e.target.value)}
              className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[12px] text-light-on-surface"
            >
              <option value="">Tất cả loại văn bản</option>
              {docTypes.map((dt) => (
                <option key={dt} value={dt}>
                  {dt}
                </option>
              ))}
            </select>
          </div>

          <div className="px-2 flex flex-col gap-1">
            <label htmlFor="filter-review-status" className="text-[12px] font-medium text-light-on-surface">
              Trạng thái kiểm duyệt
            </label>
            <select
              id="filter-review-status"
              value={selectedReviewStatus}
              onChange={(e) => onChangeReviewStatus(e.target.value)}
              className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[12px] text-light-on-surface"
            >
              <option value="">Tất cả trạng thái</option>
              <option value="HUMAN_VERIFIED">Đã duyệt (Thủ công)</option>
              <option value="AUTO_VERIFIED">Đạt tự động</option>
              <option value="REVIEW_REQUIRED">Cần kiểm duyệt</option>
              <option value="NEEDS_REVIEW">Chờ kiểm duyệt</option>
              <option value="ERROR">Lỗi xử lý</option>
              <option value="SKIPPED_NON_TEXT">Tài liệu kỹ thuật</option>
            </select>
          </div>

          <div className="px-2 flex flex-col gap-1">
            <label htmlFor="filter-pdf-type" className="text-[12px] font-medium text-light-on-surface">
              Loại PDF / OCR
            </label>
            <select
              id="filter-pdf-type"
              value={selectedPdfType}
              onChange={(e) => onChangePdfType(e.target.value)}
              className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[12px] text-light-on-surface"
            >
              <option value="">Tất cả định dạng PDF</option>
              <option value="TEXT">PDF Văn bản (Text)</option>
              <option value="SCANNED">PDF Scan (Ảnh)</option>
              <option value="HYBRID">PDF Hỗn hợp</option>
              <option value="ENCRYPTED">PDF Mã hóa</option>
              <option value="CORRUPTED">PDF Lỗi</option>
            </select>
          </div>

          <label className="px-2 flex items-center gap-2 text-[12px] text-light-on-surface cursor-pointer select-none">
            <input
              type="checkbox"
              checked={hasWarningsOnly}
              onChange={(e) => onToggleWarningsOnly(e.target.checked)}
              className="w-4 h-4 rounded-sm border-light-outline text-light-primary"
            />
            <span>Chỉ hiện tệp có cảnh báo</span>
          </label>
        </section>
      </div>
    </div>
  );

  return (
    <>
      <aside
        aria-label="Điều hướng và bộ lọc văn bản"
        className="hidden lg:flex flex-col w-[264px] shrink-0 border-r border-light-outline-variant h-full"
      >
        {content}
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-slate-900/35"
            aria-hidden="true"
            onClick={onCloseMobile}
          />
          <aside
            aria-label="Menu điều hướng di động"
            className="relative z-50 w-[280px] max-w-[85vw] h-full border-r border-light-outline-variant bg-light-surface-container-low shadow-lg"
          >
            {content}
          </aside>
        </div>
      )}
    </>
  );
}
