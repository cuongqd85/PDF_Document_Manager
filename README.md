# PDF Document Manager v1.3.0

[![Version](https://img.shields.io/badge/version-v1.3.0-1B3A5C.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6.svg)](#huong-dan-su-dung-nhanh-4-buoc)
[![UI](https://img.shields.io/badge/UI-PySide6%20(Qt6)%20Ti%E1%BA%BFng%20Vi%E1%BB%87t-41CD52.svg)](#giao-dien-thuc-te-v130)
[![Mode](https://img.shields.io/badge/mode-Smart%20Filing%20%2B%20Deferred%20AI%20%2B%20Offline-0F766E.svg)](#tinh-nang-noi-bat-v130)

Phần mềm Windows Desktop (giao diện **100% Tiếng Việt** xây dựng bằng **PySide6**) chuyên dụng cho **Ban Quản lý dự án đầu tư xây dựng (Ban QLDA)** giúp **tự động khởi tạo cây 9 thư mục dự án chuẩn & xếp hồ sơ thông minh có Hoàn tác (Undo Move), hàng đợi Chờ AI ưu tiên độ chính xác khi mất mạng kèm tự động phục hồi nền 30 giây, quản lý đa dự án độc lập, thông báo riêng từng dự án, tổng hợp ý chính AI, theo dõi chuỗi Hỏi – Trả lời / Căn cứ và xuất Excel điều hành**.

> 📘 **Đọc bản hướng dẫn offline đầy đủ (1 file HTML duy nhất, kèm sẵn ảnh minh họa v1.3.0 đã làm mờ bảo mật):** mở trực tiếp [`docs/Huong_dan_su_dung.html`](docs/Huong_dan_su_dung.html) bằng trình duyệt bất kỳ.

---

## Giao diện thực tế (v1.3.0)

| Danh mục văn bản, Huy hiệu Chờ AI Offline & Nút Đẩy chạy lại AI | Quét thư mục, Google Drive & Giám sát tự động |
| :---: | :---: |
| ![Danh mục văn bản](docs/screenshots/01_main_documents.png) | ![Quét thư mục và Giám sát tự động](docs/screenshots/02_scan_and_watcher.png) |

| Review & Liên kết Văn bản 3 cột (PDF + Summary + Chuỗi Căn cứ / Phúc đáp) | Tab Đổi tên chuẩn, Cây 9 Thư mục Dự án & Hoàn tác (Undo Move) |
| :---: | :---: |
| ![Review và Liên kết VB](docs/screenshots/03_review_split_view.png) | ![Đổi tên và Cây Thư mục Dự án](docs/screenshots/04_rename_preview.png) |

| Cài đặt Chính sách Mất mạng (Chờ AI), Dynamic Model Router & Auto Key Wizard |
| :---: |
| ![Cài đặt AI và Chính sách mất mạng](docs/screenshots/05_settings_multikey.png) |

---

## Kiến trúc luồng xử lý v1.3.0 (Workflow)

```mermaid
flowchart LR
    A["Thư mục Local / Google Drive / Inbox"] --> B["Quét tăng dần (SHA-256) &<br/>Watchdog + Polling 30s"]
    B --> C{"Mạng & Gemini API<br/>sẵn sàng?"}
    C -->|"Có mạng"| D["Gemini Dynamic Router<br/>(gemini-3.8-flash / gemini-4)"]
    C -->|"Mất mạng / Lỗi API<br/>(Mặc định: Chờ AI)"| Q["Hàng đợi ai_pending_queue<br/>(PENDING_AI • Hoãn đổi tên & xếp thư mục)"]
    Q -->|"NetworkRecoveryWatcher (30s)<br/>tự xả hàng đợi khi có mạng"| D
    C -->|"Chế độ Offline OCR dự phòng"| E["Windows Native OCR (WinRT)<br/>/ Tesseract 5 (vie+eng)"]
    D --> F["SQLite WAL + FTS5<br/>Metadata + Ý chính AI + Chuỗi Căn cứ"]
    E --> F
    F --> H["Smart Project Auto-Filing<br/>(9 Thư mục Chuẩn + Ngưỡng 0.80 + Undo Move)"]
    F --> I["Thông báo System Tray<br/>nhóm riêng từng Dự án"]
    F --> J["Xuất Excel (.xlsx) 24 cột<br/>& Review 3 cột"]
```

---

## Tính năng nổi bật v1.3.0

### Nâng cấp mới trong v1.3.0 (Smart Project Architecture & Offline Deferred AI Edition)
1. **Khởi tạo Hệ thống Thư mục Dự án Chuẩn & Động cơ Phân loại Tự động (`core/project_organizer.py`, `009_smart_project_filing.sql`):**
   - Mỗi Dự án được cấu hình đầy đủ: **Tên dự án**, **Mã dự án**, **Từ khóa nhận diện / Tiền tố Hợp đồng – Gói thầu** (kèm 3 bộ mẫu giả lập trung tính: `DA-CAU-SH` — *Dự án Cầu Sông Hồng*, `CT-BAC-NAM` — *Dự án Cao tốc Bắc Nam Đoạn Mẫu*, `KDT-MOI` — *Dự án Hạ tầng Khu Đô thị Mới*) và **Thư mục gốc Kho lưu trữ**.
   - **1 chạm khởi tạo 9 thư mục chuẩn dự án hạ tầng:**
     - `00_Inbox_Cho_phan_loai`
     - `01_Phap_ly_Chu_truong_Dau_tu`
     - `02_Thiet_ke_Du_toan_Tham_dinh`
     - `03_Dau_thau_Hop_dong`
     - `04_Giai_phong_Mat_bang_Tai_dinh_cu`
     - `05_Quan_ly_Chat_luong_Thi_cong`
     - `06_Tien_do_Bao_cao_Giao_ban`
     - `07_Thanh_quyet_toan_Giai_ngan`
     - `08_Van_ban_Den_Di_Chung`
   - Bảng điều khiển **"Cây Thư mục & Tự động Phân loại"** ngay trong tab **ĐỔI TÊN & LƯU TRỮ** và **CÀI ĐẶT**: hiển thị số lượng tệp trực tiếp theo từng nhánh thư mục, công tắc **`Tự động đổi tên & xếp thư mục khi có file mới`**, thanh trượt **Ngưỡng tin cậy** (mặc định `0.80`), quy tắc định tuyến chỉnh sửa được và lịch sử **Hoàn tác (Undo Move)** 1 chạm.
2. **Hàng đợi Chờ AI khi mất mạng & Bộ giám sát phục hồi kết nối nền (`010_ai_deferred_queue.sql`, `network_watcher.py`):**
   - Tùy chọn **Chế độ xử lý khi mất mạng / lỗi API** trong **CÀI ĐẶT**:
     - **Tùy chọn 1 (Mặc định — Khuyên dùng): Đưa vào Hàng đợi Chờ AI (`Chờ AI khi có mạng`)** — lập chỉ mục nhẹ tệp PDF mới vào SQLite với `ai_status = 'PENDING_AI'`, **tạm hoãn đổi tên tự động và Smart Project Auto-Filing** cho đến khi AI xử lý xong (tránh tạo tên file sai lệch từ OCR).
     - **Tùy chọn 2: Chạy ngay bằng Offline OCR dự phòng** (WinRT / Tesseract 5).
   - Cho phép tích chọn `[✓]` các văn bản OCR-only / lỗi AI trong **DANH MỤC VĂN BẢN** và bấm **`🔄 Đẩy vào hàng đợi chạy lại AI`**.
   - **`NetworkRecoveryWatcher`:** Tự động kiểm tra kết nối Internet + Gemini API mỗi **30 giây** khi `ai_pending_queue` khác rỗng; khi có mạng trở lại tự động xử lý bù AI, cập nhật SQLite / tóm tắt / liên kết văn bản, chạy đổi tên & xếp thư mục đã hoãn và phát thông báo System Tray riêng theo từng dự án (VD: `[Dự án Cầu Sông Hồng] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)`).
   - Hiển thị huy hiệu trực tiếp **`Mất mạng — Đang chờ AI: N văn bản`** kèm nút **`⚡ Xử lý hàng đợi AI ngay`** ngay trên thanh tiêu đề.

### Nền tảng chuyên dụng Ban QLDA (v1.1.0 → v1.3.0)
- **Cập nhật tự động qua GitHub Releases & Bảo toàn 100% dữ liệu (`core/updater.py`, `migrator.py`):** Tự động sao lưu CSDL WAL-safe vào `portable_data/backups/` trước mọi migration (giữ 5 bản gần nhất); giải nén cập nhật tuyệt đối bỏ qua `portable_data/`; hỗ trợ chuyển dữ liệu sang `%LOCALAPPDATA%\PDF_Document_Manager`.
- **Cô lập đa Dự án & Trung tâm Thông báo theo Dự án:** Bộ lọc dự án tức thì trên thanh tiêu đề cho toàn bộ tab và ngăn kéo thông báo nhóm riêng từng dự án.
- **Tự động tạo nhiều API Key đa Project & Dynamic Model Router:** Hỗ trợ xoay vòng nhiều key, tự điều phối `gemini-3.8-flash` / `gemini-4-hydrogen` / `gemini-4-neon`, tổng hợp ý chính AI 24 cột Excel và Review 3 cột kèm chuỗi Căn cứ / Phúc đáp.

---

## Hướng dẫn sử dụng nhanh (4 bước)

### Bước 1: Khởi chạy ứng dụng
- Chạy bản Portable (`PDFDocumentManager.exe`) hoặc khởi chạy từ mã nguồn: `.\.venv\Scripts\python.exe -m pdf_doc_manager`.

### Bước 2: Thiết lập Multi-Key Gemini AI & Chính sách Mất mạng
- Vào tab **CÀI ĐẶT** → giữ mặc định **`Đưa vào Hàng đợi Chờ AI (Chờ AI khi có mạng — Khuyên dùng)`** và chế độ model **`Tự động theo tính chất công việc (Khuyên dùng)`**.
- Bấm **`⚡ Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng)`** hoặc dán key từ [aistudio.google.com/apikey](https://aistudio.google.com/apikey).

### Bước 3: Khởi tạo Cây 9 Thư mục Dự án Chuẩn
- Vào tab **ĐỔI TÊN & LƯU TRỮ** → bấm **`🗂️ Khởi tạo Hệ thống Thư mục Dự án Chuẩn...`** → chọn mẫu (`DA-CAU-SH`, `CT-BAC-NAM`, `KDT-MOI`) hoặc nhập thông tin dự án của bạn → chọn Thư mục gốc kho lưu trữ → bấm **Lưu Dự án & Khởi tạo 9 Thư mục Chuẩn**.

### Bước 4: Quét thư mục, Giám sát nền & Hoàn tác an toàn
- Thêm thư mục Local / Google Drive trong **THƯ MỤC QUÉT** hoặc bật giám sát nền. Khi có tệp mới (ví dụ *Gói thầu XL-01*, *Công ty CP Xây dựng An Bình*), phần mềm tự trích xuất AI, đổi tên chuẩn và xếp đúng vào 1 trong 9 thư mục chuẩn; mọi thao tác đều có thể **Hoàn tác (Undo Move)** chỉ bằng 1 bấm chuột.

---

## Kiểm thử và đóng gói từ mã nguồn

```powershell
# Chạy giao diện Desktop từ .venv
.\.venv\Scripts\python.exe -m pdf_doc_manager

# Chạy toàn bộ bộ kiểm thử (unit & integration tests)
.\.venv\Scripts\pytest.exe -q

# Tạo lại 5 ảnh minh họa UI v1.3.0 (dữ liệu mẫu + làm mờ bảo mật) & biên dịch Hướng dẫn HTML
.\.venv\Scripts\python.exe scripts\capture_screenshots.py
.\.venv\Scripts\python.exe scripts\build_html_guide.py

# Đóng gói bản Portable Windows (.exe + Tesseract 5 + ZIP)
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

---

## Tài liệu tham khảo

- [Hướng dẫn sử dụng trực quan v1.3.0 (HTML Offline — 1 file duy nhất)](docs/Huong_dan_su_dung.html)
- [Hướng dẫn lấy Gemini API Key nhanh](HUONG_DAN_THEM_API_NHANH.txt)
- [Hướng dẫn sử dụng chi tiết (Markdown)](USER_GUIDE.md)
- [Hướng dẫn Sao lưu & Khôi phục dữ liệu](BACKUP_RESTORE_GUIDE.md)
- [Xử lý sự cố thường gặp](TROUBLESHOOTING.md)
- [Thông tin bản quyền & Mã nguồn mở](THIRD_PARTY_NOTICES.md)
