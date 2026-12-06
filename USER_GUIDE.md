# HƯỚNG DẪN SỬ DỤNG — PDF DOCUMENT MANAGER v1.4.0

Tài liệu hướng dẫn vận hành hàng ngày phần mềm **PDF Document Manager v1.4.0** trên Windows 10/11 (chạy độc lập Portable với Tesseract 5 / Windows Native OCR Offline kết hợp Hybrid Vision AI đa nhà cung cấp, bảo toàn tuyệt đối tệp PDF gốc).

---

## 1. Khởi động phần mềm
- **Bản Portable:** Giải nén `PDF_Document_Manager_v1.4.0_Portable.zip` và nhấp đúp **`PDFDocumentManager.exe`** (không cần cài Python hay Tesseract rời). Mọi dữ liệu cơ sở dữ liệu, cấu hình mã hóa DPAPI và nhật ký được lưu trong thư mục **`portable_data\`**.
- **Bản di trú %LOCALAPPDATA%:** Có thể bật lưu dữ liệu tại `%LOCALAPPDATA%\PDF_Document_Manager` trong tab **CÀI ĐẶT** để cập nhật phiên bản mới không chạm vào dữ liệu cũ.
- Giao diện chính gồm thanh lọc & chọn Dự án trên cùng (`Ctrl+K`), thanh điều hướng bên trái (khởi tạo lười giúp mở app `< 1,5 giây`), ngăn kéo tác vụ nền và thông báo System Tray theo từng Dự án.

---

## 2. Thiết lập AI (Chạy ngay Free Proxy hoặc Tự nhập API Key riêng)

### Cách A — Quét AI ngay không cần tự tạo Key (Free Vision Proxy)
1. Ở lần đầu trích xuất PDF scan khi chưa nhập Key riêng và chưa bật Ollama cục bộ, phần mềm hiển thị hộp thoại xác nhận một lần:
   - **`Đồng ý tiếp tục (Free Proxy)`**: Gửi ảnh nén tối ưu (`<= 180 KB`) tới Proxy trung gian để trích xuất ngay bằng AI Vision (tối đa `50` lượt/ngày mỗi bản cài đặt, `300` lượt/ngày mỗi IP văn phòng). Mọi văn bản PDF có text sạch, bản vẽ phi hành chính và file trùng `SHA-256` đều được lọc bỏ để không tốn lượt.
   - **`Nhập API Key riêng`**: Chuyển nhanh sang tab Cài đặt để dán Key cá nhân.
   - **`Chỉ chạy Offline`**: Chạy bằng WinRT / Tesseract 5 OCR hoặc Ollama nội bộ.
2. **Lưu ý Hồ sơ Mật:** Không dùng Free Proxy công cộng cho văn bản có dấu *Mật / Tối mật / Tuyệt mật*. Hãy bật công tắc **`Chế độ Hồ sơ Mật / Nội bộ — Khóa cứng Cloud API`** trong tab **CÀI ĐẶT** khi xử lý hồ sơ mật.

### Cách B — Tự nhập API Key cá nhân (1.000+ lượt/ngày, hỗ trợ đa hãng)
1. Vào tab **CÀI ĐẶT $\rightarrow$ Cấu hình AI Hub (v1.4.0)**.
2. Bấm nút mở trình duyệt tới **Google AI Studio**, **Groq Console**, **OpenRouter Keys**, hoặc **Mistral Console** để tạo key miễn phí.
3. Dán trực tiếp nhiều **Gemini API Key** (`AIzaSy...` hoặc `AQ....`, mỗi dòng 1 key) hoặc bấm **`📋 Dán & Kiểm tra hàng loạt từ Clipboard`** để phần mềm tự phân loại và kiểm tra toàn bộ key bất đồng bộ.
4. Nếu một phiên bản model Gemini (như `2.5-flash-lite` / `3.5-flash-lite` / `3.8-flash-lite`) bị hạn chế theo key, bấm **`Cập nhật Model (Live)`** để app tự đồng bộ danh sách model hoạt động thực tế của key đó (và dự phòng khẩn cấp bằng `gemma-3-27b-it`).
5. **Bổ sung thêm Provider ngoài & Ollama Local:**
   - Thêm nhanh **Groq** (`qwen/qwen3.8-27b`), **OpenRouter** (`openrouter/free`), **Mistral AI** (`mistral-small-latest`), **Qwen**, **GitHub Models / NVIDIA NIM** (qua **Custom**), hoặc **DeepSeek** (riêng cho văn bản có text).
   - Nếu cài **Ollama** cục bộ (`127.0.0.1:11434`, model Vision như `qwen2.5vl:7b`), phần mềm tự dò ngầm khi khởi động và chạy ưu tiên miễn phí không giới hạn.

### Bảo mật Portable DPAPI & Chuyển cấu hình `.pdmcfg`
- Toàn bộ API Key được mã hóa gắn máy bằng **Windows DPAPI** và tự động che khỏi log/thông báo lỗi. Khi cắm USB Portable qua lại giữa Máy A và Máy B, key của máy cũ được giữ nguyên an toàn.
- Để sao chép key sang máy Windows khác, dùng **Xuất cấu hình mã hóa (`.pdmcfg`)** đặt **Master Password** tại máy nguồn rồi **Nhập cấu hình** ở máy đích.

---

## 3. Quy trình làm việc chuẩn (4 bước)

### Bước 1: Thêm, Gộp Dự án & Quét thư mục (`THƯ MỤC QUÉT`)
1. Chọn mục **THƯ MỤC QUÉT** $\rightarrow$ bấm **`+ Thêm thư mục`** để tạo Dự án mới hoặc **`Gán vào Dự án có sẵn`** (cho phép gộp nhiều thư mục ổ cứng Local và Google Drive vào chung 1 Dự án hợp nhất).
2. Bấm **Quét thư mục đã chọn** (hệ thống dùng SHA-256 tăng dần và tự giám sát nền bằng Watchdog).
3. **Trạng thái Google Drive / Tập tin:**
   - `READY`: Sẵn sàng đọc và trích xuất.
   - `ONLINE_ONLY`: File placeholder chỉ nằm trên mây — phần mềm bỏ qua tải nội dung để tránh nghẽn mạng.
   - `SYNCING` / `LOCKED` / `MISSING` / `ERROR`: Hiển thị rõ trạng thái để xử lý an toàn.

### Bước 2: Trích xuất Văn bản chính, Zoom Pha 2 & Hàng đợi Chờ AI
1. Bấm **Trích xuất văn bản chính** (tự nhận ranh giới phụ lục / hợp đồng đính kèm để chỉ đọc văn bản chính đầu tiên và giữ nguyên 100% PDF gốc).
2. Với PDF scan khó đọc ở vùng đầu trang, phần mềm tự động leo thang **Pha 2 Header Zoom 240 DPI** (tối đa 1 lần/hồ sơ) để bắt chính xác Số hiệu và Ngày ban hành mà không ghi đè Người ký ở cuối trang.
3. Khi mất mạng hoặc hết hạn mức, hồ sơ được đưa vào **Hàng đợi Chờ AI (`PENDING_AI` v2)** (hoãn đổi tên/xếp thư mục cho đến khi có mạng, không lặp vô hạn với tệp hỏng).

### Bước 3: Tra cứu FTS5, Review 3 cột & Cây 9 Thư mục Dự án
- **DANH MỤC VĂN BẢN:** Lọc hợp nhất theo Dự án, Loại văn bản, Nhóm hồ sơ, Khoảng ngày hoặc từ khóa FTS5 tiếng Việt không dấu/có dấu (phân trang `100` mục/trang).
- **CẦN RÀ SOÁT / REVIEW & LIÊN KẾT VB (3 cột):** Danh sách | Trình xem PDF chỉ đọc | Bảng chỉnh sửa + **Khóa trường (`🔒 Đã khóa`)** + Tóm tắt AI & **Chuỗi văn bản liên quan (Căn cứ / Phúc đáp)**. Các trường đã khóa tuyệt đối không bao giờ bị ghi đè khi quét lại.
- **ĐỔI TÊN & LƯU TRỮ:** Khởi tạo nhanh **Cây 9 Thư mục Dự án Chuẩn** (`00_Inbox_Cho_phan_loai` $\rightarrow$ `08_Van_ban_Den_Di_Chung`), xem trước tên cũ $\rightarrow$ tên mới hoặc bật phân loại theo ngưỡng tin cậy kèm nút **Hoàn tác (Undo Move)**.

### Bước 4: Xuất báo cáo Excel (`.xlsx`) an toàn
- Tại **DANH MỤC VĂN BẢN**, bấm **`Xuất Excel...`** (xuất toàn bộ kết quả khớp bộ lọc, tự động bảo vệ chống chèn công thức đầu dòng `=`, `+`, `-`, `@` trên trích yếu/dữ liệu văn bản và chèn Hyperlink mở trực tiếp file PDF/thư mục gốc).

---

## 4. Sao lưu, Khôi phục & Cập nhật
- Trước mọi nâng cấp CSDL hoặc thao tác khôi phục, hệ thống tự động tạo bản sao lưu an toàn WAL tại `portable_data\backups\`.
- Chi tiết quy trình sao lưu/khôi phục xem tại [BACKUP_RESTORE_GUIDE.md](BACKUP_RESTORE_GUIDE.md) và xử lý lỗi tại [TROUBLESHOOTING.md](TROUBLESHOOTING.md).
