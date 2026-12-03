# HƯỚNG DẪN SAO LƯU & KHÔI PHỤC DỮ LIỆU (BACKUP & RESTORE)

Chức năng Sao lưu & Khôi phục của **PDF Document Manager v1.0.0** được thiết kế an toàn tuyệt đối cho cơ sở dữ liệu SQLite đang chạy ở chế độ `WAL` (Write-Ahead Logging).

---

## 1. Gói sao lưu (`.zip`) bao gồm những gì?

### Dữ liệu ĐƯỢC sao lưu:
1. **Toàn bộ cơ sở dữ liệu SQLite (`pdf_doc_manager.db`):**
   - Danh mục toàn bộ văn bản và metadata đã trích xuất.
   - Toàn bộ dữ liệu **chỉnh sửa thủ công** và danh sách **trường đã khóa (`locked_fields`)**.
   - **OCR Cache (`ocr_cache`)** và lịch sử kết quả OCR từng trang (`ocr_page_results`) — giúp không phải OCR lại sau khi khôi phục.
   - Nhật ký kiểm toán chỉnh sửa (`document_audit_logs`).
   - Danh mục **Dự án** & **Từ khóa nhận diện (`project_aliases`)**.
   - Danh sách **Thư mục quét (`watched_folders`)**, lịch sử scan (`scan_jobs`) và cài đặt giao diện (`app_settings`).
   - Chỉ mục tìm kiếm toàn văn **FTS5 (`documents_fts`)**.
2. **Tệp cấu hình (`config.json`):** Các tùy chọn OCR, Watcher, Logging, ngưỡng rà soát.
3. **Tệp mô tả kiểm chứng (`manifest.json`):** Ghi nhận phiên bản ứng dụng, phiên bản schema, số lượng bản ghi, kết quả `PRAGMA integrity_check` và mã băm **SHA-256** của từng tệp.

### Dữ liệu KHÔNG bao gồm mặc định:
- **Các file PDF gốc trên ổ đĩa / Google Drive:** Phần mềm KHÔNG đóng gói hàng gigabyte PDF gốc vào file sao lưu ZIP, và **tuyệt đối không chỉnh sửa hoặc xóa file PDF gốc** khi tạo sao lưu hay khôi phục.
- Tệp nhật ký log (`logs/`) và bộ nhớ đệm render ảnh tạm thời.

---

## 2. Cơ chế an toàn kỹ thuật (WAL-Safe & Rollback)

- Khi tạo sao lưu, phần mềm lấy khóa ghi độc quyền (`_write_lock`), thực hiện `PRAGMA wal_checkpoint(PASSIVE)`, và sử dụng **SQLite Online Backup API** (`Connection.backup`) để sao chép bản snapshot nhất quán hoàn toàn thay vì copy file thô (vốn dễ gây hỏng DB khi đang có file `-wal`/`-shm`).
- Trước khi khôi phục, phần mềm **bắt buộc** chạy `verify_backup()`:
  - Kiểm tra cấu trúc ZIP hợp lệ, chặn path traversal (`..`).
  - Đối chiếu checksum SHA-256 giữa `manifest.json` và tệp DB trích xuất.
  - Kiểm tra tương thích phiên bản schema (từ chối nếu file sao lưu từ phiên bản schema mới hơn).
  - Chạy `PRAGMA integrity_check` phải trả về `ok` và kiểm tra đủ các bảng cốt lõi.
- Trước khi ghi đè DB hiện tại, phần mềm **tự động tạo 1 bản sao lưu an toàn `pre_restore_YYYYMMDD_HHMMSS.zip`** trong thư mục `backups\`, đóng kết nối ghi, xóa sidecar `-wal`/`-shm` cũ, thay thế file nguyên tử (`os.replace`) và kiểm tra lại toàn vẹn + FTS5. Nếu có bất kỳ lỗi nào, hệ thống tự **rollback** về trạng thái trước đó.

---

## 3. Thao tác trên Giao diện (Cài đặt)

Vào màn hình **CÀI ĐẶT** → nhóm **Sao lưu & Khôi phục dữ liệu (Backup / Restore)**:

1. **Tạo sao lưu:**
   - Bấm **`Sao lưu dữ liệu (Backup)...`**.
   - Chọn nơi lưu (mặc định đặt tên `PDFDocManager_Backup_YYYYMMDD_HHMMSS.zip` trong thư mục `backups\`).
   - Lưu giữ tệp `.zip` ở ổ đĩa dự phòng/USB/ổ mạng nội bộ.
2. **Kiểm tra tệp sao lưu:**
   - Bấm **`Kiểm tra file sao lưu...`** và chọn file `.zip` để xác minh SHA-256, schema và `integrity_check` mà không làm thay đổi dữ liệu hiện tại.
3. **Khôi phục dữ liệu:**
   - Đảm bảo không có tác vụ quét/OCR đang chạy ở thanh tiến trình bên dưới.
   - Bấm **`Khôi phục dữ liệu (Restore)...`**, chọn file `.zip`.
   - Đọc hộp thoại cảnh báo và xác nhận **Yes**.
   - Sau khi khôi phục xong, toàn bộ 7 màn hình sẽ tự động tải lại dữ liệu mới nhất.

---

## 4. Thao tác qua Dòng lệnh (CLI)

Với bản Portable (`PDFDocumentManagerCLI.exe`) hoặc từ `.venv`:

```powershell
# Tạo bản sao lưu
.\PDFDocumentManagerCLI.exe --backup "D:\Backups\PDFDoc_2026.zip"

# Kiểm tra tính toàn vẹn gói sao lưu
.\PDFDocumentManagerCLI.exe --verify-backup "D:\Backups\PDFDoc_2026.zip"

# Khôi phục dữ liệu (tự động tạo pre_restore_*.zip an toàn trước khi ghi đè)
.\PDFDocumentManagerCLI.exe --restore "D:\Backups\PDFDoc_2026.zip"
```
*(Nếu dùng dữ liệu ở thư mục tùy chỉnh, thêm `--data-dir <thư_mục>`.)*
