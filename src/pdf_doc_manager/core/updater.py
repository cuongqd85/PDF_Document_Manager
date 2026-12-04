"""Safe Non-Destructive GitHub Releases Updater & User-Data Storage Migrator (v1.2.0).

Guarantees:
1. Never overwrites or deletes `portable_data/` (including `config.json`, SQLite DBs,
   `backups/`, and `playwright_profile/`) when extracting or applying an update.
2. Queries `https://api.github.com/repos/cuongqd85/PDF_Document_Manager/releases/latest`
   using Python stdlib (`urllib.request`) with zero external dependencies.
3. Supports 1-click migration of user data between `portable_data/` and
   `%LOCALAPPDATA%\\PDF_Document_Manager` using SQLite Online Backup API (WAL-safe).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.config import (
    AppConfig,
    resolve_local_appdata_data_dir,
    write_storage_preference_mode,
)
from pdf_doc_manager.constants import (
    APP_VERSION,
    GITHUB_LATEST_RELEASE_URL,
    PORTABLE_FLAG_FILENAME,
)

logger = logging.getLogger("pdf_doc_manager.core.updater")

HttpGetJsonFn = Callable[[str, dict[str, str], int], tuple[int, dict[str, Any]]]
DownloadFn = Callable[[str, Path, Callable[[int, int], None] | None, int], Path]

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

# Top-level folder/file names that belong strictly to user state and must NEVER be
# overwritten by an application binary update.
PROTECTED_TOP_LEVEL_NAMES: frozenset[str] = frozenset(
    {
        "portable_data",
        "playwright_profile",
        "config.json",
        "documents.db",
        "pdf_doc_manager.db",
    }
)

PROTECTED_SUFFIXES: frozenset[str] = frozenset(
    {".db", ".db-wal", ".db-shm"}
)


def parse_semver(version_text: str) -> tuple[int, int, int]:
    """Parse a release tag or version string (e.g. 'v1.2.0', '1.2.1-beta') into (major, minor, patch)."""
    cleaned = (version_text or "").strip()
    m = _SEMVER_RE.search(cleaned)
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def is_newer_version(latest_tag: str, current_version: str = APP_VERSION) -> bool:
    """Return True if `latest_tag` is strictly newer than `current_version`."""
    return parse_semver(latest_tag) > parse_semver(current_version)


def is_protected_user_data_path(rel_posix_path: str) -> bool:
    """Return True if a relative archive path touches protected user data (`portable_data/`, DBs, config, profile)."""
    norm = rel_posix_path.replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True
    lowered = [p.lower() for p in parts]
    if lowered[0] in PROTECTED_TOP_LEVEL_NAMES:
        return True
    if "portable_data" in lowered or "playwright_profile" in lowered:
        return True
    fname = lowered[-1]
    if fname in ("config.json", "documents.db", "pdf_doc_manager.db"):
        return True
    for suf in PROTECTED_SUFFIXES:
        if fname.endswith(suf):
            return True
    return False


@dataclass(slots=True)
class ReleaseInfo:
    """Parsed metadata of a GitHub Release."""

    tag_name: str
    version: str
    title: str
    body: str
    html_url: str
    published_at: str = ""
    portable_zip_name: str | None = None
    portable_zip_url: str | None = None
    portable_zip_size: int = 0
    sha256_asset_url: str | None = None


@dataclass(slots=True)
class UpdateCheckResult:
    """Result returned by `GitHubUpdater.check_for_updates()`."""

    has_update: bool
    current_version: str
    latest_version: str
    release: ReleaseInfo | None = None
    error_message: str | None = None


@dataclass(slots=True)
class UpdateApplyResult:
    """Result returned after extracting or staging an update archive."""

    ok: bool
    extracted_files: list[str] = field(default_factory=list)
    skipped_protected_files: list[str] = field(default_factory=list)
    staging_dir: Path | None = None
    payload_root: Path | None = None
    restart_script_path: Path | None = None
    message: str = ""


@dataclass(slots=True)
class StorageMigrationResult:
    """Outcome of migrating user data between `portable_data/` and `%LOCALAPPDATA%\\PDF_Document_Manager`."""

    ok: bool
    source_dir: Path
    target_dir: Path
    target_mode: str  # "localappdata" | "portable"
    migrated_items: list[str] = field(default_factory=list)
    integrity_ok: bool = True
    message: str = ""


def _default_http_get_json(
    url: str,
    headers: dict[str, str],
    timeout: int,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw.strip().startswith("{") else {"message": raw}
        except json.JSONDecodeError:
            payload = {"message": raw}
        return int(err.code), payload


def _default_download_file(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None,
    timeout: int,
) -> Path:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"PDF-Document-Manager-Updater/{APP_VERSION}",
        },
        method="GET",
    )
    ctx = ssl.create_default_context()
    tmp_dest = dest_path.with_suffix(dest_path.suffix + ".part")
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        with tmp_dest.open("wb") as fh:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                downloaded += len(chunk)
                if progress_cb is not None:
                    progress_cb(downloaded, total)
    os.replace(tmp_dest, dest_path)
    return dest_path


def _strip_single_archive_root(names: list[str]) -> str | None:
    """Detect if all ZIP entries share a single top-level wrapper folder (e.g. `PDF_Document_Manager_v1.3.0_Portable/`)."""
    top_folders: set[str] = set()
    for raw in names:
        clean = raw.replace("\\", "/").strip("/")
        if not clean:
            continue
        first = clean.split("/", 1)[0]
        if first.lower() in {"__macosx", ".ds_store"}:
            continue
        top_folders.add(first)
        if len(top_folders) > 1:
            return None
    if len(top_folders) == 1:
        only = next(iter(top_folders))
        # Only strip if it looks like a wrapper folder (contains nested entries and isn't `_internal` or `resources`)
        if only.lower() not in {"_internal", "resources", "assets", "portable_data"}:
            has_nested = any("/" in n.replace("\\", "/").strip("/") for n in names)
            if has_nested:
                return only
    return None


def resolve_staged_payload_root(
    staging_dir: Path,
    *,
    exe_name: str = "PDFDocumentManager.exe",
) -> Path:
    """Resolve the actual application payload directory inside `_update_staging/`.

    Automatically unwraps a single top-level wrapper directory (e.g.
    `_update_staging/PDF_Document_Manager_v1.3.0_Portable/`) so `PDFDocumentManager.exe`
    and `_internal/` sit directly at the returned payload root.
    """
    current = Path(staging_dir).expanduser().resolve()
    for _ in range(3):
        if (current / exe_name).is_file() or (current / "_internal").is_dir():
            return current
        entries = [
            p
            for p in current.iterdir()
            if p.name.lower() not in {"__macosx", ".ds_store", "apply_update.bat"}
        ]
        dirs = [p for p in entries if p.is_dir()]
        files = [p for p in entries if p.is_file()]
        if len(dirs) == 1 and not files and dirs[0].name.lower() not in {
            "_internal",
            "resources",
            "assets",
            "portable_data",
        }:
            current = dirs[0]
            continue
        # Even if stray root files exist alongside a wrapper dir containing the real payload, pick that wrapper
        matching = [
            d for d in dirs if (d / exe_name).is_file() or (d / "_internal").is_dir()
        ]
        if len(matching) == 1:
            return matching[0]
        break
    return current


def strip_protected_user_data_from_staging(
    payload_root: Path,
    staging_dir: Path | None = None,
) -> list[str]:
    """Delete any `portable_data/`, `playwright_profile/`, or user DB/config files inside staging."""
    removed: list[str] = []
    roots: list[Path] = [Path(payload_root).expanduser().resolve()]
    if staging_dir is not None:
        st_res = Path(staging_dir).expanduser().resolve()
        if st_res not in roots:
            roots.append(st_res)

    for root in roots:
        if not root.is_dir():
            continue
        for dirname in ("portable_data", "playwright_profile"):
            target_dir = root / dirname
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
                removed.append(f"{dirname}/")
        for item in list(root.iterdir()):
            if not item.is_file():
                continue
            low = item.name.lower()
            if low in ("config.json", "documents.db", "pdf_doc_manager.db") or any(
                low.endswith(suf) for suf in PROTECTED_SUFFIXES
            ):
                item.unlink(missing_ok=True)
                removed.append(item.name)
    return removed


def launch_update_script(script_path: Path, *, app_dir: Path | None = None) -> subprocess.Popen[Any] | None:
    """Spawn the detached out-of-process `_update_staging/apply_update.bat` swap script on Windows."""
    resolved_script = Path(script_path).expanduser().resolve()
    if not resolved_script.is_file():
        raise FileNotFoundError(f"Không tìm thấy script cập nhật: {resolved_script}")
    if os.name != "nt":
        return None
    work_dir = (
        Path(app_dir).expanduser().resolve()
        if app_dir is not None
        else resolved_script.parent.parent
    )
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    return subprocess.Popen(
        ["cmd.exe", "/c", str(resolved_script)],
        cwd=str(work_dir),
        creationflags=creationflags,
        close_fds=True,
    )


def extract_update_archive(
    zip_path: Path,
    target_dir: Path,
    *,
    preserve_existing_portable_flag: bool = True,
) -> UpdateApplyResult:
    """Extract updated app binaries from a Portable ZIP into `target_dir`, STRICTLY skipping `portable_data/`.

    Guarantees:
    - Existing `portable_data/` (`config.json`, `documents.db` / `pdf_doc_manager.db`, `playwright_profile/`,
      `backups/`, `logs/`, `cache/`) is NEVER overwritten or touched.
    - Existing `portable.flag` is preserved when `preserve_existing_portable_flag=True`.
    - Rejects any Zip Slip (`..`) archive paths.
    """
    src_zip = Path(zip_path).expanduser().resolve()
    dest_root = Path(target_dir).expanduser().resolve()
    if not src_zip.is_file():
        return UpdateApplyResult(ok=False, message=f"Không tìm thấy gói cập nhật ZIP: {src_zip}")

    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    skipped: list[str] = []

    with zipfile.ZipFile(src_zip, "r") as zf:
        infos = zf.infolist()
        wrapper_root = _strip_single_archive_root([i.filename for i in infos])

        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or raw_name.endswith("/"):
                continue

            rel_name = raw_name.lstrip("/")
            if wrapper_root and rel_name.startswith(wrapper_root + "/"):
                rel_name = rel_name[len(wrapper_root) + 1 :]
            rel_name = rel_name.strip("/")
            if not rel_name:
                continue

            # Zip Slip defense
            norm_parts = Path(rel_name).parts
            if any(part in ("..", "") for part in norm_parts) or Path(rel_name).is_absolute():
                skipped.append(rel_name)
                continue

            # Strict non-destructive protection of user data
            if is_protected_user_data_path(rel_name):
                skipped.append(rel_name)
                continue

            if (
                preserve_existing_portable_flag
                and rel_name.lower() == PORTABLE_FLAG_FILENAME.lower()
                and (dest_root / PORTABLE_FLAG_FILENAME).exists()
            ):
                skipped.append(rel_name)
                continue

            dest_file = (dest_root / rel_name).resolve()
            if not str(dest_file).startswith(str(dest_root)):
                skipped.append(rel_name)
                continue

            dest_file.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_fh, dest_file.open("wb") as out_fh:
                shutil.copyfileobj(src_fh, out_fh)
            extracted.append(rel_name)

    return UpdateApplyResult(
        ok=True,
        extracted_files=extracted,
        skipped_protected_files=skipped,
        staging_dir=dest_root,
        message=(
            f"Đã giải nén {len(extracted)} tệp ứng dụng (bảo toàn nguyên vẹn "
            f"{len(skipped)} mục dữ liệu người dùng)."
        ),
    )


class GitHubUpdater:
    """Checks GitHub Releases for newer versions and applies safe non-destructive updates."""

    def __init__(
        self,
        *,
        latest_release_url: str = GITHUB_LATEST_RELEASE_URL,
        http_get_json: HttpGetJsonFn | None = None,
        download_fn: DownloadFn | None = None,
    ) -> None:
        self.latest_release_url = latest_release_url
        self._http_get_json = http_get_json or _default_http_get_json
        self._download_fn = download_fn or _default_download_file

    def check_for_updates(
        self,
        *,
        current_version: str = APP_VERSION,
        timeout: int = 15,
    ) -> UpdateCheckResult:
        """Query GitHub latest release API and compare against `current_version`."""
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"PDF-Document-Manager-Updater/{current_version}",
        }
        try:
            status, data = self._http_get_json(self.latest_release_url, headers, timeout)
        except Exception as exc:
            return UpdateCheckResult(
                has_update=False,
                current_version=current_version,
                latest_version=current_version,
                error_message=f"Không thể kết nối GitHub Releases: {exc}",
            )

        if status != 200 or not isinstance(data, dict):
            msg = data.get("message", f"HTTP {status}") if isinstance(data, dict) else f"HTTP {status}"
            return UpdateCheckResult(
                has_update=False,
                current_version=current_version,
                latest_version=current_version,
                error_message=f"GitHub trả về lỗi ({status}): {msg}",
            )

        tag_name = str(data.get("tag_name") or "").strip()
        latest_ver = tag_name.lstrip("vV") or current_version
        assets = data.get("assets") or []

        portable_name: str | None = None
        portable_url: str | None = None
        portable_size = 0
        sha_url: str | None = None

        for asset in assets:
            if not isinstance(asset, dict):
                continue
            aname = str(asset.get("name") or "")
            dl_url = str(asset.get("browser_download_url") or "")
            low = aname.lower()
            if low.endswith(".zip") and "portable" in low:
                portable_name = aname
                portable_url = dl_url
                portable_size = int(asset.get("size") or 0)
            elif low.endswith(".zip") and "source" not in low and portable_url is None:
                portable_name = aname
                portable_url = dl_url
                portable_size = int(asset.get("size") or 0)
            elif "sha256" in low and low.endswith(".txt"):
                sha_url = dl_url

        release = ReleaseInfo(
            tag_name=tag_name or f"v{latest_ver}",
            version=latest_ver,
            title=str(data.get("name") or tag_name or f"v{latest_ver}"),
            body=str(data.get("body") or ""),
            html_url=str(data.get("html_url") or ""),
            published_at=str(data.get("published_at") or ""),
            portable_zip_name=portable_name,
            portable_zip_url=portable_url,
            portable_zip_size=portable_size,
            sha256_asset_url=sha_url,
        )
        return UpdateCheckResult(
            has_update=is_newer_version(tag_name or latest_ver, current_version),
            current_version=current_version,
            latest_version=latest_ver,
            release=release,
        )

    def download_release_zip(
        self,
        release: ReleaseInfo,
        dest_dir: Path,
        *,
        progress_cb: Callable[[int, int], None] | None = None,
        timeout: int = 300,
    ) -> Path:
        """Download the Portable `.zip` asset for `release` into `dest_dir`."""
        if not release.portable_zip_url:
            raise ValueError("Phiên bản phát hành chưa đính kèm tệp Portable (.zip).")
        filename = release.portable_zip_name or f"PDF_Document_Manager_{release.tag_name}_Portable.zip"
        target = Path(dest_dir).expanduser().resolve() / filename
        return self._download_fn(release.portable_zip_url, target, progress_cb, timeout)

    def stage_update_and_build_restart_script(
        self,
        zip_path: Path,
        app_dir: Path,
        *,
        exe_name: str = "PDFDocumentManager.exe",
        current_pid: int | None = None,
        launch_helper: bool = False,
    ) -> UpdateApplyResult:
        """Extract update binaries into `_update_staging/`, unwrap single top-level folder, strip `portable_data/`,
        and generate detached atomic swap script `_update_staging/apply_update.bat`.

        When `launch_helper=True`, launches `_update_staging/apply_update.bat` detached so it waits for
        `current_pid` to exit, replaces locked `.exe` & `_internal/` files while excluding `portable_data/`,
        cleans up `_update_staging/`, and relaunches `exe_name`.
        """
        resolved_app = Path(app_dir).expanduser().resolve()
        staging_dir = resolved_app / "_update_staging"
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

        extract_res = extract_update_archive(
            zip_path,
            staging_dir,
            preserve_existing_portable_flag=False,
        )
        if not extract_res.ok:
            return extract_res

        # Resolve actual payload root if archive still contains a wrapper directory
        payload_root = resolve_staged_payload_root(staging_dir, exe_name=exe_name)

        # Defense-in-depth: strictly delete any portable_data/ or user DB/config in staging
        removed_protected = strip_protected_user_data_from_staging(payload_root, staging_dir)
        for item in removed_protected:
            if item not in extract_res.skipped_protected_files:
                extract_res.skipped_protected_files.append(item)

        # Never carry portable.flag into staging if user already has one in app_dir
        for root_cand in (payload_root, staging_dir):
            staged_flag = root_cand / PORTABLE_FLAG_FILENAME
            if staged_flag.exists() and (resolved_app / PORTABLE_FLAG_FILENAME).exists():
                staged_flag.unlink(missing_ok=True)
                if PORTABLE_FLAG_FILENAME not in extract_res.skipped_protected_files:
                    extract_res.skipped_protected_files.append(PORTABLE_FLAG_FILENAME)

        pid_val = int(current_pid if current_pid is not None else os.getpid())
        script_path = staging_dir / "apply_update.bat"
        exe_path = resolved_app / exe_name

        # Out-of-process atomic swap script:
        # 1. Wait for parent PID to exit (Wait-Process + exact PID check + taskkill /F safety net)
        # 2. Mirror/copy staged payload over app_dir strictly excluding portable_data/ & staging
        # 3. Relaunch updated PDFDocumentManager.exe & asynchronously clean up _update_staging/
        script_lines = [
            "@echo off",
            "setlocal EnableExtensions",
            "chcp 65001 >nul",
            f"set PARENT_PID={pid_val}",
            f'set "STAGING={staging_dir}"',
            f'set "PAYLOAD={payload_root}"',
            f'set "DST={resolved_app}"',
            f'set "EXE={exe_path}"',
            'powershell -NoProfile -WindowStyle Hidden -Command "$p = Get-Process -Id %PARENT_PID% -ErrorAction SilentlyContinue; if ($p) { try { Wait-Process -Id %PARENT_PID% -Timeout 20 -ErrorAction SilentlyContinue } catch {} }" >nul 2>&1',
            "set /a WAIT_TRIES=0",
            ":wait_exit",
            'tasklist /FI "PID eq %PARENT_PID%" /NH 2>nul | findstr /R /C:" %PARENT_PID% " >nul',
            "if not errorlevel 1 (",
            "  set /a WAIT_TRIES+=1",
            "  if %WAIT_TRIES% GEQ 10 (",
            "    taskkill /PID %PARENT_PID% /T /F >nul 2>&1",
            "    timeout /t 1 /nobreak >nul",
            "    goto apply_swap",
            "  )",
            "  timeout /t 1 /nobreak >nul",
            "  goto wait_exit",
            ")",
            ":apply_swap",
            "timeout /t 1 /nobreak >nul",
            'robocopy "%PAYLOAD%" "%DST%" /E /IS /IT /R:10 /W:1 /XD portable_data playwright_profile backups _update_staging /XF config.json documents.db pdf_doc_manager.db apply_update.bat >nul',
            'if exist "%PAYLOAD%\\_internal" robocopy "%PAYLOAD%\\_internal" "%DST%\\_internal" /MIR /R:10 /W:1 >nul',
            'cd /d "%DST%"',
            'if exist "%EXE%" start "" /D "%DST%" "%EXE%"',
            'start "" /B cmd /c "timeout /t 2 /nobreak >nul & rmdir /S /Q ""%STAGING%"" >nul 2>&1"',
            "exit /b 0",
        ]
        script_path.write_text("\r\n".join(script_lines) + "\r\n", encoding="utf-8")

        if launch_helper:
            launch_update_script(script_path, app_dir=resolved_app)

        extract_res.staging_dir = staging_dir
        extract_res.payload_root = payload_root
        extract_res.restart_script_path = script_path
        extract_res.message = (
            f"Đã chuẩn bị {len(extract_res.extracted_files)} tệp cập nhật "
            f"(bỏ qua an toàn {len(extract_res.skipped_protected_files)} mục dữ liệu người dùng)."
        )
        return extract_res


def migrate_user_data_storage(
    config: AppConfig,
    *,
    to_local_appdata: bool,
    db: Any | None = None,
    app_root: Path | None = None,
    target_dir_override: Path | None = None,
    persist_preference: bool = True,
) -> StorageMigrationResult:
    """Migrate `config.json`, SQLite DB (WAL-safe), `playwright_profile/`, `backups/`, and `cache/`
    between `portable_data/` and `%LOCALAPPDATA%\\PDF_Document_Manager`.
    """
    source_dir = config.paths.base_dir.expanduser().resolve()
    if target_dir_override is not None:
        target_dir = target_dir_override.expanduser().resolve()
    elif to_local_appdata:
        target_dir = resolve_local_appdata_data_dir()
    else:
        root = (app_root or Path.cwd()).expanduser().resolve()
        target_dir = (root / "portable_data").resolve()

    target_mode = "localappdata" if to_local_appdata else "portable"
    if source_dir == target_dir:
        if persist_preference:
            write_storage_preference_mode(target_mode)
        return StorageMigrationResult(
            ok=True,
            source_dir=source_dir,
            target_dir=target_dir,
            target_mode=target_mode,
            message="Dữ liệu người dùng đã nằm sẵn tại thư mục đích.",
        )

    target_dir.mkdir(parents=True, exist_ok=True)
    migrated: list[str] = []

    # 1. WAL-safe SQLite snapshot copy
    target_data_dir = target_dir / "data"
    target_data_dir.mkdir(parents=True, exist_ok=True)
    src_db_path = config.paths.db_path
    dst_db_path = target_data_dir / src_db_path.name
    integrity_ok = True

    if db is not None and hasattr(db, "backup_to"):
        db.backup_to(dst_db_path)
        migrated.append(f"data/{src_db_path.name}")
    elif src_db_path.is_file():
        src_conn = sqlite3.connect(str(src_db_path), timeout=10.0)
        dst_conn = sqlite3.connect(str(dst_db_path), timeout=10.0)
        try:
            src_conn.backup(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()
        migrated.append(f"data/{src_db_path.name}")

    # Also copy any legacy/alternate `documents.db` if present alongside base_dir
    for alt_rel in ("documents.db", "data/documents.db"):
        alt_src = source_dir / alt_rel
        if alt_src.is_file() and alt_src.resolve() != src_db_path.resolve():
            alt_dst = target_dir / alt_rel
            alt_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(alt_src, alt_dst)
            migrated.append(alt_rel)

    if dst_db_path.is_file():
        chk = sqlite3.connect(str(dst_db_path), timeout=10.0)
        try:
            rows = chk.execute("PRAGMA integrity_check;").fetchall()
            integrity_ok = [str(r[0]) for r in rows] == ["ok"]
        finally:
            chk.close()
        if not integrity_ok:
            return StorageMigrationResult(
                ok=False,
                source_dir=source_dir,
                target_dir=target_dir,
                target_mode=target_mode,
                migrated_items=migrated,
                integrity_ok=False,
                message="Kiểm tra toàn vẹn SQLite sau khi di chuyển thất bại.",
            )

    # 2. Copy config.json (preserving all API keys & settings)
    src_cfg = config.paths.config_path
    dst_cfg = target_dir / src_cfg.name
    if src_cfg.is_file():
        shutil.copy2(src_cfg, dst_cfg)
        migrated.append(src_cfg.name)
    else:
        config.save(path=dst_cfg)
        migrated.append(src_cfg.name)

    # 3. Copy auxiliary user folders (`playwright_profile/`, `backups/`, `cache/`, `logs/`)
    for folder_name in ("playwright_profile", "backups", "cache"):
        src_sub = source_dir / folder_name
        if src_sub.is_dir():
            dst_sub = target_dir / folder_name
            shutil.copytree(src_sub, dst_sub, dirs_exist_ok=True)
            migrated.append(f"{folder_name}/")

    if persist_preference:
        write_storage_preference_mode(target_mode)

    return StorageMigrationResult(
        ok=True,
        source_dir=source_dir,
        target_dir=target_dir,
        target_mode=target_mode,
        migrated_items=migrated,
        integrity_ok=integrity_ok,
        message=(
            f"Đã di chuyển an toàn {len(migrated)} mục dữ liệu người dùng sang:\n{target_dir}\n"
            "Khởi động lại ứng dụng để sử dụng vị trí dữ liệu mới."
        ),
    )
