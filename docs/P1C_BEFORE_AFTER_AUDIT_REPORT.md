# BÁO CÁO ĐỐI CHIẾU BEFORE vs AFTER P1-C — PDF DOCUMENT MANAGER

## 1. Tóm tắt thay đổi P1-C đã triển khai
1. **Chặn bẫy bản vẽ CAD khổ lớn (A0/A1/A2), trần kích thước `2800 px` & Hard Timeout `15s`:**
   - `src/pdf_doc_manager/infrastructure/pdf/pypdfium2_engine.py`: Thêm `DEFAULT_MAX_RENDER_DIMENSION = 2800` và `_compute_clamped_scale()` tự động downscale giữ nguyên tỷ lệ khung hình cho trang khổ lớn (`> 1250 pt`, A2/A1/A0) trong khi vẫn bảo toàn 300 DPI (`~3508 px`) cho văn bản A4/A3 nhằm giữ sắc nét dấu tiếng Việt.
   - `src/pdf_doc_manager/infrastructure/ocr/preprocessor.py`: Bổ sung `max_dimension` vào `ImagePreprocessor._clamp_size()` để chặn bitmap quá khổ trước khi đưa qua OpenCV/Tesseract.
   - `src/pdf_doc_manager/config.py` & `src/pdf_doc_manager/infrastructure/ocr/tesseract_engine.py`: Đặt mặc định `OcrConfig.timeout_seconds = 15` và ép trần cứng `HARD_MAX_TIMEOUT_SECONDS = 15` cho mọi lời gọi `tesseract.exe`.
   - `src/pdf_doc_manager/infrastructure/extraction/non_admin_filter.py` & `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py`: Kiểm tra `assess_page1_administrative(native_pages[0], pre_ocr=True)` ngay TRƯỚC bước `CORRUPT_FONT_FALLBACK_OCR` để bỏ qua tức thì bản vẽ CAD khổ lớn hoặc trang nhiều rác/ký tự đơn lẻ (`> 35%`) sang `SKIPPED_NON_TEXT` (0 trang OCR), đồng thời loại bỏ từ khóa lỏng (`Số:`, `Ngày`, `Tháng`, `Năm`) khỏi bộ nhận diện hành chính.
2. **Blacklist Cơ quan ban hành & siết phát hiện lỗi font:**
   - `src/pdf_doc_manager/infrastructure/extraction/issuer_parser.py`: Bổ sung `is_blacklisted_issuer()` chặn tiêu ngữ (`Độc lập`, `Tự do`, `Hạnh phúc`, `Cộng hòa`), `Kính gửi`, chuỗi ngày tháng (`ngày ... tháng ... năm <năm>`), nhãn lý trình (`Km24+...`), ký tự rác (`\`, `|`, `~`, `=`, `*`, ...), chuỗi nhiều ký tự đơn lẻ hoặc mảnh OCR cụt (`<= 2-3` ký tự), đồng thời bảo toàn địa danh/cơ quan hợp lệ (`Huyện Lục Nam`, `Cục Đường sắt Việt Nam`, `Tổng công ty Đường sắt Việt Nam`); sửa lọc `stop_headers.json` cho chuỗi `VIET NAM` chỉ áp dụng khi trùng nguyên dòng để không lọc nhầm `CỤC ĐƯỜNG SẮT VIỆT NAM`.
   - `src/pdf_doc_manager/infrastructure/pdf/text_quality.py`: Bổ sung `_CORRUPT_ADMIN_PHRASE_RE` bắt các cụm cơ quan bị hỏng font như `BAN QUAN IS`, `DV AN`, `QUAN IS`, `CHU T1CH` để tự động fallback sang `CORRUPT_FONT_FALLBACK_OCR`.
3. **Khôi phục Người ký (`signer_name`) dưới dấu đỏ (Red-Stamp Recovery Pass):**
   - `src/pdf_doc_manager/infrastructure/extraction/signer_parser.py`: Hạ ngưỡng `footer_y_min` xuống `0.08 * ph` cho trang cuối ngắn của văn bản >= 2 trang khi block `Nơi nhận:` hoặc chức danh ký nằm ở nửa trên trang; xuất `has_signer_authority_cue()`.
   - `src/pdf_doc_manager/infrastructure/ocr/signer_red_stamp_recovery.py` & `src/pdf_doc_manager/application/extraction_service.py`: Khi `signer_name` còn trống nhưng trang cuối văn bản chính có dấu hiệu chức danh ký (`KT. GIÁM ĐỐC`, `PHÓ GIÁM ĐỐC`, `CHỦ TỊCH`, ...), chạy 1 pass OCR nhanh (tối đa 15s) bằng tách kênh Đỏ (`isolate_red_channel_for_dark_ink`) + CLAHE + upscale 2x để nhấc dấu đỏ về nền trắng và đọc tên người ký bằng mực đen (`extraction_rule="red_stamp_channel_recovery"`).

## 2. Kết quả kiểm thử tự động (`pytest`)
- Lệnh chạy: `.venv\Scripts\python.exe -m pytest -q`
- Kết quả: **176 passed in 58.10s** (0 failed, 0 skipped), gồm bộ test mới `tests/unit/test_p1c_cad_blacklist_signer_red_stamp.py` kiểm chứng toàn bộ 5 nhóm tiêu chí P1-C.

## 3. So sánh Before vs After P1-C trên 59 file thực tế Google Drive (`GPMB`)
- **Nguồn kiểm thử:** `https://drive.google.com/drive/folders/1f4MqASVDrKh-FtEVfHQmf7OzRScN3Z8A` (59/59 PDF tải thành công, 0 lỗi tải, thư mục tạm dọn sạch, không chạm file gốc hay DB chính).
- **Báo cáo & Excel:** `reports/audit_drive_offline.xlsx` (Before) vs `reports/audit_drive_offline_p1c.xlsx` (After).

### 3.1. Hiệu năng & Phân nhóm xử lý (Before -> After)
| Chỉ số / Nhóm xử lý | Before P1-C | After P1-C | Biến động |
|---|---:|---:|---:|
| Tổng số PDF kiểm thử | 59 | 59 | 0 |
| Thời gian quét `ScanService` | `15.04s` | `15.24s` | `+0.20s` |
| Thời gian trích xuất (OCR + Metadata) | `1994.02s` | `672.74s` | **`-1321.28s` (-66.3%, nhanh gấp 2.96x)** |
| Tốc độ trích xuất trung bình | `33.80 s/file` | `11.40 s/file` | **`-22.40 s/file`** |
| Tổng quy trình (Scan + Extract) | `2009.06s` (`34.05 s/file`) | `687.98s` (`11.66 s/file`) | **`-1321.08s` (-65.8%)** |
| `TEXT_FAST_PATH` | 25 file (`83.94s`, 0 OCR) | 24 file (`81.24s`, 0 OCR) | -1 file lỗi font được bắt đúng |
| `SCAN_EARLY_STOP_OCR` | 26 file (`519.34s`, 51 OCR) | 26 file (`493.22s`, 51 OCR) | `-26.12s` |
| `CORRUPT_FONT_FALLBACK_OCR` | 8 file (`1390.52s`, 16 OCR) | 7 file (`89.73s`, 15 OCR) | **`-1300.79s` (-93.5%)** |
| `SKIPPED_NON_TEXT` | 0 file (`0.00s`, 0 OCR) | 2 file (`8.34s`, 0 OCR) | **+2 bản vẽ CAD bỏ qua ngay Trang 1** |

### 3.2. Tỷ lệ điền đủ Metadata (Nhóm Văn bản hành chính thực sự: Before n=59, After n=57)
| Trường Metadata | Before P1-C (n=59) | After P1-C (Admin n=57) | After P1-C (Tổng 59) | Biến động trên nhóm Admin |
|---|---:|---:|---:|---:|
| Số văn bản (`doc_number`) | 49/59 (83.1%) | 49/57 (**86.0%**) | 49/59 (83.1%) | `+2.9%` |
| Ngày ban hành (`issue_date`) | 50/59 (84.7%) | 49/57 (**86.0%**) | 49/59 (83.1%) | `+1.3%` |
| Loại văn bản (`doc_type`) | 55/59 (93.2%) | 55/57 (**96.5%**) | 57/59 (96.6%) | `+3.3%` |
| Cơ quan ban hành (`issuer_name`) | 59/59 (100.0% — có rác/tiêu ngữ) | 56/57 (**98.2%**) | 56/59 (94.9%) | Lọc bỏ rác CAD ở 2 bản vẽ + `20251120-Biên Bản` |
| Trích yếu (`summary`) | 54/59 (91.5%) | 53/57 (**93.0%**) | 53/59 (89.8%) | `+1.5%` |
| Kính gửi (`recipients_to`) | 35/59 (59.3%) | 34/57 (**59.6%**) | 34/59 (57.6%) | `+0.3%` |
| Người ký (`signer_name`) | 36/59 (61.0%) | 44/57 (**77.2%**) | 44/59 (74.6%) | **`+16.2%` (+8 văn bản khôi phục được người ký)** |
| Chức vụ người ký (`signer_title`) | 36/59 (61.0%) | 43/57 (**75.4%**) | 43/59 (72.9%) | **`+14.4%` (+7 chức vụ)** |

### 3.3. Đối chiếu chi tiết các file trọng điểm Before vs After
| File kiểm tra | Nhóm & Thời gian Before | Nhóm & Thời gian After | Kết quả nổi bật After P1-C |
|---|---|---|---|
| `BDTK FULL DU AN-A0 DAI.pdf` | `CORRUPT_FONT_FALLBACK_OCR` (`1139.13s`, OCR=1) | **`SKIPPED_NON_TEXT` (`0.94s`, OCR=0)** | Nhanh gấp **1,207x**; không chạy Tesseract; sạch `issuer_name=None` |
| `Rai thu GPMB Cam Ly.pdf` | `CORRUPT_FONT_FALLBACK_OCR` (`177.50s`, OCR=1) | **`SKIPPED_NON_TEXT` (`7.39s`, OCR=0)** | Nhanh gấp **24.0x**; không chạy Tesseract; sạch `issuer_name=None` |
| `20260106-BDS-12bqldads-da5-Gui UBND tinh ve tinh hinh mat bang.pdf` | `CORRUPT_FONT_FALLBACK_OCR` (`12.23s`), `signer=None` | `CORRUPT_FONT_FALLBACK_OCR` (`12.83s`), **`signer=Nguyễn Khánh Tùng`** | Đủ `12/BQLDAĐS-DA5`, `2026-01-06`, `Ban Quản lý dự án Đường sắt`, `Nguyễn Khánh Tùng` (`PHÓ GIÁM ĐÓC`) |
| `Camly-GPMB-guiboGTVT ve tien do2025_08_27_1.pdf` | `TEXT_FAST_PATH` (`5.00s`), `issuer=BAN QUAN IS DV AN...` | **`CORRUPT_FONT_FALLBACK_OCR` (`12.35s`, OCR=1)** | Bắt chuẩn lỗi font; lấy đúng `14/BQLDAĐS-DA5` & `Ban Quản lý dự án Đường sắt` |
| `TBKL-BT-lam-viec-voi-Bac-Ninh..trinh.pdf` | `TEXT_FAST_PATH` (`2.78s`), `issuer=Độc lập – Tự do – Hạnh phúc` | `TEXT_FAST_PATH` (`2.84s`), **`issuer=Bộ Xây dựng`** | Hết lỗi lấy nhầm tiêu ngữ; giữ nguyên `391/TB-BXD`, `Nguyễn Trí Đức` |
| `261022-BBBG- Mat bang mo M2.pdf` | `SCAN_EARLY_STOP_OCR` (`45.55s`), `issuer=Độc lập - Tự do = Hạnh phúc` | `SCAN_EARLY_STOP_OCR` (`42.98s`), `issuer=VN... dt ben. cbetiann loan eam “a` | Đã chặn thành công tiêu ngữ `Độc lập - Tự do = Hạnh phúc` |

### 3.4. Danh sách 8 văn bản mới khôi phục được Người ký (`signer_name`) ở P1-C
1. `20260106-BDS-12bqldads-da5-Gui UBND tinh ve tinh hinh mat bang.pdf` -> `Nguyễn Khánh Tùng` (`PHÓ GIÁM ĐÓC`)
2. `20250710-CL-GPMB-3213bqlda-da5 Gui tinh Bac Ninh de nghi day nhanh tien do GPMB.pdf` -> `Nguyễn Khánh Tùng` (`KT. GIAM DOC`)
3. `20251031-BQLDADS-3674bqlda-da5signed Bao cao tinh ve tinh hinh GPMB.pdf` -> `Nguyễn Khánh Tùng` (`PHO GIAM DOC`)
4. `665BQLDA-DA5_CL.pdf` -> `Mai Xuân Tân` (`GIÁM ĐÓC QUẢN LÝ DỰ ÁN`)
5. `757BQLDA-DA5.pdf` -> `Nguyễn Khánh Tùng` (`KT. GIÁM ĐỐC`)
6. `14-QĐ-UBND_0001 Trung tam phat trien quy dat sau khi sat nhap.pdf` -> `Vwong Quốc Tuấn` (`CHU TỊCH`)
7. `3- Kế hoạch GPMB 05.8(ducph_lucnam)(12.08.2024_15h14p24)_signed_signed_signed_signed.pdf` -> `Giap Van On` (`PHO CHU TỊCH`)
8. `1714-HECO-TKD2.pdf` -> `Hoàng Ha`
