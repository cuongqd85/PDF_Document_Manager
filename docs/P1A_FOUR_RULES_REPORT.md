# BÁO CÁO BỔ SUNG 4 QUY TẮC CHÍNH XÁC & TỐI ƯU LUỒNG (P1-A) — PDF Document Manager

## 1. Danh sách tệp đã sửa / tạo mới

1. `src/pdf_doc_manager/infrastructure/pdf/text_quality.py` (sửa)
2. `src/pdf_doc_manager/infrastructure/extraction/doc_number_parser.py` (sửa)
3. `src/pdf_doc_manager/infrastructure/extraction/issuer_parser.py` (sửa)
4. `src/pdf_doc_manager/infrastructure/extraction/non_admin_filter.py` (tạo mới)
5. `src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py` (sửa)
6. `src/pdf_doc_manager/domain/enums.py` (sửa)
7. `src/pdf_doc_manager/ui/labels_vi.py` (sửa)
8. `src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py` (sửa)
9. `src/pdf_doc_manager/application/extraction_service.py` (sửa)
10. `tests/unit/test_p1a_four_accuracy_rules.py` (tạo mới)

---

## 2. Chi tiết thay đổi theo 4 quy tắc

### Quy tắc 1: Tự động phát hiện text layer lỗi font (TCVN3 / VNI / hỏng bảng mã) để fallback sang OCR
- **`src/pdf_doc_manager/infrastructure/pdf/text_quality.py`:**
  - Mở rộng `TextQualityConfig` với các ngưỡng phát hiện lỗi bảng mã tiếng Việt (`encoding_error_mojibake_min_ratio`, `encoding_error_mojibake_min_count`, `min_words_for_partial_vn_accent_check`, `min_words_for_unaccented_vn_check`, `min_vn_accent_word_ratio`).
  - Loại trừ tuyệt đối các ký tự UTF-8 tiếng Việt hợp lệ trong `_VIETNAMESE_EXTRA_CHARS` khỏi tập `_MOJIBAKE_HINT_CHARS` để không nhận nhầm văn bản UTF-8 chuẩn là lỗi font.
  - Bổ sung bộ regex phát hiện text layer hỏng bảng mã cũ: `_CORRUPT_INWORD_MARK_RE` (`B~c`, `C~ng`, `d^n`), `_CORRUPT_TRAILING_SLASH_RE` (`BANQUANLYDI/`, `DUONGSAT/` — bỏ qua URL), `_FUSED_VN_UPPER_RE` (cụm hoa dính chữ như `BANQUANLYDUAN`), `_VNI_WORD_RE` (chữ số thanh VNI xen giữa từ như `Co6ng`, `va8n`, `d9i5nh`), và kiểm tra tỷ lệ từ có dấu tiếng Việt chuẩn UTF-8 quá thấp so với số lượng từ hành chính tiếng Việt.
  - Khi phát hiện lỗi: đánh dấu `TextQualityStatus.ENCODING_ERROR` và `needs_ocr = True` -> `MainDocumentOcrOrchestrator` & `PdfOcrPipeline` tự động bỏ qua Fast Path text layer và chạy OCR.
- **`src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`:**
  - Trong `should_run_header_ocr()`, kể cả với trang mang nhãn `TextSource.PDF_TEXT`, chạy `TextQualityChecker().evaluate_text()` và gắn thêm cờ `"CORRUPT_TEXT_LAYER_FONT"` để ép Header OCR nếu phát hiện hỏng font.

### Quy tắc 2: Bắt số văn bản viết tay điền vào khoảng trống (`Số:   /BQLDAĐS-DA5` -> `"12/BQLDAĐS-DA5"`)
- **`src/pdf_doc_manager/infrastructure/extraction/doc_number_parser.py`:**
  - Mở rộng `_DOC_NUM_LABELED_RE`, `_DOC_NUM_TYPED_STANDALONE_RE`, `_DOC_NUM_AGENCY_STANDALONE_RE` hỗ trợ khoảng trắng, dấu chấm/gạch chân xen giữa số viết tay và `/` hoặc quanh dấu `-` (`"Số: 12 /BQLDAĐS-DA5"`, `"Số: ..12.. / BQLDAĐS - DA5"`).
  - Cập nhật `compact_doc_number_separators()` nén gọn dấu cách/chấm dư trước `/` và quanh `-` thành `"12/BQLDAĐS-DA5"`.
  - Mở rộng `_DOC_NUM_BLANK_RE`, bổ sung ghép số viết tay nằm ở dòng liền kề (`_BARE_DIGITS_LINE_RE`), và thêm helper `extract_blank_doc_number_suffix()`.
- **`src/pdf_doc_manager/infrastructure/ocr/header_ocr_analyzer.py`:**
  - `should_run_header_ocr()` tự động nhận diện mẫu trống `Số:   /SUFFIX` qua `extract_blank_doc_number_suffix()` để luôn bật `"BLANK_DOC_NUMBER_PLACEHOLDER"` kích hoạt OCR vùng góc trái trên Trang 1.
  - `_run_left_header()` và `_focused_strip_candidates()` hỗ trợ fallback profile `adaptive`, zoom crop dải `--psm 7` quanh dòng `blank_doc_number_placeholder`, và ghép số viết tay đọc được vào `blank_suffix_hint`.

### Quy tắc 3: Chuẩn hóa nhận diện Cơ quan ban hành 2 cấp theo Nghị định 30/2020/NĐ-CP
- **`src/pdf_doc_manager/infrastructure/extraction/issuer_parser.py`:**
  - Thêm các mẫu nhận diện cấp chủ quản (`_GOVERNING_AGENCY_RE`: `BỘ...`, `ỦY BAN NHÂN DÂN...`, `TỔNG CÔNG TY...`, `TẬP ĐOÀN...`) và đơn vị ban hành trực tiếp cấp dưới (`_SUBORDINATE_ISSUER_RE`: `BAN QUẢN LÝ...`, `SỞ...`, `CỤC...`, `CHI CỤC...`, `PHÒNG...`, `TRUNG TÂM...`).
  - Khi góc trái trên Trang 1 có 2 cấp cơ quan (ví dụ Dòng 1: `BỘ XÂY DỰNG`, Dòng 2: `BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT`, kể cả khi Dòng 2 bị xuống 2 dòng), chỉ đối chiếu và chọn phần đơn vị trực tiếp ban hành cấp dưới với dấu cách chuẩn (`normalize_inline_whitespace`), không để cơ quan chủ quản ở Dòng 1 thắng điểm từ điển.
  - Vẫn bảo toàn nguyên vẹn trường hợp cơ quan + địa danh 2 dòng (ví dụ `ỦY BAN NHÂN DÂN` + `TỈNH BẮC NINH` -> `Ủy ban nhân dân tỉnh Bắc Ninh`, `ỦY BAN NHÂN DÂN` + `XÃ CẨM LÝ`).

### Quy tắc 4: Bỏ qua nhanh file PDF phi văn bản hành chính ngay từ Trang 1 (`SKIPPED_NON_TEXT` / `Phi văn bản`)
- **`src/pdf_doc_manager/domain/enums.py` & `src/pdf_doc_manager/ui/labels_vi.py`:**
  - Thêm `ReviewStatus.SKIPPED_NON_TEXT` (hiển thị tiếng Việt: `"Phi văn bản"`) và `WarningCode.NON_ADMINISTRATIVE_PDF`.
- **`src/pdf_doc_manager/infrastructure/extraction/non_admin_filter.py`:**
  - Cài đặt `assess_page1_administrative()` kiểm tra toàn bộ bộ từ khóa hành chính cơ bản (`CỘNG HÒA`, `ĐỘC LẬP`, `ỦY BAN`, `BỘ `, `SỞ `, `BAN `, `CÔNG TY`, `QUYẾT ĐỊNH`, `CÔNG VĂN`, `THÔNG BÁO`, `TỜ TRÌNH`, `BÁO CÁO`, `KẾ HOẠCH`, `BIÊN BẢN`, `HỢP ĐỒNG`, `GIẤY`, `PHỤ LỤC`, `Số:`, `Kính gửi`, `Ngày`, `tháng`, `năm`) kết hợp đếm từ có nghĩa & dấu hiệu bản vẽ kỹ thuật.
- **`src/pdf_doc_manager/application/main_doc_ocr_orchestrator.py` & `src/pdf_doc_manager/application/extraction_service.py`:**
  - Dừng ngay lập tức ngay sau Trang 1 nếu Trang 1 là phi văn bản (không OCR trang cuối / trang áp chót / trang 2..N, không gọi `HeaderOcrAnalyzer`).
  - Ghi nhận `doc_type = "Phi văn bản"`, `review_status = ReviewStatus.SKIPPED_NON_TEXT`, lưu SHA-256 + `EXTRACTION_PIPELINE_VERSION` để các lần quét tự động sau bỏ qua hoàn toàn; vẫn cho phép người dùng chạy thủ công (`force_reextract=True` hoặc `OcrMode.FORCE_ALL` / OCR toàn bộ trang).

---

## 3. Kết quả kiểm thử sau chỉnh sửa cuối cùng

### 3.1. Toàn bộ Automated Test Suite
- Lệnh chạy: `.venv\Scripts\python.exe -m pytest -q`
- Kết quả quan sát được: **166 passed in 51.63s** (0 failed, 0 skipped).
- Trong đó `tests/unit/test_p1a_four_accuracy_rules.py` kiểm chứng đầy đủ cả 4 quy tắc:
  1. `test_rule1_corrupt_tcvn3_vni_font_detection_and_ocr_fallback` — PASS
  2. `test_rule2_handwritten_doc_number_blank_gap_and_header_ocr` — PASS
  3. `test_rule3_decree30_two_level_issuing_agency` — PASS
  4. `test_rule4_non_administrative_page1_fast_skip_and_manual_override` — PASS

### 3.2. Kiểm chứng 2 PDF mẫu thực tế (trên thư mục tạm riêng, đã dọn sạch)
- **UBND Bắc Ninh (`1` trang):**
  - `doc_number = "8291/UBND-KTN"`, `issue_date = "2026-07-29"`, `issuer = "Ủy ban nhân dân tỉnh Bắc Ninh"`, `signer = "Nguyễn Trung Trực"`
  - `sha256_bn_unchanged = true`
- **UBND Cẩm Lý (`2` trang):**
  - `doc_number = "59/TB-UBND"`, `issue_date = "2026-11-12"`, `issuer = "ỦY BAN NHÂN DÂN XÃ CẨM LÝ"`, `signer = "Phạm Trí Nam"`
  - `sha256_cl_unchanged = true`
- Kiểm tra dọn dẹp thư mục tạm `Test-Path "$env:TEMP\pdfdm_p1a_4rules_real"`: `False`.
