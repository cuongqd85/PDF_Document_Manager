import { useEffect, useState } from 'react';
import {
  ChevronLeft,
  ChevronRight,
  CloudOff,
  ExternalLink,
  FileText,
  FolderOpen,
  Minus,
  Plus,
} from 'lucide-react';
import { api } from '../lib/api';
import { pdfTypeLabel, syncStateMeta } from '../lib/format';
import type { DocumentItem } from '../types/api';
import { StatusBadge } from './StatusBadge';

interface PdfPreviewPaneProps {
  document: DocumentItem | null;
  page: number;
  onPageChange: (page: number) => void;
  canRenderPng: boolean;
  onNotify: (msg: string) => void;
}

export function PdfPreviewPane({
  document: doc,
  page,
  onPageChange,
  canRenderPng,
  onNotify,
}: PdfPreviewPaneProps) {
  const [zoom, setZoom] = useState(100);
  const [pngFailed, setPngFailed] = useState(false);

  useEffect(() => {
    setPngFailed(false);
  }, [doc?.id, page]);

  if (!doc) {
    return (
      <section
        aria-label="Xem trước trang PDF"
        className="flex-1 flex flex-col items-center justify-center bg-light-surface-container p-6 text-center"
      >
        <FileText className="w-8 h-8 text-light-outline mb-2" aria-hidden="true" />
        <p className="text-[13px] font-medium text-light-on-surface">
          Chọn một văn bản ở bảng phía trên để xem trước PDF
        </p>
        <p className="text-[12px] text-light-on-surface-variant mt-1">
          Hỗ trợ phóng to/thu nhỏ, chuyển trang và xem nhanh nội dung OCR.
        </p>
      </section>
    );
  }

  const totalPages = Math.max(1, doc.page_count || 1);
  const syncInfo = syncStateMeta(doc.file_sync_state);
  const isOnlineOnly = doc.file_sync_state === 'ONLINE_ONLY';
  const usePngMode = canRenderPng && !pngFailed && doc.file_name.toLowerCase().endsWith('.pdf');

  const handleOpenExternal = async () => {
    try {
      const res = await api.openExternal(doc.id);
      onNotify(res.message);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Không mở được tệp PDF.');
    }
  };

  const handleOpenFolder = async () => {
    try {
      const res = await api.openFolder(doc.id);
      onNotify(res.message);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Không mở được thư mục.');
    }
  };

  return (
    <section
      aria-label="Xem trước trang PDF"
      className="flex-1 min-h-[260px] flex flex-col bg-light-surface-container"
    >
      {/* Preview Toolbar */}
      <div className="px-4 py-2 bg-light-surface border-b border-light-outline-variant flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <FileText className="w-4 h-4 text-danger shrink-0" aria-hidden="true" />
          <span className="font-mono text-[12px] font-medium text-light-on-surface truncate max-w-[320px]">
            {doc.file_name}
          </span>
          <StatusBadge tone={syncInfo.tone}>{syncInfo.label}</StatusBadge>
          <span className="hidden sm:inline-flex px-2 py-0.5 rounded-full bg-light-surface-container text-light-on-surface-variant text-[11px] font-medium">
            {pdfTypeLabel(doc.pdf_type)}
          </span>
        </div>

        <div className="flex items-center gap-2 shrink-0 flex-wrap">
          {usePngMode && (
            <>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={page <= 1}
                  onClick={() => onPageChange(Math.max(1, page - 1))}
                  aria-label="Trang trước"
                  className="inline-flex items-center justify-center w-7 h-7 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container disabled:opacity-45"
                >
                  <ChevronLeft className="w-4 h-4" aria-hidden="true" />
                </button>
                <span className="px-2 font-mono text-[12px] tabular-nums text-light-on-surface">
                  Trang {String(page).padStart(2, '0')} / {String(totalPages).padStart(2, '0')}
                </span>
                <button
                  type="button"
                  disabled={page >= totalPages}
                  onClick={() => onPageChange(Math.min(totalPages, page + 1))}
                  aria-label="Trang sau"
                  className="inline-flex items-center justify-center w-7 h-7 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container disabled:opacity-45"
                >
                  <ChevronRight className="w-4 h-4" aria-hidden="true" />
                </button>
              </div>
              <div className="h-4 w-px bg-light-outline-variant" />
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.max(60, z - 15))}
                  aria-label="Thu nhỏ"
                  className="inline-flex items-center justify-center w-7 h-7 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container"
                >
                  <Minus className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
                <span className="w-11 text-center font-mono text-[12px] tabular-nums">
                  {zoom}%
                </span>
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.min(200, z + 15))}
                  aria-label="Phóng to"
                  className="inline-flex items-center justify-center w-7 h-7 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container"
                >
                  <Plus className="w-3.5 h-3.5" aria-hidden="true" />
                </button>
              </div>
              <div className="h-4 w-px bg-light-outline-variant" />
            </>
          )}

          <button
            type="button"
            onClick={handleOpenExternal}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium text-light-on-surface hover:bg-light-surface-container"
          >
            <ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Mở tệp</span>
          </button>
          <button
            type="button"
            onClick={handleOpenFolder}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium text-light-on-surface hover:bg-light-surface-container"
          >
            <FolderOpen className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Thư mục</span>
          </button>
        </div>
      </div>

      {/* Preview Canvas */}
      <div className="flex-1 overflow-auto scroll-region p-4 flex justify-center items-start">
        {isOnlineOnly ? (
          <div className="max-w-md my-auto p-5 rounded-md bg-light-surface border border-light-outline-variant text-center">
            <CloudOff className="w-7 h-7 text-light-primary mx-auto mb-2" aria-hidden="true" />
            <p className="text-[13px] font-semibold text-light-on-surface">
              Tệp đang ở trạng thái Chỉ có trên Cloud (ONLINE_ONLY)
            </p>
            <p className="text-[12px] text-light-on-surface-variant mt-1">
              Hệ thống không tự động tải tệp Google Drive để tiết kiệm băng thông. Vui lòng đồng bộ tệp trên máy nếu cần xem trực tiếp.
            </p>
          </div>
        ) : usePngMode ? (
          <img
            src={api.pageRenderUrl(doc.id, page, 150)}
            alt={`Trang ${page} của ${doc.file_name}`}
            style={{ width: `${Math.round((620 * zoom) / 100)}px` }}
            onError={() => setPngFailed(true)}
            className="max-w-full bg-light-surface border border-light-outline-variant rounded-sm shadow-sm"
          />
        ) : doc.file_name.toLowerCase().endsWith('.pdf') ? (
          <iframe
            title={`Xem trước PDF: ${doc.file_name}`}
            src={`${api.fileStreamUrl(doc.id)}#page=${page}`}
            className="w-full h-full min-h-[340px] rounded-sm border border-light-outline-variant bg-light-surface"
          />
        ) : (
          <div className="max-w-md my-auto p-5 rounded-md bg-light-surface border border-light-outline-variant text-center">
            <p className="text-[13px] font-medium text-light-on-surface">
              Tệp Word (.docx) — dùng nút &ldquo;Mở tệp&rdquo; hoặc xem nội dung văn bản ở bảng bên phải.
            </p>
          </div>
        )}
      </div>
    </section>
  );
}
