# PDF Document Manager v1.2.0

[![Version](https://img.shields.io/badge/version-v1.2.0-1B3A5C.svg)](pyproject.toml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D6.svg)](#huong-dan-su-dung-nhanh-4-buoc)
[![UI](https://img.shields.io/badge/UI-PySide6%20(Qt6)%20Ti%E1%BA%BFng%20Vi%E1%BB%87t-41CD52.svg)](#giao-dien-thuc-te)
[![Mode](https://img.shields.io/badge/mode-Multi--Project%20%2B%20Auto--Update%20%2B%20100%25%20Offline-0F766E.svg)](#tinh-nang-noi-bat-v120)
[![Tests](https://img.shields.io/badge/pytest-287%20passed-16A34A.svg)](#kiem-thu-va-dong-goi-tu-ma-nguon)

Phần mềm Windows Desktop (giao diện **100% Tiếng Việt** xây dựng bằng **PySide6**) chuyên dụng cho **Ban Quản lý dự án đầu tư xây dựng (Ban QLDA)** giúp **quản lý đa dự án độc lập, thông báo riêng theo từng dự án, cập nhật tự động an toàn không mất dữ liệu, quét & phân loại văn bản hành chính (NĐ 30/2020/NĐ-CP) & hồ sơ kỹ thuật xây dựng, tổng hợp ý chính AI, theo dõi chuỗi Hỏi – Trả lời / Căn cứ, đổi tên & lưu trữ chuẩn Ban QLDA và xuất Excel điều hành**.

> 📘 **Đọc bản hướng dẫn offline đầy đủ (1 file HTML duy nhất, kèm sẵn ảnh minh họa v1.2.0):** mở trực tiếp [`docs/Huong_dan_su_dung.html`](docs/Huong_dan_su_dung.html) bằng trình duyệt bất kỳ.

---

## Giao diện thực tế (v1.2.0)

| Danh mục văn bản, Checkbox `[✓]` & Tổng hợp ý chính (AI) | Quét thư mục, Google Drive & Giám sát tự động |
| :---: | :---: |
| ![Danh mục văn bản](docs/screenshots/01_main_documents.png) | ![Quét thư mục và Giám sát tự động](docs/screenshots/02_scan_and_watcher.png) |

| Review & Liên kết Văn bản 3 cột (PDF + Summary + Chuỗi Căn cứ / Phúc đáp) | Tab riêng Đổi tên chuẩn & Lưu trữ cây thư mục Ban QLDA |
| :---: | :---: |
| ![Review và Liên kết VB](docs/screenshots/03_review_split_view.png) | ![Đổi tên và Lưu trữ Ban QLDA](docs/screenshots/04_rename_preview.png) |

| Cài đặt Dynamic Model Router & Trình tự động tạo nhiều API Key (Multi-Project) |
| :---: |
| ![Cài đặt AI Dynamic Router và Multi-Key](docs/screenshots/05_settings_multikey.png) |

---

## Kiến trúc luồng xử lý v1.1.0 (Workflow)

```mermaid
flowchart LR
    A["Thư mục Local / Google Drive / subst"] --> B["Quét tăng dần (SHA-256) &<br/>Watchdog + Polling 30s"]
    B --> C{"Dynamic Model Router<br/>(Auto / Manual)"}
    C -->|"fast_scan & phân loại kỹ thuật"| D["gemini-3.8-flash /<br/>gemini-3.5-flash-lite<br/>(Multi-Key 8 luồng)"]
    C -->|"executive_summary & chuỗi liên kết"| R["gemini-4-hydrogen / gemini-4-neon<br/>(Fallback gemini-3.8-flash)"]
    C -->|"100% Offline / Mất mạng"| E["Windows Native OCR (WinRT)<br/>/ Tesseract 5 (vie+eng) + Lọc dấu đỏ"]
    D --> F["Phân loại NĐ 30 + 9 loại Hồ sơ kỹ thuật<br/>(HĐ, PLHĐ, Bản vẽ khung tên, CDKT, DT, BBNT, CO-CQ...)"]
    E --> F
    R --> G["SQLite WAL + FTS5<br/>Executive Summary + Chuỗi Căn cứ / Phúc đáp"]
    F --> G
    G --> H["Tab Đổi tên & Lưu trữ Ban QLDA<br/>(In-place / Copy / 01_Phap_ly .. 06_GPMB)"]
    G --> I["Tab Review & Liên kết VB (3 cột)<br/>Tự đánh dấu Đã trả lời / Quá hạn"]
    G --> J["Xuất Excel (.xlsx) 24 cột<br/>Độ khẩn, Chiều VB, Ý chính AI & Hyperlink"]
```

---

## Tính năng nổi bật v1.2.0

### Nâng cấp mới trong v1.2.0 (Ban QLDA Multi-Project & Auto-Update Edition)
- **Cập nhật tự động qua GitHub Releases & Bảo toàn dữ liệu 100% (`core/updater.py`):**
  - Nút **`Kiểm tra & Cập nhật phiên bản mới`** ngay trong tab **CÀI ĐẶT** và cửa sổ **Giới thiệu**, tự động truy vấn `cuongqd85/PDF_Document_Manager/releases/latest`, tải bản Portable `.zip`, giải nén `_internal/` & `PDFDocumentManager.exe` **tuyệt đối bỏ qua `portable_data/`** (không bao giờ ghi đè `config.json`, CSDL SQLite hay `playwright_profile/`) và khởi động lại sạch.
  - Tùy chọn 1 chạm lưu dữ liệu người dùng tại `%LOCALAPPDATA%\PDF_Document_Manager` (tự động di chuyển an toàn WAL-safe) để thay thế toàn bộ thư mục app cũng không bao giờ ảnh hưởng dữ liệu.
  - **Tự động sao lưu trước Migration (`migrator.py`):** Trước mọi bước nâng cấp schema SQLite khi khởi động, tự động sao lưu CSDL sang `portable_data/backups/documents_pre_v{version}_{timestamp}.db` (giữ lại 5 bản gần nhất).
- **Cô lập theo Dự án / Thư mục & Trung tâm Thông báo riêng từng Dự án (`008_project_notifications.sql`):**
  - Mỗi thư mục giám sát (`watched_folders`) gắn với **Tên Dự án / Mã Dự án** riêng (mặc định tên thư mục, chỉnh sửa trực tiếp trong tab **THƯ MỤC QUÉT**) và 3 công tắc thông báo riêng: `notify_new_docs`, `notify_urgent`, `notify_overdue_sla`.
  - **Bộ lọc Dự án trên thanh tiêu đề (`MainWindow`):** Chọn **`Tất cả dự án`** hoặc 1 dự án cụ thể để lọc tức thì toàn bộ `Dashboard`, `Danh mục văn bản`, `Review & Liên kết VB`, `Đổi tên & Lưu trữ` và `Thống kê` mà không cần quét lại file.
  - **Thông báo Windows System Tray riêng từng Dự án & Trung tâm Thông báo theo Dự án (Drawer/Badge):** Nhóm chặt theo từng dự án (VD: `[Dự án Cầu Cẩm Lý] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)`) thay vì cộng dồn toàn cục; bấm vào thông báo dự án nào mở thẳng ứng dụng đã lọc đúng sang dự án & văn bản mới/hỏa tốc/quá hạn đó.

### Nền tảng chuyên dụng Ban QLDA (v1.1.0 → v1.2.0)

1. **Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng — `key_provisioner.py`):**
   - Trình hướng dẫn ngay trong tab **CÀI ĐẶT** cho phép chọn **1–5 API Key (mặc định 3)**, dùng **Playwright** mở hồ sơ trình duyệt Chrome/Edge bền vững tới `aistudio.google.com/apikey`, tự tạm dừng chờ đăng nhập Google / 2FA, lặp *N* lần bấm *Create API key → Create API key in new project*, lọc trùng, kiểm tra **live API ping** và tự lưu vào `config.ai.api_keys` (kèm hướng dẫn dự phòng chi tiết nếu máy chưa cài trình duyệt Playwright).
2. **Điều phối Model thông minh theo tính chất công việc (`model_router.py`):**
   - Tự động dò danh sách model đang hoạt động qua `client.models.list()` và loại bỏ hoàn toàn các model `gemini-2.5-*` đã cũ.
   - `fast_scan` & `non_standard_classification`: tự động chọn `gemini-3.8-flash` / `gemini-3.5-flash-lite` tốc độ cao.
   - `executive_summary` & `reference_chain_analysis`: tự động chọn `gemini-4-hydrogen` / `gemini-4-neon` suy luận sâu (tự động fallback sang `gemini-3.8-flash` nếu bị giới hạn Free Tier).
   - Hỗ trợ chuyển linh hoạt giữa **`Tự động theo tính chất công việc (Khuyên dùng)`** và chọn thủ công 1 model cố định trong Cài đặt.
3. **Tab chuyên biệt `ĐỔI TÊN & LƯU TRỮ` & Cây thư mục chuẩn Ban QLDA (`rename_view.py`, `file_renamer.py`):**
   - Tách toàn bộ cấu hình đổi tên ra khỏi Cài đặt sang tab riêng trực quan với checkbox từng file `[✓]`, cho phép nhấp đúp chỉnh sửa trực tiếp từng tên file đích.
   - Tùy chọn thành phần đặt tên: `[Ngày]`, `[Loại VB]`, `[Số hiệu]`, `[Cơ quan]`, `[Trích yếu]`.
   - 3 chế độ lưu an toàn: **(1) Đổi tên trực tiếp (In-place)**, **(2) Sao chép & đổi tên sang thư mục đích**, **(3) Lưu trữ (Copy/Move) vào cây thư mục chuẩn Ban QLDA**: `01_Phap_ly`, `02_Thiet_ke_Du_toan`, `03_Dau_thau_Hop_dong`, `04_Thi_cong_QLCL`, `05_Thanh_quyet_toan`, `06_GPMB`.
4. **Tổng hợp ý chính điều hành & Nhận diện Độ khẩn / Thời hạn (`summary_service.py`):**
   - Bổ sung cột tích chọn `[✓]` và nút **`✨ Tổng hợp ý chính (AI)`** ngay trên `DANH MỤC VĂN BẢN`.
   - Trích xuất JSON cấu trúc gồm: `executive_summary` (tóm tắt cho Lãnh đạo), `key_requests_or_decisions` (yêu cầu / quyết định chính), `deadlines_or_assignees` (thời hạn / đơn vị thực hiện), `urgency_level` (`Hỏa tốc` / `Thượng khẩn` / `Khẩn` / `Thường`), `direction` (`Văn bản Đến` / `Văn bản Đi` / `Nội bộ`), lưu SQLite và xuất ra **24 cột Excel** có tô màu cảnh báo trực quan.
5. **Review 3 cột & Theo dõi chuỗi Hỏi – Trả lời / Căn cứ (`review_view.py`, `reference_linker.py`):**
   - Tab **`REVIEW & LIÊN KẾT VB`** chia 3 cột: **(Trái)** danh sách lọc kèm huy hiệu `Đã trả lời` / `Chờ xử lý` / `Quá hạn`; **(Giữa)** trình xem PDF độ phân giải cao + biểu mẫu sửa/khóa trường & thẻ Tóm tắt điều hành; **(Phải)** **Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời)**.
   - Tự động trích xuất toàn bộ số văn bản viện dẫn (`Căn cứ...`, `Phúc đáp / Trả lời công văn số...`, `Kèm theo...`), liên kết trong SQLite cho phép bấm nhảy nhanh giữa văn bản gốc và văn bản trả lời, đồng thời tự động đánh dấu văn bản đến là **`Đã trả lời`** khi có văn bản đi phúc đáp khớp số.
6. **Phân loại nâng cao Hồ sơ Kỹ thuật Xây dựng (`document_classifier.py`):**
   - Nâng cấp luật trích xuất & prompt Gemini Vision cho 9+ loại hồ sơ phi hành chính phổ biến tại Ban QLDA: **Hợp đồng (`HĐ`)**, **Phụ lục hợp đồng (`PLHĐ`)**, **Bản vẽ (`BV`)** (tự đọc khung tên góc dưới-phải bản vẽ khổ ngang lấy Mã bản vẽ làm `doc_number` và Tên bản vẽ làm `summary`), **Chỉ dẫn kỹ thuật (`CDKT`)**, **Dự toán / Bảng giá (`DT`)**, **HSMT / HSDT**, **Báo cáo khảo sát / Thẩm tra (`BCKS`/`BCTT`)**, **Biên bản nghiệm thu (`BBNT`)**, **Chứng chỉ / CO-CQ (`CC`)**, kèm trình quản lý **Quy tắc tùy chỉnh (Custom Rules)** trong Cài đặt.

---

## Hướng dẫn sử dụng nhanh (4 bước)

### Bước 1: Khởi chạy ứng dụng
- Chạy bản Portable (`PDFDocumentManager.exe`) hoặc khởi chạy từ mã nguồn: `.\.venv\Scripts\python.exe -m pdf_doc_manager`.

### Bước 2: Thiết lập Multi-Key Gemini AI (Tự động hoặc Thủ công)
- Vào tab **CÀI ĐẶT** → chọn chế độ model **`Tự động theo tính chất công việc (Khuyên dùng)`**.
- Bấm **`⚡ Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng)`**, chọn số lượng (1–5, mặc định 3) và làm theo hướng dẫn đăng nhập Google/2FA (hoặc dán thủ công từ [aistudio.google.com/apikey](https://aistudio.google.com/apikey)).
- *(Nếu bỏ trống API Key, ứng dụng vẫn chạy 100% Offline bằng Windows OCR / Tesseract 5 và bộ tóm tắt Offline Heuristic.)*

### Bước 3: Quét thư mục, Tổng hợp ý chính & Review chuỗi văn bản
- Thêm thư mục Local / Google Drive trong **THƯ MỤC QUÉT** → bấm **Quét & Trích xuất**.
- Tại **DANH MỤC VĂN BẢN**, tích chọn `[✓]` các văn bản quan trọng → bấm **`✨ Tổng hợp ý chính (AI)`** → bấm **Xuất Excel**.
- Mở tab **REVIEW & LIÊN KẾT VB** để kiểm tra chuỗi **Căn cứ / Hỏi – Trả lời**, bấm nhảy nhanh giữa các văn bản liên quan và theo dõi trạng thái `Đã trả lời` / `Chờ xử lý` / `Quá hạn`.

### Bước 4: Đổi tên chuẩn & Lưu trữ Ban QLDA
- Mở tab **ĐỔI TÊN & LƯU TRỮ**, chọn thành phần tên file (`[Ngày]`, `[Loại VB]`, `[Số hiệu]`, `[Cơ quan]`, `[Trích yếu]`), chỉnh sửa trực tiếp tên file nếu cần, chọn 1 trong 3 chế độ lưu (In-place / Copy / Lưu trữ cây `01_Phap_ly` .. `06_GPMB`) và bấm **Thực thi**.

---

## Kiểm thử và đóng gói từ mã nguồn

```powershell
# Chạy giao diện Desktop từ .venv
.\.venv\Scripts\python.exe -m pdf_doc_manager

# Chạy toàn bộ bộ kiểm thử (277 unit & integration tests)
.\.venv\Scripts\pytest.exe -q

# Tạo lại 5 ảnh minh họa UI v1.1.0 & biên dịch Hướng dẫn HTML
.\.venv\Scripts\python.exe scripts\capture_screenshots.py
.\.venv\Scripts\python.exe scripts\build_html_guide.py

# Đóng gói bản Portable Windows (.exe + Tesseract 5 + ZIP)
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

---

## Tài liệu tham khảo

- [Hướng dẫn sử dụng trực quan v1.1.0 (HTML Offline — 1 file duy nhất)](docs/Huong_dan_su_dung.html)
- [Hướng dẫn lấy Gemini API Key nhanh](HUONG_DAN_THEM_API_NHANH.txt)
- [Hướng dẫn sử dụng chi tiết (Markdown)](USER_GUIDE.md)
- [Hướng dẫn Sao lưu & Khôi phục dữ liệu](BACKUP_RESTORE_GUIDE.md)
- [Xử lý sự cố thường gặp](TROUBLESHOOTING.md)
- [Thông tin bản quyền & Mã nguồn mở](THIRD_PARTY_NOTICES.md)

---

*Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved.*
