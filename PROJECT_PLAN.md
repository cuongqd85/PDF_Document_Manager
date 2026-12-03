# KẾ HOẠCH KIẾN TRÚC & PHÁT TRIỂN PHẦN MỀM
## PDF Document Manager — Hệ thống quản lý, trích xuất & tra cứu văn bản hành chính Việt Nam

> **Phiên bản tài liệu:** 1.1  
> **Mục tiêu:** Thiết kế kiến trúc tổng thể, cấu trúc mã nguồn, cơ sở dữ liệu, giao diện, cơ chế kiểm soát rủi ro và lộ trình triển khai thực tế cho phần mềm Windows chạy offline **PDF Document Manager**.  
> **Trạng thái:** Đã cập nhật yêu cầu bổ sung (v1.1) — Triển khai Phase 0 (nền tảng dự án).

---

## Tổng quan dự án & Lưu ý môi trường

**PDF Document Manager** là ứng dụng Windows Desktop (giao diện 100% tiếng Việt bằng PySide6) được thiết kế chuyên biệt cho **người làm quản lý dự án (PM), văn thư lưu trữ, quản lý hồ sơ và kỹ sư hồ sơ thanh quyết toán**. Phần mềm tự động quét đệ quy và theo dõi các thư mục chứa file PDF (bao gồm thư mục đồng bộ Google Drive local trên Windows), phân loại PDF dạng text hay PDF scan, thực hiện OCR tiếng Việt hoàn toàn **offline**, bóc tách thông tin chuẩn văn bản hành chính Việt Nam (tham chiếu thể thức theo **Nghị định 30/2020/NĐ-CP**), lưu trữ trong **SQLite (kèm FTS5)**, cung cấp công cụ tìm kiếm/thống kê/kiểm duyệt dữ liệu sai sót và xuất báo cáo **Excel chuyên nghiệp có hyperlink mở trực tiếp file PDF gốc**.

### Nguyên tắc thiết kế cốt lõi
1. **An toàn tuyệt đối cho hồ sơ gốc (Read-Only):** Không bao giờ sửa đổi, ghi đè, đổi tên hoặc xóa file PDF trong các thư mục được theo dõi. Mọi dữ liệu phát sinh (CSDL SQLite, ảnh thumbnail, cache text, file log) lưu tách biệt tại `%LOCALAPPDATA%\PDFDocumentManager` (hoặc chế độ Portable lưu cạnh file thực thi).
2. **Offline-First & Bảo mật dữ liệu:** 100% xử lý cục bộ trên máy tính người dùng (CPU/RAM local), không gọi API AI bên ngoài, không gửi tài liệu lên đám mây, không thu thập telemetry.
3. **Human-in-the-Loop (Con người kiểm soát dữ liệu):** Không giả định OCR và Regex đạt 100%. Mọi kết quả đều có điểm tin cậy (*Confidence Score*) và quy tắc kiểm tra chéo; văn bản nghi ngờ được đưa tự động vào hàng đợi **Cần kiểm tra** và bảo vệ dữ liệu sửa tay bằng cơ chế khóa trường (*Field Locking*).
4. **Sẵn sàng cho môi trường Windows & Google Drive:** Xử lý chuẩn đường dẫn Unicode tiếng Việt, đường dẫn dài, chế độ *Mirror* và *Stream* của Google Drive for Desktop, đóng gói thành bộ cài EXE độc lập không đòi hỏi người dùng cuối tự cài Python.

### Lưu ý quan trọng về môi trường phát triển
* Máy phát triển hiện tại ghi nhận phiên bản **Python 3.14.1 (64-bit)**.
* **Thực tế triển khai Phase 0:** Môi trường ảo `.venv` được khởi tạo bằng Python 3.14.1 (64-bit) hiện có trên máy và chỉ dùng thư viện chuẩn Python (`stdlib`) + `pytest` cho nền tảng Phase 0 (không cài hay thay đổi Python hệ thống).
* **Khuyến nghị khi bước sang Phase 1–6:** Trước khi cài các thư viện có phần mở rộng C/C++ (`PySide6`, `pypdfium2`, `opencv-python-headless`, `onnxruntime`, `rapidfuzz`) và `PyInstaller`, cần kiểm tra tính sẵn sàng của binary wheel trên Python 3.14; nếu thiếu wheel ổn định thì cài song song **Python 3.11 hoặc Python 3.12 (64-bit LTS)** để tái tạo `.venv` mà không ảnh hưởng Python hệ thống.

---

## 1. Phân tích yêu cầu

### 1.1. Bảng ánh xạ 13 yêu cầu chính thành Yêu cầu chức năng (FR)

| Mã | Yêu cầu gốc của người dùng | Yêu cầu chức năng chi tiết | Tiêu chí nghiệm thu |
|---|---|---|---|
| **FR-01** | Quét một hoặc nhiều thư mục được chọn, gồm toàn bộ thư mục con | Cho phép cấu hình danh sách thư mục gốc (`watched_folders`), quét đệ quy toàn bộ cây thư mục con, hỗ trợ danh sách loại trừ (pattern như `~$*`, `Temp`, `Backup`, `.tmp`). | Thêm nhiều thư mục bất kỳ, quét đủ 100% file `.pdf` ở mọi độ sâu; thư mục loại trừ được bỏ qua đúng cấu hình. |
| **FR-02** | Theo dõi thư mục Google Drive đồng bộ local trên Windows | Theo dõi sự kiện tạo/sửa/di chuyển/xóa theo thời gian thực qua Windows File System Watcher; tự động nhận diện thư mục Google Drive (`My Drive` / `Shared drives` / ổ ảo `G:\`), phân loại chính xác 5 trạng thái file (`READY`, `SYNCING`, `ONLINE_ONLY`, `LOCKED`, `ERROR`, kèm `MISSING` khi bị xóa); giữ cơ chế debounce 3–5 giây và kiểm tra readiness trước khi xử lý. **Không coi `ONLINE_ONLY` là PDF lỗi và không tự động tải hàng loạt file `ONLINE_ONLY`**. | Khi có PDF mới đồng bộ từ Drive xuống local (`READY`), hệ thống tự phát hiện sau 3–5 giây; file `ONLINE_ONLY` được ghi nhận trạng thái riêng để quét lại khi sẵn sàng, không gây tải hàng loạt hay lỗi giả. |
| **FR-03** | Đọc PDF có text trực tiếp | Trích xuất text kèm tọa độ khung chữ (*bounding box*) trên từng trang thông qua interface `IPdfEngine` (ưu tiên `pypdfium2` làm PDF Engine mặc định, `PyMuPDF` là lựa chọn tùy chọn); kiểm tra chất lượng font để phát hiện text lỗi bảng mã (TCVN3/VNI/font hỏng CMap). | Đọc xong 1 file PDF text 20 trang trong < 0,3 giây; giữ đúng cấu trúc dòng/cột; tự phát hiện text rác để chuyển sang OCR; thay thế được PDF Engine qua `IPdfEngine`. |
| **FR-04** | OCR tiếng Việt cho PDF scan | Tiền xử lý ảnh (khử nghiêng, xoay đúng chiều, lọc dấu đỏ, tăng tương phản, nhị phân hóa) và chạy OCR tiếng Việt offline qua Engine trừu tượng hóa. | Nhận diện chính xác văn bản scan phổ biến (200–300 DPI) có dấu tiếng Việt; xử lý đa tiến trình không làm treo giao diện. |
| **FR-05** | Tự nhận diện số VB, ngày ban hành, cơ quan ban hành, loại VB, người ký, trích yếu, kính gửi, dự án liên quan | Trích xuất đầy đủ các trường: **Số văn bản, Ngày văn bản, Loại văn bản, Cơ quan ban hành, Người ký, Chức vụ người ký (nếu có), Trích yếu, Nội dung văn bản, Kính gửi (chỉ phần đầu văn bản, không lấy Nơi nhận), Dự án, Nhóm hồ sơ, Từ khóa, Tên file, Đường dẫn file, Folder chứa file, Số trang** cùng dữ liệu truy vết (*Traceability*). | Có điểm tin cậy, trang PDF nguồn, bounding box (nếu có), phương pháp nhận dạng, giá trị gốc vs giá trị sửa tay cho từng trường; chuẩn hóa ngày và phân loại theo NĐ 30/2020/NĐ-CP. |
| **FR-06** | Lưu dữ liệu trong SQLite | Lưu toàn bộ metadata, từng trang text, bảng truy vết từng trường (`document_field_traces`), lịch sử chỉnh sửa, log quét và chỉ mục tìm kiếm toàn văn `FTS5` trong 1 tệp SQLite duy nhất ở chế độ WAL với kiến trúc Single-Writer. | Hỗ trợ 10.000–50.000+ bản ghi mượt mà; tìm kiếm toàn văn (có dấu & không dấu, bao gồm trường *Kính gửi*) < 200ms; không lỗi `database is locked`. |
| **FR-07** | Giao diện Windows bằng PySide6, hoàn toàn tiếng Việt | Xây dựng ứng dụng desktop PySide6 hiện đại (Qt6), hỗ trợ High-DPI (125%/150%), toàn bộ nhãn, thông báo, menu, cột bảng và thông báo lỗi bằng tiếng Việt tự nhiên, chuẩn nghiệp vụ văn thư/dự án. | Không sót chuỗi tiếng Anh kỹ thuật gây khó hiểu cho người dùng cuối; giao diện phản hồi tức thì khi đang chạy quét/OCR nền. |
| **FR-08** | Có Dashboard, danh mục văn bản, tìm kiếm, thống kê, quản lý thư mục quét, danh sách cần kiểm tra | Triển khai đầy đủ 6 phân hệ giao diện chính kèm hộp thoại Cài đặt, tích hợp xem trước PDF tại đúng trang nguồn của từng trường và cơ chế khóa/mở khóa từng trường (*Field Locking*). | Chuyển đổi mượt giữa 6 màn hình; bấm vào trường để mở đúng trang PDF kiểm tra; khóa/mở khóa/khôi phục giá trị OCR ban đầu thuận tiện. |
| **FR-09** | Xuất Excel chuyên nghiệp, có hyperlink mở file PDF | Xuất `.xlsx` chuẩn nghiệp vụ với Sheet Danh mục văn bản gồm đủ 15 cột (`STT`, `Số văn bản`, `Ngày văn bản`, `Loại văn bản`, `Cơ quan ban hành`, `Người ký`, `Trích yếu`, `Kính gửi`, `Dự án`, `Nhóm hồ sơ`, `Tên file`, `Folder`, `Số trang`, `Trạng thái kiểm tra`, `Link PDF`), Wrap Text cho *Trích yếu* & *Kính gửi*, không cắt nội dung dài, định dạng ngày `dd/mm/yyyy`, AutoFilter, Freeze Header, hyperlink mở PDF gốc & folder chứa file; hỗ trợ xuất toàn bộ hoặc dữ liệu đã lọc. | Mở file Excel bằng Microsoft Excel hoặc LibreOffice Calc, bấm hyperlink mở đúng file PDF và folder chứa file; nội dung *Trích yếu* và *Kính gửi* hiển thị nguyên vẹn không bị cắt. |
| **FR-10** | Không xử lý trùng file, có khả năng quét incremental | Phát hiện thay đổi qua fast fingerprint (`path`, `size`, `mtime_ns`) và kiểm tra nội dung qua `SHA-256`; xử lý được file không đổi, file sửa, file di chuyển/đổi tên, file copy trùng ở 2 thư mục, file bị xóa. | Quét lại thư mục 10.000 file không đổi hoàn tất trong vài giây; file copy trùng nội dung không chạy OCR lại lần 2; file di chuyển vẫn giữ thông tin đã duyệt tay. |
| **FR-11** | Không sửa đổi PDF gốc | Mọi thao tác đọc PDF, tính hash, render trang chỉ mở ở chế độ read-only (`rb`). Không nhúng bookmark, không ghi XMP, không chỉnh sửa file nguồn. | Kiểm tra `SHA-256` và `mtime` của file PDF gốc trước và sau khi quét hoàn toàn giống nhau 100%. |
| **FR-12** | Chạy offline, không gửi hồ sơ ra dịch vụ AI bên ngoài | Đóng gói kèm mô hình/ngôn ngữ OCR cục bộ (`vie.traineddata`, từ điển) trong bộ cài; không thực hiện bất kỳ kết nối mạng ra ngoài khi quét/OCR/trích xuất. | Ngắt kết nối Internet hoàn toàn, toàn bộ tính năng (quét, OCR, trích xuất, tìm kiếm, thống kê, xuất Excel) hoạt động bình thường. |
| **FR-13** | Đóng gói thành EXE Windows | Build bản phân phối Windows (`PyInstaller --onedir` + `Inno Setup` installer) chứa trọn Python runtime, Qt DLLs, `pypdfium2`, OpenCV, Tesseract OCR + dữ liệu tiếng Việt; kiểm tra và ghi nhận đầy đủ License thư viện trước khi phát hành. | Cài đặt và chạy thành công trên máy Windows 10/11 64-bit sạch chưa cài Python hay Tesseract; tuân thủ đầy đủ License mã nguồn mở. |

### 1.2. Yêu cầu phi chức năng (NFR)
* **Hiệu năng & Khả năng mở rộng:**
  * Bảng danh mục hỗ trợ hiển thị trơn tru 10.000–50.000+ dòng bằng Model/View của Qt (phân trang hoặc truy vấn theo lô *lazy loading*), tránh nạp toàn bộ text các trang vào RAM.
  * Hàng đợi xử lý hỗ trợ tạm dừng (*Pause*), tiếp tục (*Resume*), hủy (*Cancel*) và giới hạn số tiến trình OCR để không chiếm 100% CPU gây lag các phần mềm văn phòng khác (Word, Excel, AutoCAD).
* **Tương thích Google Drive for Desktop trên Windows:**
  * Google Drive for Desktop có 2 chế độ: **Mirror files** (lưu bản sao vật lý trên ổ cứng) và **Stream files** (ổ đĩa ảo `G:\My Drive\...`, file chưa mở có thể chỉ là placeholder trên cloud).
  * Hệ thống phải phân loại rõ 5 trạng thái file: `READY` (sẵn sàng đọc), `SYNCING` (đang đồng bộ), `ONLINE_ONLY` (chỉ có trên cloud, chưa tải về máy), `LOCKED` (đang bị khóa/không thể truy cập), `ERROR` (lỗi thực sự).
  * **Nguyên tắc xử lý:** Không coi `ONLINE_ONLY` là PDF lỗi; không tự động tải hàng loạt file `ONLINE_ONLY` gây nghẽn băng thông và đầy ổ đĩa; ghi nhận trạng thái file để cho phép người dùng quét lại khi file chuyển sang `READY`; giữ cơ chế debounce khoảng 3–5 giây và kiểm tra file readiness trước khi xử lý.
* **Độ tin cậy & Khả năng khôi phục:**
  * Nếu ứng dụng bị tắt đột ngột giữa phiên quét 500 file scan, lần mở lại chỉ tiếp tục các file chưa xử lý/chưa hoàn tất nhờ lưu trạng thái từng bước vào SQLite.
* **Khả năng bảo trì & Mở rộng:**
  * Thiết kế tách lớp theo **Clean/Layered Architecture**, giao tiếp qua `Protocol`/Interface (`IPdfEngine`, `IOcrEngine`, `IMetadataExtractor`, `IDocumentRepository`, `IExcelExporter`) để dễ thay thế PDF Engine hoặc nâng cấp OCR Engine mà không phải sửa UI hay tầng CSDL.

### 1.3. Quy định đặc biệt đối với trường "Kính gửi"
* **Phạm vi trích xuất:** **Chỉ trích xuất phần `"Kính gửi"` ở đầu văn bản; tuyệt đối không trích xuất phần `"Nơi nhận"` ở cuối văn bản.**
  * *Ví dụ được trích xuất:* `Kính gửi: - Bộ Xây dựng; - Ban Quản lý dự án Đường sắt; - Các đơn vị liên quan.`
  * *Ví dụ bị loại trừ:* `Nơi nhận: - Như trên; - Bộ trưởng (để báo cáo); - Lưu: VT, ĐS.`
* **Nguyên tắc bảo toàn nguyên văn:** Trích xuất đầy đủ phần `Kính gửi`, giữ nguyên tên cơ quan/đơn vị/cá nhân, giữ nguyên thứ tự, giữ nguyên nội dung gốc và các ghi chú kèm theo nếu có; **không tự suy diễn, không tự sửa tên cơ quan/đơn vị**. Trong phiên bản đầu, ưu tiên lưu nguyên văn nội dung `Kính gửi`, chưa tự động tách nhỏ thành từng cơ quan/đơn vị nếu có nguy cơ làm mất thông tin.
* **Xử lý trường hợp biên & Kiểm soát chất lượng:** Nếu có nhiều đối tượng `Kính gửi` phải giữ đầy đủ; nếu văn bản không có mục `Kính gửi` thì để trống; nếu nhận diện không đầy đủ hoặc độ tin cậy thấp thì đánh dấu cần kiểm tra (`LOW_RECIPIENTS_CONFIDENCE`).
* **Lưu trữ, Tìm kiếm & Xuất dữ liệu:** Hỗ trợ sửa thủ công, áp dụng **Field Locking**, lưu song song giá trị nhận dạng ban đầu và giá trị người dùng chỉnh sửa, lưu trang PDF nguồn và `confidence_score`; lập chỉ mục tìm kiếm toàn văn (`FTS5`); hiển thị trên Danh mục văn bản và xuất ra Excel (Wrap Text, không cắt bỏ nội dung).

### 1.4. Yêu cầu truy vết nguồn trích xuất (Traceability)
* Đối với từng trường thông tin trích xuất, khi xác định được phải lưu kèm: **giá trị nhận dạng ban đầu**, **giá trị do người dùng chỉnh sửa**, **trang PDF nguồn**, **bounding box** (tọa độ khung chữ nếu có), **confidence score**, **phương pháp nhận dạng** (`LAYOUT_ZONE`, `REGEX`, `DICTIONARY`, ...), và **nguồn văn bản** (`PDF_TEXT` hoặc `OCR`).
* Cho phép người dùng trên giao diện (Danh mục văn bản & Hàng đợi Cần kiểm tra) bấm vào một trường để mở khung xem trước PDF tại **đúng trang nguồn** phục vụ đối chiếu nhanh.

---

## 2. Kiến trúc phần mềm

### 2.1. Mô hình kiến trúc: Layered + Modular Pipeline Architecture

Hệ thống áp dụng kiến trúc **4 tầng phân lớp một chiều** kết hợp **Pipeline xử lý tài liệu** ở tầng nghiệp vụ/hạ tầng:

1. **Presentation Layer (`ui/`)**: Giao diện PySide6, Qt Item Models, Signals/Slots, điều phối hiển thị PDF Preview (mở đúng trang nguồn theo Traceability) và tác vụ nền qua Worker. Không chứa SQL hay logic regex trích xuất.
2. **Application Layer (`application/`)**: Các Service điều phối Use-Case (*ScanService, WatchService, ExtractionOrchestrator, ReviewService, SearchService, StatsService, ExportService, JobManager*). Quản lý luồng công việc, giao dịch và phát tín hiệu tiến độ lên UI.
3. **Domain Layer (`domain/`)**: Thực thể nghiệp vụ (`DocumentRecord`, `FieldTrace`, `ExtractionResult`, `Project`, `WatchedFolder`), Enum trạng thái (`FileSyncState`, `ReviewStatus`, `TextSource`, ...), Interface/Protocol (`IPdfEngine`, `IOcrEngine`, `IMetadataExtractor`, `IDocumentRepository`, `IFolderRepository`, `IFileWatcher`, `IExcelExporter`), bộ quy tắc chấm điểm tin cậy (*Confidence Scoring*) và kiểm tra hợp lệ (*Validation Rules*). Không phụ thuộc thư viện UI hay DB cụ thể.
4. **Infrastructure Layer (`infrastructure/`)**: Cài đặt chi tiết cho SQLite WAL + FTS5 (Single-Writer), `IPdfEngine` (`pypdfium2` mặc định, `PyMuPDF` tùy chọn), OpenCV + Tesseract/ONNX OCR, hệ thống Parser văn bản hành chính Việt Nam (bao gồm trích xuất `Kính gửi` độc lập với `Nơi nhận`), Watchdog theo dõi thư mục Windows/Google Drive, OpenPyXL xuất Excel.

### 2.2. Sơ đồ kiến trúc tổng thể

```mermaid
flowchart TB
    subgraph UI["Tầng Giao diện (PySide6 - Tiếng Việt)"]
        MW["Cửa sổ chính & Điều hướng (6 Màn hình + Cài đặt)"]
        Models["Qt Models & Workers (Signals/Slots)"]
        Preview["Trình xem trước PDF (Mở đúng trang nguồn) & Sửa nhanh"]
    end

    subgraph App["Tầng Ứng dụng (Application Services)"]
        ScanSvc["ScanService & WatchService"]
        JobMgr["JobManager (Hàng đợi ưu tiên, Pause/Resume)"]
        DocSvc["DocumentService & ReviewService (Field Locking)"]
        SearchStats["SearchService & StatsService"]
        ExportSvc["ExportService"]
    end

    subgraph Domain["Tầng Nghiệp vụ (Domain Core)"]
        Entities["Entities & Enums (Document, FieldTrace, FileSyncState)"]
        Rules["Confidence Scorer & Cross-Validation Rules"]
        Interfaces["Protocols (IPdfEngine, IOcrEngine, Repositories, Exporter)"]
    end

    subgraph Infra["Tầng Hạ tầng (Infrastructure)"]
        Watcher["Scanner & Google Drive Watcher (READY/SYNCING/ONLINE_ONLY/LOCKED/ERROR)"]
        PdfReader["IPdfEngine (pypdfium2 mặc định / PyMuPDF tùy chọn) + TextQuality"]
        OcrPool["OCR Process Pool (OpenCV Preprocessor + Tesseract/ONNX)"]
        Extractor["VN Admin Metadata Pipeline (7+ trường, Kính gửi, Traceability)"]
        DB["SQLite WAL + FTS5 + Single-Writer (Repositories + Migrations)"]
        Excel["OpenPyXL Exporter (15 cột, Wrap Text, Hyperlinks)"]
    end

    UI --> App
    App --> Domain
    Infra -.->|"Triển khai"| Interfaces
    App --> Infra
    Watcher -->|"File READY"| JobMgr
    JobMgr --> PdfReader
    PdfReader -->|"Text sạch"| Extractor
    PdfReader -->|"Scan / Font lỗi"| OcrPool
    OcrPool --> Extractor
    Extractor --> Rules
    Rules --> DB
    ExportSvc --> Excel
```

### 2.3. Luồng xử lý Ingestion Pipeline (End-to-End)

Mỗi file PDF đi qua đường ống xử lý chuẩn hóa, đảm bảo **không xử lý trùng**, **tôn trọng trạng thái Google Drive** và **tự động phân luồng Text/OCR**:

```mermaid
flowchart LR
    A["Phát hiện file (Quét / Watchdog)"] --> B["Debounce 3-5s & Phân loại FileSyncState"]
    B -->|"ONLINE_ONLY"| Z0["Ghi nhận ONLINE_ONLY (Không tải, không báo lỗi)"]
    B -->|"SYNCING / LOCKED"| Z0b["Đợi / Retry có kiểm soát"]
    B -->|"READY"| C{"Kiểm tra Fingerprint (path, size, mtime)"}
    C -->|"Không đổi"| Z1["Bỏ qua (Skip)"]
    C -->|"Mới hoặc Đổi"| D["Tính SHA-256 (đọc read-only)"]
    D --> E{"So khớp SHA-256 trong DB"}
    E -->|"Path cũ mất + Trùng hash"| Z2["Cập nhật MOVE (Giữ metadata & locked fields)"]
    E -->|"Bản gốc còn + Trùng hash"| Z3["Đánh dấu Trùng nội dung (Tái sử dụng text/OCR)"]
    E -->|"Nội dung mới"| F["IPdfEngine Inspector & TextQualityChecker"]
    F -->|"Native Text đạt chuẩn"| G["Trích xuất Text + Tọa độ (pypdfium2)"]
    F -->|"Scan hoặc Font lỗi"| H["Render ảnh 300 DPI + OpenCV Preprocess + OCR Pool"]
    G --> I["Layout-Aware Extractor (Số, Ngày, Kính gửi, Người ký, ...) + Trace"]
    H --> I
    I --> J["Confidence Scorer & Cross-Validator"]
    J --> K["Bảo toàn Field Locking + Single-Writer SQLite & FTS5"]
    K --> L["Phát Signal cập nhật UI / Review Queue"]
```

### 2.4. Chiến lược Đa luồng, Đa tiến trình & Đồng bộ SQLite trên Windows

1. **Main Thread (UI Thread):** Chỉ chạy vòng lặp sự kiện Qt (`QApplication.exec()`). Tuyệt đối không thực hiện quét thư mục, tính SHA-256, đọc PDF lớn, OCR hay ghi file Excel trên luồng này.
2. **File Discovery & Watchdog Thread (`QThread`):** Quét cây thư mục và nhận sự kiện từ `watchdog` (`ReadDirectoryChangesW`). Có bộ đệm *Debounce* (3–5 giây) để gom các sự kiện liên tiếp khi Google Drive đang đồng bộ file xuống đĩa.
3. **Worker Pool đa tiến trình cho OCR (`ProcessPoolExecutor`):**
   * OCR và xử lý ảnh OpenCV là tác vụ nặng CPU; dùng tiến trình riêng giúp vượt qua giới hạn GIL của Python và tận dụng đa nhân.
   * Số worker mặc định: `max(1, min(4, os.cpu_count() - 2))` (có thể tùy chỉnh trong Cài đặt) để chừa tài nguyên cho Windows và người dùng làm việc song song.
   * Trong bản đóng gói PyInstaller trên Windows, bắt buộc gọi `multiprocessing.freeze_support()` ngay đầu `main()` để tránh lỗi sinh vô hạn tiến trình con (*fork bomb*).
4. **Thread Pool nhẹ (`QThreadPool`):** Dùng cho truy vấn tìm kiếm FTS5, tải trang PDF Preview ở panel chi tiết, thống kê dashboard và xuất file Excel.
5. **Single-Writer Pattern cho SQLite:** Các worker OCR chỉ trả về `ExtractionResult` trong RAM; một dịch vụ điều phối (hoặc lớp repository có `Lock` kết hợp `PRAGMA journal_mode=WAL` và `busy_timeout=5000`) thực hiện ghi tuần tự theo transaction vào SQLite để triệt tiêu hoàn toàn lỗi `database is locked`.

---

## 3. Cấu trúc thư mục và các module

### 3.1. Cây thư mục dự án đề xuất (`src-layout`)

```text
PDF_Document_Manager/
├── PROJECT_PLAN.md                 # Tài liệu kế hoạch kiến trúc & triển khai
├── README.md                       # Hướng dẫn cài đặt môi trường dev, chạy & đóng gói
├── pyproject.toml                  # Khai báo dependencies, ruff, mypy, pytest, metadata
├── .gitignore
│
├── resources/                      # Tài nguyên tĩnh (đóng gói kèm EXE)
│   ├── icons/                      # Icon ứng dụng (.ico), biểu tượng sidebar (.svg/.png)
│   ├── qss/                        # Qt StyleSheet giao diện sáng/tối chuyên nghiệp
│   ├── dictionaries/               # Từ điển mặc định (JSON/YAML)
│   │   ├── doc_types_nd30.json     # Danh mục 29 loại VB hành chính theo NĐ 30/2020
│   │   ├── common_issuers.json     # Cơ quan ban hành chuẩn & biến thể viết tắt
│   │   ├── signer_titles.json      # Chức danh ký (KT., TL., TM., Q., Chủ tịch, Giám đốc...)
│   │   └── stop_headers.json       # Quốc hiệu, tiêu ngữ loại trừ khi bắt cơ quan
│   └── tesseract/                  # (Chỉ đặt khi build EXE) Binary Tesseract + tessdata/vie.traineddata
│
├── src/
│   └── pdf_doc_manager/
│       ├── __init__.py
│       ├── app.py                  # Điểm khởi động ứng dụng, freeze_support, DI container nhẹ
│       ├── config.py               # Quản lý đường dẫn AppData/Portable & cấu hình runtime
│       ├── constants.py            # Hằng số toàn cục, ngưỡng mặc định, mã lỗi
│       ├── logging_setup.py        # Cấu hình log xoay vòng an toàn (không lộ nội dung nhạy cảm)
│       │
│       ├── domain/                 # Tầng nghiệp vụ thuần túy (Pure Python)
│       │   ├── __init__.py
│       │   ├── enums.py            # FileSyncState, PdfType, ReviewStatus, TextSource, AuditActionType...
│       │   ├── models.py           # Dataclasses: DocumentRecord, FieldTrace, BoundingBox, Project...
│       │   ├── interfaces.py       # Protocol: IPdfEngine, IOcrEngine, IMetadataExtractor, IDocumentRepository...
│       │   ├── confidence.py       # Tính điểm tin cậy từng trường & điểm tổng hợp có trọng số
│       │   └── validation.py       # Quy tắc kiểm tra chéo (ngày tương lai, thiếu số VB, trùng số VB)
│       │
│       ├── infrastructure/         # Tầng hạ tầng & tích hợp thư viện ngoài
│       │   ├── __init__.py
│       │   ├── db/
│       │   │   ├── connection.py   # SQLite connection factory (WAL, Single-Writer, FTS5, Integrity)
│       │   │   ├── migrator.py     # Chạy script SQL theo phiên bản schema_migrations
│       │   │   ├── migrations/
│       │   │   │   └── 001_initial_schema.sql
│       │   │   └── repositories/
│       │   │       ├── document_repo.py   # CRUD, Field Locking, Traceability, đồng bộ FTS5
│       │   │       ├── folder_repo.py     # Quản lý thư mục quét & thống kê theo thư mục
│       │   │       ├── project_repo.py    # Dự án & project_aliases
│       │   │       ├── issuer_repo.py     # Từ điển cơ quan ban hành chuẩn hóa
│       │   │       ├── job_repo.py        # Lịch sử scan_jobs & scan_job_items
│       │   │       ├── audit_repo.py      # Ghi document_audit_logs
│       │   │       └── settings_repo.py   # Lưu/đọc app_settings
│       │   │
│       │   ├── pdf/
│       │   │   ├── pypdfium2_engine.py # Cài đặt mặc định IPdfEngine dùng pypdfium2
│       │   │   ├── pymupdf_engine.py   # Cài đặt tùy chọn IPdfEngine dùng PyMuPDF (nếu cần)
│       │   │   └── text_quality.py     # Phát hiện text lỗi font (TCVN3/VNI/CMap hỏng) vs text sạch
│       │   │
│       │   ├── ocr/
│       │   │   ├── base.py         # Lớp nền & kết quả OCR (text + word confidences + bbox)
│       │   │   ├── preprocessor.py # OpenCV: xoay hướng, deskew, khử dấu đỏ HSV, khử nhiễu, nhị phân
│       │   │   ├── tesseract_engine.py # Adapter gọi Tesseract 5 offline có timeout & quản lý RAM
│       │   │   ├── rapidocr_engine.py  # (Mở rộng Phase sau) Adapter ONNX/RapidOCR/VietOCR
│       │   │   └── manager.py      # Chọn engine khả dụng, kiểm tra tessdata tiếng Việt
│       │   │
│       │   ├── extraction/         # Bộ trích xuất văn bản hành chính Việt Nam
│       │   │   ├── normalizer.py   # Chuẩn hóa Unicode NFC, bỏ dấu tìm kiếm, sửa lỗi OCR cơ bản
│       │   │   ├── layout_zones.py # Phân vùng Header Trái/Phải, Tiêu đề, Kính gửi, Thân, Chân trang
│       │   │   ├── doc_type_classifier.py # Nhận diện loại VB (Quyết định, Công văn, Tờ trình, HĐ...)
│       │   │   ├── doc_number_parser.py   # Bắt số & ký hiệu VB (VD: 123/QĐ-UBND, 45/CV-BQLDA)
│       │   │   ├── date_parser.py         # Bắt ngày ban hành tiếng Việt & chuẩn hóa ISO
│       │   │   ├── issuer_parser.py       # Bắt cơ quan ban hành + so khớp mờ từ điển
│       │   │   ├── recipients_parser.py   # Bắt nguyên văn phần "Kính gửi" đầu VB (loại trừ "Nơi nhận")
│       │   │   ├── signer_parser.py       # Bắt chức vụ & họ tên người ký ở cuối văn bản chính
│       │   │   ├── summary_parser.py      # Bắt trích yếu (dưới tên loại VB hoặc sau "V/v:")
│       │   │   ├── project_matcher.py     # Khớp dự án theo đường dẫn thư mục, mã DA & nội dung
│       │   │   └── pipeline.py            # Ghép các parser + tạo FieldTrace + kiểm tra đa VB
│       │   │
│       │   ├── watcher/
│       │   │   ├── win_fs_utils.py # Kiểm tra thuộc tính Windows/Google Drive (5 trạng thái sync)
│       │   │   ├── file_readiness.py # Kiểm tra file hết lock, kích thước ổn định trước khi đọc
│       │   │   ├── fingerprint.py  # Fast fingerprint & tính SHA-256 đọc từng khối (chunked)
│       │   │   ├── scanner.py      # Quét đệ quy có lọc đuôi & exclude patterns
│       │   │   └── drive_watcher.py # Watchdog monitor + Debounce 3-5s cho Windows
│       │   │
│       │   └── export/
│       │       ├── hyperlink_builder.py # Tạo đường dẫn file:/// hoặc tương đối an toàn cho Excel
│       │       └── excel_exporter.py    # Xuất 15 cột chuẩn, Wrap Text, hyperlink PDF & folder
│       │
│       ├── application/            # Tầng điều phối Use-case
│       │   ├── __init__.py
│       │   ├── job_manager.py      # Hàng đợi ưu tiên, điều phối ProcessPool OCR, Pause/Resume/Cancel
│       │   ├── scan_service.py     # Điều phối Incremental Scan, chống trùng, Move detection
│       │   ├── watch_service.py    # Vòng đời bật/tắt theo dõi realtime các thư mục
│       │   ├── document_service.py # Truy vấn danh mục, cập nhật chi tiết, re-OCR 1 file
│       │   ├── review_service.py   # Nghiệp vụ duyệt, Field Locking, khôi phục gốc, học alias mới
│       │   ├── search_service.py   # Phân tích truy vấn có dấu/không dấu (kể cả Kính gửi), FTS5
│       │   ├── stats_service.py    # Tổng hợp số liệu Dashboard & màn hình Thống kê
│       │   └── export_service.py   # Lọc dữ liệu & xuất Excel theo cấu hình người dùng
│       │
│       └── ui/                     # Tầng giao diện PySide6 (100% tiếng Việt)
│           ├── __init__.py
│           ├── main_window.py      # Khung cửa sổ chính: Sidebar, Topbar, StackedWidget, StatusBar
│           ├── theme.py            # Bảng màu, font Segoe UI, badge mức tin cậy
│           ├── workers/            # QRunnable / QThread cầu nối Signals/Slots với Services
│           ├── models/             # QAbstractTableModel cho danh mục & hàng đợi kiểm tra
│           ├── widgets/
│           │   ├── pdf_preview.py  # Widget xem trang PDF (zoom, xoay, chuyển trang, mở ngoài)
│           │   ├── confidence_badge.py # Huy hiệu Xanh/Vàng/Đỏ hiển thị độ tin cậy
│           │   ├── filter_bar.py   # Thanh lọc đa tiêu chí tái sử dụng
│           │   └── status_pill.py  # Thanh tiến trình quét/OCR nhỏ gọn trên Topbar
│           └── views/
│               ├── dashboard_view.py    # Màn hình 1: Tổng quan & KPI
│               ├── documents_view.py    # Màn hình 2: Danh mục văn bản + Panel chi tiết
│               ├── search_view.py       # Màn hình 3: Tìm kiếm toàn văn & trích đoạn
│               ├── stats_view.py        # Màn hình 4: Thống kê & Biểu đồ
│               ├── folders_view.py      # Màn hình 5: Quản lý thư mục quét & log Drive
│               ├── review_queue_view.py # Màn hình 6: Danh sách văn bản cần kiểm tra
│               ├── export_dialog.py     # Hộp thoại tùy chọn xuất Excel
│               └── settings_dialog.py   # Cài đặt hệ thống, từ điển Dự án & Cơ quan
│
├── tests/
│   ├── unit/                       # Test các parser, confidence, validation, fingerprint, excel link
│   ├── integration/                # Test SQLite FTS5, incremental scan, move/dedup, OCR pipeline
│   └── fixtures/                   # Mẫu text & PDF giả lập các dạng văn bản hành chính VN
│
└── packaging/
    ├── pyinstaller.spec            # Cấu hình gom PySide6, resources, tesseract, hiddenimports
    ├── installer.iss               # Script Inno Setup tạo bộ cài đặt Windows (.exe)
    └── build_windows.ps1           # Script tự động test -> build PyInstaller -> build Installer
```

### 3.2. Nguyên tắc phụ thuộc giữa các module
* `domain` **không được import** từ `infrastructure`, `application` hay `ui`.
* `infrastructure` chỉ được import từ `domain` (để triển khai Interface và dùng Model) và các thư viện bên ngoài; **không được import** `ui` hay `application`.
* `application` điều phối `domain` và `infrastructure`; **không được import** trực tiếp widget của PySide6 (giao tiếp ngược lên UI qua callback hoặc Qt Signal wrapper ở `ui/workers`).
* `ui` chỉ gọi `application` Services và đọc `domain` Models/Enums; không viết câu lệnh SQL hay logic xử lý PDF trực tiếp trong View.

---

## 4. Thư viện cần dùng

| Nhóm chức năng | Thư viện đề xuất | Vai trò trong hệ thống | Lý do chọn & Ghi chú Windows / Offline / Đóng gói | Giấy phép |
|---|---|---|---|---|
| **Giao diện Desktop** | `PySide6` (>=6.6) | Xây dựng toàn bộ giao diện Windows, bảng dữ liệu lớn, dialog, đa luồng Qt | Thư viện Qt6 chính thức, hỗ trợ High-DPI tốt trên Windows 10/11, `QTableView` xử lý hàng chục nghìn dòng mượt mà, đóng gói tốt với PyInstaller. | LGPL v3 |
| **Biểu đồ thống kê** | `matplotlib` (backend `QtAgg`) | Vẽ biểu đồ cột/tròn/đường cho Dashboard và màn hình Thống kê | Nhẹ, ổn định, kiểm soát tốt font tiếng Việt (`Segoe UI`) và có thể xuất ảnh để chèn vào báo cáo khi cần. *(Có thể dùng `PySide6-Addons` QtCharts nếu muốn thuần Qt).* | PSF / BSD-like |
| **Đọc & Render PDF** | `pypdfium2` *(Mặc định qua `IPdfEngine`)*; `PyMuPDF` *(Tùy chọn)* | Đọc text kèm tọa độ khung chữ, đọc metadata, render trang thành ảnh cho OCR và PDF Preview | **Ưu tiên `pypdfium2` làm PDF Engine mặc định** nhờ tốc độ render/đọc PDFium cao, **không cần Poppler rời** và giấy phép thân thiện thương mại (Apache-2.0 / BSD-3-Clause). Thiết kế qua interface `IPdfEngine` để dễ thay thế hoặc bật `PyMuPDF` (`fitz`) làm tùy chọn bổ sung nếu thực sự cần. | Apache-2.0 / BSD-3-Clause *(PyMuPDF: AGPL v3)* |
| **Tiền xử lý ảnh OCR** | `opencv-python-headless`, `numpy`, `Pillow` | Xoay thẳng trang nghiêng (*deskew*), tách/khử dấu đỏ, lọc nhiễu, tăng nét, nhị phân hóa ảnh trước OCR | Bản `headless` tránh xung đột DLL GUI với PySide6 trên Windows và giảm dung lượng bộ cài. | Apache 2.0 / MIT |
| **OCR Tiếng Việt Offline** | **Tesseract OCR 5** (`pytesseract` hoặc gọi subprocess kiểm soát trực tiếp) + gói `vie.traineddata` (`tessdata_best`) | Engine OCR mặc định trong giai đoạn MVP | Chạy CPU ổn định, dung lượng gọn (~40–80MB khi bundle), nhận diện tiếng Việt khá tốt sau bước tiền xử lý ảnh. Thiết kế qua `IOcrEngine` để giai đoạn sau dễ lắp thêm `rapidocr-onnxruntime` / `VietOCR ONNX` cho các máy cần độ chính xác cao hơn trên ảnh mờ/bảng biểu. | Apache 2.0 |
| **Xử lý văn bản & So khớp mờ** | `regex`, `rapidfuzz`, `unicodedata` (built-in) | Regex hỗ trợ Unicode nâng cao cho tiếng Việt; so khớp mờ tên cơ quan/dự án bất chấp lỗi OCR 1–2 ký tự | `rapidfuzz` viết bằng C++, nhanh gấp nhiều lần thư viện thuần Python; không dùng mạng. | MIT / PSF |
| **Cơ sở dữ liệu** | `sqlite3` (built-in Python) | Lưu trữ dữ liệu quan hệ + tìm kiếm toàn văn `FTS5` | Không cần cài DB server, dữ liệu nằm gọn trong 1 file, Python chuẩn trên Windows biên dịch sẵn FTS5. Không dùng ORM nặng để tận dụng tối đa FTS5 và kiểm soát transaction WAL. | Public Domain / PSF |
| **Theo dõi thư mục** | `watchdog` | Theo dõi thay đổi thư mục real-time trên Windows | Sử dụng API gốc `ReadDirectoryChangesW` của Windows, tiêu tốn ít CPU khi idle. | Apache 2.0 |
| **Xuất Excel** | `openpyxl` | Tạo file `.xlsx` đa sheet, định dạng màu sắc, freeze pane, auto-filter, hyperlink mở PDF | Thuần Python, dễ đóng gói, hỗ trợ đầy đủ hyperlink và styling trên Excel Windows. | MIT |
| **Cấu hình & Logging** | `pydantic` (>=2.0), `loguru` | Validate dữ liệu cấu hình/từ điển; ghi log xoay vòng file | Giúp phát hiện sớm lỗi cấu hình sai; log xoay vòng tránh phình ổ đĩa người dùng. | MIT |
| **Kiểm thử & Chất lượng code** | `pytest`, `pytest-qt`, `ruff`, `mypy` | Unit test, test giao diện Qt, kiểm tra lint & type safety | Chạy tự động trong quá trình phát triển, không đóng gói vào bản phát hành cuối. | MIT |
| **Đóng gói Windows** | `PyInstaller` (`--onedir`) + `Inno Setup` | Đóng gói thành thư mục thực thi `.exe` và bộ cài đặt `Setup.exe` | `--onedir` khởi động nhanh hơn `--onefile` (không phải giải nén hàng trăm MB vào `Temp` mỗi lần mở app) và tương thích tốt hơn với Windows Defender. | GPL (ngoại lệ cho app) / Inno License |

> [!IMPORTANT]
> **Kiểm tra License trước đóng gói/phát hành:** Trước khi build bản phân phối hoặc phát hành rộng rãi, bắt buộc rà soát lại danh sách giấy phép của toàn bộ package cài thực tế (dùng `pip-licenses` hoặc bảng kiểm soát thủ công). Với PDF Engine mặc định `pypdfium2` (Apache-2.0 / BSD-3-Clause), dự án tránh được ràng buộc copyleft của `PyMuPDF` (AGPL v3); nếu người dùng chọn bật `PyMuPDF` tùy chọn phải ghi rõ nghĩa vụ giấy phép tương ứng.

---

## 5. Thiết kế Database (SQLite)

### 5.1. Cấu hình kết nối tối ưu cho Windows Desktop
Mỗi kết nối SQLite khi mở phải thực thi ngay các `PRAGMA` sau:
* `PRAGMA journal_mode = WAL;` — cho phép luồng UI đọc dữ liệu song song trong lúc worker nền đang ghi kết quả quét.
* `PRAGMA synchronous = NORMAL;` — cân bằng tối ưu giữa tốc độ ghi hàng loạt và độ an toàn dữ liệu ở chế độ WAL.
* `PRAGMA foreign_keys = ON;` — đảm bảo toàn vẹn khóa ngoại.
* `PRAGMA busy_timeout = 5000;` — tự chờ tối đa 5 giây nếu có tranh chấp khóa ngắn thay vì báo lỗi ngay.
* `PRAGMA temp_store = MEMORY;` — tăng tốc truy vấn sắp xếp/thống kê lớn.

### 5.2. Sơ đồ quan hệ thực thể (ERD)

```mermaid
erDiagram
    PROJECTS ||--o{ PROJECT_ALIASES : "co_nhieu"
    PROJECTS ||--o{ WATCHED_FOLDERS : "mac_dinh_cho"
    PROJECTS ||--o{ DOCUMENTS : "lien_quan"
    WATCHED_FOLDERS ||--o{ DOCUMENTS : "chua"
    ISSUERS ||--o{ DOCUMENTS : "ban_hanh"
    DOCUMENTS ||--o{ DOCUMENT_PAGES : "gom_cac_trang"
    DOCUMENTS ||--o{ DOCUMENT_AUDIT_LOGS : "lich_su_sua"
    DOCUMENTS ||--o| DOCUMENTS : "ban_sao_cua"
    SCAN_JOBS ||--o{ SCAN_JOB_ITEMS : "chi_tiet"
    WATCHED_FOLDERS ||--o{ SCAN_JOBS : "pham_vi"

    PROJECTS {
        int id PK
        string code UK
        string name
        string status
    }
    WATCHED_FOLDERS {
        int id PK
        string path UK
        int default_project_id FK
        bool is_google_drive
        bool watch_realtime
        bool is_active
    }
    DOCUMENTS {
        int id PK
        string file_path UK
        int folder_id FK
        string sha256
        int duplicate_of_doc_id FK
        string file_sync_state
        string pdf_type
        string pdf_engine
        string doc_number
        string issue_date
        string issuer_name
        string doc_type
        string signer_name
        string summary
        string recipients_to
        int project_id FK
        string document_group
        float overall_confidence
        string review_status
    }
    DOCUMENT_FIELD_TRACES {
        int id PK
        int document_id FK
        string field_name
        string raw_extracted_value
        string user_edited_value
        int source_page
        float confidence_score
        string text_source
        bool is_locked
    }
    DOCUMENT_PAGES {
        int id PK
        int document_id FK
        int page_number
        string extraction_method
        text raw_text
    }
```

### 5.3. Thiết kế chi tiết các bảng

1. **`watched_folders`** — Danh sách thư mục nguồn được người dùng chọn:
   * `id` (`INTEGER PRIMARY KEY`), `path` (`TEXT UNIQUE NOT NULL` — lưu đường dẫn chuẩn hóa Windows), `display_name` (`TEXT`), `default_project_id` (`INTEGER FK -> projects.id NULLABLE`), `is_active` (`INTEGER DEFAULT 1`), `watch_realtime` (`INTEGER DEFAULT 1`), `is_google_drive` (`INTEGER DEFAULT 0`), `google_drive_mode` (`TEXT DEFAULT 'UNKNOWN'` — `MIRROR|STREAM|UNKNOWN`), `exclude_patterns_json` (`TEXT`), `last_scanned_at` (`TEXT`), `created_at` (`TEXT`).

2. **`projects`** — Danh mục dự án quản lý:
   * `id` (`INTEGER PRIMARY KEY`), `code` (`TEXT UNIQUE NOT NULL`, VD: `DA-2026-01`), `name` (`TEXT NOT NULL`), `description` (`TEXT`), `status` (`TEXT DEFAULT 'ACTIVE'` — `ACTIVE|COMPLETED|ARCHIVED`), `color_hex` (`TEXT`), `created_at` (`TEXT`), `updated_at` (`TEXT`).

3. **`project_aliases`** — Từ khóa/tên viết tắt để tự nhận diện dự án từ đường dẫn hoặc nội dung văn bản:
   * `id` (`INTEGER PRIMARY KEY`), `project_id` (`INTEGER NOT NULL FK -> projects.id ON DELETE CASCADE`), `alias_text` (`TEXT NOT NULL`), `alias_normalized` (`TEXT NOT NULL`), `match_source` (`TEXT DEFAULT 'BOTH'` — `PATH|CONTENT|BOTH`), `priority` (`INTEGER DEFAULT 10`).

4. **`issuers`** — Từ điển cơ quan ban hành chuẩn hóa (chống phân mảnh tên như `"UBND TP Hà Nội"` vs `"Ủy ban nhân dân thành phố Hà Nội"`):
   * `id` (`INTEGER PRIMARY KEY`), `canonical_name` (`TEXT UNIQUE NOT NULL`), `short_name` (`TEXT`), `aliases_json` (`TEXT NOT NULL DEFAULT '[]'`), `created_at` (`TEXT`).

5. **`documents`** — Bảng trung tâm lưu hồ sơ văn bản & trạng thái file:
   * **Định danh & Theo dõi file:** `id` (`INTEGER PRIMARY KEY`), `folder_id` (`INTEGER NOT NULL FK -> watched_folders.id`), `file_path` (`TEXT UNIQUE NOT NULL`), `folder_path` (`TEXT NOT NULL`), `relative_path` (`TEXT NOT NULL`), `file_name` (`TEXT NOT NULL`), `file_size` (`INTEGER NOT NULL`), `mtime_ns` (`INTEGER NOT NULL`), `sha256` (`TEXT NOT NULL`), `is_duplicate_content` (`INTEGER DEFAULT 0`), `duplicate_of_doc_id` (`INTEGER FK -> documents.id NULLABLE`), `file_sync_state` (`TEXT NOT NULL DEFAULT 'READY'` — `READY|SYNCING|ONLINE_ONLY|LOCKED|ERROR|MISSING`), `file_modified_at` (`TEXT`).
   * **Đặc tính kỹ thuật PDF:** `page_count` (`INTEGER DEFAULT 0`), `pdf_type` (`TEXT` — `TEXT|SCANNED|HYBRID|ENCRYPTED|CORRUPTED`), `pdf_engine` (`TEXT` — `pypdfium2|pymupdf`), `ocr_engine` (`TEXT`), `ocr_pages_count` (`INTEGER DEFAULT 0`), `processing_ms` (`INTEGER`).
   * **Các trường nghiệp vụ hành chính trích xuất:**
     * `doc_number` (`TEXT` — nguyên gốc, VD: `125/QĐ-UBND`), `doc_number_normalized` (`TEXT` — chuẩn hóa viết hoa, bỏ khoảng trắng thừa để bắt trùng),
     * `issue_date` (`TEXT` — chuẩn ISO `YYYY-MM-DD` để sắp xếp/lọc), `issue_date_raw` (`TEXT` — chuỗi gốc đọc được),
     * `doc_type` (`TEXT` — chuẩn hóa theo danh mục NĐ 30/2020),
     * `issuer_name` (`TEXT`), `issuer_id` (`INTEGER FK -> issuers.id NULLABLE`),
     * `signer_name` (`TEXT`), `signer_title` (`TEXT`),
     * `summary` (`TEXT` — trích yếu nội dung),
     * `recipients_to` (`TEXT` — nguyên văn mục **Kính gửi** ở đầu văn bản, không lấy Nơi nhận),
     * `project_id` (`INTEGER FK -> projects.id NULLABLE`), `project_match_source` (`TEXT` — `FOLDER_DEFAULT|PATH_ALIAS|CONTENT_ALIAS|MANUAL`),
     * `document_group` (`TEXT` — nhóm hồ sơ, VD: Pháp lý, Thiết kế, Đấu thầu, Thanh quyết toán),
     * `keywords` (`TEXT` — danh sách từ khóa liên quan).
   * **Chất lượng & Kiểm duyệt:**
     * `overall_confidence` (`REAL DEFAULT 0.0`),
     * `field_confidences_json` (`TEXT NOT NULL DEFAULT '{}'`),
     * `locked_fields_json` (`TEXT NOT NULL DEFAULT '[]'` — danh sách tên cột đã được người dùng xác nhận/sửa tay),
     * `review_status` (`TEXT NOT NULL DEFAULT 'NEEDS_REVIEW'` — `AUTO_VERIFIED|NEEDS_REVIEW|HUMAN_VERIFIED|IGNORED|ERROR`),
     * `review_reasons_json` (`TEXT NOT NULL DEFAULT '[]'` — mã lý do cảnh báo),
     * `reviewed_at` (`TEXT`), `notes` (`TEXT`),
     * `first_seen_at` (`TEXT NOT NULL`), `last_scanned_at` (`TEXT NOT NULL`), `content_extracted_at` (`TEXT`), `updated_at` (`TEXT NOT NULL`).

6. **`document_pages`** — Nội dung text theo từng trang (phục vụ mở đúng trang khi tìm kiếm):
   * `id` (`INTEGER PRIMARY KEY`), `document_id` (`INTEGER NOT NULL FK -> documents.id ON DELETE CASCADE`), `page_number` (`INTEGER NOT NULL`), `extraction_method` (`TEXT NOT NULL` — `TEXT|OCR|SKIPPED`), `raw_text` (`TEXT`), `normalized_text` (`TEXT` — bỏ dấu tiếng Việt), `ocr_confidence` (`REAL`), `has_warning` (`INTEGER DEFAULT 0`), `UNIQUE(document_id, page_number)`.

7. **`document_field_traces`** — Truy vết nguồn & Khóa từng trường (*Traceability & Field Locking*):
   * `id` (`INTEGER PRIMARY KEY`), `document_id` (`INTEGER NOT NULL FK -> documents.id ON DELETE CASCADE`), `field_name` (`TEXT NOT NULL`), `raw_extracted_value` (`TEXT` — giá trị nhận dạng ban đầu), `user_edited_value` (`TEXT` — giá trị người dùng sửa), `current_value` (`TEXT`), `source_page` (`INTEGER`), `bbox_json` (`TEXT`), `confidence_score` (`REAL DEFAULT 0.0`), `extraction_method` (`TEXT`), `text_source` (`TEXT` — `PDF_TEXT|OCR|HYBRID|MANUAL|UNKNOWN`), `is_locked` (`INTEGER DEFAULT 0`), `locked_at` (`TEXT`), `updated_at` (`TEXT`), `UNIQUE(document_id, field_name)`.

8. **`documents_fts` (Virtual Table `FTS5`)** — Chỉ mục tìm kiếm siêu nhanh cả có dấu & không dấu:
   * Cấu trúc: `CREATE VIRTUAL TABLE documents_fts USING fts5(document_id UNINDEXED, doc_number, doc_type, issuer_name, signer_name, summary, recipients_to, project_name, document_group, keywords, full_text, full_text_no_accent, tokenize='unicode61');`
   * Khi tìm kiếm `"quyet dinh giao dat"` hoặc `"Bộ Xây dựng"` trong *Kính gửi*, `SearchService` truy vấn đồng thời trên văn bản có dấu và không dấu (`full_text_no_accent`) rồi dùng hàm `snippet()` của FTS5 bôi đậm đoạn trích.

9. **`document_audit_logs`** — Nhật ký mọi thay đổi trường dữ liệu:
   * `id`, `document_id` (`FK -> documents.id ON DELETE CASCADE`), `field_name`, `action_type` (`EXTRACT|EDIT|LOCK|UNLOCK|RESTORE_ORIGINAL|VERIFY`), `old_value`, `new_value`, `changed_by` (`SYSTEM|USER`), `reason`, `created_at`.

10. **`scan_jobs` & `scan_job_items`** — Theo dõi tiến độ và chẩn đoán lỗi:
    * `scan_jobs`: `id`, `folder_id` (`NULLABLE`), `trigger_type` (`MANUAL|WATCHDOG|STARTUP|RETRY`), `status` (`RUNNING|PAUSED|COMPLETED|CANCELLED|FAILED`), `total_files`, `processed_files`, `skipped_files`, `new_files`, `updated_files`, `online_only_files`, `locked_files`, `error_files`, `started_at`, `finished_at`.
    * `scan_job_items`: `id`, `job_id` (`FK`), `file_path`, `file_sync_state`, `action` (`SKIPPED|INSERTED|UPDATED|MOVED|DUPLICATED|ONLINE_ONLY|LOCKED|FAILED`), `error_code`, `error_message`, `duration_ms`, `created_at`.

11. **`app_settings`** — Lưu cấu hình phần mềm dạng key-value JSON:
    * `key` (`TEXT PRIMARY KEY`), `value_json` (`TEXT NOT NULL`), `updated_at` (`TEXT`).

### 5.4. Chiến lược Index quan trọng
* `idx_documents_sha256` trên `documents(sha256)` — phát hiện file di chuyển & trùng nội dung trong O(1).
* `idx_documents_folder_sync` trên `documents(folder_id, file_sync_state)`.
* `idx_documents_review_status` trên `documents(review_status)` — load màn hình *Cần kiểm tra* tức thì.
* `idx_documents_issue_date` trên `documents(issue_date)` — lọc theo khoảng thời gian & thống kê theo tháng.
* `idx_documents_doc_type` trên `documents(doc_type)`, `idx_documents_project_id` trên `documents(project_id)`, `idx_documents_doc_group` trên `documents(document_group)`.
* `idx_documents_doc_number_norm` trên `documents(doc_number_normalized)` — phát hiện trùng số văn bản giữa các file khác nhau.
* `idx_field_traces_doc` trên `document_field_traces(document_id)` — truy vấn thông tin Traceability & Field Locking tức thì.

### 5.5. Cơ chế Incremental Scan & Chống xử lý trùng
1. **Trường hợp 1 — File không đổi (`READY`):** `file_path`, `file_size`, `mtime_ns` khớp bản ghi trong DB → cập nhật `last_scanned_at`, **không tính lại SHA-256, không đọc PDF**.
2. **Trường hợp 2 — File `ONLINE_ONLY` / `SYNCING` / `LOCKED`:** Không đọc nội dung, không báo lỗi PDF hỏng; cập nhật `file_sync_state` tương ứng để cho phép quét lại khi chuyển sang `READY`.
3. **Trường hợp 3 — File thay đổi tại chỗ:** `size` hoặc `mtime_ns` đổi → tính lại `SHA-256`. Nếu `SHA-256` y hệt, chỉ cập nhật `mtime_ns` và bỏ qua trích xuất. Nếu `SHA-256` khác, trích xuất lại nhưng **giữ nguyên các trường đã khóa trong `locked_fields_json` / `document_field_traces`**.
4. **Trường hợp 4 — File bị di chuyển hoặc đổi tên:** Xuất hiện file mới có `SHA-256` trùng với một bản ghi có đường dẫn cũ không còn tồn tại trên đĩa → cập nhật `file_path`, `folder_path`, `file_name`, `relative_path`, `folder_id` cho chính bản ghi đó, giữ nguyên toàn bộ metadata, lịch sử audit và các trường đã khóa.
5. **Trường hợp 5 — File copy trùng ở thư mục khác:** Xuất hiện file mới có `SHA-256` trùng với bản ghi gốc vẫn đang tồn tại trên đĩa → tạo bản ghi liên kết `duplicate_of_doc_id`, đánh dấu `is_duplicate_content = 1`, **sao chép kết quả text/OCR sang mà không chạy OCR lại**.
6. **Trường hợp 6 — File bị xóa hoặc rút khỏi thư mục:** Không `DELETE` cứng gây mất lịch sử duyệt; chuyển `file_sync_state = 'MISSING'`, cho phép khôi phục nếu file xuất hiện lại.

---

## 6. Thiết kế giao diện (PySide6 — 100% Tiếng Việt)

### 6.1. Bố cục khung cửa sổ chính (`MainWindow`)

```text
+--------------------------------------------------------------------------------------------------+
| [Logo] PDF Document Manager        [ Ô tìm nhanh (Ctrl+K)... ]   [Quét ngay] [Xuất Excel] [85%]  |
+-------------------+------------------------------------------------------------------------------+
| TỔNG QUAN         |                                                                              |
| Danh mục văn bản  |                                                                              |
| Tìm kiếm          |                    VÙNG NỘI DUNG CHÍNH (QStackedWidget)                      |
| Thống kê          |          (Thay đổi tương ứng 6 màn hình điều hướng bên trái)                 |
| Thư mục quét      |                                                                              |
| Cần kiểm tra [14] |                                                                              |
|                   |                                                                              |
| ----------------- |                                                                              |
| Cài đặt           |                                                                              |
+-------------------+------------------------------------------------------------------------------+
| Đang theo dõi 4 thư mục (Google Drive: Sẵn sàng) | Tổng: 3.420 văn bản | OCR hàng đợi: 0 file   |
+--------------------------------------------------------------------------------------------------+
```

### 6.2. Chi tiết 6 màn hình chính & Hộp thoại

1. **Màn hình 1: Tổng quan (`Dashboard`)**
   * **Hàng thẻ KPI (5 thẻ):** *Tổng số văn bản*, *Mới thêm 7 ngày qua*, *Cần kiểm tra* (bấm vào nhảy thẳng sang màn hình Cần kiểm tra), *Dự án đang theo dõi*, *File trùng / Lỗi đọc*.
   * **Biểu đồ trực quan:** Biểu đồ cột số lượng văn bản ban hành theo 12 tháng gần nhất; Biểu đồ tròn tỷ trọng theo Loại văn bản (Quyết định, Công văn, Tờ trình, Biên bản, Hợp đồng...).
   * **Danh sách nhanh:** Bảng *Văn bản mới tiếp nhận gần đây* & *Lịch sử phiên quét gần nhất* (thời gian, số file mới, trạng thái).

2. **Màn hình 2: Danh mục văn bản**
   * **Thanh lọc đa tiêu chí:** Lọc theo *Dự án*, *Nhóm hồ sơ*, *Loại văn bản*, *Cơ quan ban hành*, *Khoảng ngày ban hành*, *Trạng thái duyệt* (Tất cả / Tự động đạt / Đã duyệt tay / Cần kiểm tra / Lỗi), *Trạng thái Google Drive* (`READY`, `ONLINE_ONLY`, `SYNCING`, `LOCKED`, `ERROR`), *Nguồn trích xuất* (PDF Text / PDF Scan), *Ẩn bản sao trùng*.
   * **Bảng danh mục (`QTableView` hiệu năng cao):** Các cột: `Trạng thái (Icon + Badge %)`, `Số văn bản`, `Ngày văn bản`, `Loại văn bản`, `Trích yếu`, `Kính gửi`, `Cơ quan ban hành`, `Người ký`, `Dự án`, `Nhóm hồ sơ`, `Tên file`, `Số trang`. Hỗ trợ sắp xếp theo cột, ẩn/hiện cột, nhớ độ rộng cột.
   * **Panel chi tiết bên phải (có thể kéo giãn/thu gọn):** Chia 2 tab:
     * *Tab Thông tin & Sửa nhanh:* Hiển thị đầy đủ metadata (gồm *Kính gửi*, *Chức vụ người ký*, *Nhóm hồ sơ*, *Từ khóa*) + biểu tượng ổ khóa cho phép **khóa/mở khóa từng trường** + nút **Khôi phục giá trị gốc OCR** + bấm vào trường bất kỳ để **nhảy tới đúng trang PDF nguồn** (*Traceability*) + nút *Mở file PDF*, *Mở thư mục chứa file*, *Chạy lại OCR*.
     * *Tab Xem trước PDF:* Hiển thị trang nguồn/trang bất kỳ của PDF ngay trong app (zoom +/-, xoay trang tạm thời để xem, chuyển trang).
   * **Menu chuột phải:** Mở file bằng trình đọc mặc định Windows, Mở vị trí file trong Explorer, Sao chép số văn bản/trích yếu/kính gửi, Đưa vào hàng đợi kiểm tra, Chạy lại trích xuất.

3. **Màn hình 3: Tìm kiếm**
   * **Thanh tìm kiếm toàn văn (`FTS5`):** Hỗ trợ tìm **tiếng Việt có dấu và không dấu** (VD gõ `"quyet dinh bo xay dung"` vẫn tìm ra `"Quyết định ... Bộ Xây dựng"`), hỗ trợ tìm cụm từ chính xác trong ngoặc kép `"..."`.
   * **Tìm kiếm chuyên sâu theo trường:** Số văn bản, Trích yếu, Cơ quan ban hành, Người ký, **Kính gửi**, Nội dung văn bản, Dự án và Nhóm hồ sơ.
   * **Danh sách kết quả dạng thẻ/bảng chi tiết:** Hiển thị tên văn bản, số văn bản, ngày, và **đoạn trích ngữ cảnh (snippet)** có bôi đậm từ khóa khớp kèm **số trang tìm thấy** (VD: `Khớp tại Trang 3: "...phê duyệt điều chỉnh..."`). Bấm vào dòng kết quả sẽ mở ngay trang đó ở khung PDF Preview bên cạnh.

4. **Màn hình 4: Thống kê**
   * Bộ lọc theo khoảng thời gian, Dự án và Nhóm hồ sơ.
   * Các góc nhìn phân tích phục vụ báo cáo quản lý dự án:
     * Phân bổ văn bản theo **Dự án**, **Nhóm hồ sơ** và **Loại văn bản**.
     * Top 10 **Cơ quan ban hành** nhiều nhất.
     * Xu hướng văn bản theo **Tháng / Quý / Năm**.
     * Thống kê kỹ thuật: Tỷ lệ PDF Text vs PDF Scan, phân bố trạng thái Google Drive (`READY` / `ONLINE_ONLY`), tỷ lệ đạt chuẩn tự động vs cần kiểm tra tay, số lượng file trùng nội dung.
   * Nút **Xuất báo cáo thống kê ra Excel** (tạo sheet Tổng hợp số liệu).

5. **Màn hình 5: Quản lý thư mục quét**
   * Bảng cấu hình thư mục nguồn: `Đường dẫn thư mục`, `Dự án gán mặc định`, `Google Drive (Tự nhận diện)`, `Theo dõi tự động (Bật/Tắt)`, `Số file READY / ONLINE_ONLY`, `Lần quét cuối`, `Trạng thái`.
   * Thanh công cụ: *Thêm thư mục*, *Xóa khỏi danh sách* (chỉ gỡ theo dõi, không xóa file trên ổ cứng), *Quét tăng cường ngay*, *Quét lại file Online-only đã tải về*, *Quét lại toàn bộ*.
   * Cấu hình *Mẫu loại trừ* (VD: `Temp`, `00_Rac`, `~$*`) và khu vực **Nhật ký theo dõi thời gian thực** (hiển thị các sự kiện và trạng thái Google Drive Watchdog).

6. **Màn hình 6: Danh sách văn bản cần kiểm tra (`Review Queue`)**
   * Thiết kế **Split View 3 cột tối ưu tốc độ duyệt cho người dùng:**
     * *Cột trái:* Danh sách file đang cần kiểm tra, có bộ lọc theo **Lý do cảnh báo** (*Thiếu số văn bản*, *Thiếu ngày*, *Kính gửi chưa rõ*, *Độ tin cậy thấp*, *Trùng số văn bản*, *Nghi ngờ nhiều VB gộp*, *Lỗi OCR/PDF*).
     * *Cột giữa:* **PDF Preview lớn** (tự động nhảy tới trang PDF nguồn khi người dùng chọn trường ở cột phải để đối chiếu ngay).
     * *Cột phải:* **Form đối chiếu & chỉnh sửa nhanh**, hiển thị rõ *Giá trị OCR/Text ban đầu* vs *Giá trị đang lưu*, nút **Khóa/Mở khóa trường**, nút **Khôi phục gốc**, tô màu viền vàng/đỏ tại đúng trường bị nghi ngờ kèm giải thích lý do bằng tiếng Việt.
   * **Phím tắt thao tác nhanh:** `Ctrl + Enter` (*Lưu xác nhận & Tự động chuyển sang hồ sơ kế tiếp*), `Ctrl + R` (*Chạy lại OCR riêng file này với chế độ nâng cao*), `Ctrl + O` (*Mở file PDF ngoài*).

7. **Hộp thoại Cài đặt & Hộp thoại Xuất Excel**
   * *Cài đặt:* Quản lý Danh sách Dự án & Từ khóa nhận diện (*Aliases*), Nhóm hồ sơ, Từ điển Cơ quan ban hành, Lựa chọn PDF Engine (`pypdfium2` mặc định / `PyMuPDF` tùy chọn), Cấu hình OCR (số nhân CPU, DPI, bật/tắt khử dấu đỏ), Ngưỡng tin cậy cảnh báo, Chế độ Google Drive Stream (không tự tải hàng loạt `ONLINE_ONLY`).
   * *Xuất Excel:* Chọn phạm vi xuất (**Toàn bộ dữ liệu** hoặc **Dữ liệu đã lọc**), tùy chọn kiểu Hyperlink (*Tuyệt đối `file:///...`* hoặc *Tương đối*). Sheet **Danh mục văn bản** xuất chuẩn **15 cột**: `STT`, `Số văn bản`, `Ngày văn bản`, `Loại văn bản`, `Cơ quan ban hành`, `Người ký`, `Trích yếu`, `Kính gửi`, `Dự án`, `Nhóm hồ sơ`, `Tên file`, `Folder`, `Số trang`, `Trạng thái kiểm tra`, `Link PDF` (có hyperlink mở file PDF gốc & link đến folder chứa file nếu phù hợp; **Wrap Text** cho cột `Trích yếu` và `Kính gửi`, **không cắt bỏ nội dung dài**, định dạng ngày `dd/mm/yyyy`, **AutoFilter**, **Freeze Header**).

### 6.3. Lưu ý UX đặc thù trên Windows
* Sử dụng font hệ thống `Segoe UI` (kích thước chuẩn 9.5–10pt), hỗ trợ co giãn mượt ở mức scale 100%, 125%, 150%, 200% của Windows 10/11.
* Trạng thái quét/OCR hiển thị bằng một thanh tiến trình nhỏ gọn trên Topbar kèm nút **Tạm dừng / Tiếp tục** để người dùng vẫn tìm kiếm và duyệt hồ sơ đã có trong DB mà không bị chặn màn hình.

---

## 7. Phân tích rủi ro OCR và nhận diện văn bản hành chính Việt Nam

| STT | Nhóm rủi ro | Mô tả hiện tượng thực tế | Mức độ | Giải pháp kỹ thuật phòng ngừa & xử lý |
|---|---|---|---|---|
| **R-01** | **Dấu đỏ đè chữ** | Mộc tròn đỏ của cơ quan hoặc dấu giáp lai đóng đè lên số văn bản, chữ ký, tên người ký làm OCR đọc sót hoặc sai ký tự. | **Cao** | Áp dụng bước **Red-Mask Suppression** bằng OpenCV trước OCR: chuyển ảnh sang không gian màu HSV (hoặc so sánh kênh R với G/B), nhận diện vùng mực đỏ của con dấu và lấp nền trắng/nội suy sáng để giữ lại nét chữ đen in đè bên dưới. |
| **R-02** | **Số VB / Ngày tháng viết tay** | Nhiều công văn đi/đến điền số và ngày tháng bằng bút bi hoặc đóng dấu số nhảy mực xanh nhạt, OCR rất dễ đọc nhầm (`15` thành `18`, hoặc mất hẳn). | **Cao** | Không ép đoán bừa khi regex không khớp mẫu số/ngày rõ ràng; bắt mẫu khuyết (`ngày ... tháng ... năm 2025`), tự động hạ `field_confidence < 0.50` và đẩy vào hàng đợi *Cần kiểm tra* kèm cảnh báo rõ lý do. |
| **R-03** | **Trang scan bị xoay / nghiêng** | Máy scan nạp giấy ngược 180°, nằm ngang 90°/270° (bản vẽ, bảng biểu kèm công văn) hoặc bị lệch 2–5°. | **Cao** | Dùng bước **Auto-Orientation (OSD)** của Tesseract kiểm tra góc xoay thô (`0/90/180/270`) kết hợp thuật toán **Deskew** (tìm góc nghiêng dòng chữ qua `cv2.minAreaRect` hoặc Hough transform) xoay thẳng ảnh trước khi OCR. |
| **R-04** | **Scan mờ, DPI thấp, nền xám, vệt đen** | Bản photo nhiều lần, nền giấy tối, có bóng gáy sách hoặc viền đen quanh trang khiến ngưỡng nhị phân hóa toàn cục bị mất chữ. | **Trung bình - Cao** | Chuẩn hóa kích thước ảnh về tương đương **300 DPI**, cắt bỏ viền đen sát mép, khử nhiễu nhẹ (`medianBlur` / `bilateralFilter`) và dùng **Adaptive Thresholding** (hoặc Sauvola) thay vì threshold cố định. |
| **R-05** | **PDF có text nhưng lỗi font (TCVN3, VNI, hỏng CMap)** | File xuất từ phần mềm cũ hiển thị đúng trên màn hình nhưng khi copy text ra chuỗi ký tự rác (`¸·¶`, ``, mất toàn bộ dấu tiếng Việt). | **Cao** | Xây dựng `TextQualityChecker` chấm điểm chuỗi text trích từ `IPdfEngine` (`pypdfium2`) dựa trên tỷ lệ ký tự Unicode tiếng Việt hợp lệ, tỷ lệ nguyên âm/dấu hợp lý và tỷ lệ ký tự lạ. Nếu điểm thấp → **tự động fallback sang luồng render ảnh + OCR** như PDF scan. |
| **R-06** | **Nhầm lẫn cấu trúc văn bản hành chính & Kính gửi / Nơi nhận** | 1) *Công văn* không có chữ "CÔNG VĂN" làm tiêu đề.<br>2) Nhầm *Cơ quan chủ quản* (dòng trên) thành *Cơ quan ban hành* (dòng dưới), hoặc nhầm *"CỘNG HÒA XÃ HỘI..."* thành cơ quan.<br>3) Lấy nhầm phần **"Nơi nhận:"** ở cuối văn bản vào trường **"Kính gửi"**, hoặc cắt mất ghi chú/đối tượng thứ 2 trở đi.<br>4) Nhầm tên người ở bảng phụ lục trang sau thành *Người ký*. | **Cao** | Áp dụng **Layout-Aware Zone Extraction** theo NĐ 30/2020:<br>- *Góc trên trái trang 1:* Cơ quan ban hành + Số/Ký hiệu.<br>- *Góc trên phải trang 1:* Quốc hiệu (loại trừ) + Địa danh, ngày tháng.<br>- *Giữa trang 1:* Tên loại VB + Trích yếu.<br>- *Vùng đầu thân văn bản (trang 1, trên nội dung chính):* **Chỉ trích xuất nguyên văn khối `Kính gửi:`** (giữ nguyên thứ tự, tên đơn vị và ghi chú; **dừng trước đoạn văn mở đầu, tuyệt đối không lấy `Nơi nhận:` ở cuối văn bản**).<br>- *Góc dưới phải trang cuối văn bản chính:* Chức danh + Người ký. |
| **R-07** | **Một file PDF gộp nhiều văn bản** | Hồ sơ thanh toán hoặc văn thư scan gộp 3–5 công văn vào chung 1 file PDF. | **Trung bình** | Đếm số lần xuất hiện cụm Quốc hiệu `"CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM"` ở các trang đầu/giữa file. Nếu > 1 → gắn cờ cảnh báo `MULTI_DOCUMENT_PDF`, ưu tiên lấy metadata của văn bản đầu tiên và báo người dùng kiểm tra/tách hồ sơ. |
| **R-08** | **Lỗi OCR nhầm ký tự tiếng Việt & Số** | Nhầm `0/O`, `1/I/l`, `5/S`, `QĐ/QD`, mất dấu `/`, nhầm dấu sắc/hỏi/ngã trên chữ nhỏ. | **Trung bình** | Hậu xử lý theo ngữ cảnh cho từng trường: chuẩn hóa `SỐ`/`Số`, sửa `0/O` trong phần số trước dấu `/`, sửa `QD`→`QĐ`, dùng `rapidfuzz` so khớp mờ tên Cơ quan & Dự án với từ điển chuẩn (riêng trường **Kính gửi** giữ nguyên văn, không tự sửa tên đơn vị). |
| **R-09** | **Google Drive for Desktop (5 trạng thái sync & File Lock)** | Chế độ *Stream* khiến file chưa tải về có thuộc tính cloud-only (`OFFLINE`/`RECALL_ON_DATA_ACCESS`), mở đồng loạt gây tải hàng loạt hoặc timeout; file đang sync gây lỗi `PermissionError`. | **Cao** | Kiểm tra Win32 file attributes và phân loại 5 trạng thái (`READY`, `SYNCING`, `ONLINE_ONLY`, `LOCKED`, `ERROR`): **không coi `ONLINE_ONLY` là PDF lỗi, không tự động tải hàng loạt**; ghi nhận trạng thái để quét lại khi `READY`; áp dụng Debounce 3–5s + kiểm tra file readiness + retry backoff. |
| **R-10** | **PDF scan quá dày (100–300 trang)** | Hồ sơ thầu hoặc báo cáo scan hàng trăm trang làm nghẽn hàng đợi OCR và tràn RAM. | **Trung bình** | **Chiến lược OCR 2 pha:** Pha 1 chỉ OCR **2 trang đầu + 2 trang cuối** để trích xuất ngay các trường metadata và hiển thị lên danh mục; Pha 2 OCR các trang giữa để phục vụ tìm kiếm toàn văn (giới hạn cấu hình tối đa VD 50 trang/file, giải phóng ảnh RAM ngay sau mỗi trang). |
| **R-11** | **Đường dẫn dài Windows, Unicode & Đổi ký tự ổ đĩa Drive** | Đường dẫn > 260 ký tự gây lỗi mở file; dấu tiếng Việt/dấu cách làm hỏng hyperlink Excel; máy A Drive là `G:\`, máy B là `H:\`. | **Trung bình** | Dùng prefix `\\?\` nội bộ khi thao tác file dài nếu cần; mã hóa URL chuẩn cho hyperlink Excel (`file:///...`); hỗ trợ tùy chọn xuất hyperlink tương đối so với thư mục lưu file Excel. |

---

## 8. Cơ chế kiểm soát dữ liệu nhận diện sai

Để đảm bảo dữ liệu lập danh mục và xuất báo cáo Excel đạt độ tin cậy cao trong công việc quản lý dự án thực tế, hệ thống áp dụng **4 lớp kiểm soát**:

### 8.1. Lớp 1: Chấm điểm tin cậy từng trường & Truy vết nguồn (`Confidence & Traceability`)
Mỗi trường trích xuất đều được lưu trong `document_field_traces` kèm **giá trị nhận dạng ban đầu**, **giá trị người dùng sửa**, **trang PDF nguồn**, **bounding box** (nếu xác định được), **phương pháp nhận dạng**, **nguồn text** (`PDF_TEXT` hoặc `OCR`) và điểm tin cậy từ `0.00` đến `1.00` dựa trên 3 yếu tố:
1. **Chất lượng nguồn văn bản:** Native PDF sạch (`1.0`), OCR từ ảnh (`mean_word_confidence` của vùng chữ đó từ `0.0–1.0`).
2. **Độ khớp cấu trúc & vị trí:** Khớp đúng vùng tọa độ chuẩn NĐ 30/2020 và đúng regex nghiêm ngặt được cộng điểm; rơi vào vùng bất thường hoặc dùng mẫu suy đoán bị trừ điểm.
3. **Độ khớp từ điển:** Tên cơ quan, loại văn bản hoặc dự án khớp chính xác/mờ cao (`>= 85%`) với từ điển chuẩn.

*Điểm tổng hợp (`overall_confidence`)* tính theo trung bình có trọng số (ưu tiên cao nhất cho `doc_number`, `issue_date`, `doc_type`, `summary`, `recipients_to`):
* **Màu Xanh (`>= 0.85`):** Độ tin cậy cao.
* **Màu Vàng (`0.60 – 0.84`):** Cần lưu ý, nên rà soát nhanh.
* **Màu Đỏ (`< 0.60`):** Độ tin cậy thấp, bắt buộc kiểm tra đối chiếu PDF gốc tại trang nguồn.

### 8.2. Lớp 2: Bộ quy tắc kiểm tra chéo (`Cross-Validation Rules`)
Dù điểm OCR cao, văn bản vẫn bị đánh dấu cảnh báo nếu vi phạm một trong các quy tắc sau:
* `MISSING_DOC_NUMBER`: Không tìm thấy số văn bản (trừ các loại văn bản cho phép không số như Hợp đồng nháp/Biên bản nội bộ có cấu hình ngoại lệ).
* `MISSING_OR_INVALID_DATE`: Thiếu ngày ban hành, ngày nằm ở tương lai (`> hôm nay`), hoặc năm quá xa bất hợp lý (`< 1990`).
* `DATE_NUMBER_YEAR_MISMATCH`: Năm trong ngày ban hành lệch với năm nhúng trong số văn bản (VD số `12/QĐ-2024` nhưng ngày ban hành đọc ra `2021`).
* `MISSING_SUMMARY`: Không trích xuất được trích yếu hoặc trích yếu quá ngắn (`< 10` ký tự) / toàn ký tự rác.
* `LOW_RECIPIENTS_CONFIDENCE`: Phần *Kính gửi* ở đầu văn bản nhận diện không đầy đủ hoặc độ tin cậy thấp.
* `DUPLICATE_DOC_NUMBER`: Hai file khác nhau (khác `SHA-256`) lại có cùng `doc_number_normalized` + `issuer` + năm ban hành (cảnh báo bản scan lại/bản dự thảo trùng số).
* `LOW_OCR_QUALITY`: Tỷ lệ confidence trung bình của trang đầu < ngưỡng cài đặt (mặc định `0.65`).
* `MULTI_DOCUMENT_PDF` / `ENCRYPTED_PDF` / `CORRUPTED_PDF`.

### 8.3. Lớp 3: Máy trạng thái kiểm duyệt (`Review State Machine`)

```text
[Quét & Trích xuất]
   ├── Lỗi đọc file / Mật khẩu / Hỏng (ERROR) ───────> ERROR (Vào tab Cần kiểm tra)
   ├── Có bất kỳ Warning hoặc Confidence < ngưỡng ──> NEEDS_REVIEW (Vào tab Cần kiểm tra)
   └── Không Warning & mọi trường chính >= ngưỡng ──> AUTO_VERIFIED
                                                          │
       (Người dùng sửa tay hoặc bấm Xác nhận) ────────────┴──> HUMAN_VERIFIED
```

### 8.4. Lớp 4: Khóa trường sửa tay (`Field Locking`) & Vòng lặp tự học cục bộ
* **Khóa & Mở khóa từng trường:** Khi người dùng chỉnh sửa bất kỳ trường nào hoặc bấm xác nhận, trường đó được đánh dấu khóa (`is_locked = 1` trong `document_field_traces` và cập nhật `locked_fields_json`). Khi chạy lại quét hoặc OCR lại, hệ thống **tuyệt đối không tự động ghi đè** các trường đã khóa. Người dùng có thể chủ động **khóa** hoặc **mở khóa** từng trường riêng lẻ.
* **Phân biệt & Khôi phục giá trị gốc:** Hệ thống luôn giữ tách biệt `raw_extracted_value` (giá trị OCR/text nhận dạng ban đầu) và `user_edited_value` (giá trị người dùng sửa), ghi nhận lịch sử vào `document_audit_logs` (`EDIT`, `LOCK`, `UNLOCK`, `RESTORE_ORIGINAL`), và cho phép bấm **Khôi phục giá trị nhận dạng ban đầu** bất cứ lúc nào.
* **Học từ điển tại chỗ (Offline Feedback Loop):** Khi người dùng chuẩn hóa lại tên *Cơ quan ban hành* hoặc gán lại *Dự án*, giao diện hỏi nhanh *"Lưu tên này làm từ khóa nhận diện cho các lần quét sau?"* → tự động thêm vào bảng `issuers` / `project_aliases` (không áp dụng tự động sửa đổi đối với trường nguyên văn *Kính gửi*).

---

## 9. Kế hoạch triển khai theo giai đoạn (Roadmap)

Dự án được chia thành **7 giai đoạn tăng dần**, mỗi giai đoạn đều có đầu ra chạy thử và tiêu chí nghiệm thu rõ ràng:

| Giai đoạn | Tên giai đoạn | Hạng mục công việc chính | Tiêu chí nghiệm thu (Definition of Done) |
|---|---|---|---|
| **Phase 0** | **Khởi tạo & Nền tảng dự án** | - Kiểm tra Windows/Python 64-bit, tạo `.venv` riêng, `.gitignore`, `pyproject.toml`, `requirements*.txt`, `README.md`.<br>- Tạo cấu trúc thư mục `src-layout`, `config.py` (LocalAppData & Portable Mode), `logging_setup.py` (RotatingFileHandler).<br>- Xây dựng `domain/` (`enums.py`, `models.py`, `interfaces.py` gồm `IPdfEngine`, `IOcrEngine`...) và từ điển `doc_types_nd30.json`.<br>- Khởi tạo SQLite Foundation (`connection.py` Single-Writer + WAL + FK + Integrity, `migrator.py`, `001_initial_schema.sql` gồm `document_field_traces` và FTS5) + bộ test nền tảng. | Toàn bộ `pytest` Phase 0 pass 100%, `python -m pdf_doc_manager --check` khởi tạo thành công DB WAL + FTS5 + Integrity `ok` và ghi log xoay vòng chuẩn. |
| **Phase 1** | **Core Storage, Scanner, Google Drive States & Đọc PDF Text** | - Cài đặt `pypdfium2` triển khai `IPdfEngine` (`pypdfium2_engine.py`, dự phòng tùy chọn `PyMuPDF` nếu cần) và `TextQualityChecker`.<br>- Xây dựng `Scanner` đệ quy, phân loại 5 trạng thái Google Drive (`READY`, `SYNCING`, `ONLINE_ONLY`, `LOCKED`, `ERROR`), `Fingerprint`, `SHA-256`, logic Incremental & Move/Duplicate detection.<br>- Triển khai các `Repositories` (`document_repo`, `folder_repo`, `project_repo`, `audit_repo`, `job_repo`). | Quét thư mục PDF text vào SQLite không trùng; bỏ qua file không đổi; xử lý đúng `ONLINE_ONLY` không báo lỗi và không tự tải hàng loạt; di chuyển file giữ nguyên khóa trường. |
| **Phase 2** | **Tiền xử lý ảnh & OCR Tiếng Việt Offline** | - Xây dựng `preprocessor.py` (OpenCV: resize 300 DPI, OSD/deskew, khử dấu đỏ HSV, adaptive threshold).<br>- Xây dựng `TesseractOcrEngine` (hỗ trợ `vie.traineddata`, timeout, đa tiến trình `ProcessPoolExecutor` an toàn Windows).<br>- Nối fallback tự động khi PDF scan hoặc font lỗi CMap. | Đọc được các file PDF scan tiếng Việt thực tế (có dấu đỏ, hơi nghiêng) hoàn toàn offline; không rò rỉ RAM khi xử lý lô 50 file scan. |
| **Phase 3** | **Trích xuất văn bản hành chính VN, Kính gửi & Traceability** | - Xây dựng `layout_zones.py` và các parser (Số VB, Ngày, Loại VB NĐ30, Cơ quan, Người ký + Chức vụ, Trích yếu, **Kính gửi** đầu VB tách biệt Nơi nhận, Dự án, Nhóm hồ sơ, Từ khóa).<br>- Ghi đầy đủ `FieldTrace` (giá trị gốc, trang nguồn, bounding box, confidence, phương pháp, `PDF_TEXT`/`OCR`).<br>- Xây dựng `confidence.py` và `validation.py`. | Đạt tỷ lệ nhận diện chính xác cao trên bộ test chuẩn; không lấy nhầm *Nơi nhận* vào *Kính gửi*; mọi trường đều truy vết được trang nguồn và gắn `NEEDS_REVIEW` đúng lý do. |
| **Phase 4** | **Giao diện Windows PySide6 (MVP 6 Màn hình)** | - Xây dựng `MainWindow` tiếng Việt chuẩn High-DPI.<br>- Triển khai lần lượt: *Quản lý thư mục*, *Danh mục văn bản + PDF Preview nhảy đúng trang nguồn*, *Cần kiểm tra (Split View + Field Locking + Khôi phục gốc)*, *Tìm kiếm toàn văn (có/không dấu gồm Kính gửi + snippet)*, *Thống kê & Dashboard*, *Cài đặt*. | Ứng dụng chạy mượt, không đơ UI khi đang chạy hàng đợi quét/OCR nền; thao tác sửa, khóa/mở khóa từng trường và mở đúng trang PDF nguồn hoạt động trơn tru. |
| **Phase 5** | **Google Drive Realtime Watcher & Xuất Excel 15 cột** | - Tích hợp `Watchdog` + Debounce 3–5s + kiểm tra 5 trạng thái Google Drive (`READY`/`SYNCING`/`ONLINE_ONLY`/`LOCKED`/`ERROR`) + retry backoff.<br>- Triển khai `JobManager` hỗ trợ Pause/Resume/Cancel.<br>- Xây dựng `ExcelExporter` 15 cột chuẩn (Wrap Text *Trích yếu* & *Kính gửi*, `dd/mm/yyyy`, AutoFilter, Freeze Header, hyperlink PDF & folder). | Đồng bộ thử file mới vào Google Drive local → tự nhận khi `READY`; xuất Excel toàn bộ hoặc đã lọc, mở trên Excel Windows bấm link mở đúng PDF và hiển thị đủ nội dung dài. |
| **Phase 6** | **Kiểm thử tổng thể, Kiểm tra License & Đóng gói EXE** | - Stress test với kho dữ liệu lớn (5.000–10.000 file).<br>- Kiểm thử kịch bản lỗi: file khóa, PDF mã hóa mật khẩu, PDF 200 trang, đường dẫn dài, ngắt điện giữa chừng.<br>- Kiểm tra License tất cả thư viện; cấu hình `pyinstaller.spec` (kèm Tesseract + `vie.traineddata` + `pypdfium2`) và `Inno Setup` (`build_windows.ps1`). | Tạo thành công bộ cài `PDFDocumentManager_Setup.exe` tuân thủ License; cài và chạy full offline trên máy Windows 10/11 sạch không cài Python/Tesseract. |

---

## 10. Checklist rà soát & chuyển tiếp Phase 1

- [x] Khởi tạo Phase 0 trên môi trường ảo `.venv` (Python 3.14.1 64-bit, `stdlib` + `pytest`).
- [ ] Trước khi cài dependencies Phase 1 (`pypdfium2`, `PySide6`, `opencv-python-headless`, ...), kiểm tra tính tương thích binary wheel trên Python 3.14 hoặc cài song song Python 3.11/3.12 (64-bit LTS) nếu cần.
- [ ] Xác nhận rà soát License của toàn bộ thư viện trước khi đóng gói phát hành thương mại (mặc định dùng `pypdfium2` Apache-2.0/BSD-3-Clause, không dùng `PyMuPDF` AGPL v3 trừ khi có nhu cầu đặc biệt).
- [ ] Chuẩn bị tập 15–30 file PDF mẫu thực tế (đã che thông tin mật nếu cần): gồm PDF xuất từ Word, PDF lỗi font cũ, PDF scan rõ, PDF scan có dấu đỏ đè chữ, công văn có cả `Kính gửi` và `Nơi nhận`, quyết định, tờ trình, biên bản để kiểm chuẩn độ chính xác ở Phase 1–3.
