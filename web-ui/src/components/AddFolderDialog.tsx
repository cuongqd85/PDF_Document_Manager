import { useEffect, useRef, useState } from 'react';
import { FolderPlus, X } from 'lucide-react';
import { api } from '../lib/api';

interface AddFolderDialogProps {
  open: boolean;
  onClose: () => void;
  onAdded: () => void;
  onNotify: (msg: string) => void;
}

export function AddFolderDialog({ open, onClose, onAdded, onNotify }: AddFolderDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [path, setPath] = useState('');
  const [projectName, setProjectName] = useState('');
  const [projectCode, setProjectCode] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      setError(null);
      dlg.showModal();
    } else if (!open && dlg.open) {
      dlg.close();
    }
  }, [open]);

  const handleBackdropClick = (e: React.MouseEvent<HTMLDialogElement>) => {
    if (e.target === dialogRef.current) {
      onClose();
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!path.trim()) {
      setError('Vui lòng nhập đường dẫn thư mục hợp lệ trên máy.');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const res = await api.addFolder({
        path: path.trim(),
        project_name: projectName.trim() || undefined,
        project_code: projectCode.trim() || undefined,
      });
      onNotify(`Đã thêm thư mục: ${res.folder.effective_label}`);
      setPath('');
      setProjectName('');
      setProjectCode('');
      onAdded();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Không thêm được thư mục.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      onClose={onClose}
      onClick={handleBackdropClick}
      aria-labelledby="add-folder-title"
      className="pdm-dialog rounded-lg border border-light-outline-variant bg-light-surface p-0 w-[480px] max-w-[92vw] shadow-lg text-light-on-surface"
    >
      <form onSubmit={handleSubmit} className="flex flex-col">
        <div className="px-5 py-3.5 border-b border-light-outline-variant flex items-center justify-between">
          <h2 id="add-folder-title" className="font-headline text-[15px] font-semibold flex items-center gap-2">
            <FolderPlus className="w-4 h-4 text-light-primary" aria-hidden="true" />
            <span>Thêm thư mục quét PDF</span>
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Đóng hộp thoại"
            className="w-7 h-7 inline-flex items-center justify-center rounded hover:bg-light-surface-container text-light-on-surface-variant"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>

        <div className="p-5 flex flex-col gap-3.5">
          <div>
            <label htmlFor="folder-path-input" className="block text-[12px] font-medium mb-1">
              Đường dẫn thư mục *
            </label>
            <input
              id="folder-path-input"
              type="text"
              required
              value={path}
              onChange={(e) => setPath(e.target.value)}
              placeholder="VD: D:\HoSoDuAn\VanBanDen"
              className="w-full px-3 py-2 rounded bg-light-surface border border-light-outline-variant font-mono text-[12px] focus:border-light-primary"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label htmlFor="folder-proj-name" className="block text-[12px] font-medium mb-1">
                Tên dự án
              </label>
              <input
                id="folder-proj-name"
                type="text"
                value={projectName}
                onChange={(e) => setProjectName(e.target.value)}
                placeholder="VD: Cầu Sông Hồng"
                className="w-full px-3 py-2 rounded bg-light-surface border border-light-outline-variant text-[13px] focus:border-light-primary"
              />
            </div>
            <div>
              <label htmlFor="folder-proj-code" className="block text-[12px] font-medium mb-1">
                Mã dự án
              </label>
              <input
                id="folder-proj-code"
                type="text"
                value={projectCode}
                onChange={(e) => setProjectCode(e.target.value)}
                placeholder="VD: DA-01"
                className="w-full px-3 py-2 rounded bg-light-surface border border-light-outline-variant font-mono text-[12px] focus:border-light-primary"
              />
            </div>
          </div>

          {error && (
            <p role="alert" className="text-[12px] text-danger bg-danger-container px-3 py-2 rounded">
              {error}
            </p>
          )}
        </div>

        <div className="px-5 py-3 bg-light-surface-container-low border-t border-light-outline-variant flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-3.5 py-1.5 rounded border border-light-outline-variant bg-light-surface text-[13px] font-medium hover:bg-light-surface-container"
          >
            Hủy
          </button>
          <button
            type="submit"
            disabled={submitting}
            className="px-4 py-1.5 rounded bg-light-primary text-light-on-primary text-[13px] font-medium hover:opacity-90 disabled:opacity-50"
          >
            {submitting ? 'Đang thêm...' : 'Thêm thư mục'}
          </button>
        </div>
      </form>
    </dialog>
  );
}
