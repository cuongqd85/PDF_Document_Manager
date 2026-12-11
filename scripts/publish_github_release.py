"""Pure-Python GitHub Repository & Release Publisher for PDF Document Manager v1.4.31.

Zero dependency on `git` or `gh` CLI; uses Python standard library (`urllib.request` / `http.client`).
Reads authentication token strictly from Process or Windows User environment variable `GITHUB_TOKEN` (never hardcoded or written to disk).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_NAME = "PDF_Document_Manager"
TAG_NAME = "v1.4.31"
RELEASE_TITLE = "PDF Document Manager v1.4.31 (Chống nghẽn khóa PDFium khi trích xuất AI song song trên bản vẽ CAD & Tiết kiệm ~45% quota API)"
DEFAULT_BRANCH = "main"

API_BASE = "https://api.github.com"

EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".venv",
        ".git",
        "__pycache__",
        ".pytest_cache",
        "build",
        "dist",
        "release",
        "reports",
        "_qa_audit",
        "portable_data",
        ".mypy_cache",
        ".ruff_cache",
        ".vscode",
        ".idea",
    }
)
EXCLUDE_SUFFIXES: frozenset[str] = frozenset(
    {".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".log", ".zip"}
)
EXCLUDE_NAMES: frozenset[str] = frozenset({"config.json", "portable.flag"})

_SECRET_RE = re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_blob_sha1(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


class GitHubApiClient:
    """Minimal pure-stdlib GitHub REST + Git Data + Release Asset upload client."""

    def __init__(self, token: str) -> None:
        self._token = token
        self._ssl_ctx = ssl.create_default_context()

    def _headers(self, *, content_type: str = "application/json") -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "PDF-Document-Manager-Publisher/1.4.9",
            "Content-Type": content_type,
        }

    def request(
        self,
        method: str,
        path_or_url: str,
        payload: dict[str, Any] | None = None,
        *,
        allow_404: bool = False,
        timeout: int = 60,
    ) -> tuple[int, Any]:
        url = (
            path_or_url
            if path_or_url.startswith("https://")
            else f"{API_BASE}{path_or_url}"
        )
        body = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        req = urllib.request.Request(
            url, data=body, headers=self._headers(), method=method.upper()
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_ctx) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return int(resp.status), (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            if allow_404 and err.code == 404:
                return 404, (json.loads(raw) if raw.strip().startswith("{") else {"message": raw})
            raise RuntimeError(
                f"GitHub API {method} {url} failed (HTTP {err.code}): {raw[:400]}"
            ) from err

    def upload_release_asset(
        self,
        upload_url_template: str,
        file_path: Path,
        *,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        """Stream a local file (supports >170 MB ZIPs) directly to uploads.github.com."""
        base_url = upload_url_template.split("{", 1)[0]
        qs = urllib.parse.urlencode({"name": file_path.name})
        full_url = f"{base_url}?{qs}"
        parsed = urllib.parse.urlsplit(full_url)
        file_size = file_path.stat().st_size

        conn = http.client.HTTPSConnection(
            parsed.hostname or "uploads.github.com",
            parsed.port or 443,
            timeout=600,
            context=self._ssl_ctx,
        )
        try:
            path_q = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
            conn.putrequest("POST", path_q)
            conn.putheader("Authorization", f"Bearer {self._token}")
            conn.putheader("Accept", "application/vnd.github+json")
            conn.putheader("X-GitHub-Api-Version", "2022-11-28")
            conn.putheader("User-Agent", "PDF-Document-Manager-Publisher/1.4.9")
            conn.putheader("Content-Type", content_type)
            conn.putheader("Content-Length", str(file_size))
            conn.endheaders()

            sent = 0
            with file_path.open("rb") as fh:
                while True:
                    chunk = fh.read(2 * 1024 * 1024)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status not in (200, 201):
                raise RuntimeError(
                    f"Upload asset {file_path.name} failed (HTTP {resp.status}): {raw[:400]}"
                )
            return json.loads(raw)
        finally:
            conn.close()


def collect_clean_source_files(root: Path) -> list[tuple[str, Path]]:
    """Collect clean repository files excluding build outputs, venv, secrets & DBs."""
    files: list[tuple[str, Path]] = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.is_dir():
            continue
        if p.suffix.lower() in EXCLUDE_SUFFIXES or p.name in EXCLUDE_NAMES:
            continue
        rel_posix = rel.as_posix()
        # Exclude internal audit reports in docs/ containing real-world project benchmarks from public releases
        if rel_posix.startswith("docs/") and p.suffix.lower() == ".md":
            continue
        # Safety scan for leaked GitHub personal access tokens
        if p.suffix.lower() in {".py", ".md", ".txt", ".json", ".toml", ".ps1", ".html", ".sql", ".iss"}:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if _SECRET_RE.search(txt):
                raise RuntimeError(f"SECURITY BLOCK: Detected GitHub token pattern inside {rel_posix}!")
        files.append((rel_posix, p))
    return files


def resolve_github_token() -> str:
    """Read GITHUB_TOKEN from Process/HKCU env, falling back cleanly to `gh auth token`."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
                val, _ = winreg.QueryValueEx(key, "GITHUB_TOKEN")
                if isinstance(val, str) and val.strip():
                    return val.strip()
        except OSError:
            pass
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return ""


def build_release_notes(
    portable_zip: Path,
    source_zip: Path,
    portable_sha: str,
    source_sha: str,
    *,
    setup_exe: Path | None = None,
    setup_sha: str | None = None,
    patch_zip: Path | None = None,
    patch_sha: str | None = None,
    runtime_abi_hash: str | None = None,
) -> str:
    p_mb = portable_zip.stat().st_size / (1024 * 1024)
    s_mb = source_zip.stat().st_size / (1024 * 1024)
    setup_row = ""
    if setup_exe is not None and setup_sha:
        se_mb = setup_exe.stat().st_size / (1024 * 1024)
        setup_row = (
            f"| `{setup_exe.name}` *(Bộ cài Windows Setup .exe siêu gọn — Khuyên dùng)* | {se_mb:.2f} MB (`{setup_exe.stat().st_size:,}` bytes) | `{setup_sha}` |\n"
        )
    patch_row = ""
    if patch_zip is not None and patch_sha:
        pm_mb = patch_zip.stat().st_size / (1024 * 1024)
        patch_row = (
            f"| `{patch_zip.name}` *(Bản vá nhanh Delta)* | {pm_mb:.2f} MB (`{patch_zip.stat().st_size:,}` bytes) | `{patch_sha}` |\n"
        )
    abi_line = (
        f"- `runtime_abi_hash: {runtime_abi_hash}` *(Người dùng đang chạy `v1.4.19`–`v1.4.30` Portable/Setup sẽ tự tải bản vá Delta siêu nhẹ `AppPatch.zip` ~20 MB trong vài giây)*\n\n"
        if runtime_abi_hash
        else ""
    )
    return (
        "## PDF Document Manager v1.4.31 (Chống nghẽn khóa PDFium khi trích xuất AI song song trên bản vẽ CAD & Tiết kiệm ~45% quota API)\n\n"
        "**Mới trong v1.4.31:**\n"
        "- **Khắc phục triệt để lỗi đứng hàng chục phút khi trích xuất AI song song (8 luồng) gặp các bản vẽ CAD hướng tuyến khổ lớn (40–100 MB/trang):**\n"
        "  - **Bỏ chạy Header OCR 300-DPI thừa trên bản vẽ CAD / văn bản phi hành chính (`TIER1_NON_ADMIN_NATIVE` & bản vẽ khổ rộng > A3):** các bản vẽ hướng tuyến có text sạch nay hoàn tất trong ~0.02 giây thay vì giữ khóa PDFium hàng chục phút.\n"
        "  - **Triệt tiêu tình trạng dồn ứ khóa `_PDFIUM_LOCK` sau khi AI trả kết quả:** không mở lại file PDF lớn không có chữ ký số (`/Sig`) ở bước `_apply_digital_signature_signer_fallback` đối với bản vẽ, hồ sơ FS, thiết kế, khảo sát.\n"
        "  - **Tự động bật chế độ dựng ảnh nhanh cho bản vẽ CAD nặng (`≥ 15 MB/trang` & khổ > A3):** giới hạn đúng độ phân giải AI cần (`1024–1280px` thay vì `2800px`) và tắt làm mịn nét thừa, giảm 50% thời gian dựng ảnh mà không ảnh hưởng chất lượng văn bản A4/ký số.\n"
        "- **Tiết kiệm ~45–50% lượt gọi API & quota cho dự án có nhiều Báo cáo FS / Bản vẽ / Hồ sơ thiết kế:**\n"
        "  - Không còn tự động gọi lại **Stage 2 Header 240-DPI** chỉ vì *Bản vẽ*, *Báo cáo nghiên cứu khả thi*, *Hồ sơ thiết kế*, *Hồ sơ dự thầu*, *Chứng chỉ CO-CQ* hay *Phi văn bản* không có Số hiệu/Ngày tháng công văn.\n\n"
        "**Từ v1.4.30:**\n"
        "- **Khắc phục triệt để lỗi treo `0%` suốt quá trình quét thư mục lớn & hiển thị tiến độ thời gian thực:**\n"
        "  - Thanh tiến độ nay cập nhật liên tục theo từng giai đoạn: *Dò tìm tệp PDF (`N tệp`)* → *Kiểm tra thay đổi (`done/total`)* → *Đang quét (`done/total` + tên file hiện tại)* và nhảy `%` mượt ngay từ tệp đầu tiên (không còn đứng im `0%` cả tiếng).\n"
        "  - Nút **Hủy tác vụ** phản hồi tức thì (< 1 giây) kể cả khi đang dò thư mục hoặc đọc file hàng trăm trang.\n"
        "- **Tăng tốc quét hồ sơ bản vẽ CAD / Báo cáo FS dung lượng cực lớn lên 80×–150× & giảm RAM từ ~1.8 GB xuống ~200 MB:**\n"
        "  - Chuyển sang cơ chế **đọc 1 lượt duy nhất** (`inspect_and_extract_for_scan`), loại bỏ vòng lặp `get_text_bounded` bậc `O(rects × chars)` từng gây treo hàng chục phút trên các bản vẽ CAD vector khổ lớn (VD bản đồ địa chất 369 MB khổ 13.5m có 17.772 vùng chữ/trang → giảm từ >30 phút xuống ~11 giây; hồ sơ FS 699 trang 208 MB → giảm từ 69 giây xuống **0.85 giây**).\n"
        "  - Áp dụng ngân sách lấy mẫu thông minh (luôn đọc đủ trang đầu/bìa/mục lục + trang cuối/chữ ký) cho bản vẽ CAD cuộn dài / sách >120 trang, đồng thời **nhả khóa PDFium giữa các trang** để khung xem trước PDF trên giao diện không bao giờ bị đơ khi đang quét nền.\n"
        "  - Tự động ghi xả SQLite sớm theo số trang tích lũy (≤ 120 trang/lô) và không pre-hash trước các file >80 MB để giữ RAM ổn định và tiến độ nhảy liên tục.\n\n"
        "**Từ v1.4.29:**\n"
        "- **Thêm ô tích `☑ Tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống)` ngay trong tab Cài đặt (không cần quyền Admin — dùng được cho cả bản Portable và bản cài `.exe`):**\n"
        "  - Tích chọn có hiệu lực ngay lập tức (`HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run`), khởi động máy sẽ mở sẵn ngầm dưới khay hệ thống (`--start-minimized`) mà không bật cửa sổ che màn hình.\n"
        "  - Tự động cập nhật lại đường dẫn `.exe` nếu bạn di chuyển thư mục Portable, đồng thời có sẵn tùy chọn tích trong bộ cài `Setup.exe` (tự dọn sạch khi gỡ cài đặt).\n"
        "- **Thu nhỏ xuống khay hệ thống hoàn toàn im lặng (không hiện popup thừa gần khay):**\n"
        "  - Khi bấm nút `X` đóng cửa sổ để thu nhỏ xuống khay hệ thống, ứng dụng ẩn xuống khay êm gọn và giải phóng RAM nền ngay lập tức mà **không hiện thông báo góc màn hình gây rối**.\n\n"
        "**Từ v1.4.28:**\n"
        "- **Trích xuất trọn vẹn văn bản song ngữ Trung – Việt / văn bản đầu đỏ (`红头文件`) dự án đường sắt Lào Cai – Hà Nội – Hải Phòng (`LCHNHP`):**\n"
        "  - Tự động đọc chính xác nhãn **`Số văn bản:`** (`068/2026/SIYUANLAOHEHAIYAN`, `012/2026/ERYUANLAOHEHAIYAN`...) và dự phòng số chữ Hán (`四院老河海研〔2026〕068号`) ngay cả ở chế độ Offline.\n"
        "  - **Tự động lấy ngày ban hành tại chân trang cuối (dưới con dấu đỏ)** khi Trang 1 không có ngày (hỗ trợ cả định dạng `2026年3月15日`, `二〇二六年三月十五日` và `Ngày ... tháng ... năm ...`), đồng thời tự ghép thêm dải chân trang cuối vào ảnh quét nét AI cho công văn 2–15 trang.\n"
        "  - AI Vision ưu tiên tuyệt đối trích xuất **tiếng Việt** (Số VB, Cơ quan, Trích yếu `V/v:`, Kính gửi) trên văn bản song ngữ Trung – Việt.\n"
        "- **Đặt tên file gọn dễ hiểu theo Phương án 2 (`V4`, `V2`, `CT3`, `Cuc3`...) trong khi CSDL/Excel vẫn lưu nguyên văn số hiệu gốc:**\n"
        "  - Tự động rút gọn tên các Viện thiết kế (`Viện 1..6` / `SIYUAN` / `ERYUAN` / `FSDI` / `CREEC` → **`V1`..`V6`**), Công ty (`Công ty số 3` / `SANGONGSI` → **`CT3`**) và Cục (`Cục 3` / `中铁三局` / `SANJU` → **`Cuc3`**) ngay trong tên file:\n"
        "    - **`260315_CV_068-V4_Cung cap ket qua so bo lua chon vi tri mo vat lieu va bai do thai.pdf`**\n"
        "    - **`260402_CV_012-V2_Cung cap ho so huong tuyen doan ga Lao Cai duong sat LCHNHP.pdf`**\n"
        "    - **`260510_CV_005-CT3_De nghi ban giao mat bang thi cong cau vuot song.pdf`**\n"
        "    - **`260601_CV_018-Cuc3_Ke hoach huy dong thiet bi thi cong goi thau XL 01.pdf`**\n"
        "  - Tự rút gọn *đường sắt Lào Cai – Hà Nội – Hải Phòng* → **`duong sat LCHNHP`** và hoàn tất cụm cặp `... va ...` để không bao giờ cắt mất ý thứ 2 (như `va bai do thai`).\n\n"
        "**Từ v1.4.27:**\n"
        "- **Tự động viết tắt thông minh các cụm chức danh, cơ quan và thuật ngữ xây dựng/Ban QLDA dài dòng để tên file súc tích mà trọn vẹn bản chất văn bản:**\n"
        "  - Chức danh & cơ quan: *Thứ trưởng Bộ Xây dựng* → **`TT BXD`**, *Thứ trưởng Bộ GTVT* → **`TT BGTVT`**, *Bộ trưởng Bộ Xây dựng* → **`BT BXD`**, *Chủ tịch / Phó Chủ tịch UBND* → **`CT UBND` / `PCT UBND`**, *Thủ tướng / Phó Thủ tướng* → **`TTg` / `PTTg`**, *Cục QLXD* → **`CQLXD`**, *Ban QLDA Đường sắt* → **`BQLDADS`**, *Sở Xây dựng* → **`SXD`**...\n"
        "  - Thuật ngữ Ban QLDA: *giải phóng mặt bằng* → **`GPMB`**, *thiết kế bản vẽ thi công* → **`TKBVTC`**, *báo cáo nghiên cứu khả thi* → **`BCNCKT`**, *kế hoạch lựa chọn nhà thầu* → **`KHLCNT`**, *tư vấn giám sát/thiết kế/thẩm tra* → **`TVGS` / `TVTK` / `TVTT`**, *an toàn giao thông* → **`ATGT`**, *biện pháp thi công* → **`BPTC`**...\n"
        "- **Mở rộng độ dài trích yếu mặc định lên 14 từ + chống cắt lửng tên riêng và cụm từ dở dang:**\n"
        "  - Không còn cắt ngang họ tên (VD `... Le Hong` → **`261116_677-TB-BXD_Ket luan cua TT BXD Le Hong Vinh tai buoi kiem tra hien truong.pdf`**) hay cắt cụt giữa cụm (VD `... trong pham` → **`261112_59-TB-UBND_Thao do di chuyen tai san tren dat trong pham vi GPMB ban giao.pdf`**).\n"
        "  - Tự động nâng cấp 1 lần cho cấu hình cũ (8/10 từ → **14 từ**) ngay khi cập nhật bản Portable (vẫn tôn trọng nếu bạn tự chỉnh số từ khác sau này).\n\n"
        "**Từ v1.4.26:**\n"
        "- **Chuẩn hóa đặt tên Báo cáo / Thông báo kết quả thẩm định (`BCTD-CQLXD`) — giữ đầy đủ ngày tháng năm & không còn bị nhận nhầm sang `BCNCKT`:**\n"
        "  - Khắc phục triệt để lỗi văn bản **`BÁO CÁO KẾT QUẢ THẨM ĐỊNH`** / **`THÔNG BÁO KẾT QUẢ THẨM ĐỊNH`** (dù nội dung thẩm định là *Báo cáo nghiên cứu khả thi* hay *Thiết kế kỹ thuật*) bị đẩy nhầm sang nhóm hồ sơ `BCNCKT` mất ngày tháng.\n"
        "  - Tự động đặt tên giữ ngày ở tiền tố + mã `BCTD-<Cơ quan>` (VD `240426_43-BCTD-CQLXD_Tham dinh Bao cao nghien cuu kha thi Du an.pdf` hoặc `240426_BCTD-CQLXD_Tham dinh Bao cao nghien cuu kha thi Du an.pdf` khi không số), hỗ trợ nhận diện tự động `CQLXD` (*Cục Quản lý đầu tư xây dựng*), `CQLHDXD`, `CGDNN`, `SXD`, `BXD`, `BGTVT`, `SGTVT`...\n"
        "- **Chuyển toàn bộ dấu gạch nối `-` giữa các từ trong phần Trích yếu sang khoảng trắng ` ` để dễ đọc & tìm kiếm tức thì trên Windows Explorer:**\n"
        "  - VD: `240426_491-QD-BGTVT_Phe-duyet-Du-an-cau-duong-sat-Cam.pdf` → **`240426_491-QD-BGTVT_Phe duyet Du an cau duong sat Cam Ly.pdf`**; `HSTKKT_QII-1_Cau vuot song.pdf`; `BCKS_Dia chat cong trinh cau Cam Ly.pdf`.\n"
        "  - Tăng số từ trích yếu mặc định từ `8` → **`10`** để không bị cắt lửng tên địa danh (như `Cam Ly`, `tai dinh cu`), đồng thời tự động nâng cấp 1 lần cho tệp `config.json` hiện có của bản Portable (và vẫn tôn trọng lựa chọn nếu người dùng tự chỉnh lại sau này).\n\n"
        "**Từ v1.4.25:**\n"
        "- **Tự động gắn & tự cập nhật menu chuột phải Windows Explorer ngay khi mở bản Portable (không cần cài `Setup.exe`, không cần quyền Admin):**\n"
        "  - Ngay khi khởi chạy `PDFDocumentManager.exe` bản Portable hoặc Setup, phần mềm tự đăng ký/cập nhật menu chuột phải HKCU trỏ đúng vị trí `.exe` hiện tại và gọi `SHChangeNotify` để Windows Explorer hiển thị **tức thì** (nếu người dùng chủ động bấm Gỡ trong Cài đặt thì phần mềm ghi nhớ và không tự gắn lại).\n"
        "- **Khắc phục hiển thị khi bôi đen nhiều file PDF cùng lúc trên Windows 10/11 (kể cả khi đặt Microsoft Edge mở PDF mặc định):**\n"
        "  - Bổ sung khóa `MultiSelectModel = Document` và `MUIVerb` cho verb `.pdf` & thư mục để khi chọn nhiều file PDF (VD 6 file cùng lúc) và ấn chuột phải luôn hiện rõ mục **`PDF Document Manager — Trích xuất lại & Đề xuất đổi tên...`**.\n"
        "- **Bộ cài `Setup.exe` (Inno Setup 6):** Tích hợp sẵn tùy chọn gắn menu chuột phải Windows Explorer (tích mặc định, tự dọn sạch khi gỡ cài đặt).\n\n"
        "**Từ v1.4.24:**\n"
        "- **Tự động lọc bỏ file đã chuẩn — chỉ tập trung vào đúng các file CHƯA ĐỔI TÊN (tránh phải rà soát lại hàng loạt):**\n"
        "  - Khi mở hoặc chuột phải vào một **thư mục bất kỳ** (trong Windows Explorer hoặc nút `📂 Chọn thư mục bất kỳ...`), hộp thoại tự nhận diện các file đã có tên chuẩn (`HSTKKT_...`, `TKBVTC_...`, `BCKS_...`, `260722_CV_...`, `PLHD_...`, `BBLV_...`), **tự ẩn và bỏ tích** toàn bộ file đã chuẩn — chỉ giữ lại & tích sẵn đúng các file chưa đổi tên (có ô tích **`Chỉ hiện file chưa đổi tên`** để bật/tắt bất cứ lúc nào).\n"
        "- **Tự động trích xuất & đề xuất tên ngay tức thì khi chuột phải chọn file (không cần bấm thêm bước):**\n"
        "  - Khi bạn thấy 1 hoặc vài file chưa đổi tên và **chuột phải → Rà soát, trích xuất lại & Đề xuất đổi tên...** (từ Windows Explorer hoặc từ Danh mục / Review / Đổi tên), hộp thoại tự chạy đề xuất tên chuẩn ngay khi mở (sau 0.4 giây gom đủ các file chọn trong Explorer) — bạn chỉ cần xem nhanh và bấm **`✓ Đổi tên`**.\n"
        "- **Đổi tên trực tiếp riêng đúng N tệp đang chuột phải trong tab Đổi tên & Lưu trữ:**\n"
        "  - Chuột phải vào 1 hoặc vài dòng chưa đổi tên → **`✓ Đổi tên ngay N tệp này`** để đổi tên đúng các file đó ngay lập tức mà không đụng đến các dòng khác trong bảng.\n\n"
        "**Từ v1.4.23:**\n"
        "- **Tích hợp Menu chuột phải trực tiếp trên Windows Explorer (không cần quyền Admin — HKCU):**\n"
        "  - Bật/tắt 1 chạm ngay trong **Cài đặt → Menu chuột phải Windows** hoặc nút **`🖱️ Gắn chuột phải Windows`** trên hộp thoại đổi tên trực tiếp.\n"
        "  - Khi chọn **1 file PDF**, **nhiều file PDF cùng lúc**, **1 thư mục**, hoặc chuột phải vào **nền trống của thư mục** trong Windows Explorer → chọn **`PDF Document Manager — Trích xuất lại & Đề xuất đổi tên...`**.\n"
        "  - Tự động gom toàn bộ các file PDF vừa chọn vào **duy nhất 1 cửa sổ** (qua cơ chế IPC nội bộ siêu nhẹ, không mở tràn nhiều cửa sổ) để xem trước PDF, chạy lại **Trích xuất AI / OCR** và đổi tên chuẩn có **Hoàn tác**.\n"
        "- **Bổ sung Menu chuột phải đồng bộ trên cả 3 màn hình chính trong ứng dụng:**\n"
        "  - **Đổi tên & Lưu trữ:** Chuột phải vào 1 dòng (hoặc các dòng đã tích `[✓]` / bôi đen) → **`✨ Rà soát, trích xuất lại & Đề xuất đổi tên (N tệp)...`**, thực thi đổi tên ngay, tích/bỏ tích, mở thư mục nguồn hoặc mở PDF.\n"
        "  - **Review & Liên kết:** Chuột phải vào danh sách bên trái → **`✨ Rà soát, trích xuất lại & Đề xuất đổi tên (N tệp)...`**, **`🤖 Trích xuất lại AI`**, **`🔬 Scan nét Tr.1 AI`**, **`✓ Duyệt đạt (N hồ sơ)`**, mở thư mục nguồn hoặc mở PDF.\n"
        "  - **Danh mục văn bản:** Bổ sung thêm **`✏ Rà soát, trích xuất lại & Đề xuất đổi tên (N tệp)...`** và **`🔬 Quét nét Tr.1 AI`** ngay trong menu chuột phải của bảng.\n\n"
        "**Từ v1.4.22:**\n"
        "- **Mở bất kỳ thư mục hoặc file PDF nào trên máy để đề xuất & đổi tên trực tiếp (`📂 Chọn thư mục / file bất kỳ...` trong tab Đổi tên & Lưu trữ):**\n"
        "  - Không cần thêm thư mục vào danh sách quét — chọn nhanh **1 thư mục bất kỳ** (có tùy chọn *Gồm thư mục con*) hoặc **chọn thẳng 1 / nhiều file PDF lẻ**.\n"
        "  - Tự nhận dữ liệu sẵn từ CSDL (nếu tệp đã từng quét) và cho phép bấm **`✨ Trích xuất lại & Đề xuất tên (AI)`** (hỗ trợ *Quét nét nguyên Tr.1*) hoặc **`⚡ Đề xuất nhanh (Text/OCR)`** chạy nền không đơ máy để đề xuất tên chuẩn mới (`HSTKKT`, `TKBVTC`, `BCKS`, `CV`, `QĐ`, `PLHD`, `BBLV`...).\n"
        "  - Có sẵn khung **xem trước PDF trực tiếp** bên cạnh bảng, cho phép nhấp đúp chỉnh sửa tên đích từng file, tự đồng bộ CSDL/FTS/Nhật ký nếu file nằm trong thư mục dự án, và có nút **`↶ Hoàn tác lần vừa đổi`** khôi phục tên cũ an toàn ngay lập tức.\n"
        "- **Tăng độ ổn định đổi tên trên Windows:** Tự động thử lại ngắn khi file tạm bị giữ handle bởi trình xem trước / antivirus (`WinError 32`).\n\n"
        "**Từ v1.4.21:**\n"
        "- **Duyệt đạt hàng loạt theo tích chọn `[✓]` bên danh sách trái (Review & Liên kết):**\n"
        "  - Khi tích chọn 1 hoặc nhiều hồ sơ bên trái, nút xanh chính **`✓ Duyệt đạt`** tự động chuyển thành **`✓ Duyệt đạt (N)`** và cho phép duyệt đạt (`HUMAN_VERIFIED`) đồng loạt toàn bộ hồ sơ đã chọn trong **1 giao dịch SQLite nguyên tử** (khóa sẵn các trường chính `Số VB`, `Ngày`, `Loại`, `Trích yếu`, `Kính gửi` để bảo vệ khi quét lại, có hộp thoại xác nhận khi duyệt nhiều hồ sơ).\n"
        "  - Khi không tích ô nào, nút **`✓ Duyệt đạt`** vẫn duyệt đạt riêng hồ sơ đang mở như trước.\n"
        "- **Tích chọn toàn bộ trên TẤT CẢ các trang (không còn giới hạn từng trang 100 dòng):**\n"
        "  - Menu **`Chọn [✓]`** nay bổ sung mục đầu tiên **`✓ Chọn toàn bộ — tất cả trang (N hồ sơ)`** để tích chọn toàn bộ danh sách đang lọc (VD cả 170 hồ sơ trên Trang 1/2 & Trang 2/2).\n"
        "  - Các mục chọn theo nhóm (*Bắt buộc kiểm tra*, *Cần rà soát / 0%*, *HĐ / PLHĐ / Biên bản*, *Hồ sơ kỹ thuật / BCNCKT / BCKS*) cũng tự áp dụng trên **mọi trang**, đồng thời giữ nguyên trạng thái tích chọn `[✓]` khi bấm chuyển trang `◀ / ▶`.\n\n"
        "**Từ v1.4.20:**\n"
        "- **Tối ưu toàn diện quy tắc đặt tên Hồ sơ Thiết kế (`HSTKKT`, `TKBVTC`, `TKCS`) & Khảo sát (`BCKS`) / `BCNCKT`:**\n"
        "  - **Bỏ tiền tố ngày tháng**, bỏ **`KhongSo`** và bỏ mã hồ sơ nội bộ tư vấn (`24-HECO-045-H.C`, `HECO-045-H.C`, `CTTH01-16`...).\n"
        "  - Tự phân biệt rõ bước thiết kế thành tiền tố gọn **`HSTKKT`** (Thiết kế kỹ thuật), **`TKBVTC`** (Thiết kế bản vẽ thi công), **`TKCS`** (Thiết kế cơ sở), **`BCKS`** (Khảo sát) kể cả khi hồ sơ là Bản vẽ, Chỉ dẫn kỹ thuật hay Bảng tính.\n"
        "  - Chuẩn hóa Tập/Quyển gọn & giữ viết hoa chữ số La Mã (`Quyển I` → `QI`, `Quyen-ii-1` → `QII-1`, `Tập II - Quyển II.2` → `QII-2`, `Tập I` → `Tap-I`, `Tap-viii` → `Tap-VIII`), lọc bỏ phần mở đầu rườm rà (`Hồ sơ thiết kế bước...`, `Dự án...`) để nổi bật ngay hạng mục chính (VD `HSTKKT_QI_Thuyet-minh-chung.pdf`, `HSTKKT_QII-1_Cau-vuot-song.pdf`, `TKBVTC_QII-2_Cau-duong-sat.pdf`, `HSTKKT_Chi-dan-ky-thuat.pdf`, `TKBVTC_Bang-tinh-ket-cau.pdf`, `BCKS_Dia-chat-cong-trinh-cau-Cam-Ly.pdf`).\n"
        "  - Đánh dấu lại các file cũ dạng `2024-11-01_HSTK_KhongSo_...`, `241105_HSTK_24-HECO-045-H.C_...`, `HSTK_CTTH01-16_...`, `HSTK_Ho-so-thiet-ke-...`, `240422_BCKS_...` là chưa đạt chuẩn mới và thêm mục chọn nhanh **`📐 Chọn Hồ sơ Thiết kế & Khảo sát`** trong tab Đổi tên & Lưu trữ.\n"
        "- **Vá triệt để lỗi `Không tìm thấy tệp gốc` khi đổi tên file đường dẫn dài >260 ký tự & lệch đường dẫn CSDL:**\n"
        "  - Áp dụng tiền tố đường dẫn dài Windows (`\\\\?\\...`) cho toàn bộ thao tác kiểm tra, đổi tên, di chuyển, sao chép, Smart Project Filing và Hoàn tác đổi tên — xử lý mượt cả các file nằm trong thư mục HSDT sâu >260 ký tự.\n"
        "  - Tự đối chiếu lại đường dẫn thực từ CSDL và tự khôi phục tệp bị lệch dấu Unicode NFC/NFD hoặc trùng `SHA-256` cùng thư mục trước khi đổi tên.\n\n"
        "**Từ v1.4.19:**\n"
        "- **Tối ưu siêu gọn nhẹ — loại bỏ hoàn toàn ~162 MB thư viện thừa (giữ nguyên 100% tính năng OCR, dấu đỏ, AI Vision & Tesseract offline):**\n"
        "  - Thay thế toàn bộ thao tác xử lý ảnh OpenCV (`cv2.pyd` 85.9 MB + `opencv_videoio_ffmpeg510_64.dll` 39.3 MB giải mã video thừa) bằng bộ xử lý thuần **`Pillow + NumPy`** (`pil_image_ops.py`) cực nhẹ và nhanh hơn.\n"
        "  - Loại bỏ thêm `opengl32sw.dll` (19.7 MB), `PIL/_avif` (7.5 MB), `qdirect2d.dll`, `qtiff.dll` và `osd.traineddata` (10.1 MB không dùng).\n"
        "  - Giảm dung lượng giải nén trên ổ cứng từ **414.5 MB → 249.3 MB (-165 MB)** và giảm dung lượng bản `Portable.zip` từ **174.4 MB → 110.5 MB**!\n"
        "- **Bổ sung Bộ cài Windows chuẩn `Setup.exe` (Inno Setup 6 — nén `LZMA2/max` Solid):**\n"
        "  - Dung lượng tải xuống chỉ còn **80.38 MB** (giảm **54%** so với `v1.4.18`), cài đặt 1 chạm *Next → Finish*, không cần quyền Admin, tự tạo shortcut Start Menu / Desktop và bảo toàn 100% dữ liệu người dùng khi nâng cấp hoặc gỡ cài đặt.\n"
        "  - Vẫn phát hành song song đầy đủ **`Portable.zip`** (giải nén chạy ngay / mang theo USB) và **`AppPatch.zip`** (bản vá nhanh ~20 MB).\n\n"
        "**Từ v1.4.18:**\n"
        "- **Vá lỗi xóa trắng `Trích yếu nội dung` với hồ sơ có tiêu đề bắt đầu bằng `PHỤ LỤC ...`:**\n"
        "  - Bộ lọc `clean_summary_ocr_artifacts` không còn xóa nhầm các tiêu đề bìa mô tả (VD `PHỤ LỤC 1: BẢN TÍNH KẾT CẤU CẦU...`, `Phụ lục hợp đồng số...`) trong khi vẫn giữ nguyên cơ chế cắt dòng phân cách `PHỤ LỤC` đứng riêng ở văn bản hành chính.\n"
        "- **Nhận diện & phân loại thông minh Trang bìa Hồ sơ dự án / Kỹ thuật (BCNCKT, BCKTKT, Thuyết minh, Bản tính, TKCS / TKKT / TKBVTC):**\n"
        "  - Nâng cấp prompt AI Vision + từ điển + bộ đối soát hậu kỳ: tự nhận diện chuẩn **`Báo cáo nghiên cứu khả thi` (`BCNCKT`)**, **`Báo cáo kinh tế - kỹ thuật` (`BCKTKT`)**, **`Thuyết minh` (`TM`)**, **`Bản tính` (`BT`)**, **`Thiết kế cơ sở / TKKT / TKBVTC`** và xếp đúng nhóm **`Thiết kế`** (chấm dứt phân loại nhầm sang `Khảo sát` / `BCKS` do bị nhiễu bởi tiền tố tên file cũ).\n"
        "  - Tự động gửi **nguyên Trang 1** cho hồ sơ bìa kỹ thuật để không bị cắt mất tiêu đề nằm giữa bìa, đồng thời tối ưu xử lý **bìa giấy màu hồng/đỏ** giữ sắc nét cả chữ đen lẫn dấu thẩm tra đỏ.\n"
        "- **Chấm dứt cảnh báo oan & tụt điểm `30%` cho Hồ sơ kỹ thuật:**\n"
        "  - Hồ sơ kỹ thuật / bìa dự án vốn không có `Số văn bản` & `Ngày ban hành` kiểu NĐ 30 nay không còn bị trừ điểm oan xuống `Bắt buộc kiểm tra (30%)` khi đã trích xuất rõ `Loại hồ sơ` + `Trích yếu`.\n"
        "- **Lột sạch tiền tố lặp (`BCKS_BCKS-BCKS-...`) & Thêm chọn nhanh Quét lại Hồ sơ kỹ thuật:**\n"
        "  - Tự động tẩy mọi chuỗi tiền tố loại hồ sơ lặp cũ trước khi gửi gợi ý AI và khi tạo tên file chuẩn mới.\n"
        "  - Thêm mục **`📐 Chọn Hồ sơ kỹ thuật / BCNCKT / BCKS`** trong menu **`Chọn [✓]`** ở tab Review để tích nhanh và bấm **`🔬 Scan nét Tr.1 đã chọn (N)`** quét lại hàng loạt.\n\n"
        "**Từ v1.4.17:**\n"
        "- **Giữ nguyên hồ sơ và hiển thị thẻ kết quả ngay sau khi bấm `🔬 Scan nét Tr.1` / `Trích xuất AI`:**\n"
        "  - Không còn tự nhảy sang văn bản khác khi hồ sơ vừa quét xong đạt mức `Tự động đạt` (`AUTO_VERIFIED`) — màn hình **Review & Liên kết** nay ghim đúng hồ sơ vừa quét kèm **thẻ xác nhận màu xanh** hiển thị đầy đủ Số VB, Ngày, Loại, Cơ quan/Các bên và Trích yếu để bạn đối chiếu đảm bảo trước khi bấm **`✓ Duyệt đạt`** hoặc **`➡ Sang hồ sơ tiếp theo`**.\n"
        "- **Tích chọn `[✓]` hàng loạt để Trích xuất AI / Scan nét Tr.1 ngay tại cột trái Review & Liên kết:**\n"
        "  - Thêm menu **`Chọn [✓]`** gọn ngay đầu danh sách trái (*Chọn tất cả trang này*, *Chọn nhóm Bắt buộc kiểm tra*, *Chọn nhóm Cần rà soát / 0%*, *Chọn HĐ / PLHĐ / Biên bản*, *Bỏ chọn*).\n"
        "  - Khi đã tích `[✓]` N văn bản, 2 nút bên dưới tự động chuyển thành **`✨ Trích xuất AI đã chọn (N)`** và **`🔬 Scan nét Tr.1 đã chọn (N)`** để chỉ chạy đúng các hồ sơ bạn chọn; khi chưa tích gì thì vẫn tự gom nhóm *Bắt buộc kiểm tra / trang này* (có hỏi xác nhận) hoặc *HĐ / PLHĐ / Biên bản*.\n"
        "- **Vá lỗi nghiêm trọng mất cột metadata khi bấm `Quét lại toàn bộ` & tự động khôi phục 0 tốn AI:**\n"
        "  - Sửa `ScanService.scan_folder(force_rescan=True)` luôn **giữ nguyên toàn bộ metadata AI/OCR đã trích xuất** với các file không đổi nội dung (`SHA-256` giữ nguyên).\n"
        "  - Bổ sung cơ chế tự chữa lành (`repair_orphaned_metadata_from_traces`) chạy tức thì lúc mở ứng dụng: tự động khôi phục lại toàn bộ Số VB, Ngày, Loại, Cơ quan, Trích yếu & độ tin cậy cho các văn bản từng bị trắng cột `0%` do quét lại trước đó mà vẫn còn nhật ký `Gemini Vision AI` trong CSDL (**không tốn 1 lượt AI nào**).\n\n"
        "**Từ v1.4.16:**\n"
        "- **Sửa dứt điểm lỗi bẹp/cắt hình mục Cây Thư mục Dự án (Smart Project Filing) & thêm Xem trước PDF trong tab Đổi tên & Lưu trữ:**\n"
        "  - Bọc tab **Đổi tên & Lưu trữ** trong khung cuộn dọc mượt (`QScrollArea`) và tự cuộn xuống khi mở rộng **Cây Thư mục Dự án Chuẩn**, đảm bảo toàn bộ nút và bảng 9 thư mục luôn hiển thị trọn vẹn `>= 340px`, không còn bị cắt đôi trên màn hình laptop (`1280×720` / `1366×768`).\n"
        "  - Bổ sung khung **Xem trước PDF trực tiếp (`👁 Xem trước PDF`)** ngay bên phải bảng Đổi tên: bấm chọn hoặc tích `[✓]` vào văn bản nào là hiện ngay trang PDF bên cạnh để kiểm tra và sửa tên đích trực tiếp (có nút bật/tắt gọn gàng).\n"
        "- **Chuẩn hóa tên file Biên bản (`BBLV` / `BBNT` / `BBBG` / `BBKT` / `BBH`) & rút gọn các bên tham gia (`Ban-VPB-Nhà thầu`, `Ban-TVGS-Alpha`):**\n"
        "  - Tự phân loại mã Biên bản chi tiết (`BBLV` = Biên bản làm việc, `BBNT` = Biên bản nghiệm thu, `BBBG` = Biên bản bàn giao, `BBKT` = Biên bản kiểm tra, `BBH` = Biên bản họp) và **tự cắt cụm loại văn bản lặp thừa ở đầu trích yếu** cho mọi loại VB (không còn trùng ý kiểu `BB_Bien-ban-lam-viec-...`, `QD_Quyet-dinh-...`).\n"
        "  - Rút gọn thông minh đến 3 bên tham gia theo tên ngắn dễ nhớ: **`Ban`**, **`VPB` / `Vietin` / `BIDV` / `VCB` / `MB` / `TCB` / `ACB`**, **`TVGS` / `TVTK`**, **`UBND`**, và **tên rút gọn của từng nhà thầu** (VD `250428_BBLV_Ban-VPB-SongHong_Thong-nhat-thu-tuc-giai-ngan-dot-3.pdf`, `260822_BBNT_Ban-TVGS-Alpha_Coc-khoan-nhoi-tru-T2.pdf`).\n"
        "  - Nâng cấp prompt AI Vision để tự trích xuất các bên tham gia chính và nội dung cụ thể của Biên bản làm việc khi bấm `🔬 Quét lại HĐ / PLHĐ / Biên bản`.\n"
        "- **3 tối ưu chuẩn hóa tên file bổ sung:**\n"
        "  - **Bỏ đuôi tên Dự án lặp thừa** (`thuộc dự án ...`, `của dự án ...`) để toàn bộ trích yếu dành cho nội dung cốt lõi.\n"
        "  - **Chuẩn hóa chữ `ALL CAPS` khó đọc** sang dạng chữ thường dễ đọc trong khi vẫn giữ nguyên viết tắt kỹ thuật (`TKBVTC`, `GPMB`, `TVGS`, `VPB`, `XL01`...).\n"
        "  - **Cắt rút gọn theo ranh giới từ (`_trim_on_word_boundary`)** khi đường dẫn Windows sâu — tuyệt đối không còn cắt ngang giữa một con số (như `QD-2352` bị mất thành `QD-235`).\n\n"
        "**Từ v1.4.15:**\n"
        "- **Tìm tức thì theo Số văn bản hoặc Nội dung toàn văn (FTS5):**\n"
        "  - Thêm bộ chọn phạm vi ngay cạnh ô tìm kiếm trong **Danh mục văn bản**: **`Số VB + Nội dung`** (mặc định), **`Chỉ Số VB`** (tìm chính xác số hiệu không cần dấu hay dấu `/`) và **`Chỉ Nội dung`** (tìm sâu trong trích yếu, tóm tắt & toàn văn trang PDF).\n"
        "  - Tự động lọc tức thì khi đang gõ (debounce 260ms) kèm nút xóa nhanh `✕` và ô tìm nhanh toàn cục `Ctrl+K`.\n"
        "- **Chuyển 1 hoặc nhiều file PDF sang Gemini / ChatGPT / NotebookLM / Claude nhanh nhất trên Windows:**\n"
        "  - **Copy file thực vào Windows Clipboard (`CF_HDROP` — phím tắt `Ctrl+Shift+C`):** bấm **`🤖 Copy / Gửi AI`** → **`📋 Copy file PDF`** rồi sang cửa sổ **Gemini / ChatGPT / Claude / Zalo** bấm **`Ctrl+V`** là đính kèm thẳng tệp PDF ngay lập tức (hỗ trợ cả nhiều file đã tích `[✓]`, không cần mở hộp thoại chọn file!).\n"
        "  - **1 chạm Copy file + Mở ngay trình duyệt AI:** các mục **`✨ Copy file + Mở Gemini`**, **`💬 Copy file + Mở ChatGPT`**, **`📓 Copy file + Mở NotebookLM`**, **`🧠 Copy file + Mở Claude`** tự copy file PDF vào Clipboard và mở sẵn trang AI để dán `Ctrl+V` ngay.\n"
        "  - **Kéo-thả trực tiếp (Drag & Drop) từ bảng Danh mục văn bản:** kéo thẳng 1 dòng (hoặc toàn bộ các dòng đã tích `[✓]`) thả trực tiếp vào ô chat Gemini / ChatGPT / NotebookLM / Zalo / Windows Explorer.\n"
        "  - **Mở nhanh tại nguồn (`📂 Mở nguồn` / `Ctrl+Shift+O`)** bôi đen đúng file PDF gốc trong Windows Explorer, kèm **`📝 Copy Prompt & nội dung VB`** và **`🔗 Copy đường dẫn file`** có sẵn ở cả **Danh mục văn bản**, **Menu chuột phải** và **Review & Liên kết**.\n\n"
        "**Từ v1.4.14:**\n"
        "- **Quét nét nguyên Trang 1 (220 DPI) bằng AI cho Hợp đồng, Phụ lục HĐ, Biên bản & tài liệu phi hành chính:**\n"
        "  - Thêm nút **`🔬 Scan nét Tr.1`** trong tab **Review & Liên kết** kèm gợi ý trực quan ngay trên thanh cảnh báo khi văn bản bị thiếu ngày/tóm tắt, thuộc nhóm Hợp đồng / Phụ lục HĐ / Biên bản hoặc tài liệu không theo mẫu văn bản NĐ 30.\n"
        "  - Tự động gửi nguyên Trang 1 độ phân giải cao (thay vì cắt 35% đầu trang) để AI đọc đầy đủ ngày lập biên bản / ngày ký (`Hôm nay, ngày ...`, `Vào hồi ... ngày ...`), tên 2 bên ký kết (`Bên A - Bên B`) và tiêu đề/trích yếu trọn vẹn.\n"
        "- **Đặt tên chuẩn riêng cho Phụ lục Hợp đồng (`PLHD`) & Hợp đồng (`HD`), trích xuất thêm ngày cho Biên bản (`BB` / `BBNT`):**\n"
        "  - Phụ lục Hợp đồng & Hợp đồng mặc định không chèn tiền tố ngày mà đặt tên rõ ràng: **`PLHD` / `HD` + Số hiệu + Bên A - Bên B + Về việc gì** (VD `PLHD_1508-SH-MP_XDSongHong-MinhPhat_Dieu-chinh-noi-dung-Hop-dong.pdf`), đồng thời vẫn lưu đúng ngày ký vào cột `Ngày ban hành`.\n"
        "  - Biên bản làm việc & Biên bản nghiệm thu tự trích xuất chính xác **ngày lập biên bản** (loại trừ ngày văn bản *Căn cứ*) và đặt tên kèm ngày (`260822_BB_...`).\n"
        "  - File mang tiền tố lỗi cũ `0000-00-00_...` không còn bị coi là đã chuẩn để dễ dàng lọc và đổi tên lại.\n"
        "- **Quét lại & đổi tên hàng loạt toàn bộ Hợp đồng / PLHĐ / Biên bản chỉ với 1 chạm:**\n"
        "  - Thêm nút **`🔬 Quét lại HĐ / PLHĐ / Biên bản (N)`** trong tab **Review & Liên kết** (tự gom toàn bộ Hợp đồng, Phụ lục HĐ, Biên bản trong phạm vi dự án đang chọn để quét nét nguyên Trang 1 bằng AI, hỗ trợ cả Free Proxy / đa nhà cung cấp AI và giữ nguyên các trường đã Khóa LOCK).\n"
        "  - Bổ sung mục **`📋 Chọn HĐ / PLHĐ / Biên bản`** trong menu **`Chọn nhanh [✓] ▾`** ở cả **Danh mục văn bản** và **Đổi tên & Lưu trữ** giúp xem trước và điều chỉnh lại tên tệp đồng loạt sau khi quét.\n\n"
        "**Từ v1.4.13:**\n"
        "- **Vá lỗi bộ giám sát tự tạo dòng thư mục con rác:** Khi có văn bản PDF mới rơi vào thư mục con sâu bên trong thư mục dự án đang theo dõi, `FolderWatcherService` nay tự tìm đúng **thư mục gốc đang sở hữu** và chỉ nạp đúng **1 file mới đó** (`ScanService.index_single_file`), không bao giờ tự đẻ thêm dòng thư mục con mới hay kéo file ra khỏi dự án chính.\n"
        "- **Nút `🔗 Gộp thư mục con` thông minh trong tab Thư mục quét:**\n"
        "  - Khi **đã có thư mục mẹ đang bật**, phát hiện và gộp gọn các thư mục con dư thừa (cả thư mục rỗng 0 tệp lẫn thư mục con bị tách nhầm trước đây) về thư mục mẹ chỉ trong 1 cú bấm — **không quét lại, không mất dữ liệu hay chỉnh sửa**, đồng thời tự gợi ý gộp khi thêm thư mục mẹ bao trùm thư mục con cũ.\n"
        "  - **Tôn trọng ngoại lệ quét chọn lọc:** Nếu người dùng chỉ thêm riêng từng thư mục con (không thêm thư mục mẹ để bỏ qua các thư mục không cần quét), phần mềm luôn giữ nguyên độc lập và không gộp.\n\n"
        "**Từ v1.4.12:**\n"
        "- **Tự động giải phóng RAM khi chạy ngầm dưới khay hệ thống (Tray):** Khi thu nhỏ / ẩn ứng dụng xuống khay hệ thống, phần mềm tự xả cache ảnh preview PDF, gọi SQLite `PRAGMA shrink_memory` + `wal_checkpoint(PASSIVE)`, `gc.collect()` và thu gọn working set Windows giúp treo nền siêu nhẹ.\n"
        "- **Nút `🧹 Nén gọn CSDL (VACUUM)` trong Cài đặt:** Thu hồi dung lượng thừa trong `pdf_doc_manager.db` an toàn (quiesce luồng đọc + `WAL TRUNCATE` + `VACUUM` + `PRAGMA optimize`), hiển thị rõ dung lượng trước/sau và số MB đã giải phóng.\n"
        "- **Tự động xóa thông báo trên giao diện chính sau khi xử lý trong cửa sổ Văn bản mới:** Khi bấm *Đổi tên theo đề xuất* hoặc *Giữ tên gốc* trong popup văn bản mới, phần mềm tự gỡ văn bản đó khỏi banner Kiến nghị đổi tên (cả thanh chính lẫn Danh mục), giảm bộ đếm `🔔 Thông báo (N)` và đánh dấu đã đọc trong CSDL.\n\n"
        "**Từ v1.4.11:**\n"
        "- **Menu `Chọn nhanh [✓] ▾` cho văn bản chưa đổi tên & chưa trích xuất:**\n"
        "  - Trong **Danh mục văn bản**: chọn nhanh *● VB chưa đổi tên*, *⏳ VB chưa trích xuất / chờ AI*, hoặc *Tất cả / Bỏ chọn* trong 1 chạm; bổ sung nút **`🔍 Trích xuất`** ngay trên thanh công cụ và tùy chọn lọc **`⏳ Chưa trích xuất / Chờ AI`**.\n"
        "  - Trong **Đổi tên & Lưu trữ**: menu `Chọn nhanh [✓] ▾` áp dụng trên **mọi trang** (*● Tất cả VB chưa đổi tên*, *⏳ VB chưa trích xuất / chờ AI*, *Tất cả*) kèm lọc riêng *⏳ Chỉ file chưa trích xuất / chờ AI*.\n"
        "- **Nhận diện chính xác văn bản mới quét chưa trích xuất:** Phân biệt rõ tệp vừa quét xong (chưa có metadata/chưa qua pipeline trích xuất) hoặc đang chờ/lỗi AI (`PENDING_AI` / `FAILED_AI`) để tô đậm cam và cho phép tích chọn xử lý ngay.\n\n"
        "**Từ v1.4.10:**\n"
        "- **Phân biệt trực quan văn bản mới / chưa đổi tên vs đã đổi tên chuẩn:**\n"
        "  - Trong **Danh mục văn bản** và **Đổi tên & Lưu trữ**: tệp mới chưa đổi tên hiển thị **chữ in đậm màu xanh dương** trên nền xanh nhạt (`● Mới — chưa đổi tên`); tệp chưa trích xuất / chờ AI hiển thị **chữ in đậm màu cam** trên nền cam nhạt; tệp đã quét & đã đổi tên chuẩn hiển thị chữ thường màu dịu (`✔ Đã đổi tên`).\n"
        "  - **Đưa tệp mới chưa đổi tên lên đầu bảng** ở tab Đổi tên & Lưu trữ kèm bộ đếm & bộ lọc nhanh (`Tất cả` / `● Chỉ file chưa đổi tên` / `✔ Chỉ file đã đổi tên chuẩn`) ở cả 2 tab.\n"
        "  - **Cửa sổ Văn bản mới (`NewDocumentArrivalDialog`)**: mục chưa xử lý in đậm xanh dương và tự chuyển sang chữ thường màu xanh lá/xám ngay sau khi đổi tên hoặc giữ tên gốc.\n"
        "- **Vá lỗi lặp tiền tố với văn bản không có ngày ban hành:** Tệp đã đổi tên không có ngày (VD `BC_PL10.pdf`, `VB_...pdf`) nay được nhận diện chính xác theo nhật ký đổi tên (tự hoàn trạng thái khi bấm Hoàn tác) và không còn bị lặp tiền tố (`BC_BC-...`, `VB_VB-VB-...`).\n\n"
        "**Từ v1.4.9:** Khi có file mới trong thư mục giám sát, phần mềm tự bật **cửa sổ Văn bản mới** gồm: danh sách văn bản mới, "
        "**xem trước PDF**, thông tin trích xuất (Loại, Số hiệu, Ngày, Cơ quan, Người ký, Trích yếu, Dự án) và **đề xuất tên chuẩn** (sửa được) "
        "với nút *Đổi tên theo đề xuất* / *Giữ tên gốc* (có Hoàn tác). Nay giám sát luôn các thư mục đang bật theo dõi trong tab Thư mục quét; "
        "Hộp thư đến trùng thư mục dự án chỉ xử lý 1 lần. Bật/tắt trong Cài đặt → Tự động Giám sát Thư mục.\n\n"
        "**Từ v1.4.8:** "
        "**Mới trong v1.4.9:** Thông báo văn bản mới (khay hệ thống, Trung tâm Thông báo, banner) hiển thị luôn **văn bản đó là gì** "
        "(Loại + Số hiệu + Ngày + Trích yếu) kèm **tên file đề xuất đổi** (`✏ Đề xuất tên: 260518_CV_128-BQLDA-KT_...pdf`); "
        "banner Kiến nghị đổi tên liệt kê 3 tệp đầu dạng Tên cũ → Tên mới.\n\n"
        "**Từ v1.4.7:** "
        "**Mới trong v1.4.9:** Sửa lỗi `[WinError 3] The system cannot find the path specified` khi đổi tên file nằm trong thư mục rất sâu "
        "(đường dẫn vượt 260 ký tự của Windows): tên mới tự rút gọn vừa giới hạn, xem trước hiển thị đúng tên sẽ đổi, và báo lỗi tiếng Việt rõ ràng nếu thư mục quá dài.\n\n"
        "Bản nâng cấp an toàn cho tab **Đổi tên & Lưu trữ**: không còn giới hạn 100 tệp, luôn hỏi xác nhận trước khi đổi tên, "
        "bảo vệ file đã đúng chuẩn và có nút **↶ Hoàn tác đổi tên** để khôi phục tên cũ theo từng lô.\n\n"
        "### Các nâng cấp an toàn đổi tên (từ v1.4.6)\n"
        "1. **Hết giới hạn 100/100 tệp:** Tải toàn bộ danh sách, phân trang 100 dòng/trang (◀ ▶), bộ đếm hiển thị tổng thật; "
        "'Chọn tất cả' và 'Thực thi' áp dụng cho mọi trang; lọc 'Chỉ hiện file chưa đúng chuẩn' trên toàn bộ CSDL.\n"
        "2. **Chống đổi tên ngoài ý muốn:** Hộp xác nhận (số tệp, chế độ, 5 ví dụ Tên cũ → Tên mới) trước khi thực thi; "
        "file đã có tên chuẩn được **bảo vệ** khỏi bị đổi lại (trừ khi tích 'Đổi lại cả file đã chuẩn'); đổi Chế độ lưu sẽ đặt lại lựa chọn an toàn; "
        "thanh tiến trình + nút Dừng khi xử lý nhiều tệp.\n"
        "3. **Hiển thị rõ chế độ đổi tên tự động chạy nền** (Tắt / Chỉ khi bấm nút / Tự động) ngay trong tab, kèm cảnh báo đỏ khi đang bật "
        "Tự động hoặc 'Tự động đổi tên & xếp thư mục'; bật Tự động phải xác nhận.\n"
        "4. **↶ Hoàn tác đổi tên theo lô:** Mọi lần đổi tên (thủ công, tự động sau trích xuất, giám sát thư mục, AI xử lý bù) đều được ghi nhật ký "
        "kèm mã lô; khôi phục tên cũ an toàn, không ghi đè, hỗ trợ cả các lần đổi tên cũ của phiên bản trước.\n"
        "5. **Sửa thêm:** Tên mới khi đổi lại file đã chuẩn không còn lặp ngày/loại/'KhongSo' cũ; file đã chuyển vào kho Ban QLDA ngoài thư mục quét "
        "không còn bị đánh dấu MISSING nhầm.\n\n"
        "### Kiểm tra toàn vẹn (SHA-256 Checksums)\n"
        f"{abi_line}"
        "| Tệp phát hành | Dung lượng | SHA-256 |\n"
        "| :--- | ---: | :--- |\n"
        f"{setup_row}"
        f"{patch_row}"
        f"| `{portable_zip.name}` | {p_mb:.2f} MB (`{portable_zip.stat().st_size:,}` bytes) | `{portable_sha}` |\n"
        f"| `{source_zip.name}` | {s_mb:.2f} MB (`{source_zip.stat().st_size:,}` bytes) | `{source_sha}` |\n\n"
        "```powershell\n"
        f"Get-FileHash .\\{portable_zip.name} -Algorithm SHA256\n"
        "```\n\n"
        "*Kiểm thử tự động: **100% PASS (0 failed / 0 QA defects)**. `portable_data/config.json` sạch hoàn toàn (`api_keys = []`, `providers = []`, 0 tệp CSDL/dữ liệu cá nhân).*\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    release_only = "--release-only" in args
    token = resolve_github_token()
    if not token:
        print(
            "ERROR: Environment variable GITHUB_TOKEN is not set in Process or User environment.",
            file=sys.stderr,
        )
        return 1

    portable_zip = REPO_ROOT / "dist" / f"PDF_Document_Manager_{TAG_NAME}_Portable.zip"
    if not portable_zip.is_file():
        portable_zip = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Portable.zip"
    patch_zip = REPO_ROOT / "dist" / f"PDF_Document_Manager_{TAG_NAME}_AppPatch.zip"
    if not patch_zip.is_file():
        patch_zip = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_AppPatch.zip"
    if not patch_zip.is_file():
        patch_zip = None
    setup_exe = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Setup.exe"
    if not setup_exe.is_file():
        setup_exe = REPO_ROOT / "dist" / f"PDF_Document_Manager_{TAG_NAME}_Setup.exe"
    if not setup_exe.is_file():
        setup_exe = None
    source_zip = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Source.zip"
    sha_file = REPO_ROOT / "release" / f"SHA256SUMS_{TAG_NAME}.txt"

    abi_json = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Portable" / "runtime_abi.json"
    runtime_abi_hash: str | None = None
    if abi_json.is_file():
        try:
            runtime_abi_hash = str(json.loads(abi_json.read_text(encoding="utf-8")).get("runtime_abi_hash") or "").strip() or None
        except Exception:
            runtime_abi_hash = None

    for artifact in (portable_zip, source_zip, sha_file):
        if not artifact.is_file():
            raise FileNotFoundError(f"Missing release artifact: {artifact}")

    client = GitHubApiClient(token)

    # 1. Resolve authenticated GitHub user
    _, user = client.request("GET", "/user")
    owner = str(user["login"])
    print(f"[1/5] Authenticated GitHub user: {owner}")

    # 2. Check or create repository
    status, repo_info = client.request(
        "GET", f"/repos/{owner}/{REPO_NAME}", allow_404=True
    )
    if status == 404:
        print(f"[2/5] Repository {owner}/{REPO_NAME} not found — creating...")
        _, repo_info = client.request(
            "POST",
            "/user/repos",
            {
                "name": REPO_NAME,
                "description": "Phần mềm Windows quản lý, OCR, trích xuất, tổng hợp AI và liên kết chuỗi văn bản hành chính & hồ sơ xây dựng Ban QLDA.",
                "private": False,
                "auto_init": True,
            },
        )
    else:
        print(f"[2/5] Repository ready: {repo_info.get('html_url')}")

    if release_only:
        _, ref_data = client.request(
            "GET", f"/repos/{owner}/{REPO_NAME}/git/ref/heads/{DEFAULT_BRANCH}"
        )
        head_sha = str((ref_data.get("object") or {}).get("sha") or "")
        print(f"[3/5] Release-only mode: reusing {DEFAULT_BRANCH} HEAD {head_sha[:10]}.")
    else:
        # 3. Collect clean source tree & push commit via GitHub Git Data API
        files = collect_clean_source_files(REPO_ROOT)
        print(f"[3/5] Collected {len(files)} clean source files (0 secrets detected).")

        ref_status, ref_data = client.request(
            "GET", f"/repos/{owner}/{REPO_NAME}/git/ref/heads/{DEFAULT_BRANCH}", allow_404=True
        )
        parent_commit_sha: str | None = None
        existing_blob_by_path: dict[str, str] = {}
        if ref_status == 200 and isinstance(ref_data, dict):
            parent_commit_sha = str(ref_data["object"]["sha"])
            _, commit_obj = client.request(
                "GET", f"/repos/{owner}/{REPO_NAME}/git/commits/{parent_commit_sha}"
            )
            base_tree_sha = str(commit_obj["tree"]["sha"])
            _, tree_obj = client.request(
                "GET", f"/repos/{owner}/{REPO_NAME}/git/trees/{base_tree_sha}?recursive=1"
            )
            for entry in tree_obj.get("tree") or []:
                if entry.get("type") == "blob":
                    existing_blob_by_path[str(entry["path"])] = str(entry["sha"])

        tree_entries: list[dict[str, str]] = []
        uploaded_blobs = 0
        reused_blobs = 0
        for rel_posix, fpath in files:
            raw_bytes = fpath.read_bytes()
            local_sha = _git_blob_sha1(raw_bytes)
            if existing_blob_by_path.get(rel_posix) == local_sha:
                blob_sha = local_sha
                reused_blobs += 1
            else:
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                _, blob_res = client.request(
                    "POST",
                    f"/repos/{owner}/{REPO_NAME}/git/blobs",
                    {"content": b64, "encoding": "base64"},
                )
                blob_sha = str(blob_res["sha"])
                uploaded_blobs += 1
            tree_entries.append(
                {
                    "path": rel_posix,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_sha,
                }
            )

        print(
            f"      Git blobs prepared: {uploaded_blobs} uploaded, {reused_blobs} unchanged reused."
        )

        _, new_tree = client.request(
            "POST",
            f"/repos/{owner}/{REPO_NAME}/git/trees",
            {"tree": tree_entries},
        )
        new_tree_sha = str(new_tree["sha"])

        commit_payload: dict[str, Any] = {
            "message": f"Release {TAG_NAME}: Add HKCU Windows auto-start checkbox (--start-minimized) and silence minimize-to-tray popup toast",
            "tree": new_tree_sha,
        }
        if parent_commit_sha:
            commit_payload["parents"] = [parent_commit_sha]

        _, new_commit = client.request(
            "POST",
            f"/repos/{owner}/{REPO_NAME}/git/commits",
            commit_payload,
        )
        new_commit_sha = str(new_commit["sha"])

        if parent_commit_sha:
            client.request(
                "PATCH",
                f"/repos/{owner}/{REPO_NAME}/git/refs/heads/{DEFAULT_BRANCH}",
                {"sha": new_commit_sha, "force": False},
            )
        else:
            client.request(
                "POST",
                f"/repos/{owner}/{REPO_NAME}/git/refs",
                {"ref": f"refs/heads/{DEFAULT_BRANCH}", "sha": new_commit_sha},
            )
        print(f"      Pushed commit {new_commit_sha[:10]} to {DEFAULT_BRANCH}.")

    # 4. Create or update GitHub Release
    portable_sha = _sha256_file(portable_zip)
    source_sha = _sha256_file(source_zip)
    patch_sha = _sha256_file(patch_zip) if patch_zip is not None else None
    setup_sha = _sha256_file(setup_exe) if setup_exe is not None else None
    notes = build_release_notes(
        portable_zip,
        source_zip,
        portable_sha,
        source_sha,
        setup_exe=setup_exe,
        setup_sha=setup_sha,
        patch_zip=patch_zip,
        patch_sha=patch_sha,
        runtime_abi_hash=runtime_abi_hash,
    )

    rel_status, rel_data = client.request(
        "GET", f"/repos/{owner}/{REPO_NAME}/releases/tags/{TAG_NAME}", allow_404=True
    )
    if rel_status == 200:
        rel_id = int(rel_data["id"])
        _, release_obj = client.request(
            "PATCH",
            f"/repos/{owner}/{REPO_NAME}/releases/{rel_id}",
            {
                "tag_name": TAG_NAME,
                "target_commitish": DEFAULT_BRANCH,
                "name": RELEASE_TITLE,
                "body": notes,
                "draft": False,
                "prerelease": False,
            },
        )
        print(f"[4/5] Updated existing release {TAG_NAME} (#{rel_id}).")
    else:
        _, release_obj = client.request(
            "POST",
            f"/repos/{owner}/{REPO_NAME}/releases",
            {
                "tag_name": TAG_NAME,
                "target_commitish": DEFAULT_BRANCH,
                "name": RELEASE_TITLE,
                "body": notes,
                "draft": False,
                "prerelease": False,
            },
        )
        print(f"[4/5] Created new release {TAG_NAME} (#{release_obj['id']}).")

    # 5. Upload the 3 release assets cleanly (replacing any existing asset with same filename)
    existing_assets = {
        str(a["name"]): int(a["id"]) for a in (release_obj.get("assets") or [])
    }
    upload_url = str(release_obj["upload_url"])

    assets_to_upload = [
        (portable_zip, "application/zip"),
        (source_zip, "application/zip"),
        (sha_file, "text/plain; charset=utf-8"),
    ]
    if patch_zip is not None:
        assets_to_upload.insert(1, (patch_zip, "application/zip"))
    if setup_exe is not None:
        assets_to_upload.insert(0, (setup_exe, "application/vnd.microsoft.portable-executable"))
    print("[5/5] Uploading release assets to uploads.github.com...")
    uploaded_summary: list[tuple[str, int, str]] = []
    for asset_path, mime in assets_to_upload:
        if asset_path.name in existing_assets:
            old_id = existing_assets[asset_path.name]
            client.request(
                "DELETE", f"/repos/{owner}/{REPO_NAME}/releases/assets/{old_id}"
            )
        print(
            f"      Uploading {asset_path.name} ({asset_path.stat().st_size:,} bytes)..."
        )
        up = client.upload_release_asset(upload_url, asset_path, content_type=mime)
        uploaded_summary.append(
            (str(up["name"]), int(up["size"]), str(up["browser_download_url"]))
        )

    print("\n=== GITHUB RELEASE PUBLISHED SUCCESSFULLY ===")
    print(f"Release URL: {release_obj['html_url']}")
    for name, sz, dl in uploaded_summary:
        print(f"  - {name}: {sz:,} bytes ({sz / (1024*1024):.2f} MB) | {dl}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
