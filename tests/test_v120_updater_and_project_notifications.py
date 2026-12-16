"""Unit & Qt UI tests for PDF Document Manager v1.2.0:
1. Pre-migration automatic SQLite backups (`portable_data/backups/documents_pre_v{version}_{timestamp}.db`)
   with strict retention of the latest 5 backups.
2. Safe non-destructive GitHub Updater (`core/updater.py`) strictly skipping `portable_data/`
   (`config.json`, DB, `playwright_profile/`), semver check, restart helper script, and
   1-click `%LOCALAPPDATA%\\PDF_Document_Manager` storage migration surviving Portable app replacement.
3. Per-project / per-folder isolation (`008_project_notifications.sql`), editable Project Name/Code &
   per-folder notification toggles (`notify_new_docs`, `notify_urgent`, `notify_overdue_sla`), and
   `MainWindow` top-bar Project/Folder selector dynamically filtering Dashboard, Documents, Review, and Rename
   without rescanning files.
4. Separate Windows System Tray toast notifications & in-app 'Trung tâm Thông báo theo Dự án' drawer/badge
   grouped strictly by Project / Folder (e.g. `[Dự án Cầu Cẩm Lý] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)`)
   with click-through filtering directly to that project's new/urgent/overdue items.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import tomllib
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.notification_service import (
    NotificationService,
    ProjectNotificationItem,
    build_project_notifications,
    scan_overdue_sla_notifications,
)
from pdf_doc_manager.config import (
    AppConfig,
    read_storage_preference_mode,
    resolve_default_base_dir,
)
from pdf_doc_manager.constants import (
    APP_VERSION,
    GITHUB_LATEST_RELEASE_URL,
    PORTABLE_FLAG_FILENAME,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_PENDING,
    REPLY_STATUS_REPLIED,
)
from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    extract_update_archive,
    is_newer_version,
    is_protected_user_data_path,
    migrate_user_data_storage,
    parse_semver,
)
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.migrator import (
    DEFAULT_MIGRATIONS_DIR,
    create_pre_migration_backup,
)
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.about_view import AboutDonateWidget, AppUpdateDialog
from tests.fixtures.pdf_factory import create_text_pdf


# ---------------------------------------------------------------------------
# 0. Version v1.2.0 metadata & migration 008 consistency
# ---------------------------------------------------------------------------
def test_v120_version_metadata_consistency() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parsed = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert APP_VERSION == parsed["project"]["version"]
    assert tuple(int(p) for p in APP_VERSION.split(".")) >= (1, 4, 19)
    assert GITHUB_LATEST_RELEASE_URL == (
        "https://api.github.com/repos/cuongqd85/PDF_Document_Manager/releases/latest"
    )
    assert (DEFAULT_MIGRATIONS_DIR / "008_project_notifications.sql").is_file()
    assert (DEFAULT_MIGRATIONS_DIR / "009_smart_project_filing.sql").is_file()
    assert (DEFAULT_MIGRATIONS_DIR / "010_ai_deferred_queue.sql").is_file()


# ---------------------------------------------------------------------------
# 1. Pre-Migration Automatic DB Backups & Latest-5 Retention Policy
# ---------------------------------------------------------------------------
def test_v120_pre_migration_auto_backup_and_five_backup_retention(tmp_path: Path) -> None:
    # Set up a v1.1.0 database (migrations 001..007) inside portable_data/data/
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    for name in (
        "001_initial_schema.sql",
        "002_phase1_scan_and_quality.sql",
        "003_ocr_results.sql",
        "004_field_trace_enrichment.sql",
        "005_pending_excel_exports.sql",
        "006_scan_job_duration.sql",
        "007_v110_upgrades.sql",
    ):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, mig_dir / name)

    portable_data = tmp_path / "portable_data"
    db_path = portable_data / "data" / "pdf_doc_manager.db"
    backups_dir = portable_data / "backups"

    db_v110 = DatabaseManager(db_path=db_path, migrations_dir=mig_dir)
    try:
        assert db_v110.initialize() == ["001", "002", "003", "004", "005", "006", "007"]
        # Seed a watched folder + document before upgrading to 008
        with db_v110.transaction() as conn:
            conn.execute(
                "INSERT INTO watched_folders (path, display_name) VALUES (?, ?)",
                (str(tmp_path / "DuAn_CamLy"), "Dự án Cầu Cẩm Lý"),
            )
            conn.execute(
                """
                INSERT INTO documents (
                    folder_id, file_path, folder_path, relative_path,
                    file_name, file_size, mtime_ns, sha256, doc_number
                ) VALUES (1, 'C:/CamLy/cv01.pdf', 'C:/CamLy', 'cv01.pdf', 'cv01.pdf', 100, 1, 'hash1', '01/CV-BQLDA')
                """
            )
    finally:
        db_v110.close()

    # Copy migration 008 and upgrade -> must automatically create portable_data/backups/documents_pre_v1.2.0_*.db
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "008_project_notifications.sql",
        mig_dir / "008_project_notifications.sql",
    )
    db_v120 = DatabaseManager(db_path=db_path, migrations_dir=mig_dir)
    try:
        applied = db_v120.initialize()
        assert applied == ["008"]
        assert db_v120.migrator.last_backup_path is not None
        backup_file = db_v120.migrator.last_backup_path
        assert backup_file.parent == backups_dir
        assert backup_file.name.startswith(f"documents_pre_v{APP_VERSION}_")
        assert backup_file.suffix == ".db"
        assert backup_file.is_file()

        # Verify backup integrity & pre-migration data preserved inside backup snapshot
        chk = sqlite3.connect(str(backup_file))
        try:
            assert chk.execute("PRAGMA integrity_check;").fetchone()[0] == "ok"
            row = chk.execute("SELECT doc_number FROM documents WHERE id = 1").fetchone()
            assert row is not None and row[0] == "01/CV-BQLDA"
            # Backup snapshot was taken BEFORE 008 ran
            applied_in_bkp = {
                r[0] for r in chk.execute("SELECT version FROM schema_migrations").fetchall()
            }
            assert "008" not in applied_in_bkp
        finally:
            chk.close()

        # Verify existing folder backfilled project_name and default notification toggles = True
        fld = FolderRepository(db_v120).get_by_id(1)
        assert fld is not None
        assert fld.project_name == "Dự án Cầu Cẩm Lý"
        assert fld.notify_new_docs is True
        assert fld.notify_urgent is True
        assert fld.notify_overdue_sla is True

        # Create 6 more pre-migration backups -> retention MUST keep strictly latest 5
        created_paths = [backup_file]
        with db_v120.read_connection() as conn:
            for idx in range(6):
                time.sleep(0.005)
                b = create_pre_migration_backup(
                    conn,
                    backups_dir,
                    version_label=f"1.2.{idx + 1}",
                    max_backups=5,
                )
                created_paths.append(b)

        remaining = sorted(backups_dir.glob("documents_pre_v*.db"))
        assert len(remaining) == 5
        # The 2 oldest backups were pruned, latest 5 retained
        assert not created_paths[0].exists()
        assert not created_paths[1].exists()
        for newest in created_paths[2:]:
            assert newest.is_file()
    finally:
        db_v120.close()


# ---------------------------------------------------------------------------
# 2. Non-Destructive Update Extraction, Built-in GitHub Updater & LocalAppData Migration
# ---------------------------------------------------------------------------
def test_v120_updater_preserves_portable_data_and_checks_github_releases(
    tmp_path: Path,
    qtbot,
) -> None:
    assert parse_semver("v1.2.0") == (1, 2, 0)
    assert is_newer_version("v1.3.0", "1.2.0") is True
    assert is_newer_version("v1.2.0", "1.2.0") is False
    assert is_newer_version("v1.1.9", "1.2.0") is False

    assert is_protected_user_data_path("portable_data/config.json") is True
    assert is_protected_user_data_path("portable_data/data/pdf_doc_manager.db") is True
    assert is_protected_user_data_path("portable_data/playwright_profile/Default/Cookies") is True
    assert is_protected_user_data_path("_internal/PySide6/QtCore.dll") is False
    assert is_protected_user_data_path("PDFDocumentManager.exe") is False

    # Prepare an existing Portable app installation containing precious user data & API keys
    app_dir = tmp_path / "InstalledPortableApp"
    (app_dir / "_internal").mkdir(parents=True)
    (app_dir / "portable_data" / "data").mkdir(parents=True)
    (app_dir / "portable_data" / "playwright_profile").mkdir(parents=True)

    (app_dir / "PDFDocumentManager.exe").write_bytes(b"OLD_EXE_v110")
    (app_dir / "_internal" / "core.dll").write_bytes(b"OLD_DLL_v110")
    (app_dir / PORTABLE_FLAG_FILENAME).write_text("1", encoding="utf-8")

    user_cfg_path = app_dir / "portable_data" / "config.json"
    user_cfg_payload = {"ai": {"api_keys": ["AIzaSyUserSecretKey_KeepMeSafe_12345"]}}
    user_cfg_path.write_text(json.dumps(user_cfg_payload), encoding="utf-8")

    user_db_path = app_dir / "portable_data" / "data" / "pdf_doc_manager.db"
    user_db_path.write_bytes(b"USER_SCANNED_DOCS_SQLITE_BYTES")

    user_legacy_db = app_dir / "portable_data" / "documents.db"
    user_legacy_db.write_bytes(b"LEGACY_USER_DOCUMENTS_DB")

    user_pw_cookie = app_dir / "portable_data" / "playwright_profile" / "session.dat"
    user_pw_cookie.write_bytes(b"GOOGLE_AUTH_SESSION")

    # Build a simulated GitHub Release Portable ZIP (v1.3.0) that ALSO bundles a clean portable_data/
    release_zip = tmp_path / "PDF_Document_Manager_v1.3.0_Portable.zip"
    with zipfile.ZipFile(release_zip, "w") as zf:
        root = "PDF_Document_Manager_v1.3.0_Portable"
        zf.writestr(f"{root}/PDFDocumentManager.exe", b"NEW_EXE_v130")
        zf.writestr(f"{root}/_internal/core.dll", b"NEW_DLL_v130")
        zf.writestr(f"{root}/_internal/new_module.pyd", b"NEW_MODULE_v130")
        zf.writestr(f"{root}/portable.flag", "1")
        # Clean portable_data inside ZIP MUST be strictly skipped during update!
        zf.writestr(f"{root}/portable_data/config.json", '{"ai": {"api_keys": []}}')
        zf.writestr(f"{root}/portable_data/data/pdf_doc_manager.db", b"EMPTY_DB")
        zf.writestr(f"{root}/portable_data/documents.db", b"EMPTY_LEGACY_DB")
        zf.writestr(f"{root}/portable_data/playwright_profile/session.dat", b"WIPED")

    # 1. Direct extraction over app_dir updates binaries while leaving portable_data 100% untouched
    res_extract = extract_update_archive(release_zip, app_dir)
    assert res_extract.ok is True
    assert (app_dir / "PDFDocumentManager.exe").read_bytes() == b"NEW_EXE_v130"
    assert (app_dir / "_internal" / "core.dll").read_bytes() == b"NEW_DLL_v130"
    assert (app_dir / "_internal" / "new_module.pyd").read_bytes() == b"NEW_MODULE_v130"

    assert json.loads(user_cfg_path.read_text(encoding="utf-8")) == user_cfg_payload
    assert user_db_path.read_bytes() == b"USER_SCANNED_DOCS_SQLITE_BYTES"
    assert user_legacy_db.read_bytes() == b"LEGACY_USER_DOCUMENTS_DB"
    assert user_pw_cookie.read_bytes() == b"GOOGLE_AUTH_SESSION"
    assert any("portable_data/config.json" in s for s in res_extract.skipped_protected_files)

    # 2. GitHubUpdater API query + staging + restart script generation
    seen_urls: list[str] = []

    release_zip_sha256 = hashlib.sha256(release_zip.read_bytes()).hexdigest()

    def fake_get_json(url: str, headers: dict[str, str], timeout: int) -> tuple[int, dict[str, Any]]:
        seen_urls.append(url)
        return (
            200,
            {
                "tag_name": "v1.3.0",
                "name": "PDF Document Manager v1.3.0",
                "body": "Cập nhật tính năng mới",
                "html_url": "https://github.com/cuongqd85/PDF_Document_Manager/releases/tag/v1.3.0",
                "assets": [
                    {
                        "name": "PDF_Document_Manager_v1.3.0_Portable.zip",
                        "size": release_zip.stat().st_size,
                        "digest": f"sha256:{release_zip_sha256}",
                        "browser_download_url": "https://example.invalid/v1.3.0_Portable.zip",
                    }
                ],
            },
        )

    def fake_download(
        url: str,
        dest_path: Path,
        progress_cb: Any,
        timeout: int,
    ) -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(release_zip, dest_path)
        if progress_cb:
            sz = dest_path.stat().st_size
            progress_cb(sz, sz)
        return dest_path

    updater = GitHubUpdater(http_get_json=fake_get_json, download_fn=fake_download)
    check = updater.check_for_updates(current_version="1.2.0")
    assert seen_urls == [GITHUB_LATEST_RELEASE_URL]
    assert check.has_update is True
    assert check.latest_version == "1.3.0"
    assert check.release is not None
    assert check.release.portable_zip_name == "PDF_Document_Manager_v1.3.0_Portable.zip"

    # Stage update via AppUpdateDialog UI without launching detached cmd.exe
    dlg = AppUpdateDialog(
        updater=updater,
        current_version="1.2.0",
        app_dir=app_dir,
        auto_check=True,
        launch_helper=False,
    )
    qtbot.addWidget(dlg)
    qtbot.waitUntil(lambda: dlg.last_check_result is not None, timeout=5000)
    assert dlg.btn_download_apply.isEnabled() is True
    dlg.btn_download_apply.click()
    qtbot.waitUntil(lambda: dlg.last_apply_result is not None, timeout=5000)

    apply_res = dlg.last_apply_result
    assert apply_res is not None and apply_res.ok is True
    assert apply_res.staging_dir is not None
    assert not (apply_res.staging_dir / "portable_data").exists()
    assert apply_res.restart_script_path is not None and apply_res.restart_script_path.is_file()
    assert apply_res.ps_script_path is not None and apply_res.ps_script_path.is_file()
    assert apply_res.manifest_path is not None and apply_res.manifest_path.is_file()
    ps_text = apply_res.ps_script_path.read_text(encoding="ascii")
    manifest_json = json.loads(apply_res.manifest_path.read_text(encoding="ascii"))
    assert "'portable_data'" in ps_text
    assert manifest_json["exe_path"].endswith("PDFDocumentManager.exe")
    apply_res.restart_script_path.unlink(missing_ok=True)
    dlg.close()

    # Verify AboutDonateWidget exposes the 'Kiểm tra & Cập nhật phiên bản mới' button
    about = AboutDonateWidget(updater=updater)
    qtbot.addWidget(about)
    assert about.btn_check_update.text() == "Kiểm tra && Cập nhật phiên bản mới"
    about.close()


def test_v120_localappdata_storage_toggle_and_migration_survives_app_folder_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv("PDF_DOC_MANAGER_DATA_DIR", raising=False)
    monkeypatch.delenv("PDF_DOC_MANAGER_PORTABLE", raising=False)

    old_app_dir = tmp_path / "App_v110"
    old_app_dir.mkdir()
    (old_app_dir / PORTABLE_FLAG_FILENAME).write_text("1", encoding="utf-8")

    cfg = AppConfig.create(app_root=old_app_dir)
    assert cfg.portable_mode is True
    cfg.ai.api_keys = ["AIzaSyMigratedKey_ABC12345678901234567890"]
    cfg.save()
    (cfg.paths.base_dir / "playwright_profile").mkdir(parents=True, exist_ok=True)
    (cfg.paths.base_dir / "playwright_profile" / "state.txt").write_text("ok", encoding="utf-8")

    db = DatabaseManager(db_path=cfg.paths.db_path, config=cfg.database)
    try:
        db.initialize()
        fld_id = FolderRepository(db).add_folder(
            WatchedFolder(path=str(tmp_path / "ProjA"), project_name="Dự án A")
        )
        assert fld_id > 0

        mig_res = migrate_user_data_storage(
            cfg,
            to_local_appdata=True,
            db=db,
            app_root=old_app_dir,
        )
        assert mig_res.ok is True
        assert mig_res.integrity_ok is True
        expected_target = (fake_local_appdata / "PDF_Document_Manager").resolve()
        assert mig_res.target_dir == expected_target
        assert (expected_target / "config.json").is_file()
        assert (expected_target / "data" / cfg.paths.db_path.name).is_file()
        assert (expected_target / "playwright_profile" / "state.txt").read_text(encoding="utf-8") == "ok"
        assert read_storage_preference_mode() == "localappdata"
    finally:
        db.close()

    # Simulate replacing the entire Portable app folder with a fresh v1.2.0 Portable folder containing portable.flag
    new_app_dir = tmp_path / "App_v120_Fresh"
    new_app_dir.mkdir()
    (new_app_dir / PORTABLE_FLAG_FILENAME).write_text("1", encoding="utf-8")

    resolved_base, is_portable = resolve_default_base_dir(app_root=new_app_dir)
    assert is_portable is False
    assert resolved_base == (fake_local_appdata / "PDF_Document_Manager").resolve()

    loaded_after_replace = AppConfig.load(app_root=new_app_dir)
    assert loaded_after_replace.ai.api_keys == ["AIzaSyMigratedKey_ABC12345678901234567890"]


# ---------------------------------------------------------------------------
# 3. Per-Project / Per-Folder Scope & Dynamic Multi-View Filtering (No Rescan)
# ---------------------------------------------------------------------------
def _seed_two_projects_db(
    db: DatabaseManager,
    tmp_path: Path,
) -> tuple[int, int, list[int], list[int]]:
    dir_cam_ly = tmp_path / "DuAn_Cau_Cam_Ly"
    dir_cao_toc = tmp_path / "DuAn_Cao_Toc_BN"
    dir_cam_ly.mkdir(parents=True, exist_ok=True)
    dir_cao_toc.mkdir(parents=True, exist_ok=True)

    f_svc = FolderService(db)
    fld_cl = f_svc.add_folder(
        dir_cam_ly,
        project_name="Dự án Cầu Cẩm Lý",
        project_code="CCL",
        notify_new_docs=True,
        notify_urgent=True,
        notify_overdue_sla=True,
    )
    fld_ct = f_svc.add_folder(
        dir_cao_toc,
        project_name="Dự án Cao tốc Bắc Ninh",
        project_code="CTBN",
        notify_new_docs=True,
        notify_urgent=True,
        notify_overdue_sla=True,
    )
    assert fld_cl.id is not None and fld_ct.id is not None

    doc_repo = DocumentRepository(db)
    today = date.today()
    soon_iso = (today + timedelta(days=2)).isoformat()
    past_iso = (today - timedelta(days=3)).isoformat()

    cl_ids: list[int] = []
    for idx, (fname, num, urg, rstat, dl) in enumerate(
        [
            ("cl_hoatoc.pdf", "101/CV-CCL", "Hỏa tốc", REPLY_STATUS_PENDING, None),
            ("cl_sapdenhan.pdf", "102/CV-CCL", "Thường", REPLY_STATUS_PENDING, soon_iso),
            ("cl_thuong.pdf", "103/CV-CCL", "Thường", REPLY_STATUS_REPLIED, None),
        ],
        start=1,
    ):
        p = create_text_pdf(dir_cam_ly / fname, [[f"Cầu Cẩm Lý {num}"]])
        did = doc_repo.upsert_document(
            DocumentRecord(
                folder_id=fld_cl.id,
                file_path=str(p.resolve()),
                folder_path=str(dir_cam_ly.resolve()),
                relative_path=fname,
                file_name=fname,
                file_size=p.stat().st_size,
                mtime_ns=p.stat().st_mtime_ns,
                sha256=f"sha_cl_{idx}",
                file_sync_state=FileSyncState.READY,
                page_count=1,
                pdf_type=PdfType.TEXT,
                doc_number=num,
                issue_date="2026-11-20",
                doc_type="Công văn",
                summary=f"Văn bản Cầu Cẩm Lý #{idx}",
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
        )
        doc_repo.update_executive_summary(
            did,
            executive_summary=f"Tóm tắt {num}",
            key_requests_or_decisions="Triển khai ngay",
            deadlines_or_assignees=dl or "",
            urgency_level=urg,
            direction="Văn bản Đến",
            response_deadline=dl,
            reply_status=rstat,
        )
        cl_ids.append(did)

    ct_ids: list[int] = []
    for idx, (fname, num, urg, rstat, dl) in enumerate(
        [
            ("ct_quahan.pdf", "201/CV-CTBN", "Khẩn", REPLY_STATUS_OVERDUE, past_iso),
            ("ct_thuong.pdf", "202/CV-CTBN", "Thường", REPLY_STATUS_PENDING, None),
        ],
        start=1,
    ):
        p = create_text_pdf(dir_cao_toc / fname, [[f"Cao tốc Bắc Ninh {num}"]])
        did = doc_repo.upsert_document(
            DocumentRecord(
                folder_id=fld_ct.id,
                file_path=str(p.resolve()),
                folder_path=str(dir_cao_toc.resolve()),
                relative_path=fname,
                file_name=fname,
                file_size=p.stat().st_size,
                mtime_ns=p.stat().st_mtime_ns,
                sha256=f"sha_ct_{idx}",
                file_sync_state=FileSyncState.READY,
                page_count=1,
                pdf_type=PdfType.TEXT,
                doc_number=num,
                issue_date="2026-11-21",
                doc_type="Tờ trình",
                summary=f"Văn bản Cao tốc BN #{idx}",
                review_status=ReviewStatus.NEEDS_REVIEW,
            )
        )
        doc_repo.update_executive_summary(
            did,
            executive_summary=f"Tóm tắt {num}",
            key_requests_or_decisions="Báo cáo tiến độ",
            deadlines_or_assignees=dl or "",
            urgency_level=urg,
            direction="Văn bản Đến",
            response_deadline=dl,
            reply_status=rstat,
        )
        ct_ids.append(did)

    return fld_cl.id, fld_ct.id, cl_ids, ct_ids


def test_v120_per_project_scope_selector_filters_all_four_views_without_rescan(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    fld_cl_id, fld_ct_id, cl_ids, ct_ids = _seed_two_projects_db(initialized_db, tmp_path)

    # Verify default project_name falls back cleanly to folder base name when unspecified
    auto_dir = tmp_path / "DuAn_MacDinh_Folder"
    auto_dir.mkdir()
    auto_fld = FolderService(initialized_db).add_folder(auto_dir)
    assert auto_fld.project_name == "DuAn_MacDinh_Folder"

    cfg = AppConfig.create(base_dir=tmp_path / "ui_scope_cfg", portable=False)
    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # Initially "Tất cả dự án" -> 5 total docs on Dashboard
    assert win.active_folder_scope_id() is None
    assert win.dashboard_view.card_total.lbl_value.text() == "5"

    # Switch top-bar Project/Folder selector to "Dự án Cầu Cẩm Lý" -> 3 docs across all 4 views!
    idx_cl = win.cmb_project_scope.findData(fld_cl_id)
    assert idx_cl > 0
    win.cmb_project_scope.setCurrentIndex(idx_cl)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.active_folder_scope_id() == fld_cl_id
    assert win.dashboard_view.card_total.lbl_value.text() == "3"

    # DocumentsView dynamically filtered to 3 docs of Cầu Cẩm Lý
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.documents_view.model.rowCount() == 3
    shown_doc_ids = {
        win.documents_view.model.document_at(r).id
        for r in range(win.documents_view.model.rowCount())
    }
    assert shown_doc_ids == set(cl_ids)

    # ReviewView dynamically filtered to 3 docs of Cầu Cẩm Lý
    win.navigate_to(MainWindow.IDX_REVIEW)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.review_view.list_queue.count() == 3
    assert {d.id for d in win.review_view._queue} == set(cl_ids)

    # RenameView dynamically filtered to 3 docs of Cầu Cẩm Lý
    win.navigate_to(MainWindow.IDX_RENAME)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.rename_view.tbl_files.rowCount() == 3
    assert {d.id for d in win.rename_view._documents} == set(cl_ids)

    # Switch to "Dự án Cao tốc Bắc Ninh" while on RenameView -> instant switch to 2 docs!
    idx_ct = win.cmb_project_scope.findData(fld_ct_id)
    assert idx_ct > 0
    win.cmb_project_scope.setCurrentIndex(idx_ct)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.rename_view.tbl_files.rowCount() == 2
    assert {d.id for d in win.rename_view._documents} == set(ct_ids)

    # SettingsView exposes 1-click LocalAppData toggle & GitHub Update button
    assert win.settings_view.btn_check_update.text() == "Kiểm tra && Cập nhật phiên bản mới"
    assert "LOCALAPPDATA" in win.settings_view.chk_use_local_appdata.text()

    win.close()


# ---------------------------------------------------------------------------
# 4. Per-Project Grouped Notifications, Toggles, Tray Toasts & Drawer Click-Through
# ---------------------------------------------------------------------------
def test_v120_grouped_project_notifications_toggles_tray_and_drawer_click_through(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fld_cl_id, fld_ct_id, cl_ids, ct_ids = _seed_two_projects_db(initialized_db, tmp_path)

    # 1. Mixed batch across TWO projects produces TWO strictly separated project notifications (never merged)
    alerts = build_project_notifications(initialized_db, cl_ids + ct_ids)
    assert len(alerts) == 2
    by_fid = {a.folder_id: a for a in alerts}

    cl_alert = by_fid[fld_cl_id]
    assert cl_alert.new_docs_count == 3
    assert cl_alert.hoa_toc_count == 1
    assert cl_alert.due_soon_count == 1
    assert (
        cl_alert.format_toast_message()
        == "[Dự án Cầu Cẩm Lý] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)"
    )

    ct_alert = by_fid[fld_ct_id]
    assert ct_alert.new_docs_count == 2
    assert ct_alert.urgent_count == 1
    assert ct_alert.overdue_count == 1
    assert (
        ct_alert.format_toast_message()
        == "[Dự án Cao tốc Bắc Ninh] +2 văn bản mới (1 Khẩn, 1 quá hạn)"
    )

    # 2. Per-folder notification toggles strictly gate notifications
    FolderService(initialized_db).update_folder_project_settings(
        fld_ct_id,
        project_name="Dự án Cao tốc Bắc Ninh",
        project_code="CTBN",
        notify_new_docs=False,
        notify_urgent=False,
        notify_overdue_sla=False,
    )
    gated_alerts = build_project_notifications(initialized_db, cl_ids + ct_ids)
    assert [a.folder_id for a in gated_alerts] == [fld_cl_id]

    # Re-enable ONLY overdue_sla for Cao tốc Bắc Ninh -> SLA scanner catches only its overdue item
    FolderService(initialized_db).update_folder_project_settings(
        fld_ct_id,
        project_name="Dự án Cao tốc Bắc Ninh",
        project_code="CTBN",
        notify_new_docs=False,
        notify_urgent=False,
        notify_overdue_sla=True,
    )
    sla_alerts = scan_overdue_sla_notifications(initialized_db)
    sla_by_fid = {a.folder_id: a for a in sla_alerts}
    assert fld_ct_id in sla_by_fid and sla_by_fid[fld_ct_id].overdue_count == 1
    assert fld_cl_id in sla_by_fid and sla_by_fid[fld_cl_id].due_soon_count == 1

    # 3. MainWindow receives separate System Tray toasts + populates 'Trung tâm Thông báo theo Dự án' drawer
    cfg = AppConfig.create(base_dir=tmp_path / "notif_ui_cfg", portable=False)
    notif_svc = NotificationService(beep_fn=lambda: None)
    win = MainWindow(initialized_db, cfg, notification_service=notif_svc)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    tray_toasts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        win,
        "notify_tray",
        lambda title, msg, duration_ms=4000: tray_toasts.append((title, msg)),
    )

    notif_svc.notify_project_alerts(alerts, db=initialized_db)
    qtbot.waitUntil(lambda: len(tray_toasts) == 2, timeout=5000)

    # Separate per-project toasts emitted (v1.4.9: first line = summary, next lines = document details)
    toast_texts = [msg.split("\n", 1)[0] for _, msg in tray_toasts]
    assert all("📄 " in msg for _, msg in tray_toasts)
    assert "[Dự án Cầu Cẩm Lý] +3 văn bản mới (1 Hỏa tốc, 1 sắp đến hạn)" in toast_texts
    assert "[Dự án Cao tốc Bắc Ninh] +2 văn bản mới (1 Khẩn, 1 quá hạn)" in toast_texts

    # In-app notification center drawer grouped strictly by project with unread badge = 2
    assert win.notification_drawer.unread_count() == 2
    assert "(2)" in win.btn_notification_center.text()
    grouped = win.notification_drawer.get_grouped_notifications()
    assert set(grouped.keys()) == {fld_cl_id, fld_ct_id}
    assert win.notification_drawer.tree.topLevelItemCount() == 2

    # Toggle drawer open & click Cầu Cẩm Lý notification -> filters app directly to Cầu Cẩm Lý!
    win.btn_notification_center.click()
    assert win.notification_drawer.isVisible() is True

    win.open_project_notification(cl_alert)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.active_folder_scope_id() == fld_cl_id
    assert win.stack.currentIndex() == MainWindow.IDX_DOCUMENTS
    assert win.documents_view.model.rowCount() == 3
    assert win.notification_drawer.unread_count() == 1

    # Clicking an overdue SLA notification opens ReviewView filtered directly to Cao tốc BN overdue docs!
    overdue_only_alert = ProjectNotificationItem(
        folder_id=fld_ct_id,
        project_name="Dự án Cao tốc Bắc Ninh",
        project_code="CTBN",
        new_docs_count=0,
        overdue_count=1,
        overdue_doc_ids=[ct_ids[0]],
        document_ids=[ct_ids[0]],
        category="OVERDUE_SLA",
    )
    win.open_project_notification(overdue_only_alert)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert win.active_folder_scope_id() == fld_ct_id
    assert win.stack.currentIndex() == MainWindow.IDX_REVIEW
    assert win.review_view.list_queue.count() == 1
    assert win.review_view._queue[0].id == ct_ids[0]

    win.close()
