import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  FileSpreadsheet,
  FolderSync,
  Info,
  Menu,
  PanelLeftOpen,
  PanelRightOpen,
  Search,
  Sparkles,
  X,
} from 'lucide-react';
import { AddFolderDialog } from './components/AddFolderDialog';
import { DocumentTable, type TableDensity } from './components/DocumentTable';
import { FoldersPanel } from './components/FoldersPanel';
import { InspectorRight } from './components/InspectorRight';
import { OverviewPanel } from './components/OverviewPanel';
import { PdfPreviewPane } from './components/PdfPreviewPane';
import { SidebarLeft, type NavView } from './components/SidebarLeft';
import { api } from './lib/api';
import type {
  ConsolidatedProject,
  DashboardStatsResponse,
  DocumentDetailResponse,
  DocumentItem,
  FilterOptionsResponse,
  FolderSummary,
  HealthResponse,
  ScanJobItem,
  SearchHitItem,
} from './types/api';

export default function App() {
  const [activeView, setActiveView] = useState<NavView>('catalog');
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [stats, setStats] = useState<DashboardStatsResponse | null>(null);
  const [filters, setFilters] = useState<FilterOptionsResponse | null>(null);
  const [folders, setFolders] = useState<FolderSummary[]>([]);
  const [projects, setProjects] = useState<ConsolidatedProject[]>([]);
  const [jobs, setJobs] = useState<ScanJobItem[]>([]);

  // Layout & Responsive Panel States
  const [leftCollapsed, setLeftCollapsed] = useState(false);
  const [rightCollapsed, setRightCollapsed] = useState(false);
  const [mobileLeftOpen, setMobileLeftOpen] = useState(false);
  const [drawerRightOpen, setDrawerRightOpen] = useState(false);
  const [addFolderOpen, setAddFolderOpen] = useState(false);
  const [density, setDensity] = useState<TableDensity>('compact');

  // Filter & Search States
  const [selectedFolderIds, setSelectedFolderIds] = useState<number[]>([]);
  const [selectedScopeLabel, setSelectedScopeLabel] = useState<string | null>(null);
  const [selectedDocType, setSelectedDocType] = useState('');
  const [selectedReviewStatus, setSelectedReviewStatus] = useState('');
  const [selectedPdfType, setSelectedPdfType] = useState('');
  const [hasWarningsOnly, setHasWarningsOnly] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [ftsMode, setFtsMode] = useState(false);
  const [ftsHits, setFtsHits] = useState<SearchHitItem[] | null>(null);

  // Table & Document Selection
  const [documents, setDocuments] = useState<DocumentItem[]>([]);
  const [totalDocsFiltered, setTotalDocsFiltered] = useState(0);
  const [page, setPage] = useState(1);
  const pageSize = 50;
  const [sortBy, setSortBy] = useState('issue_date');
  const [sortDesc, setSortDesc] = useState(true);
  const [loadingDocs, setLoadingDocs] = useState(false);

  const [selectedDocId, setSelectedDocId] = useState<number | null>(null);
  const [detail, setDetail] = useState<DocumentDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [previewPage, setPreviewPage] = useState(1);

  // Actions & Toast
  const [scanning, setScanning] = useState(false);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const notify = useCallback((msg: string) => {
    setToastMsg(msg);
  }, []);

  useEffect(() => {
    if (!toastMsg) return;
    const timer = window.setTimeout(() => setToastMsg(null), 4500);
    return () => window.clearTimeout(timer);
  }, [toastMsg]);

  // Debounce search input
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setPage(1);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadWorkspaceMeta = useCallback(async () => {
    try {
      const [h, st, flt, fldRes, jobRes] = await Promise.all([
        api.getHealth(),
        api.getStats(selectedFolderIds.length > 0 ? selectedFolderIds : undefined),
        api.getFilters(),
        api.getFolders(),
        api.getJobs(),
      ]);
      setHealth(h);
      setStats(st);
      setFilters(flt);
      setFolders(fldRes.folders);
      setProjects(fldRes.consolidated_projects);
      setJobs(jobRes.jobs);
    } catch (err) {
      notify(
        err instanceof Error
          ? err.message
          : 'Không kết nối được API cục bộ (127.0.0.1:8765).',
      );
    }
  }, [selectedFolderIds, notify]);

  useEffect(() => {
    void loadWorkspaceMeta();
  }, [loadWorkspaceMeta]);

  const loadDocuments = useCallback(async () => {
    if (ftsMode && debouncedSearch) {
      setLoadingDocs(true);
      try {
        const res = await api.searchFts(debouncedSearch, 'ALL', 80);
        setFtsHits(res.items);
        const mapped = res.items.map((h) => h.document);
        setDocuments(mapped);
        setTotalDocsFiltered(mapped.length);
        if (mapped.length > 0 && !mapped.some((d) => d.id === selectedDocId)) {
          setSelectedDocId(mapped[0].id);
          setPreviewPage(res.items[0].matched_page || 1);
        }
      } catch (err) {
        notify(err instanceof Error ? err.message : 'Lỗi tìm kiếm toàn văn.');
      } finally {
        setLoadingDocs(false);
      }
      return;
    }

    setFtsHits(null);
    setLoadingDocs(true);
    try {
      const reviewStatuses =
        activeView === 'review' && !selectedReviewStatus
          ? ['REVIEW_REQUIRED', 'NEEDS_REVIEW', 'ERROR']
          : undefined;

      const res = await api.listDocuments({
        page,
        page_size: pageSize,
        sort_by: sortBy,
        sort_desc: sortDesc,
        folder_ids: selectedFolderIds,
        doc_type: selectedDocType || null,
        review_status: selectedReviewStatus || null,
        review_statuses: reviewStatuses,
        pdf_type: selectedPdfType || null,
        quick_search: debouncedSearch || null,
        has_warnings_only: hasWarningsOnly,
      });
      setDocuments(res.items);
      setTotalDocsFiltered(res.total);
      if (res.items.length > 0 && !res.items.some((d) => d.id === selectedDocId)) {
        setSelectedDocId(res.items[0].id);
        setPreviewPage(1);
      } else if (res.items.length === 0) {
        setSelectedDocId(null);
        setDetail(null);
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Không tải được danh sách văn bản.');
    } finally {
      setLoadingDocs(false);
    }
  }, [
    ftsMode,
    debouncedSearch,
    activeView,
    page,
    sortBy,
    sortDesc,
    selectedFolderIds,
    selectedDocType,
    selectedReviewStatus,
    selectedPdfType,
    hasWarningsOnly,
    selectedDocId,
    notify,
  ]);

  useEffect(() => {
    void loadDocuments();
  }, [loadDocuments]);

  useEffect(() => {
    if (!selectedDocId) {
      setDetail(null);
      return;
    }
    let cancelled = false;
    setLoadingDetail(true);
    api
      .getDocumentDetail(selectedDocId)
      .then((res) => {
        if (!cancelled) {
          setDetail(res);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          notify(err instanceof Error ? err.message : 'Không tải được chi tiết văn bản.');
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingDetail(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedDocId, notify]);

  const selectedDoc = useMemo(() => {
    if (detail?.document && detail.document.id === selectedDocId) {
      return detail.document;
    }
    return documents.find((d) => d.id === selectedDocId) || null;
  }, [detail, documents, selectedDocId]);

  const handleSortChange = (col: string) => {
    if (sortBy === col) {
      setSortDesc((v) => !v);
    } else {
      setSortBy(col);
      setSortDesc(true);
    }
    setPage(1);
  };

  const resetAllFilters = () => {
    setSelectedFolderIds([]);
    setSelectedScopeLabel(null);
    setSelectedDocType('');
    setSelectedReviewStatus('');
    setSelectedPdfType('');
    setHasWarningsOnly(false);
    setSearchInput('');
    setDebouncedSearch('');
    setFtsMode(false);
    setPage(1);
  };

  const pollTask = async (taskId: string) => {
    setScanning(true);
    for (let i = 0; i < 60; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        const t = await api.getTask(taskId);
        if (t.status === 'COMPLETED') {
          notify(t.message);
          setScanning(false);
          await loadWorkspaceMeta();
          await loadDocuments();
          return;
        }
        if (t.status === 'FAILED') {
          notify(t.message || 'Quét thư mục gặp lỗi.');
          setScanning(false);
          return;
        }
      } catch {
        break;
      }
    }
    setScanning(false);
  };

  const handleScanAll = async () => {
    try {
      const res = await api.scanAll();
      notify(res.message);
      if (res.task_id) {
        void pollTask(res.task_id);
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Không khởi chạy được quét thư mục.');
    }
  };

  const handleScanFolder = async (folderId: number) => {
    try {
      const res = await api.scanFolder(folderId);
      notify(res.message);
      if (res.task_id) {
        void pollTask(res.task_id);
      }
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Không quét được thư mục.');
    }
  };

  const handleExportExcel = async () => {
    try {
      await api.exportExcel({
        export_all: false,
        folder_id: selectedFolderIds.length === 1 ? selectedFolderIds[0] : null,
        doc_type: selectedDocType || null,
        review_status: selectedReviewStatus || null,
        quick_search: debouncedSearch || null,
      });
      notify('Đã xuất danh mục văn bản ra tệp Excel (.xlsx).');
    } catch (err) {
      notify(err instanceof Error ? err.message : 'Không xuất được tệp Excel.');
    }
  };

  const handleDetailUpdated = (next: DocumentDetailResponse) => {
    setDetail(next);
    setDocuments((prev) =>
      prev.map((item) => (item.id === next.document.id ? next.document : item)),
    );
    void loadWorkspaceMeta();
  };

  const activeChips: { label: string; onClear: () => void }[] = [];
  if (selectedScopeLabel) {
    activeChips.push({
      label: `Phạm vi: ${selectedScopeLabel}`,
      onClear: () => {
        setSelectedFolderIds([]);
        setSelectedScopeLabel(null);
      },
    });
  }
  if (selectedDocType) {
    activeChips.push({
      label: `Loại: ${selectedDocType}`,
      onClear: () => setSelectedDocType(''),
    });
  }
  if (selectedReviewStatus) {
    activeChips.push({
      label: `Trạng thái: ${selectedReviewStatus}`,
      onClear: () => setSelectedReviewStatus(''),
    });
  }
  if (selectedPdfType) {
    activeChips.push({
      label: `PDF: ${selectedPdfType}`,
      onClear: () => setSelectedPdfType(''),
    });
  }
  if (hasWarningsOnly) {
    activeChips.push({
      label: 'Có cảnh báo',
      onClear: () => setHasWarningsOnly(false),
    });
  }

  return (
    <div className="h-dvh w-full flex flex-col lg:flex-row bg-light-background overflow-hidden">
      <a
        href="#main-workspace"
        className="visually-hidden focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-3 focus:py-2 focus:rounded focus:bg-light-primary focus:text-light-on-primary"
      >
        Bỏ qua điều hướng tới nội dung chính
      </a>

      {/* Mobile / Tablet Top Bar */}
      <div className="flex lg:hidden items-center justify-between px-4 py-2.5 bg-light-surface border-b border-light-outline-variant shrink-0">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setMobileLeftOpen(true)}
            aria-label="Mở menu điều hướng"
            className="inline-flex items-center justify-center w-8 h-8 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant"
          >
            <Menu className="w-4 h-4" aria-hidden="true" />
          </button>
          <span className="font-headline text-[14px] font-semibold">PDF Document Manager</span>
        </div>
        <button
          type="button"
          onClick={() => setDrawerRightOpen(true)}
          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium"
        >
          <Info className="w-3.5 h-3.5" aria-hidden="true" />
          <span>Chi tiết</span>
        </button>
      </div>

      {/* 1. LEFT SIDEBAR */}
      {!leftCollapsed && (
        <SidebarLeft
          activeView={activeView}
          onSelectView={(v) => {
            setActiveView(v);
            setPage(1);
          }}
          totalDocs={stats?.total_docs ?? 0}
          needsReviewCount={stats?.needs_review_count ?? 0}
          projects={projects}
          folders={folders}
          selectedFolderIds={selectedFolderIds}
          onSelectFolderScope={(fids, label) => {
            setSelectedFolderIds(fids);
            setSelectedScopeLabel(label);
            setPage(1);
            if (activeView === 'folders') setActiveView('catalog');
          }}
          docTypes={filters?.doc_types ?? []}
          selectedDocType={selectedDocType}
          onChangeDocType={(v) => {
            setSelectedDocType(v);
            setPage(1);
          }}
          selectedReviewStatus={selectedReviewStatus}
          onChangeReviewStatus={(v) => {
            setSelectedReviewStatus(v);
            setPage(1);
          }}
          selectedPdfType={selectedPdfType}
          onChangePdfType={(v) => {
            setSelectedPdfType(v);
            setPage(1);
          }}
          hasWarningsOnly={hasWarningsOnly}
          onToggleWarningsOnly={(v) => {
            setHasWarningsOnly(v);
            setPage(1);
          }}
          onCollapseDesktop={() => setLeftCollapsed(true)}
          mobileOpen={mobileLeftOpen}
          onCloseMobile={() => setMobileLeftOpen(false)}
        />
      )}

      {/* 2. CENTER WORKSPACE */}
      <main id="main-workspace" tabIndex={-1} className="flex-1 min-w-0 flex flex-col bg-light-surface h-full overflow-hidden">
        {/* Top Toolbar */}
        <header className="px-4 py-3 border-b border-light-outline-variant bg-light-surface flex flex-col gap-2.5 shrink-0">
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div className="flex-1 min-w-[240px] max-w-2xl flex items-center gap-2">
              {leftCollapsed && (
                <button
                  type="button"
                  onClick={() => setLeftCollapsed(false)}
                  aria-label="Mở thanh bên trái"
                  className="hidden lg:inline-flex items-center justify-center w-8 h-8 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container shrink-0"
                >
                  <PanelLeftOpen className="w-4 h-4" aria-hidden="true" />
                </button>
              )}

              <label htmlFor="global-doc-search" className="relative flex-1 flex items-center">
                <span className="visually-hidden">Tìm kiếm văn bản</span>
                <Search
                  className="w-4 h-4 text-light-on-surface-variant absolute left-3 pointer-events-none"
                  aria-hidden="true"
                />
                <input
                  id="global-doc-search"
                  name="global_doc_search"
                  type="search"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Tìm số hiệu, trích yếu, nội dung OCR..."
                  className="w-full pl-9 pr-3 py-1.5 rounded bg-light-surface-container-low border border-light-outline-variant text-[13px] text-light-on-surface placeholder:text-light-on-surface-variant focus:bg-light-surface focus:border-light-primary"
                />
              </label>

              <button
                type="button"
                aria-pressed={ftsMode}
                onClick={() => setFtsMode((v) => !v)}
                title="Tìm sâu trong toàn bộ nội dung chữ & OCR (FTS5)"
                className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded border text-[12px] font-medium shrink-0 transition-colors duration-state-change ${
                  ftsMode
                    ? 'bg-light-primary-container border-indigo-200 text-light-on-primary-container'
                    : 'bg-light-surface border-light-outline-variant text-light-on-surface-variant hover:bg-light-surface-container'
                }`}
              >
                <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">Tìm sâu OCR</span>
              </button>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <div
                role="group"
                aria-label="Mật độ bảng"
                className="hidden sm:flex items-center border border-light-outline-variant rounded bg-light-surface-container-low p-0.5"
              >
                <button
                  type="button"
                  onClick={() => setDensity('compact')}
                  className={`px-2 py-1 rounded-sm text-[11px] font-semibold ${
                    density === 'compact'
                      ? 'bg-light-surface text-light-on-surface shadow-sm'
                      : 'text-light-on-surface-variant'
                  }`}
                >
                  Gọn
                </button>
                <button
                  type="button"
                  onClick={() => setDensity('comfortable')}
                  className={`px-2 py-1 rounded-sm text-[11px] font-semibold ${
                    density === 'comfortable'
                      ? 'bg-light-surface text-light-on-surface shadow-sm'
                      : 'text-light-on-surface-variant'
                  }`}
                >
                  Thoáng
                </button>
              </div>

              <button
                type="button"
                disabled={scanning}
                onClick={handleScanAll}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-light-primary text-light-on-primary text-[13px] font-medium hover:opacity-90 disabled:opacity-50"
              >
                <FolderSync className={`w-4 h-4 ${scanning ? 'animate-spin' : ''}`} aria-hidden="true" />
                <span>{scanning ? 'Đang quét...' : 'Quét thư mục'}</span>
              </button>

              <button
                type="button"
                onClick={handleExportExcel}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[13px] font-medium text-light-on-surface hover:bg-light-surface-container"
              >
                <FileSpreadsheet className="w-4 h-4 text-verified" aria-hidden="true" />
                <span className="hidden md:inline">Xuất Excel</span>
              </button>

              {rightCollapsed ? (
                <button
                  type="button"
                  onClick={() => setRightCollapsed(false)}
                  aria-label="Mở bảng chi tiết phải"
                  className="hidden xl:inline-flex items-center justify-center w-8 h-8 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container"
                >
                  <PanelRightOpen className="w-4 h-4" aria-hidden="true" />
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => setDrawerRightOpen(true)}
                  aria-label="Mở bảng chi tiết"
                  className="hidden lg:inline-flex xl:hidden items-center gap-1 px-2.5 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium"
                >
                  <PanelRightOpen className="w-4 h-4" aria-hidden="true" />
                  <span>Chi tiết</span>
                </button>
              )}
            </div>
          </div>

          {/* Filter Chips & Counter */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-light-on-surface-variant">
                {activeView === 'review' ? 'Chế độ: Hàng đợi kiểm duyệt' : 'Bộ lọc:'}
              </span>
              {activeChips.map((chip) => (
                <span
                  key={chip.label}
                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-light-primary-container text-light-on-primary-container text-[11px] font-medium"
                >
                  <span>{chip.label}</span>
                  <button
                    type="button"
                    onClick={chip.onClear}
                    aria-label={`Bỏ ${chip.label}`}
                    className="hover:opacity-70"
                  >
                    <X className="w-3 h-3" aria-hidden="true" />
                  </button>
                </span>
              ))}
              {activeChips.length === 0 && (
                <span className="text-light-on-surface-variant italic">Toàn bộ kho văn bản</span>
              )}
              {(activeChips.length > 0 || searchInput) && (
                <button
                  type="button"
                  onClick={resetAllFilters}
                  className="px-1.5 py-0.5 text-[11px] font-medium text-light-primary hover:underline"
                >
                  Xóa bộ lọc
                </button>
              )}
            </div>

            <div className="flex items-center gap-3 font-mono text-[11px] text-light-on-surface-variant tabular-nums">
              {health && (
                <span className="hidden md:inline text-verified">
                  ● Cục bộ 127.0.0.1 ({health.offline_only ? 'Chỉ Offline' : 'AI Hybrid'})
                </span>
              )}
              <span>
                Hiển thị {documents.length} / {totalDocsFiltered} văn bản
              </span>
            </div>
          </div>

          {/* FTS5 Snippet Strip when deep search is active */}
          {ftsHits && ftsHits.length > 0 && selectedDocId && (
            (() => {
              const hit = ftsHits.find((h) => h.document.id === selectedDocId);
              if (!hit?.snippet) return null;
              return (
                <div className="px-3 py-1.5 rounded bg-light-primary-container text-light-on-primary-container text-[12px] flex items-center justify-between gap-2">
                  <span className="truncate">
                    <strong>Khớp trang {hit.matched_page}:</strong> {hit.snippet}
                  </span>
                  <button
                    type="button"
                    onClick={() => setPreviewPage(hit.matched_page || 1)}
                    className="shrink-0 font-semibold underline"
                  >
                    Đến trang {hit.matched_page}
                  </button>
                </div>
              );
            })()
          )}
        </header>

        {/* Active View Content */}
        {activeView === 'overview' ? (
          <OverviewPanel
            stats={stats}
            loading={loadingDocs}
            onOpenCatalog={() => setActiveView('catalog')}
            onOpenReview={() => setActiveView('review')}
            onSelectDoc={(id) => {
              setSelectedDocId(id);
              setPreviewPage(1);
            }}
          />
        ) : activeView === 'folders' ? (
          <FoldersPanel
            folders={folders}
            jobs={jobs}
            onOpenAddModal={() => setAddFolderOpen(true)}
            onScanFolder={handleScanFolder}
            onSelectFolderScope={(fid, label) => {
              setSelectedFolderIds([fid]);
              setSelectedScopeLabel(label);
              setActiveView('catalog');
            }}
            scanning={scanning}
          />
        ) : (
          <div className="flex-1 flex flex-col min-h-0">
            <DocumentTable
              documents={documents}
              selectedDocId={selectedDocId}
              onSelectDoc={(id) => {
                setSelectedDocId(id);
                setPreviewPage(1);
              }}
              sortBy={sortBy}
              sortDesc={sortDesc}
              onSortChange={handleSortChange}
              density={density}
              loading={loadingDocs}
              page={page}
              pageSize={pageSize}
              total={totalDocsFiltered}
              onPageChange={setPage}
            />
            <PdfPreviewPane
              document={selectedDoc}
              page={previewPage}
              onPageChange={setPreviewPage}
              canRenderPng={Boolean(health?.capabilities.pdf_render)}
              onNotify={notify}
            />
          </div>
        )}
      </main>

      {/* 3. RIGHT INSPECTOR & OCR PANEL */}
      {!rightCollapsed && (activeView === 'catalog' || activeView === 'review') && (
        <InspectorRight
          detail={detail}
          loading={loadingDetail}
          filters={filters}
          onDetailUpdated={handleDetailUpdated}
          onJumpToPage={(p) => setPreviewPage(p)}
          onNotify={notify}
          onCollapseDesktop={() => setRightCollapsed(true)}
          drawerOpen={drawerRightOpen}
          onCloseDrawer={() => setDrawerRightOpen(false)}
        />
      )}

      <AddFolderDialog
        open={addFolderOpen}
        onClose={() => setAddFolderOpen(false)}
        onAdded={() => {
          void loadWorkspaceMeta();
          void loadDocuments();
        }}
        onNotify={notify}
      />

      {/* Polite Toast Live Region */}
      <div aria-live="polite" className="fixed bottom-4 right-4 z-50 pointer-events-none">
        {toastMsg && (
          <div className="pointer-events-auto max-w-sm px-4 py-2.5 rounded-md bg-light-inverse-surface text-light-inverse-on-surface text-[13px] shadow-md flex items-center gap-3">
            <span className="flex-1">{toastMsg}</span>
            <button
              type="button"
              onClick={() => setToastMsg(null)}
              aria-label="Đóng thông báo"
              className="opacity-75 hover:opacity-100"
            >
              <X className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
