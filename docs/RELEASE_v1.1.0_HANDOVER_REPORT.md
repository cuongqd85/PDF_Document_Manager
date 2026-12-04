# BÁO CÁO BÀN GIAO PHÁT HÀNH — PDF DOCUMENT MANAGER v1.1.0

- **Ngày phát hành:** 2026-11-27
- **Phiên bản:** `1.1.0` (bao gồm đầy đủ tối ưu hiệu năng P0-A, P0-B, P0-C và các bản vá trích xuất văn bản hành chính Việt Nam)
- **Môi trường đóng gói:** Windows 10 x64 | Python 3.14.1 | PySide6 6.12.0 | PyInstaller 6.22.3 (`--onedir`) | Tesseract OCR 5.5.3 (`vie+eng`)

---

## 1. Kết quả Final Acceptance Test & Kiểm tra Portable v1.1.0

### 1.1. Bộ test tự động (`pytest -q`)
- **Kết quả:** **`159/159 passed`** (`45.42s`) sau khi đồng bộ phiên bản lên `1.1.0` và cập nhật `.gitignore`.
- Đã kiểm tra bao phủ: Migrations `001–004`, SQLite WAL/FK/Integrity, FTS5 sync, `quick_search` không quét toàn bảng `document_pages`, pre-render `ocr_cache`, P0-A Fast Path, P0-B bounded concurrency, User Edit + Field LOCK, Backup/Restore ZIP và Excel Export.

### 1.2. Final Acceptance Smoke Test (E2E trên luồng thực tế)
- **Khởi động UI (`MainWindow`):** Mở và chuyển đổi thành công toàn bộ **7 màn hình** (`0..6`: Dashboard, Documents, Search, Review, Folders, Stats, Settings), đóng sạch không lỗi.
- **Quét thư mục & Fast Path PDF text:** Quét `3` PDF, file PDF có text layer (`125/QĐ-UBND`) đi qua Fast Path với **`0` render, `0` OpenCV preprocessing, `0` Tesseract OCR**.
- **User Edit + LOCK + Excel Export:** Khóa trường `summary` (`Nội dung LOCK chấp nhận v1.1.0`), chạy `force_reextract=True` với Header OCR bật -> giá trị khóa giữ nguyên; xuất Excel `3/3` dòng thành công; `PRAGMA integrity_check = ok`.

### 1.3. Chạy thử trực tiếp từ gói Portable v1.1.0 (`PDFDocumentManagerCLI.exe` & `PDFDocumentManager.exe`)
- **Kiểm tra phụ thuộc đóng gói (`--check` & `--check-ocr`):**
  - `PDFDocumentManager-1.1.0-Portable` chứa đủ `PDFDocumentManager.exe`, `PDFDocumentManagerCLI.exe`, `portable.flag`, `55` DLL đi kèm Tesseract `tesseract.exe`, `tessdata` (`vie.traineddata`, `eng.traineddata`, `osd.traineddata`), `4` file từ điển `resources/dictionaries/*.json` và cấu trúc thư mục cục bộ `portable_data/data`, `portable_data/logs`, `portable_data/cache`.
  - `--check`: xác nhận `v1.1.0`, `Integrity: True (['ok'])`, `FTS5 ready: True`, trỏ đúng về `portable_data/`.
  - `--check-ocr`: xác nhận `Installed: True`, `Ready: True`, `vie=True, eng=True`, sử dụng đúng `resources/tesseract/tesseract.exe` nội bộ, không thiếu DLL/tessdata.
  - Khởi động GUI `PDFDocumentManager.exe`: chạy ổn định, không thoát sớm, `error.log` trống.
- **Chạy thực tế `--scan-folder` + `--extract-folder --auto-ocr-main` bằng `PDFDocumentManagerCLI.exe` trên 2 PDF mẫu:**
  1. **Bắc Ninh (`20260729-UBND BN-8291-ubnd-ktnb-Khan truong hoan thanh GPMB.pdf`):**
     - Số văn bản: `8291/UBND-KTN` | Ngày: `2026-07-29` | Loại: `Công văn`
     - Người ký: `Nguyễn Trung Trực` | Nhóm hồ sơ: `GPMB` | Trạng thái: `REVIEW_REQUIRED` (`conf=0.9178`)
  2. **Cẩm Lý (`261112-UBND Camly-Thong bao thu hoi dat nha ong Hung.pdf`):**
     - Số văn bản: `59/TB-UBND` | Ngày: `2026-11-12` | Loại: `Thông báo`
     - Người ký: `Phạm Trí Nam` | Trích yếu giữ nguyên `"phạm vị"` | Nhóm: `GPMB` | Trạng thái: `REVIEW_REQUIRED` (`conf=0.9451`)

### 1.4. Xác nhận SHA-256 2 file PDF nguồn không thay đổi
- **Bắc Ninh:** `8C348ED93A12707EE1232BB6CA6E429954057BA6EA757637620BDAF3AE7D5E67` (Không đổi)
- **Cẩm Lý:** `86B8335D1F100AE1819A9FC7398518897287DD0736273382B4DE789826AB3950` (Không đổi)

---

## 2. Đường dẫn gói Build Portable v1.1.0 & File phát hành ZIP

- **Thư mục Build Portable v1.1.0:**
  - `f:\Projects\PDF_Document_Manager\release\PDFDocumentManager-1.1.0-Portable`
  - Manifest kiểm kê: `f:\Projects\PDF_Document_Manager\release\release_manifest.json` (`879` files trước khi tạo cấu trúc rỗng `portable_data/`, tổng dung lượng giải nén `399.84 MB`).
- **File nén Portable phát hành:**
  - **Đường dẫn:** `f:\Projects\PDF_Document_Manager\release\PDF_Document_Manager_v1.1.0_Portable.zip`
  - **Dung lượng:** **`165.48 MB`** (`173,513,583 bytes`, `882` entries gồm cả thư mục rỗng `portable_data/{data,logs,cache}`)
  - **Kiểm tra toàn vẹn ZIP (`testzip()`):** PASS (0 file lỗi)
  - **SHA-256 file ZIP:** `B6D34B16E6990520A0EB6AACF8C6F88EE941312F381F20608731265BDD3FC2CE`

---

## 3. Trạng thái GitHub & Google Drive Desktop

### 3.1. Google Drive Desktop (Đã đồng bộ tự động)
- Máy đang gắn sẵn Google Drive Desktop tại ổ **`G:\My Drive`**.
- Đã sao chép thành công file phát hành vào thư mục đồng bộ Google Drive:
  - **Đường dẫn:** `G:\My Drive\PDF_Document_Manager_Releases\PDF_Document_Manager_v1.1.0_Portable.zip`
- **Kiểm tra SHA-256 sau khi copy lên `G:\My Drive`:** Khớp tuyệt đối 100% (`B6D34B16E6990520A0EB6AACF8C6F88EE941312F381F20608731265BDD3FC2CE`). Google Drive Desktop sẽ tự động tải lên đám mây.

### 3.2. Trạng thái Git / GitHub
- **Hiện trạng máy:** Trên máy hiện chưa cài đặt `git`, chưa cài `gh` CLI và thư mục `f:\Projects\PDF_Document_Manager` chưa khởi tạo `.git/` / chưa cấu hình remote GitHub, nên chưa thực hiện `git push` tự động.
- **Đã chuẩn bị sẵn cho Git/GitHub:** Đã bổ sung `release/` và `*.zip` vào `.gitignore` (cùng `.venv/`, `build/`, `dist/`, `portable_data/`, `*.db`, `*.log`, `*.exe`) để đảm bảo commit sạch, không đưa file build nặng hay dữ liệu cá nhân lên repository.
- **Lệnh gợi ý sau khi bạn cài Git & tạo repo trên GitHub:**
  1. `git init && git add . && git commit -m "Release v1.1.0: P0-A/B/C performance optimizations and Windows Portable build"`
  2. `git tag -a v1.1.0 -m "PDF Document Manager v1.1.0"`
  3. `git remote add origin <URL_REPO_GITHUB_CUA_BAN>`
  4. `git push -u origin main --tags`
  5. Upload đính kèm `PDF_Document_Manager_v1.1.0_Portable.zip` vào mục GitHub Releases cho tag `v1.1.0`.
