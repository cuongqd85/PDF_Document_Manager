# PDF Document Manager (v1.0.0)

Phần mềm Windows Desktop (giao diện tiếng Việt hoàn toàn bằng **PySide6**, chạy **100% offline**) phục vụ quét thư mục PDF (kể cả thư mục đồng bộ Google Drive cục bộ), phân tích chất lượng text và OCR tiếng Việt ngoại tuyến, tự động xác định phạm vi **văn bản chính** (bỏ qua phụ lục/tài liệu đính kèm nhưng giữ nguyên PDF gốc), trích xuất metadata văn bản hành chính Việt Nam, kiểm duyệt + **khóa trường thủ công**, lưu trữ trong **SQLite (WAL + FTS5)**, sao lưu/khôi phục an toàn với WAL và xuất **Excel (.xlsx)** kèm hyperlink mở PDF gốc.

> **Phiên bản phát hành:** `1.0.0` (Hoàn thành Phase 0–6).

---

## Nguyên tắc bảo mật & an toàn dữ liệu

- **100% Offline:** Không gọi API ngoài, không gửi PDF/ảnh/text lên Cloud AI, không mở kết nối mạng trong mã nguồn ứng dụng (`test_project_is_100_percent_offline_no_network_imports`).
- **PDF gốc chỉ đọc (Read-Only):** Tuyệt đối không sửa, xóa, di chuyển, cắt ghép hay đổi tên file PDF gốc trên ổ đĩa.
- **Xử lý an toàn với Google Drive:** Nhận diện 6 trạng thái (`READY`, `SYNCING`, `ONLINE_ONLY`, `LOCKED`, `ERROR`, `MISSING`); mặc định bỏ qua file `ONLINE_ONLY` để không kích hoạt tải xuống hàng loạt ngoài ý muốn.
- **SQLite an toàn dữ liệu:** Chạy `WAL` mode, `PRAGMA foreign_keys = ON`, mô hình `Single-Writer + Read connections`, kiểm tra `PRAGMA integrity_check`, `AuditLog` từng trường và sao lưu qua **SQLite Online Backup API**.

---

## Tính năng chính (v1.0.0)

1. **Quét & Quản lý thư mục PDF:** Quét đệ quy, phát hiện file mới/thay đổi qua fingerprint + SHA-256, chống trùng nội dung, theo dõi 6 trạng thái đồng bộ Windows/Google Drive.
2. **PDF Engine & OCR Tiếng Việt Offline:** Sử dụng `pypdfium2` kết hợp `Tesseract OCR 5` (`vie`, `eng`) và tiền xử lý `OpenCV` (lọc dấu đỏ HSV, khử nghiêng, CLAHE), lưu cache theo trang (`ocr_cache`) và có cơ chế thử lại thông minh.
3. **Tách Văn Bản Chính & OCR Dừng Sớm:** Tự động xác định trang kết thúc của văn bản hành chính chính thức đầu tiên (bỏ qua *Phụ lục*, *Kèm theo*, *Đính kèm* hoặc văn bản thứ 2), dừng OCR tuần tự ngay khi qua ranh giới văn bản chính.
4. **Trích xuất Metadata Hành chính VN:** Số văn bản (kèm chuẩn hóa), Ngày văn bản, Loại văn bản (Nghị định 30/2020/NĐ-CP), Cơ quan ban hành, Người ký, Trích yếu, **Kính gửi** (tách biệt với *Nơi nhận*, giữ nguyên dấu phẩy/chấm phẩy và thứ tự), Dự án (Project Matcher + Aliases), 15 Nhóm hồ sơ đường sắt, Confidence 5 thành phần & Traceability từng trường.
5. **Giao diện Windows Desktop Tiếng Việt (7 màn hình):**
   - `DASHBOARD`: Tổng quan KPI, tác vụ nền, văn bản mới/cần rà soát.
   - `DANH MỤC VĂN BẢN`: Bảng dữ liệu lọc nâng cao, sắp xếp, phân trang, kích hoạt OCR/Trích xuất/Xuất Excel.
   - `TÌM KIẾM`: Tìm kiếm toàn văn **SQLite FTS5** tiếng Việt có dấu và không dấu.
   - `CẦN RÀ SOÁT`: Chia 3 cột (Danh sách | Trình xem PDF nội bộ | Chỉnh sửa & Khóa trường).
   - `THƯ MỤC QUÉT`: Thêm/tạm dừng thư mục, xem trạng thái Google Drive, quét & trích xuất.
   - `THỐNG KÊ`: Biểu đồ phân bố theo loại văn bản, trạng thái kiểm tra, dự án, nhóm hồ sơ.
   - `CÀI ĐẶT`: Đường dẫn lưu trữ, cấu hình Tesseract OCR, cỡ chữ, Dự án/Aliases, **Sao lưu & Khôi phục dữ liệu (Backup / Restore)**.
6. **Xuất Excel (`.xlsx`):** 18 cột cấu hình linh hoạt (vượt phân trang UI để xuất toàn bộ kết quả lọc), giữ nguyên sắp xếp, hyperlink mở trực tiếp file PDF hoặc thư mục.
7. **Sao lưu & Khôi phục an toàn WAL:** Gói `.zip` gồm snapshot SQLite nhất quán + `config.json` + `manifest.json` (SHA-256 checksums, kiểm tra tương thích schema, tự động tạo bản dự phòng `pre_restore_*.zip` và rollback nếu lỗi).

---

## Cách sử dụng

### Phương án A: Bản Portable Windows (`release/PDFDocumentManager-1.0.0-Portable/`)
1. Giải nén hoặc mở thư mục `PDFDocumentManager-1.0.0-Portable\`.
2. Nhấp đúp **`PDFDocumentManager.exe`** để mở giao diện chính (dữ liệu tự lưu trong `portable_data\` nhờ tệp `portable.flag`, đi kèm sẵn Tesseract 5 `vie` + `eng`).
3. Hoặc dùng **`PDFDocumentManagerCLI.exe`** cho kiểm tra/tự động hóa dòng lệnh:
   ```powershell
   .\PDFDocumentManagerCLI.exe --check --check-ocr
   .\PDFDocumentManagerCLI.exe --scan-folder "D:\HoSoPDF"
   .\PDFDocumentManagerCLI.exe --extract-folder "D:\HoSoPDF" --auto-ocr-main
   .\PDFDocumentManagerCLI.exe --backup ".\portable_data\backups\backup.zip"
   ```

### Phương án B: Chạy từ mã nguồn (`.venv`)
```powershell
# Mở giao diện Windows PySide6
.\.venv\Scripts\python.exe -m pdf_doc_manager

# Kiểm tra hệ thống & Tesseract OCR
.\.venv\Scripts\python.exe -m pdf_doc_manager --check --check-ocr --data-dir .\portable_data

# Quét, trích xuất, sao lưu qua CLI
.\.venv\Scripts\python.exe -m pdf_doc_manager --scan-folder .\thu_muc_test --data-dir .\portable_data
.\.venv\Scripts\python.exe -m pdf_doc_manager --extract-folder .\thu_muc_test --auto-ocr-main --data-dir .\portable_data
.\.venv\Scripts\python.exe -m pdf_doc_manager --backup .\portable_data\backup.zip --data-dir .\portable_data
.\.venv\Scripts\python.exe -m pdf_doc_manager --verify-backup .\portable_data\backup.zip --data-dir .\portable_data
.\.venv\Scripts\python.exe -m pdf_doc_manager --restore .\portable_data\backup.zip --data-dir .\portable_data
```

---

## Chế độ lưu trữ dữ liệu
- **Portable Mode** (khi có tệp `portable.flag`, biến môi trường `PDF_DOC_MANAGER_PORTABLE=1`, hoặc tham số `--portable`): lưu DB, logs, cache, backups, `config.json` tại `portable_data\`.
- **Standard Windows Mode** (mặc định khi cài đặt không có `portable.flag`): lưu tại `%LOCALAPPDATA%\PDFDocumentManager\`.
- **Tùy chỉnh trực tiếp:** truyền `--data-dir <đường dẫn>` hoặc biến môi trường `PDF_DOC_MANAGER_DATA_DIR`.

---

## Kiểm thử & Đóng gói Windows

```powershell
# Chạy toàn bộ test suite (Phase 0-6)
.\.venv\Scripts\python.exe -m pytest -v -rs

# Đóng gói bản Portable Windows (.exe) và cập nhật release_manifest.json
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

---

## Tài liệu chi tiết
- [Hướng dẫn sử dụng chi tiết (USER_GUIDE.md)](file:///f:/Projects/PDF_Document_Manager/USER_GUIDE.md)
- [Hướng dẫn Sao lưu & Khôi phục (BACKUP_RESTORE_GUIDE.md)](file:///f:/Projects/PDF_Document_Manager/BACKUP_RESTORE_GUIDE.md)
- [Xử lý sự cố thường gặp (TROUBLESHOOTING.md)](file:///f:/Projects/PDF_Document_Manager/TROUBLESHOOTING.md)
- [Thông tin bản quyền mã nguồn mở (THIRD_PARTY_NOTICES.md)](file:///f:/Projects/PDF_Document_Manager/THIRD_PARTY_NOTICES.md)
