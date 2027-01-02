import type {
  DashboardStatsResponse,
  DocumentDetailResponse,
  DocumentItem,
  FilterOptionsResponse,
  FolderSummary,
  ConsolidatedProject,
  HealthResponse,
  ScanJobItem,
  SearchHitItem,
} from '../types/api';

class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    let detail = `Lỗi máy chủ (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') detail = data.detail;
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(detail, res.status);
  }
  return (await res.json()) as T;
}

export interface DocumentQueryParams {
  page?: number;
  page_size?: number;
  sort_by?: string;
  sort_desc?: boolean;
  project_id?: number | null;
  folder_id?: number | null;
  folder_ids?: number[];
  doc_type?: string | null;
  review_status?: string | null;
  review_statuses?: string[];
  pdf_type?: string | null;
  ocr_state?: string | null;
  quick_search?: string | null;
  quick_search_scope?: string;
  has_warnings_only?: boolean;
  hide_duplicates?: boolean;
}

function toQueryString(params: DocumentQueryParams): string {
  const qs = new URLSearchParams();
  if (params.page) qs.set('page', String(params.page));
  if (params.page_size) qs.set('page_size', String(params.page_size));
  if (params.sort_by) qs.set('sort_by', params.sort_by);
  if (params.sort_desc !== undefined) qs.set('sort_desc', String(params.sort_desc));
  if (params.project_id) qs.set('project_id', String(params.project_id));
  if (params.folder_id) qs.set('folder_id', String(params.folder_id));
  if (params.folder_ids && params.folder_ids.length > 0) {
    qs.set('folder_ids', params.folder_ids.join(','));
  }
  if (params.doc_type) qs.set('doc_type', params.doc_type);
  if (params.review_status) qs.set('review_status', params.review_status);
  if (params.review_statuses && params.review_statuses.length > 0) {
    qs.set('review_statuses', params.review_statuses.join(','));
  }
  if (params.pdf_type) qs.set('pdf_type', params.pdf_type);
  if (params.ocr_state) qs.set('ocr_state', params.ocr_state);
  if (params.quick_search) qs.set('quick_search', params.quick_search);
  if (params.quick_search_scope) qs.set('quick_search_scope', params.quick_search_scope);
  if (params.has_warnings_only) qs.set('has_warnings_only', 'true');
  if (params.hide_duplicates) qs.set('hide_duplicates', 'true');
  return qs.toString();
}

export const api = {
  getHealth: () => requestJson<HealthResponse>('/health'),

  getStats: (folderIds?: number[]) => {
    const qs =
      folderIds && folderIds.length > 0 ? `?folder_ids=${folderIds.join(',')}` : '';
    return requestJson<DashboardStatsResponse>(`/api/stats${qs}`);
  },

  getFilters: () => requestJson<FilterOptionsResponse>('/api/filters'),

  getFolders: () =>
    requestJson<{
      folders: FolderSummary[];
      consolidated_projects: ConsolidatedProject[];
    }>('/api/folders'),

  addFolder: (payload: {
    path: string;
    display_name?: string;
    project_name?: string;
    project_code?: string;
  }) =>
    requestJson<{ folder: FolderSummary }>('/api/folders', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  scanFolder: (folderId: number) =>
    requestJson<{ task_id: string; status: string; message: string }>(
      `/api/folders/${folderId}/scan`,
      { method: 'POST' },
    ),

  scanAll: () =>
    requestJson<{ task_id: string | null; status: string; message: string }>(
      '/api/scan-all',
      { method: 'POST' },
    ),

  getTask: (taskId: string) =>
    requestJson<{
      task_id: string;
      kind: string;
      status: string;
      message: string;
      error: string | null;
    }>(`/api/jobs/${taskId}`),

  getJobs: () => requestJson<{ jobs: ScanJobItem[] }>('/api/jobs'),

  listDocuments: (params: DocumentQueryParams) =>
    requestJson<{
      items: DocumentItem[];
      total: number;
      page: number;
      page_size: number;
    }>(`/api/documents?${toQueryString(params)}`),

  searchFts: (q: string, scope = 'ALL', limit = 60) =>
    requestJson<{ query: string; items: SearchHitItem[] }>(
      `/api/search?q=${encodeURIComponent(q)}&scope=${encodeURIComponent(scope)}&limit=${limit}`,
    ),

  getDocumentDetail: (docId: number) =>
    requestJson<DocumentDetailResponse>(`/api/documents/${docId}`),

  patchMetadata: (
    docId: number,
    payload: {
      edits: Record<string, string | null>;
      lock?: boolean;
      project_id?: number | null;
      update_project?: boolean;
      reply_status?: string;
      reason?: string;
    },
  ) =>
    requestJson<DocumentDetailResponse>(`/api/documents/${docId}/metadata`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),

  verifyDocument: (docId: number, lockFields?: string[]) =>
    requestJson<DocumentDetailResponse>(`/api/documents/${docId}/verify`, {
      method: 'POST',
      body: JSON.stringify({ lock_fields: lockFields }),
    }),

  lockField: (docId: number, fieldName: string) =>
    requestJson<DocumentDetailResponse>(
      `/api/documents/${docId}/fields/${encodeURIComponent(fieldName)}/lock`,
      { method: 'POST' },
    ),

  unlockField: (docId: number, fieldName: string) =>
    requestJson<DocumentDetailResponse>(
      `/api/documents/${docId}/fields/${encodeURIComponent(fieldName)}/lock`,
      { method: 'DELETE' },
    ),

  restoreField: (docId: number, fieldName: string) =>
    requestJson<DocumentDetailResponse>(
      `/api/documents/${docId}/fields/${encodeURIComponent(fieldName)}/restore`,
      { method: 'POST' },
    ),

  runOcr: (docId: number, mode?: string) =>
    requestJson<DocumentDetailResponse>(`/api/documents/${docId}/ocr`, {
      method: 'POST',
      body: JSON.stringify({ mode }),
    }),

  runExtract: (docId: number) =>
    requestJson<DocumentDetailResponse>(`/api/documents/${docId}/extract`, {
      method: 'POST',
    }),

  openExternal: (docId: number) =>
    requestJson<{ ok: boolean; message: string }>(
      `/api/documents/${docId}/open-external`,
      { method: 'POST' },
    ),

  openFolder: (docId: number) =>
    requestJson<{ ok: boolean; message: string }>(
      `/api/documents/${docId}/open-folder`,
      { method: 'POST' },
    ),

  exportExcel: async (payload: {
    export_all?: boolean;
    folder_id?: number | null;
    project_id?: number | null;
    doc_type?: string | null;
    review_status?: string | null;
    quick_search?: string | null;
  }) => {
    const res = await fetch('/api/export/excel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      let msg = `Không xuất được Excel (${res.status})`;
      try {
        const d = await res.json();
        if (typeof d?.detail === 'string') msg = d.detail;
      } catch {
        // ignore
      }
      throw new ApiError(msg, res.status);
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `Danh_muc_tai_lieu_${new Date().toISOString().slice(0, 10)}.xlsx`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  },

  pageRenderUrl: (docId: number, page: number, dpi = 150) =>
    `/api/documents/${docId}/pages/${page}/render?dpi=${dpi}`,

  fileStreamUrl: (docId: number) => `/api/documents/${docId}/file`,
};
