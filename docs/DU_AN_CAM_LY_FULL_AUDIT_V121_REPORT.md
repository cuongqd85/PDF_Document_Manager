# BÁO CÁO KIỂM THỬ THỰC TẾ TOÀN DỰ ÁN — DỰ ÁN CẦU ĐƯỜNG SẮT CẨM LÝ (`v1.2.1` vs `v1.2.0`)

**Ngày kiểm thử:** 29/11/2026  
**Phiên bản kiểm thử trực tiếp:** [`PDFDocumentManagerCLI.exe` v1.2.1 Portable](file:///F:/Projects/PDF_Document_Manager/dist/PDF_Document_Manager_v1.2.1_Portable/PDFDocumentManagerCLI.exe)  
**Nguồn dữ liệu mục tiêu:** Google Drive Dự án cầu đường sắt Cẩm Lý (`https://drive.google.com/drive/folders/1-0zH6mEwubYIIpVgSWy6IdNPgbIHb6T2`)  
**Cấu hình thực thi & An toàn:** Chạy hoàn toàn từ kịch bản hợp nhất `run_cam_ly_audit_v121.py` bằng 1 lệnh duy nhất; thư mục tạm `%TEMP%\cam_ly_audit_v121`, bản sao tạm `F:\_tmp_cam_ly_v121`, ổ ảo `subst` và `run_cam_ly_audit_v121.py` đều đã tự động xóa sạch (`Cleanup complete | MIRROR_REMOVED=True | WORK_REMOVED=True | SELF_DELETED=True`); `portable_data/` giữ nguyên `0` tệp và `0` key rò rỉ (`AIzaSy...` trong `HUONG_DAN_THEM_API_NHANH.txt` chỉ là chuỗi ví dụ hướng dẫn).

---

## 1. Bảng so sánh Hiệu năng & Tốc độ (`v1.2.0` vs `v1.2.1`)

| Hạng mục kiểm thử | `v1.2.0 Portable` | `v1.2.1 Portable` (Thực tế nguyên bản CLI) | Đánh giá cải thiện |
|---|---:|---:|---|
| **Khám phá trực tiếp Drive Stream `G:\`** | Ép tải file (`open('rb').read(1)`) | **`1.24s`** (`644` PDF thấy trực tiếp, **`+0.00 MB` lên ổ `C:`**, `102` đường dẫn `240–292` ký tự, **`0` `MISSING`**) | Khắc phục triệt để treo/tải ngầm DriveFS trên `G:\` |
| **Bảo toàn ổ ảo `subst X:\`** | `Path.resolve()` phá `subst` | `normalize_scan_root("X:\\") -> "X:\\"` (`True`) | Giữ nguyên ký tự ổ `subst` tránh vượt `MAX_PATH` |
| **Benchmark `Buoc CBDA` (19 PDF, 265 trang)** | Scan `14.18s` + Extract **`635.19s`** = `649.37s` | Scan `15.04s` + Extract **`79.67s`** = **`94.71s`** | **Nhanh hơn ~8.0x** pha Extract (`6.86x` tổng) |
| **File `122` trang E-HSMT (`Buoc CBDA`)** | **~330s** (`O(N^2)` prefix layout) | **`2.60s`** (Work CBDA) / `6.39s` (Work Offline) | **Nhanh hơn 51x–127x**, loại bỏ nghẽn `O(N^2)` |
| **Quét Lần 1 (`--scan-folder`, 647 PDF, 8.48 GB)** | `274.02s` (`582` mới, `65` trùng, `0` lỗi) | **`268.66s`** (`582` mới, `65` trùng, `0` lỗi) | Tương đương / ổn định 100% |
| **Quét Lần 2 (Incremental SHA-256, 647 PDF)** | `35.14s` (`7.8x`, `647/647` bỏ qua) | **`50.24s`** (`5.35x`, `647/647` bỏ qua) | Bỏ qua `647/647` file không đổi |
| **Vòng 1 Thuần Offline (647 PDF, 22,818 trang)** | `6,035.16s` *(cần harness cắt trần vì CLI nguyên bản treo hàng giờ trên 124 cuốn `>=30p`)* | **`8,540.00s`** wall-clock *(gồm xuất Excel; `sum_processing_s = 5,353.07s` / `8.27 s/file`, **chạy 100% bằng `PDFDocumentManagerCLI.exe` nguyên bản**, `0` lỗi)* | **Chặn trần `max_ocr_pages_per_doc = 8` hoạt động thực tế** (`450p` bản vẽ `SKIPPED_NON_TEXT` xong trong **`3 ms`**, `644p` ĐTM xong trong **`20.32s`**) |
| **Kế thừa trùng lặp SHA-256 (`is_duplicate_content`)** | Chạy lại OCR/extract trên `65` bản trùng | **`65/65` Offline (`0 ms`)** + **`35` bản trùng AI** kế thừa tức thì (`0` API call thêm) | Loại bỏ 100% OCR/AI trùng lặp |
| **Vòng 2 AI Hybrid (`gemini-3.5-flash-lite`)** | `320/396` lượt trong `1,960.07s` (`6.13 s/call`) | **`54/81` lượt chính + `35` kế thừa SHA-256 = `89` file** trong `180.29s` (**`2.23 s/call`**), cộng CLI `--enable-ai` trên CBDA (`18.32s`) | Circuit-breaker 8 lỗi 429 hoạt động an toàn khi chạm trần quota ngày Free Tier |

> **Ghi chú kỹ thuật:**
> 1. Máy kiểm thử chưa cài gói ngôn ngữ Windows `vi` (`Vietnamese OCR`), nên `AutoOcrEngine` dùng `Tesseract 5.5.3` cho OCR tiếng Việt.
> 2. Trong Pha 1b, đã phát hiện một điểm có thể hoàn thiện tiếp ở `v1.2.2`: `is_network_or_cloud_stream_path(Path("X:\\"))` trả `False` (`subst_detected_as_cloud_stream = False`) vì hàm chưa kiểm tra `QueryDosDeviceW` để giải mã đích `subst` về `G:\` (tuy `DriveFS G:\` trực tiếp đã nhận `True` và quét trong `1.24s` với `0 MB` cache lên `C:`).

---

## 2. Bảng so sánh Độ phủ Metadata (`Offline v1.2.0` vs `Offline v1.2.1` & `AI Hybrid v1.2.1`)

### 2.1. Thuần Offline (`PDFDocumentManagerCLI.exe` — Nhóm văn bản hành chính `n = 629` & Toàn bộ `n = 647`)

| Trường dữ liệu | Offline `v1.2.0` (Admin `n=629`) | Offline `v1.2.1` (Admin `n=629`) | Offline `v1.2.0` (All `n=647`) | Offline `v1.2.1` (All `n=647`) | Offline `v1.2.1` Giai đoạn chính (`n=462`) | Biến thiên Offline (`v1.2.0 -> v1.2.1`) |
|---|---:|---:|---:|---:|---:|---|
| **Số văn bản (`doc_number`)** | 379 (60.3%) | **379 (60.3%)** | 379 (58.6%) | **379 (58.6%)** | 324 (70.1%) | Giữ nguyên chuẩn (`= 0`) |
| **Ngày ban hành (`issue_date`)** | 373 (59.3%) | **373 (59.3%)** | 373 (57.7%) | **373 (57.7%)** | 291 (63.0%) | Giữ nguyên chuẩn (`= 0`) |
| **Loại văn bản (`doc_type`)** | 461 (73.3%) | **461 (73.3%)** | 479 (74.0%) | **479 (74.0%)** | 397 (85.9%) | Giữ nguyên chuẩn (`= 0`) |
| **Cơ quan ban hành (`issuer_name`)** | 602 (95.7%) | **601 (95.5%)** | 602 (93.0%) | **601 (92.9%)** | 442 (95.7%) | `-1` chuỗi nhiễu nhờ bộ lọc sạch |
| **Trích yếu (`summary`)** | 445 (70.7%) | **445 (70.7%)** | 445 (68.8%) | **445 (68.8%)** | 373 (80.7%) | Giữ nguyên chuẩn (`= 0`) |
| **Kính gửi (`recipients_to`)** | 258 (41.0%) | **258 (41.0%)** | 258 (39.9%) | **258 (39.9%)** | 236 (51.1%) | Giữ nguyên chuẩn (`= 0`) |
| **Người ký (`signer_name`)** | 245 (39.0%) | **277 (44.0%)** | 245 (37.9%) | **277 (42.8%)** | 257 (55.6%) | **`+32 file (+5.0%)` thuần Offline** |
| **Chức vụ người ký (`signer_title`)** | 214 (34.0%) | **219 (34.8%)** | 214 (33.1%) | **219 (33.8%)** | 200 (43.3%) | **`+5 file (+0.8%)` thuần Offline** |

**Điểm nổi bật về độ chính xác Offline `v1.2.1`:**
- **Khôi phục chữ ký số `/Sig` (`pdf_digital_signature_sig`):** Đã cứu trực tiếp **`29` tài liệu** ngay ở chế độ Thuần Offline (lên **`33`** sau vòng AI), điển hình như `Buoc CBDA\25.04.2024 BCTĐ Cầu Cẩm Lý (V) FN.pdf` (`43/CQLXD-DAĐT1`, `Vũ Tuấn Anh`), `Buoc CBDA\25.4.4.2024 QĐ phê duyệt Dự án cầu Cẩm Lý FN (V) FNs.pdf` (`491/QD-BGTVT`, `Vũ Tuấn Anh`) cùng các bản trùng lặp SHA-256 trong `Buoc THDA`.
- **Chuẩn hóa chữ hoa & hợp nhất bí danh `issuer_name`:** Toàn bộ biến thể trước đây của `v1.2.0` đã gom gọn thành chuỗi chuẩn viết hoa đồng nhất:
  - `ỦY BAN NHÂN DÂN TỈNH BẮC GIANG`: **`29`** (gộp sạch `UBND TỈNH BẮC GIANG` + `ỦY BAN NHÂN DÂN TỈNH BẮC GIANG` cả hoa lẫn thường).
  - `BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT`: **`111`** (Offline) / **`112`** (AI Hybrid) — không còn bị tách 2 dòng hoa/thường như `v1.2.0`.
  - `BỘ XÂY DỰNG`: **`26`**, `BỘ GIAO THÔNG VẬN TẢI`: **`25`**, `CỤC QUẢN LÝ ĐẦU TƯ XÂY DỰNG`: **`16`**, `ỦY BAN NHÂN DÂN TỈNH BẮC NINH`: **`15`** (Offline) / **`13`** (AI Hybrid).
  - Chuỗi rác `"SOCIALIST REPUBLIC OF VIETNAM"` (8 file ở `v1.2.0`) và `"MẪU SỐ 02..."` (7 file ở `v1.2.0`) đã được loại bỏ (`issuer_noise_count = 1` còn sót duy nhất 1 trường hợp khớp chuỗi khác).

### 2.2. Vòng 2 AI Hybrid `v1.2.1` (`gemini-3.5-flash-lite` — `54` file chính + `35` kế thừa SHA-256 = `89` file cải thiện trước chạm RPD 429)

Do key thử nghiệm Free Tier đã tiêu thụ phần lớn quota RPD trong đợt kiểm thử `v1.2.0` cùng ngày, vòng AI Hybrid `v1.2.1` gọi thành công **`54`** file chính và nhân bản qua **`35`** bản sao trùng SHA-256 (tổng **`89` file**, dừng an toàn tại ứng viên `81/524` nhờ ngắt mạch 8 lỗi 429 liên tiếp).

| Trường dữ liệu | Trên **89 file được AI enrich (`v1.2.1`)** (Trước -> Sau) | AI Hybrid `v1.2.1` Admin (`n=629`) | AI Hybrid `v1.2.1` All (`n=647`) | AI Hybrid `v1.2.1` Giai đoạn chính (`n=462`) |
|---|---:|---:|---:|---:|
| **Số văn bản (`doc_number`)** | 78 (87.6%) -> **82 (92.1%)** (**+4**) | 383 (60.9%) | 383 (59.2%) | 328 (71.0%) |
| **Ngày ban hành (`issue_date`)** | 70 (78.7%) -> **76 (85.4%)** (**+6**) | 379 (60.3%) | 379 (58.6%) | 297 (64.3%) |
| **Loại văn bản (`doc_type`)** | 86 (96.6%) -> **89 (100.0%)** (**+3**) | 464 (73.8%) | 482 (74.5%) | 400 (86.6%) |
| **Cơ quan ban hành (`issuer_name`)** | 84 (94.4%) -> 83 (93.3%) (-1 nhiễu) | 600 (95.4%) | 600 (92.7%) | 441 (95.5%) |
| **Trích yếu (`summary`)** | 75 (84.3%) -> **81 (91.0%)** (**+6**) | 451 (71.7%) | 451 (69.7%) | 379 (82.0%) |
| **Kính gửi (`recipients_to`)** | 55 (61.8%) -> **65 (73.0%)** (**+10**) | 268 (42.6%) | 268 (41.4%) | 246 (53.2%) |
| **Người ký (`signer_name`)** | 71 (79.8%) -> **79 (88.8%)** (**+8**) | 285 (45.3%) | 285 (44.0%) | 265 (57.4%) |
| **Chức vụ người ký (`signer_title`)** | 49 (55.1%) -> **52 (58.4%)** (**+3**) | 222 (35.3%) | 222 (34.3%) | 203 (43.9%) |

*Ví dụ tiêu biểu sau AI:* `QD phe duyet so 219. pdf.pdf` (50 trang scan) được AI nhận diện thêm `signer_title = "THỦ TƯỚNG CHÍNH PHỦ"`; `240304-E-HSMT-Cau Cam Ly. Sua doi (upmang).pdf` (122 trang) được phân loại chuẩn `doc_type = "Hồ sơ mời thầu"`.

---

## 3. Liên kết tải File Excel & Kiểm chứng tính toàn vẹn

- **Excel Vòng 1 — Thuần Offline `v1.2.1` (`647` dòng, `18` cột):**
  - Cục bộ: [Du_An_Cam_Ly_Audit_Offline_v1.2.1.xlsx](file:///F:/Projects/PDF_Document_Manager/reports/Du_An_Cam_Ly_Audit_Offline_v1.2.1.xlsx) (`0.131 MB`, `SHA-256: BDB5E74DD09F22FA471D12E73D854E5177E94CC7FB3693A793B03BD0E33F0D36`)
  - Google Drive (`SHA-256` khớp 100%): [Du_An_Cam_Ly_Audit_Offline_v1.2.1.xlsx](file:///G:/My%20Drive/PDF_Document_Manager_Releases/Du_An_Cam_Ly_Audit_Offline_v1.2.1.xlsx)
- **Excel Vòng 2 — AI Hybrid `v1.2.1` (`647` dòng, `18` cột):**
  - Cục bộ: [Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.1.xlsx](file:///F:/Projects/PDF_Document_Manager/reports/Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.1.xlsx) (`0.131 MB`, `SHA-256: B0624742FC1CE47E3A97FAB73A07A215A2B3A06938D6E32AC28158511B581568`)
  - Google Drive (`SHA-256` khớp 100%): [Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.1.xlsx](file:///G:/My%20Drive/PDF_Document_Manager_Releases/Du_An_Cam_Ly_Audit_AI_Hybrid_v1.2.1.xlsx)
- **Kiểm tra an toàn & sạch sẽ bản Portable `v1.2.1`:**
  - `dist/PDF_Document_Manager_v1.2.1_Portable/portable_data`: `0` tệp.
  - Không có bất kỳ API Key nào bị lưu trong gói build hay báo cáo.
  - Toàn bộ thư mục tạm (`%TEMP%\cam_ly_audit_v121`, `F:\_tmp_cam_ly_v121`), ổ `subst` và `run_cam_ly_audit_v121.py` đã tự xóa hoàn toàn; ổ `C:` còn `5.842 GB` trống sau khi kết thúc.
