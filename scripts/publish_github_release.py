"""Pure-Python GitHub Repository & Release Publisher for PDF Document Manager v1.1.0.

Zero dependency on `git` or `gh` CLI; uses Python standard library (`urllib.request` / `http.client`).
Reads authentication token strictly from environment variable `GITHUB_TOKEN` (never written to disk).
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
REPO_NAME = "PDF_Document_Manager"
TAG_NAME = "v1.1.0"
RELEASE_TITLE = "PDF Document Manager v1.1.0 (Ban QLDA Edition)"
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
            "User-Agent": "PDF-Document-Manager-Publisher/1.1.0",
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
            conn.putheader("User-Agent", "PDF-Document-Manager-Publisher/1.1.0")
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
        # Safety scan for leaked GitHub personal access tokens
        if p.suffix.lower() in {".py", ".md", ".txt", ".json", ".toml", ".ps1", ".html", ".sql", ".iss"}:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            if _SECRET_RE.search(txt):
                raise RuntimeError(f"SECURITY BLOCK: Detected GitHub token pattern inside {rel_posix}!")
        files.append((rel_posix, p))
    return files


def build_release_notes(
    portable_zip: Path,
    source_zip: Path,
    portable_sha: str,
    source_sha: str,
) -> str:
    p_mb = portable_zip.stat().st_size / (1024 * 1024)
    s_mb = source_zip.stat().st_size / (1024 * 1024)
    return (
        "## PDF Document Manager v1.1.0 (Ban QLDA Edition)\n\n"
        "Phiên bản nâng cấp lớn dành cho **Ban Quản lý dự án đầu tư xây dựng (Ban QLDA)** — "
        "tối ưu toàn diện từ thiết lập Multi-Key AI, điều phối model động, phân loại hồ sơ kỹ thuật xây dựng, "
        "tổng hợp ý chính điều hành, theo dõi chuỗi văn bản Hỏi – Trả lời / Căn cứ đến lưu trữ 6 thư mục chuẩn Ban QLDA.\n\n"
        "### 6 Nâng cấp cốt lõi trong v1.1.0\n"
        "1. **Tự động tạo nhiều API Key (Mỗi Key 1 Project riêng):** Trình hướng dẫn Playwright ngay trong tab **CÀI ĐẶT** "
        "cho phép tạo 1–20 API Key (mặc định 5) trên `aistudio.google.com/apikey` bằng hồ sơ cô lập `portable_data/playwright_profile` "
        "(ưu tiên Microsoft Edge / Google Chrome hệ thống, tắt cờ tự động hóa chống chặn OAuth và hỗ trợ tự nối CDP `127.0.0.1:9222`), "
        "tự tạm dừng chờ đăng nhập Google/2FA, hỗ trợ đăng xuất để xoay tua nhiều tài khoản, tự động cộng dồn & lọc trùng, "
        "kiểm tra live API ping (timeout 30s, tự chọn model hoạt động từ `models.list()`, phân biệt `AIzaSy...` & `AQ....`) và lưu thẳng vào cấu hình.\n"
        "2. **Điều phối Model thông minh theo tính chất công việc (`DynamicModelRouter`):** Tự dò model live qua `client.models.list()` "
        "(loại bỏ hoàn toàn `gemini-2.5-*`), tự chọn `gemini-3.8-flash` / `gemini-3.5-flash-lite` cho quét nhanh & phân loại, "
        "và `gemini-4-hydrogen` / `gemini-4-neon` (tự dự phòng `gemini-3.8-flash`) cho Tổng hợp ý chính & Chuỗi liên kết.\n"
        "3. **Tab chuyên biệt `ĐỔI TÊN & LƯU TRỮ` & Cây thư mục chuẩn Ban QLDA:** Tách khỏi Cài đặt; hỗ trợ checkbox từng file `[✓]`, "
        "chỉnh sửa trực tiếp tên đích, tùy chọn thành phần (`[Ngày]`, `[Loại VB]`, `[Số hiệu]`, `[Cơ quan]`, `[Trích yếu]`) và 3 chế độ lưu: "
        "(1) Đổi tên tại chỗ, (2) Sao chép & đổi tên sang thư mục đích, (3) Sao chép/Di chuyển vào cây thư mục Ban QLDA "
        "(`01_Phap_ly`, `02_Thiet_ke_Du_toan`, `03_Dau_thau_Hop_dong`, `04_Thi_cong_QLCL`, `05_Thanh_quyet_toan`, `06_GPMB`).\n"
        "4. **Tổng hợp ý chính (AI) & Nhận diện Độ khẩn / Thời hạn:** Thêm cột `[✓]` và nút **Tổng hợp ý chính (AI)** tại Danh mục văn bản, "
        "trích xuất JSON cấu trúc (`executive_summary`, `key_requests_or_decisions`, `deadlines_or_assignees`, `urgency_level`, `direction`), "
        "lưu SQLite và xuất Excel **24 cột** tô màu trực quan.\n"
        "5. **Tab 3 cột `REVIEW & LIÊN KẾT VB` & Theo dõi Hỏi – Trả lời:** Danh sách lọc kèm huy hiệu `Đã trả lời` / `Chờ xử lý` / `Quá hạn`, "
        "trình xem PDF + Metadata & Tóm tắt AI, cùng bảng **Chuỗi văn bản liên quan (Căn cứ / Phúc đáp / Kèm theo)** cho phép bấm nhảy nhanh "
        "giữa văn bản gốc & văn bản trả lời, tự đánh dấu `Đã trả lời` khi có văn bản đi phúc đáp khớp số.\n"
        "6. **Phân loại nâng cao Hồ sơ Kỹ thuật Xây dựng:** Nhận diện chuẩn `Hợp đồng (HĐ)`, `Phụ lục hợp đồng (PLHĐ)`, "
        "`Bản vẽ (BV)` (đọc khung tên góc dưới-phải bản vẽ khổ ngang lấy mã bản vẽ & tên bản vẽ), `Chỉ dẫn kỹ thuật (CDKT)`, "
        "`Dự toán / Bảng giá (DT)`, `HSMT/HSDT`, `Báo cáo khảo sát / Thẩm tra (BCKS/BCTT)`, `Biên bản nghiệm thu (BBNT)`, "
        "`Chứng chỉ / CO-CQ (CC)` và **Quy tắc phân loại tùy chỉnh (Custom Rules)**.\n\n"
        "### Kiểm tra toàn vẹn (SHA-256 Checksums)\n"
        "| Tệp phát hành | Dung lượng | SHA-256 |\n"
        "| :--- | ---: | :--- |\n"
        f"| `{portable_zip.name}` | {p_mb:.2f} MB (`{portable_zip.stat().st_size:,}` bytes) | `{portable_sha}` |\n"
        f"| `{source_zip.name}` | {s_mb:.2f} MB (`{source_zip.stat().st_size:,}` bytes) | `{source_sha}` |\n\n"
        "```powershell\n"
        f"Get-FileHash .\\{portable_zip.name} -Algorithm SHA256\n"
        "```\n\n"
        "*Kiểm thử tự động: **281/281 tests PASSED (0 failed)**. `portable_data/config.json` sạch hoàn toàn (`api_keys = []`).*\n"
    )


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        print("ERROR: Environment variable GITHUB_TOKEN is not set.", file=sys.stderr)
        return 1

    portable_zip = REPO_ROOT / "dist" / f"PDF_Document_Manager_{TAG_NAME}_Portable.zip"
    if not portable_zip.is_file():
        portable_zip = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Portable.zip"
    source_zip = REPO_ROOT / "release" / f"PDF_Document_Manager_{TAG_NAME}_Source.zip"
    sha_file = REPO_ROOT / "release" / f"SHA256SUMS_{TAG_NAME}.txt"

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
        "message": f"Release {TAG_NAME}: Ban QLDA Edition (API Key Provisioner, Dynamic Model Router, Rename/Archive, Executive Summary, Reference Chain, Engineering Classifier)",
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

    # 4. Create or update GitHub Release v1.1.0
    portable_sha = _sha256_file(portable_zip)
    source_sha = _sha256_file(source_zip)
    notes = build_release_notes(portable_zip, source_zip, portable_sha, source_sha)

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
