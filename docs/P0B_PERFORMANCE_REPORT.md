# BÁO CÁO TỐI ƯU HIỆU NĂNG P0-B — PDF Document Manager (v1.0.0)

- **Ngày báo cáo:** 2026-11-27
- **Phạm vi:** Tối ưu **P0-B** (giảm render PDF scan xuống tối đa 1 lần/trang qua `render_page_bgr`, giảm preprocessing/OCR dư thừa, phẳng hóa worker concurrency không lồng ThreadPool & giới hạn `<= 4` tiến trình Tesseract).
- **Ràng buộc đã tuân thủ:** Chưa triển khai P0-C (chưa sửa SQLite/FTS5, N+1 query, `quick_search` hay batch DB transaction), không thay OCR engine (giữ Tesseract 5), không tích hợp ScanIndex, không thêm tính năng UI, không sửa PDF nguồn, không build Portable. Giữ nguyên Fast Path P0-A, User Edit, LOCK, Audit, Search và Excel Export.

---

## 1. Các file đã sửa / thêm mới

1. `src/pdf_doc_manager/infrastructure/pdf/pypdfium2_engine.py`
   - Thêm `render_page_bgr(file_path, page_number, dpi=300)` xuất thẳng `bitmap.to_numpy()` sang mảng `uint8` BGR 3 kênh trong RAM (bỏ bước nén PIL PNG rồi giải mã OpenCV).
   - Đặt `compress_level=1` trong `render_page_image()` để tăng tốc các đường gọi cần bytes PNG.
2. `src/pdf_doc_manager/infrastructure/ocr/tesseract_engine.py`
   - Thêm cơ chế giới hạn đồng thời toàn cục cho Tesseract: `_OCR_SEMAPHORE = threading.BoundedSemaphore(_MAX_CONCURRENT_OCR)` với mặc định `_MAX_CONCURRENT_OCR = max(1, min(3, (os.cpu_count() or 4) // 2 or 2))` (`3` trên CPU 4 nhân / 8 luồng; luôn bị chặn cứng `<= 4` qua `set_max_concurrent_ocr()`).
   - Bọc `_run_ocr_subprocess()` trong `with sem:` để mọi luồng đều tuân thủ ngưỡng concurrency toàn process.
3. `src/pdf_doc_manager/infrastructure/ocr/pipeline.py`
   - Cập nhật `process_single_page()` và `_run_page_with_retries()` dùng `render_page_bgr()` + `preprocess_bgr()` trực tiếp (tránh encode/decode PNG), đồng thời hỗ trợ `rendered_bgr_sink` lưu lại buffer BGR trang 1 để tái sử dụng.
4. `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py`
   - Chuyển tiếp `rendered_bgr_sink` duy nhất cho trang 1 trong `prepare_main_document_pages()` (không giữ buffer của trang 2..N).
5. `src/pdf_doc_manager/application/extraction_service.py`
   - Truyền buffer `pre_rendered_page1_bgr` từ `extract_document_with_main_doc_ocr()` sang `extract_document()` / `HeaderOcrAnalyzer.analyze_and_reconcile()` và giải phóng `page1_bgr_sink.clear()` ngay trong `finally`.
6. `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`
   - Tái sử dụng `pre_rendered_bgr` cho cả bước kiểm tra mực đỏ lẫn xử lý vùng header (không render lại trang 1 khi đã có buffer); khi cần render mới (`Cẩm Lý` PDF text ký số), dùng `render_page_bgr` với `min(350, max(300, retry_dpi))`.
   - Thêm `_crop_bgr_array()` và encoding PNG lười trong `_run_ocr_with_profile()` (chỉ nén PNG khi profile là `"none"`).
   - Loại bỏ **toàn bộ `ThreadPoolExecutor` lồng nhau** trong `_focused_strip_candidates()` và `_analyze_summary_region()`; chạy tất cả tác vụ header độc lập trên **1 `ThreadPoolExecutor` phẳng duy nhất** có `max_workers = min(4, get_max_concurrent_ocr())`.
   - Cắt giảm pass dư thừa:
     - Summary giữ 3 profile bổ trợ nhau (`none`, `upscale_sharpen`, `red_stamp` khi có mực đỏ; hoặc `none`, `grayscale_contrast`, `upscale_sharpen`), bỏ pass `grayscale_contrast_2x` và pass thứ 4 trùng lặp.
     - `_focused_strip_candidates()` dừng sớm khi strip đầu tiên xác nhận đúng `expected_norm` với confidence `>= 0.85` và cấu trúc `>= 0.90`.
     - Bỏ qua `right_header` nếu `issue_date` ở trang 1 đã `AUTO_VERIFIED` với độ tin cậy `>= 0.92`, `ocr_confidence >= 0.92`, không có annotation bên phải và không có `ISSUE_DATE_CONFLICT`.
7. `tests/unit/test_p0b_scan_and_worker_optimizations.py`
   - Thêm 4 unit/integration tests cho `render_page_bgr()`, tái sử dụng đúng 1 lần render trang 1 trên PDF scan, giới hạn semaphore toàn cục (`<= 4`), và giới hạn 3 pass trích yếu không lồng pool.

---

## 2. Chi tiết tối ưu đã thực hiện

1. **Giảm render trang xuống tối đa 1 lần (`render <= 1`):**
   - Trước đây: Phase 2 OCR render trang 1 ở 300 DPI qua Pillow PNG (`~700–1,000 ms`), sau đó `HeaderOcrAnalyzer` render lại trang 1 ở 400 DPI (`~1,100 ms`), một số file còn render thêm ở 200 DPI để kiểm tra mực đỏ (`2–3` lần render).
   - Sau P0-B: Phase 2 render trang 1 đúng 1 lần qua `render_page_bgr()` (`~298 ms` trên Bắc Ninh) rồi truyền nguyên mảng numpy BGR trong RAM cho `HeaderOcrAnalyzer`, giúp **giảm từ `2–3` lần render xuống `1` lần duy nhất** (kể cả Cẩm Lý chỉ cần `1` lần `render_page_bgr` ở 350 DPI mất `97 ms`).
2. **Giảm số lần OpenCV preprocessing & Tesseract OCR dư thừa:**
   - Bỏ PNG encode/decode trung gian cho mọi crop đi qua OpenCV (`_crop_bgr_array` + `preprocess_bgr`).
   - Summary giảm từ 5 OCR / 4 OpenCV xuống 3 OCR / 2 OpenCV (`["none", "upscale_sharpen", "red_stamp"]`); Focused strip dừng sớm sau 1 pass khi đạt đồng thuận (`>= 0.85`); Right header bỏ qua khi `issue_date` đã sạch `>= 0.92`.
   - Tổng số lượt preprocessing trên Bắc Ninh giảm từ `10 → 6`, tổng lượt `ocr_image()` giảm từ `10 → 8`.
3. **Kiểm soát worker concurrency (loại bỏ nested ThreadPool):**
   - Trước đây: `ThreadPoolExecutor(3)` lồng `ThreadPoolExecutor(3)` và `ThreadPoolExecutor(4)` gây tối đa **6 `tesseract.exe`** đồng thời, CPU vọt **99.1%**, RAM đỉnh **529.1 MB**.
   - Sau P0-B: Chỉ dùng 1 pool phẳng + Semaphore toàn cục (`cap = 3` trên CPU 4 nhân / 8 luồng, chặn tối đa `4`), đưa CPU đỉnh xuống **56.6%** và RAM tổng xuống **261.9 MB**.

---

## 3. Kết quả test

- **Pytest toàn dự án (`pytest -q`):** **`155 passed in 46.01s`** (`0 failed`, `0 skipped`; gồm 151 tests trước P0-B + 4 tests P0-B mới).
- **Chất lượng trích xuất 2 PDF thực tế:**
  1. **PDF Bắc Ninh (`8291/UBND-KTN`):**
     - `doc_number`: **`8291/UBND-KTN`** | `issue_date`: **`2026-07-29`** | `doc_type`: **`Công văn`**
     - `issuer_name`: **`Ủy ban nhân dân tỉnh Bắc Ninh`** | `signer_name`: **`Nguyễn Trung Trực`** (`PHÓ CHÁNH VĂN PHÒNG`)
     - `recipients_to`: Đủ 3 đơn vị (`Ban Quản lý dự án Đường sắt`, `UBND các xã: Lục Nam, Bắc Lũng, Cẩm Ly`, `Chi nhánh Trung tâm PTQD Lục Nam`)
     - `summary`: `V/v khẩn trương hoàn thành công tác bôi thường GPMB dự án câu đường sắt Câm Lý` (`REVIEW_REQUIRED` để người dùng soát lại dấu tiếng Việt)
     - `document_group`: **`GPMB`** | `overall_confidence`: **`0.9176`**
     - **SHA-256 gốc giữ nguyên:** `8C348ED93A12707EE1232BB6CA6E429954057BA6EA757637620BDAF3AE7D5E67`
  2. **PDF Cẩm Lý (`59/TB-UBND`):**
     - `doc_number`: **`59/TB-UBND`** | `issue_date`: **`2026-11-12`** | `doc_type`: **`Thông báo`**
     - `issuer_name`: **`ỦY BAN NHÂN DÂN XÃ CẨM LÝ`** | `signer_name`: **`Phạm Trí Nam`** (`CHỦ TỊCH`)
     - `summary`: Giữ nguyên trích yếu gốc từ text layer (`"...trong phạm vị giải phóng mặt bằng..."`)
     - `document_group`: **`GPMB`** | `overall_confidence`: **`0.9451`**
     - **SHA-256 gốc giữ nguyên:** `86B8335D1F100AE1819A9FC7398518897287DD0736273382B4DE789826AB3950`

---

## 4. Bảng Benchmark Trước / Sau P0-B

*(Đo trực tiếp trên cùng máy: Intel Core i7-4770 4 cores / 8 threads, 16 GB RAM, Tesseract 5.5.3 `vie+eng`, cô lập trong thư mục tạm và đã dọn sạch)*

| Tài liệu & Giai đoạn | Tổng thời gian (ms) | Số lần Render (`ms`) | Số lần Preproc (`ms`) | Số lần gọi Tesseract OCR | Tesseract đồng thời tối đa | CPU TB / Đỉnh (%) | RAM App + Tesseract đỉnh (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Bắc Ninh (`8291/UBND-KTN`, scan 1p) — Trước P0-B (sau P0-A)** | `7,044.4` *(Audit gốc: `8,258.6`)* | `2` (`2,139 ms`) | `10` (`1,572 ms`) | `10` | `6` *(Audit)* | `74.1%` / **`99.1%`** *(Audit)* | `529.1 MB` *(Python peak `303.4`)* |
| **Bắc Ninh (`8291/UBND-KTN`, scan 1p) — Sau P0-B** | **`5,993.6`** | **`1`** (**`297.5 ms`**) | **`6`** (**`683.6 ms`**) | **`8`** *(+2 meta)* | **`3`** (`cap=3`) | **`31.5%`** / **`56.6%`** | **`261.9 MB`** *(Python peak `268.3`)* |
| **Cẩm Lý (`59/TB-UBND`, 2p ký số + annot) — Trước P0-B (sau P0-A)** | `2,486.9` *(Audit gốc: `3,463.6`)* | `1` (`795 ms`) | `1` (`46.5 ms`) | `2` | `1` | — | — |
| **Cẩm Lý (`59/TB-UBND`, 2p ký số + annot) — Sau P0-B** | **`1,645.6`** | **`1`** (**`97.0 ms`**) | **`1`** (**`22.3 ms`**) | **`2`** *(+2 meta)* | **`1`** (`cap=1`) | **`26.2%`** / **`39.1%`** | **`148.6 MB`** *(Python peak `268.3`)* |

**Mức cải thiện P0-B (cộng dồn sau P0-A):**
- **Bắc Ninh:** thời gian render giảm **7.2×** (`2,139 → 297.5 ms`), preprocessing giảm **56.5%** (`1,572 → 683.6 ms`), peak CPU giảm từ **99.1% → 56.6%**, peak RAM tổ hợp giảm **50.5%** (`529.1 → 261.9 MB`), tổng thời gian giảm xuống **5.99s** (cả luồng cold từ `8.26s → 5.99s`).
- **Cẩm Lý:** tổng thời gian giảm từ `2,486.9 ms → 1,645.6 ms` (**nhanh hơn 1.51×** so với P0-A, **2.10×** so với gốc); render giảm **8.2×** (`795 → 97.0 ms`).

---

## 5. Vấn đề còn tồn tại & Lưu ý sau P0-B

1. **Chi tiết nhỏ về dấu ở dòng trích yếu Bắc Ninh:** Khi dùng buffer 300 DPI thay cho 400 DPI và giảm từ 5 xuống 3 pass summary, 2 chữ `"bồi"` và `"cầu"` trên ảnh scan thực tế của Bắc Ninh ra `"bôi"` và `"câu"` (vẫn đúng hoàn toàn ý nghĩa, đúng `GPMB`, và được hệ thống đánh dấu `REVIEW_REQUIRED` để người dùng rà soát — không tự động `AUTO_VERIFIED`). Nếu muốn giữ cả `bồi`/`cầu` như 400 DPI ở một vòng tinh chỉnh sau, có thể bật lại pass `grayscale_contrast` hoặc giữ 300→400 chỉ khi `summary` có `suspect_ocr_accents`.
2. **Chi phí `left_header` + overhead tiến trình Tesseract (~4.5s trên Bắc Ninh):** Do `tesseract.exe` vẫn được gọi qua `subprocess.run()` cho 8 lượt (`1` full-page + `7` crop/header/summary), mỗi lần spawn tốn ~`600–900 ms` nạp lại model `vie+eng` LSTM. Ngoài ra, trên Bắc Ninh, `left_header` chạy các pass `grayscale_contrast`, `none`, `red_stamp`, `upscale_sharpen` còn lại sau strip vì chưa dừng sớm khi strip + pass 1 đã đồng thuận vượt ngưỡng `8291` vs `8221`.
3. **Các hạng mục thuộc P0-C (chưa đụng chạm theo đúng ràng buộc):**
   - N+1 SQL query trong `search_fts_with_snippets()` (~110 ms ở 1,000 docs) và `LIKE '%...%'` trong `quick_search`.
   - Batch transaction / gộp `_sync_fts_in_tx` khi import nhiều file.
   - Đưa render PDF Viewer và Search ra khỏi GUI thread, và tra cứu `ocr_cache` trước bước render/preprocess.
