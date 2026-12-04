# BÁO CÁO TỐI ƯU HIỆU NĂNG P0-C — DATABASE, SEARCH (FTS5 / QUICK SEARCH) & CACHING

- **Ngày thực hiện:** 2026-11-27
- **Phạm vi:** Giai đoạn **P0-C** (tối ưu truy vấn SQLite, loại bỏ N+1 trong tìm kiếm FTS5, tối ưu `quick_search`, gộp giao dịch ghi hàng loạt, tránh sync FTS5 trùng lặp, kiểm tra `ocr_cache` trước bước render/preprocess).
- **Ràng buộc tuân thủ:** Giữ nguyên SQLite FTS5 (không dùng Tantivy), không phá vỡ migration `001–004`, giữ Tesseract 5, không tích hợp ScanIndex, không sửa UI, không sửa PDF nguồn, chưa build Portable EXE.

---

## 1. Danh sách file đã sửa / tạo mới

### File đã sửa (10 file)
1. `src/pdf_doc_manager/infrastructure/db/connection.py`
2. `src/pdf_doc_manager/infrastructure/db/repositories/document_repo.py`
3. `src/pdf_doc_manager/infrastructure/db/repositories/job_repo.py`
4. `src/pdf_doc_manager/infrastructure/db/repositories/ocr_repo.py`
5. `src/pdf_doc_manager/infrastructure/ocr/cache.py`
6. `src/pdf_doc_manager/infrastructure/ocr/pipeline.py`
7. `src/pdf_doc_manager/application/scan_service.py`
8. `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py`
9. `src/pdf_doc_manager/application/extraction_service.py`
10. `src/pdf_doc_manager/ui/workers/job_manager.py`

### File tạo mới (2 file)
1. `tests/unit/test_p0c_db_search_and_cache.py` — 4 unit/integration tests chuyên biệt cho P0-C.
2. `docs/P0C_PERFORMANCE_REPORT.md` — báo cáo kết quả P0-C.

---

## 2. Các tối ưu P0-C đã thực hiện

### 2.1. Khắc phục N+1 SQL queries trong `search_fts_with_snippets()`
- **Trước P0-C:** Sau truy vấn `documents_fts MATCH ?`, hàm lặp từng kết quả và chạy `SELECT ... FROM document_pages WHERE document_id = ?` (100 kết quả = **101 câu lệnh SQL**).
- **Sau P0-C (`document_repo.py`):** Gộp toàn bộ ID kết quả vào **01** truy vấn duy nhất:
  `SELECT document_id, MIN(page_number) AS matched_page FROM document_pages WHERE document_id IN (...) AND (...) GROUP BY document_id`.
- Tổng số truy vấn SQL mức ứng dụng cho mỗi lần tìm kiếm giảm xuống cố định **2 câu lệnh** (hoặc 1 nếu 0 kết quả).

### 2.2. Tối ưu `quick_search` trong `query_documents()` (loại bỏ quét toàn bảng `document_pages`)
- **Trước P0-C:** `quick_search` chạy `EXISTS (SELECT 1 FROM document_pages dp WHERE dp.document_id = d.id AND (... LIKE '%...%'))`, buộc SQLite quét tuần tự `document_pages`.
- **Sau P0-C (`document_repo.py`):**
  - Chuyển sang lọc bằng `d.id IN (SELECT document_id FROM documents_fts WHERE documents_fts MATCH ?)` kết hợp `_build_quick_search_fts_expr()` (hỗ trợ có dấu, không dấu, tách dấu `/`/`-`/khoảng trắng và biến thể liền ký tự).
  - Giữ fallback nhẹ ngay trên bảng `documents` (`UPPER(REPLACE(REPLACE(REPLACE(...))) LIKE ?` và `d.file_name LIKE ?`) để bảo đảm tương thích ngược cả với các dòng dữ liệu cũ chưa rebuild FTS5.
  - Bổ sung chỉ mục hóa biến thể số văn bản bỏ ký tự phân cách (`59TBUBND`, `8291UBNDKTN`) và `file_name` vào `_sync_fts_in_tx()`.

### 2.3. Tối ưu kết nối SQLite, chỉ mục an toàn, ghi DB hàng loạt & loại bỏ FTS5 sync trùng lặp
- **`connection.py`:**
  - Tái sử dụng kết nối đọc WAL (`isolation_level=None`) theo từng thread (`_read_conns`), giảm chi phí mở/đóng SQLite connection + PRAGMA lặp lại; đóng sạch toàn bộ read/write connections trong `close()` và `replace_database_from()`.
  - Bổ sung `_ensure_performance_indexes()` chạy `CREATE INDEX IF NOT EXISTS` an toàn sau migration (`idx_documents_file_name`, `idx_documents_updated_at`, `idx_ocr_cache_lookup`), giữ nguyên `schema_migrations` (`001–004`).
- **`document_repo.py` & `job_repo.py`:**
  - Thêm `upsert_documents_batch()`, `touch_scanned_many()`, `sync_fts_document()`, `sync_fts_missing_for_folder()`, `add_items_and_update_job()`, và tùy chọn `sync_fts: bool = True`, `audit_entry` trên `upsert_document()`.
- **`scan_service.py`, `main_doc_ocr_orchestrator.py`, `extraction_service.py`, `job_manager.py`:**
  - `ScanService`: pre-load `existing_by_path` 1 lần/thư mục; gộp ghi `upsert_documents_batch`, `touch_scanned_many`, `add_items_and_update_job` theo lô `batch_commit_size=25`; hỗ trợ `defer_fts_sync=True` trong `SCAN_AND_EXTRACT_FOLDER` (kèm safety net `sync_fts_missing_for_folder()`).
  - `ExtractionService` & `MainDocumentOcrOrchestrator`: truyền `sync_fts=False` cho `apply_ocr_page_updates()` trước bước `extract_document()` (tránh sync FTS5 2 lần cho cùng 1 file); gộp `upsert_document` + `AuditLogEntry` vào cùng 1 transaction; pre-load `folder`, `projects`, `aliases_by_project` 1 lần/thư mục qua `load_folder_extraction_context()`.

### 2.4. Kiểm tra `ocr_cache` hợp lệ TRƯỚC bước render PDF & tiền xử lý OpenCV
- **`ocr_repo.py` & `cache.py`:** Thêm `OcrRepository.find_cache_entry()` (khai thác `idx_ocr_cache_lookup`) và `OcrCacheManager.find_before_render()` khớp `(file_sha256, page_number, engine, engine_version, language, dpi, ocr_config_signature, profile_prefixes)`.
- **`pipeline.py`:** Trong `_run_page_with_retries()`, kiểm tra `find_before_render()` ngay đầu vòng lặp trước `render_page_bgr()`/`render_page_image()` và trước `ImagePreprocessor` -> cache hit trả kết quả `CACHE_HIT` trực tiếp với **0 lần render**, **0 lần OpenCV**, **0 lần Tesseract**.

---

## 3. Kết quả kiểm thử

### 3.1. Toàn bộ test suite (`pytest -q`)
- **Kết quả:** **`159/159 passed`** trong **`45.17s`** (155 test hiện có + 4 test mới trong `tests/unit/test_p0c_db_search_and_cache.py`).
- **Đã xác nhận PASS:** Database integrity (`["ok"]`), Migrations (`001–004`), FTS5 sync, `quick_search` không quét `document_pages`, pre-render `ocr_cache` hit/invalidation, User Edit + Field LOCK bảo toàn sau re-extract, và Excel Export (`OpenPyxlExcelExporter`).

### 3.2. Kiểm thử thực tế trên 2 PDF gốc (Read-only, thư mục benchmark tạm)
1. **Bắc Ninh (`20260729-UBND BN-8291-ubnd-ktnb-Khan truong hoan thanh GPMB.pdf`):**
   - Số văn bản: `8291/UBND-KTN` | Ngày: `2026-07-29` | Loại: `Công văn`
   - Cơ quan: `Ủy ban nhân dân tỉnh Bắc Ninh` | Người ký: `Nguyễn Trung Trực`
   - Trích yếu: `V/v khẩn trương hoàn thành công tác bôi thường GPMB dự án câu đường sắt Câm Lý`
   - Nhóm hồ sơ: `GPMB` | Trạng thái: `REVIEW_REQUIRED` (`conf=0.9178`)
   - Search (`quick_search` & `search_fts_with_snippets`): `"8291/UBND-KTN"`, `"8291 / UBND-KTN"`, `"8291UBNDKTN"`, `"Nguyễn Trung Trực"` -> **PASS**.
2. **Cẩm Lý (`261112-UBND Camly-Thong bao thu hoi dat nha ong Hung.pdf`):**
   - Số văn bản: `59/TB-UBND` | Ngày: `2026-11-12` | Loại: `Thông báo`
   - Cơ quan: `ỦY BAN NHÂN DÂN XÃ CẨM LÝ` | Người ký: `Phạm Trí Nam`
   - Trích yếu: giữ nguyên `"phạm vị"` | Nhóm: `GPMB` | Trạng thái: `REVIEW_REQUIRED` (`conf=0.9451`)
   - Search (`quick_search` & `search_fts_with_snippets`): `"59/TB-UBND"`, `"59 /TB-UBND"`, `"59 / TB-UBND"`, `"59TBUBND"`, `"thu hoi dat"`, `"Phạm Trí Nam"` -> **PASS**.
3. **Tính toàn vẹn file gốc & DB:**
   - SHA-256 Bắc Ninh không đổi: `8C348ED93A12707EE1232BB6CA6E429954057BA6EA757637620BDAF3AE7D5E67`
   - SHA-256 Cẩm Lý không đổi: `86B8335D1F100AE1819A9FC7398518897287DD0736273382B4DE789826AB3950`
   - `PRAGMA integrity_check`: `ok` | LOCK `summary` sau re-extract: **PASS** | Excel Export: **PASS**.

---

## 4. Bảng benchmark Trước / Sau P0-C

### 4.1. Tìm kiếm trên 1.000 tài liệu / 5.000 trang (median 7 lần chạy)
| Kịch bản đo | Trước P0-C (Audit baseline) | Sau P0-C | Cải thiện |
| --- | --- | --- | --- |
| `search_fts_with_snippets("giải phóng mặt bằng", limit=100)` — Thời gian | `109.73 ms` | **`14.60 ms`** | **Nhanh hơn 7.52× (-86.7%)** |
| `search_fts_with_snippets(..., limit=100)` — Số SQL query | `101` queries (N+1) | **`2` queries** | **Giảm 98.0% số query** |
| `quick_search("giải phóng mặt bằng")` — Thời gian | `56.50–61.24 ms` | **`8.75 ms`** (`200` hits) | **Nhanh hơn ~6.5–7.0×** |
| `quick_search("giai phong mat bang")` — Không dấu | *(LIKE full table scan)* | **`8.67 ms`** (`200` hits) | **2 queries, 0 scan `document_pages`** |
| `quick_search("8291 / UBND-KTN")` — Số VB có khoảng trắng | *(scan)* | **`3.47 ms`** (`1` hit) | **Khớp chính xác qua FTS5 + index** |
| `quick_search("59TBUBND")` — Số VB bỏ ký tự phân cách | *(scan)* | **`3.18 ms`** (`1` hit) | **Khớp chính xác qua FTS5 + fallback** |

### 4.2. Import + Trích xuất hàng loạt 100 PDF có text layer
| Chỉ số | Trước P0-C (P0-A baseline) | Sau P0-C | Cải thiện |
| --- | --- | --- | --- |
| Cold import + extract 100 PDFs | `12,572.6 ms` | **`11,467.6 ms`** *(Scan `5,635.1` + Extract `5,832.0`)* | **Nhanh hơn 8.8%** *(~17.8× vs Pre-Audit `204.5s`)* |
| Warm pass 100 PDFs không đổi | `5,480.0 ms` | **`5,214.7 ms`** | **Nhanh hơn 4.8%** |
| Số lần gọi `_sync_fts_in_tx` (100 docs) | `200` (`2×/doc`) | **`100`** (`1×/doc`) | **Giảm 50% (hết trùng lặp)** |
| Tổng write transactions (cold + warm 100 docs) | Ghi rời từng file | **`129` transactions** | **Gộp batch 25 files + 1 tx extract/audit** |

### 4.3. Kiểm tra `ocr_cache` trước render (PDF scan Bắc Ninh, `OcrMode.FORCE_ALL`)
| Chỉ số | Trước P0-C (Cache hit sau render+preproc) | Sau P0-C (Pre-render cache hit) |
| --- | --- | --- |
| Số lần render PDF (`render_page_bgr`) | `1` | **`0`** |
| Số lần OpenCV preprocessing (`preprocess_bgr`) | `1` | **`0`** |
| Số lần gọi Tesseract (`ocr_image`) | `0` | **`0`** |
| Thời gian xử lý OCR trang từ cache | *(tốn thêm thời gian render + OpenCV)* | **`60.91 ms`** (`cache_hits=1/1`) |

---

## 5. Đánh giá tổng thể hiệu năng sau 3 giai đoạn P0-A + P0-B + P0-C

1. **PDF có text layer (Fast Path — P0-A + P0-C):**
   - Tệp text layer chuẩn chạy thẳng không qua Render/OpenCV/Tesseract (`~144 ms/file` đơn lẻ), tệp không đổi bỏ qua hoàn toàn extraction/OCR (`~52 ms/file` theo lô).
   - Quét + trích xuất 100 PDF mới giảm từ `204,500 ms` (trước Audit) xuống **`11,467.6 ms` (nhanh hơn ~17.8×)**, đồng thời giảm một nửa số lần rebuild FTS5 (`200 -> 100`).
2. **PDF scan (Pipeline OCR & Concurrency — P0-B + P0-C):**
   - Loại bỏ render lặp (`2 -> 1` lần/trang), dùng trực tiếp BGR buffer trong RAM, bỏ nested thread pool và giới hạn worker Tesseract an toàn (`<= 3–4`), đưa Peak CPU từ `99.1%` xuống `56.6%` và RAM đỉnh từ `529.1 MB` xuống `261.9 MB`.
   - Khi chạy lại trang đã OCR hợp lệ trong `ocr_cache`, hệ thống hit cache ngay trước bước render (**0 render, 0 OpenCV, 0 Tesseract, ~60.9 ms**).
3. **Database & Tìm kiếm (P0-C):**
   - `search_fts_with_snippets()` giảm từ `109.73 ms` (`101` SQL) xuống **`14.60 ms` (`2` SQL)**.
   - `quick_search()` giảm từ `~56–61 ms` xuống **`3.18–8.75 ms`**, chấm dứt quét toàn bảng `document_pages` nhưng vẫn giữ đầy đủ biến thể số văn bản và tìm kiếm tiếng Việt có/không dấu.
4. **Kết luận:** Toàn bộ mục tiêu hiệu năng **P0-A, P0-B, P0-C đã ĐẠT**, độ chính xác trên 2 PDF thực tế và `159/159` test đều ổn định, sẵn sàng cho giai đoạn đóng gói hoặc mở rộng tiếp theo khi có yêu cầu.
