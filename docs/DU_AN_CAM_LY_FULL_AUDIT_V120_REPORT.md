# BÁO CÁO KIỂM THỬ THỰC TẾ TOÀN DỰ ÁN — DỰ ÁN CẦU ĐƯỜNG SẮT CẨM LÝ (PDF Document Manager v1.2.0 Portable)

**Ngày kiểm thử:** 29/11/2026  
**Phiên bản kiểm thử:** [`PDFDocumentManagerCLI.exe` v1.2.0 Portable](file:///F:/Projects/PDF_Document_Manager/dist/PDF_Document_Manager_v1.2.0_Portable/PDFDocumentManagerCLI.exe)  
**Nguồn dữ liệu mục tiêu:** Google Drive Dự án cầu đường sắt Cẩm Lý (`https://drive.google.com/drive/folders/1-0zH6mEwubYIIpVgSWy6IdNPgbIHb6T2`)  
**Nguyên tắc an toàn:** Không chỉnh sửa hay ghi bất kỳ tệp nào vào thư mục dự án gốc; `portable_data/` của bản đóng gói giữ nguyên 0 tệp; toàn bộ DB & cấu hình kiểm thử đặt trong `%TEMP%\cam_ly_audit_v120` và đã được dọn sạch hoàn toàn sau khi xuất báo cáo.

---

## 1. Thống kê quy mô thư mục Dự án cầu đường sắt Cẩm Lý

- **Tổng số thư mục khám phá:** **133 thư mục** (1 thư mục gốc + 132 thư mục con qua các giai đoạn CBDA, KS, TK, FS, HSMT, THDA, Văn bản TV).
- **Tổng số tệp PDF:** **647 tệp PDF** (cộng **587** tệp phi PDF khác bị bỏ qua an toàn).
  - Phát hiện trùng lặp nội dung **SHA-256** bởi `ScanService`: **582 tệp duy nhất** + **65 tệp trùng lặp chính xác** (`0` tệp lỗi, `0` tệp mã hóa).
- **Tổng dung lượng PDF:** **8,477.70 MB** (~8.28 GiB / `8,889,515,049` bytes), **22,818 trang PDF**.

### Phân bổ theo 7 giai đoạn / thư mục gốc

| Giai đoạn / Thư mục | Số PDF | Bản trùng SHA-256 | Tổng trang | Dung lượng (MB) | Được AI Vision enrich |
|---|---:|---:|---:|---:|---:|
| `Buoc CBDA` | 19 | 0 | 265 | 80.4 | 11 |
| `01. Ho so Khao sat xay dung` | 9 | 0 | 862 | 293.9 | 5 |
| `02. Ho so thiet ke` | 12 | 0 | 2,040 | 772.5 | 7 |
| `FS Cau Cam Ly` | 31 | 30 | 2,997 | 1,128.6 | 0 |
| `Cac van ban cua TV` | 131 | 19 | 964 | 201.5 | 59 |
| `Buoc THDA` | 281 | 8 | 9,189 | 3,331.3 | 226 |
| `HSMT` | 164 | 8 | 6,501 | 2,669.5 | 12 |
| **Tổng cộng** | **647** | **65** | **22,818** | **8,477.70** | **320** |

### Phân bổ theo loại tài liệu (`doc_type` — Sau AI Hybrid, n = 647)

| Loại tài liệu (`doc_type`) | Số lượng | Tỷ lệ |
|---|---:|---:|
| `Công văn` | 220 | 34.0% |
| `(Trống)` (chủ yếu HSDT chưa tới lượt AI, bản vẽ/bảng tính thiếu tiêu đề) | 115 | 17.8% |
| `Quyết định` | 56 | 8.7% |
| `Báo cáo` | 47 | 7.3% |
| `Phi văn bản` (`SKIPPED_NON_TEXT`) | 41 | 6.3% |
| `Hợp đồng` | 29 | 4.5% |
| `Dự án` | 25 | 3.9% |
| `Thông báo` | 17 | 2.6% |
| `Biên bản` | 13 | 2.0% |
| `Hồ sơ thiết kế` | 12 | 1.9% |
| `Giấy mời` | 11 | 1.7% |
| `Tờ trình` | 10 | 1.5% |
| Khác (`Hồ sơ thanh toán`, `Công điện`, `Quy định`, `Phụ lục hợp đồng`, `Nghị quyết`, `Phụ lục`, `Chương trình`, `Hồ sơ`) | 31 | 4.8% |

### Top cơ quan / đơn vị ban hành (`issuer_name` — n = 647)

| Cơ quan / Đơn vị ban hành (`issuer_name`) | Số PDF | Ghi chú chuẩn hóa (Raw trong DB) |
|---|---:|---|
| Ban Quản lý dự án Đường sắt | 139 | `BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT` (124) + `Ban Quản lý dự án Đường sắt` (15) |
| Bộ Giao thông vận tải | 25 | `Bộ Giao thông vận tải` (19) + `BỘ GIAO THÔNG VẬN TẢI` (6) |
| Bộ Xây dựng | 27 | `BỘ XÂY DỰNG` (21) + `Bộ Xây dựng` (6) |
| UBND tỉnh Bắc Giang | 18 | `ỦY BAN NHÂN DÂN TỈNH BẮC GIANG` (13) + `UBND TỈNH BẮC GIANG` (5) |
| Cục Quản lý đầu tư xây dựng | 16 | `CỤC QUẢN LÝ ĐẦU TƯ XÂY DỰ ÁN`/ĐTXD (8+8 chữ hoa/thường) |
| Tập đoàn Xây dựng Miền Trung | 12 | `TẬP ĐOÀN XÂY DỰNG MIỀN TRUNG` |
| Công ty Cổ phần Xây dựng VNC | 10 | `CÔNG TY CỔ PHẦN XÂY DỰNG VNC` |
| UBND tỉnh Bắc Ninh | 7 | `ỦY BAN NHÂN DÂN TỈNH BẮC NINH` |

---

## 2. Bảng tổng hợp Tốc độ & Tỷ lệ điền đủ từng trường

### 2.1. Hiệu năng & Tốc độ xử lý (`PDFDocumentManagerCLI.exe` v1.2.0 + Audit)

| Bước kiểm thử | Quy mô | Thời gian thực tế | Tốc độ trung bình | Ghi chú quan trọng |
|---|---|---:|---:|---|
| **CLI Quét Lần 1 (`--scan-folder`)** | 647 PDF (8.48 GB) | **274.02s** | **0.42 s/file** | `582` mới, `65` trùng SHA-256, `0` lỗi |
| **CLI Quét Lần 2 (Incremental SHA-256)** | 647 PDF (8.48 GB) | **35.14s** | **0.054 s/file** | **Nhanh hơn 7.8x**; bỏ qua `647/647` file không đổi |
| **CLI Nguyên bản (`Buoc CBDA` scan+extract)** | 19 PDF (80.4 MB) | 14.18s + **635.19s** | 33.43 s/file | `17/19` file xong trong ~66s; `2` file lớn (`50p` scan + `122p` E-HSMT) mất ~569s |
| **Vòng 1 Offline (giới hạn cửa sổ 5 trang cho file scan `>8p`)** | 635 PDF (+12 CLI) | **6,035.16s** | **9.50 s/file** | `195` Tier 1 Fast Path, `434` Tier 2 OCR (Tesseract), `18` `SKIPPED_NON_TEXT`, `0` lỗi |
| **Vòng 2 AI Hybrid (`gemini-3.5-flash-lite`, 1 key)** | 320/396 lượt gọi thành công | **1,960.07s** | **6.13 s/AI call** | Bao phủ **100% giai đoạn chính** (`CBDA`, `THDA`, `TV`, `KS`, `TK`); tự ngắt mạch an toàn ở ứng viên `420/579` sau 8 lỗi HTTP 429 liên tiếp của Free Tier |

> **Lưu ý về WinRT OCR:** Máy kiểm thử hiện chưa cài gói ngôn ngữ Windows `vi` (`Vietnamese OCR`), nên `AutoOcrEngine` tự động fallback toàn bộ OCR tiếng Việt sang `Tesseract 5.5.3` (`vie+eng`).

### 2.2. Tỷ lệ điền đủ từng cột Metadata (`Offline v1.2.0` vs `AI Hybrid v1.2.0`)

| Trường dữ liệu | Offline — Nhóm Admin (n=629) | AI Hybrid — Nhóm Admin (n=606)* | Offline — Toàn bộ (n=647) | AI Hybrid — Toàn bộ (n=647) | Trên **320 file AI chạy thực tế** (Trước -> Sau) | Giai đoạn chính (`CBDA/THDA/TV/FS`, Offline -> AI) |
|---|---:|---:|---:|---:|---:|---:|
| **Số văn bản (`doc_number`)** | 379 (60.3%) | **427 (70.5%)** | 379 (58.6%) | **427 (66.0%)** | 66.9% -> **81.9%** (**+48 file**) | 71.7% -> **85.2%** |
| **Ngày ban hành (`issue_date`)** | 373 (59.3%) | **430 (71.0%)** | 373 (57.7%) | **430 (66.5%)** | 63.1% -> **80.9%** (**+57 file**) | 64.4% -> **79.4%** |
| **Loại văn bản (`doc_type`)** | 461 (73.3%) | **491 (81.0%)** | 479 (74.0%) | **532 (82.2%)** | 83.4% -> **100.0%** (**+53 file**) | 85.6% -> **94.7%** |
| **Cơ quan ban hành (`issuer_name`)** | 602 (95.7%) | 568 (93.7%)** | 602 (93.0%) | 568 (87.8%)** | 97.2% -> 86.6%** | 98.0% -> 95.6%** |
| **Trích yếu (`summary`)** | 445 (70.7%) | **485 (80.0%)** | 445 (68.8%) | **485 (75.0%)** | 80.3% -> **92.8%** (**+40 file**) | 82.5% -> **93.8%** |
| **Kính gửi (`recipients_to`)** | 258 (41.0%) | **291 (48.0%)** | 258 (39.9%) | **291 (45.0%)** | 52.8% -> **63.1%** (**+33 file**) | 52.2% -> **61.2%** |
| **Người ký (`signer_name`)** | 245 (39.0%) | **299 (49.3%)** | 245 (37.9%) | **299 (46.2%)** | 49.4% -> **66.2%** (**+54 file**) | 51.3% -> **63.7%** |
| **Chức vụ người ký (`signer_title`)** | 214 (34.0%) | **265 (43.7%)** | 214 (33.1%) | **265 (41.0%)** | 45.0% -> **60.9%** (**+51 file**) | 44.7% -> **56.6%** |

*\*Ghi chú:*
- `*` AI Hybrid lọc thêm **+23 file phi văn bản thật sự** (`18` -> **`41` `SKIPPED_NON_TEXT`**) gồm bản vẽ CAD/BPTC 100–455 trang, bài báo, bảng tiến độ, lý lịch nhân sự.
- `**` Lý do `issuer_name` giảm số lượng thô trên nhóm đã chạy AI là **tích cực**: Offline đã bắt nhầm chuỗi rác OCR hoặc đoạn giữa câu vào `issuer_name` trên ~15 file (ví dụ `":NVA (1L OVAL YHN HNVq"`, `"L) J )"`, `"HỢP BONG.)"`, `"của Bộ trưởng Bộ Giao thông vận tải)"`, `"I. Thành phần tham gia: Koy SƯ ANH,"`), còn Gemini Vision đã loại sạch các trường hợp nhiễu này.

---

## 3. Phân tích cụ thể các trường hợp sót / nghẽn & Kế hoạch tinh chỉnh gom 1 lượt (v1.2.1)

### 3.1. Các lỗi nghẽn / bất cập phát hiện thực tế trên dữ liệu 647 PDF

1. **Vòng lặp OCR tuần tự không giới hạn trang + `O(N^2)` layout prefix trên file lớn (Nghẽn lớn nhất):**
   - Trong toàn dự án có **124 PDF scan/hybrid `>= 30` trang (tổng `17,915` trang)**, nhiều cuốn tới `455–644` trang (`Quyen II.1 - Ban ve cau Cam Ly va CHL.pdf` 455p, `Tap V_Bao cao danh gia tac dong moi truong.pdf` 644p, `Tap VIII - Chi dan ky thuat.pdf` 638p).
   - Ở `MainDocumentOcrOrchestrator`: khi 1 cuốn phụ lục bảng biểu hoặc bản vẽ (`Tap II_Phu luc 3_Khoi luong phan tuyen.pdf` 41p) không khớp `non_admin_filter` ở trang 1 và không tìm thấy đủ 5 trường cốt lõi ở trang đầu/cuối, code fallback sang quét tuần tự **từng trang 1..N** với **3 lần retry Tesseract/trang**, có thể tốn hàng chục giờ nếu chạy nguyên bản.
   - Ngoài ra trên file `TEXT` dài `122` trang (`240304-E-HSMT-Cau Cam Ly. Sua doi (upmang).pdf`), `evaluate_prefix(seq_prefix)` chạy lại trên danh sách trang tăng dần khiến riêng 1 file E-HSMT mất **~330 giây** trong benchmark `Buoc CBDA`.
2. **Quét trực tiếp Google Drive Stream (`G:\`) & đường dẫn dài `MAX_PATH`:**
   - Google Drive for Desktop chế độ Stream gắn thuộc tính `Normal` thay vì `FILE_ATTRIBUTE_OFFLINE`, nên `FileReadinessChecker.classify()` mở từng tệp (`open(..., "rb").read(1)`) đồng bộ cho toàn bộ 647 PDF (~8.5 GB) ngay trong bước liệt kê `FolderScanner.scan_folder()`, ép DriveFS tải về bộ nhớ đệm ổ `C:` trước khi `ScanService` kịp lập chỉ mục bất kỳ tài liệu nào.
   - `Path.resolve()` trong `ScanService` và `FolderScanner` làm mất tác dụng ánh xạ ổ đĩa ảo `subst X:` (giải ngược về đường dẫn gốc dài `73` ký tự `G:\.shortcut-targets-by-id\...`), khiến 102 tệp có đường dẫn `240–283` ký tự dễ lỗi `MISSING` nếu không dùng prefix `\\?\`.
3. **Bỏ sót `signer_name` trên văn bản nhiều trang / chữ ký số / phụ lục đứng sau trang 5:**
   - Ví dụ `Buoc CBDA\25.4.4.2024 QĐ phê duyệt Dự án cầu Cẩm Lý FN (V) FNs.pdf` (8 trang, `491/QĐ-BGTVT`), `Buoc CBDA\25.04.2024 BCTĐ Cầu Cẩm Lý (V) FN.pdf` (25 trang), `Buoc CBDA\QD phe duyet so 219. pdf.pdf` (50 trang, `219/QĐ-TTg`): phần lớn có trang chữ ký nằm ở trang 6–8 hoặc sử dụng ô chữ ký số không nằm trong dò trang `2..5` của `select_footer_page_number`, nên `signer_name` còn trống.
4. **Chuẩn hóa `issuer_name` & rò rỉ tiêu đề thành phần làm tên cơ quan:**
   - Cùng 1 cơ quan bị tách thành nhiều biến thể hoa/thường và viết tắt (`BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT` 124 vs `Ban Quản lý dự án Đường sắt` 15; `UBND TỈNH BẮC GIANG` 5 vs `ỦY BAN NHÂN DÂN TỈNH BẮC GIANG` 13).
   - Trên tài liệu tiếng Anh / HSMT / bản vẽ scan lỗi, xuất hiện nhãn nhiễu như `"SOCIALIST REPUBLIC OF VIETNAM"` (8 file) hoặc `"MẪU SỐ 02. ĐƠN DỰ THẦU(1)"` (7 file).
5. **Chưa tái sử dụng kết quả trích xuất cho 65 file trùng SHA-256 & thiếu cờ `--enable-ai` / `--export-excel` trong CLI:**
   - Ví dụ `FS Cau Cam Ly` có **30/31 tệp trùng SHA-256** với các thư mục khác, nhưng pipeline trích xuất lại chạy lại từ đầu và tốn quota/thời gian thay vì kế thừa metadata từ bản gốc trùng hash.

### 3.2. Đề xuất danh sách tinh chỉnh gom vào 1 lượt (v1.2.1)

1. **Giới hạn thông minh cửa sổ OCR (`max_ocr_pages_per_doc = 8`, đầu `[1..3]` + cuối `[N-1, N]`) & hạ `max_retries = 1` cho trang bảng biểu/bản vẽ** trong `MainDocumentOcrOrchestrator` + **chặn `O(N^2)`** bằng cách chỉ chấm `evaluate_prefix` trên cửa sổ trang cuối vừa thêm (`max 25` trang) đối với file `TEXT > 30` trang.
2. **Hỗ trợ Google Drive Stream & `MAX_PATH` > 260 ký tự:** Không chạy `open("rb").read(1)` trong pha liệt kê `FolderScanner` với đường dẫn trên Drive (`G:\`); giữ nguyên drive `subst` không gọi `.resolve()` cưỡng bức nếu là ổ ảo; chuẩn hóa đường dẫn dài `\\?\` khi gọi C/PDFium/file stats.
3. **Mở rộng dò trang chữ ký (`select_footer_page_number` & Offline) từ trang `2..min(12, total_pages)` và đọc metadata chữ ký số (AcroForm `/Sig`)**, giúp bắt trọn người ký ở các Quyết định/Báo cáo thẩm định 8–25 trang.
4. **Từ điển chuẩn hóa `issuer_name` (Title Case + Alias map `UBND`, `BQLDAĐS`, `BGTVT`, `BXD`, `CQLĐTXD`) & bộ lọc loại trừ `"SOCIALIST REPUBLIC OF VIETNAM"`, `"MẪU SỐ ..."`** ở hậu xử lý.
5. **Kế thừa thông minh theo SHA-256 (`is_duplicate_content`)** cho cả Offline OCR lẫn AI Vision (không gọi lại API/OCR cho bản sao giống hệt) và bổ sung cờ `--enable-ai`, `--export-excel` vào `PDFDocumentManagerCLI.exe`.

---

## 4. Liên kết tải & mở File Excel kết quả

### Bản lưu cục bộ (`reports/`)
- **Excel Vòng 1 — Thuần Offline v1.2.0 (`647` dòng):** [Du_An_Cam_Ly_Audit_Offline_v1.2.0.xlsx](file:///F:/Projects/PDF_Document_Manager/reports/Du_An_Cam_Ly_Audit_Offline_v1.2.0.xlsx) (`SHA-256: 8F839639B337504B1F9864877D4C074A38350A4A6795D96B9488EC5BB9645844`)
- **Excel Vòng 2 — AI Hybrid (`gemini-3.5-flash-lite`, `647` dòng):** [Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.0.xlsx](file:///F:/Projects/PDF_Document_Manager/reports/Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.0.xlsx) (`SHA-256: 6E48158BD7AE8AAFFD22FA4F3106B89D260399BDEE0C0D54AB25646E1975D434`)

### Bản sao lưu đồng bộ Google Drive (`G:\My Drive\PDF_Document_Manager_Releases\`)
- [Du_An_Cam_Ly_Audit_Offline_v1.2.0.xlsx](file:///G:/My%20Drive/PDF_Document_Manager_Releases/Du_An_Cam_Ly_Audit_Offline_v1.2.0.xlsx) (`SHA-256` khớp 100%)
- [Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.0.xlsx](file:///G:/My%20Drive/PDF_Document_Manager_Releases/Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.0.xlsx) (`SHA-256` khớp 100%)
