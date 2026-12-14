"""Generate standalone self-contained docs/Huong_dan_su_dung.html (v2.0.3) with download links & sanitized screenshots."""

from __future__ import annotations

import base64
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SS_DIR = REPO_ROOT / "docs" / "screenshots"
OUT_HTML = REPO_ROOT / "docs" / "Huong_dan_su_dung.html"

RELEASE_TAG = "v2.0.3"
RELEASE_PAGE_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/tag/{RELEASE_TAG}"
SETUP_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/download/{RELEASE_TAG}/PDF_Document_Manager_{RELEASE_TAG}_Setup.exe"
PORTABLE_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/download/{RELEASE_TAG}/PDF_Document_Manager_{RELEASE_TAG}_Portable.zip"
PATCH_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/download/{RELEASE_TAG}/PDF_Document_Manager_{RELEASE_TAG}_AppPatch.zip"
SOURCE_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/download/{RELEASE_TAG}/PDF_Document_Manager_{RELEASE_TAG}_Source.zip"
SHA_URL = f"https://github.com/cuongqd85/PDF_Document_Manager/releases/download/{RELEASE_TAG}/SHA256SUMS_{RELEASE_TAG}.txt"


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
<title>Giới thiệu &amp; Hướng dẫn sử dụng — PDF Document Manager v2.0.0</title>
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
    width: 285px;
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
    font-size: 0.91rem;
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
    margin-left: 285px;
    flex: 1;
    padding: 32px 42px 64px;
    max-width: 1160px;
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
  .hero p {{ margin: 0 0 16px; color: #E2E8F0; font-size: 1rem; }}
  .hero-actions {{
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    margin-bottom: 16px;
  }}
  .btn {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 10px 16px;
    border-radius: 9px;
    font-weight: 700;
    font-size: 0.92rem;
    text-decoration: none;
    transition: transform 0.12s, opacity 0.12s;
  }}
  .btn:hover {{ transform: translateY(-1px); opacity: 0.95; }}
  .btn-primary {{ background: #22C55E; color: #052E16; }}
  .btn-secondary {{ background: #38BDF8; color: #082F49; }}
  .btn-outline {{
    background: rgba(255,255,255,0.14);
    color: #FFFFFF;
    border: 1px solid rgba(255,255,255,0.3);
  }}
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
  .dl-grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 14px;
    margin: 14px 0;
  }}
  .dl-card {{
    background: #F8FAFC;
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 16px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 10px;
  }}
  .dl-card.featured {{
    border-color: #22C55E;
    background: #F0FDF4;
  }}
  .dl-card h4 {{ margin: 0 0 4px; color: var(--navy); font-size: 1.02rem; }}
  .dl-meta {{ font-size: 0.84rem; color: var(--muted); }}
  .dl-link {{
    display: inline-block;
    text-align: center;
    padding: 9px 12px;
    border-radius: 8px;
    background: var(--navy);
    color: #FFFFFF;
    text-decoration: none;
    font-weight: 700;
    font-size: 0.88rem;
  }}
  .dl-card.featured .dl-link {{ background: #16A34A; }}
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
    <div class="brand-sub">Phiên bản v2.0.0 • Ban QLDA &amp; AI Vision</div>
    <ul class="nav-list">
      <li><a href="#tinh-nang" class="active">1. Giới thiệu &amp; Tính năng chính</a></li>
      <li><a href="#tai-xuong">2. Tải xuống &amp; Cài đặt nhanh</a></li>
      <li><a href="#cai-dat-multikey">3. Thiết lập API Gemini (Quan trọng nhất)</a></li>
      <li><a href="#hang-doi-ai">4. Quét theo Folder &amp; Hàng đợi AI</a></li>
      <li><a href="#dat-ten-chuan">5. Đặt tên chuẩn &amp; Chuột phải Explorer</a></li>
      <li><a href="#ra-soat-pdf">6. Quản lý, Sửa thông tin &amp; Gửi AI</a></li>
      <li><a href="#cay-thu-muc">7. Cây Thư mục 9 nhánh &amp; Undo</a></li>
      <li><a href="#sao-luu-bao-mat">8. Sao lưu, Bảo mật &amp; Ủng hộ</a></li>
    </ul>
    <div class="sidebar-footer">
      Tài liệu đóng gói độc lập (Self-Contained HTML).<br>
      Copyright © 2026 Nguyễn Hoàng Cường.<br>
      Bấm vào hình ảnh bất kỳ để phóng to.
    </div>
  </aside>

  <main class="content">
    <div class="hero">
      <h1>PDF Document Manager v2.0.0</h1>
      <p>Phần mềm Windows chuyên dụng cho <strong>Ban Quản lý dự án hạ tầng xây dựng</strong> — Quét hồ sơ &amp; bản vẽ CAD siêu tốc, Trích xuất AI Vision đa nhà cung cấp (hỗ trợ cả văn bản song ngữ Trung–Việt), Chuẩn hóa tên file thông minh, Menu chuột phải Windows Explorer và Xuất Excel kèm link PDF gốc.</p>
      <div class="hero-actions">
        <a class="btn btn-primary" href="{SETUP_URL}" target="_blank" rel="noopener">⬇ Tải Bộ cài Setup.exe (80.58 MB)</a>
        <a class="btn btn-secondary" href="{PORTABLE_URL}" target="_blank" rel="noopener">📦 Tải bản Portable.zip (110.73 MB)</a>
        <a class="btn btn-outline" href="{PATCH_URL}" target="_blank" rel="noopener">⚡ Tải bản vá AppPatch (20.78 MB)</a>
        <a class="btn btn-outline" href="{RELEASE_PAGE_URL}" target="_blank" rel="noopener">🔗 Trang GitHub Release v2.0.0</a>
      </div>
      <div class="badges">
        <span class="badge">v2.0.0 Chính thức</span>
        <span class="badge">Windows 10 / 11 64-bit</span>
        <span class="badge">Quét CAD/FS 1 lượt siêu tốc</span>
        <span class="badge">AI Vision Song ngữ Trung–Việt</span>
        <span class="badge">Menu chuột phải Explorer</span>
        <span class="badge">100% Read-Only &amp; Bảo mật DPAPI</span>
      </div>
    </div>

    <section id="tinh-nang">
      <h2>1. Giới thiệu &amp; Các tính năng chính</h2>
      <p><strong>PDF Document Manager v2.0.0</strong> giúp kỹ sư, chuyên viên Ban QLDA tự động hóa toàn bộ quy trình từ quét file PDF thô đến chuẩn hóa tên, tra cứu và lưu trữ kho hồ sơ dự án (mở PDF hoàn toàn ở chế độ <em>Read-Only</em>, không bao giờ làm hỏng file gốc):</p>
      <div class="grid-2">
        <div class="feat-card">
          <strong>📂 Quét &amp; Trích xuất thông minh theo Folder</strong>
          Quét hàng loạt thư mục cục bộ, Google Drive Desktop hoặc ổ ảo <code>subst</code>. Đọc PDF 1 lượt siêu tốc kể cả bản vẽ CAD &amp; Báo cáo FS hàng trăm MB; tự trích xuất <em>Số VB, Ngày, Loại, Cơ quan, Người ký, Trích yếu, Kính gửi</em> (hỗ trợ cả văn bản song ngữ Trung–Việt <code>LCHNHP</code>).
        </div>
        <div class="feat-card">
          <strong>✏️ Scan đổi tên văn bản &amp; Chuột phải Windows Explorer</strong>
          Tự động đặt tên file chuẩn Ban QLDA (<code>YYMMDD_...</code>, <code>HSTKKT</code>, <code>TKBVTC</code>, <code>BCTD-CQLXD</code>, <code>PLHD</code>, <code>BBLV</code>...), lọc bỏ file đã chuẩn. Có thể chọn 1 hoặc nhiều file PDF / thư mục ngoài Windows Explorer → chuột phải để trích xuất lại và đổi tên tức thì kèm nút <strong>Hoàn tác</strong>.
        </div>
        <div class="feat-card">
          <strong>🔍 Quản lý, Bổ sung thông tin &amp; Tìm kiếm toàn văn</strong>
          Xem PDF song song để sửa/bổ sung metadata, khóa trường (🔒) chống ghi đè, duyệt đạt hàng loạt trên mọi trang, liên kết chuỗi văn bản (<em>Căn cứ / Phúc đáp</em>), tìm kiếm toàn văn FTS5 tức thì, copy/kéo-thả thẳng sang Gemini/ChatGPT và xuất Excel kèm link mở PDF gốc.
        </div>
        <div class="feat-card">
          <strong>🗂️ Tổ chức kho hồ sơ 9 nhánh &amp; Tự động hóa nền</strong>
          Khởi tạo cây 9 thư mục chuẩn hạ tầng có Hoàn tác (<em>Undo Move</em>), giám sát thư mục nền phát hiện file mới, tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống) và đồng bộ dữ liệu dùng chung giữa bản Portable và bản cài <code>Setup.exe</code>.
        </div>
      </div>
    </section>

    <section id="tai-xuong">
      <h2>2. Tải xuống &amp; Cài đặt nhanh</h2>
      <p>Chọn gói phù hợp với nhu cầu (không cần cài Python hay Tesseract rời — mọi thành phần offline đã đóng gói sẵn):</p>
      <div class="dl-grid">
        <div class="dl-card featured">
          <div>
            <h4>💻 Bộ cài Windows (Setup.exe)</h4>
            <div class="dl-meta">Dung lượng: <strong>80.58 MB</strong> • Khuyên dùng cho máy làm việc cố định. Cài đặt 1 chạm không cần quyền Admin, hỗ trợ tự khởi động cùng Windows &amp; menu chuột phải Explorer.</div>
          </div>
          <a class="dl-link" href="{SETUP_URL}" target="_blank" rel="noopener">⬇ Tải Setup v2.0.0 (.exe)</a>
        </div>
        <div class="dl-card">
          <div>
            <h4>📦 Bản Portable (.zip)</h4>
            <div class="dl-meta">Dung lượng: <strong>110.73 MB</strong> • Giải nén là chạy ngay, mang theo USB hoặc thư mục làm việc. Hỗ trợ gắn menu chuột phải &amp; tự khởi động không cần Admin.</div>
          </div>
          <a class="dl-link" href="{PORTABLE_URL}" target="_blank" rel="noopener">⬇ Tải Portable v2.0.0 (.zip)</a>
        </div>
        <div class="dl-card">
          <div>
            <h4>⚡ Bản vá nhanh Delta (AppPatch.zip)</h4>
            <div class="dl-meta">Dung lượng: <strong>20.78 MB</strong> • Dành cho người dùng đang chạy <code>v1.4.19+</code> (hoặc bấm <em>Kiểm tra cập nhật</em> ngay trong app để tự nâng cấp giữ nguyên dữ liệu).</div>
          </div>
          <a class="dl-link" href="{PATCH_URL}" target="_blank" rel="noopener">⬇ Tải AppPatch v2.0.0 (.zip)</a>
        </div>
      </div>
      <p class="dl-meta">
        Liên kết bổ sung: <a href="{RELEASE_PAGE_URL}" target="_blank" rel="noopener">Trang phát hành GitHub v2.0.0</a> •
        <a href="{SOURCE_URL}" target="_blank" rel="noopener">Mã nguồn Source.zip (2.88 MB)</a> •
        <a href="{SHA_URL}" target="_blank" rel="noopener">Bảng kiểm toàn vẹn SHA256SUMS_v2.0.0.txt</a>
      </p>
      <ol class="steps">
        <li><strong>Cài đặt hoặc Giải nén:</strong> Chạy <code>PDF_Document_Manager_v2.0.0_Setup.exe</code> (Next → Finish) hoặc giải nén <code>PDF_Document_Manager_v2.0.0_Portable.zip</code> và mở <code>PDFDocumentManager.exe</code>.</li>
        <li><strong>Đồng bộ dữ liệu giữa Portable và bản Setup .exe:</strong> Nếu chuyển từ Portable sang Setup (hoặc dùng song song cả 2 trên cùng máy), vào <strong>CÀI ĐẶT → Nơi lưu dữ liệu</strong>, tích <code>Lưu dữ liệu tại AppData (%LOCALAPPDATA%\\PDF_Document_Manager)</code> và bấm <strong>Áp dụng &amp; Di chuyển dữ liệu</strong> — toàn bộ API Key và CSDL sẽ dùng chung tức thì.</li>
        <li><strong>Bật Tự khởi động &amp; Thu nhỏ im lặng:</strong> Trong <strong>CÀI ĐẶT</strong>, tích <code>☑ Tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống)</code>. Khi bấm <code>X</code> đóng cửa sổ, app tự thu nhỏ êm xuống khay và giải phóng RAM nền.</li>
      </ol>
    </section>

    <section id="cai-dat-multikey">
      <h2>3. Thiết lập API Key Gemini &amp; Khắc phục hạn chế (Bước quan trọng nhất sau khi cài)</h2>
      <p><strong>API Key là "linh hồn" quyết định tốc độ và độ chính xác của phần mềm.</strong> Mặc định app có sẵn <em>Free Vision Proxy</em> (50 lượt/ngày để dùng thử ngay), nhưng sau khi cài xong bạn nên nạp ngay <strong>API Key Google Gemini miễn phí</strong> để chạy ổn định và nhanh gấp 8 lần:</p>

      <h3>3.1. Các bước tạo tài khoản &amp; lấy API Key Gemini (Miễn phí, không cần thẻ)</h3>
      <ol class="steps">
        <li><strong>Dùng Gmail cá nhân (<code>@gmail.com</code>):</strong> Tuyệt đối <strong>không dùng email công ty / cơ quan / trường học</strong> (Google Workspace) vì đa số quản trị viên IT tắt sẵn quyền dùng Google AI Studio. Nếu trình duyệt đang đăng nhập email công ty, hãy mở <strong>Cửa sổ Ẩn danh (<code>Ctrl+Shift+N</code>)</strong> hoặc chuyển sang hồ sơ Chrome cá nhân.</li>
        <li><strong>Đăng nhập Google AI Studio:</strong> Mở địa chỉ <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener"><code>https://aistudio.google.com/apikey</code></a> bằng Gmail cá nhân. Lần đầu truy cập, tích chọn đồng ý Điều khoản sử dụng (<em>Terms of Service</em>) và bấm tiếp tục.</li>
        <li><strong>Tạo Key mới:</strong> Bấm nút <strong>Create API key</strong> (góc trên bên phải) → chọn <strong>Create API key in new project</strong>. Chờ 3–5 giây hệ thống sẽ sinh ra chuỗi mã bắt đầu bằng <code>AIzaSy...</code> → bấm <strong>Copy</strong>.</li>
        <li><strong>Mẹo nhân 3×–5× hạn mức miễn phí:</strong> Trong cùng tài khoản hoặc trên 2–3 Gmail cá nhân khác nhau, lặp lại bước <em>Create API key in new project</em> để lấy <strong>3–5 Key</strong> (mỗi Project có hạn mức lượt/phút riêng).</li>
        <li><strong>Dán vào phần mềm:</strong> Mở tab <strong>CÀI ĐẶT → Cấu hình AI Hub</strong> → bấm <strong>📋 Dán &amp; Kiểm tra hàng loạt từ Clipboard</strong> (hoặc dán từng Key mỗi dòng 1 mã vào ô Gemini) → bấm <strong>Kiểm tra Key</strong>. Giữ model mặc định <code>gemini-flash-lite-latest</code> để chạy nhanh và ổn định nhất.</li>
      </ol>

      <figure>
        <img src="{img5}" alt="Cài đặt AI Multi-Key và kiểm tra kết nối trong PDF Document Manager">
        <figcaption>Hình 1: Tab Cài đặt — Ô nhập nhiều API Key Gemini, nút Dán từ Clipboard và bổ sung Groq / OpenRouter / Ollama dự phòng.</figcaption>
      </figure>

      <h3>3.2. Cách khắc phục khi tài khoản Google bị hạn chế hoặc báo lỗi</h3>
      <table>
        <thead>
          <tr>
            <th>Tình huống / Thông báo lỗi gặp phải</th>
            <th>Nguyên nhân chính</th>
            <th>Cách khắc phục nhanh</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td><strong>Không vào được AI Studio / nút <em>Create API key</em> bị mờ</strong><br>(<code>Your administrator has disabled...</code>)</td>
            <td>Đang đăng nhập bằng email công ty/trường học (Workspace) hoặc tài khoản Google khai báo dưới 18 tuổi.</td>
            <td>Mở <strong>Cửa sổ Ẩn danh</strong>, đăng nhập bằng <strong>Gmail cá nhân <code>@gmail.com</code></strong> (kiểm tra ngày sinh trong <a href="https://myaccount.google.com/personal-info" target="_blank" rel="noopener">Google Account</a> phải đủ &ge; 18 tuổi) rồi vào lại <code>aistudio.google.com/apikey</code>.</td>
          </tr>
          <tr>
            <td><strong>Báo lỗi không tạo được Project / <code>Permission denied</code> / <code>limit: 0</code></strong></td>
            <td>Project mặc định bị treo quyền hoặc chưa bật <em>Generative Language API</em> trên Google Cloud.</td>
            <td>1) Chọn <strong>Create API key in new project</strong> thay vì chọn Project cũ.<br>2) Nếu vẫn lỗi: vào <a href="https://console.cloud.google.com/" target="_blank" rel="noopener">Google Cloud Console</a> → tạo Project mới → vào <em>APIs &amp; Services → Enable APIs</em> → tìm <strong>Generative Language API</strong> bấm <strong>Enable</strong> → quay lại AI Studio lấy Key theo Project đó.</td>
          </tr>
          <tr>
            <td><strong>Báo lỗi <code>User location is not supported</code></strong></td>
            <td>Máy đang bật VPN/Proxy đặt IP ở quốc gia bị hạn chế, hoặc IP mạng văn phòng bị nhận diện nhầm vùng.</td>
            <td>Tắt VPN/Proxy (Việt Nam được hỗ trợ trực tiếp), hoặc chuyển sang 4G/hotspot trong lúc vào tạo Key.</td>
          </tr>
          <tr>
            <td><strong>Hay bị <code>429 Quota exceeded</code> / chậm khi quét nghìn file</strong></td>
            <td>Gói Free giới hạn số lượt/phút (RPM) và lượt/ngày (RPD) trên mỗi Project.</td>
            <td>1) Dán <strong>3–5 Key Gemini</strong> từ các Project/Gmail khác nhau.<br>2) Thêm miễn phí <strong>Groq</strong> (<a href="https://console.groq.com/keys" target="_blank" rel="noopener">console.groq.com/keys</a>, mã <code>gsk_...</code>) và <strong>OpenRouter</strong> (<a href="https://openrouter.ai/keys" target="_blank" rel="noopener">openrouter.ai/keys</a>, mã <code>sk-or-v1-...</code>) để app tự chia tải &amp; trượt dự phòng.<br>3) Hoặc bật <em>Billing (Pay-as-you-go)</em> trên Google Cloud cho 1 Project (chi phí <code>flash-lite</code> rất rẻ, hết giới hạn Free).</td>
          </tr>
          <tr>
            <td><strong>Báo <code>HTTP 503</code> hoặc <code>[WinError 10053]</code> khi đang chạy</strong></td>
            <td>Máy chủ Google quá tải nhất thời (503) hoặc tường lửa/mạng chập chờn ngắt kết nối (10053).</td>
            <td>App tự thử lại và tự đẩy các file lỗi mạng sang hàng đợi <code>PENDING_AI</code> (không mất tiến độ). Kiểm tra mạng ổn định rồi bấm <strong>⚡ Xử lý hàng đợi AI ngay</strong> trên thanh tiêu đề.</td>
          </tr>
        </tbody>
      </table>

      <div class="callout warn">
        <strong>Lưu ý cho Hồ sơ Mật / Nội bộ:</strong> Nếu xử lý văn bản mật không được đưa lên Cloud, hãy cài <a href="https://ollama.com" target="_blank" rel="noopener"><strong>Ollama Local</strong></a> (model <code>qwen2.5vl:7b</code>) và bật tùy chọn <em>Chế độ Hồ sơ Mật / Nội bộ — Khóa cứng Cloud API</em> trong tab <strong>CÀI ĐẶT</strong>.
      </div>
    </section>

    <section id="hang-doi-ai">
      <h2>4. Quét theo Folder, Google Drive &amp; Hàng đợi Chờ AI</h2>
      <p>Vào tab <strong>THƯ MỤC QUÉT</strong> để thêm thư mục dự án (hỗ trợ thư mục cục bộ, <strong>Google Drive Desktop</strong> và ổ ảo <code>subst</code>). Bản <code>v2.0.0</code> đọc PDF 1 lượt siêu tốc, hiển thị tiến độ thời gian thực mượt từ <code>1%</code>–<code>100%</code> và chống nghẽn khóa khi gặp bản vẽ CAD/FS lớn:</p>
      <ul>
        <li><strong>Chờ AI khi mất mạng / hết quota (Khuyên dùng):</strong> Văn bản mới tạm vào trạng thái <code>PENDING_AI</code> (hoãn đổi tên để tránh sai). Khi có mạng hoặc bổ sung Key mới, bấm <strong>⚡ Xử lý hàng đợi AI ngay</strong> (hoặc để bộ giám sát 30 giây tự chạy bù).</li>
        <li><strong>Gộp thư mục con thông minh:</strong> Nếu lỡ thêm cả thư mục mẹ lẫn thư mục con, dùng nút <strong>🔗 Gộp thư mục con</strong> để gom về thư mục mẹ mà giữ nguyên 100% dữ liệu đã quét.</li>
      </ul>
      <figure>
        <img src="{img2}" alt="Quét thư mục và Giám sát tự động">
        <figcaption>Hình 2: Tab Thư mục quét — Thêm thư mục, theo dõi tiến độ đa dự án và giám sát tự động.</figcaption>
      </figure>
    </section>

    <section id="dat-ten-chuan">
      <h2>5. Quy tắc Đặt tên chuẩn, Đổi tên hàng loạt &amp; Chuột phải Explorer</h2>
      <p>Phần mềm dùng khoảng trắng trong phần trích yếu để dễ đọc và tìm kiếm tức thì trên Windows Explorer, tự viết tắt chức danh/cơ quan/thuật ngữ (<code>TT BXD</code>, <code>CT UBND</code>, <code>CQLXD</code>, <code>GPMB</code>, <code>TKBVTC</code>, <code>BCNCKT</code>...) và chống cắt lửng tên riêng:</p>
      <table>
        <thead>
          <tr>
            <th>Nhóm hồ sơ</th>
            <th>Quy tắc tên file chuẩn</th>
            <th>Ví dụ thực tế</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td><strong>Văn bản hành chính &amp; Thẩm định</strong></td>
            <td><code>YYMMDD_[Loại]_[Số]-[Cơ quan]_[Trích yếu]</code> (luôn giữ ngày)</td>
            <td><code>240426_43-BCTD-CQLXD_Tham dinh Bao cao nghien cuu kha thi Du an.pdf</code><br><code>261116_677-TB-BXD_Ket luan cua TT BXD Le Hong Vinh tai buoi kiem tra.pdf</code></td>
          </tr>
          <tr>
            <td><strong>Công văn Trung–Việt (LCHNHP)</strong></td>
            <td><code>YYMMDD_CV_[Số]-[Viện/CT/Cục]_[Trích yếu]</code></td>
            <td><code>260315_CV_068-V4_Cung cap ket qua so bo lua chon vi tri mo vat lieu va bai do thai.pdf</code></td>
          </tr>
          <tr>
            <td><strong>Hồ sơ Thiết kế &amp; Khảo sát</strong></td>
            <td><code>HSTKKT</code> / <code>TKBVTC</code> / <code>TKCS</code> / <code>BCKS</code> + <code>QI</code>/<code>QII-1</code> (bỏ ngày &amp; <code>KhongSo</code>)</td>
            <td><code>HSTKKT_QII-1_Cau vuot song.pdf</code><br><code>BCKS_Dia chat cong trinh cau Song Hong.pdf</code></td>
          </tr>
          <tr>
            <td><strong>Tiêu chuẩn / Quy chuẩn / Quy phạm</strong></td>
            <td><code>[Mã tiêu chuẩn] [Tên tiêu chuẩn] ([Ngôn ngữ])</code> (bỏ tiền tố ngày)</td>
            <td><code>TCVN 11823-1-2017 Thiet ke cau duong bo (VN).pdf</code><br><code>QCVN 02-2022-BXD So lieu dieu kien tu nhien (VN).pdf</code></td>
          </tr>
          <tr>
            <td><strong>Hợp đồng / PLHĐ / Biên bản</strong></td>
            <td><code>HD</code> / <code>PLHD</code> + <code>Các bên</code>; Biên bản (<code>BBLV</code>/<code>BBNT</code>) giữ ngày</td>
            <td><code>PLHD_1508_Ban-SongHong-MinhPhat_Dieu chinh noi dung Hop dong.pdf</code><br><code>260822_BBNT_Ban-TVGS-Alpha_Coc khoan nhoi tru T2.pdf</code></td>
          </tr>
        </tbody>
      </table>
      <div class="callout ok">
        <strong>Đổi tên nhanh ngoài Windows Explorer:</strong> Chọn 1 hoặc nhiều tệp PDF (hoặc 1 thư mục) → bấm chuột phải → chọn <strong>PDF Document Manager — Trích xuất lại &amp; Đề xuất đổi tên...</strong>. Hộp thoại tự ẩn các tệp đã chuẩn, chạy đề xuất tên AI/OCR và cho phép xem trước PDF + Hoàn tác.
      </div>
    </section>

    <section id="ra-soat-pdf">
      <h2>6. Quản lý danh mục, Bổ sung/Sửa thông tin, Duyệt đạt &amp; Gửi AI</h2>
      <p>Sau khi quét, bạn quản lý toàn bộ hồ sơ tại 2 tab chính là <strong>DANH MỤC VĂN BẢN</strong> và <strong>REVIEW &amp; LIÊN KẾT</strong>:</p>
      <ul>
        <li><strong>Bổ sung/Sửa thông tin &amp; Khóa trường (🔒):</strong> Trong tab <strong>REVIEW &amp; LIÊN KẾT</strong>, đối chiếu PDF gốc ngay bên cạnh để sửa hoặc bổ sung Số VB, Ngày, Loại, Cơ quan, Trích yếu, sau đó khóa trường (🔒) để không bị ghi đè khi quét lại.</li>
        <li><strong>Duyệt đạt hàng loạt &amp; Scan nét Tr.1:</strong> Dùng menu <code>Chọn [✓]</code> để chọn toàn bộ hồ sơ trên tất cả các trang (hoặc nhóm <em>Bắt buộc kiểm tra</em>, <em>HĐ / PLHĐ / Biên bản</em>, <em>Hồ sơ kỹ thuật</em>) rồi bấm <strong>✓ Duyệt đạt (N)</strong> hoặc <strong>🔬 Scan nét Tr.1</strong>.</li>
        <li><strong>Tìm kiếm FTS5 &amp; Gửi file sang AI ngoài:</strong> Gõ vào ô tìm kiếm trong <strong>DANH MỤC VĂN BẢN</strong> để lọc tức thì theo Số VB hoặc Nội dung; bấm <strong>🤖 Copy / Gửi AI</strong> (<code>Ctrl+Shift+C</code>) hoặc kéo-thả thẳng dòng tài liệu vào Gemini / ChatGPT / NotebookLM.</li>
      </ul>
      <figure>
        <img src="{img3}" alt="Review 3 cột và Chuỗi liên kết văn bản">
        <figcaption>Hình 3: Tab Review &amp; Liên kết 3 cột — Đối chiếu PDF gốc, bổ sung thông tin, khóa trường 🔒 và duyệt đạt hàng loạt.</figcaption>
      </figure>
      <figure>
        <img src="{img1}" alt="Danh mục văn bản và tìm kiếm toàn văn FTS5">
        <figcaption>Hình 4: Tab Danh mục văn bản — Tìm kiếm toàn văn FTS5 tức thì và bộ lọc trạng thái đổi tên / trích xuất.</figcaption>
      </figure>
    </section>

    <section id="cay-thu-muc">
      <h2>7. Cây Thư mục Dự án Chuẩn (9 nhánh) &amp; Hoàn tác Undo Move</h2>
      <p>Mở tab <strong>ĐỔI TÊN &amp; LƯU TRỮ</strong> và bấm <strong>Xếp thư mục Dự án thông minh</strong> để tổ chức toàn bộ hồ sơ theo 9 nhánh chuẩn hạ tầng:</p>
      <ol class="steps">
        <li>Khởi tạo 9 thư mục chuẩn (<code>00_Inbox_Cho_phan_loai</code> → <code>08_Van_ban_Den_Di_Chung</code>) cho từng dự án.</li>
        <li>Chỉnh sửa quy tắc phân loại hoặc điều chỉnh <strong>Ngưỡng tin cậy</strong> (mặc định <code>0.80</code>); tệp chưa đủ ngưỡng sẽ vào <code>00_Inbox_Cho_phan_loai</code> để kiểm tra.</li>
        <li>Mọi thao tác đổi tên hoặc di chuyển vào kho đều ghi nhật ký theo lô — có thể bấm <strong>↶ Hoàn tác</strong> để khôi phục nguyên trạng.</li>
      </ol>
      <figure>
        <img src="{img4}" alt="Tab Đổi tên và Cây Thư mục Dự án 9 nhánh kèm Hoàn tác Undo Move">
        <figcaption>Hình 5: Tab Đổi tên &amp; Lưu trữ — Quy tắc đặt tên gọn chuẩn Ban QLDA, xem trước tên đích và Cây Thư mục 9 nhánh có Hoàn tác.</figcaption>
      </figure>
    </section>

    <section id="sao-luu-bao-mat">
      <h2>8. Sao lưu WAL, Kiểm tra toàn vẹn SHA-256 &amp; Ủng hộ tác giả</h2>
      <p>Toàn bộ API Key được mã hóa <strong>Windows DPAPI</strong> cục bộ và bị che 100% khỏi log; bạn có thể tạo bản sao lưu ZIP an toàn hoặc xuất/nhập file cấu hình mã hóa <code>.pdmcfg</code> khi đổi máy.</p>
      <pre><code>Get-FileHash .\\PDF_Document_Manager_v2.0.0_Setup.exe -Algorithm SHA256
Get-FileHash .\\PDF_Document_Manager_v2.0.0_Portable.zip -Algorithm SHA256</code></pre>
      <div class="callout">
        <strong>Thông tin tác giả &amp; Ủng hộ phát triển (Tự nguyện):</strong><br>
        Tác giả: <strong>Nguyễn Hoàng Cường</strong> • STK: <code>PSP2632619700000020</code> (Ví MoMo / VietQR Napas 247 — có mã QR và nút Copy STK ngay trong tab <em>Giới thiệu / Bản quyền</em> của phần mềm).
      </div>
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
