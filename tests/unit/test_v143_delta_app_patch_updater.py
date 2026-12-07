"""v1.4.3 Tests: Smart Delta AppPatch Updater (~7 MB), runtime_abi_hash matching, fallback & live PowerShell patch swap."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from pdf_doc_manager.core.updater import (
    RUNTIME_ABI_FILENAME,
    GitHubUpdater,
    UpdateIntegrityError,
    can_use_app_patch,
    compute_runtime_abi_hash,
    extract_runtime_abi_hash_from_text,
    is_app_patch_layer_path,
    read_local_runtime_abi_hash,
)
from pdf_doc_manager.ui.views.about_view import AppUpdateDialog


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_mock_portable_install(app_dir: Path, *, exe_bytes: bytes = b"OLD_EXE", dll_bytes: bytes = b"QT_DLL_V1") -> str:
    """Create a realistic mock Portable app directory with runtime DLLs, Tesseract, and user data."""
    (app_dir / "_internal" / "PySide6").mkdir(parents=True, exist_ok=True)
    (app_dir / "resources" / "tesseract").mkdir(parents=True, exist_ok=True)
    (app_dir / "resources" / "dictionaries").mkdir(parents=True, exist_ok=True)
    (app_dir / "portable_data" / "data").mkdir(parents=True, exist_ok=True)

    (app_dir / "PDFDocumentManager.exe").write_bytes(exe_bytes)
    (app_dir / "PDFDocumentManagerCLI.exe").write_bytes(b"OLD_CLI")
    (app_dir / "_internal" / "base_library.zip").write_bytes(b"OLD_BASE_LIB")
    (app_dir / "_internal" / "PySide6" / "Qt6Core.dll").write_bytes(dll_bytes)
    (app_dir / "resources" / "tesseract" / "tesseract.exe").write_bytes(b"TESS_5_BIN")
    (app_dir / "resources" / "dictionaries" / "doc_types_nd30.json").write_text('{"v": 1}', encoding="utf-8")
    (app_dir / "portable_data" / "config.json").write_text('{"ai": {"api_keys": ["keep-me"]}}', encoding="utf-8")
    (app_dir / "portable_data" / "data" / "pdf_doc_manager.db").write_bytes(b"USER_DB_BYTES")

    abi_hash, rt_cnt = compute_runtime_abi_hash(app_dir)
    assert abi_hash and rt_cnt == 2
    (app_dir / RUNTIME_ABI_FILENAME).write_text(
        json.dumps({"app_version": "1.4.2", "runtime_abi_hash": abi_hash, "runtime_file_count": rt_cnt}),
        encoding="utf-8",
    )
    return abi_hash


def test_app_patch_layer_classification_and_runtime_abi_stability(tmp_path: Path) -> None:
    """App-layer edits keep runtime_abi_hash identical; DLL/Tesseract edits change runtime_abi_hash."""
    assert is_app_patch_layer_path("PDFDocumentManager.exe") is True
    assert is_app_patch_layer_path("PDFDocumentManagerCLI.exe") is True
    assert is_app_patch_layer_path("_internal/base_library.zip") is True
    assert is_app_patch_layer_path("resources/dictionaries/doc_types_nd30.json") is True
    assert is_app_patch_layer_path("runtime_abi.json") is True
    assert is_app_patch_layer_path("README.txt") is True

    assert is_app_patch_layer_path("_internal/PySide6/Qt6Core.dll") is False
    assert is_app_patch_layer_path("resources/tesseract/tesseract.exe") is False
    assert is_app_patch_layer_path("portable_data/config.json") is False

    app_dir = tmp_path / "AppInstall"
    abi1 = _build_mock_portable_install(app_dir)
    assert read_local_runtime_abi_hash(app_dir) == abi1

    # Changing app EXE & base_library.zip MUST NOT change runtime_abi_hash
    (app_dir / "PDFDocumentManager.exe").write_bytes(b"NEW_EXE_V143")
    (app_dir / "_internal" / "base_library.zip").write_bytes(b"NEW_BASE_LIB_V143")
    abi2, _ = compute_runtime_abi_hash(app_dir)
    assert abi2 == abi1

    # Changing a runtime DLL MUST immediately change runtime_abi_hash (forces full Portable fallback)
    (app_dir / "_internal" / "PySide6" / "Qt6Core.dll").write_bytes(b"QT_DLL_V2_UPGRADED")
    abi3, _ = compute_runtime_abi_hash(app_dir)
    assert abi3 != abi1


def test_updater_selects_app_patch_on_abi_match_and_falls_back_on_mismatch(tmp_path: Path) -> None:
    """GitHubUpdater picks AppPatch (~7 MB) when ABI matches and falls back to full Portable when mismatched."""
    app_dir = tmp_path / "AppMatch"
    abi_hash = _build_mock_portable_install(app_dir)

    patch_bytes = b"MOCK_PATCH_ZIP_CONTENT"
    full_bytes = b"MOCK_FULL_PORTABLE_ZIP_CONTENT_MUCH_LARGER"
    patch_sha = _sha256_bytes(patch_bytes)
    full_sha = _sha256_bytes(full_bytes)

    release_json = {
        "tag_name": "v1.4.4",
        "name": "PDF Document Manager v1.4.4",
        "body": f"Release notes\n- `runtime_abi_hash: {abi_hash}`\n",
        "html_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/tag/v1.4.4",
        "assets": [
            {
                "name": "PDF_Document_Manager_v1.4.4_Portable.zip",
                "browser_download_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.4.4/PDF_Document_Manager_v1.4.4_Portable.zip",
                "size": 174 * 1024 * 1024,
                "digest": f"sha256:{full_sha}",
            },
            {
                "name": "PDF_Document_Manager_v1.4.4_AppPatch.zip",
                "browser_download_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.4.4/PDF_Document_Manager_v1.4.4_AppPatch.zip",
                "size": 7 * 1024 * 1024,
                "digest": f"sha256:{patch_sha}",
            },
            {
                "name": "SHA256SUMS_v1.4.4.txt",
                "browser_download_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.4.4/SHA256SUMS_v1.4.4.txt",
                "size": 320,
            },
        ],
    }
    sums_txt = (
        f"# runtime_abi_hash={abi_hash}\n"
        f"{full_sha}  PDF_Document_Manager_v1.4.4_Portable.zip\n"
        f"{patch_sha}  PDF_Document_Manager_v1.4.4_AppPatch.zip\n"
    )
    assert extract_runtime_abi_hash_from_text(sums_txt) == abi_hash

    downloaded_urls: list[str] = []

    def fake_download(url: str, dest: Path, cb, timeout: int) -> Path:
        downloaded_urls.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(patch_bytes if "AppPatch" in url else full_bytes)
        if cb:
            cb(len(patch_bytes), len(patch_bytes))
        return dest

    updater = GitHubUpdater(
        http_get_json=lambda _u, _h, _t: (200, release_json),
        http_get_text=lambda _u, _t: sums_txt,
        download_fn=fake_download,
    )

    # 1. Matching local runtime_abi.json -> selects fast "patch" mode
    chk_patch = updater.check_for_updates(current_version="1.4.3", app_dir=app_dir)
    assert chk_patch.has_update is True
    assert chk_patch.selected_update_mode == "patch"
    assert chk_patch.release is not None and can_use_app_patch(chk_patch.release, app_dir) is True

    resolved_patch_sha = updater.resolve_release_sha256(chk_patch.release, use_patch=True)
    assert resolved_patch_sha == patch_sha
    dl_path = updater.download_release_zip(
        chk_patch.release, tmp_path / "dl", use_patch=True, expected_sha256=resolved_patch_sha
    )
    assert dl_path.name == "PDF_Document_Manager_v1.4.4_AppPatch.zip"
    assert downloaded_urls[-1].endswith("AppPatch.zip")

    # 2. Tampered AppPatch SHA-256 fails closed!
    with pytest.raises(UpdateIntegrityError):
        updater.download_release_zip(
            chk_patch.release, tmp_path / "dl_bad", use_patch=True, expected_sha256="0" * 64
        )

    # 3. Missing runtime_abi.json (older <= v1.4.2 install) -> safely falls back to "full" Portable
    legacy_dir = tmp_path / "LegacyInstall"
    (legacy_dir / "_internal").mkdir(parents=True)
    chk_legacy = updater.check_for_updates(current_version="1.4.2", app_dir=legacy_dir)
    assert chk_legacy.selected_update_mode == "full"

    # 4. Mismatched runtime_abi.json (upgraded Qt/Python) -> safely falls back to "full" Portable
    (app_dir / RUNTIME_ABI_FILENAME).write_text(
        json.dumps({"app_version": "1.4.2", "runtime_abi_hash": "f" * 64}),
        encoding="utf-8",
    )
    chk_mismatch = updater.check_for_updates(current_version="1.4.3", app_dir=app_dir)
    assert chk_mismatch.selected_update_mode == "full"


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell patch swap test")
def test_live_powershell_patch_mode_preserves_runtime_dlls_and_user_data(tmp_path: Path) -> None:
    """Executing apply_update.ps1 in 'patch' mode updates EXE/base_library while keeping _internal DLLs & portable_data."""
    app_dir = tmp_path / "LivePatchApp"
    abi_hash = _build_mock_portable_install(app_dir)

    # Build a small AppPatch.zip containing ONLY volatile app files (NO Qt6Core.dll, NO tesseract.exe)
    patch_zip = tmp_path / "PDF_Document_Manager_v1.4.4_AppPatch.zip"
    with zipfile.ZipFile(patch_zip, "w") as zf:
        root = "PDF_Document_Manager_v1.4.4_Portable"
        zf.writestr(f"{root}/PDFDocumentManager.exe", b"NEW_EXE_V144")
        zf.writestr(f"{root}/PDFDocumentManagerCLI.exe", b"NEW_CLI_V144")
        zf.writestr(f"{root}/_internal/base_library.zip", b"NEW_BASE_LIB_V144")
        zf.writestr(f"{root}/resources/dictionaries/doc_types_nd30.json", '{"v": 2}')
        zf.writestr(
            f"{root}/{RUNTIME_ABI_FILENAME}",
            json.dumps({"app_version": "1.4.4", "runtime_abi_hash": abi_hash}),
        )

    updater = GitHubUpdater()
    staged = updater.stage_update_and_build_restart_script(
        patch_zip,
        app_dir,
        current_pid=9999999,  # non-existent PID so helper skips wait
        update_mode="patch",
        launch_helper=False,
    )
    assert staged.ok is True and staged.ps_script_path is not None and staged.manifest_path is not None
    manifest = json.loads(staged.manifest_path.read_text(encoding="ascii"))
    assert manifest["update_mode"] == "patch"

    # Run apply_update.ps1 against a dummy non-executable dstExe? Patch replaces PDFDocumentManager.exe with bytes,
    # so Start-Literal on fake bytes may fail to launch — pass exe_name pointing to a harmless script or verify swap directly.
    # Replace Start-Literal relaunch target by patching exe_name="PDFDocumentManager.bin" or testing swap:
    env = os.environ.copy()
    env["PDM_UPDATE_MANIFEST"] = str(staged.manifest_path)
    ps_exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    proc = subprocess.run(
        [ps_exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(staged.ps_script_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    # Note: Start-Literal on dummy text bytes may return non-zero only if Windows rejects launching fake .exe,
    # but swap happens BEFORE relaunch — verify every file on disk!
    assert (app_dir / "PDFDocumentManager.exe").read_bytes() == b"NEW_EXE_V144"
    assert (app_dir / "PDFDocumentManagerCLI.exe").read_bytes() == b"NEW_CLI_V144"
    assert (app_dir / "_internal" / "base_library.zip").read_bytes() == b"NEW_BASE_LIB_V144"
    assert json.loads((app_dir / "resources" / "dictionaries" / "doc_types_nd30.json").read_text(encoding="utf-8")) == {"v": 2}
    # CRITICAL: Untouched runtime DLLs, Tesseract & user data are 100% preserved!
    assert (app_dir / "_internal" / "PySide6" / "Qt6Core.dll").read_bytes() == b"QT_DLL_V1"
    assert (app_dir / "resources" / "tesseract" / "tesseract.exe").read_bytes() == b"TESS_5_BIN"
    assert json.loads((app_dir / "portable_data" / "config.json").read_text(encoding="utf-8")) == {"ai": {"api_keys": ["keep-me"]}}
    assert (app_dir / "portable_data" / "data" / "pdf_doc_manager.db").read_bytes() == b"USER_DB_BYTES"


def test_app_update_dialog_shows_fast_patch_badge(qtbot, tmp_path: Path) -> None:
    """AppUpdateDialog clearly shows delta AppPatch size & fast-update button when ABI matches."""
    app_dir = tmp_path / "UiApp"
    abi_hash = _build_mock_portable_install(app_dir)
    release_json = {
        "tag_name": "v1.5.0",
        "name": "v1.5.0",
        "body": f"runtime_abi_hash: {abi_hash}",
        "html_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/tag/v1.5.0",
        "assets": [
            {
                "name": "PDF_Document_Manager_v1.5.0_Portable.zip",
                "browser_download_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.5.0/PDF_Document_Manager_v1.5.0_Portable.zip",
                "size": 174 * 1024 * 1024,
            },
            {
                "name": "PDF_Document_Manager_v1.5.0_AppPatch.zip",
                "browser_download_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/download/v1.5.0/PDF_Document_Manager_v1.5.0_AppPatch.zip",
                "size": 7 * 1024 * 1024,
            },
        ],
    }
    updater = GitHubUpdater(http_get_json=lambda _u, _h, _t: (200, release_json))
    dlg = AppUpdateDialog(updater=updater, current_version="1.4.3", app_dir=app_dir, auto_check=True, launch_helper=False)
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg.last_check_result is not None, timeout=5000)
    assert dlg.last_check_result is not None
    assert dlg.last_check_result.selected_update_mode == "patch"
    assert "Cập nhật nhanh" in dlg.lbl_status.text()
    assert "7.0 MB" in dlg.lbl_status.text()
    assert "Tải bản vá nhanh" in dlg.btn_download_apply.text()
    dlg.close()
