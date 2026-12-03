# HƯỚNG DẪN SỬ DỤNG — PDF DOCUMENT MANAGER (v1.0.0)

Tài liệu hướng dẫn vận hành hàng ngày phần mềm **PDF Document Manager** trên Windows 10/11 (hoạt động 100% offline, bảo toàn tuyệt đối file PDF gốc).

---

## 1. Khởi động phần mềm
- **Bản Portable:** Mở thư mục `PDFDocumentManager-1.0.0-Portable` và nhấp đúp **`PDFDocumentManager.exe`**. Dữ liệu được lưu ngay trong thư mục `portable_data\`.
- **Bản cài đặt (Installed):** Mở từ Start Menu **PDF Document Manager**. Dữ liệu được lưu tại `%LOCALAPPDATA%\PDFDocumentManager\`.
- Giao diện chính gồm thanh tìm nhanh trên cùng (`Ctrl+K`), menu 7 màn hình bên trái, bảng điều khiển tiến trình tác vụ nền bên dưới và thanh trạng thái dưới cùng.

---

## 2. Quy trình làm việc chuẩn (4 bước)

### Bước 1: Thêm & Quét thư mục (`THƯ MỤC QUÉT`)
1. Chọn mục **THƯ MỤC QUÉT** ở thanh bên trái (hoặc nhấn `+ Thêm thư mục` trên Dashboard).
2. Bấm **Thêm thư mục...**, chọn thư mục chứa PDF (hỗ trợ thư mục ổ cứng hoặc thư mục đồng bộ Google Drive cục bộ).
3. Bấm **Quét thư mục đã chọn** (hoặc **Quét lại toàn bộ** khi cần kiểm tra lại mọi file).
4. **Trạng thái Google Drive / Tập tin:**
   - `READY`: File sẵn sàng trên ổ đĩa, có thể đọc và trích xuất bình thường.
   - `ONLINE_ONLY`: File chỉ có trên mây (placeholder). Phần mềm **bỏ qua đọc nội dung** để tránh tự động tải hàng loạt gây đầy ổ đĩa/nghẽn mạng.
   - `SYNCING`: Google Drive đang đồng bộ; thử lại sau vài giây.
   - `LOCKED`: File đang mở bởi ứng dụng khác.
   - `MISSING` / `ERROR`: File đã di chuyển/xóa hoặc PDF bị lỗi cấu trúc/mã hóa.

### Bước 2: Chạy OCR & Trích xuất văn bản chính
1. Trong **THƯ MỤC QUÉT**, bấm **Trích xuất văn bản chính** (tự động bật cơ chế **OCR tuần tự và dừng sớm** cho văn bản scan/hybrid).
2. Phần mềm tự động:
   - Phát hiện trang đầu tiên của phụ lục (`PHỤ LỤC`, `KÈM THEO`, `ĐÍNH KÈM`, bảng kê...) hoặc văn bản hành chính thứ hai trong cùng 1 file PDF.
   - **Chỉ đọc và trích xuất thông tin của văn bản chính đầu tiên**, bỏ qua phụ lục/văn bản đính kèm phía sau.
   - Với PDF scan nhiều trang, hệ thống OCR từng trang theo thứ tự và **dừng OCR ngay** khi gặp ranh giới phụ lục (giảm mạnh thời gian OCR).
   - File PDF gốc **không bị cắt ghép hay thay đổi bất kỳ byte nào**.
3. Các tác vụ chạy ở luồng nền; bạn có thể theo dõi thanh tiến trình hoặc bấm **Hủy tác vụ** bất kỳ lúc nào.

### Bước 3: Tra cứu & Kiểm duyệt (`DANH MỤC VĂN BẢN`, `TÌM KIẾM`, `CẦN RÀ SOÁT`)
- **DANH MỤC VĂN BẢN:**
  - Lọc nhanh theo trạng thái kiểm tra, dự án, nhóm hồ sơ, loại văn bản, trạng thái file, khoảng ngày, hoặc từ khóa.
  - Nhấp đúp vào bất kỳ dòng nào để mở hộp thoại **Chi tiết văn bản & xem trang PDF gốc**.
  - Hỗ trợ chọn nhiều dòng để **Chạy OCR lại** hoặc **Trích xuất lại**.
- **TÌM KIẾM (hoặc nhấn `Ctrl+K`):**
  - Tìm toàn văn tốc độ cao bằng SQLite FTS5 trên Số văn bản, Trích yếu, Cơ quan ban hành, **Kính gửi**, Người ký, Dự án và nội dung văn bản chính (hỗ trợ cả có dấu và không dấu tiếng Việt).
- **CẦN RÀ SOÁT:**
  - Giao diện 3 cột: Danh sách hồ sơ cần kiểm tra bên trái | Trình xem PDF chỉ đọc ở giữa (hỗ trợ chuyển trang, phóng to/thu nhỏ, mở ngoài) | Bảng chỉnh sửa & Khóa trường bên phải.
  - Bấm nút **`Tr.X`** cạnh mỗi trường để nhảy đúng đến trang PDF nguồn chứa thông tin đó.
  - **Khóa trường (`🔒 Đã khóa`):** Khi bạn sửa thủ công và bấm lưu, trường sẽ tự động được khóa (hoặc bật nút khóa thủ công). Các lần quét/trích xuất/OCR lại sau này **không bao giờ ghi đè** trường đã khóa.
  - Bấm **`↩ Gốc`** nếu muốn khôi phục lại giá trị hệ thống đã trích xuất ban đầu.
  - Bấm **`✓ Duyệt đạt`** để xác nhận hoàn tất rà soát hồ sơ.

### Bước 4: Xuất báo cáo Excel (`Xuất Excel...`)
1. Tại màn hình **DANH MỤC VĂN BẢN**, thiết lập bộ lọc và sắp xếp mong muốn (hoặc giữ mặc định để xuất toàn bộ).
2. Bấm **`Xuất Excel...`**.
3. Chọn:
   - Xuất theo bộ lọc hiện tại (hệ thống tự lấy **toàn bộ** kết quả khớp trong CSDL, không bị giới hạn bởi phân trang trên màn hình) hoặc xuất toàn bộ danh mục.
   - Tùy chọn các cột hiển thị (tối đa 18 cột, mặc định gồm STT, Số VB, Ngày VB, Loại VB, Cơ quan ban hành, Người ký, Trích yếu, Kính gửi, Dự án, Nhóm hồ sơ, Trạng thái, Link mở PDF, Link mở thư mục...).
   - Chọn Hyperlink đường dẫn tuyệt đối hoặc tương đối.
4. File `.xlsx` tạo ra cho phép nhấp trực tiếp để mở file PDF gốc trên máy tính.

---

## 3. Thống kê & Cài đặt hệ thống
- **THỐNG KÊ:** Xem biểu đồ phân bố văn bản theo loại, dự án, nhóm hồ sơ, trạng thái rà soát và nhấp để lọc nhanh sang Danh mục.
- **CÀI ĐẶT:**
  - Kiểm tra đường dẫn dữ liệu/DB và chẩn đoán Tesseract OCR (**Kiểm tra Tesseract**).
  - Tinh chỉnh số luồng OCR, DPI mặc định, bật/tắt lọc dấu đỏ OpenCV HSV, cỡ chữ giao diện.
  - Quản lý danh mục **Dự án** và **Từ khóa nhận diện (Aliases)** để tăng độ chính xác gán dự án.
  - **Sao lưu & Khôi phục dữ liệu:** Xem chi tiết trong [BACKUP_RESTORE_GUIDE.md](file:///f:/Projects/PDF_Document_Manager/BACKUP_RESTORE_GUIDE.md).
