"""Safe Non-Destructive GitHub Releases Updater & User-Data Storage Migrator (v1.3.2).

Guarantees:
1. Never overwrites or deletes `portable_data/` (including `config.json`, SQLite DBs,
   `backups/`, and `playwright_profile/`) when extracting or applying an update.
2. Enforces HTTPS + GitHub host allowlist across initial URLs and redirects, strips
   `Authorization` on cross-host redirect, and verifies SHA-256 fail-fast before download,
   immediately after download (transport-independent), and again before staging (anti-TOCTOU).
3. Rejects Zip Slip (`is_relative_to`), Zip Bombs (streamed byte + file count caps), and
   Windows path bypasses (trailing dots/spaces, ADS `:`, reserved names, 8.3 short names).
4. Launches PowerShell directly (zero `cmd.exe /c` injection) with ScriptBlock bootstrap
   (bypasses GPO ExecutionPolicy), startup handshake (`helper_started.flag`), PID+Name+StartTime
   anti-reuse guard, same-volume atomic rename-swap with rollback, and post-success self-cleanup.

Trust model note (P0.2-K):
SHA-256 digests published alongside the GitHub Release protect against transport/CDN corruption
and tampering, but do not protect against a compromised GitHub release account. Offline ECDSA
P-256 signature verification via `bcrypt.dll` is slated for v1.3.3.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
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
HttpGetTextFn = Callable[[str, int], str]
DownloadFn = Callable[[str, Path, Callable[[int, int], None] | None, int], Path]

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ASSET_NAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}\.zip$")

MAX_UPDATE_ARCHIVE_BYTES = 600 * 1024 * 1024       # 600 MiB download cap
MAX_EXTRACTED_UPDATE_BYTES = 1_600_000_000         # ~1.6 GB decompressed cap
MAX_UPDATE_FILES = 25_000
MAX_SHA256SUMS_BYTES = 64 * 1024                   # 64 KiB checksum file cap
DOWNLOAD_TOTAL_DEADLINE_S = 1800.0                 # 30 minutes overall download deadline

_ALLOWED_UPDATE_HOSTS: frozenset[str] = frozenset(
    {
        "api.github.com",
        "github.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)

# Windows reserved device names, illegal characters (including ADS ':'), and 8.3 short names
_WIN_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_WIN_BAD_CHARS: frozenset[str] = frozenset('<>:"|?*') | {chr(i) for i in range(32)}
_SHORT_NAME_RE = re.compile(r"^[^.~]{1,6}~\d+(\.[^.]{0,3})?$")

# Top-level folder/file names that belong strictly to user state and must NEVER be
# overwritten by an application binary update.
PROTECTED_TOP_LEVEL_NAMES: frozenset[str] = frozenset(
    {
        "portable_data",
        "playwright_profile",
        "config.json",
        "documents.db",
        "pdf_doc_manager.db",
        "storage_preference.json",
    }
)

PROTECTED_SUFFIXES: frozenset[str] = frozenset(
    {".db", ".db-wal", ".db-shm"}
)

_PS_BOOTSTRAP_COMMAND = (
    "& ([ScriptBlock]::Create([IO.File]::ReadAllText($env:PDM_UPDATE_PS1, [Text.Encoding]::UTF8)))"
)

# Pure ASCII PowerShell 5.1 helper scripts (PS 5.1 reads BOM-less files using ANSI codepage;
# all dynamic/Unicode paths are loaded from UTF-8/ASCII-escaped update_manifest.json).
_APPLY_UPDATE_PS1 = r"""# apply_update.ps1 - STATIC ASCII-only out-of-process updater for PDF Document Manager
$ErrorActionPreference = 'Stop'
$manifestPath = $env:PDM_UPDATE_MANIFEST
if ([string]::IsNullOrEmpty($manifestPath)) { $manifestPath = Join-Path $PSScriptRoot 'update_manifest.json' }
$plan = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$logDir = Join-Path $env:TEMP 'pdm_updates'
[void](New-Item -ItemType Directory -Force -Path $logDir)
$log = Join-Path $logDir 'apply_update.log'
function Write-Log([string]$m) {
  try { Add-Content -LiteralPath $log -Value ('{0:o} {1}' -f (Get-Date), $m) -Encoding UTF8 } catch {}
}

# 0) Handshake: Python only quits after observing this flag
Set-Content -LiteralPath (Join-Path ([string]$plan.staging_dir) 'helper_started.flag') -Value $PID -Encoding ASCII

# 1) Parent identity = PID + ProcessName + CreationTime (anti PID-reuse, CLM-safe cmdlets only)
function Get-ParentIfSame {
  $p = Get-Process -Id ([int]$plan.parent_pid) -ErrorAction SilentlyContinue
  if (-not $p) { return $null }
  try {
    if ($p.ProcessName -ine [string]$plan.expected_process_name) { return $null }
    $expectedFt = [int64]$plan.parent_start_filetime
    if ($expectedFt -gt 0) {
      if ([math]::Abs($p.StartTime.ToFileTimeUtc() - $expectedFt) -ge 10000000) { return $null }
    }
  } catch { return $null }
  return $p
}

$p = Get-ParentIfSame
if ($p) { Wait-Process -Id $p.Id -Timeout 20 -ErrorAction SilentlyContinue }
$p = Get-ParentIfSame
if ($p) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 800 }

function Start-Literal([string]$file, [string]$wd, [string]$arguments, [hashtable]$envs) {
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = $file
  $psi.WorkingDirectory = $wd
  $psi.Arguments = $arguments
  if ($envs) {
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    foreach ($k in $envs.Keys) { $psi.EnvironmentVariables[$k] = [string]$envs[$k] }
  } else {
    $psi.UseShellExecute = $true
  }
  [void][System.Diagnostics.Process]::Start($psi)
}

function Try-MoveItemWithRetry([string]$fromPath, [string]$toPath) {
  for ($i = 0; $i -lt 15; $i++) {
    try {
      Move-Item -LiteralPath $fromPath -Destination $toPath -Force
      return $true
    } catch {
      Start-Sleep -Milliseconds 400
    }
  }
  return $false
}

$payloadRoot = [string]$plan.payload_root
$appDir = [string]$plan.app_dir
$updateMode = [string]$plan.update_mode
if ([string]::IsNullOrEmpty($updateMode)) { $updateMode = 'full' }
$exeName = [System.IO.Path]::GetFileName([string]$plan.exe_path)
$srcInternal = Join-Path $payloadRoot '_internal'
$dstInternal = Join-Path $appDir '_internal'
$bakInternal = Join-Path $appDir '_internal.pdm-old'
$srcExe = Join-Path $payloadRoot $exeName
$dstExe = [string]$plan.exe_path
$bakExe = $dstExe + '.pdm-old'
$cliName = 'PDFDocumentManagerCLI.exe'
$srcCli = Join-Path $payloadRoot $cliName
$dstCli = Join-Path $appDir $cliName
$bakCli = $dstCli + '.pdm-old'
$srcBaseLib = Join-Path $srcInternal 'base_library.zip'
$dstBaseLib = Join-Path $dstInternal 'base_library.zip'
$bakBaseLib = $dstBaseLib + '.pdm-old'

$swappedInternal = $false
$swappedExe = $false
$swappedCli = $false
$swappedBaseLib = $false
$rc = 0

try {
  $robo = Join-Path $env:SystemRoot 'System32\robocopy.exe'
  if ($updateMode -eq 'patch') {
    # 2A-PATCH) Delta AppPatch update: preserve existing 1,100+ runtime DLLs in _internal and swap only app binaries/code
    if (Test-Path -LiteralPath $srcExe) {
      if (Test-Path -LiteralPath $bakExe) { Remove-Item -LiteralPath $bakExe -Force -ErrorAction SilentlyContinue }
      if (Test-Path -LiteralPath $dstExe) {
        if (-not (Try-MoveItemWithRetry $dstExe $bakExe)) { throw 'Cannot rename existing executable' }
      }
      if (-not (Try-MoveItemWithRetry $srcExe $dstExe)) { throw 'Cannot move staged executable' }
      $swappedExe = $true
    }
    if (Test-Path -LiteralPath $srcCli) {
      if (Test-Path -LiteralPath $bakCli) { Remove-Item -LiteralPath $bakCli -Force -ErrorAction SilentlyContinue }
      if (Test-Path -LiteralPath $dstCli) {
        if (-not (Try-MoveItemWithRetry $dstCli $bakCli)) { throw 'Cannot rename existing CLI executable' }
      }
      if (-not (Try-MoveItemWithRetry $srcCli $dstCli)) { throw 'Cannot move staged CLI executable' }
      $swappedCli = $true
    }
    if (Test-Path -LiteralPath $srcBaseLib) {
      if (-not (Test-Path -LiteralPath $dstInternal)) { New-Item -ItemType Directory -Force -Path $dstInternal | Out-Null }
      if (Test-Path -LiteralPath $bakBaseLib) { Remove-Item -LiteralPath $bakBaseLib -Force -ErrorAction SilentlyContinue }
      if (Test-Path -LiteralPath $dstBaseLib) {
        if (-not (Try-MoveItemWithRetry $dstBaseLib $bakBaseLib)) { throw 'Cannot rename existing base_library.zip' }
      }
      if (-not (Try-MoveItemWithRetry $srcBaseLib $dstBaseLib)) { throw 'Cannot move staged base_library.zip' }
      $swappedBaseLib = $true
    }
    if (Test-Path -LiteralPath $srcInternal) {
      $srcInt = $srcInternal; if ($srcInt.EndsWith('\')) { $srcInt += '.' }
      $dstInt = $dstInternal; if ($dstInt.EndsWith('\')) { $dstInt += '.' }
      $roboIntArgs = @($srcInt, $dstInt, '/E', '/IS', '/IT', '/R:10', '/W:1', '/NP', '/NFL', '/NDL', '/NJH', '/NJS', '/XF', 'base_library.zip')
      & $robo @roboIntArgs | Out-Null
      if ($LASTEXITCODE -ge 8) { throw ("robocopy _internal patch failed rc=" + $LASTEXITCODE) }
    }
  } else {
    # 2A-FULL) Same-volume atomic rename-swap for _internal and main executable (rollback-capable)
    if (Test-Path -LiteralPath $srcInternal) {
      if (Test-Path -LiteralPath $bakInternal) { Remove-Item -LiteralPath $bakInternal -Recurse -Force -ErrorAction SilentlyContinue }
      if (Test-Path -LiteralPath $dstInternal) {
        if (-not (Try-MoveItemWithRetry $dstInternal $bakInternal)) { throw 'Cannot rename existing _internal' }
      }
      if (-not (Try-MoveItemWithRetry $srcInternal $dstInternal)) { throw 'Cannot move staged _internal' }
      $swappedInternal = $true
    }
    if (Test-Path -LiteralPath $srcExe) {
      if (Test-Path -LiteralPath $bakExe) { Remove-Item -LiteralPath $bakExe -Force -ErrorAction SilentlyContinue }
      if (Test-Path -LiteralPath $dstExe) {
        if (-not (Try-MoveItemWithRetry $dstExe $bakExe)) { throw 'Cannot rename existing executable' }
      }
      if (-not (Try-MoveItemWithRetry $srcExe $dstExe)) { throw 'Cannot move staged executable' }
      $swappedExe = $true
    }
  }

  # 2B) Copy remaining top-level payload files (trailing '\' guard for robocopy quoting)
  $src = $payloadRoot; if ($src.EndsWith('\')) { $src += '.' }
  $dst = $appDir;      if ($dst.EndsWith('\')) { $dst += '.' }
  $roboArgs = @(
    $src, $dst, '/E', '/IS', '/IT', '/R:10', '/W:1', '/NP', '/NFL', '/NDL', '/NJH', '/NJS',
    '/XD', 'portable_data', 'playwright_profile', 'backups', '_update_staging', '_internal',
    '/XF', 'config.json', '*.db', '*.db-wal', '*.db-shm', 'portable.flag', 'storage_preference.json',
           'apply_update.bat', 'apply_update.ps1', 'cleanup_staging.ps1', 'update_manifest.json', 'helper_started.flag'
  )
  & $robo @roboArgs | Out-Null
  $rc = $LASTEXITCODE
  if ($rc -ge 8) { throw ("robocopy failed rc=" + $rc) }
} catch {
  $errMsg = $_.Exception.Message
  Write-Log ('Swap error: ' + $errMsg + '; rolling back')
  if ($swappedBaseLib) {
    if (Test-Path -LiteralPath $dstBaseLib) { Remove-Item -LiteralPath $dstBaseLib -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $bakBaseLib) { Move-Item -LiteralPath $bakBaseLib -Destination $dstBaseLib -Force -ErrorAction SilentlyContinue }
  }
  if ($swappedCli) {
    if (Test-Path -LiteralPath $dstCli) { Remove-Item -LiteralPath $dstCli -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $bakCli) { Move-Item -LiteralPath $bakCli -Destination $dstCli -Force -ErrorAction SilentlyContinue }
  }
  if ($swappedExe) {
    if (Test-Path -LiteralPath $dstExe) { Remove-Item -LiteralPath $dstExe -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $bakExe) { Move-Item -LiteralPath $bakExe -Destination $dstExe -Force -ErrorAction SilentlyContinue }
  }
  if ($swappedInternal) {
    if (Test-Path -LiteralPath $dstInternal) { Remove-Item -LiteralPath $dstInternal -Recurse -Force -ErrorAction SilentlyContinue }
    if (Test-Path -LiteralPath $bakInternal) { Move-Item -LiteralPath $bakInternal -Destination $dstInternal -Force -ErrorAction SilentlyContinue }
  }
  if (Test-Path -LiteralPath $dstExe) {
    Start-Literal $dstExe $appDir '--update-failed' $null
  }
  exit 2
}

# Remove .pdm-old backups opportunistically (startup sweep handles any AV-locked remnants)
if (Test-Path -LiteralPath $bakExe) { Remove-Item -LiteralPath $bakExe -Force -ErrorAction SilentlyContinue }
if (Test-Path -LiteralPath $bakCli) { Remove-Item -LiteralPath $bakCli -Force -ErrorAction SilentlyContinue }
if (Test-Path -LiteralPath $bakBaseLib) { Remove-Item -LiteralPath $bakBaseLib -Force -ErrorAction SilentlyContinue }
if (Test-Path -LiteralPath $bakInternal) { Remove-Item -LiteralPath $bakInternal -Recurse -Force -ErrorAction SilentlyContinue }

# 3) Relaunch FIRST so no cleanup env vars leak into the new app process
if (Test-Path -LiteralPath $dstExe) {
  Start-Literal $dstExe $appDir '' $null
}

# 4) Hand off staging + ZIP cleanup to a detached script running in %TEMP%
$cleanupSrc = Join-Path ([string]$plan.staging_dir) 'cleanup_staging.ps1'
if (Test-Path -LiteralPath $cleanupSrc) {
  $cleanupDst = Join-Path $logDir ('pdm_cleanup_{0}.ps1' -f $PID)
  Copy-Item -LiteralPath $cleanupSrc -Destination $cleanupDst -Force
  $psExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
  $cleanupEnvs = @{
    PDM_CLEANUP_STAGING  = [string]$plan.staging_dir
    PDM_CLEANUP_WAIT_PID = [string]$PID
    PDM_CLEANUP_ZIP      = [string]$plan.downloaded_zip_path
  }
  Start-Literal $psExe $env:TEMP ('-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $cleanupDst + '"') $cleanupEnvs
}
Write-Log 'Update applied successfully'
exit 0
"""

_CLEANUP_STAGING_PS1 = r"""# cleanup_staging.ps1 - STATIC ASCII-only post-swap cleaner copied to %TEMP%\pdm_updates
$ErrorActionPreference = 'SilentlyContinue'
$target  = $env:PDM_CLEANUP_STAGING
$waitPid = 0
[void][int]::TryParse([string]$env:PDM_CLEANUP_WAIT_PID, [ref]$waitPid)
if ($waitPid -gt 0) { Wait-Process -Id $waitPid -Timeout 60 }
if ($env:PDM_CLEANUP_ZIP -and (Test-Path -LiteralPath $env:PDM_CLEANUP_ZIP)) {
  Remove-Item -LiteralPath $env:PDM_CLEANUP_ZIP -Force
}
if ($target) {
  for ($i = 0; $i -lt 30; $i++) {
    if (-not (Test-Path -LiteralPath $target)) { break }
    Remove-Item -LiteralPath $target -Recurse -Force
    Start-Sleep -Milliseconds 500
  }
}
if ($PSCommandPath -and (Test-Path -LiteralPath $PSCommandPath)) {
  Remove-Item -LiteralPath $PSCommandPath -Force
}
"""

_LEGACY_APPLY_UPDATE_BAT = (
    "@echo off\r\n"
    "\"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe\" "
    "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden "
    "-File \"%~dp0apply_update.ps1\"\r\n"
    "exit /b %ERRORLEVEL%\r\n"
)


class UpdateIntegrityError(RuntimeError):
    """Raised when update URL, SHA-256 integrity, archive safety, or size checks fail."""


class UpdateLaunchError(RuntimeError):
    """Raised when the out-of-process updater helper fails to start or complete handshake."""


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


def is_safe_zip_member(rel_name: str) -> bool:
    """Reject Zip Slip, trailing dots/spaces, ADS `:`, Windows reserved names, and 8.3 short names."""
    if not rel_name or rel_name.startswith("/"):
        return False
    parts = PurePosixPath(rel_name).parts
    if not parts:
        return False
    for part in parts:
        if part in ("", ".", ".."):
            return False
        if part != part.rstrip(" ."):
            return False
        if any(ch in _WIN_BAD_CHARS for ch in part):
            return False
        stem = part.split(".", 1)[0].lower()
        if stem in _WIN_RESERVED_NAMES:
            return False
        if _SHORT_NAME_RE.match(part):
            return False
    return True


def is_protected_user_data_path(rel_posix_path: str) -> bool:
    """Return True if a relative archive path touches protected user data (`portable_data/`, DBs, config, profile)."""
    norm = rel_posix_path.replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = [p.rstrip(" .") for p in norm.split("/") if p]
    if not parts:
        return True
    lowered = [p.lower() for p in parts]
    if lowered[0] in PROTECTED_TOP_LEVEL_NAMES:
        return True
    if "portable_data" in lowered or "playwright_profile" in lowered:
        return True
    fname = lowered[-1]
    if fname in ("config.json", "documents.db", "pdf_doc_manager.db", "storage_preference.json"):
        return True
    for suf in PROTECTED_SUFFIXES:
        if fname.endswith(suf):
            return True
    return False


def assert_allowed_update_url(
    url: str,
    allowed_hosts: frozenset[str] = _ALLOWED_UPDATE_HOSTS,
) -> None:
    """Validate that an update URL uses HTTPS on an allowed GitHub host with no userinfo/custom port."""
    p = urllib.parse.urlsplit((url or "").strip())
    host = (p.hostname or "").lower().rstrip(".")
    if (
        p.scheme.lower() != "https"
        or host not in allowed_hosts
        or p.username
        or p.password
        or p.port not in (None, 443)
    ):
        raise UpdateIntegrityError(
            f"URL cập nhật không được phép: {p.scheme}://{host}"
        )


class _SafeGitHubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect handler enforcing HTTPS GitHub allowlist and stripping Authorization on host change."""

    max_redirections = 5

    def __init__(self, allowed_hosts: frozenset[str] = _ALLOWED_UPDATE_HOSTS) -> None:
        super().__init__()
        self._allowed = allowed_hosts

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        assert_allowed_update_url(newurl, self._allowed)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
            new_host = (urllib.parse.urlsplit(newurl).hostname or "").lower()
            if old_host != new_host:
                new_req.remove_header("Authorization")
        return new_req


def _build_safe_opener(
    allowed_hosts: frozenset[str] = _ALLOWED_UPDATE_HOSTS,
) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        _SafeGitHubRedirectHandler(allowed_hosts),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )


RUNTIME_ABI_FILENAME = "runtime_abi.json"
_RUNTIME_ABI_LINE_RE = re.compile(
    r"(?:^|\b)runtime_abi_hash\s*[:=]\s*`?([0-9a-fA-F]{64})`?",
    re.IGNORECASE | re.MULTILINE,
)


def is_app_patch_layer_path(rel_posix_path: str) -> bool:
    """Return True if a Portable file belongs to the small volatile app-patch layer (~7 MB).

    All other files in `_internal/` and `resources/tesseract/` form the stable ~393 MB runtime layer.
    """
    norm = rel_posix_path.replace("\\", "/").strip("/")
    low = norm.lower()
    if not low or is_protected_user_data_path(norm):
        return False
    if low in {
        "pdfdocumentmanager.exe",
        "pdfdocumentmanagercli.exe",
        RUNTIME_ABI_FILENAME,
        "license",
        "_internal/base_library.zip",
    }:
        return True
    if "/" not in low and low.endswith(".txt"):
        return True
    if low.startswith(
        (
            "_internal/pdf_doc_manager/",
            "_internal/resources/",
            "_internal/assets/",
            "resources/dictionaries/",
            "assets/",
        )
    ):
        return True
    return False


def compute_runtime_abi_hash(portable_dir: Path) -> tuple[str, int]:
    """Compute deterministic SHA-256 fingerprint of the stable runtime layer (`_internal` DLLs + Tesseract)."""
    root = Path(portable_dir).expanduser().resolve()
    entries: list[str] = []
    if not root.is_dir():
        return "", 0
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        low = rel.lower()
        if is_protected_user_data_path(rel) or is_app_patch_layer_path(rel):
            continue
        if low in {
            PORTABLE_FLAG_FILENAME.lower(),
            "release_manifest.json",
            "apply_update.ps1",
            "apply_update.bat",
            "cleanup_staging.ps1",
            "update_manifest.json",
            "helper_started.flag",
        } or low.startswith("_update_staging/"):
            continue
        if not (low.startswith("_internal/") or low.startswith("resources/tesseract/")):
            continue
        fh_hash = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                fh_hash.update(chunk)
        entries.append(f"{rel}:{p.stat().st_size}:{fh_hash.hexdigest().lower()}\n")
    if not entries:
        return "", 0
    h = hashlib.sha256()
    for line in entries:
        h.update(line.encode("utf-8"))
    return h.hexdigest().lower(), len(entries)


def read_local_runtime_abi_hash(app_dir: Path | None) -> str | None:
    """Read local `runtime_abi.json` from `app_dir` if present and valid."""
    if app_dir is None:
        return None
    root = Path(app_dir).expanduser().resolve()
    abi_file = root / RUNTIME_ABI_FILENAME
    if not abi_file.is_file() or not (root / "_internal").is_dir():
        return None
    try:
        data = json.loads(abi_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    cand = str(data.get("runtime_abi_hash") or "").strip().lower() if isinstance(data, dict) else ""
    return cand if _HEX64_RE.match(cand) else None


def extract_runtime_abi_hash_from_text(text: str | None) -> str | None:
    """Extract a 64-hex `runtime_abi_hash` marker from SHA256SUMS comments or release body."""
    if not text:
        return None
    m = _RUNTIME_ABI_LINE_RE.search(text)
    if not m:
        return None
    cand = m.group(1).strip().lower()
    return cand if _HEX64_RE.match(cand) else None


def _hashes_for_name(text: str, name: str) -> set[str]:
    """Extract all 64-hex SHA-256 digests associated with ``name`` from GNU sha256sum or Markdown tables."""
    found: set[str] = set()
    for line in (text or "").splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(\S.*?)\s*$", line)
        if m and m.group(2).strip() == name:
            found.add(m.group(1).lower())
            continue
        if "|" in line and f"`{name}`" in line:
            for hex_match in re.findall(r"`([0-9a-fA-F]{64})`", line):
                found.add(hex_match.lower())
    return found


def verify_file_sha256(path: Path, expected_sha256: str) -> str:
    """Compute SHA-256 of ``path`` and verify constant-time match against ``expected_sha256``."""
    expected = (expected_sha256 or "").strip().lower()
    if not _HEX64_RE.match(expected):
        raise UpdateIntegrityError("Mã SHA-256 kỳ vọng không đúng định dạng 64 ký tự hex.")
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    actual = h.hexdigest().lower()
    if not hmac.compare_digest(actual, expected):
        raise UpdateIntegrityError(
            f"SHA-256 không khớp ({actual[:12]} != {expected[:12]})."
        )
    return actual


@dataclass(slots=True)
class ReleaseInfo:
    """Parsed metadata of a GitHub Release (supports both Full Portable and Delta AppPatch assets)."""

    tag_name: str
    version: str
    title: str
    body: str
    html_url: str
    published_at: str = ""
    portable_zip_name: str | None = None
    portable_zip_url: str | None = None
    portable_zip_size: int = 0
    portable_zip_digest: str | None = None
    portable_zip_sha256: str | None = None
    patch_zip_name: str | None = None
    patch_zip_url: str | None = None
    patch_zip_size: int = 0
    patch_zip_digest: str | None = None
    patch_zip_sha256: str | None = None
    runtime_abi_hash: str | None = None
    sha256_asset_url: str | None = None


def can_use_app_patch(release: ReleaseInfo, app_dir: Path | None) -> bool:
    """Return True iff `release` offers an AppPatch ZIP whose `runtime_abi_hash` matches `app_dir`."""
    if not release.patch_zip_url or not release.patch_zip_name or not release.runtime_abi_hash:
        return False
    local_abi = read_local_runtime_abi_hash(app_dir)
    if not local_abi:
        return False
    return hmac.compare_digest(local_abi.lower(), release.runtime_abi_hash.strip().lower())


def resolve_expected_sha256(
    release: ReleaseInfo,
    *,
    digest_field: str | None = None,
    fetch_text: HttpGetTextFn | None = None,
    use_patch: bool = False,
) -> str:
    """Resolve and cross-check SHA-256 across digest, SHA256SUMS asset, and release body (fail-fast).

    Raises ``UpdateIntegrityError`` if the asset name is unsafe, no valid hash is found,
    or multiple sources report conflicting hashes.
    """
    if use_patch:
        name = (release.patch_zip_name or "").strip()
        default_digest = release.patch_zip_digest
        default_sha = release.patch_zip_sha256
    else:
        name = (release.portable_zip_name or "").strip()
        default_digest = release.portable_zip_digest
        default_sha = release.portable_zip_sha256

    if not _SAFE_ASSET_NAME_RE.match(name):
        raise UpdateIntegrityError(f"Tên gói cập nhật không hợp lệ: {name!r}")

    found: dict[str, set[str]] = {}
    eff_digest = digest_field if digest_field is not None else default_digest
    if eff_digest:
        raw_d = eff_digest.strip().lower()
        if raw_d.startswith("sha256:"):
            raw_d = raw_d[7:].strip()
        if _HEX64_RE.match(raw_d):
            found.setdefault("digest", set()).add(raw_d)
        else:
            raise UpdateIntegrityError(f"Trường digest SHA-256 không hợp lệ: {eff_digest!r}")

    if default_sha:
        raw_s = default_sha.strip().lower()
        if _HEX64_RE.match(raw_s):
            found.setdefault("release_sha256", set()).add(raw_s)
        else:
            raise UpdateIntegrityError("Trường sha256 của gói cập nhật không hợp lệ.")

    if release.sha256_asset_url:
        fetcher = fetch_text or _default_http_get_text
        sums_text = fetcher(release.sha256_asset_url, 20)
        sums_hashes = _hashes_for_name(sums_text, name)
        if sums_hashes:
            found["sums"] = sums_hashes
        else:
            raise UpdateIntegrityError(
                f"Tệp SHA256SUMS không chứa mã băm hợp lệ cho '{name}'."
            )

    if not found:
        body_hashes = _hashes_for_name(release.body or "", name)
        if body_hashes:
            found["body"] = body_hashes

    all_hashes: set[str] = set().union(*found.values()) if found else set()
    if len(all_hashes) != 1:
        raise UpdateIntegrityError(
            f"Mã SHA-256 thiếu hoặc mâu thuẫn giữa các nguồn: {sorted(found)}"
        )
    resolved = next(iter(all_hashes))
    if not _HEX64_RE.match(resolved):
        raise UpdateIntegrityError("Mã SHA-256 không đúng định dạng 64 ký tự hex.")
    return resolved


@dataclass(slots=True)
class UpdateCheckResult:
    """Result returned by `GitHubUpdater.check_for_updates()`."""

    has_update: bool
    current_version: str
    latest_version: str
    release: ReleaseInfo | None = None
    error_message: str | None = None
    selected_update_mode: str = "full"  # "patch" (~7 MB delta) or "full" (~174 MB Portable)


@dataclass(slots=True)
class UpdateApplyResult:
    """Result returned after extracting or staging an update archive."""

    ok: bool
    extracted_files: list[str] = field(default_factory=list)
    skipped_protected_files: list[str] = field(default_factory=list)
    staging_dir: Path | None = None
    payload_root: Path | None = None
    restart_script_path: Path | None = None
    ps_script_path: Path | None = None
    manifest_path: Path | None = None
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
    assert_allowed_update_url(url)
    req = urllib.request.Request(url, headers=headers, method="GET")
    opener = _build_safe_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            return int(resp.status), (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw.strip().startswith("{") else {"message": raw}
        except json.JSONDecodeError:
            payload = {"message": raw}
        return int(err.code), payload


def _default_http_get_text(
    url: str,
    timeout: int = 20,
    *,
    allowed_hosts: frozenset[str] = _ALLOWED_UPDATE_HOSTS,
) -> str:
    assert_allowed_update_url(url, allowed_hosts)
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "text/plain, application/octet-stream",
            "User-Agent": f"PDF-Document-Manager-Updater/{APP_VERSION}",
        },
        method="GET",
    )
    opener = _build_safe_opener(allowed_hosts)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read(MAX_SHA256SUMS_BYTES + 1)
        if len(raw) > MAX_SHA256SUMS_BYTES:
            raise UpdateIntegrityError("Tệp SHA256SUMS vượt quá kích thước cho phép (64 KB).")
        return raw.decode("utf-8", errors="replace")


def _default_download_file(
    url: str,
    dest_path: Path,
    progress_cb: Callable[[int, int], None] | None,
    timeout: int,
    *,
    expected_size: int = 0,
    allowed_hosts: frozenset[str] = _ALLOWED_UPDATE_HOSTS,
) -> Path:
    assert_allowed_update_url(url, allowed_hosts)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"PDF-Document-Manager-Updater/{APP_VERSION}",
        },
        method="GET",
    )
    opener = _build_safe_opener(allowed_hosts)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(dest_path.parent),
        prefix=dest_path.name + ".",
        suffix=".part",
    )
    socket_timeout = min(max(5, int(timeout)), 60)
    try:
        with os.fdopen(fd, "wb") as fh, opener.open(req, timeout=socket_timeout) as resp:
            declared = int(resp.headers.get("Content-Length") or 0)
            if declared > MAX_UPDATE_ARCHIVE_BYTES:
                raise UpdateIntegrityError("Gói cập nhật vượt quá giới hạn dung lượng (600 MB).")
            if expected_size and declared and declared != expected_size:
                raise UpdateIntegrityError(
                    f"Kích thước gói cập nhật không khớp ({declared} != {expected_size})."
                )
            total = declared or expected_size
            downloaded = 0
            deadline = time.monotonic() + DOWNLOAD_TOTAL_DEADLINE_S
            while True:
                if time.monotonic() > deadline:
                    raise UpdateIntegrityError("Quá thời gian tải gói cập nhật.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                downloaded += len(chunk)
                if downloaded > MAX_UPDATE_ARCHIVE_BYTES:
                    raise UpdateIntegrityError("Gói cập nhật vượt quá giới hạn dung lượng (600 MB).")
                fh.write(chunk)
                if progress_cb is not None:
                    progress_cb(downloaded, total)
            fh.flush()
        os.replace(tmp_name, dest_path)
        return dest_path
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)


def _strip_single_archive_root(names: list[str]) -> str | None:
    """Detect if all ZIP entries share a single top-level wrapper folder."""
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
    """Resolve the actual application payload directory inside `_update_staging/`."""
    current = Path(staging_dir).expanduser().resolve()
    ignored_root_files = {
        "__macosx",
        ".ds_store",
        "apply_update.bat",
        "apply_update.ps1",
        "cleanup_staging.ps1",
        "update_manifest.json",
        "helper_started.flag",
    }
    for _ in range(3):
        if (current / exe_name).is_file() or (current / "_internal").is_dir():
            return current
        entries = [
            p for p in current.iterdir() if p.name.lower() not in ignored_root_files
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
            if low in (
                "config.json",
                "documents.db",
                "pdf_doc_manager.db",
                "storage_preference.json",
            ) or any(low.endswith(suf) for suf in PROTECTED_SUFFIXES):
                item.unlink(missing_ok=True)
                removed.append(item.name)
    return removed


def _current_process_creation_filetime() -> int:
    """Return current process creation time as UTC Windows FILETIME (100-ns ticks), or 0 on non-Windows."""
    if os.name != "nt":
        return 0
    k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k32.GetProcessTimes.restype = wintypes.BOOL
    creation, exit_t, kernel_t, user_t = (wintypes.FILETIME() for _ in range(4))
    if not k32.GetProcessTimes(
        k32.GetCurrentProcess(),
        ctypes.byref(creation),
        ctypes.byref(exit_t),
        ctypes.byref(kernel_t),
        ctypes.byref(user_t),
    ):
        return 0
    return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)


def _is_pid_alive(pid: int) -> bool:
    """Check whether a Windows PID is currently alive using OpenProcess(SYNCHRONIZE)."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k32 = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    SYNCHRONIZE = 0x00100000
    WAIT_TIMEOUT = 0x00000102
    handle = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return False
    try:
        return int(k32.WaitForSingleObject(handle, 0)) == WAIT_TIMEOUT
    finally:
        k32.CloseHandle(handle)


def cleanup_stale_update_artifacts(app_dir: Path, *, min_age_s: int = 600) -> None:
    """Clean orphaned `_update_staging/`, `*.pdm-old`, and old `%TEMP%\\pdm_updates` files safely.

    Never deletes an active `_update_staging/` whose `helper_started.flag` PID is still alive.
    Intended to run off the cold-start path (e.g. QTimer.singleShot(30_000, ...)).
    """
    resolved_app = Path(app_dir).expanduser().resolve()
    staging = resolved_app / "_update_staging"
    if staging.is_dir():
        flag = staging / "helper_started.flag"
        helper_alive = False
        if flag.is_file():
            with contextlib.suppress(OSError, ValueError):
                helper_pid = int(flag.read_text(encoding="ascii", errors="ignore").strip())
                helper_alive = _is_pid_alive(helper_pid)
        if not helper_alive:
            try:
                age_s = time.time() - staging.stat().st_mtime
            except OSError:
                age_s = float(min_age_s + 1)
            if age_s > min_age_s or not (staging / "update_manifest.json").exists():
                shutil.rmtree(staging, ignore_errors=True)

    for leftover in resolved_app.glob("*.pdm-old"):
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                leftover.unlink(missing_ok=True)

    temp_updates = Path(tempfile.gettempdir()) / "pdm_updates"
    if temp_updates.is_dir():
        cutoff = time.time() - (24 * 3600)
        for item in list(temp_updates.iterdir()):
            if not item.is_file():
                continue
            low = item.name.lower()
            if low.endswith((".zip", ".part")) or (
                low.startswith("pdm_cleanup_") and low.endswith(".ps1")
            ):
                with contextlib.suppress(OSError):
                    if item.stat().st_mtime < cutoff:
                        item.unlink(missing_ok=True)


def launch_update_script(
    script_path: Path,
    *,
    app_dir: Path | None = None,
    handshake_timeout_s: float = 8.0,
) -> subprocess.Popen[Any] | None:
    """Spawn PowerShell directly (no `cmd.exe /c`) with ScriptBlock bootstrap and startup handshake."""
    resolved = Path(script_path).expanduser().resolve()
    staging = resolved.parent if resolved.is_file() or resolved.suffix else resolved
    ps1 = staging / "apply_update.ps1"
    manifest = staging / "update_manifest.json"
    flag = staging / "helper_started.flag"

    if not ps1.is_file() or not manifest.is_file():
        raise FileNotFoundError(
            f"Không tìm thấy bộ script cập nhật hợp lệ trong: {staging}"
        )
    if os.name != "nt":
        return None

    flag.unlink(missing_ok=True)
    ps_exe = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    env = os.environ.copy()
    env["PDM_UPDATE_PS1"] = str(ps1)
    env["PDM_UPDATE_MANIFEST"] = str(manifest)

    args = [
        str(ps_exe),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        _PS_BOOTSTRAP_COMMAND,
    ]
    # Note: Do NOT combine DETACHED_PROCESS with CREATE_NO_WINDOW (DETACHED_PROCESS ignores CREATE_NO_WINDOW)
    base_flags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    kwargs: dict[str, Any] = {
        "cwd": tempfile.gettempdir(),
        "env": env,
        "close_fds": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    try:
        proc = subprocess.Popen(args, creationflags=base_flags | breakaway, **kwargs)
    except OSError:
        proc = subprocess.Popen(args, creationflags=base_flags, **kwargs)

    deadline = time.monotonic() + max(0.5, float(handshake_timeout_s))
    while time.monotonic() < deadline:
        if flag.exists():
            return proc
        rc = proc.poll()
        if rc is not None:
            raise UpdateLaunchError(
                f"Trình cập nhật thoát sớm trước khi xác nhận khởi động (mã {rc})."
            )
        time.sleep(0.05)

    raise UpdateLaunchError(
        "Trình cập nhật không phản hồi trong thời gian chờ (có thể bị chặn bởi chính sách PowerShell/AppLocker)."
    )


def extract_update_archive(
    zip_path: Path,
    target_dir: Path,
    *,
    preserve_existing_portable_flag: bool = True,
) -> UpdateApplyResult:
    """Extract updated app binaries from a Portable ZIP into `target_dir`, STRICTLY skipping `portable_data/`.

    Defends against Zip Slip (`is_relative_to`), Zip Bombs (streamed byte + entry count caps),
    Unix symlinks, duplicate case-insensitive entries, and Windows special filename bypasses
    (trailing dots/spaces, ADS `:`, reserved device names, 8.3 short names).
    """
    src_zip = Path(zip_path).expanduser().resolve()
    dest_root = Path(target_dir).expanduser().resolve()
    if not src_zip.is_file():
        return UpdateApplyResult(ok=False, message=f"Không tìm thấy gói cập nhật ZIP: {src_zip}")

    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    skipped: list[str] = []
    seen_lower: set[str] = set()
    total_extracted_bytes = 0

    with zipfile.ZipFile(src_zip, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_UPDATE_FILES:
            raise UpdateIntegrityError(
                f"Gói cập nhật chứa quá nhiều tệp ({len(infos)} > {MAX_UPDATE_FILES})."
            )
        declared_total = sum(max(0, int(i.file_size)) for i in infos)
        if declared_total > MAX_EXTRACTED_UPDATE_BYTES:
            raise UpdateIntegrityError(
                "Gói cập nhật vượt quá dung lượng giải nén tối đa cho phép."
            )

        wrapper_root = _strip_single_archive_root([i.filename for i in infos])

        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if not raw_name or raw_name.endswith("/"):
                continue

            # Reject Unix symlinks (mode 0o120000) in ZIP archives
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                skipped.append(raw_name)
                continue

            rel_name = raw_name.lstrip("/")
            if wrapper_root and rel_name.startswith(wrapper_root + "/"):
                rel_name = rel_name[len(wrapper_root) + 1 :]
            rel_name = rel_name.strip("/")
            if not rel_name:
                continue

            # Reject unsafe Windows filenames (trailing dots/spaces, ADS, CON/NUL, 8.3, '..')
            if not is_safe_zip_member(rel_name):
                skipped.append(rel_name)
                continue

            low_key = rel_name.lower()
            if low_key in seen_lower:
                skipped.append(rel_name)
                continue
            seen_lower.add(low_key)

            # Strict non-destructive protection of user data
            if is_protected_user_data_path(rel_name):
                skipped.append(rel_name)
                continue

            if (
                preserve_existing_portable_flag
                and low_key == PORTABLE_FLAG_FILENAME.lower()
                and (dest_root / PORTABLE_FLAG_FILENAME).exists()
            ):
                skipped.append(rel_name)
                continue

            dest_file = (dest_root / rel_name).resolve()
            if not dest_file.is_relative_to(dest_root):
                skipped.append(rel_name)
                continue

            dest_file.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src_fh, dest_file.open("wb") as out_fh:
                while True:
                    chunk = src_fh.read(1 << 20)
                    if not chunk:
                        break
                    total_extracted_bytes += len(chunk)
                    if total_extracted_bytes > MAX_EXTRACTED_UPDATE_BYTES:
                        raise UpdateIntegrityError(
                            "Zip bomb: dung lượng giải nén thực tế vượt quá giới hạn an toàn."
                        )
                    out_fh.write(chunk)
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
        http_get_text: HttpGetTextFn | None = None,
        download_fn: DownloadFn | None = None,
    ) -> None:
        self.latest_release_url = latest_release_url
        self._http_get_json = http_get_json or _default_http_get_json
        self._http_get_text = http_get_text or _default_http_get_text
        self._download_fn = download_fn or _default_download_file
        self._custom_download_injected = download_fn is not None

    def check_for_updates(
        self,
        *,
        current_version: str = APP_VERSION,
        app_dir: Path | None = None,
        timeout: int = 15,
    ) -> UpdateCheckResult:
        """Query GitHub latest release API, compare version, and detect if fast AppPatch delta applies."""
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
        portable_digest: str | None = None
        patch_name: str | None = None
        patch_url: str | None = None
        patch_size = 0
        patch_digest: str | None = None
        sha_url: str | None = None

        for asset in assets:
            if not isinstance(asset, dict):
                continue
            aname = str(asset.get("name") or "")
            dl_url = str(asset.get("browser_download_url") or "")
            digest_raw = str(asset.get("digest") or "").strip() or None
            low = aname.lower()
            if low.endswith(".zip") and ("apppatch" in low or "_patch" in low):
                patch_name = aname
                patch_url = dl_url
                patch_size = int(asset.get("size") or 0)
                patch_digest = digest_raw
            elif low.endswith(".zip") and "portable" in low:
                portable_name = aname
                portable_url = dl_url
                portable_size = int(asset.get("size") or 0)
                portable_digest = digest_raw
            elif low.endswith(".zip") and "source" not in low and portable_url is None:
                portable_name = aname
                portable_url = dl_url
                portable_size = int(asset.get("size") or 0)
                portable_digest = digest_raw
            elif "sha256" in low and low.endswith(".txt"):
                sha_url = dl_url

        def _parse_digest(d_raw: str | None) -> str | None:
            if d_raw and d_raw.lower().startswith("sha256:"):
                cand = d_raw[7:].strip().lower()
                if _HEX64_RE.match(cand):
                    return cand
            return None

        parsed_sha256 = _parse_digest(portable_digest)
        parsed_patch_sha256 = _parse_digest(patch_digest)
        body_text = str(data.get("body") or "")
        remote_abi = extract_runtime_abi_hash_from_text(body_text)

        # If release has an AppPatch asset and local install has runtime_abi.json, also check SHA256SUMS header
        if not remote_abi and patch_url and sha_url and read_local_runtime_abi_hash(app_dir):
            with contextlib.suppress(Exception):
                sums_txt = self._http_get_text(sha_url, min(timeout, 15))
                remote_abi = extract_runtime_abi_hash_from_text(sums_txt)

        release = ReleaseInfo(
            tag_name=tag_name or f"v{latest_ver}",
            version=latest_ver,
            title=str(data.get("name") or tag_name or f"v{latest_ver}"),
            body=body_text,
            html_url=str(data.get("html_url") or ""),
            published_at=str(data.get("published_at") or ""),
            portable_zip_name=portable_name,
            portable_zip_url=portable_url,
            portable_zip_size=portable_size,
            portable_zip_digest=portable_digest,
            portable_zip_sha256=parsed_sha256,
            patch_zip_name=patch_name,
            patch_zip_url=patch_url,
            patch_zip_size=patch_size,
            patch_zip_digest=patch_digest,
            patch_zip_sha256=parsed_patch_sha256,
            runtime_abi_hash=remote_abi,
            sha256_asset_url=sha_url,
        )
        selected_mode = "patch" if can_use_app_patch(release, app_dir) else "full"
        return UpdateCheckResult(
            has_update=is_newer_version(tag_name or latest_ver, current_version),
            current_version=current_version,
            latest_version=latest_ver,
            release=release,
            selected_update_mode=selected_mode,
        )

    def resolve_release_sha256(
        self,
        release: ReleaseInfo,
        *,
        use_patch: bool = False,
    ) -> str:
        """Resolve and cross-validate expected SHA-256 for ``release`` (Full Portable or Delta AppPatch)."""
        return resolve_expected_sha256(
            release,
            digest_field=(release.patch_zip_digest if use_patch else release.portable_zip_digest),
            fetch_text=self._http_get_text,
            use_patch=use_patch,
        )

    def download_release_zip(
        self,
        release: ReleaseInfo,
        dest_dir: Path,
        *,
        expected_sha256: str | None = None,
        require_sha256: bool = True,
        use_patch: bool = False,
        progress_cb: Callable[[int, int], None] | None = None,
        timeout: int = 300,
    ) -> Path:
        """Download the selected `.zip` asset (Delta AppPatch or Full Portable) and verify SHA-256."""
        if use_patch:
            dl_url = release.patch_zip_url
            filename = (
                release.patch_zip_name
                or f"PDF_Document_Manager_{release.tag_name}_AppPatch.zip"
            ).strip()
        else:
            dl_url = release.portable_zip_url
            filename = (
                release.portable_zip_name
                or f"PDF_Document_Manager_{release.tag_name}_Portable.zip"
            ).strip()

        if not dl_url:
            raise ValueError(
                "Phiên bản phát hành chưa đính kèm tệp cập nhật (.zip) phù hợp."
            )
        if not _SAFE_ASSET_NAME_RE.match(filename):
            raise UpdateIntegrityError(f"Tên tệp phát hành không hợp lệ: {filename!r}")

        if not self._custom_download_injected:
            assert_allowed_update_url(dl_url)

        resolved_hash: str | None = expected_sha256
        if require_sha256 and not resolved_hash:
            resolved_hash = self.resolve_release_sha256(release, use_patch=use_patch)

        target = Path(dest_dir).expanduser().resolve() / filename
        downloaded_path = self._download_fn(dl_url, target, progress_cb, timeout)
        if resolved_hash:
            try:
                verify_file_sha256(downloaded_path, resolved_hash)
            except UpdateIntegrityError:
                downloaded_path.unlink(missing_ok=True)
                raise
        return downloaded_path

    def stage_update_and_build_restart_script(
        self,
        zip_path: Path,
        app_dir: Path,
        *,
        exe_name: str = "PDFDocumentManager.exe",
        current_pid: int | None = None,
        expected_sha256: str | None = None,
        downloaded_zip_path: Path | None = None,
        update_mode: str = "auto",
        launch_helper: bool = False,
    ) -> UpdateApplyResult:
        """Verify SHA-256 (anti-TOCTOU), extract into `_update_staging/`, strip `portable_data/`,
        and write static PowerShell updater + UTF-8/ASCII JSON manifest (`update_manifest.json`).
        """
        src_zip = Path(zip_path).expanduser().resolve()
        if expected_sha256:
            verify_file_sha256(src_zip, expected_sha256)

        resolved_app = Path(app_dir).expanduser().resolve()
        staging_dir = resolved_app / "_update_staging"
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

        extract_res = extract_update_archive(
            src_zip,
            staging_dir,
            preserve_existing_portable_flag=False,
        )
        if not extract_res.ok:
            return extract_res

        payload_root = resolve_staged_payload_root(staging_dir, exe_name=exe_name)

        removed_protected = strip_protected_user_data_from_staging(payload_root, staging_dir)
        for item in removed_protected:
            if item not in extract_res.skipped_protected_files:
                extract_res.skipped_protected_files.append(item)

        for root_cand in (payload_root, staging_dir):
            staged_flag = root_cand / PORTABLE_FLAG_FILENAME
            if staged_flag.exists() and (resolved_app / PORTABLE_FLAG_FILENAME).exists():
                staged_flag.unlink(missing_ok=True)
                if PORTABLE_FLAG_FILENAME not in extract_res.skipped_protected_files:
                    extract_res.skipped_protected_files.append(PORTABLE_FLAG_FILENAME)

        pid_val = int(current_pid if current_pid is not None else os.getpid())
        expected_proc_name = (
            Path(sys.executable).stem
            if getattr(sys, "frozen", False)
            else Path(exe_name).stem
        )
        parent_ft = (
            _current_process_creation_filetime()
            if (current_pid is None or int(current_pid) == os.getpid())
            else 0
        )

        eff_mode = (update_mode or "auto").strip().lower()
        if eff_mode not in ("full", "patch"):
            staged_internal = payload_root / "_internal"
            has_python_dll = staged_internal.is_dir() and any(
                staged_internal.glob("python3*.dll")
            )
            is_patch_name = "apppatch" in src_zip.name.lower() or "_patch" in src_zip.name.lower()
            eff_mode = (
                "patch"
                if (is_patch_name or ((payload_root / RUNTIME_ABI_FILENAME).is_file() and not has_python_dll))
                else "full"
            )

        exe_path = resolved_app / exe_name
        manifest_path = staging_dir / "update_manifest.json"
        ps1_path = staging_dir / "apply_update.ps1"
        cleanup_ps1_path = staging_dir / "cleanup_staging.ps1"
        bat_path = staging_dir / "apply_update.bat"

        manifest_data = {
            "parent_pid": pid_val,
            "parent_start_filetime": parent_ft,
            "expected_process_name": expected_proc_name,
            "update_mode": eff_mode,
            "payload_root": str(payload_root),
            "app_dir": str(resolved_app),
            "staging_dir": str(staging_dir),
            "exe_path": str(exe_path),
            "downloaded_zip_path": str(
                Path(downloaded_zip_path).expanduser().resolve()
                if downloaded_zip_path is not None
                else src_zip
            ),
        }
        # ensure_ascii=True guarantees safe parsing across any Windows ANSI codepage
        manifest_path.write_text(
            json.dumps(manifest_data, ensure_ascii=True, indent=2) + "\n",
            encoding="ascii",
        )
        ps1_path.write_text(_APPLY_UPDATE_PS1, encoding="ascii")
        cleanup_ps1_path.write_text(_CLEANUP_STAGING_PS1, encoding="ascii")
        bat_path.write_text(_LEGACY_APPLY_UPDATE_BAT, encoding="ascii")

        if launch_helper:
            launch_update_script(bat_path, app_dir=resolved_app)

        extract_res.staging_dir = staging_dir
        extract_res.payload_root = payload_root
        extract_res.restart_script_path = bat_path
        extract_res.ps_script_path = ps1_path
        extract_res.manifest_path = manifest_path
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

    # 2. Copy config.json (preserving all DPAPI-encrypted API keys & settings)
    src_cfg = config.paths.config_path
    dst_cfg = target_dir / src_cfg.name
    if src_cfg.is_file():
        shutil.copy2(src_cfg, dst_cfg)
        migrated.append(src_cfg.name)
    else:
        config.save(path=dst_cfg)
        migrated.append(src_cfg.name)

    # 3. Copy auxiliary user folders (`playwright_profile/`, `backups/`, `cache/`)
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
