# BÁO CÁO TỐI ƯU HIỆU NĂNG P0-A — PDF Document Manager (v1.0.0)

- **Ngày báo cáo:** 2026-11-27
- **Phạm vi:** Tối ưu **P0-A** (Fast Path PDF text layer, Skip tài liệu không thay đổi theo SHA-256 + phiên bản pipeline, Cache trạng thái Tesseract toàn cục thread-safe).
- **Ràng buộc đã tuân thủ:** Không thay OCR engine, không tích hợp ScanIndex, không đổi FTS5/Tantivy, không thêm tính năng UI, không triển khai P0-B/P0-C, không build Portable, giữ nguyên User Edit/LOCK/Review/Audit/Traceability/Search/Classification/Excel Export, không chỉnh sửa PDF nguồn.

---

## 1. Các file đã sửa / thêm mới

1. `src/pdf_doc_manager/constants.py`
   - Thêm `EXTRACTION_PIPELINE_VERSION = "3.2.0"` và các khóa metadata theo dõi phiên bản trích xuất (`_extracted_sha256`, `_extraction_pipeline_version`, `_extracted_with_header_ocr`, `_needs_reextract`).
2. `src/pdf_doc_manager/infrastructure/ocr/tesseract_engine.py`
   - Thêm `_GLOBAL_STATUS_LOCK`, `_GLOBAL_STATUS_CACHE`, `clear_status_cache()`, `_clone_status()`, `_has_instance_overrides()`.
   - Tối ưu `check_status()` theo cơ chế double-checked locking bên trong lock (chỉ gọi `--version` và `--list-langs` 1 lần duy nhất cho toàn process với mỗi cấu hình, trả bản sao an toàn đa luồng, đồng thời cô lập khi test monkeypatch trên instance).
3. `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`
   - Bổ sung tham số `annot_info` và Fast Path trong `should_run_header_ocr()` cho trang `PDF_TEXT`.
4. `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py`
   - Bổ sung Fast Path trong `prepare_main_document_pages()` cho tài liệu `TEXT` đã có đủ trang `PDF_TEXT` trong DB (tránh mở lại PDF và tránh gọi `check_status()` không cần thiết).
   - Chuyển `self.ocr_engine.check_status()` vào `ensure_run()` để chỉ kiểm tra khi thực sự phát sinh trang cần OCR.
5. `src/pdf_doc_manager/application/extraction_service.py`
   - Thêm `is_document_up_to_date()`, `mark_needs_reextract()`, `_build_cached_result_from_doc()`, tham số `force_reextract`.
   - Kiểm tra `HeaderOcrAnalyzer.should_run_header_ocr()` trước khi khởi tạo/kiểm tra `OcrEngineFactory`.
   - Tái sử dụng 1 `pdf_engine` và 1 `ocr_engine` dùng chung trong `extract_document_with_main_doc_ocr()` và `extract_folder()`.
6. `src/pdf_doc_manager/ui/workers/job_manager.py`
   - Tái sử dụng `ocr_svc.ocr_engine` và `pdf_engine` trong `BackgroundJobWorker`.
   - Bỏ qua tài liệu không thay đổi trong `_run_extract_folder()`, giữ `force_reextract=True` cho các thao tác chạy lại chủ động (`EXTRACT_DOCUMENT`, `RETRY_FAILED`, `OCR_BATCH`, `OCR_FILE`).
7. `tests/unit/test_p0a_performance_optimizations.py`
   - Thêm 4 unit tests kiểm tra: Fast Path PDF text layer, giữ Header OCR khi thiếu/có header annotation, cơ chế skip & bảo toàn LOCK khi đổi nội dung / ép chạy lại / tăng pipeline version, và cache Tesseract đa luồng.

---

## 2. Những tối ưu đã thực hiện

### 2.1. Fast Path cho PDF có text layer tốt
- Ở `MainDocumentOcrOrchestrator.prepare_main_document_pages()`: khi `doc.pdf_type == TEXT`, `needs_ocr == False`, mọi trang trong DB đều có `text_source == PDF_TEXT` đạt chuẩn chất lượng text và `mode != FORCE_ALL`, bỏ qua mở lại PDF và bỏ qua gọi `TesseractOcrEngine.check_status()`.
- Ở `HeaderOcrAnalyzer.should_run_header_ocr()` & `ExtractionService.extract_document()`: trên trang `PDF_TEXT`, chỉ kích hoạt Header OCR khi có bằng chứng thực sự:
  - Có annotation ở vùng header (`header_annot_count > 0`);
  - Thiếu `doc_number` / placeholder (`blank_doc_number_placeholder`) / `doc_number` `REVIEW_REQUIRED` hoặc confidence `< 0.85`;
  - Thiếu `issue_date` / `issue_date` `REVIEW_REQUIRED` hoặc confidence `< 0.85`;
  - Có xung đột nguồn/trường (`TEXT_SOURCE_CONFLICT`, `DOC_NUMBER_CONFLICT`, `ISSUE_DATE_CONFLICT`).
- PDF text layer tốt không render PDF, không chạy OpenCV preprocessing, không tạo/gọi Tesseract.

### 2.2. Không xử lý lại tài liệu không thay đổi
- Lưu dấu trong `documents.pdf_metadata_json` (không thay đổi schema DB/migration): `_extracted_sha256`, `_extraction_pipeline_version`, `_extracted_ocr_pages_count`, `_extracted_with_header_ocr`.
- `ExtractionService.is_document_up_to_date()` kiểm tra đồng thời `sha256` (kèm xác minh `file_size`/`mtime_ns` trên đĩa và tính lại SHA-256 nếu kích thước/mtime thay đổi), `EXTRACTION_PIPELINE_VERSION`, số trang đã OCR và cờ `_needs_reextract`.
- Nếu tệp và pipeline không thay đổi: bỏ qua render, OpenCV, OCR, extraction/classification và không ghi lặp DB/FTS5.
- Khi người dùng yêu cầu chạy lại (`force_reextract=True`, `OcrMode.FORCE_ALL`, `mark_needs_reextract()`), file thay đổi SHA-256, hoặc nâng phiên bản pipeline: hệ thống tự động chạy lại và bảo toàn nguyên vẹn User Edit và Field LOCK.

### 2.3. Tối ưu Tesseract
- Cache `check_status()` an toàn đa luồng ở cấp process theo khóa `(configured_cmd, configured_tessdata_dir, TESSDATA_PREFIX)`, trả bản sao `OcrRuntimeStatus` để tránh chia sẻ list mutable giữa các luồng.
- Truyền `ocr_engine` dùng chung trong `BackgroundJobWorker` và `ExtractionService`.

---

## 3. Kết quả test

- **Pytest toàn dự án (`pytest -q`):** **`151 passed in 47.93s`** (`0 failed`, `0 skipped`; gồm 147 tests hiện có + 4 tests P0-A mới).
- **Xác minh 2 PDF thực tế giữ nguyên 100% chất lượng metadata:**
  - **PDF Cẩm Lý (`59/TB-UBND`):** `doc_number="59/TB-UBND"`, `issue_date="2026-11-12"`, `doc_type="Thông báo"`, `issuer_name="ỦY BAN NHÂN DÂN XÃ CẨM LÝ"`, `signer_name="Phạm Trí Nam"`, `signer_title="CHỦ TỊCH"`, giữ nguyên trích yếu gốc (`"...trong phạm vị giải phóng mặt bằng..."`), `document_group="GPMB"`.
  - **PDF Bắc Ninh (`8291/UBND-KTN`):** `doc_number="8291/UBND-KTN"`, `issue_date="2026-07-29"`, `doc_type="Công văn"`, `issuer_name="Ủy ban nhân dân tỉnh Bắc Ninh"`, `signer_name="Nguyễn Trung Trực"`, `signer_title="PHÓ CHÁNH VĂN PHÒNG"`, `summary="V/v khẩn trương hoàn thành công tác bồi thường GPMB dự án cầu đường sắt Câm Lý"`, `document_group="GPMB"`.
- **Toàn vẹn PDF nguồn (SHA-256 không đổi):**
  - PDF Bắc Ninh: `8C348ED93A12707EE1232BB6CA6E429954057BA6EA757637620BDAF3AE7D5E67`
  - PDF Cẩm Lý: `86B8335D1F100AE1819A9FC7398518897287DD0736273382B4DE789826AB3950`

---

## 4. Benchmark trước / sau P0-A

*(Môi trường: Windows 10 x64, Intel Core i7-4770 @ 3.40 GHz, 16 GB RAM, Tesseract 5.5.3 `vie+eng`, thư mục benchmark tạm riêng biệt đã dọn sạch sau khi đo)*

### 4.1. Lần chạy đầu (Cold: Scan + Extract)

| Kịch bản | Trước (Tổng / TB) | Sau P0-A (Tổng / TB) | Cải thiện | Render (Trước → Sau) | OCR calls (Trước → Sau) | Preproc (Trước → Sau) | Tesseract subproc `Tổng (OCR+Meta)` |
|---|---:|---:|---:|---:|---:|---:|---|
| **1. `01_good_text.pdf` (1p text sạch)** | `1,832.1 ms` | **`143.9 ms`** | **12.7×** | `1 → 0` | `1 → 0` | `2 → 0` | `5 (1+4)` → **`0 (0+0)`** |
| **2. Cẩm Lý (`59/TB-UBND`, 2p ký số + annot)** | `3,463.6 ms` | **`2,486.9 ms`** | **1.39×** | `1 → 1` | `2 → 2` | `1 → 1` | `6 (2+4)` → **`4 (2+2)`** |
| **3. Bắc Ninh (`8291/UBND-KTN`, 1p scan)** | `8,258.6 ms` | **`7,044.4 ms`** | **1.17×** | `2 → 2` | `10 → 10` | `10 → 10` | `14 (10+4)` → **`12 (10+2)`** |
| **4. Bộ 100 PDF text (`01_good_text.pdf` × 100)** | **`204,525.5 ms`** (`2,045 ms/file`) | **`12,572.6 ms`** (`125.73 ms/file`) | **16.27×** | `100 → 0` | `100 → 0` | `200 → 0` | `500 (100+400)` → **`0 (0+0)`** |

- **CPU/RAM đo được:**
  - Bộ 100 PDF text: Python CPU time là `1,531.2 ms` cho toàn bộ 100 tài liệu (`~15.3 ms/file`).
  - Peak RSS tiến trình Python trong phiên benchmark P0-A: `276.4 MB`, sau giải phóng còn `58.2 MB` (trước P0-A: `303.4 MB` peak / `84.8 MB` sau OCR).

### 4.2. Lần chạy lại khi tài liệu không thay đổi (Warm: Re-scan + Extract)

| Kịch bản | Trước (ms) | Sau P0-A (ms) | Cải thiện | Render / OCR / Preproc / Subproc | DB upsert & FTS sync |
|---|---:|---:|---:|---|---|
| **1. `01_good_text.pdf`** | `2,113.4 ms` | **`59.5 ms`** | **35.5×** | `0 / 0 / 0 / 0` (trước: `1/1/1/5`) | `0` upsert / `0` FTS |
| **2. Cẩm Lý (`59/TB-UBND`)** | `2,902.7 ms` | **`59.7 ms`** | **48.6×** | `0 / 0 / 0 / 0` (trước: `1/2/1/6`) | `0` upsert / `0` FTS |
| **3. Bắc Ninh (`8291/UBND-KTN`)** | `3,908.8 ms` | **`58.5 ms`** | **66.8×** | `0 / 0 / 0 / 0` (trước: `1/9/9/13`) | `0` upsert / `0` FTS |
| **4. Bộ 100 PDF text layer** | — | **`5,476.1 ms`** (`54.76 ms/file`) | **~38×** | `0 / 0 / 0 / 0` | `0` upsert / `0` FTS |

---

## 5. Các vấn đề còn tồn tại & Đề xuất bước tiếp theo

1. **Hiệu năng PDF scan lần đầu (chạy lạnh):** Bắc Ninh vẫn mất `7,044 ms` với `2` lần render toàn trang (`300 DPI` ở Phase 2 + `400 DPI` ở Header OCR), `10` lần gọi `ocr_image` và `234 ms` tại `analyze_document_layout()`.
2. **Batch import & Search quy mô lớn:**
   - Bộ 100 PDF text khi chạy lần đầu vẫn chạy tuần tự (`5.98s` scan + `6.59s` extract, ghi lặp `fts_sync` 200 lần và transaction riêng từng file).
   - `search_fts_with_snippets()` còn vòng lặp N+1 SQL query (`~110 ms` ở 1,000 docs), `quick_search` dùng `LIKE '%...%'`, và `PdfViewerWidget` render đồng bộ trên GUI thread.
3. **Đề xuất bước tiếp theo:**
   - **P0-B:** Dùng `bitmap.to_numpy()` + tái sử dụng buffer ảnh trang 1 (giảm còn 1 lần render duy nhất), phẳng hóa ThreadPool OCR (`<= 4` workers), tối ưu `analyze_document_layout()`, sửa N+1 query trong `search_fts_with_snippets()` và chuyển `quick_search` sang FTS5.
   - **P0-C / P1:** Kiểm tra `ocr_cache` trước bước render/preprocess, cache kết quả `HeaderOcrAnalyzer`, gộp batch transaction và đưa render PDF Viewer ra khỏi GUI thread.
