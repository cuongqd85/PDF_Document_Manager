"""Unit tests for Portable atomic swap updater (`core/updater.py` & `AppUpdateDialog`).

Verifies:
1. Top-level ZIP wrapper directory stripping & payload root resolution (`_update_staging/`).
2. Strict `portable_data/` exclusion & staging cleanup (`documents.db`, `config.json`, `playwright_profile/`).
3. Detached `_update_staging/apply_update.bat` script generation (Wait-Process/taskkill, robocopy mirror excluding
   `portable_data/`, `_update_staging/` cleanup, and `PDFDocumentManager.exe` relaunch).
4. `AppUpdateDialog` launches the detached script and immediately triggers `QApplication.quit()`.
"""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from pdf_doc_manager.constants import PORTABLE_FLAG_FILENAME
from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    UpdateApplyResult,
    launch_update_script,
    resolve_staged_payload_root,
    strip_protected_user_data_from_staging,
)
from pdf_doc_manager.ui.views.about_view import AppUpdateDialog


def _make_wrapped_portable_zip(
    zip_path: Path,
    *,
    wrapper_name: str = "PDF_Document_Manager_v1.3.0_Portable",
    add_stray_root_file: bool = False,
) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        if add_stray_root_file:
            zf.writestr("RELEASE_NOTES.txt", "stray root file")
        zf.writestr(f"{wrapper_name}/PDFDocumentManager.exe", b"NEW_EXE_BYTES_v130")
        zf.writestr(f"{wrapper_name}/PDFDocumentManagerCLI.exe", b"NEW_CLI_BYTES_v130")
        zf.writestr(f"{wrapper_name}/_internal/python314.dll", b"NEW_PY_DLL")
        zf.writestr(f"{wrapper_name}/_internal/PySide6/QtCore.dll", b"NEW_QT_DLL")
        zf.writestr(f"{wrapper_name}/docs/Huong_dan_su_dung.html", "<html>v1.3.0</html>")
        zf.writestr(f"{wrapper_name}/portable.flag", "1")
        # Protected user-data paths inside the archive MUST never overwrite user files
        zf.writestr(f"{wrapper_name}/portable_data/config.json", '{"ai":{"api_keys":[]}}')
        zf.writestr(f"{wrapper_name}/portable_data/documents.db", b"BLANK_DB")
        zf.writestr(f"{wrapper_name}/portable_data/data/pdf_doc_manager.db", b"BLANK_DB_2")
        zf.writestr(f"{wrapper_name}/portable_data/playwright_profile/Cookies", b"EMPTY_COOKIES")


def test_top_level_zip_directory_stripping_and_portable_data_exclusion(tmp_path: Path) -> None:
    app_dir = tmp_path / "PortableApp"
    (app_dir / "_internal").mkdir(parents=True)
    (app_dir / "portable_data" / "data").mkdir(parents=True)
    (app_dir / "portable_data" / "playwright_profile").mkdir(parents=True)
    (app_dir / "PDFDocumentManager.exe").write_bytes(b"OLD_EXE_v120")
    (app_dir / PORTABLE_FLAG_FILENAME).write_text("1", encoding="utf-8")
    (app_dir / "portable_data" / "config.json").write_text(
        json.dumps({"ai": {"api_keys": ["AIzaSyKeepMyKey1234567890"]}}), encoding="utf-8"
    )
    (app_dir / "portable_data" / "documents.db").write_bytes(b"USER_DB_DATA")

    zip_path = tmp_path / "PDF_Document_Manager_v1.3.0_Portable.zip"
    _make_wrapped_portable_zip(zip_path, wrapper_name="PDF_Document_Manager_v1.3.0_Portable")

    updater = GitHubUpdater()
    res = updater.stage_update_and_build_restart_script(
        zip_path,
        app_dir,
        current_pid=42424,
        launch_helper=False,
    )

    assert res.ok is True
    assert res.staging_dir == (app_dir / "_update_staging").resolve()
    assert res.payload_root == res.staging_dir
    # Single wrapper directory stripped cleanly so exe & _internal sit at payload root
    assert (res.payload_root / "PDFDocumentManager.exe").read_bytes() == b"NEW_EXE_BYTES_v130"
    assert (res.payload_root / "_internal" / "python314.dll").read_bytes() == b"NEW_PY_DLL"
    assert not (res.staging_dir / "PDF_Document_Manager_v1.3.0_Portable").exists()
    # portable_data/ completely excluded from staging
    assert not (res.staging_dir / "portable_data").exists()
    assert not (res.payload_root / "portable_data").exists()
    assert not (res.payload_root / PORTABLE_FLAG_FILENAME).exists()
    # Original running app files & user data remain untouched prior to out-of-process swap
    assert (app_dir / "PDFDocumentManager.exe").read_bytes() == b"OLD_EXE_v120"
    assert (app_dir / "portable_data" / "documents.db").read_bytes() == b"USER_DB_DATA"


def test_resolve_staged_payload_root_handles_nested_wrapper_with_stray_root_file(
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "PortableAppStray"
    app_dir.mkdir()
    zip_path = tmp_path / "wrapped_with_stray.zip"
    _make_wrapped_portable_zip(
        zip_path,
        wrapper_name="PDF_Document_Manager_v1.3.0_Portable",
        add_stray_root_file=True,
    )

    updater = GitHubUpdater()
    res = updater.stage_update_and_build_restart_script(
        zip_path,
        app_dir,
        current_pid=55511,
        launch_helper=False,
    )
    assert res.ok is True
    assert res.staging_dir is not None
    assert res.payload_root == (res.staging_dir / "PDF_Document_Manager_v1.3.0_Portable").resolve()
    assert (res.payload_root / "PDFDocumentManager.exe").is_file()
    assert (res.payload_root / "_internal" / "python314.dll").is_file()
    assert not (res.payload_root / "portable_data").exists()

    # Also test direct resolve_staged_payload_root + strip_protected_user_data_from_staging helpers
    raw_staging = tmp_path / "raw_stage"
    nested = raw_staging / "PDF_Document_Manager_v1.4.0_Portable"
    (nested / "_internal").mkdir(parents=True)
    (nested / "portable_data" / "playwright_profile").mkdir(parents=True)
    (nested / "PDFDocumentManager.exe").write_bytes(b"EXE")
    (nested / "portable_data" / "config.json").write_text("{}", encoding="utf-8")
    (nested / "documents.db").write_bytes(b"DB")

    resolved = resolve_staged_payload_root(raw_staging)
    assert resolved == nested.resolve()
    removed = strip_protected_user_data_from_staging(resolved, raw_staging)
    assert "portable_data/" in removed
    assert "documents.db" in removed
    assert not (resolved / "portable_data").exists()
    assert not (resolved / "documents.db").exists()


def test_apply_update_bat_generation_and_detached_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_dir = tmp_path / "AppRoot"
    app_dir.mkdir()
    zip_path = tmp_path / "release.zip"
    _make_wrapped_portable_zip(zip_path)

    updater = GitHubUpdater()
    res = updater.stage_update_and_build_restart_script(
        zip_path,
        app_dir,
        current_pid=77889,
        launch_helper=False,
    )
    assert res.ok is True
    expected_bat = (app_dir / "_update_staging" / "apply_update.bat").resolve()
    expected_ps1 = (app_dir / "_update_staging" / "apply_update.ps1").resolve()
    expected_manifest = (app_dir / "_update_staging" / "update_manifest.json").resolve()
    assert res.restart_script_path == expected_bat
    assert res.ps_script_path == expected_ps1
    assert res.manifest_path == expected_manifest
    assert expected_bat.is_file()
    assert expected_ps1.is_file()
    assert expected_manifest.is_file()

    manifest = json.loads(expected_manifest.read_text(encoding="ascii"))
    assert manifest["parent_pid"] == 77889
    assert manifest["payload_root"] == str(res.payload_root)
    assert manifest["app_dir"] == str(app_dir.resolve())
    assert manifest["exe_path"].endswith("PDFDocumentManager.exe")

    ps1 = expected_ps1.read_text(encoding="ascii")
    # 1. Waits for parent PID with ProcessName + CreationTime anti-reuse guard (CLM-safe cmdlets)
    assert "Wait-Process -Id $p.Id" in ps1
    assert "Stop-Process -Id $p.Id -Force" in ps1
    # 2. Excludes portable_data and staging cleanly & supports rename-swap + rollback
    assert "'portable_data'" in ps1
    assert "'_update_staging'" in ps1
    assert "ProcessStartInfo" in ps1
    assert "cleanup_staging.ps1" in ps1

    # Verify launch_update_script spawns powershell.exe directly (zero cmd.exe /c) with handshake
    popen_calls: list[dict[str, Any]] = []

    class _FakeProc:
        returncode = None

        def poll(self) -> int | None:
            return None

    def fake_popen(cmd: list[str], **kwargs: Any) -> object:
        popen_calls.append({"cmd": cmd, "kwargs": kwargs})
        (expected_bat.parent / "helper_started.flag").write_text("9999", encoding="ascii")
        return _FakeProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    launch_update_script(expected_bat, app_dir=app_dir, handshake_timeout_s=2.0)
    if os.name == "nt":
        assert len(popen_calls) == 1
        assert popen_calls[0]["cmd"][0].lower().endswith("powershell.exe")
        assert "cmd.exe" not in popen_calls[0]["cmd"][0].lower()
        assert popen_calls[0]["kwargs"]["env"]["PDM_UPDATE_PS1"] == str(expected_ps1)
        assert popen_calls[0]["kwargs"]["env"]["PDM_UPDATE_MANIFEST"] == str(expected_manifest)
        assert popen_calls[0]["kwargs"]["close_fds"] is True
        flags = popen_calls[0]["kwargs"]["creationflags"]
        assert flags & subprocess.CREATE_NO_WINDOW
        assert not (flags & subprocess.DETACHED_PROCESS)


def test_app_update_dialog_spawns_detached_script_and_quits_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])

    app_dir = tmp_path / "GuiApp"
    staging = app_dir / "_update_staging"
    staging.mkdir(parents=True)
    bat_path = staging / "apply_update.bat"
    bat_path.write_text("@echo off\r\n", encoding="utf-8")

    launched: list[tuple[Path, Path | None]] = []
    quit_called = {"count": 0}
    restarted = {"count": 0}

    monkeypatch.setattr(
        QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok
    )
    monkeypatch.setattr(
        "pdf_doc_manager.ui.views.about_view.launch_update_script",
        lambda sp, app_dir=None: launched.append((sp, app_dir)),
    )
    monkeypatch.setattr(
        QApplication,
        "quit",
        staticmethod(lambda: quit_called.__setitem__("count", quit_called["count"] + 1)),
    )

    dlg = AppUpdateDialog(
        updater=GitHubUpdater(),
        current_version="1.2.0",
        app_dir=app_dir,
        auto_check=False,
        launch_helper=True,
    )
    dlg.restart_requested.connect(
        lambda: restarted.__setitem__("count", restarted["count"] + 1)
    )
    dlg._on_apply_finished(
        UpdateApplyResult(
            ok=True,
            extracted_files=["PDFDocumentManager.exe"],
            skipped_protected_files=["portable_data/config.json"],
            staging_dir=staging,
            payload_root=staging,
            restart_script_path=bat_path,
            message="Sẵn sàng cập nhật",
        )
    )

    assert launched == [(bat_path, app_dir)]
    assert restarted["count"] == 1
    assert quit_called["count"] == 1
