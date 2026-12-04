"""Generate standalone self-contained docs/Huong_dan_su_dung.html (v1.3.0) with privacy-sanitized screenshots."""

from __future__ import annotations

import base64
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SS_DIR = REPO_ROOT / "docs" / "screenshots"
OUT_HTML = REPO_ROOT / "docs" / "Huong_dan_su_dung.html"


def _b64_png(filename: str) -> str:
    raw = (SS_DIR / filename).read_bytes()
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


def main() -> int:
    img1 = _b64_png("01_main_documents.png")
    img2 = _b64_png("02_scan_and_watcher.png")
    img3 = _b64_png("03_review_split_view.png")
    img4 = _b64_png("04_rename_preview.png")
    img5 = _b64_png("05_settings_multikey.png")

    html = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Hướng dẫn sử dụng — PDF Document Manager v1.3.0</title>
<style>
  :root {{
    --navy: #1B3A5C;
    --navy-dark: #10263F;
    --accent: #0284C7;
    --bg: #F8FAFC;
    --card: #FFFFFF;
    --text: #1E293B;
    --muted: #475569;
    --border: #E2E8F0;
    --tip-bg: #EFF6FF;
    --tip-border: #2563EB;
    --warn-bg: #FFFBEB;
    --warn-border: #D97706;
    --ok-bg: #F0FDF4;
    --ok-border: #16A34A;
  }}
  * {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}
  body {{
    margin: 0;
    font-family: "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif;
    color: var(--text);
    background: var(--bg);
    line-height: 1.65;
    display: flex;
    min-height: 100vh;
  }}
  aside.sidebar {{
    width: 280px;
    background: var(--navy-dark);
    color: #E2E8F0;
    position: fixed;
    top: 0; left: 0; bottom: 0;
    overflow-y: auto;
    padding: 24px 18px;
    border-right: 1px solid rgba(255,255,255,0.08);
    z-index: 20;
  }}
  .brand {{
    font-size: 1.15rem;
    font-weight: 800;
    color: #FFFFFF;
    letter-spacing: 0.3px;
    margin-bottom: 4px;
  }}
  .brand-sub {{
    font-size: 0.82rem;
    color: #94A3B8;
    margin-bottom: 20px;
    padding-bottom: 14px;
    border-bottom: 1px solid rgba(255,255,255,0.12);
  }}
  .nav-list {{ list-style: none; padding: 0; margin: 0; }}
  .nav-list li {{ margin-bottom: 6px; }}
  .nav-list a {{
    display: block;
    color: #CBD5E1;
    text-decoration: none;
    padding: 9px 12px;
    border-radius: 8px;
    font-size: 0.92rem;
    font-weight: 500;
    transition: background 0.15s, color 0.15s;
  }}
  .nav-list a:hover, .nav-list a.active {{
    background: rgba(255,255,255,0.14);
    color: #FFFFFF;
  }}
  .sidebar-footer {{
    margin-top: 26px;
    padding-top: 14px;
    border-top: 1px solid rgba(255,255,255,0.12);
    font-size: 0.78rem;
    color: #94A3B8;
  }}
  main.content {{
    margin-left: 280px;
    flex: 1;
    padding: 32px 42px 64px;
    max-width: 1140px;
  }}
  .hero {{
    background: linear-gradient(135deg, var(--navy) 0%, #0F4C75 100%);
    color: #FFFFFF;
    padding: 28px 32px;
    border-radius: 14px;
    margin-bottom: 28px;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
  }}
  .hero h1 {{ margin: 0 0 8px; font-size: 1.85rem; }}
  .hero p {{ margin: 0 0 14px; color: #E2E8F0; font-size: 1rem; }}
  .badges {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .badge {{
    display: inline-block;
    padding: 4px 10px;
    border-radius: 999px;
    background: rgba(255,255,255,0.16);
    color: #FFFFFF;
    font-size: 0.8rem;
    font-weight: 600;
  }}
  section {{
    background: var(--card);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 24px 28px;
    margin-bottom: 24px;
    box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
  }}
  section h2 {{
    margin-top: 0;
    color: var(--navy);
    font-size: 1.35rem;
    padding-bottom: 8px;
    border-bottom: 2px solid #E2E8F0;
  }}
  section h3 {{ color: #0F172A; font-size: 1.05rem; margin-top: 18px; }}
  .grid-2 {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
    gap: 14px;
    margin: 14px 0;
  }}
  .feat-card {{
    background: #F8FAFC;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
  }}
  .feat-card strong {{ color: var(--navy); display: block; margin-bottom: 4px; }}
  .callout {{
    border-left: 4px solid var(--tip-border);
    background: var(--tip-bg);
    padding: 13px 16px;
    border-radius: 0 8px 8px 0;
    margin: 14px 0;
    font-size: 0.94rem;
  }}
  .callout.warn {{ border-left-color: var(--warn-border); background: var(--warn-bg); }}
  .callout.ok {{ border-left-color: var(--ok-border); background: var(--ok-bg); }}
  .steps {{ counter-reset: step; list-style: none; padding-left: 0; }}
  .steps li {{
    counter-increment: step;
    position: relative;
    padding-left: 38px;
    margin-bottom: 12px;
  }}
  .steps li::before {{
    content: counter(step);
    position: absolute;
    left: 0; top: 2px;
    width: 26px; height: 26px;
    border-radius: 50%;
    background: var(--navy);
    color: #FFFFFF;
    font-size: 0.85rem;
    font-weight: 700;
    display: flex;
    align-items: center;
    justify-content: center;
  }}
  figure {{
    margin: 18px 0;
    background: #F1F5F9;
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px;
    text-align: center;
  }}
  figure img {{
    max-width: 100%;
    height: auto;
    border-radius: 6px;
    border: 1px solid #CBD5E1;
    cursor: zoom-in;
    display: block;
    margin: 0 auto;
  }}
  figcaption {{
    margin-top: 8px;
    font-size: 0.86rem;
    color: var(--muted);
    font-weight: 500;
  }}
  code {{
    background: #F1F5F9;
    padding: 2px 6px;
    border-radius: 5px;
    font-family: Consolas, "Cascadia Code", monospace;
    font-size: 0.88em;
    color: #0F172A;
  }}
  pre {{
    background: #0F172A;
    color: #E2E8F0;
    padding: 14px 16px;
    border-radius: 8px;
    overflow-x: auto;
    font-size: 0.88rem;
  }}
  pre code {{ background: transparent; color: inherit; padding: 0; }}
  table {{
    width: 100%;
    border-collapse: collapse;
    margin: 12px 0;
    font-size: 0.92rem;
  }}
  th, td {{
    border: 1px solid var(--border);
    padding: 10px 12px;
    text-align: left;
  }}
  th {{ background: #F1F5F9; color: var(--navy); }}
  .lightbox {{
    display: none;
    position: fixed;
    inset: 0;
    background: rgba(15, 23, 42, 0.88);
    z-index: 100;
    align-items: center;
    justify-content: center;
    padding: 24px;
    cursor: zoom-out;
  }}
  .lightbox.open {{ display: flex; }}
  .lightbox img {{
    max-width: 96vw;
    max-height: 92vh;
    border-radius: 8px;
    box-shadow: 0 20px 50px rgba(0,0,0,0.5);
  }}
  @media (max-width: 900px) {{
    body {{ flex-direction: column; }}
    aside.sidebar {{
      position: relative;
      width: 100%;
      height: auto;
    }}
    main.content {{ margin-left: 0; padding: 20px 16px 48px; }}
  }}
</style>
</head>
<body>
  <aside class="sidebar">
    <div class="brand">PDF Document Manager</div>
    <div class="brand-sub">Phiên bản v1.3.0 • Smart Filing &amp; Deferred AI</div>
    <ul class="nav-list">
      <li><a href="#tong-quan" class="active">1. Tổng quan nâng cấp v1.3.0</a></li>
      <li><a href="#cay-thu-muc">2. Cây Thư mục Chuẩn 9 nhánh &amp; Undo Move</a></li>
      <li><a href="#hang-doi-ai">3. Hàng đợi Chờ AI khi mất mạng</a></li>
      <li><a href="#quet-giam-sat">4. Quét &amp; Giám sát tự động</a></li>
      <li><a href="#ra-soat-pdf">5. Review 3 cột &amp; Chuỗi liên kết VB</a></li>
      <li><a href="#cai-dat-multikey">6. Cài đặt AI, Multi-Key &amp; Auto-Update</a></li>
      <li><a href="#sao-luu-sha256">7. Sao lưu WAL &amp; Bảo mật dữ liệu</a></li>
    </ul>
    <div class="sidebar-footer">
      Tài liệu đóng gói độc lập (Self-Contained HTML).<br>
      Toàn bộ minh họa sử dụng dữ liệu mẫu giả lập.<br>
      Bấm vào bất kỳ hình ảnh nào để phóng to.
    </div>
  </aside>

  <main class="content">
    <div class="hero">
      <h1>Hướng dẫn sử dụng PDF Document Manager v1.3.0</h1>
      <p>Phần mềm Windows Desktop Tiếng Việt chuyên dụng cho <strong>Ban Quản lý dự án hạ tầng xây dựng</strong> — nổi bật với <strong>Kiến trúc Cây 9 Thư mục Dự án Chuẩn &amp; Tự động Phân loại có Hoàn tác (Undo Move)</strong>, <strong>Hàng đợi Chờ AI khi mất mạng &amp; Tự động xử lý bù khi có mạng</strong>, <strong>Cô lập đa Dự án &amp; Thông báo riêng từng Dự án</strong> và <strong>Cập nhật tự động an toàn 100% dữ liệu</strong>.</p>
      <div class="badges">
        <span class="badge">v1.3.0 Smart Filing &amp; Deferred AI</span>
        <span class="badge">9 Thư mục Dự án Chuẩn + Undo Move</span>
        <span class="badge">Offline AI Deferred Queue (30s Recovery)</span>
        <span class="badge">Dynamic Model Router (Gemini 3.8 / 4)</span>
        <span class="badge">Safe GitHub Updater &amp; Pre-Migration Backup</span>
      </div>
    </div>

    <section id="tong-quan">
      <h2>1. Tổng quan nâng cấp v1.3.0</h2>
      <p><strong>PDF Document Manager v1.3.0</strong> giải quyết trọn vẹn 2 bài toán thực chiến lớn nhất khi vận hành kho hồ sơ dự án xây dựng (ví dụ mẫu: <em>Ban QLDA Hạ tầng Giao thông Mẫu</em>, <em>Dự án Cầu Sông Hồng</em>, <em>Gói thầu XL-01</em>, <em>Công ty CP Xây dựng An Bình</em>):</p>
      <div class="grid-2">
        <div class="feat-card">
          <strong>🗂️ Khởi tạo 9 Thư mục Dự án Chuẩn &amp; Tự động Phân loại</strong>
          1 chạm tạo bộ 9 thư mục chuẩn hạ tầng (<code>00_Inbox_Cho_phan_loai</code> → <code>08_Van_ban_Den_Di_Chung</code>), hỗ trợ quy tắc định tuyến chỉnh sửa được, thanh trượt <strong>Ngưỡng tin cậy</strong> (mặc định <code>0.80</code>) và lịch sử <strong>Hoàn tác (Undo Move)</strong> 1 chạm.
        </div>
        <div class="feat-card">
          <strong>⏳ Hàng đợi Chờ AI khi mất mạng (Ưu tiên độ chính xác AI)</strong>
          Khi mất mạng hoặc lỗi API, văn bản mới được lập chỉ mục nhẹ vào SQLite (<code>PENDING_AI</code>) và <strong>tạm hoãn đổi tên / xếp thư mục</strong> để tránh đặt tên sai từ OCR dự phòng. Khi có mạng trở lại, bộ giám sát nền (30s) tự chạy bù AI, cập nhật liên kết, đổi tên, xếp thư mục và báo khay hệ thống theo từng dự án.
        </div>
        <div class="feat-card">
          <strong>📂 Cô lập đa Dự án &amp; Trung tâm Thông báo riêng</strong>
          Gán Tên / Mã dự án và 3 công tắc thông báo độc lập cho từng thư mục; thông báo System Tray &amp; ngăn kéo nhóm riêng theo dự án (VD: <code>[Dự án Cầu Sông Hồng] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)</code>).
        </div>
        <div class="feat-card">
          <strong>🔄 Cập nhật GitHub 1 chạm &amp; Sao lưu trước Migration</strong>
          Tự sao lưu WAL-safe vào <code>portable_data/backups/</code> trước mọi migration (<code>009</code>, <code>010</code>...) và giữ 5 bản gần nhất; tự cập nhật bản Portable mà tuyệt đối không chạm tới <code>portable_data/</code>.
        </div>
      </div>
      <div class="callout ok">
        <strong>Khởi chạy bản Portable:</strong> Giải nén gói phát hành và nhấp đúp <code>PDFDocumentManager.exe</code>. Mọi cơ sở dữ liệu, cấu hình và cache lưu độc lập trong thư mục <code>portable_data\\</code> (hoặc <code>%LOCALAPPDATA%\\PDF_Document_Manager</code>).
      </div>
    </section>

    <section id="cay-thu-muc">
      <h2>2. Cây Thư mục Dự án Chuẩn (9 nhánh) &amp; Tự động Phân loại có Hoàn tác</h2>
      <p>Mở tab <strong>ĐỔI TÊN &amp; LƯU TRỮ</strong> (hoặc mục <strong>Cây Thư mục &amp; Phân loại</strong> trong <strong>CÀI ĐẶT</strong>) và bấm <strong>Khởi tạo Hệ thống Thư mục Dự án Chuẩn...</strong>:</p>
      <ol class="steps">
        <li>Chọn nhanh một trong 3 bộ mẫu giả lập (<code>DA-CAU-SH</code> — Dự án Cầu Sông Hồng, <code>CT-BAC-NAM</code> — Dự án Cao tốc Bắc Nam Đoạn Mẫu, <code>KDT-MOI</code> — Dự án Hạ tầng Khu Đô thị Mới) hoặc nhập thông tin dự án của bạn gồm: <em>Mã dự án, Tên dự án, Từ khóa nhận diện, Tiền tố Hợp đồng / Gói thầu (VD: XL-01, TV-01)</em> và <em>Thư mục gốc Kho lưu trữ</em>.</li>
        <li>Bấm <strong>🚀 Lưu Dự án &amp; Khởi tạo 9 Thư mục Chuẩn</strong> để tạo ngay 9 nhánh thư mục chuẩn hạ tầng:
          <code>00_Inbox_Cho_phan_loai</code>, <code>01_Phap_ly_Chu_truong_Dau_tu</code>, <code>02_Thiet_ke_Du_toan_Tham_dinh</code>, <code>03_Dau_thau_Hop_dong</code>, <code>04_Giai_phong_Mat_bang_Tai_dinh_cu</code>, <code>05_Quan_ly_Chat_luong_Thi_cong</code>, <code>06_Tien_do_Bao_cao_Giao_ban</code>, <code>07_Thanh_quyet_toan_Giai_ngan</code>, <code>08_Van_ban_Den_Di_Chung</code>.</li>
        <li>Chỉnh sửa trực tiếp quy tắc định tuyến theo Loại văn bản, Nhóm hồ sơ và Từ khóa ngay trong bảng quy tắc nếu cần.</li>
        <li>Bật tùy chọn <strong>Tự động đổi tên &amp; xếp thư mục khi có file mới</strong> và điều chỉnh thanh trượt <strong>Ngưỡng tin cậy</strong> (mặc định <code>0.80</code>). Các tệp chưa đủ ngưỡng sẽ được xếp an toàn vào <code>00_Inbox_Cho_phan_loai</code>.</li>
        <li>Bất kỳ lúc nào cần hoàn nguyên vị trí tệp, chọn dòng trong bảng <strong>Lịch sử Tự động Phân loại</strong> và bấm <strong>↩ Hoàn tác (Undo Move)</strong> — tệp và dữ liệu SQLite / FTS5 được khôi phục nguyên trạng.</li>
      </ol>
      <figure>
        <img src="{img4}" alt="Tab Đổi tên và Cây Thư mục Dự án 9 nhánh kèm Hoàn tác Undo Move">
        <figcaption>Hình 1: Tab Đổi tên &amp; Lưu trữ v1.3.0 — Bảng điều khiển Cây Thư mục &amp; Tự động Phân loại (9 thư mục chuẩn, số lượng trực tiếp, ngưỡng tin cậy 0.80 và lịch sử Hoàn tác Undo Move).</figcaption>
      </figure>
    </section>

    <section id="hang-doi-ai">
      <h2>3. Hàng đợi Chờ AI khi mất mạng &amp; Tự động phục hồi nền</h2>
      <p>Để đảm bảo tên file chuẩn hóa và phân loại thư mục luôn đạt độ chính xác cao nhất từ Gemini AI, v1.3.0 bổ sung chính sách xử lý mất mạng trong tab <strong>CÀI ĐẶT</strong>:</p>
      <ul>
        <li><strong>Tùy chọn 1 (Mặc định — Khuyên dùng): Đưa vào Hàng đợi Chờ AI (<code>Chờ AI khi có mạng</code>)</strong> — File PDF mới được lập chỉ mục nhẹ vào SQLite với trạng thái <code>PENDING_AI</code>, <strong>tạm hoãn đổi tên và xếp thư mục</strong>, đồng thời xếp vào bảng <code>ai_pending_queue</code>.</li>
        <li><strong>Tùy chọn 2: Chạy ngay bằng Offline OCR dự phòng</strong> — Dùng Windows OCR / Tesseract 5 ngay lập tức (nhãn <code>OCR_FALLBACK</code>). Sau này bạn vẫn có thể tích chọn <code>[✓]</code> các văn bản này trong <strong>DANH MỤC VĂN BẢN</strong> và bấm <strong>🔄 Đẩy vào hàng đợi chạy lại AI</strong>.</li>
        <li><strong>Trạng thái trực tiếp &amp; Xử lý bù tự động mỗi 30 giây:</strong> Khi hàng đợi khác rỗng, thanh tiêu đề hiển thị huy hiệu <code>Mất mạng — Đang chờ AI: N văn bản</code> kèm nút <strong>⚡ Xử lý hàng đợi AI ngay</strong>. Ngay khi mạng &amp; Gemini API hoạt động trở lại, hệ thống tự động chạy bù AI, cập nhật tóm tắt &amp; chuỗi liên kết, thực thi đổi tên / xếp thư mục đã hoãn và gửi thông báo System Tray riêng theo từng dự án.</li>
      </ul>
      <figure>
        <img src="{img1}" alt="Danh mục văn bản với huy hiệu Chờ AI Offline và nút Đẩy vào hàng đợi chạy lại AI">
        <figcaption>Hình 2: Tab Danh mục văn bản v1.3.0 — Huy hiệu trực tiếp 'Mất mạng — Đang chờ AI: 2 văn bản', nút 'Xử lý hàng đợi AI ngay' và nút 'Đẩy vào hàng đợi chạy lại AI'.</figcaption>
      </figure>
    </section>

    <section id="quet-giam-sat">
      <h2>4. Quét thư mục, Google Drive &amp; Giám sát tự động</h2>
      <p>Ứng dụng hỗ trợ thư mục cục bộ (<code>D:\\Kho_DuAn_Mau\\...</code>), <strong>Google Drive Desktop Stream</strong> và ổ ảo <code>subst</code> với cơ chế quét tăng dần SHA-256 và bộ giám sát Watchdog + Polling 30 giây.</p>
      <figure>
        <img src="{img2}" alt="Quét thư mục và Giám sát tự động">
        <figcaption>Hình 3: Tab Thư mục quét — Theo dõi trạng thái đa dự án, lịch sử quét và nhật ký phân luồng AI / Chờ AI Offline.</figcaption>
      </figure>
    </section>

    <section id="ra-soat-pdf">
      <h2>5. Review 3 cột &amp; Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời)</h2>
      <p>Tab <strong>REVIEW &amp; LIÊN KẾT VB</strong> tích hợp trình xem PDF độ phân giải cao, khóa trường dữ liệu (🔒), thẻ Tóm tắt điều hành (AI) và cột Chuỗi văn bản liên quan (Căn cứ / Phúc đáp / Kèm theo) cho phép bấm nhảy 1 chạm giữa các văn bản liên quan.</p>
      <figure>
        <img src="{img3}" alt="Review 3 cột và Chuỗi liên kết văn bản">
        <figcaption>Hình 4: Tab Review &amp; Liên kết VB 3 cột với dữ liệu mẫu Dự án Cầu Sông Hồng / Gói thầu XL-01.</figcaption>
      </figure>
    </section>

    <section id="cai-dat-multikey">
      <h2>6. Cài đặt AI, Chính sách Mất mạng, Multi-Key &amp; Tự động Cập nhật</h2>
      <p>Trong tab <strong>CÀI ĐẶT</strong>, bạn có thể chọn chế độ xử lý khi mất mạng (<code>Chờ AI khi có mạng</code> hoặc <code>Offline OCR dự phòng</code>), bật <strong>Dynamic Model Router</strong>, dùng trình tự động tạo nhiều Gemini API Key đa Project, cấu hình <strong>Cây Thư mục &amp; Tự động Phân loại</strong> và bấm <strong>Kiểm tra &amp; Cập nhật phiên bản mới</strong>.</p>
      <figure>
        <img src="{img5}" alt="Cài đặt AI và Chính sách mất mạng v1.3.0">
        <figcaption>Hình 5: Tab Cài đặt v1.3.0 — Chế độ xử lý khi mất mạng / lỗi API, Dynamic Model Router và trình tự động tạo nhiều API Key (vùng khóa đã được làm mờ bảo mật).</figcaption>
      </figure>
    </section>

    <section id="sao-luu-sha256">
      <h2>7. Sao lưu WAL, Pre-Migration Backup &amp; Bảo mật dữ liệu</h2>
      <p>Mọi API Key và dữ liệu SQLite chỉ lưu cục bộ trên máy của bạn; bản phát hành Portable luôn xuất xưởng với <code>portable_data/config.json</code> trống (<code>api_keys = []</code>) và 0 tệp dữ liệu cá nhân. Trước mọi bước nâng cấp schema (<code>009</code>, <code>010</code>...), phần mềm tự động sao lưu CSDL WAL-safe vào <code>portable_data/backups/documents_pre_v*.db</code> (giữ 5 bản gần nhất).</p>
      <pre><code>Get-FileHash .\\PDF_Document_Manager_v1.3.0_Portable.zip -Algorithm SHA256</code></pre>
    </section>
  </main>

  <div class="lightbox" id="lightbox" onclick="this.classList.remove('open')">
    <img id="lightbox-img" src="" alt="Phóng to ảnh">
  </div>

  <script>
    document.querySelectorAll('figure img').forEach(img => {{
      img.addEventListener('click', () => {{
        document.getElementById('lightbox-img').src = img.src;
        document.getElementById('lightbox').classList.add('open');
      }});
    }});
    const links = Array.from(document.querySelectorAll('.nav-list a'));
    const sections = links.map(a => document.querySelector(a.getAttribute('href'))).filter(Boolean);
    window.addEventListener('scroll', () => {{
      const y = window.scrollY + 120;
      let cur = sections[0];
      for (const s of sections) {{
        if (s.offsetTop <= y) cur = s;
      }}
      links.forEach(a => a.classList.toggle('active', cur && a.getAttribute('href') === '#' + cur.id));
    }}, {{ passive: true }});
  </script>
</body>
</html>
"""

    OUT_HTML.write_text(html, encoding="utf-8")
    assert html.count("data:image/png;base64,") == 5
    print(f"OK {OUT_HTML.relative_to(REPO_ROOT)} -> {OUT_HTML.stat().st_size:,} bytes ({OUT_HTML.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
