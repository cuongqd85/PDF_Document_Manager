# PDF Document Manager v1.3.1

[![Version](https://img.shields.io/badge/version-v1.3.1-1B3A5C.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6.svg)](#huong-dan-su-dung-nhanh-4-buoc)
[![UI](https://img.shields.io/badge/UI-PySide6%20(Qt6)%20Ti%E1%BA%BFng%20Vi%E1%BB%87t-41CD52.svg)](#giao-dien-thuc-te-v131)
[![Mode](https://img.shields.io/badge/mode-Multi--Provider%20AI%20Hub%20%2B%20Offline-0F766E.svg)](#tinh-nang-noi-bat-v131)

Phần mềm Windows Desktop (giao diện **100% Tiếng Việt** xây dựng bằng **PySide6**) chuyên dụng cho **Ban Quản lý dự án đầu tư xây dựng (Ban QLDA)** giúp **trích xuất AI đa nhà cung cấp (Google Gemini `flash-lite` + Groq / OpenRouter / Mistral / DeepSeek / Qwen / Ollama Local / Custom OpenAI-Compatible), dán & kiểm tra hàng loạt API Key từ Clipboard (gọn nhẹ, không phụ thuộc Playwright), gộp nhiều thư mục Local & Google Drive vào cùng 1 Dự án hợp nhất, khởi tạo cây 9 thư mục dự án chuẩn có Hoàn tác (Undo Move), hàng đợi Chờ AI khi mất mạng kèm tự động phục hồi 30 giây và xuất Excel điều hành**.

> 📘 **Đọc bản hướng dẫn offline đầy đủ (1 file HTML duy nhất, kèm sẵn ảnh minh họa đã làm mờ bảo mật):** mở trực tiếp [`docs/Huong_dan_su_dung.html`](docs/Huong_dan_su_dung.html) bằng trình duyệt bất kỳ.

---

## Giao diện thực tế (v1.3.1)

| Danh mục văn bản, Huy hiệu Chờ AI Offline & Nút Đẩy chạy lại AI | Quét thư mục (2 hàng FlowLayout), Gộp Dự án đa thư mục & Google Drive |
| :---: | :---: |
| ![Danh mục văn bản](docs/screenshots/01_main_documents.png) | ![Quét thư mục và Giám sát tự động](docs/screenshots/02_scan_and_watcher.png) |

| Review & Liên kết Văn bản 3 cột (PDF + Summary + Chuỗi Căn cứ / Phúc đáp) | Tab Đổi tên chuẩn, Cây 9 Thư mục Dự án & Hoàn tác (Undo Move) |
| :---: | :---: |
| ![Review và Liên kết VB](docs/screenshots/03_review_split_view.png) | ![Đổi tên và Cây Thư mục Dự án](docs/screenshots/04_rename_preview.png) |

| Cài đặt Universal Multi-Provider AI Hub & Dán hàng loạt API Key từ Clipboard |
| :---: |
| ![Cài đặt Universal Multi-Provider AI Hub](docs/screenshots/05_settings_multikey.png) |

---

## Kiến trúc luồng xử lý v1.3.1 (Workflow)

```mermaid
flowchart LR
    A["Nhiều thư mục Local (E:\\) &<br/>Cloud Sync thuộc cùng 1 Dự án"] --> B["Quét độc lập theo thư mục<br/>& Gộp Dự án hợp nhất"]
    B --> C{"Mạng & AI Hub<br/>sẵn sàng?"}
    C -->|"Có mạng"| D["Universal Multi-Provider AI Hub<br/>Gemini flash-lite-latest -> Groq / OpenRouter / Ollama"]
    C -->|"Mất mạng / Lỗi API<br/>(Mặc định: Chờ AI)"| Q["Hàng đợi ai_pending_queue<br/>(PENDING_AI • Hoãn đổi tên & xếp thư mục)"]
    Q -->|"NetworkRecoveryWatcher (30s)<br/>tự xả hàng đợi khi có mạng"| D
    C -->|"Chế độ Offline OCR dự phòng"| E["Windows Native OCR (WinRT)<br/>/ Tesseract 5 (vie+eng)"]
    D --> F["SQLite WAL + FTS5<br/>Metadata + Ý chính AI + Chuỗi Căn cứ"]
    E --> F
    F --> H["Smart Project Auto-Filing<br/>(9 Thư mục Chuẩn + Ngưỡng 0.80 + Undo Move)"]
    F --> I["Thông báo System Tray<br/>gộp theo Dự án hợp nhất"]
    F --> J["Xuất Excel (.xlsx) 24 cột<br/>& Review 3 cột"]
```

---

## Tính năng nổi bật v1.3.1

### Nâng cấp mới trong v1.3.1 (Universal Multi-Provider AI Hub & Multi-Folder Project Consolidation)
1. **Universal Multi-Provider AI Hub (`multi_provider_client.py`, `model_router.py`, `settings_view.py`):**
   - **Google Gemini mặc định `gemini-flash-lite-latest`**, tự động dự phòng sang `gemini-2.5-flash-lite` / `gemini-flash-latest` cho cả khóa `AQ....` và `AIzaSy...`.
   - **Hỗ trợ mọi nhà cung cấp chuẩn OpenAI-Compatible** với bộ mẫu 1 chạm (1-click Presets): **Groq**, **OpenRouter**, **Mistral AI**, **DeepSeek**, **Qwen / DashScope**, **Ollama Local** (`http://localhost:11434/v1`), hoặc **Custom Base URL + Model + API Key**.
   - **Chuỗi Dự phòng Đa Nhà cung cấp (Multi-Provider Fallback Pool):** Cấu hình thứ tự ưu tiên giữa Gemini và các Provider ngoài, tự động chuyển dự phòng (failover) ngay khi gặp HTTP `429` / `403` / `503` / timeout, kèm nút **Kiểm tra kết nối API** riêng cho từng Provider.
   - **Loại bỏ hoàn toàn Playwright nặng nề (>120 MB)** khỏi bản đóng gói Portable và thay bằng luồng **"Lấy & Nhập nhanh nhiều API Key"**:
     - Nút mở trực tiếp trang lấy key trên trình duyệt mặc định thật (`aistudio.google.com/apikey`, `console.groq.com/keys`, `openrouter.ai/keys`).
     - Nút **`📋 Dán & Kiểm tra hàng loạt từ Clipboard`** tự động tách & lọc trùng toàn bộ key (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`), kiểm tra kết nối trực tiếp và lưu ngay các key đang hoạt động.
2. **Giao diện Auto-Wrapping FlowLayout & Bảng dữ liệu không cắt chữ (`folders_view.py`, `documents_view.py`, `review_view.py`, `rename_view.py`):**
   - Thanh công cụ trong **THƯ MỤC QUÉT** được chia thành **2 hàng theo nhóm với `FlowLayout` tự động xuống dòng** (`Quản lý Thư mục & Dự án` / `Thao tác Quét & Trích xuất AI`) giúp 100% nhãn nút tiếng Việt hiển thị đầy đủ, không cắt chữ ở độ phân giải `1280x720` và `1366x768`.
   - Chuẩn hóa độ rộng cột `QTableWidget` / `QTableView` (`ResizeToContents` cho cột trạng thái/đếm, `Interactive` với độ rộng tối thiểu hợp lý cho cột đường dẫn/dự án).
3. **Gộp Nhiều Thư mục vào Cùng 1 Dự án (Multi-Folder Project Consolidation):**
   - Cho phép gán **nhiều đường dẫn thư mục khác nhau** (ổ cục bộ và thư mục đồng bộ đám mây) vào **cùng 1 Tên / Mã Dự án hợp nhất** qua hộp thoại chọn **`Gán vào Dự án có sẵn`** hoặc **`Tạo Dự án mới`** khi thêm hoặc chỉnh sửa thư mục.
   - Quét độc lập từng thư mục (lịch sử quét riêng từng thư mục) nhưng **tổng hợp toàn bộ văn bản, KPI, biểu đồ Dashboard, danh sách Review và thông báo System Tray dưới 1 Dự án hợp nhất** trên bộ lọc `Dự án:` ở thanh tiêu đề.
   - Hiển thị đồng thời bảng **Tổng hợp theo Dự án (Gộp đa thư mục)** và chi tiết từng thư mục trong **THƯ MỤC QUÉT** và **DASHBOARD**.

### Nền tảng chuyên dụng Ban QLDA (v1.1.0 → v1.3.1)
- **Khởi tạo Cây 9 Thư mục Dự án Chuẩn & Tự động Phân loại có Hoàn tác (`core/project_organizer.py`):** 1 chạm tạo 9 thư mục chuẩn (`00_Inbox_Cho_phan_loai` → `08_Van_ban_Den_Di_Chung`), hỗ trợ 3 bộ mẫu trung tính (`DA-CAU-SH`, `CT-BAC-NAM`, `KDT-MOI`).
- **Hàng đợi Chờ AI khi mất mạng & Phục hồi nền 30 giây (`network_watcher.py`):** Lập chỉ mục nhẹ `PENDING_AI`, hoãn đổi tên/xếp thư mục cho đến khi có mạng để đảm bảo độ chính xác AI tuyệt đối.
- **Cập nhật tự động qua GitHub Releases & Bảo toàn 100% dữ liệu (`core/updater.py`):** Tự động sao lưu WAL-safe trước mọi migration; giải nén cập nhật tuyệt đối bỏ qua `portable_data/`.

---

## Hướng dẫn sử dụng nhanh (4 bước)

### Bước 1: Khởi chạy ứng dụng
- Chạy bản Slim Portable (`PDFDocumentManager.exe`) hoặc khởi chạy từ mã nguồn: `.\.venv\Scripts\python.exe -m pdf_doc_manager`.

### Bước 2: Thiết lập Universal Multi-Provider AI Hub (30 giây)
- Vào tab **CÀI ĐẶT** → bấm các nút mở nhanh **Google AI Studio**, **Groq Console**, hoặc **OpenRouter Keys** trên trình duyệt mặc định của bạn.
- Copy 1 hoặc nhiều API Key (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`) rồi bấm **`📋 Dán & Kiểm tra hàng loạt từ Clipboard`** — phần mềm tự nhận diện, kiểm tra live và lưu tự động.
- Có thể thêm nhanh các Provider ngoài như **Mistral**, **DeepSeek**, **Qwen/DashScope**, **Ollama Local** hoặc **Custom** vào **Chuỗi Dự phòng Đa Nhà cung cấp**.

### Bước 3: Gán thư mục (hoặc nhiều thư mục vào cùng 1 Dự án)
- Vào tab **THƯ MỤC QUÉT** → bấm **`+ Thêm thư mục`** → chọn **`Gán vào Dự án có sẵn`** để gộp nhiều thư mục (Local + Cloud) vào cùng 1 Dự án, hoặc **`Tạo Dự án mới`**.

### Bước 4: Quét, Trích xuất AI, Review & Xuất Excel
- Quét từng thư mục độc lập trong **THƯ MỤC QUÉT**, chuyển bộ lọc **`Dự án:`** trên thanh tiêu đề để xem toàn bộ KPI, biểu đồ, danh mục, Review chuỗi văn bản và xuất Excel hợp nhất cho Dự án.

---

## Kiểm thử và đóng gói từ mã nguồn

```powershell
# Chạy giao diện Desktop từ .venv
.\.venv\Scripts\python.exe -m pdf_doc_manager

# Chạy toàn bộ bộ kiểm thử (unit & integration tests)
.\.venv\Scripts\pytest.exe -q

# Đóng gói bản Slim Portable Windows (.exe + Tesseract 5 + ZIP — không gồm Playwright)
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

---

## Tài liệu tham khảo

- [Hướng dẫn sử dụng trực quan (HTML Offline — 1 file duy nhất)](docs/Huong_dan_su_dung.html)
- [Hướng dẫn lấy API Key nhanh (Gemini / Groq / OpenRouter)](HUONG_DAN_THEM_API_NHANH.txt)
- [Hướng dẫn sử dụng chi tiết (Markdown)](USER_GUIDE.md)
- [Hướng dẫn Sao lưu & Khôi phục dữ liệu](BACKUP_RESTORE_GUIDE.md)
- [Xử lý sự cố thường gặp](TROUBLESHOOTING.md)
- [Thông tin bản quyền & Mã nguồn mở](THIRD_PARTY_NOTICES.md)
