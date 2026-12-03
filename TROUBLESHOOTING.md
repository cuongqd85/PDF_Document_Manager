# XỬ LÝ SỰ CỐ THƯỜNG GẶP (TROUBLESHOOTING)

Tài liệu hỗ trợ khắc phục nhanh các vấn đề thường gặp khi vận hành **PDF Document Manager v1.0.0** trên Windows offline.

---

## 1. Vị trí tệp Nhật ký lỗi (`Logs`) để chẩn đoán
Mọi sự cố hệ thống và ngoại lệ không mong muốn (`sys.excepthook`) đều được ghi vào hai tệp quay vòng:
- **Bản Portable:** `<thư_mục_ứng_dụng>\portable_data\logs\app.log` và `error.log`
- **Bản cài đặt chuẩn:** `%LOCALAPPDATA%\PDFDocumentManager\logs\app.log` và `error.log`

Khi gửi báo lỗi cho kỹ thuật, hãy kiểm tra các dòng `ERROR` hoặc `CRITICAL` mới nhất trong `error.log`.

---

## 2. Tesseract OCR chưa sẵn sàng hoặc thiếu tiếng Việt (`vie`)
- **Triệu chứng:** Báo *"Tesseract chưa sẵn sàng"* hoặc thiếu `vie.traineddata` khi bấm **Kiểm tra Tesseract** trong màn hình **Cài đặt**.
- **Cách xử lý:**
  1. Nếu dùng bản **Portable EXE**, kiểm tra thư mục `resources\tesseract\` ngay cạnh `PDFDocumentManager.exe` có chứa `tesseract.exe` và thư mục `resources\tesseract\tessdata\vie.traineddata`, `eng.traineddata`.
  2. Nếu cài Tesseract riêng trên Windows (mặc định `C:\Program Files\Tesseract-OCR\tesseract.exe`), đảm bảo đã cài gói ngôn ngữ **Vietnamese (`vie`)**.
  3. Tại màn hình **Cài đặt**, xóa trắng ô *Đường dẫn tesseract.exe* và *Thư mục tessdata* để phần mềm tự dò bản đi kèm, hoặc chỉ định chính xác đường dẫn rồi bấm **Lưu cài đặt**.

---

## 3. Google Drive hiển thị trạng thái `ONLINE_ONLY`, `SYNCING` hoặc `LOCKED`
- **`ONLINE_ONLY`:** File PDF chưa được tải về ổ cứng (chỉ là file ảo của Google Drive for Desktop). Phần mềm cố ý bỏ qua để không tự tải hàng loạt.
  - *Cách xử lý:* Mở Windows Explorer vào thư mục chứa file, nhấp chuột phải chọn **Offline access → Available offline** cho những thư mục/file cần xử lý, sau đó bấm **Quét thư mục** lại.
- **`SYNCING`:** File đang được Google Drive đồng bộ dở dang. Chờ đồng bộ xong rồi bấm **Thử lại hồ sơ lỗi / cần kiểm tra**.
- **`LOCKED`:** File đang được mở khóa ghi bởi phần mềm khác (Word/Acrobat đang giữ lock). Đóng chương trình đang giữ file rồi quét lại.

---

## 4. Văn bản bị gán nhãn `ENCRYPTED` hoặc `CORRUPTED`
- **`ENCRYPTED`:** File PDF được đặt mật khẩu mở khóa. Phần mềm không bẻ khóa mật khẩu; cần mở khóa hợp lệ bản PDF nguồn hoặc nhập thủ công metadata ở màn hình **Cần rà soát**.
- **`CORRUPTED`:** File PDF bị lỗi cấu trúc (tải thiếu byte, lỗi ổ đĩa). Hãy kiểm tra file gốc bằng trình đọc PDF trên Windows và thay thế bản nguyên vẹn vào thư mục nguồn rồi **Quét lại**.

---

## 5. OCR chạy chậm hoặc chữ nhận dạng kém (nghiêng, mờ, có dấu đỏ)
- **Tăng tốc độ OCR nhiều văn bản:**
  - Luôn ưu tiên dùng **Trích xuất văn bản chính** (tự động bật dừng sớm tại trang hết văn bản chính, bỏ qua hàng chục trang phụ lục phía sau).
  - Trong **Cài đặt**, có thể tăng **Số luồng OCR** (khuyên dùng `2–4` tùy số nhân CPU) và giữ DPI mặc định `300`.
- **Cải thiện độ chính xác OCR cho scan có dấu đỏ hoặc mờ:**
  - Đảm bảo đã tích **Bật lọc dấu đỏ trước OCR (OpenCV HSV)** trong **Cài đặt**.
  - Với scan rất mờ/chữ nhỏ, tăng `retry_dpi` lên `400` trong `config.json` hoặc chỉnh sửa các trường bị sai rồi bấm **Khóa trường (`🔒`)** để lưu cố định.

---

## 6. Lỗi khi Xuất Excel (`.xlsx`)
- **Thông báo file đang bị khóa / không ghi được:** Tệp Excel đích đang được mở sẵn trong Microsoft Excel. Hãy đóng cửa sổ Excel đang mở tệp đó hoặc đặt tên tệp mới.
- **Thông báo đường dẫn > 250 ký tự:** Giới hạn Windows MAX_PATH. Hãy lưu tệp `.xlsx` vào thư mục ngắn hơn (ví dụ `D:\BaoCao\danh_muc.xlsx`).
- **Nhấp link PDF trong Excel hiện cảnh báo bảo mật của Excel:** Đây là hộp thoại xác nhận hyperlink chuẩn của Microsoft Office; bấm **Yes** để mở file PDF nguồn.

---

## 7. Khôi phục khi cơ sở dữ liệu gặp sự cố hoặc muốn quay lại trạng thái cũ
1. Đóng toàn bộ tác vụ quét/OCR.
2. Vào **Cài đặt → Sao lưu & Khôi phục dữ liệu → Khôi phục dữ liệu (Restore)...** và chọn bản `.zip` hợp lệ gần nhất.
3. Nếu vừa khôi phục nhầm, bản dữ liệu ngay trước lúc khôi phục đã được phần mềm tự động lưu sẵn thành tệp `pre_restore_*.zip` trong thư mục `backups\` để bạn có thể khôi phục ngược lại bất cứ lúc nào.
