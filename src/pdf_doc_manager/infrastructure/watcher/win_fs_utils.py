"""Windows filesystem and Google Drive attribute inspection utilities (read-only)."""

from __future__ import annotations

import ctypes
import ntpath
import os
import unicodedata
from pathlib import Path
from typing import Callable

# Windows Win32 file attribute constants
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
FILE_ATTRIBUTE_PINNED = 0x00080000
FILE_ATTRIBUTE_UNPINNED = 0x00100000

CLOUD_ONLY_ATTRIBUTE_MASK = (
    FILE_ATTRIBUTE_OFFLINE
    | FILE_ATTRIBUTE_RECALL_ON_OPEN
    | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)

AttributeGetter = Callable[[Path], int | None]

WINDOWS_LONG_PATH_THRESHOLD = 240
_DRIVE_REMOTE = 4


def to_windows_long_path(path: Path | str) -> str:
    """Prefix long (>= 240 char) Windows paths with \\\\?\\ without touching short paths."""
    raw = str(path)
    if os.name != "nt" or not raw:
        return raw
    if raw.startswith(("\\\\?\\", "\\\\.\\")):
        return raw
    abs_path = os.path.abspath(os.path.expanduser(raw))
    if len(abs_path) < WINDOWS_LONG_PATH_THRESHOLD:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path.lstrip("\\")
    return "\\\\?\\" + abs_path


def strip_windows_long_path_prefix(path_str: str) -> str:
    """Remove Windows \\\\?\\ or \\\\?\\UNC\\ prefix for clean user display & DB paths."""
    if path_str.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path_str[8:]
    if path_str.startswith("\\\\?\\"):
        return path_str[4:]
    return path_str


def normalize_scan_root(folder_path: Path) -> Path:
    """Normalize root path cleanly WITHOUT calling Path.resolve() so Windows subst drives stay intact."""
    raw = os.path.expanduser(str(folder_path))
    if os.name == "nt":
        clean = strip_windows_long_path_prefix(os.path.abspath(raw))
        return Path(clean)
    return Path(os.path.abspath(raw))


def get_windows_file_attributes(file_path: Path) -> int | None:
    """Return raw Win32 file attribute bitmask without opening/downloading the file."""
    if os.name != "nt":
        return None
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(to_windows_long_path(file_path))
    except OSError:
        return None
    if attrs == INVALID_FILE_ATTRIBUTES:
        return None
    return int(attrs)


def is_cloud_online_only(
    file_path: Path,
    attr_getter: AttributeGetter | None = None,
) -> bool:
    """Return True if Windows marks the file as cloud placeholder / online-only."""
    getter = attr_getter or get_windows_file_attributes
    attrs = getter(file_path)
    if attrs is None:
        return False
    return bool(attrs & CLOUD_ONLY_ATTRIBUTE_MASK) and not bool(
        attrs & FILE_ATTRIBUTE_PINNED
    )


def detect_google_drive_path(folder_path: Path) -> bool:
    """Heuristically detect whether a folder path resides in Google Drive local sync."""
    normalized = str(folder_path).replace("/", "\\").lower()
    markers = (
        "\\my drive",
        "\\shared drives",
        "\\google drive",
        "\\drive của tôi",
        "\\bộ nhớ dùng chung",
        "\\.shortcut-targets-by-id",
    )
    if any(marker in normalized for marker in markers):
        return True
    # Google Drive virtual drive letter check (e.g., G:\My Drive)
    parts = [p.lower() for p in folder_path.parts]
    return any(
        p in {
            "my drive",
            "shared drives",
            "google drive",
            "drive của tôi",
            ".shortcut-targets-by-id",
        }
        for p in parts
    )


def _query_dos_device(drive: str) -> str | None:
    """Return the NT device target of a DOS drive letter via Win32 `QueryDosDeviceW` (None when unavailable).

    For `subst X: G:\\...` the target is `\\??\\G:\\...`; for physical volumes it is `\\Device\\HarddiskVolumeN`.
    """
    if os.name != "nt" or not drive:
        return None
    try:
        buf = ctypes.create_unicode_buffer(2048)
        n = ctypes.windll.kernel32.QueryDosDeviceW(drive.rstrip("\\"), buf, len(buf))
    except (OSError, AttributeError):
        return None
    if int(n) <= 0:
        return None
    return buf.value or None


def resolve_subst_target(
    path: Path | str,
    dos_device_query: Callable[[str], str | None] | None = None,
) -> Path | None:
    """If `path` sits on a `subst` virtual drive, return the real target path (e.g. G:\\.shortcut-targets...)."""
    raw = strip_windows_long_path_prefix(str(path).replace("/", "\\"))
    drive, rest = os.path.splitdrive(raw)
    if not drive or len(drive) != 2 or drive[1] != ":":
        return None
    query = dos_device_query or _query_dos_device
    target = query(drive)
    if not target or not target.startswith("\\??\\"):
        return None
    real_root = target[4:]
    if real_root.upper().startswith("UNC\\"):
        real_root = "\\\\" + real_root[4:]
    if not real_root:
        return None
    return Path(real_root.rstrip("\\") + (rest if rest.startswith("\\") else "\\" + rest if rest else ""))


def resolve_real_windows_path(
    path: Path | str,
    dos_device_query: Callable[[str], str | None] | None = None,
) -> str:
    """Resolve a path to its clean Unicode Windows path (decoding `subst` drives, no `file:///` or `\\\\?\\`)."""
    raw = unicodedata.normalize("NFC", strip_windows_long_path_prefix(str(path).strip()))
    if not raw:
        return ""
    current = raw.replace("/", "\\") if (os.name == "nt" or ntpath.splitdrive(raw)[0]) else raw
    for _ in range(3):
        subst = resolve_subst_target(current, dos_device_query)
        if subst is None:
            break
        nxt = strip_windows_long_path_prefix(str(subst))
        if nxt.upper() == current.upper():
            break
        current = nxt

    if ntpath.splitdrive(current)[0]:
        return strip_windows_long_path_prefix(ntpath.normpath(current))
    return strip_windows_long_path_prefix(os.path.abspath(current))


def get_windows_short_path(path: Path | str) -> str | None:
    """Return Win32 8.3 short path via `GetShortPathNameW` if available on the volume, else None."""
    if os.name != "nt":
        return None
    raw = str(path).strip()
    if not raw:
        return None
    long_input = to_windows_long_path(raw)
    try:
        needed = int(ctypes.windll.kernel32.GetShortPathNameW(long_input, None, 0))
        if needed <= 0:
            return None
        buf = ctypes.create_unicode_buffer(needed + 4)
        written = int(ctypes.windll.kernel32.GetShortPathNameW(long_input, buf, len(buf)))
        if written <= 0 or not buf.value:
            return None
        return strip_windows_long_path_prefix(unicodedata.normalize("NFC", buf.value))
    except (OSError, AttributeError):
        return None


def is_file_locked_for_rename(path: Path | str) -> bool:
    """Check read-only via Win32 `CreateFileW(DELETE)` whether another process holds a lock preventing rename."""
    long_p = to_windows_long_path(path)
    if not os.path.isfile(long_p):
        return False
    if os.name != "nt":
        return not os.access(long_p, os.W_OK)
    try:
        ctypes.set_last_error(0)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        # DELETE (0x00010000), FILE_SHARE_READ|WRITE|DELETE (0x7), OPEN_EXISTING (3)
        handle = k32.CreateFileW(long_p, 0x00010000, 0x00000007, None, 3, 0, None)
        err = ctypes.get_last_error()
        invalid = ctypes.c_void_p(-1).value
        if handle is not None and handle != invalid:
            k32.CloseHandle(ctypes.c_void_p(handle))
            return False
        # ERROR_SHARING_VIOLATION (32), ERROR_LOCK_VIOLATION (33), ERROR_ACCESS_DENIED (5)
        return err in (5, 32, 33)
    except (OSError, AttributeError):
        return False


def is_network_or_cloud_stream_path(
    path: Path,
    dos_device_query: Callable[[str], str | None] | None = None,
    _depth: int = 0,
) -> bool:
    """Return True when path is on Google DriveFS Stream, UNC network share, remote drive, or a `subst`
    virtual drive mapped to one of those (resolved with Win32 `QueryDosDeviceW`)."""
    if detect_google_drive_path(path):
        return True
    raw = str(path).replace("/", "\\")
    if raw.startswith("\\\\") and not raw.startswith(("\\\\?\\C:", "\\\\?\\D:", "\\\\?\\E:", "\\\\?\\F:")):
        if raw.startswith("\\\\?\\UNC\\") or not raw.startswith("\\\\?\\"):
            return True
    if os.name == "nt" or dos_device_query is not None:
        drive, _ = os.path.splitdrive(strip_windows_long_path_prefix(os.path.abspath(raw)))
        if drive:
            if os.name == "nt":
                try:
                    dtype = ctypes.windll.kernel32.GetDriveTypeW(drive.rstrip("\\") + "\\")
                    if int(dtype) == _DRIVE_REMOTE:
                        return True
                except OSError:
                    pass
            if _depth < 3:
                real = resolve_subst_target(raw, dos_device_query)
                if real is not None and str(real).upper() != raw.upper():
                    return is_network_or_cloud_stream_path(real, dos_device_query, _depth + 1)
    return False
