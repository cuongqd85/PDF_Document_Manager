# BÁO CÁO TỐI ƯU HÓA TỐC ĐỘ QUÉT & ĐỐI CHIẾU BEFORE vs AFTER (59 FILE GOOGLE DRIVE)

- **Phiên bản:** PDF Document Manager v1.2.0+ (P2 Speed Optimization)
- **Tác giả / Bản quyền:** Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved.
- **Bộ test thực tế:** 59 file PDF công vụ/dự án (`https://drive.google.com/drive/folders/1f4MqASVDrKh-FtEVfHQmf7OzRScN3Z8A`), chạy trong thư mục tạm & SQLite WAL tạm độc lập (dọn sạch sau khi đo, `0` thay đổi file gốc).

---

## 1. Các tối ưu kỹ thuật đã triển khai

1. **Tích hợp Windows Native OCR (`WinRtOcrEngine` & `AutoOcrEngine`):**
   - Tạo mới `src/pdf_doc_manager/infrastructure/ocr/winrt_engine.py` gọi trực tiếp `Windows.Media.Ocr.OcrEngine` trong bộ nhớ qua `SoftwareBitmap` (hỗ trợ `vi` / `en`, giữ nguyên tọa độ `BoundingBox`).
   - Kiến trúc `AutoOcrEngine` (`ocr.engine = "auto"`, mặc định): ưu tiên **Windows OCR**; kiểm tra nghiêm ngặt gói ngôn ngữ `vi` trước khi nhận diện tiếng Việt — nếu Windows chưa cài gói tiếng Việt hoặc gặp lỗi runtime sẽ **tự động fallback mượt mà về Tesseract 5** (không bao giờ chạy `en-US` làm mất dấu tiếng Việt).
   - Bổ sung tùy chọn `Engine OCR:` trên giao diện **Cài đặt** (`settings_view.py`) và `SettingsService`: `Tự động: Ưu tiên Windows OCR`, `Windows OCR`, `Tesseract 5`.
   - *Thực trạng trên máy đo kiểm:* `en-US` và `zh-Hans-CN` đã cài sẵn trên Windows (`WinRtOcrEngine` chạy thành công in-memory), chưa có gói `vi` nên chế độ `auto` tự động chuyển mượt về Tesseract 5. Khi người dùng cài thêm gói ngôn ngữ Tiếng Việt trong *Windows Settings -> Language & region*, hệ thống tự động tăng tốc OCR thuần Windows không cần sửa cấu hình.

2. **Tối ưu Smart 3-Tier Routing & PDF ký số sạch:**
   - Cập nhật `_is_clean_tier1_text_document()` (`extraction_service.py`) và `should_run_header_ocr()` (`header_ocr_analyzer.py`): giữ các file PDF ký số sạch (text layer `GOOD`, đã bắt được `doc_number` hợp lệ và `issuer_name` đạt ngưỡng tin cậy) ở **Tier 1 Fast Path (~0.1s/file)**, chỉ đẩy sang Header OCR / AI khi thiếu số hoặc là mẫu khoảng trống viết tay (`Số:   /...`).
   - Bổ sung `_PDFIUM_LOCK` (`pypdfium2_engine.py`) bảo vệ toàn bộ lời gọi C PDFium khi chạy đa luồng.

3. **Xoay vòng Round-Robin & Chạy song song nhiều API Key + Offline Multi-Worker:**
   - Nâng cấp `ApiKeyRotator` (`gemini_vision_client.py`): xoay vòng đều **Round-Robin** ngay từ request đầu tiên; theo dõi giới hạn tốc độ độc lập theo **từng key** (`wait_for_key_slot`, `multi_key_delay_seconds = 0.8s` mỗi key khi có `>= 2` key, `2.0s` khi dùng 1 key).
   - Khi cấu hình `>= 2` Gemini API Key, `ExtractionService.extract_folder()` và `BackgroundJobWorker` (`job_manager.py`) tự động chạy song song `min(len(api_keys), 3)` worker AI; chế độ Offline mặc định chạy `workers = min(ocr.max_workers, 3)`.

4. **Hợp lực AI + Red-Stamp Recovery & Dò trang chữ ký trước Phụ lục:**
   - `select_footer_page_number()` (`gemini_vision_client.py`) rà nhanh trang `2..5` tìm từ khóa kết thúc văn bản chính (`Nơi nhận:`, `KT. GIÁM ĐỐC`, `TM. ỦY BAN`, `CHỦ TỊCH`, `PHÓ GIÁM ĐỐC`), đồng thời bổ sung dò dấu đỏ 72-DPI trên PDF scan nhiều trang và nối vào `MainDocumentOcrOrchestrator`.
   - Khi Gemini Vision trả `signer_name = None` do dấu đỏ đè đậm, luồng AI Tier 2 & Tier 3 tự động gọi bổ sung `Red-Stamp Recovery` (tách kênh Đỏ) để khôi phục tên người ký.

---

## 2. Kết quả kiểm thử tự động & An toàn bảo mật

- **Unit & Integration Tests (`pytest -q`):** **`186 passed in 67.48s`** (`0 failed`, `0 skipped`), gồm 6 test mới trong `tests/unit/test_p2_speed_winrt_and_parallel_ai.py`.
- **Kiểm tra bảo mật:** `Default ai.enabled = False`, `api_keys = []`; quét toàn bộ mã nguồn, cấu hình, script, docs và báo cáo ghi nhận **`0` API key rò rỉ**.

---

## 3. Bảng đối chiếu tốc độ & độ chính xác Before vs After (59 file Google Drive)

| Chế độ & Chỉ số | Mốc Trước (P1-C) | Mốc Mới (P2) | Chênh lệch / Cải thiện |
|---|---:|---:|---|
| **Offline — Tổng thời gian (Scan + OCR + Extract)** | `687.98s` | **`432.63s`** | **`-255.35s` (-37.1%, nhanh hơn 1.59x)** |
| **Offline — Tốc độ trung bình** | `11.66 s/file` | **`7.33 s/file`** | `-4.33 s/file` (`workers=2`, tự động fallback Tesseract) |
| **Offline — Điền đủ Số VB / Ngày / Cơ quan** | `86.0% / 86.0% / 98.2%` | `86.0% / 86.0% / 98.2%` | Giữ nguyên 100% độ chính xác P1-C |
| **Offline — Điền đủ Người ký / Chức vụ (`n=57`)** | `77.2% / 75.4%` (`44 / 43`) | **`78.9% / 77.2%`** (`45 / 44`) | **`+1.7%` Người ký, `+1.8%` Chức vụ** |
| **AI Hybrid — Tổng thời gian (Scan + Extract, 1 key)** | `338.21s` | **`219.19s`** | **`-119.02s` (-35.2%, nhanh hơn 1.54x)** |
| **AI Hybrid — Tốc độ trung bình (1 key, delay 2.0s)** | `5.73 s/file` | **`3.72 s/file`** | Nếu nhập `>= 3` API Key tốc độ tăng thêm ~2–3x (`0.8s`/key) |
| **AI Hybrid — Số VB / Ngày / Trích yếu (`n=57`)** | `91.2% / 96.5% / 98.2%` | `91.2% / 96.5% / 98.2%` | Giữ nguyên độ chính xác đỉnh |
| **AI Hybrid — Kính gửi (`recipients_to`)** | `71.9%` (`41/57`) | **`73.7%`** (`42/57`) | **`+1.8%`** (`+1` file) |
| **AI Hybrid — Người ký / Chức vụ (AI + Red-Stamp)** | `77.2% / 71.9%` (`44 / 41`) | **`84.2% / 77.2%`** (`48 / 44`) | **`+7.0%` Người ký (`+4` file: `12/BQLDAĐS-DA5`, `665`, `757`...)** |

### File xuất & Báo cáo chi tiết đã tạo
- Offline P2: `reports/audit_drive_offline_p2.xlsx` | `reports/audit_drive_offline_p2_report.md` | `reports/audit_drive_offline_p2_metrics.json`
- AI Hybrid P2: `reports/audit_drive_ai_hybrid_p2.xlsx` | `reports/audit_drive_ai_hybrid_p2_report.md` | `reports/audit_drive_ai_hybrid_p2_metrics.json`
