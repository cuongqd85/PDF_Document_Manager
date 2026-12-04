# BÁO CÁO TỔNG HỢP TRIỂN KHAI & KIỂM THỬ P1-A + P1-B — PDF Document Manager

## 1. Tổng quan trạng thái hoàn thành
Toàn bộ các hạng mục **Phần 1 (P1-A)** và **Phần 2 (P1-B)** đã được triển khai hoàn chỉnh, giữ nguyên tối ưu P0-A/P0-B/P0-C, User Edit, Field LOCK, Audit, Excel Export, không thay đổi migration SQL 001–004 và chưa build Portable EXE theo đúng yêu cầu.

---

## 2. Chi tiết Phần 1 (P1-A): Tối ưu luồng quét, sửa lỗi thực tế & Tạm dừng / Xóa

### 2.1. Phát hiện text layer lỗi font (TCVN3 / VNI / hỏng bảng mã) & fallback OCR
- `src/pdf_doc_manager/infrastructure/pdf/text_quality.py`: Bổ sung ngưỡng trong `TextQualityConfig` (`encoding_error_mojibake_min_ratio`, `min_words_for_partial_vn_accent_check`, `min_words_for_unaccented_vn_check`, `min_vn_accent_word_ratio`), loại trừ các ký tự UTF-8 tiếng Việt chuẩn khỏi `_MOJIBAKE_HINT_CHARS`, bổ sung nhận diện `B~c`, `BANQUANLYDI/`, từ khóa VNI (`Co6ng`, `va8n`, `d9i5nh`) và văn bản thiếu dấu UTF-8 -> trả về `TextQualityStatus.ENCODING_ERROR`, `needs_ocr = True` để thoát Fast Path sang OCR.
- `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`: Trong `should_run_header_ocr()`, kiểm tra lại chất lượng text layer cho trang `PDF_TEXT` và gắn cờ `CORRUPT_TEXT_LAYER_FONT` nếu hỏng bảng mã.

### 2.2. Bắt Số văn bản viết tay điền khoảng trống
- `src/pdf_doc_manager/infrastructure/extraction/doc_number_parser.py`: Mở rộng regex cho khoảng trắng/dấu chấm quanh `/` và `-`, ghép số dòng liền kề, cập nhật `compact_doc_number_separators()` chuẩn hóa `"12 /BQLDAĐS-DA5"` -> `"12/BQLDAĐS-DA5"`, và thêm `extract_blank_doc_number_suffix()`.
- `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`: Khi gặp `Số:   /SUFFIX` hoặc `doc_number` trống, bắt buộc bật vùng Header góc trái trên Trang 1 (`_run_left_header()` + `_focused_strip_candidates()` `--psm 7` + profile `adaptive`).

### 2.3. Chuẩn hóa Cơ quan ban hành 2 cấp theo Nghị định 30/2020/NĐ-CP
- `src/pdf_doc_manager/infrastructure/extraction/issuer_parser.py`: Nhận diện cặp cơ quan chủ quản (`BỘ...`, `ỦY BAN NHÂN DÂN...`, `TỔNG CÔNG TY...`) + đơn vị trực tiếp ban hành cấp dưới (`BAN QUẢN LÝ...`, `SỞ...`, `CỤC...`, `CHI CỤC...`) và ưu tiên lấy đúng đơn vị cấp dưới (`Ban Quản lý dự án Đường sắt`) với dấu cách chuẩn; đồng thời bảo toàn logic ghép địa danh cho `ỦY BAN NHÂN DÂN` + `TỈNH/XÃ...`.

### 2.4. Bỏ qua nhanh PDF phi văn bản ngay từ Trang 1 (Non-Administrative Fast-Skip)
- `src/pdf_doc_manager/domain/enums.py` & `src/pdf_doc_manager/ui/labels_vi.py`: Thêm `ReviewStatus.SKIPPED_NON_TEXT` (`"Phi văn bản"`) và `WarningCode.NON_ADMINISTRATIVE_PDF`.
- `src/pdf_doc_manager/infrastructure/extraction/non_admin_filter.py`: Cài đặt `assess_page1_administrative()` kiểm tra toàn bộ bộ từ khóa hành chính cơ bản & đếm từ có nghĩa / dấu hiệu bản vẽ.
- `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py` & `src/pdf_doc_manager/application/extraction_service.py`: Dừng ngay sau Trang 1 nếu là phi văn bản, bỏ qua `HeaderOcrAnalyzer` và trang 2..N, gắn trạng thái `SKIPPED_NON_TEXT` để không quét lại tự động; cho phép người dùng ép trích xuất lại thủ công (`force_reextract=True` hoặc `OcrMode.FORCE_ALL`).

### 2.5. Quét thông minh Trang đầu + Trang cuối & Tạm dừng / Hủy tức thì & Xóa an toàn
- `src/pdf_doc_manager/config.py`, `main_doc_ocr_orchestrator.py`, `ui/views/settings_view.py`, `documents_view.py`, `document_detail_dialog.py`: Bật mặc định `smart_early_stop_ocr = True` (`smart_early_stop_min_pages = 4`), OCR Trang 1 -> Trang cuối -> (Trang áp chót nếu thiếu người ký), dừng ngay khi đủ 5 trường cốt lõi; giữ nút `"OCR toàn bộ trang"`.
- `src/pdf_doc_manager/infrastructure/ocr/pipeline.py`, `tesseract_engine.py`, `header_ocr_analyzer.py`, `scan_service.py`, `ui/widgets/job_progress_panel.py`: Mở rộng `CancellationToken` (`pause/resume/cancel/kill_active_processes`), quản lý `_ACTIVE_PROCS` với `Popen` + `kill()`/`terminate()`, polling 0.05s hủy `ThreadPoolExecutor` và tiến trình `tesseract.exe` đang chạy dở (đo thực tế độ trễ sau lệnh hủy: `5.2 ms`).
- `src/pdf_doc_manager/infrastructure/db/repositories/document_repo.py`, `application/document_service.py`, `ui/workers/job_manager.py`, `ui/main_window.py`: Hủy job liên quan (`cancel_jobs_for_documents()`) trước khi xóa sạch đồng bộ trong 1 transaction (`documents_fts`, `ocr_page_results`, `ocr_runs`, `document_field_traces`, `document_audit_logs`, `document_pages`, `documents`), không xóa file PDF gốc trên ổ đĩa.

---

## 3. Chi tiết Phần 2 (P1-B): Tích hợp Gemini Vision API (Smart 3-Tier Routing)

### 3.1. Cấu hình & Giao diện cài đặt AI (lưu cục bộ, Offline-first)
- `src/pdf_doc_manager/config.py`: Thêm `AiConfig` (`enabled: bool = False` mặc định tắt, `api_keys: list[str]`, `model: str = "gemini-2.5-flash"`, `header_crop_ratio = 0.40`, `footer_crop_ratio = 0.40`, `render_dpi = 200`), helper `parse_api_keys()`, serialize vào `config.json` tương thích ngược.
- `src/pdf_doc_manager/domain/enums.py` & `src/pdf_doc_manager/ui/labels_vi.py`: Thêm `ExtractionMethod.AI_VISION` và `TextSource.AI_VISION` (`"Gemini Vision AI"`).
- `src/pdf_doc_manager/application/settings_service.py` & `src/pdf_doc_manager/ui/views/settings_view.py`: Thêm nhóm `"Cấu hình AI (Gemini Vision — Tùy chọn khi có mạng)"` với checkbox bật/tắt AI, combobox model (`gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-2.0-flash`), ô nhập nhiều API Key, nút `"Kiểm tra kết nối API"` và nhãn trạng thái kết nối.

### 3.2. Gemini Vision Client, Ghép ảnh Header+Footer & Xoay vòng API Key
- `src/pdf_doc_manager/infrastructure/ai/gemini_vision_client.py`:
  - `ApiKeyRotator`: Xoay vòng thread-safe danh sách API Key với cơ chế cooldown 60 giây khi gặp lỗi giới hạn tốc độ (`HTTP 429`).
  - `build_header_footer_composite_jpeg()`: Render Trang 1 (cắt 40% trên) + Trang cuối (cắt 40% dưới), ghép dọc thành 1 ảnh JPEG gọn nhẹ có vạch phân cách, không chạm file PDF gốc.
  - `GeminiVisionClient`: Gọi `generateContent` với Structured Outputs JSON (`responseMimeType="application/json"`, `responseSchema`), tự xoay vòng key khi gặp HTTP 429, ném `GeminiUnavailableError`/`GeminiApiError` khi mất mạng/HTTP 5xx để fallback mượt.
  - `build_extraction_result_from_ai_payload()`: Chuẩn hóa số văn bản, kiểm tra ngày ISO, đối chiếu dự án/nhóm hồ sơ, xử lý `SKIPPED_NON_TEXT` nếu `is_administrative_document=false`, và chấm điểm qua `DocumentCrossValidator`.

### 3.3. Luồng phân tầng thông minh (Smart 3-Tier Routing) & Review AI
- `src/pdf_doc_manager/application/extraction_service.py`:
  - **Tầng 1 (PDF text layer sạch):** `_is_clean_tier1_text_document()` xác nhận `PDF_TEXT` đạt chuẩn -> luôn chạy Offline Fast Path (0 API call, 0 Tesseract).
  - **Tầng 2 (PDF scan / lỗi font / trống số đầu / có annotation header):** Nếu người dùng BẬT AI và có API key, gửi ảnh ghép Header+Footer tới Gemini Vision (bỏ qua hoàn toàn Tesseract); nếu TẮT AI hoặc mất mạng/lỗi API, tự động fallback về luồng Tesseract Offline P1-A mà không báo lỗi gián đoạn.
  - **Tầng 3 (Nút trên màn hình Review):** `extract_document_with_ai()`, `JobType.AI_EXTRACT_BATCH`, nút `"Trích xuất lại bằng AI"` (tài liệu đang xem) và `"Trích xuất AI nhóm Bắt buộc kiểm tra"` trong `src/pdf_doc_manager/ui/views/review_view.py`, `ui/workers/job_manager.py`, `ui/main_window.py`.
  - **Bảo vệ LOCK:** Cả Tầng 2 và Tầng 3 đều áp dụng kết quả thông qua `locked_set`, tuyệt đối không ghi đè các trường đã khóa tay.

---

## 4. Kết quả kiểm thử & Kiểm chứng file thực tế

### 4.1. Toàn bộ Automated Test Suite (`pytest -q`)
- Kết quả sau chỉnh sửa cuối cùng: **171 passed in 54.70s** (0 failed, 0 skipped).
- Các file kiểm thử P1-A & P1-B chính:
  - `tests/unit/test_p1a_smart_ocr_cancel_delete.py` (3 tests PASS: Early-Stop Trang đầu+Trang cuối + `FORCE_ALL`, Hủy/Tạm dừng `< 500ms`, Xóa DB/FTS5 nguyên tử giữ nguyên PDF).
  - `tests/unit/test_p1a_four_accuracy_rules.py` (4 tests PASS: Lỗi font TCVN3/VNI fallback OCR, Số viết tay `12 /BQLDAĐS-DA5`, Cơ quan cấp dưới `BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT`, Fast-Skip phi văn bản Trang 1).
  - `tests/unit/test_p1b_gemini_vision_routing.py` (5 tests PASS: `AiConfig`, ghép ảnh JPEG Header+Footer, xoay vòng key HTTP 429 + `test_connection()`, Smart 3-Tier Routing Tầng 1/2/3 + fallback + bảo vệ LOCK, Qt UI `SettingsView` & `ReviewView`).
  - `tests/unit/test_imports.py` (PASS: cô lập kết nối mạng hoàn toàn trong `infrastructure/ai/`, phần còn lại 100% offline).

### 4.2. Kiểm chứng 2 PDF mẫu thực tế (trên thư mục tạm riêng, đã dọn sạch)
- **UBND Bắc Ninh (`1` trang):** `doc_number = "8291/UBND-KTN"`, `issue_date = "2026-07-29"`, `issuer = "Ủy ban nhân dân tỉnh Bắc Ninh"`, `signer = "Nguyễn Trung Trực"` (`sha256_bn_unchanged = true`).
- **UBND Cẩm Lý (`2` trang):** `doc_number = "59/TB-UBND"`, `issue_date = "2026-11-12"`, `issuer = "ỦY BAN NHÂN DÂN XÃ CẨM LÝ"`, `signer = "Phạm Trí Nam"` (`sha256_cl_unchanged = true`).
- Thư mục tạm `%TEMP%\pdfdm_p1ab_final_real` đã xóa sạch (`Test-Path` = `False`).
