"""Per-user Windows Explorer right-click context menu integration (HKCU\\Software\\Classes — zero Admin)
and lightweight loopback IPC for coalescing multi-file Explorer selections into a single dialog.

Registers clean shell verbs for:
  1. `.pdf` files (`SystemFileAssociations\\.pdf\\shell\\PDFDocManager_AdHocRename`)
  2. Folder items (`Directory\\shell\\PDFDocManager_AdHocRename`)
  3. Folder background (`Directory\\Background\\shell\\PDFDocManager_AdHocRename`)

All three invoke `PDFDocumentManager.exe --adhoc-rename "<path>"`. When the user selects multiple
PDFs in Windows Explorer and clicks the context menu, Windows launches one process per selected file;
`acquire_or_forward_adhoc_ipc()` coalesces all invocations into a single `AdHocRenameDialog` via a
lightweight `127.0.0.1` loopback TCP socket (zero extra Qt/DLL dependencies).
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Iterator, Sequence

VERB_KEY_NAME = "PDFDocManager_AdHocRename"
AUTOSTART_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "PDFDocumentManager"
_IPC_STATE_FILENAME = "pdm_adhoc_rename_ipc_v1.json"
_IPC_LOCK_FILENAME = "pdm_adhoc_rename_ipc_v1.lock"

_SHELL_SPECS: tuple[tuple[str, str, str, str | None], ...] = (
    (
        rf"Software\Classes\SystemFileAssociations\.pdf\shell\{VERB_KEY_NAME}",
        "PDF Document Manager — Trích xuất lại && Đề xuất đổi tên...",
        '"%1"',
        "Document",
    ),
    (
        rf"Software\Classes\Directory\shell\{VERB_KEY_NAME}",
        "PDF Document Manager — Rà soát && Đổi tên PDF trong thư mục...",
        '"%1"',
        "Document",
    ),
    (
        rf"Software\Classes\Directory\Background\shell\{VERB_KEY_NAME}",
        "PDF Document Manager — Rà soát && Đổi tên PDF tại đây...",
        '"%V"',
        None,
    ),
)


def _notify_shell_assoc_changed() -> None:
    """Tell Windows Explorer to refresh file/folder context menus immediately (no Explorer restart needed)."""
    if os.name != "nt":
        return
    try:
        import ctypes

        # SHCNE_ASSOCCHANGED = 0x08000000, SHCNF_IDLIST = 0x0000
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
    except Exception:
        pass


def resolve_gui_executable() -> tuple[str, str]:
    """Return `(command_prefix, icon_path)` for launching the GUI cleanly in frozen or source mode."""
    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        return f'"{exe}"', exe
    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    runner = str(pyw if pyw.is_file() else py_exe)
    return f'"{runner}" -m pdf_doc_manager', runner


def build_adhoc_rename_command(
    arg_placeholder: str = '"%1"', *, command_prefix: str | None = None
) -> str:
    prefix = (command_prefix or "").strip() or resolve_gui_executable()[0]
    return f"{prefix} --adhoc-rename {arg_placeholder}"


def is_windows_context_menu_installed() -> bool:
    """Return True if the per-user HKCU Windows Explorer right-click verbs are registered."""
    if os.name != "nt":
        return False
    try:
        import winreg

        for subkey, _label, _arg, _ms in _SHELL_SPECS:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{subkey}\command", 0, winreg.KEY_READ):
                pass
        return True
    except OSError:
        return False


def get_installed_context_menu_command() -> str | None:
    """Return the currently registered command string for `.pdf` right-click verb, or None."""
    if os.name != "nt":
        return None
    try:
        import winreg

        pdf_subkey = _SHELL_SPECS[0][0]
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"{pdf_subkey}\command", 0, winreg.KEY_READ
        ) as key:
            val, _kind = winreg.QueryValueEx(key, "")
            return str(val)
    except OSError:
        return None


def install_windows_context_menu(
    *,
    command_prefix: str | None = None,
    icon_path: str | None = None,
) -> tuple[bool, str]:
    """Register per-user HKCU Windows Explorer right-click menu entries (zero Administrator rights needed)."""
    if os.name != "nt":
        return False, "Tính năng menu chuột phải Explorer chỉ hỗ trợ trên Windows."
    try:
        import winreg

        default_prefix, default_icon = resolve_gui_executable()
        eff_prefix = (command_prefix or "").strip() or default_prefix
        eff_icon = (icon_path or "").strip() or default_icon

        for subkey, label, arg_placeholder, multiselect_model in _SHELL_SPECS:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, label)
                winreg.SetValueEx(key, "MUIVerb", 0, winreg.REG_SZ, label)
                if multiselect_model:
                    winreg.SetValueEx(key, "MultiSelectModel", 0, winreg.REG_SZ, multiselect_model)
                if eff_icon:
                    winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, f'"{eff_icon}",0')
            cmd = build_adhoc_rename_command(arg_placeholder, command_prefix=eff_prefix)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{subkey}\command") as cmd_key:
                winreg.SetValueEx(cmd_key, "", 0, winreg.REG_SZ, cmd)
        _notify_shell_assoc_changed()
        return (
            True,
            "Đã gắn menu chuột phải Windows Explorer thành công!\n"
            "Giờ bạn có thể chuột phải vào bất kỳ thư mục hoặc bôi đen nhiều file PDF trong Windows Explorer "
            "→ chọn 'PDF Document Manager — Trích xuất lại & Đề xuất đổi tên...'.",
        )
    except OSError as exc:
        return False, f"Không thể ghi Registry HKCU: {exc}"


def uninstall_windows_context_menu() -> tuple[bool, str]:
    """Remove all per-user HKCU Windows Explorer right-click menu entries cleanly."""
    if os.name != "nt":
        return False, "Tính năng menu chuột phải Explorer chỉ hỗ trợ trên Windows."
    try:
        import winreg

        for subkey, _label, _arg, _ms in _SHELL_SPECS:
            for target in (rf"{subkey}\command", subkey):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, target)
                except FileNotFoundError:
                    continue
        _notify_shell_assoc_changed()
        return True, "Đã gỡ bỏ mục menu chuột phải khỏi Windows Explorer."
    except OSError as exc:
        return False, f"Không thể gỡ Registry HKCU: {exc}"


def sync_windows_context_menu_if_needed(*, opted_out: bool = False) -> bool:
    """Auto-register or refresh the HKCU Explorer right-click menu for frozen Portable/Setup builds.

    Skips when running from source/pytest (non-frozen) or when the user explicitly clicked 'Gỡ' (`opted_out=True`).
    Returns True if a registry write was performed.
    """
    if os.name != "nt" or opted_out or not getattr(sys, "frozen", False):
        return False
    expected_cmd = build_adhoc_rename_command('"%1"')
    current_cmd = get_installed_context_menu_command()
    if is_windows_context_menu_installed() and current_cmd == expected_cmd:
        return False
    ok, _msg = install_windows_context_menu()
    return ok


# ---------------------------------------------------------------------------
# Per-user HKCU Windows Startup (Run at logon, minimized to System Tray)
# ---------------------------------------------------------------------------
def build_windows_autostart_command(
    *,
    command_prefix: str | None = None,
    start_minimized: bool = True,
) -> str:
    prefix = (command_prefix or "").strip() or resolve_gui_executable()[0]
    return f"{prefix} --start-minimized" if start_minimized else prefix


def get_windows_autostart_command() -> str | None:
    """Return the HKCU Run startup command string for PDFDocumentManager, or None if not set."""
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_SUBKEY, 0, winreg.KEY_READ
        ) as key:
            val, _kind = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return str(val) if val else None
    except OSError:
        return None


def is_windows_autostart_enabled() -> bool:
    """Return True if PDFDocumentManager is registered in HKCU\\...\\Run."""
    return bool(get_windows_autostart_command())


def set_windows_autostart(
    enabled: bool,
    *,
    command_prefix: str | None = None,
    start_minimized: bool = True,
) -> tuple[bool, str]:
    """Enable or disable per-user Windows auto-start in HKCU (zero Admin rights needed)."""
    if os.name != "nt":
        return False, "Tính năng tự khởi động chỉ hỗ trợ trên Windows."
    try:
        import winreg

        if enabled:
            cmd = build_windows_autostart_command(
                command_prefix=command_prefix,
                start_minimized=start_minimized,
            )
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_SUBKEY) as key:
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
            return True, "Đã bật tự khởi động cùng Windows (chạy ngầm dưới khay hệ thống)."
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
        return True, "Đã tắt tự khởi động cùng Windows."
    except OSError as exc:
        return False, f"Không thể cập nhật Registry HKCU\\Run: {exc}"


def sync_windows_autostart_path_if_enabled() -> bool:
    """Keep HKCU Run path synced to the active frozen exe if the user already enabled auto-start."""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return False
    cur = get_windows_autostart_command()
    if not cur:
        return False
    expected = build_windows_autostart_command(start_minimized=True)
    if cur == expected:
        return False
    ok, _msg = set_windows_autostart(True, start_minimized=True)
    return ok


# ---------------------------------------------------------------------------
# Lightweight loopback TCP IPC for coalescing multi-file Explorer invocations
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def _cross_process_file_lock(lock_path: Path, timeout_s: float = 3.0) -> Iterator[None]:
    """Acquire a short-lived cross-process lock file (Windows `msvcrt.locking` + POSIX fallback)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+b")
    locked = False
    deadline = time.monotonic() + timeout_s
    try:
        fh.seek(0)
        if os.fstat(fh.fileno()).st_size == 0:
            fh.write(b"0")
            fh.flush()
        while True:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.015)
        yield
    finally:
        if locked:
            try:
                fh.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


def _ipc_paths(state_dir: Path | None = None) -> tuple[Path, Path]:
    base = Path(state_dir) if state_dir is not None else Path(tempfile.gettempdir())
    return base / _IPC_STATE_FILENAME, base / _IPC_LOCK_FILENAME


def _try_send_paths(port: int, token: str, paths: Sequence[str], *, timeout_s: float = 0.6) -> bool:
    payload = json.dumps({"token": token, "paths": [str(p) for p in paths]}, ensure_ascii=False).encode(
        "utf-8"
    )
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            sock.sendall(payload)
            sock.shutdown(socket.SHUT_WR)
            ack = sock.recv(16)
            return ack.strip() == b"OK"
    except OSError:
        return False


class AdHocIpcServer:
    """Loopback TCP listener receiving additional paths from concurrent Explorer context-menu launches."""

    def __init__(self, state_path: Path) -> None:
        self._state_path = state_path
        self._token = secrets.token_hex(16)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(32)
        self._sock.settimeout(0.25)
        self.port: int = int(self._sock.getsockname()[1])

        self._stop_event = threading.Event()
        self._mu = threading.Lock()
        self._pending_paths: list[str] = []
        self._callback: Callable[[list[str]], None] | None = None

        self._write_state()
        self._thread = threading.Thread(
            target=self._serve_loop,
            name="AdHocIpcServer",
            daemon=True,
        )
        self._thread.start()

    def _write_state(self) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"port": self.port, "token": self._token, "pid": os.getpid()}),
            encoding="utf-8",
        )
        os.replace(tmp, self._state_path)

    def set_callback(self, callback: Callable[[list[str]], None]) -> None:
        """Register GUI delivery callback and immediately flush any buffered paths."""
        buffered: list[str] = []
        with self._mu:
            self._callback = callback
            if self._pending_paths:
                buffered = list(self._pending_paths)
                self._pending_paths.clear()
        if buffered:
            callback(buffered)

    def drain_pending_paths(self) -> list[str]:
        with self._mu:
            out = list(self._pending_paths)
            self._pending_paths.clear()
            return out

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.8)
                chunks: list[bytes] = []
                total_len = 0
                try:
                    while total_len < 1_048_576:
                        data = conn.recv(65536)
                        if not data:
                            break
                        chunks.append(data)
                        total_len += len(data)
                    raw = b"".join(chunks).decode("utf-8", errors="replace")
                    msg = json.loads(raw)
                    if not isinstance(msg, dict) or msg.get("token") != self._token:
                        continue
                    incoming = [str(p) for p in (msg.get("paths") or []) if str(p).strip()]
                    conn.sendall(b"OK")
                except (OSError, ValueError):
                    continue
                if incoming:
                    cb: Callable[[list[str]], None] | None = None
                    with self._mu:
                        if self._callback is not None:
                            cb = self._callback
                        else:
                            self._pending_paths.extend(incoming)
                    if cb is not None:
                        cb(incoming)

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._sock.close()
        except OSError:
            pass
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)
        try:
            if self._state_path.exists():
                data = json.loads(self._state_path.read_text(encoding="utf-8"))
                if data.get("token") == self._token:
                    self._state_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def acquire_or_forward_adhoc_ipc(
    paths: Sequence[str],
    *,
    state_dir: Path | None = None,
) -> AdHocIpcServer | None:
    """Forward `paths` to an already-running `AdHocRenameDialog` if one is listening;
    otherwise start and return a new `AdHocIpcServer` to accept follow-up Explorer invocations.

    Returns `None` when `paths` were forwarded successfully (the caller should exit 0 immediately).
    """
    state_path, lock_path = _ipc_paths(state_dir)
    clean_paths = [str(p).strip() for p in paths if str(p).strip()]
    with _cross_process_file_lock(lock_path):
        if state_path.exists():
            try:
                info = json.loads(state_path.read_text(encoding="utf-8"))
                port = int(info.get("port") or 0)
                token = str(info.get("token") or "")
                if port > 0 and token and _try_send_paths(port, token, clean_paths):
                    return None
            except (OSError, ValueError):
                pass
        return AdHocIpcServer(state_path)
