# BÁO CÁO ĐỐI CHIẾU OFFLINE (P1-C) vs AI HYBRID (`gemini-3.5-flash-lite`) — 59 FILE GOOGLE DRIVE

## 1. Cấu hình & Môi trường kiểm thử
- **Nguồn dữ liệu:** `https://drive.google.com/drive/folders/1f4MqASVDrKh-FtEVfHQmf7OzRScN3Z8A` (2 thư mục, 59/59 PDF tải thành công, 0 lỗi tải; thư mục tạm & SQLite tạm độc lập đã dọn sạch hoàn toàn sau khi chạy).
- **Bảo mật API Key:** Đọc động từ biến môi trường tạm thời `GEMINI_API_KEY` trong phiên chạy, tuyệt đối không lưu cứng vào mã nguồn hay lịch sử git (`Leaked key hits in repo: []`).
- **Kết nối API (`test_connection()`):**
  - Thử nghiệm `gemini-3.5-flash`: `ok=True` ở ping đầu (`6.08s`), nhưng giới hạn RPM Free Tier thấp nên phát sinh HTTP 429 sau ~20 file.
  - Chuyển sang **`gemini-3.5-flash-lite`** (`ok=True` trong `0.67s`) với `--ai-delay 2.5s`, `--ai-timeout 45s`: hoàn tất ổn định toàn bộ **59/59 file với 0 lỗi HTTP 429** (chỉ 1 file `[45/59]` fallback tự động sang Tesseract Offline do phản hồi thiếu `content.parts`).
- **File kết quả:**
  - Offline P1-C: `reports/audit_drive_offline_p1c.xlsx` | `reports/audit_drive_offline_p1c_report.md`
  - AI Hybrid: `reports/audit_drive_ai_hybrid.xlsx` | `reports/audit_drive_ai_hybrid_report.md`

---

## 2. Bảng đối chiếu Hiệu năng & Phân bổ luồng (Smart 3-Tier Routing)

| Chỉ số / Nhóm xử lý | Offline P1-C | AI Hybrid (`gemini-3.5-flash-lite`) | Chênh lệch / Nhận xét |
|---|---:|---:|---|
| Tổng số PDF | 59 | 59 | Không đổi (57 hành chính + 2 bản vẽ CAD) |
| Thời gian quét `ScanService` | `15.24s` | `15.30s` | `+0.06s` |
| Thời gian trích xuất (OCR/AI + Metadata) | `672.74s` | **`322.91s`** | **`-349.83s` (-52.0%, nhanh gấp 2.08x)** |
| Tốc độ trích xuất trung bình | `11.40 s/file` | **`5.47 s/file`** | Đã gồm `2.5s` ngủ giãn cách/file (riêng xử lý AI trung bình **`2.62 s/file`**) |
| Tổng thời gian (Scan + Extract) | `687.98s` (`11.66 s/file`) | **`338.21s` (`5.73 s/file`)** | Tiết kiệm gần **6 phút** trên 59 file |
| `TEXT_FAST_PATH` (Tier 1) | 24 file (`81.24s`) | 3 file (`18.04s`) | Các file `_signed` có annotation ở đầu trang được đẩy qua Tier 2 |
| `AI_VISION_TIER2` (Tier 2 Gemini) | 0 file | **53 file (`138.76s`)** | Trung bình chỉ `2.62s/file` trước sleep delay |
| `SCAN_EARLY_STOP_OCR` (Tesseract) | 26 file (`493.22s`, 51 trang OCR) | 1 file (`19.25s`, 2 trang OCR) | Giảm 49 trang Tesseract OCR |
| `CORRUPT_FONT_FALLBACK_OCR` | 7 file (`89.73s`, 15 trang OCR) | 0 file (`0.00s`) | AI Vision đọc trực tiếp ảnh, miễn nhiễm lỗi font TCVN3/VNI |
| `SKIPPED_NON_TEXT` (CAD A0/dài) | 2 file (`8.34s`, 0 OCR) | 2 file (`11.66s`, 0 OCR) | Đều bỏ qua đúng 2 bản vẽ CAD |

---

## 3. Tỷ lệ điền đủ từng cột Metadata (Offline P1-C vs AI Hybrid)

*(So sánh trên nhóm văn bản hành chính thực sự `n=57`, bỏ 2 file CAD `SKIPPED_NON_TEXT`)*

| Trường dữ liệu | Offline P1-C (n=57) | AI Hybrid (n=57) | AI Hybrid (Tổng 59) | Biến động (trên n=57) |
|---|---:|---:|---:|---:|
| Số văn bản (`doc_number`) | 49/57 (86.0%) | **52/57 (91.2%)** | 52/59 (88.1%) | **`+5.2%` (+3 file)** |
| Ngày ban hành (`issue_date`) | 49/57 (86.0%) | **55/57 (96.5%)** | 55/59 (93.2%) | **`+10.5%` (+6 file)** |
| Loại văn bản (`doc_type`) | 55/57 (96.5%) | **56/57 (98.2%)** | 58/59 (98.3%) | **`+1.7%` (+1 file)** |
| Cơ quan ban hành (`issuer_name`) | **56/57 (98.2%)** | 54/57 (94.7%) | 54/59 (91.5%) | `-3.5%` (AI trả `null` thay vì chữ rác ở 2 biên bản không tiêu đề) |
| Trích yếu (`summary`) | 53/57 (93.0%) | **56/57 (98.2%)** | 56/59 (94.9%) | **`+5.2%` (+3 file)** |
| Kính gửi (`recipients_to`) | 34/57 (59.6%) | **41/57 (71.9%)** | 41/59 (69.5%) | **`+12.3%` (+7 file)** |
| Người ký (`signer_name`) | 44/57 (77.2%) | 44/57 (77.2%) | 44/59 (74.6%) | Ngang số lượng (`44/57`), AI sạch dấu tuyệt đối ở các file đọc được |
| Chức vụ người ký (`signer_title`) | **43/57 (75.4%)** | 41/57 (71.9%) | 41/59 (69.5%) | `-3.5%` |

---

## 4. Kiểm tra các lỗi scan mờ / mất dấu / số viết tay từ lượt Offline

### 4.1. Các trường hợp AI Hybrid khắc phục vượt trội
1. **Lỗi sai dấu tên người ký & chức vụ do scan mờ / nén:**
   - `3- Kế hoạch GPMB 05.8(ducph_lucnam)...pdf`: Offline (`Giap Van On`, `PHO CHU TỊCH`, thiếu ngày) -> AI Hybrid sửa chuẩn **`Giáp Văn Ơn`**, **`PHÓ CHỦ TỊCH`**, đọc đủ ngày **`2024-08-08`**.
   - `20250710-CL-GPMB-3213bqlda-da5...pdf`: Offline (`KT. GIAM DOC`, số sai `4212/BQLDADS-DAS`) -> AI Hybrid sửa chuẩn **`3213/BQLDAĐS-DA5`**, **`Nguyễn Khánh Tùng`**, **`PHÓ GIÁM ĐỐC`**.
   - `20251031-BQLDADS-3674bqlda-da5signed...pdf`: Offline (`PHO GIAM DOC`, số sai `44/BQLDADS-DAS`) -> AI Hybrid sửa chuẩn **`3674/BQLDAĐS-DA5`**, **`Nguyễn Khánh Tùng`**, **`PHÓ GIÁM ĐỐC`**.
   - `20260128-BDS-302bqlda-da5...pdf`: Offline (`Nguyễn Khanh Tùng`, `PHO GIAM DOC`, số thiếu `2/BQLDADS-DAS`) -> AI Hybrid sửa chuẩn **`302/BQLDAĐS-DA5`**, **`Nguyễn Khánh Tùng`**, **`PHÓ GIÁM ĐỐC`**, **`2026-01-28`**.
   - `1277BQLDA-DA5-CL...pdf`: Offline (`Mai Xuân Tan`, thiếu Số VB & Ngày) -> AI Hybrid đọc đủ **`1277/BQLDAĐS-DA5-CL`**, **`2025-05-08`**, **`Mai Xuân Tân`**.
   - `3430bqlda-da5-cl.pdf`: Offline (`Mai Xuan Tan`, thiếu Số VB) -> AI Hybrid đọc đủ **`3430/BQLDAĐS-DA5-CL`**, **`2025-10-20`**, **`Mai Xuân Tân`**.
   - `Camly-GPMB-guiboGTVT ve tien do2025_08_27_1.pdf`: Offline (`14/BQLDAĐS-DA5`, thiếu Ngày/Người ký) -> AI Hybrid đọc đủ **`2611/BQLDAĐS-DA5`**, **`2025-08-27`**, **`Nguyễn Khánh Tùng`**.
2. **Số văn bản viết tay & đóng dấu đỏ bị OCR đọc nhầm:**
   - `1693BQLDA-DA5.pdf`: Offline `4693/BQLDADS-DAS` -> AI **`1693/BQLDAĐS-DA5`**.
   - `20251023-3517bqldads-da5...pdf`: Offline `None` -> AI **`3517/BQLDAĐS-DA5`**.
   - `20251121-3979bqldads-da5signed...pdf`: Offline `3949/BQLDADS-DAS` -> AI **`3979/BQLDAĐS-DA5`**.
   - `20251202-UBND-BN...pdf`: Offline `01/UBND-KTN` -> AI **`5501/UBND-KTN`**.
   - `20260222-BDS-2212bqldads-da5...pdf`: Offline `2242/BQLDADS-DAS` -> AI **`2212/BQLDAĐS-DA5`**.
   - `20260409-BDS-1212bqlda-da5...pdf`: Offline `4/12` -> AI **`1212/BQLDAĐS-DA5`**.
   - `2072-BQLDADS-DA5.pdf`: Offline `032/BQLDAĐS-DAS` -> AI **`2072/BQLDAĐS-DA5`**.
   - `261125-BDS-De nghi xa cam ly...pdf`: Offline `2/BQLDADS-DAS` -> AI **`4072/BQLDAĐS-DA5`**.
   - `20260106-BDS-12bqldads-da5...pdf`: Cả hai đều đọc chuẩn **`12/BQLDAĐS-DA5`** & **`2026-01-06`**.
3. **Bản vẽ CAD khổ lớn:** Cả `BDTK FULL DU AN-A0 DAI.pdf` (`6.50s`) và `Rai thu GPMB Cam Ly.pdf` (`5.16s`) đều được phân loại chính xác `SKIPPED_NON_TEXT`.

### 4.2. Các điểm giới hạn thực tế còn tồn tại ở lượt `gemini-3.5-flash-lite` (nêu thẳng để tối ưu tiếp ở P2)
1. **Thiếu chữ ký trên một số văn bản nhiều trang hoặc dấu đỏ đè đậm (`signer_name` = `null` trên `gemini-3.5-flash-lite`):**
   - `14-QĐ-UBND_0001...pdf` (10 trang): Khối chữ ký nằm ở cuối phần quyết định (trang 2) trước phụ lục dài (trang 3–10); hàm `build_header_footer_composite_jpeg` đang ghép Trang 1 + **Trang cuối (Trang 10)** nên AI không thấy chữ ký (`signer_name=None`, trong khi Offline Smart Early-Stop đọc được ở trang 2 là `Vwong Quốc Tuấn`). Tuy nhiên thời gian giảm từ `199.71s` xuống còn **`1.81s`** và số VB đọc chuẩn **`14/QĐ-UBND`** (Offline nhầm `44/QD-UBND`).
   - Trên 5 file có dấu đỏ đè đậm lên tên (`20260106-12bqldads`, `20260222-2212`, `2072`, `665`, `757`), `gemini-3.5-flash-lite` trả `null` an toàn (trong khi pass tách kênh Đỏ ở Offline P1-C đọc được tên trên 4/5 file này). Vì vậy kết hợp hậu kiểm Red-Stamp Offline làm fallback khi AI trả `signer_name = null` là hướng nâng cấp rất hiệu quả ở bước sau.
   - `1714-HECO-TKD2.pdf`: Đi qua `TEXT_FAST_PATH` nên giữ nguyên `Hoàng Ha` từ text layer gốc.
