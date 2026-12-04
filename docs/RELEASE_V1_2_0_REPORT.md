# BÁO CÁO PHÁT HÀNH CHÍNH THỨC PDF DOCUMENT MANAGER v1.2.0 PORTABLE

- **Ứng dụng:** PDF Document Manager v1.2.0
- **Tác giả / Bản quyền:** Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved.
- **Ngày hoàn tất phát hành:** 2026-11-29

## 1. Các tính năng & tinh chỉnh hoàn thiện trong v1.2.0

### Hỗ trợ OCR & Trích xuất Metadata Tiếng Anh / Song ngữ Anh - Việt (FIDIC, Thư quốc tế, MoM)
- **WinRT Native OCR (`WinRtOcrEngine` & `AutoOcrEngine`):** Dùng trực tiếp gói `en-US` có sẵn trên Windows 10/11 trong bộ nhớ cho tài liệu tiếng Anh (`prefer_english=True`), đồng thời giữ `vie+eng` qua Tesseract 5 cho văn bản tiếng Việt / song ngữ (fallback mượt mà khi thiếu gói `vi` trên Windows).
- **Regex Metadata Tiếng Anh / Song ngữ (`doc_number_parser`, `date_parser`, `summary_parser`, `recipients_parser`, `signer_parser`, `doc_type_classifier`, `non_admin_filter`):**
  - `doc_number`: `Our Ref:`, `Ref.:`, `Letter No.:`, `No.:` (không nhầm với `Your Ref:`, không biến đổi chữ `O` thành `0` trong mã chữ cái như `MOM-2026-11-05`).
  - `issue_date`: `15 November 2026`, `November 15, 2026`, `15-Nov-2026`, `Date: 2026-11-15`.
  - `summary`: `Subject:`, `Re:` (giữ nguyên ngôn ngữ gốc).
  - `recipients_to`: `To:`, `Attn:` / `Attention:` (dừng sạch trước `Subject:` / `Dear`, không lấy `Cc:`).
  - `signer_name` / `signer_title`: nhận diện khối sau `Sincerely,` / `Yours faithfully,` với các chức danh quốc tế (`Project Director`, `Team Leader`, `Chief Resident Engineer`, `General Director`, `Deputy General Director`).
  - `doc_type`: nhận diện thêm `Letter`, `Minutes of Meeting`, `Notice`, `Report`, `Contract`.
- **Gemini Vision AI Song ngữ (`gemini_vision_client.py`):** Bổ sung prompt song ngữ Anh - Việt yêu cầu **giữ nguyên ngôn ngữ gốc của tài liệu** (tuyệt đối không tự ý dịch).

### Tối ưu tốc độ P2 + Hợp lực P1-C + Bản quyền & QR ủng hộ
- **Tốc độ & Smart Routing:** `AutoOcrEngine` (`"auto"`, `"winrt"`, `"tesseract"` trên giao diện Cài đặt), `_PDFIUM_LOCK` bảo vệ PDFium đa luồng, `ApiKeyRotator` Round-Robin + pacing độc lập `0.8s`/key khi `>= 2` keys (`min(len(api_keys), 3)` worker AI song song), dò trang chữ ký + dấu đỏ trước Phụ lục và Red-Stamp Recovery fallback sau AI.
- **Đóng gói bản quyền & Ủng hộ tác giả:** Nhúng `assets/donate_qr.png` (VietQR / MoMo `NGUYEN HOANG CUONG`), hiển thị `180x180 px` trong `Cài đặt` & `Giới thiệu / Bản quyền`, đóng gói đủ `LICENSE`, `THIRD_PARTY_LICENSES.txt`, `GIOI_THIEU_VA_UNG_HO.txt`, cùng Windows `VersionInfo` (`CompanyName = Nguyễn Hoàng Cường`, `LegalCopyright = Copyright © 2026 Nguyễn Hoàng Cường. All rights reserved.`).

## 2. Kết quả kiểm thử tự động & Kiểm thử trực tiếp trên `.exe` Portable

### Unit & Integration Tests + Bảo mật
- **Pytest:** `190 passed in 71.30s` (`0 failed`, `0 skipped`), gồm 4 test mới trong `tests/unit/test_english_bilingual_extraction.py`.
- **Bảo mật:** `Default ai.enabled = False`, `api_keys = []`, `offline_only = True`, `ocr.engine = "auto"`, `0` API key bị rò rỉ trong mã nguồn và gói đóng gói.

### Smoke Test trực tiếp từ `dist/PDF_Document_Manager_v1.2.0_Portable` (`PDFDocumentManagerCLI.exe` & `PDFDocumentManager.exe`)
- **Kiểm tra runtime (`--check` & `--check-ocr`):** SQLite WAL + FTS5 OK, Tesseract `5.5.3` (`vie`, `eng`) + WinRT `en-US` sẵn sàng.
- **Trích xuất thực tế 3 PDF mẫu (Việt + Anh FIDIC) với SHA-256 file gốc không đổi 100%:**
  1. `20260106-BDS-12bqldads-da5-Gui UBND tinh ve tinh hinh mat bang.pdf`: `12/BQLDAĐS-DA5` | `2026-01-06` | `Công văn` | `Ban Quản lý dự án Đường sắt` | `Nguyễn Khánh Tùng (PHÓ GIÁM ĐÓC)` | `ocr_pages=2`.
  2. `20260729-UBND BN-8291-ubnd-ktnb-Khan truong hoan thanh GPMB.pdf`: `8291/UBND-KTN` | `2026-07-29` | `Công văn` | `Ủy ban nhân dân tỉnh Bắc Ninh` | `Nguyễn Trung Trực (PHÓ CHÁNH VĂN PHÒNG)` | `ocr_pages=1`.
  3. `FIDIC_Consultant_Letter_2026_042.pdf`: `CS-CL/LET/2026-042` | `2026-11-15` | `Letter` | `SYSTRA INTERNATIONAL CONSULTING JV` | `John M. Smith (Team Leader)` | `to=Project Management Unit of Railways / Attn: Mr. Tran Van Binh - Project Director` | `ocr_pages=0` (Tier 1 Fast Path).
- **Export / FTS5 / GUI:** Export Excel `3` dòng (`7,348 bytes`), FTS5 search `'SYSTRA'` trả về đúng `[3]`, `PDFDocumentManager.exe --gui` khởi chạy ổn định (`alive_after_4s=True`), `portable_data` sạch hoàn toàn (`0` file).

## 3. Gói phát hành & Trạng thái đồng bộ (`bsky7000@gmail.com`)

- **Thư mục Portable chính thức:** `dist/PDF_Document_Manager_v1.2.0_Portable` (và `release/PDF_Document_Manager_v1.2.0_Portable`).
- **Tệp nén phát hành ZIP:** `dist/PDF_Document_Manager_v1.2.0_Portable.zip` & `release/PDF_Document_Manager_v1.2.0_Portable.zip`
  - **Dung lượng:** `175,305,140 bytes` (`167.18 MB`)
  - **SHA-256:** `C2360143928E1FFD941D71765CAAD57BDFACA3A37E0CB5CDCA1A5EC0A4B03B8F`
- **Google Drive (`G:\My Drive\PDF_Document_Manager_Releases\`):** Đã đồng bộ bản ZIP v1.2.0 mới nhất (`175,305,140 bytes`), gói mã nguồn sạch `PDF_Document_Manager_v1.2.0_Source.zip` và thư mục `v1.2.0_Docs\` với SHA-256 xác minh trùng khớp.
- **Git / GitHub (`bsky7000@gmail.com`):** Trên máy Windows hiện chưa cài đặt `git` và `gh` CLI nên chưa thể thực hiện `git commit`/`push` hay tạo GitHub Release `v1.2.0` tự động; gói mã nguồn sạch `.gitignore`-ready đã được chuẩn bị sẵn sàng tại `release/PDF_Document_Manager_v1.2.0_Source.zip`.
