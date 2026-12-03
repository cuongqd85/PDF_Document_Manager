# THIRD-PARTY NOTICES & LICENSE AUDIT

**PDF Document Manager v1.0.0** sử dụng các thư viện mã nguồn mở chạy hoàn toàn **offline** sau đây. Toàn bộ các thành phần trong bản phân phối thương mại/nội bộ trên Windows đều tương thích để đóng gói **PyInstaller `--onedir` Portable** hoặc cài đặt qua Inno Setup mà không gây xung đột bản quyền nếu tuân thủ các lưu ý dưới đây.

---

## 1. Bảng kiểm toán bản quyền (Dependency & License Inventory)

| Thành phần | Phiên bản đóng gói | Giấy phép (License) | Vai trò trong phần mềm | Tình trạng phân phối |
| :--- | :--- | :--- | :--- | :--- |
| **Python Runtime** | `3.14.1` (x64) | PSF License v2 | Nền tảng thực thi Python | Đóng gói trong `_internal/` (Permissive) |
| **PySide6-Essentials / shiboken6** | `6.12.0` | **LGPL-3.0** / GPL-3.0 | Giao diện Desktop Windows Qt 6 | Liên kết động (`.dll`/`.pyd` rời trong `_internal/PySide6/`) |
| **pypdfium2** (kèm PDFium) | `5.15.2` | **Apache-2.0 / BSD-3-Clause** | Đọc PDF text, render trang PDF chỉ đọc | Đóng gói trong `_internal/` (Permissive) |
| **Tesseract OCR + tessdata (`vie`, `eng`, `osd`)** | `5.5.3` | **Apache-2.0** | Nhận dạng ký tự OCR offline | Đóng gói trong `resources/tesseract/` (Permissive) |
| **opencv-python-headless** | `5.1.0.95` | **Apache-2.0** | Tiền xử lý ảnh OCR (deskew, khử dấu đỏ HSV) | Đóng gói trong `_internal/` (Permissive) |
| **NumPy** | `2.5.5` | **BSD-3-Clause** | Xử lý ma trận ảnh cho OpenCV | Đóng gói trong `_internal/` (Permissive) |
| **Pillow** | `13.0.0` | **MIT-CMU** | Xử lý định dạng ảnh PIL/PNG | Đóng gói trong `_internal/` (Permissive) |
| **RapidFuzz** | `3.14.6` | **MIT** | So khớp mờ từ điển & tên dự án | Đóng gói trong `_internal/` (Permissive) |
| **OpenPyXL** (kèm `et_xmlfile`) | `3.1.5` | **MIT** | Xuất danh mục `.xlsx` + Hyperlink | Đóng gói trong `_internal/` (Permissive) |
| **PyInstaller** (kèm bootloader, `pefile`, `altgraph`) | `6.22.3` | **GPL-2.0-or-later WITH Bootloader-exception** | Công cụ đóng gói `.exe` Windows | Bootloader exception cho phép phân phối ứng dụng đóng gói |
| **pytest / pytest-qt** | `9.2.0` / `4.5.0` | **MIT** | Kiểm thử tự động (chỉ dev/QA) | **KHÔNG** đóng gói vào bản release |

---

## 2. Ghi chú tuân thủ quan trọng

### 2.1. PySide6-Essentials (Qt 6 — LGPL v3.0)
- Bản phân phối Windows sử dụng **PyInstaller `--onedir`**, giữ toàn bộ thư viện chia sẻ Qt (`Qt6Core.dll`, `Qt6Gui.dll`, `Qt6Widgets.dll`, các `.pyd` và plugin Qt) ở dạng **liên kết động (dynamic linking)** trong thư mục `_internal\PySide6\`, KHÔNG biên dịch tĩnh (static linking) vào tệp thực thi duy nhất.
- Người dùng cuối có quyền thay thế các thư viện Qt liên kết động thuộc LGPL-3.0 bằng phiên bản tương thích theo quy định của giấy phép GNU LGPL v3.0.
- Mã nguồn PySide6 / Qt cho Qt 6.12.0 được cung cấp tại https://download.qt.io/ và https://code.qt.io/.

### 2.2. Tesseract OCR & Leptonica & Traineddata (Apache-2.0)
- Bản Portable đi kèm nhị phân `tesseract.exe`, các DLL phụ trợ và dữ liệu ngôn ngữ `vie.traineddata`, `eng.traineddata`, `osd.traineddata` theo **Apache License 2.0**.
- Copyright (c) Tesseract OCR Contributors (Google / UB-Mannheim Windows builds).

### 2.3. PDFium / pypdfium2 (Apache-2.0 / BSD-3-Clause)
- Thư viện `pypdfium2` và nhị phân PDFium đi kèm sử dụng giấy phép Apache-2.0 và BSD-3-Clause.
- Copyright (c) pypdfium2 Contributors & PDFium Authors.

### 2.4. OpenCV, NumPy, Pillow, RapidFuzz, OpenPyXL
- Các thư viện sử dụng giấy phép **Apache-2.0**, **BSD-3-Clause**, **MIT** và **MIT-CMU** — cho phép phân phối nhị phân offline kèm tài liệu ghi nhận bản quyền này (`THIRD_PARTY_NOTICES.md` / `THIRD_PARTY_NOTICES.txt`).

---

## 3. Tuyên bố bảo vệ dữ liệu
Phần mềm **không** sử dụng bất kỳ thư viện telemetry, phân tích người dùng hay gọi dịch vụ OCR/AI trực tuyến nào. Toàn bộ xử lý diễn ra cục bộ trên máy tính Windows của người dùng.
