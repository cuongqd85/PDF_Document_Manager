# BÁO CÁO TRIỂN KHAI & KIỂM THỬ GIAI ĐOẠN P1-A — PDF Document Manager

## 1. Tổng quan mục tiêu P1-A

1. **Quét thông minh (Smart Early-Stop OCR: Trang đầu + Trang cuối):** Bật mặc định cho luồng tự động trên PDF scan nhiều trang (`>= 4` trang); vẫn giữ tùy chọn chạy **"OCR toàn bộ trang"** khi cần đọc toàn văn.
2. **Tạm dừng / Hủy tức thì (Pause / Cancel < 500ms):** Kiểm tra cờ dừng ở mọi điểm ngắt, hủy futures chưa chạy trong `ThreadPoolExecutor` và ngắt tức thì tiến trình `tesseract.exe` đang chạy dở.
3. **Xóa tài liệu triệt để trong CSDL (Atomic Delete):** Tự động hủy job liên quan trước khi xóa, xóa sạch nguyên tử trên toàn bộ bảng CSDL + FTS5 trong 1 transaction và giữ nguyên file PDF nguồn trên ổ đĩa.

---

## 2. Chi tiết thay đổi theo từng hạng mục

### 2.1. Smart Early-Stop OCR (Trang đầu + Trang cuối) & Tùy chọn OCR toàn bộ trang
- `src/pdf_doc_manager/config.py`: Bổ sung `smart_early_stop_ocr: bool = True` và `smart_early_stop_min_pages: int = 4` vào `OcrConfig` (hỗ trợ validate `>= 2` và tương thích load/save JSON).
- `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py`:
  - Thêm `MainDocumentOcrOrchestrator._check_core_metadata()` kiểm tra đủ 5 trường cốt lõi (`doc_number`, `issue_date`, `issuer_name`, `summary`, `signer_name`) và kiểm tra riêng `signer_name`.
  - Khi bật Smart Early-Stop trên PDF `>= 4` trang (không phải `OcrMode.FORCE_ALL`): ưu tiên OCR **Trang 1** -> **Trang cuối** -> (**Trang áp chót** nếu trang cuối thiếu `signer_name`). Khi đã đủ 5 trường cốt lõi, dừng ngay và bỏ qua các trang giữa (`stopped_early_ocr=True`), cập nhật `MainDocumentBoundary` (`start_page`, `end_page`, `main_pages`, `skipped_pages`).
  - Nếu vẫn thiếu trường cốt lõi, tự động quay về quét tuần tự kết hợp phát hiện ranh giới phụ lục/bản vẽ như trước.
- `src/pdf_doc_manager/application/extraction_service.py`: Truyền `cancellation_token` và cờ `smart_early_stop` vào `extract_document()` / `extract_document_with_main_doc_ocr()`, hủy ghi CSDL nếu job đã bị hủy hoặc tạm dừng.
- `src/pdf_doc_manager/ui/views/settings_view.py`, `src/pdf_doc_manager/ui/views/documents_view.py`, `src/pdf_doc_manager/ui/views/document_detail_dialog.py`:
  - Thêm checkbox `chk_smart_early_stop` trong phần Cài đặt OCR.
  - Giữ tùy chọn tường minh **"OCR toàn bộ trang"** (`OcrMode.FORCE_ALL`) trong menu ngữ cảnh và hộp thoại chi tiết tài liệu (khi chạy sau Smart Early-Stop, các trang `[1, N]` đã có trong `ocr_cache` được tái sử dụng không cần OCR lại, chỉ OCR bổ sung các trang ở giữa).

### 2.2. Cơ chế Tạm dừng / Hủy tức thì (< 500ms)
- `src/pdf_doc_manager/infrastructure/ocr/pipeline.py`: Mở rộng `CancellationToken` với `pause()`, `resume()`, `is_paused()`, `should_stop()`, `wait_if_paused()`, `register_process()`, `unregister_process()`, `kill_active_processes()`; truyền `cancellation_token` vào `_run_page_with_retries()` và `ocr_image()`.
- `src/pdf_doc_manager/infrastructure/ocr/tesseract_engine.py`:
  - Chuyển `_run_ocr_subprocess()` từ `subprocess.run` sang `subprocess.Popen` có đăng ký vào `_ACTIVE_PROCS` và hàm `kill_all_active_processes()` (`terminate()` / `kill()`).
  - Polling semaphore theo chu kỳ `0.05s` để phản hồi hủy ngay cả khi đang chờ slot worker, trả về `OcrStatus.CANCELLED` trong `ocr_image()`.
  - Giữ tương thích với test mock `_run_subprocess` của `test_ocr_engine.py`.
- `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`:
  - Bổ sung kiểm tra `_token_should_stop()` xuyên suốt `analyze_and_reconcile()`, `_run_left_header()`, `_run_right_header()`, `_eval_summary_pass()`, `_focused_strip_candidates()`, `_run_ocr_with_profile()`.
  - Thay `wait()` chặn cứng trong `ThreadPoolExecutor` bằng vòng chờ `0.05s` có kiểm tra cờ dừng, gọi `pool.shutdown(wait=False, cancel_futures=True)` và `kill_active_processes()` khi bị hủy/tạm dừng.
- `src/pdf_doc_manager/application/scan_service.py`: Hỗ trợ tạm dừng (`ScanJobStatus.PAUSED`, flush batch + `wait_if_paused()`) và hủy (`ScanJobStatus.CANCELLED`, flush batch) ngay trong `scan_folder()`.
- `src/pdf_doc_manager/ui/widgets/job_progress_panel.py`, `src/pdf_doc_manager/ui/workers/job_manager.py`, `src/pdf_doc_manager/ui/main_window.py`:
  - Thêm nút `"Tạm dừng"` / `"Tiếp tục"` (`btn_pause`, signal `pause_toggled`) bên cạnh nút Hủy.
  - Cập nhật `BackgroundJobWorker` kiểm tra Pause/Resume/Cancel ở ranh giới từng tài liệu và truyền `CancellationToken` xuống sâu tới Tesseract/Header OCR.

### 2.3. Xóa tài liệu triệt để trong CSDL (Atomic Delete)
- `src/pdf_doc_manager/ui/workers/job_manager.py`: Thêm `UiJobManager.cancel_jobs_for_documents()` hủy mọi job đang chạy hoặc đang chờ chạm tới tài liệu sắp xóa.
- `src/pdf_doc_manager/infrastructure/db/repositories/document_repo.py`: Thêm `delete_documents()` và `delete_document()` xóa sạch trong **1 transaction nguyên tử** trên các bảng: `documents_fts`, `ocr_page_results`, `ocr_runs`, `document_field_traces`, `document_audit_logs`, `document_pages`, `documents` (đồng thời gỡ tham chiếu `duplicate_of_doc_id`).
- `src/pdf_doc_manager/application/document_service.py`: Thêm `delete_documents()` và `delete_document()` nhận callback `cancel_jobs_cb`, chỉ xóa dữ liệu CSDL/FTS5 và **không xóa file PDF gốc trên ổ đĩa**.
- `src/pdf_doc_manager/ui/views/documents_view.py`, `src/pdf_doc_manager/ui/main_window.py`: Gắn nút & menu ngữ cảnh `"Xóa khỏi CSDL"` kèm hộp thoại xác nhận trước khi thực thi.

---

## 3. Kết quả kiểm thử & Benchmark thực tế

### 3.1. Toàn bộ Automated Test Suite
- Lệnh chạy sau chỉnh sửa mã nguồn cuối cùng: `.venv\Scripts\python.exe -m pytest -q`
- Kết quả quan sát được: **162 passed in 48.24s** (0 failed, 0 skipped), gồm đầy đủ:
  - Test suite mới `tests/unit/test_p1a_smart_ocr_cancel_delete.py` (3 test case: Smart Early-Stop `[1, 8]` & `[1, 8, 7]` + `FORCE_ALL` tận dụng cache; Cancel/Pause `< 500ms` ngắt `ThreadPool` & `tesseract.exe`; Atomic DB/FTS5 Delete giữ nguyên file PDF nguồn).
  - Toàn bộ test P0-A, P0-B, P0-C, Phase 1–6, Qt UI, Backup/Restore, Excel Export, Bugfixes.
  - Điều chỉnh `tests/integration/test_phase3_main_doc_boundary.py` (`smart_early_stop_ocr = False`) cho riêng test kiểm tra ranh giới bản vẽ tuần tự 1..5.

### 3.2. Benchmark thực tế (Tesseract 5 sống & SQLite thật trên thư mục tạm tách biệt)
Thư mục tạm `%TEMP%\pdfdm_p1a_bench` đã được dọn dẹp sạch sau khi chạy (`Test-Path` trả về `False`).

1. **So sánh PDF hành chính 8 trang (scan ảnh) — Tắt vs Bật Smart Early-Stop OCR:**
   - **Full 8 trang (`smart_early_stop_ocr = False`):**
     - Thời gian xử lý: `12,950.6 ms` (~12.95 giây)
     - Số trang OCR: `8` (`main_pages: [1, 2, 3, 4, 5, 6, 7, 8]`)
     - Kết quả trích xuất: `doc_number = "8291/UBND-KTN"`, `issue_date = "2026-07-29"`, `signer = "Nguyễn Trung Trực"`
   - **Smart Early-Stop First+Last (`smart_early_stop_ocr = True`):**
     - Thời gian xử lý: `4,018.2 ms` (~4.02 giây)
     - Số trang OCR: `2` (`main_pages: [1, 8]`, `skipped_pages: [2, 3, 4, 5, 6, 7]`)
     - Kết quả trích xuất: `doc_number = "8291/UBND-KTN"`, `issue_date = "2026-07-29"`, `signer = "Nguyễn Trung Trực"` (đạt 100% độ chính xác 5 trường cốt lõi)
     - **Mức tăng tốc đo được:** **3.22x** (giảm 69.0% thời gian xử lý và bỏ qua 6/8 trang giữa).

2. **Kiểm tra độ trễ Hủy (Live Cancel `tesseract.exe` trên dữ liệu chưa cache):**
   - Tín hiệu `token.cancel()` gửi sau `350 ms` khi đang OCR toàn văn:
   - Tổng thời gian kết thúc: `355.2 ms` -> **Độ trễ dừng sau tín hiệu hủy: `5.2 ms`** (đạt yêu cầu `< 500 ms`, trạng thái trả về: `CANCELLED`).

3. **Kiểm tra 2 PDF thực tế của người dùng (bản sao tạm, PDF < 4 trang giữ nguyên đầy đủ trang):**
   - **UBND Bắc Ninh (`1` trang):** `doc_number = "8291/UBND-KTN"`, `issue_date = "2026-07-29"`, `signer = "Nguyễn Trung Trực"`
   - **UBND Cẩm Lý (`2` trang):** `doc_number = "59/TB-UBND"`, `issue_date = "2026-11-12"`, `signer = "Phạm Trí Nam"`
   - **Toàn vẹn file nguồn (`sha256_sources_unchanged = true`):**
     - Bắc Ninh SHA-256: `8C348ED93A12707EE1232BB6CA6E429954057BA6EA757637620BDAF3AE7D5E67` (Không đổi)
     - Cẩm Lý SHA-256: `86B8335D1F100AE1819A9FC7398518897287DD0736273382B4DE789826AB3950` (Không đổi)

---

## 4. Ràng buộc tuân thủ P1-A
- Giữ nguyên toàn bộ tối ưu P0-A, P0-B, P0-C, User Edit, Field LOCK, Audit và Excel Export: **ĐẠT**.
- Không tích hợp Gemini API (dành riêng cho P1-B): **ĐẠT**.
- Không sửa schema migration SQL `001`–`004`: **ĐẠT**.
- Không build Portable EXE trong giai đoạn P1-A: **ĐẠT**.
- Dữ liệu thật & 2 file PDF gốc không bị thay đổi: **ĐẠT**.
