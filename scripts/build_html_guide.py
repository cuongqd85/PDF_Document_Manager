"""Generate standalone self-contained docs/Huong_dan_su_dung.html with base64-embedded screenshots."""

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
<title>Hướng dẫn sử dụng — PDF Document Manager v1.2.0</title>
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
    word-break: break-all;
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
    <div class="brand-sub">Phiên bản v1.2.0 • Multi-Project &amp; Auto-Update</div>
    <ul class="nav-list">
      <li><a href="#tong-quan" class="active">1. Tổng quan v1.2.0 &amp; Đa dự án / Auto-Update</a></li>
      <li><a href="#cai-dat-multikey">2. Tự động tạo API Key &amp; Dynamic Router</a></li>
      <li><a href="#quet-giam-sat">3. Quét &amp; Giám sát tự động</a></li>
      <li><a href="#danh-muc-doi-ten">4. Danh mục, Tổng hợp AI &amp; Đổi tên Lưu trữ</a></li>
      <li><a href="#ra-soat-pdf">5. Review 3 cột &amp; Chuỗi liên kết VB</a></li>
      <li><a href="#excel-thong-bao">6. Excel 24 cột &amp; Thông báo</a></li>
      <li><a href="#sao-luu-sha256">7. Sao lưu WAL &amp; Khôi phục</a></li>
    </ul>
    <div class="sidebar-footer">
      Tài liệu đóng gói độc lập (Self-Contained HTML).<br>
      Bấm vào bất kỳ hình ảnh nào để phóng to.<br><br>
      © 2026 Nguyễn Hoàng Cường
    </div>
  </aside>

  <main class="content">
    <div class="hero">
      <h1>Hướng dẫn sử dụng PDF Document Manager v1.2.0</h1>
      <p>Phần mềm Windows Desktop Tiếng Việt chuyên dụng cho <strong>Ban Quản lý dự án (Ban QLDA)</strong> — kết hợp <strong>Cô lập đa Dự án &amp; Thông báo riêng theo từng Dự án</strong>, <strong>Cập nhật tự động qua GitHub Releases (giữ nguyên 100% dữ liệu)</strong>, <strong>Dynamic Model Router</strong>, <strong>Tự động tạo nhiều API Key (Multi-Project)</strong>, <strong>Tổng hợp ý chính AI</strong>, <strong>Chuỗi Hỏi – Trả lời / Căn cứ</strong> và <strong>100% Offline WinRT / Tesseract 5</strong>.</p>
      <div class="badges">
        <span class="badge">v1.2.0 Multi-Project &amp; Auto-Update</span>
        <span class="badge">Safe GitHub Updater &amp; Pre-Migration Backup</span>
        <span class="badge">Per-Project Filter &amp; Notification Center</span>
        <span class="badge">Dynamic Model Router (Gemini 3.8 / 4)</span>
        <span class="badge">Lưu trữ 01_Phap_ly .. 06_GPMB</span>
      </div>
    </div>

    <section id="tong-quan">
      <h2>1. Tổng quan nâng cấp v1.2.0 — Đa Dự án &amp; Cập nhật An toàn</h2>
      <p><strong>PDF Document Manager v1.2.0</strong> bổ sung kiến trúc <strong>bảo toàn dữ liệu tuyệt đối khi nâng cấp</strong> và <strong>phân tách không gian làm việc / thông báo riêng cho từng Dự án</strong> bên cạnh bộ phân loại 9+ loại hồ sơ kỹ thuật xây dựng:</p>
      <div class="grid-2">
        <div class="feat-card">
          <strong>🔄 Cập nhật GitHub 1 chạm &amp; Bảo toàn 100% dữ liệu</strong>
          Nút <strong>Kiểm tra &amp; Cập nhật phiên bản mới</strong> trong tab Cài đặt / Giới thiệu tự tải bản Portable mới và giải nén <strong>tuyệt đối bỏ qua <code>portable_data/</code></strong>; hỗ trợ di chuyển dữ liệu sang <code>%LOCALAPPDATA%\\PDF_Document_Manager</code> và tự động sao lưu CSDL trước mọi migration vào <code>backups/documents_pre_v*.db</code> (giữ 5 bản gần nhất).
        </div>
        <div class="feat-card">
          <strong>📂 Lọc tức thì theo Dự án &amp; Trung tâm Thông báo riêng</strong>
          Gán <strong>Tên / Mã Dự án</strong> và công tắc thông báo riêng (<code>Mới / Hỏa tốc / Quá hạn SLA</code>) cho từng thư mục. Thanh chọn <strong>Dự án</strong> trên đỉnh cửa sổ lọc tức thì toàn bộ Dashboard, Danh mục, Review &amp; Đổi tên; thông báo khay hệ thống &amp; ngăn kéo <strong>Trung tâm Thông báo theo Dự án</strong> nhóm chặt theo từng dự án (VD: <code>[Dự án Cầu Cẩm Lý] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)</code>).
        </div>
        <div class="feat-card">
          <strong>📐 Phân loại Hồ sơ Kỹ thuật &amp; Bản vẽ (BV)</strong>
          Nhận diện tự động <code>Hợp đồng (HĐ)</code>, <code>Phụ lục hợp đồng (PLHĐ)</code>, <code>Bản vẽ (BV)</code> (tự đọc khung tên góc dưới-phải bản vẽ khổ ngang lấy mã bản vẽ &amp; tên bản vẽ), <code>Chỉ dẫn kỹ thuật (CDKT)</code>, <code>Dự toán (DT)</code>, <code>HSMT/HSDT</code>, <code>BCKS/BCTT</code>, <code>BBNT</code>, <code>CO-CQ (CC)</code> và quy tắc tùy chỉnh (Custom Rules).
        </div>
        <div class="feat-card">
          <strong>🧠 Dynamic Model Router (Tự động theo công việc)</strong>
          Tự dò model live qua <code>client.models.list()</code> (loại bỏ hoàn toàn <code>gemini-2.5-*</code>): dùng <code>gemini-3.8-flash</code> / <code>gemini-3.5-flash-lite</code> cho quét nhanh, và <code>gemini-4-hydrogen</code> / <code>gemini-4-neon</code> (dự phòng <code>gemini-3.8-flash</code>) cho Tổng hợp ý chính &amp; Chuỗi liên kết.
        </div>
        <div class="feat-card">
          <strong>✨ Tổng hợp ý chính &amp; Độ khẩn / Thời hạn</strong>
          Tích chọn <code>[✓]</code> các văn bản cần báo cáo → bấm <strong>Tổng hợp ý chính (AI)</strong> để trích xuất tóm tắt điều hành, yêu cầu/quyết định chính, thời hạn, độ khẩn (<code>Hỏa tốc/Thượng khẩn/Khẩn/Thường</code>) và chiều văn bản (<code>Đến/Đi</code>).
        </div>
        <div class="feat-card">
          <strong>🗂️ Tab Đổi tên &amp; Lưu trữ chuẩn Ban QLDA</strong>
          Tùy biến thành phần tên file (<code>[Ngày]</code>, <code>[Loại VB]</code>, <code>[Số hiệu]</code>, <code>[Cơ quan]</code>, <code>[Trích yếu]</code>), chỉnh sửa trực tiếp từng tên đích và lưu theo 3 chế độ (In-place / Copy / Lưu trữ vào <code>01_Phap_ly</code> → <code>06_GPMB</code>).
        </div>
      </div>
      <div class="callout ok">
        <strong>Khởi chạy bản Portable:</strong> Giải nén gói phát hành và nhấp đúp <code>PDFDocumentManager.exe</code>. Mọi cơ sở dữ liệu, chuỗi liên kết, cấu hình và cache lưu độc lập trong thư mục <code>portable_data\\</code>.
      </div>
    </section>

    <section id="cai-dat-multikey">
      <h2>2. Tự động tạo nhiều API Key (Multi-Project) &amp; Dynamic Model Router</h2>
      <p>Trong tab <strong>CÀI ĐẶT</strong> phiên bản v1.1.0, bạn có thể dùng trình tự động tạo 1–5 API Key (mặc định 3) mỗi Key thuộc 1 Google Cloud Project riêng biệt để nhân 3–5× hạn mức Free Tier:</p>
      <ol class="steps">
        <li>Mở tab <strong>CÀI ĐẶT</strong> → chọn chế độ <strong><code>Tự động theo tính chất công việc (Khuyên dùng)</code></strong> (hoặc chuyển sang chọn thủ công 1 model cố định và bấm <strong>Cập nhật Model (Live)</strong>).</li>
        <li>Bấm nút <strong><code>⚡ Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng)</code></strong> → chọn số lượng key mục tiêu (1–5, mặc định 3) và bấm <strong>Bắt đầu tạo tự động</strong>.</li>
        <li>Trình duyệt Chrome/Edge sẽ mở <code>https://aistudio.google.com/apikey</code>; nếu cần đăng nhập Google / 2FA, wizard tự tạm dừng chờ bạn xác thực xong, sau đó tự lặp <em>N</em> lần <strong>Create API key → Create API key in new project</strong>, lọc trùng, kiểm tra <strong>live API ping</strong> và lưu trực tiếp vào <code>config.ai.api_keys</code>.</li>
        <li>Nếu máy chưa cài trình duyệt Playwright, wizard tự hiển thị hướng dẫn dự phòng chi tiết kèm nút mở nhanh Google AI Studio để dán key thủ công.</li>
      </ol>
      <div class="callout warn">
        <strong>Lưu ý bảo mật:</strong> Không chia sẻ công khai API Key. Mọi key chỉ được lưu cục bộ trên máy tại <code>config.json</code>.
      </div>
      <figure>
        <img src="{img5}" alt="Cài đặt Dynamic Router và Auto Key Wizard">
        <figcaption>Hình 1: Tab Cài đặt v1.1.0 — Điều phối model tự động (Dynamic Model Router), nút Tự động tạo nhiều API Key đa Project &amp; quản lý Quy tắc phân loại tùy chỉnh.</figcaption>
      </figure>
    </section>

    <section id="quet-giam-sat">
      <h2>3. Quét thư mục, Google Drive &amp; Giám sát tự động</h2>
      <p>Ứng dụng hỗ trợ cả thư mục cục bộ (<code>D:\\...</code>), <strong>Google Drive Desktop Stream (<code>G:\\My Drive\\...</code>)</strong> và ổ ảo <code>subst</code>:</p>
      <ul>
        <li><strong>Quét tăng dần (Incremental SHA-256):</strong> Tự bỏ qua các file chưa thay đổi, phát hiện file di chuyển/trùng nội dung, tuyệt đối không tự tải hàng loạt file Google Drive ở trạng thái <code>ONLINE_ONLY</code>.</li>
        <li><strong>Watchdog + PollingFallbackTimer 30 giây:</strong> Bật trong tab <strong>CÀI ĐẶT</strong> để tự động theo dõi thư mục <em>Hộp thư đến (Downloads)</em> và các <em>Thư mục dự án</em>. Khi có file PDF/DOCX mới, phần mềm tự trích xuất, cập nhật vào danh mục và ghi nối dòng vào file Excel dự án.</li>
        <li><strong>Lịch sử quét chi tiết:</strong> Bảng <em>Lịch sử quét gần đây</em> hiển thị rõ thời gian bắt đầu, hoàn tất, tổng thời lượng và tốc độ trung bình (<code>s/tệp</code>).</li>
      </ul>
      <figure>
        <img src="{img2}" alt="Quét thư mục và Giám sát tự động">
        <figcaption>Hình 2: Tab Thư mục quét — Theo dõi trạng thái Local &amp; Google Drive, lịch sử quét và thanh tiến độ xử lý đa luồng.</figcaption>
      </figure>
    </section>

    <section id="danh-muc-doi-ten">
      <h2>4. Danh mục, Tổng hợp ý chính (AI) &amp; Tab Đổi tên – Lưu trữ Ban QLDA</h2>
      <p>Tại tab <strong>DANH MỤC VĂN BẢN</strong>, bạn có thể lọc đa tiêu chí, tìm kiếm toàn văn <strong>SQLite FTS5</strong> (<code>Ctrl+K</code>), tích chọn từng văn bản ở cột <strong><code>[✓]</code></strong> và bấm <strong><code>✨ Tổng hợp ý chính (AI)</code></strong> để sinh tóm tắt điều hành, trích xuất yêu cầu/quyết định, thời hạn, độ khẩn (<code>Hỏa tốc / Thượng khẩn / Khẩn / Thường</code>) và chiều văn bản (<code>Văn bản Đến / Đi</code>).</p>
      <figure>
        <img src="{img1}" alt="Danh mục văn bản và Tổng hợp ý chính AI">
        <figcaption>Hình 3: Tab Danh mục văn bản v1.1.0 với cột chọn [✓], nút Tổng hợp ý chính (AI), Độ khẩn &amp; Chiều văn bản.</figcaption>
      </figure>
      <h3>Tab riêng Đổi tên &amp; Lưu trữ (3 chế độ lưu &amp; 6 thư mục chuẩn Ban QLDA)</h3>
      <p>Toàn bộ cấu hình đổi tên đã được tách khỏi Cài đặt sang tab chuyên biệt <strong>ĐỔI TÊN &amp; LƯU TRỮ</strong>: chọn các thành phần <code>[Ngày]</code>, <code>[Loại VB]</code>, <code>[Số hiệu]</code>, <code>[Cơ quan]</code>, <code>[Trích yếu]</code>, nhấp đúp chỉnh sửa trực tiếp từng tên file đích, tích chọn từng file và chọn 1 trong 3 chế độ: (1) Đổi tên trực tiếp tại chỗ (In-place), (2) Sao chép &amp; đổi tên sang thư mục đích, hoặc (3) Sao chép / Di chuyển phân loại tự động vào 6 thư mục chuẩn Ban QLDA (<code>01_Phap_ly</code>, <code>02_Thiet_ke_Du_toan</code>, <code>03_Dau_thau_Hop_dong</code>, <code>04_Thi_cong_QLCL</code>, <code>05_Thanh_quyet_toan</code>, <code>06_GPMB</code>).</p>
      <figure>
        <img src="{img4}" alt="Tab Đổi tên và Lưu trữ Ban QLDA">
        <figcaption>Hình 4: Tab Đổi tên &amp; Lưu trữ — Tùy chỉnh thành phần tên file, sửa trực tiếp tên đích và phân loại tự động vào cây thư mục Ban QLDA.</figcaption>
      </figure>
    </section>

    <section id="ra-soat-pdf">
      <h2>5. Review 3 cột &amp; Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời)</h2>
      <p>Tab <strong>REVIEW &amp; LIÊN KẾT VB</strong> được thiết kế dạng 3 cột chuyên sâu cho cán bộ tổng hợp và Lãnh đạo Ban QLDA:</p>
      <ul>
        <li><strong>Cột trái:</strong> Danh sách văn bản lọc theo trạng thái rà soát hoặc trạng thái phản hồi kèm huy hiệu màu (<strong><code>Đã trả lời</code></strong>, <strong><code>Chờ xử lý</code></strong>, <strong><code>Quá hạn</code></strong>) và độ khẩn.</li>
        <li><strong>Cột giữa:</strong> Trình xem PDF độ phân giải cao kết hợp 2 thẻ <em>Metadata &amp; Khóa trường (🔒)</em> và <em>✨ Tóm tắt điều hành (AI)</em> ngay bên dưới.</li>
        <li><strong>Cột phải:</strong> <strong>Chuỗi văn bản liên quan (Căn cứ / Hỏi – Trả lời)</strong> tự động trích xuất toàn bộ số hiệu viện dẫn (<code>Căn cứ...</code>, <code>Phúc đáp / Trả lời công văn số...</code>, <code>Kèm theo...</code>), bấm 1 chạm để nhảy nhanh giữa văn bản gốc và văn bản trả lời, đồng thời tự động chuyển văn bản đến sang <strong><code>Đã trả lời</code></strong> khi phát hiện văn bản đi phúc đáp khớp số hiệu.</li>
      </ul>
      <figure>
        <img src="{img3}" alt="Review 3 cột và Chuỗi liên kết văn bản">
        <figcaption>Hình 5: Tab Review &amp; Liên kết VB 3 cột — Huy hiệu Đã trả lời / Chờ xử lý / Quá hạn, xem trước PDF + Metadata và Chuỗi Căn cứ / Phúc đáp.</figcaption>
      </figure>
    </section>

    <section id="excel-thong-bao">
      <h2>6. Xuất Excel 24 cột (Tô màu Độ khẩn &amp; Quá hạn) &amp; Thông báo Khay hệ thống</h2>
      <ul>
        <li><strong>Excel 24 cột điều hành &amp; Hyperlink Unicode:</strong> Bên cạnh 18 cột danh mục hành chính gốc, bản v1.1.0 bổ sung 6 cột quản trị: <em>Chiều văn bản</em>, <em>Độ khẩn</em> (tô đỏ <code>Hỏa tốc</code>, tô vàng <code>Thượng khẩn/Khẩn</code>), <em>Trạng thái phản hồi</em> (tô đỏ <code>Quá hạn</code>, tô xanh <code>Đã trả lời</code>), <em>Tổng hợp ý chính (AI)</em>, <em>Yêu cầu / Quyết định chính</em> và <em>Thời hạn / Đơn vị thực hiện</em> — đi kèm link mở thẳng file PDF gốc.</li>
        <li><strong>Hàng đợi chống khóa Excel:</strong> Nếu file <code>Danh_muc_van_ban.xlsx</code> đang được mở bởi Microsoft Excel khi Watcher chạy, dòng mới sẽ tự động xếp vào bảng SQLite <code>pending_excel_exports</code> và ghi bù ngay khi bạn đóng Excel.</li>
        <li><strong>Thông báo chủ động (System Tray &amp; NotificationService):</strong> Thu nhỏ xuống khay hệ thống Windows khi đóng cửa sổ, phát âm báo nhẹ khi hoàn tất và hiển thị cảnh báo xoay vòng key / hết quota HTTP 429.</li>
      </ul>
    </section>

    <section id="sao-luu-sha256">
      <h2>7. Sao lưu / Khôi phục an toàn WAL &amp; Mã kiểm tra SHA-256</h2>
      <p>Trong tab <strong>CÀI ĐẶT → Sao lưu &amp; Khôi phục dữ liệu</strong>, bạn có thể tạo gói sao lưu <code>.zip</code> bất kỳ lúc nào (dùng SQLite Online Backup API an toàn với chế độ WAL, gồm CSDL metadata + OCR cache + <code>config.json</code>, không sao chép file PDF gốc). Trước khi khôi phục, phần mềm tự động kiểm tra toàn vẹn ZIP và tạo bản dự phòng <code>pre_restore_*.zip</code>.</p>
      <table>
        <thead>
          <tr><th>Tệp phát hành</th><th>Mã kiểm tra SHA-256</th></tr>
        </thead>
        <tbody>
          <tr>
            <td><code>PDF_Document_Manager_v1.0.0_Portable.zip</code></td>
            <td><code>1fad6630bd7fd7fda00f8de0d3bbb6d14e9a109a410bcb0a9c9279fc1868cf38</code></td>
          </tr>
        </tbody>
      </table>
      <pre><code>Get-FileHash .\\PDF_Document_Manager_v1.0.0_Portable.zip -Algorithm SHA256</code></pre>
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
