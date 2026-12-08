# PDF Document Manager v1.4.17

[![Version](https://img.shields.io/badge/version-v1.4.17-1B3A5C.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6.svg)](#huong-dan-su-dung-nhanh-4-buoc)
[![UI](https://img.shields.io/badge/UI-PySide6%20(Qt6)%20Ti%E1%BA%BFng%20Vi%E1%BB%87t-41CD52.svg)](#giao-dien-thuc-te)
[![Mode](https://img.shields.io/badge/mode-Zero--Key%20Free%20Proxy%20%2B%20Multi--Cloud%20AI%20%2B%20DPAPI-0F766E.svg)](#tinh-nang-noi-bat-v140)

Phần mềm Windows Desktop (**100% Tiếng Việt**, xây dựng bằng **PySide6**) chuyên dụng cho **Ban Quản lý dự án đầu tư xây dựng (Ban QLDA)** giúp **trích xuất PDF scan bằng AI ngay lập tức chưa cần tự tạo API Key qua Zero-Key Free Vision Proxy, kết hợp điều phối đa nhà cung cấp phân tải đan xen (Google Gemini `flash-lite` / `3.8` / `3.5` / `gemma-3-27b-it` + Groq `qwen/qwen3.8-27b` + OpenRouter `openrouter/free` + Mistral + Ollama Local tự dò), bảo mật Portable DPAPI `A -> B -> A` không mất key, gộp nhiều thư mục Local & Google Drive vào 1 Dự án hợp nhất, cây 9 thư mục chuẩn có Hoàn tác (Undo Move) và xuất Excel an toàn chống chèn công thức**.

> 📘 **Đọc bản hướng dẫn offline đầy đủ (1 file HTML duy nhất):** mở trực tiếp [`docs/Huong_dan_su_dung.html`](docs/Huong_dan_su_dung.html) bằng trình duyệt bất kỳ.

---

## Giao diện thực tế

| Danh mục văn bản, Huy hiệu Chờ AI Offline & Nút Đẩy chạy lại AI | Quét thư mục (2 hàng FlowLayout), Gộp Dự án đa thư mục & Google Drive |
| :---: | :---: |
| ![Danh mục văn bản](docs/screenshots/01_main_documents.png) | ![Quét thư mục và Giám sát tự động](docs/screenshots/02_scan_and_watcher.png) |

| Review & Liên kết Văn bản 3 cột (PDF + Summary + Chuỗi Căn cứ / Phúc đáp) | Tab Đổi tên chuẩn, Cây 9 Thư mục Dự án & Hoàn tác (Undo Move) |
| :---: | :---: |
| ![Review và Liên kết VB](docs/screenshots/03_review_split_view.png) | ![Đổi tên và Cây Thư mục Dự án](docs/screenshots/04_rename_preview.png) |

| Cài đặt AI Hub (Free Proxy, BYOK Multi-Provider, DPAPI & Hồ sơ Mật) |
| :---: |
| ![Cài đặt Universal Multi-Provider AI Hub](docs/screenshots/05_settings_multikey.png) |

---

## Kiến trúc luồng xử lý v1.4.17 (Workflow)

```mermaid
flowchart LR
    A["PDF từ Local / Google Drive<br/>& Gộp Dự án đa thư mục"] --> B{"Bộ lọc 4 lớp:<br/>Text sạch / Phi hành chính /<br/>Trùng SHA-256"}
    B -->|"Văn bản text sạch<br/>(Native / CAD)"| E["Trích xuất Regex + NĐ30<br/>(0 lượt AI / 0 tốn quota)"]
    B -->|"File scan cần Vision AI"| C{"Nguồn AI khả dụng?"}
    C -->|"Đã nhập Key cá nhân /<br/>Ollama Local (250ms)"| D["Weighted Striping Vision Pool<br/>Gemini (latest/3.8/3.5/2.5/Gemma)<br/>Groq (Qwen 3.8) / OpenRouter / Mistral"]
    C -->|"Chưa có Key (sau 1 lần<br/>đồng ý FreeProxyConsent)"| P["Cloudflare Free Vision Proxy<br/>(50/ngày ClientID • 300/ngày IP)"]
    D -->|"Thiếu Số/Ngày ở header_field_gate"| Z["Pha 2 Header Zoom 240 DPI<br/>(tối đa 1 lần/hồ sơ)"]
    C -->|"Mất mạng / Hết hạn mức /<br/>Chế độ Hồ sơ Mật"| Q["Hàng đợi PENDING_AI v2<br/>(not_before_utc • max 8 lần) /<br/>WinRT & Tesseract 5 Offline"]
    E --> F["SQLite WAL + FTS5 + Khoá trường"]
    D --> F
    P --> F
    Z --> F
    Q --> F
    F --> H["Smart Project Auto-Filing (9 Thư mục + Undo Move)<br/>& Xuất Excel an toàn chống chèn công thức"]
```

---

## Tính năng nổi bật v1.4.17

### 1. Zero-Key Out-of-the-Box qua Cloudflare Free Vision Proxy (`cloudflare_proxy/`, `proxy_vision_client.py`)
- Người dùng mới mở app lần đầu chưa cần tạo API Key hay cài đặt phức tạp vẫn quét chính xác được file PDF scan nhờ **Free Vision Proxy** miễn phí (hiển thị hộp thoại xác nhận minh bạch một lần `FreeProxyConsentDialog`, cảnh báo không dùng cho tài liệu *Mật / Tối mật*).
- Áp dụng **4 lớp chắn** (`Tier1Verdict`, bỏ qua văn bản phi hành chính có text sạch `NON_ADMIN_NATIVE`, kế thừa kết quả theo mã `SHA-256`, tối ưu JPEG `<= 180 KB`) để chỉ gửi các trang scan thực sự cần AI.
- Giới hạn 2 tầng nguyên tử bằng **Cloudflare Durable Objects SQLite** (`50` lượt/ngày & `8 RPM` theo `X-Client-ID`; `300` lượt/ngày & `24 RPM` theo IP chuẩn hóa `IPv6 /64`).

### 2. Multi-Provider Weighted Striping, Leo thang Pha 2 & Ollama Auto-Discovery
- **Phân tải đan xen song song (Weighted Striping):** Chia bể `VISION_POOL` và `TEXT_ONLY_POOL` độc lập với `AttemptBudget` và cầu dao 3 trạng thái (`CLOSED` / `OPEN` / `HALF_OPEN`); hậu kiểm bằng **Vision Canary** & danh sách `:free` từ OpenRouter để tuyệt đối không gửi ảnh scan sang model Text-only.
- **Hỗ trợ đa hãng & phiên bản model mới nhất:**
  - **Google Gemini:** Nhận diện cả hai định dạng khóa `AIzaSy...` và `AQ....`, mặc định `gemini-flash-lite-latest`, tự động dò model khả dụng theo từng key (`Live Discovery`) và dự phòng linh hoạt giữa `gemini-3.8-flash-lite`, `gemini-3.5-flash-lite`, `gemini-2.5-flash-lite`, `gemini-flash-latest` và `gemma-3-27b-it` (`14.400 RPD` miễn phí riêng).
  - **OpenAI-Compatible BYOK:** **Groq** (`qwen/qwen3.8-27b`), **OpenRouter** (`openrouter/free`), **Mistral AI** (`mistral-small-latest`), **Qwen/DashScope**, **GitHub Models / NVIDIA NIM / Custom URL**, **DeepSeek** (`TEXT_ONLY_POOL`).
  - **Ollama Localhost:** Tự dò ngầm cổng `127.0.0.1:11434` không chặn giao diện (`timeout 250ms`) khi chưa có Key cá nhân, hỗ trợ kiểm tra khả năng Vision trên nhiều phiên bản Ollama (`/api/show`).
- **Tự động leo thang Pha 2 (Header Zoom 240 DPI):** Khi Pha 1 trượt kiểm định cấu trúc Số hiệu/Ngày tại `header_field_gate.py`, hệ thống tự động zoom vùng tiêu đề `240 DPI` tối đa 1 lần/hồ sơ và ghép trường an toàn mà không ghi đè người ký ở footer.

### 3. Chống bão thử lại `PENDING_AI` v2 & Bảo mật DPAPI Portable `A -> B -> A`
- **Hàng đợi `PENDING_AI` thông minh:** Phân 4 nhóm lỗi `AiErrorClass` (`OFFLINE`, `QUOTA`, `TRANSIENT`, `PERMANENT`), lưu `not_before_utc` theo đúng thời điểm hồi quota và dừng sau `8` lần thử đối với hồ sơ hỏng để loại bỏ hoàn toàn tình trạng thử lại mỗi 30 giây.
- **Bảo mật Portable chuẩn doanh nghiệp:**
  - Mã hóa API Key theo máy bằng **Windows DPAPI (`ctypes` `crypt32.dll`)**, bảo toàn key của máy cũ khi chạy USB qua lại nhiều máy (`_foreign_provider_key_blobs` + `orphan_provider_key_blobs`), sao lưu tự động `config.json.bak` / `.pre-import-*.bak` và hỗ trợ **Xuất / Nhập tệp cấu hình `.pdmcfg`** mã hóa AES-256-GCM bằng Master Password.
  - Bộ lọc **SecretScrubber** tự động che 100% API Key trong mọi file log, traceback và thông báo lỗi CSDL; nút **Chế độ Hồ sơ Mật / Nội bộ** khóa cứng mọi kết nối Cloud.
  - Tự động chống chèn công thức Excel (`=`, `+`, `-`, `@`) khi xuất `.xlsx` và xác minh chữ ký/SHA-256 khi tự động cập nhật.

---

## Hướng dẫn sử dụng nhanh (4 bước)

### Bước 1: Khởi chạy ứng dụng
- Giải nén `PDF_Document_Manager_v1.4.9_Portable.zip` và mở `PDFDocumentManager.exe` (hoặc chạy từ mã nguồn: `.\.venv\Scripts\python.exe -m pdf_doc_manager`).

### Bước 2: Dùng ngay Free Proxy hoặc nhập API Key cá nhân (30 giây)
- **Không cần Key:** Bấm **Đồng ý tiếp tục (Free Proxy)** khi app hỏi lần đầu để quét thử file scan ngay.
- **Dùng Key riêng (khuyên dùng cho lô lớn):** Vào **CÀI ĐẶT** → bấm mở **Google AI Studio**, **Groq Console**, **OpenRouter Keys**, hoặc **Mistral Console** → copy Key → bấm **`📋 Dán & Kiểm tra hàng loạt từ Clipboard`** (xem thêm [HUONG_DAN_THEM_API_NHANH.txt](HUONG_DAN_THEM_API_NHANH.txt)).

### Bước 3: Gán thư mục (hoặc nhiều thư mục vào cùng 1 Dự án)
- Vào **THƯ MỤC QUÉT** → bấm **`+ Thêm thư mục`** → chọn **`Gán vào Dự án có sẵn`** để gộp nhiều thư mục (Local + Google Drive) vào chung 1 Dự án, hoặc **`Tạo Dự án mới`**.

### Bước 4: Quét, Rà soát 3 cột & Xuất Excel an toàn
- Quét & trích xuất trong **THƯ MỤC QUÉT**, rà soát/khóa trường trong **CẦN RÀ SOÁT** hoặc **REVIEW & LIÊN KẾT VB**, sau đó xuất báo cáo `.xlsx` an toàn hoặc phân loại vào cây 9 thư mục chuẩn (có Hoàn tác 1 chạm).

---

## Kiểm thử, Cloudflare Proxy & Đóng gói từ mã nguồn

```powershell
# Chạy giao diện Desktop từ .venv
.\.venv\Scripts\python.exe -m pdf_doc_manager

# Chạy toàn bộ bộ kiểm thử (unit & integration tests)
.\.venv\Scripts\python.exe -m pytest -m "not real_tesseract" -q

# Kiểm định giao diện 1280x720 & 1366x768 trước phát hành
.\.venv\Scripts\python.exe .\scripts\qa_preflight_audit.py

# Đóng gói bản Slim Portable Windows (.exe + Tesseract 5 + ZIP)
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

---

## Tài liệu tham khảo

- [Hướng dẫn sử dụng trực quan (HTML Offline — 1 file duy nhất)](docs/Huong_dan_su_dung.html)
- [Hướng dẫn lấy & cấu hình API Key nhanh (Free Proxy / Gemini / Groq / OpenRouter / Mistral / Ollama)](HUONG_DAN_THEM_API_NHANH.txt)
- [Hướng dẫn tự triển khai Cloudflare Free Vision Proxy](cloudflare_proxy/DEPLOY.md)
- [Hướng dẫn sử dụng chi tiết (Markdown)](USER_GUIDE.md)
- [Hướng dẫn Sao lưu & Khôi phục dữ liệu](BACKUP_RESTORE_GUIDE.md)
- [Xử lý sự cố thường gặp](TROUBLESHOOTING.md)
- [Thông tin bản quyền & Mã nguồn mở](THIRD_PARTY_NOTICES.md)
