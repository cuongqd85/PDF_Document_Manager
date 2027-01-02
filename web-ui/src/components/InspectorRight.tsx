import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  History,
  Lock,
  PanelRightClose,
  RefreshCw,
  RotateCcw,
  Save,
  ScanText,
  Search,
  Sparkles,
  Unlock,
  X,
} from 'lucide-react';
import { api } from '../lib/api';
import {
  FIELD_LABELS_VI,
  formatBytes,
  formatDateVi,
  formatPercent,
  reviewStatusMeta,
} from '../lib/format';
import type { DocumentDetailResponse, FilterOptionsResponse } from '../types/api';
import { StatusBadge } from './StatusBadge';

type InspectorTab = 'metadata' | 'ocr' | 'history';

interface InspectorRightProps {
  detail: DocumentDetailResponse | null;
  loading: boolean;
  filters: FilterOptionsResponse | null;
  onDetailUpdated: (next: DocumentDetailResponse) => void;
  onJumpToPage: (page: number) => void;
  onNotify: (msg: string) => void;
  onCollapseDesktop: () => void;
  drawerOpen: boolean;
  onCloseDrawer: () => void;
}

const EDITABLE_FIELDS: {
  key: string;
  label: string;
  multiline?: boolean;
  mono?: boolean;
  placeholder?: string;
}[] = [
  { key: 'doc_number', label: 'Số hiệu', mono: true, placeholder: 'VD: 142/QĐ-UBND' },
  { key: 'issue_date', label: 'Ngày ban hành (YYYY-MM-DD)', mono: true, placeholder: '2026-12-18' },
  { key: 'doc_type', label: 'Loại văn bản', placeholder: 'Quyết định, Công văn, Tờ trình...' },
  { key: 'issuer_name', label: 'Cơ quan ban hành', placeholder: 'UBND, Bộ, Sở...' },
  { key: 'signer_name', label: 'Người ký', placeholder: 'Họ và tên người ký' },
  { key: 'signer_title', label: 'Chức vụ người ký', placeholder: 'Giám đốc, Phó Chủ tịch...' },
  { key: 'summary', label: 'Trích yếu nội dung', multiline: true, placeholder: 'Tóm tắt nội dung văn bản...' },
  { key: 'recipients_to', label: 'Nơi nhận', multiline: true },
  { key: 'document_group', label: 'Nhóm hồ sơ', placeholder: 'Pháp lý, Thiết kế, Thanh toán...' },
  { key: 'keywords', label: 'Từ khóa' },
];

export function InspectorRight({
  detail,
  loading,
  filters,
  onDetailUpdated,
  onJumpToPage,
  onNotify,
  onCollapseDesktop,
  drawerOpen,
  onCloseDrawer,
}: InspectorRightProps) {
  const [tab, setTab] = useState<InspectorTab>('metadata');
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [projectIdDraft, setProjectIdDraft] = useState<string>('');
  const [replyStatusDraft, setReplyStatusDraft] = useState<string>('Chờ xử lý');
  const [ocrSearch, setOcrSearch] = useState('');
  const [saving, setSaving] = useState(false);
  const [runningOcr, setRunningOcr] = useState(false);
  const [runningExtract, setRunningExtract] = useState(false);

  const doc = detail?.document || null;

  useEffect(() => {
    if (!doc) {
      setDraft({});
      return;
    }
    const next: Record<string, string> = {};
    for (const f of EDITABLE_FIELDS) {
      const val = doc[f.key as keyof typeof doc];
      next[f.key] = typeof val === 'string' ? val : '';
    }
    setDraft(next);
    setProjectIdDraft(doc.project_id ? String(doc.project_id) : '');
    setReplyStatusDraft(doc.reply_status || 'Chờ xử lý');
  }, [doc?.id, doc?.updated_at]);

  const dirtyFields = useMemo(() => {
    if (!doc) return {} as Record<string, string | null>;
    const changed: Record<string, string | null> = {};
    for (const f of EDITABLE_FIELDS) {
      const orig = (doc[f.key as keyof typeof doc] as string | null) || '';
      const cur = draft[f.key] ?? '';
      if (cur !== orig) {
        changed[f.key] = cur.trim() === '' ? null : cur;
      }
    }
    return changed;
  }, [doc, draft]);

  const hasPendingChanges = useMemo(() => {
    if (!doc) return false;
    const projChanged = (projectIdDraft || '') !== (doc.project_id ? String(doc.project_id) : '');
    const replyChanged = replyStatusDraft !== (doc.reply_status || 'Chờ xử lý');
    return Object.keys(dirtyFields).length > 0 || projChanged || replyChanged;
  }, [doc, dirtyFields, projectIdDraft, replyStatusDraft]);

  const filteredPages = useMemo(() => {
    const pages = detail?.pages || [];
    const q = ocrSearch.trim().toLowerCase();
    if (!q) return pages;
    return pages.filter(
      (p) =>
        (p.raw_text || '').toLowerCase().includes(q) ||
        (p.normalized_text || '').toLowerCase().includes(q),
    );
  }, [detail?.pages, ocrSearch]);

  const handleSave = async () => {
    if (!doc) return;
    setSaving(true);
    try {
      const projChanged = (projectIdDraft || '') !== (doc.project_id ? String(doc.project_id) : '');
      const replyChanged = replyStatusDraft !== (doc.reply_status || 'Chờ xử lý');
      const updated = await api.patchMetadata(doc.id, {
        edits: dirtyFields,
        lock: true,
        update_project: projChanged,
        project_id: projectIdDraft ? Number(projectIdDraft) : null,
        reply_status: replyChanged ? replyStatusDraft : undefined,
      });
      onDetailUpdated(updated);
      onNotify('Đã lưu thay đổi thông tin và khóa các trường đã sửa.');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Lỗi khi lưu thông tin.');
    } finally {
      setSaving(false);
    }
  };

  const handleVerify = async () => {
    if (!doc) return;
    setSaving(true);
    try {
      if (hasPendingChanges) {
        await api.patchMetadata(doc.id, {
          edits: dirtyFields,
          lock: true,
          update_project: (projectIdDraft || '') !== (doc.project_id ? String(doc.project_id) : ''),
          project_id: projectIdDraft ? Number(projectIdDraft) : null,
          reply_status:
            replyStatusDraft !== (doc.reply_status || 'Chờ xử lý') ? replyStatusDraft : undefined,
        });
      }
      const updated = await api.verifyDocument(doc.id, Object.keys(dirtyFields));
      onDetailUpdated(updated);
      onNotify('Đã xác nhận văn bản đạt kiểm duyệt.');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Không thể xác nhận kiểm duyệt.');
    } finally {
      setSaving(false);
    }
  };

  const handleToggleLock = async (fieldName: string, currentlyLocked: boolean) => {
    if (!doc) return;
    try {
      const updated = currentlyLocked
        ? await api.unlockField(doc.id, fieldName)
        : await api.lockField(doc.id, fieldName);
      onDetailUpdated(updated);
      onNotify(
        currentlyLocked
          ? `Đã mở khóa trường ${FIELD_LABELS_VI[fieldName] || fieldName}.`
          : `Đã khóa trường ${FIELD_LABELS_VI[fieldName] || fieldName}.`,
      );
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Lỗi thay đổi khóa trường.');
    }
  };

  const handleRestoreField = async (fieldName: string) => {
    if (!doc) return;
    try {
      const updated = await api.restoreField(doc.id, fieldName);
      onDetailUpdated(updated);
      onNotify(`Đã khôi phục giá trị trích xuất gốc cho ${FIELD_LABELS_VI[fieldName] || fieldName}.`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Không khôi phục được giá trị gốc.');
    }
  };

  const handleRunOcr = async () => {
    if (!doc) return;
    setRunningOcr(true);
    try {
      const updated = await api.runOcr(doc.id);
      onDetailUpdated(updated);
      const pagesCount = updated.ocr_run?.ocr_pages_count ?? updated.pages.length;
      onNotify(`Đã chạy OCR xong (${pagesCount} trang).`);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Lỗi khi chạy OCR.');
    } finally {
      setRunningOcr(false);
    }
  };

  const handleRunExtract = async () => {
    if (!doc) return;
    setRunningExtract(true);
    try {
      const updated = await api.runExtract(doc.id);
      onDetailUpdated(updated);
      onNotify('Đã trích xuất lại thông tin hành chính.');
    } catch (err) {
      onNotify(err instanceof Error ? err.message : 'Không thể trích xuất lại.');
    } finally {
      setRunningExtract(false);
    }
  };

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const order: InspectorTab[] = ['metadata', 'ocr', 'history'];
    const idx = order.indexOf(tab);
    if (e.key === 'ArrowRight') {
      e.preventDefault();
      setTab(order[(idx + 1) % order.length]);
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault();
      setTab(order[(idx - 1 + order.length) % order.length]);
    }
  };

  const bodyContent = (
    <div className="flex h-full flex-col bg-light-surface-container-low text-light-on-surface">
      {/* Header */}
      <div className="px-4 py-3 bg-light-surface border-b border-light-outline-variant flex items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-mono text-[13px] font-semibold text-light-primary truncate">
            {doc ? doc.doc_number || doc.file_name : 'Chi tiết văn bản'}
          </span>
          {doc && (
            <StatusBadge tone={reviewStatusMeta(doc.review_status).tone}>
              {reviewStatusMeta(doc.review_status).label}
            </StatusBadge>
          )}
        </div>
        <button
          type="button"
          onClick={drawerOpen ? onCloseDrawer : onCollapseDesktop}
          aria-label={drawerOpen ? 'Đóng bảng chi tiết' : 'Thu gọn bảng chi tiết'}
          className="inline-flex items-center justify-center w-8 h-8 rounded border border-light-outline-variant bg-light-surface text-light-on-surface-variant hover:bg-light-surface-container shrink-0"
        >
          {drawerOpen ? (
            <X className="w-4 h-4" aria-hidden="true" />
          ) : (
            <PanelRightClose className="w-4 h-4" aria-hidden="true" />
          )}
        </button>
      </div>

      {/* Tabs */}
      <div
        role="tablist"
        aria-label="Chi tiết tài liệu"
        onKeyDown={handleTabKeyDown}
        className="px-4 pt-1 bg-light-surface border-b border-light-outline-variant flex items-center gap-4 overflow-x-auto"
      >
        {[
          { id: 'metadata' as const, label: 'Thông tin & Sửa' },
          { id: 'ocr' as const, label: 'OCR & Trích xuất' },
          { id: 'history' as const, label: 'Lịch sử' },
        ].map((t) => {
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`tab-${t.id}`}
              aria-selected={active}
              aria-controls={`panel-${t.id}`}
              tabIndex={active ? 0 : -1}
              onClick={() => setTab(t.id)}
              className={`py-2.5 border-b-2 text-[13px] font-medium whitespace-nowrap transition-colors duration-state-change ${
                active
                  ? 'border-light-primary text-light-primary'
                  : 'border-transparent text-light-on-surface-variant hover:text-light-on-surface'
              }`}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      {!doc ? (
        <div className="flex-1 flex items-center justify-center p-6 text-center text-[13px] text-light-on-surface-variant">
          {loading ? 'Đang tải chi tiết văn bản...' : 'Chọn một văn bản để xem và chỉnh sửa.'}
        </div>
      ) : (
        <>
          {/* TAB 1: Metadata & Edit */}
          {tab === 'metadata' && (
            <div
              role="tabpanel"
              id="panel-metadata"
              aria-labelledby="tab-metadata"
              className="flex-1 flex flex-col min-h-0"
            >
              <div className="flex-1 overflow-y-auto scroll-region p-4 flex flex-col gap-3">
                {/* Summary strip */}
                <div className="p-2.5 rounded bg-light-surface border border-light-outline-variant flex flex-wrap items-center justify-between gap-2 text-[11px] text-light-on-surface-variant">
                  <span className="font-mono tabular-nums">
                    {doc.page_count} trang · {formatBytes(doc.file_size)}
                  </span>
                  <span className="font-mono tabular-nums">
                    Tin cậy tổng: <strong className="text-light-on-surface">{formatPercent(doc.overall_confidence)}</strong>
                  </span>
                </div>

                {/* Review warnings */}
                {doc.review_reasons && doc.review_reasons.length > 0 && (
                  <div className="p-2.5 rounded bg-warning-container border border-amber-200 text-on-warning-container text-[12px] flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
                    <div className="flex flex-col gap-0.5">
                      <span className="font-semibold">Cảnh báo cần lưu ý:</span>
                      <ul className="list-disc pl-4 space-y-0.5">
                        {doc.review_reasons.map((r, i) => (
                          <li key={i}>{r}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}

                {/* Project & Reply Status */}
                <div className="grid grid-cols-1 gap-2.5">
                  <div>
                    <label htmlFor="insp-project" className="block text-[12px] font-medium text-light-on-surface mb-1">
                      Dự án
                    </label>
                    <select
                      id="insp-project"
                      value={projectIdDraft}
                      onChange={(e) => setProjectIdDraft(e.target.value)}
                      className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[13px]"
                    >
                      <option value="">Chưa gắn dự án</option>
                      {(filters?.projects || []).map((p) => (
                        <option key={p.id} value={String(p.id)}>
                          {p.code ? `[${p.code}] ` : ''}
                          {p.name}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div>
                    <label htmlFor="insp-reply" className="block text-[12px] font-medium text-light-on-surface mb-1">
                      Trạng thái xử lý
                    </label>
                    <select
                      id="insp-reply"
                      value={replyStatusDraft}
                      onChange={(e) => setReplyStatusDraft(e.target.value)}
                      className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[13px]"
                    >
                      <option value="Chờ xử lý">Chờ xử lý</option>
                      <option value="Đang xử lý">Đang xử lý</option>
                      <option value="Đã trả lời">Đã trả lời</option>
                      <option value="Không cần trả lời">Không cần trả lời</option>
                    </select>
                  </div>
                </div>

                {/* Editable Tracked Fields */}
                {EDITABLE_FIELDS.map((field) => {
                  const trace = doc.field_traces?.[field.key];
                  const isLocked =
                    Boolean(trace?.is_locked) || (doc.locked_fields || []).includes(field.key);
                  const conf =
                    trace?.confidence_score ?? doc.field_confidences?.[field.key] ?? null;
                  const canRestore = Boolean(trace?.user_edited_value !== null && trace?.raw_extracted_value !== undefined);
                  const inputId = `field-${field.key}`;

                  return (
                    <div key={field.key} className="flex flex-col gap-1">
                      <div className="flex items-center justify-between gap-2">
                        <label htmlFor={inputId} className="text-[12px] font-medium text-light-on-surface">
                          {field.label}
                        </label>
                        <div className="flex items-center gap-1">
                          {conf !== null && (
                            <span
                              className={`px-1.5 py-0.5 rounded font-mono text-[10px] tabular-nums ${
                                conf >= 0.85
                                  ? 'bg-verified-container text-on-verified-container'
                                  : conf >= 0.6
                                    ? 'bg-warning-container text-on-warning-container'
                                    : 'bg-light-surface-container text-light-on-surface-variant'
                              }`}
                            >
                              {formatPercent(conf)}
                            </span>
                          )}
                          {canRestore && (
                            <button
                              type="button"
                              onClick={() => handleRestoreField(field.key)}
                              aria-label={`Khôi phục giá trị gốc ${field.label}`}
                              title="Khôi phục giá trị trích xuất gốc"
                              className="p-1 rounded text-light-on-surface-variant hover:bg-light-surface-container hover:text-light-on-surface"
                            >
                              <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
                            </button>
                          )}
                          <button
                            type="button"
                            onClick={() => handleToggleLock(field.key, isLocked)}
                            aria-label={
                              isLocked ? `Mở khóa ${field.label}` : `Khóa ${field.label}`
                            }
                            aria-pressed={isLocked}
                            title={isLocked ? 'Đang khóa chống ghi đè' : 'Mở khóa'}
                            className={`p-1 rounded border transition-colors duration-state-change ${
                              isLocked
                                ? 'bg-light-primary-container border-indigo-200 text-light-primary'
                                : 'bg-light-surface border-light-outline-variant text-light-on-surface-variant hover:bg-light-surface-container'
                            }`}
                          >
                            {isLocked ? (
                              <Lock className="w-3.5 h-3.5" aria-hidden="true" />
                            ) : (
                              <Unlock className="w-3.5 h-3.5" aria-hidden="true" />
                            )}
                          </button>
                        </div>
                      </div>

                      {field.multiline ? (
                        <textarea
                          id={inputId}
                          rows={field.key === 'summary' ? 3 : 2}
                          value={draft[field.key] ?? ''}
                          placeholder={field.placeholder}
                          onChange={(e) =>
                            setDraft((prev) => ({ ...prev, [field.key]: e.target.value }))
                          }
                          className="w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[13px] leading-snug focus:border-light-primary"
                        />
                      ) : (
                        <input
                          id={inputId}
                          type="text"
                          value={draft[field.key] ?? ''}
                          placeholder={field.placeholder}
                          onChange={(e) =>
                            setDraft((prev) => ({ ...prev, [field.key]: e.target.value }))
                          }
                          className={`w-full px-2.5 py-1.5 rounded bg-light-surface border border-light-outline-variant text-[13px] focus:border-light-primary ${
                            field.mono ? 'font-mono' : ''
                          }`}
                        />
                      )}
                    </div>
                  );
                })}
              </div>

              {/* Sticky Footer Actions */}
              <div className="p-3 bg-light-surface border-t border-light-outline-variant flex items-center gap-2">
                <button
                  type="button"
                  disabled={!hasPendingChanges || saving}
                  onClick={handleSave}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded border border-light-outline-variant bg-light-surface text-[13px] font-medium text-light-on-surface hover:bg-light-surface-container disabled:opacity-45"
                >
                  <Save className="w-4 h-4" aria-hidden="true" />
                  <span>Lưu thay đổi</span>
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={handleVerify}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded bg-light-primary text-light-on-primary text-[13px] font-medium hover:opacity-90 disabled:opacity-45"
                >
                  <CheckCircle2 className="w-4 h-4" aria-hidden="true" />
                  <span>Xác nhận đạt</span>
                </button>
              </div>
            </div>
          )}

          {/* TAB 2: OCR & Extract */}
          {tab === 'ocr' && (
            <div
              role="tabpanel"
              id="panel-ocr"
              aria-labelledby="tab-ocr"
              className="flex-1 flex flex-col min-h-0"
            >
              <div className="p-3 bg-light-surface border-b border-light-outline-variant flex flex-col gap-2.5">
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={runningOcr}
                    onClick={handleRunOcr}
                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded bg-light-primary text-light-on-primary text-[12px] font-medium hover:opacity-90 disabled:opacity-50"
                  >
                    <ScanText className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>{runningOcr ? 'Đang OCR...' : 'Chạy OCR'}</span>
                  </button>
                  <button
                    type="button"
                    disabled={runningExtract}
                    onClick={handleRunExtract}
                    className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[12px] font-medium text-light-on-surface hover:bg-light-surface-container disabled:opacity-50"
                  >
                    <Sparkles className="w-3.5 h-3.5 text-light-primary" aria-hidden="true" />
                    <span>{runningExtract ? 'Đang trích xuất...' : 'Trích xuất lại'}</span>
                  </button>
                </div>

                <div className="flex items-center justify-between text-[11px] text-light-on-surface-variant">
                  <span>
                    Engine: <strong className="text-light-on-surface">{doc.ocr_engine || 'Native PDF'}</strong>
                  </span>
                  <span className="font-mono tabular-nums">
                    {doc.ocr_pages_count}/{doc.page_count} trang OCR · {doc.word_count} từ
                  </span>
                </div>

                <label htmlFor="ocr-text-search" className="relative flex items-center">
                  <span className="visually-hidden">Tìm trong nội dung OCR</span>
                  <Search
                    className="w-3.5 h-3.5 text-light-on-surface-variant absolute left-2.5 pointer-events-none"
                    aria-hidden="true"
                  />
                  <input
                    id="ocr-text-search"
                    name="ocr_text_search"
                    type="search"
                    value={ocrSearch}
                    onChange={(e) => setOcrSearch(e.target.value)}
                    placeholder="Lọc nhanh nội dung OCR các trang..."
                    className="w-full pl-8 pr-3 py-1.5 rounded bg-light-surface-container-low border border-light-outline-variant text-[12px] focus:bg-light-surface focus:border-light-primary"
                  />
                </label>
              </div>

              <div className="flex-1 overflow-y-auto scroll-region p-3 flex flex-col gap-3">
                {filteredPages.length === 0 ? (
                  <div className="p-5 rounded border border-light-outline-variant bg-light-surface text-center text-[12px] text-light-on-surface-variant">
                    {detail?.pages.length === 0
                      ? 'Chưa có văn bản trích xuất. Nhấn "Chạy OCR" để nhận dạng chữ tiếng Việt.'
                      : 'Không tìm thấy đoạn văn bản khớp từ khóa.'}
                  </div>
                ) : (
                  filteredPages.map((p) => (
                    <article
                      key={p.page_number}
                      className="rounded border border-light-outline-variant bg-light-surface overflow-hidden"
                    >
                      <div className="px-3 py-1.5 bg-light-surface-container-low border-b border-light-outline-variant flex items-center justify-between text-[11px]">
                        <button
                          type="button"
                          onClick={() => onJumpToPage(p.page_number)}
                          className="font-mono font-semibold text-light-primary hover:underline"
                        >
                          Trang {p.page_number} (Xem trang)
                        </button>
                        <span className="text-light-on-surface-variant font-mono">
                          {p.text_source}
                          {p.ocr_confidence !== null ? ` · ${formatPercent(p.ocr_confidence)}` : ''}
                        </span>
                      </div>
                      <pre className="p-3 text-[12px] leading-relaxed font-body whitespace-pre-wrap break-words text-light-on-surface max-h-60 overflow-y-auto">
                        {p.raw_text || '(Trang trống)'}
                      </pre>
                    </article>
                  ))
                )}
              </div>
            </div>
          )}

          {/* TAB 3: Audit History */}
          {tab === 'history' && (
            <div
              role="tabpanel"
              id="panel-history"
              aria-labelledby="tab-history"
              className="flex-1 overflow-y-auto scroll-region p-4 flex flex-col gap-2.5"
            >
              {(detail?.audit_logs || []).length === 0 ? (
                <div className="p-6 rounded border border-light-outline-variant bg-light-surface text-center text-[12px] text-light-on-surface-variant">
                  <History className="w-5 h-5 mx-auto mb-1.5 opacity-60" aria-hidden="true" />
                  Chưa có lịch sử chỉnh sửa cho văn bản này.
                </div>
              ) : (
                detail?.audit_logs.map((log, idx) => (
                  <div
                    key={log.id ?? idx}
                    className="p-2.5 rounded border border-light-outline-variant bg-light-surface text-[12px] flex flex-col gap-1"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-semibold text-light-on-surface">
                        {FIELD_LABELS_VI[log.field_name] || log.field_name}
                      </span>
                      <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-light-surface-container text-light-on-surface-variant">
                        {log.action_type}
                      </span>
                    </div>
                    {(log.old_value || log.new_value) && (
                      <div className="text-[11px] text-light-on-surface-variant break-words">
                        <span className="line-through opacity-75">{log.old_value || '—'}</span>
                        {' → '}
                        <span className="text-light-on-surface font-medium">{log.new_value || '—'}</span>
                      </div>
                    )}
                    <div className="flex items-center justify-between text-[11px] text-light-on-surface-variant">
                      <span>{log.reason || log.changed_by}</span>
                      <span className="font-mono tabular-nums">{formatDateVi(log.created_at)}</span>
                    </div>
                  </div>
                ))
              )}
              <button
                type="button"
                onClick={async () => {
                  try {
                    const refreshed = await api.getDocumentDetail(doc.id);
                    onDetailUpdated(refreshed);
                  } catch {
                    // ignore
                  }
                }}
                className="mt-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[12px] text-light-on-surface-variant hover:bg-light-surface-container"
              >
                <RefreshCw className="w-3.5 h-3.5" aria-hidden="true" />
                <span>Làm mới lịch sử</span>
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );

  return (
    <>
      <aside
        aria-label="Chi tiết và kiểm duyệt văn bản"
        className="hidden xl:flex flex-col w-[380px] shrink-0 border-l border-light-outline-variant h-full"
      >
        {bodyContent}
      </aside>

      {drawerOpen && (
        <div className="fixed inset-0 z-40 flex justify-end xl:hidden">
          <div
            className="fixed inset-0 bg-slate-900/35"
            aria-hidden="true"
            onClick={onCloseDrawer}
          />
          <aside
            aria-label="Bảng chi tiết văn bản"
            className="relative z-50 w-[380px] max-w-[92vw] h-full border-l border-light-outline-variant bg-light-surface-container-low shadow-lg"
          >
            {bodyContent}
          </aside>
        </div>
      )}
    </>
  );
}
