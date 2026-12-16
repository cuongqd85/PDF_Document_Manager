"""Comprehensive unit & Qt UI tests for PDF Document Manager v1.3.0:
1. Pre-migration automatic SQLite backup (`portable_data/backups/`) before 009 & 010 migrations.
2. Smart Project Folder Tree Generator (9 standard folders), generic fictional presets (`DA-CAU-SH`,
   `CT-BAC-NAM`, `KDT-MOI`), editable routing rules, keyword/prefix/AI matching, confidence threshold
   (default 0.80), auto-filing, and 1-click Undo Move.
3. Offline AI Deferred Queue (`010_ai_deferred_queue.sql`): default `DEFER_AI` policy indexes lightweight
   SQLite record (`ai_status='PENDING_AI'`), strictly defers auto-rename & auto-filing while offline,
   allows manual requeue of OCR-only/failed records, and auto-drains on network recovery via
   `NetworkRecoveryWatcher` with SQLite/summary/reference updates, deferred auto-filing, and per-project
   System Tray notifications.
4. Strict Privacy Sanitization check across public docs, scripts, presets, and captured screenshots.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_watcher_service import FolderWatcherService
from pdf_doc_manager.application.network_watcher import (
    AiPendingQueueManager,
    NetworkQueueStatusSnapshot,
    NetworkRecoveryWatcher,
)
from pdf_doc_manager.application.notification_service import (
    NotificationService,
    ProjectNotificationItem,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import RENAME_MODE_AUTO, AiConfig, AppConfig
from pdf_doc_manager.constants import (
    AI_STATUS_COMPLETED,
    AI_STATUS_OCR_FALLBACK,
    AI_STATUS_PENDING,
    APP_VERSION,
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    OFFLINE_POLICY_DEFER_AI,
    OFFLINE_POLICY_IMMEDIATE_OCR,
    SMART_PROJECT_SUBFOLDERS,
)
from pdf_doc_manager.core.project_organizer import (
    GENERIC_PROJECT_PRESETS,
    ProjectOrganizerService,
    SubfolderRoutingRule,
)
from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.migrator import DEFAULT_MIGRATIONS_DIR
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.rename_view import RenameView
from pdf_doc_manager.ui.views.settings_view import SettingsView
from pdf_doc_manager.ui.widgets.project_tree_manager import ProjectTreeWizardDialog
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _fake_gemini_json_body(payload: dict[str, object]) -> str:
    return json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]
                    }
                }
            ]
        },
        ensure_ascii=False,
    )


# ---------------------------------------------------------------------------
# 1. Version metadata & Pre-Migration Auto-Backup before 009 & 010
# ---------------------------------------------------------------------------
def test_v130_version_metadata_and_pre_migration_backup_before_009_010(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parsed = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert APP_VERSION == parsed["project"]["version"]
    assert tuple(int(p) for p in APP_VERSION.split(".")) >= (1, 4, 19)
    assert (DEFAULT_MIGRATIONS_DIR / "009_smart_project_filing.sql").is_file()
    assert (DEFAULT_MIGRATIONS_DIR / "010_ai_deferred_queue.sql").is_file()

    # Build a v1.2.0 DB (migrations 001..008) in portable_data/data/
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
        "008_project_notifications.sql",
    ):
        shutil.copy2(DEFAULT_MIGRATIONS_DIR / name, mig_dir / name)

    portable_data = tmp_path / "portable_data"
    db_path = portable_data / "data" / "pdf_doc_manager.db"
    backups_dir = portable_data / "backups"

    db_old = DatabaseManager(db_path=db_path, migrations_dir=mig_dir)
    try:
        assert db_old.initialize() == ["001", "002", "003", "004", "005", "006", "007", "008"]
        with db_old.transaction() as conn:
            conn.execute(
                "INSERT INTO watched_folders (path, display_name, project_name, project_code) VALUES (?, ?, ?, ?)",
                (str(tmp_path / "DA_CAU_SH"), "Dự án Cầu Sông Hồng", "Dự án Cầu Sông Hồng", "DA-CAU-SH"),
            )
    finally:
        db_old.close()

    assert not list(backups_dir.glob("documents_pre_v*.db"))

    # Add 009 & 010 and initialize -> automatic pre-migration backup MUST run first
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "009_smart_project_filing.sql",
        mig_dir / "009_smart_project_filing.sql",
    )
    shutil.copy2(
        DEFAULT_MIGRATIONS_DIR / "010_ai_deferred_queue.sql",
        mig_dir / "010_ai_deferred_queue.sql",
    )

    db_new = DatabaseManager(db_path=db_path, migrations_dir=mig_dir)
    try:
        applied = db_new.initialize()
        assert applied == ["009", "010"]
        backups = list(backups_dir.glob(f"documents_pre_v{APP_VERSION}_*.db"))
        assert len(backups) == 1
        assert backups[0].stat().st_size > 0

        tables = set(db_new.list_tables())
        assert {"project_filing_rules", "smart_filing_history", "ai_pending_queue"}.issubset(tables)
        with db_new.read_connection() as conn:
            doc_cols = {r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()}
            proj_cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
        assert "ai_status" in doc_cols
        assert {"keywords_json", "contract_prefixes_json", "root_archive_folder"}.issubset(proj_cols)
    finally:
        db_new.close()


# ---------------------------------------------------------------------------
# 2. Smart Project 9-Folder Tree, Generic Presets, Editable Rules & Live Counts
# ---------------------------------------------------------------------------
def test_v130_smart_project_tree_generation_presets_rules_and_counts(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    organizer = ProjectOrganizerService(initialized_db)

    # Generic sample presets must include DA-CAU-SH, CT-BAC-NAM, KDT-MOI
    preset_codes = [p.code for p in GENERIC_PROJECT_PRESETS]
    assert preset_codes == ["DA-CAU-SH", "CT-BAC-NAM", "KDT-MOI"]

    root_dir = tmp_path / "Archive_CauSongHong"
    proj = organizer.setup_project_profile(
        code="DA-CAU-SH",
        name="Dự án Cầu Sông Hồng",
        root_archive_folder=root_dir,
        keywords=["Cầu Sông Hồng", "Ban QLDA Hạ tầng Giao thông Mẫu"],
        contract_prefixes=["XL-01", "TV-01"],
        auto_filing_enabled=True,
        confidence_threshold=DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
        create_folders=True,
    )
    assert proj.id is not None
    assert len(SMART_PROJECT_SUBFOLDERS) == 9
    for sub in SMART_PROJECT_SUBFOLDERS:
        assert (root_dir / sub).is_dir()

    # Drop 2 PDFs into subfolder 03 and 1 PDF into subfolder 07 -> live counts accurate
    create_text_pdf(root_dir / "03_Dau_thau_Hop_dong" / "hd_xl01.pdf", [["Hop dong XL-01"]])
    create_text_pdf(root_dir / "03_Dau_thau_Hop_dong" / "plhd_xl01.pdf", [["Phu luc XL-01"]])
    create_text_pdf(root_dir / "07_Thanh_quyet_toan_Giai_ngan" / "tt_dot1.pdf", [["Thanh toan"]])

    counts = organizer.get_project_subfolder_counts(proj.id)
    assert counts["03_Dau_thau_Hop_dong"] == 2
    assert counts["07_Thanh_quyet_toan_Giai_ngan"] == 1
    assert counts["00_Inbox_Cho_phan_loai"] == 0

    # Editable routing rules: add custom keyword 'đặc thù cầu dây văng' to 02_Thiet_ke_Du_toan_Tham_dinh
    rules = organizer.list_routing_rules(proj.id)
    assert len(rules) == 9
    rule_02 = next(r for r in rules if r.subfolder_name == "02_Thiet_ke_Du_toan_Tham_dinh")
    rule_02.keywords.append("cầu dây văng đặc thù")
    organizer.save_routing_rule(rule_02)

    reloaded_02 = next(
        r
        for r in organizer.list_routing_rules(proj.id)
        if r.subfolder_name == "02_Thiet_ke_Du_toan_Tham_dinh"
    )
    assert "cầu dây văng đặc thù" in reloaded_02.keywords


# ---------------------------------------------------------------------------
# 3. Keyword/Prefix/AI Project Matching, Threshold & 1-Click Undo Move
# ---------------------------------------------------------------------------
def test_v130_keyword_prefix_ai_matching_confidence_and_undo_move(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    organizer = ProjectOrganizerService(initialized_db)
    archive_root = tmp_path / "Kho_DA_CAU_SH"
    proj = organizer.setup_project_profile(
        code="DA-CAU-SH",
        name="Dự án Cầu Sông Hồng",
        root_archive_folder=archive_root,
        keywords=["Cầu Sông Hồng", "DA-CAU-SH"],
        contract_prefixes=["XL-01", "SH-"],
        auto_filing_enabled=True,
        confidence_threshold=0.80,
        create_folders=True,
    )
    assert proj.id is not None

    inbox_dir = tmp_path / "Inbox"
    inbox_dir.mkdir()
    src_pdf = create_text_pdf(
        inbox_dir / "scan_raw_001.pdf",
        [
            [
                "BAN QLDA HA TANG GIAO THONG MAU",
                "So: 215/XL-01-TC",
                "Ha Noi, ngay 02 thang 06 nam 2026",
                "CONG VAN V/v de nghi thanh toan khoi luong hoan thanh Goi thau XL-01 Du an Cau Song Hong",
            ]
        ],
    )
    ScanService(initialized_db).scan_folder_path(inbox_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(src_pdf.resolve()))
    assert doc is not None and doc.id is not None

    # Populate clean extracted metadata
    doc.doc_number = "215/XL-01-TC"
    doc.issue_date = "2026-06-02"
    doc.doc_type = "Công văn"
    doc.issuer_name = "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU"
    doc.summary = "V/v đề nghị thanh toán khối lượng hoàn thành Gói thầu XL-01 Dự án Cầu Sông Hồng"
    doc.document_group = "Tài chính/Thanh toán"
    doc.overall_confidence = 0.95
    doc.ai_status = AI_STATUS_COMPLETED
    doc_repo.upsert_document(doc, pages=None)

    # Auto-file with default confidence threshold 0.80
    outcome = organizer.auto_file_document(
        doc.id,
        auto_rename=True,
        confidence_threshold=0.80,
    )
    assert outcome.status == "FILED"
    assert outcome.project_code == "DA-CAU-SH"
    assert outcome.subfolder_name == "07_Thanh_quyet_toan_Giai_ngan"
    assert outcome.confidence >= 0.80
    assert outcome.dest_path is not None and outcome.dest_path.is_file()
    assert not src_pdf.exists()
    assert outcome.dest_path.parent == (archive_root / "07_Thanh_quyet_toan_Giai_ngan").resolve()
    assert outcome.dest_path.name.startswith("260602_CV_215-XL-01-TC_")
    assert outcome.history_id is not None

    # Verify SQLite & FTS5 reflect moved path
    moved_doc = doc_repo.get_by_id(doc.id)
    assert moved_doc is not None
    assert Path(moved_doc.file_path).resolve() == outcome.dest_path.resolve()
    assert moved_doc.project_id == proj.id

    # Low-confidence decision routes safely to 00_Inbox_Cho_phan_loai
    low_doc_pdf = create_text_pdf(inbox_dir / "unknown_scan.pdf", [["Tai lieu chung"]])
    ScanService(initialized_db).scan_folder_path(inbox_dir)
    low_doc = doc_repo.get_by_path(str(low_doc_pdf.resolve()))
    assert low_doc is not None
    low_decision = organizer.match_project_and_subfolder(
        low_doc,
        full_text="Nội dung ngắn không rõ dự án",
        confidence_threshold=0.80,
    )
    assert low_decision.subfolder_name == "00_Inbox_Cho_phan_loai"
    assert low_decision.routed_to_inbox is True

    # 1-click Undo Move restores original file & SQLite path
    undo_res = organizer.undo_move(outcome.history_id)
    assert undo_res.ok is True
    assert src_pdf.is_file()
    assert not outcome.dest_path.exists()
    restored_doc = doc_repo.get_by_id(doc.id)
    assert restored_doc is not None
    assert Path(restored_doc.file_path).resolve() == src_pdf.resolve()
    assert restored_doc.file_name == "scan_raw_001.pdf"

    # Second undo on same history_id is safely rejected
    undo_again = organizer.undo_move(outcome.history_id)
    assert undo_again.ok is False


# ---------------------------------------------------------------------------
# 4. Offline AI Deferred Queue (DEFER_AI): Defers Rename & Auto-Filing Safely
# ---------------------------------------------------------------------------
def test_v130_offline_ai_deferred_queue_prevents_premature_rename_and_filing(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "app_data", portable=True)
    cfg.ai.enabled = True
    cfg.ai.api_keys = ["AIzaSy_TEST_KEY_OFFLINE_ONLY"]
    cfg.ai.offline_policy = OFFLINE_POLICY_DEFER_AI
    cfg.auto_rename.set_mode(RENAME_MODE_AUTO)
    cfg.smart_filing.auto_filing_enabled = True
    cfg.smart_filing.confidence_threshold = 0.80

    organizer = ProjectOrganizerService(initialized_db)
    archive_root = tmp_path / "Kho_CauSongHong"
    organizer.setup_project_profile(
        code="DA-CAU-SH",
        name="Dự án Cầu Sông Hồng",
        root_archive_folder=archive_root,
        keywords=["Cầu Sông Hồng", "DA-CAU-SH"],
        contract_prefixes=["XL-01"],
        auto_filing_enabled=True,
        create_folders=True,
    )

    inbox_dir = tmp_path / "Downloads_Inbox"
    inbox_dir.mkdir()
    scan_pdf = create_image_only_pdf(inbox_dir / "scan_chua_doi_ten_01.pdf", page_count=2)

    def offline_http(url: str, headers: dict, payload: dict, timeout: int):
        return 503, '{"error": "Network unreachable"}'

    def offline_client_factory(ai_cfg: AiConfig) -> GeminiVisionClient:
        return GeminiVisionClient(
            ai_cfg,
            http_post=offline_http,
            max_429_retries=0,
            sleep_fn=lambda _s: None,
        )

    notif = NotificationService(beep_fn=lambda: None)
    watcher = FolderWatcherService(
        initialized_db,
        cfg,
        notification_service=notif,
        ai_client_factory=offline_client_factory,
    )

    evt = watcher.process_inbox_file(scan_pdf)
    assert evt is not None
    assert evt.deferred_pending_ai is True
    assert evt.renamed is False
    # Original file MUST stay untouched in place (never prematurely renamed/moved!)
    assert scan_pdf.is_file()
    assert evt.final_path.resolve() == scan_pdf.resolve()

    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(scan_pdf.resolve()))
    assert doc is not None and doc.id is not None
    assert doc.ai_status == AI_STATUS_PENDING
    assert doc.page_count == 2

    q_mgr = AiPendingQueueManager(initialized_db)
    assert q_mgr.pending_count() == 1
    pending_items = q_mgr.list_pending()
    assert pending_items[0].document_id == doc.id
    assert pending_items[0].defer_auto_rename is True
    assert pending_items[0].defer_auto_filing is True

    # Organizer also strictly blocks filing while ai_status == PENDING_AI
    blocked = organizer.auto_file_document(doc.id, auto_rename=True)
    assert blocked.status == "DEFERRED_PENDING_AI"
    assert scan_pdf.is_file()


# ---------------------------------------------------------------------------
# 5. NetworkRecoveryWatcher: Auto-Drain on Recovery, Auto-Filing & Per-Project Tray Alert
# ---------------------------------------------------------------------------
def test_v130_network_recovery_watcher_drains_queue_files_and_notifies_per_project(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "app_data_rec", portable=True)
    cfg.ai.enabled = True
    cfg.ai.api_keys = ["AIzaSy_TEST_KEY_RECOVERY"]
    cfg.ai.offline_policy = OFFLINE_POLICY_DEFER_AI
    cfg.smart_filing.auto_filing_enabled = True
    cfg.smart_filing.confidence_threshold = 0.80

    organizer = ProjectOrganizerService(initialized_db)
    archive_root = tmp_path / "Kho_DA_CAU_SH"
    proj = organizer.setup_project_profile(
        code="DA-CAU-SH",
        name="Dự án Cầu Sông Hồng",
        root_archive_folder=archive_root,
        keywords=["Cầu Sông Hồng", "Ban QLDA Hạ tầng Giao thông Mẫu"],
        contract_prefixes=["XL-01"],
        auto_filing_enabled=True,
        create_folders=True,
    )
    assert proj.id is not None

    inbox_dir = tmp_path / "Inbox_Rec"
    inbox_dir.mkdir()
    FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(
            path=str(inbox_dir),
            display_name="Dự án Cầu Sông Hồng",
            project_name="Dự án Cầu Sông Hồng",
            project_code="DA-CAU-SH",
            notify_new_docs=True,
        )
    )
    pdf_a = create_image_only_pdf(inbox_dir / "pending_scan_xl01.pdf", page_count=2)
    ScanService(initialized_db).scan_folder_path(inbox_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_a.resolve()))
    assert doc is not None and doc.id is not None

    # Enqueue while offline
    q_mgr = AiPendingQueueManager(initialized_db)
    q_mgr.enqueue_document(
        doc.id,
        reason="OFFLINE",
        defer_auto_rename=True,
        defer_auto_filing=True,
    )
    assert q_mgr.pending_count() == 1

    # Mock network state: starts offline, then recovers
    net_state = {"online": False}

    def fake_tcp(_host: str, _port: int, _timeout: float) -> bool:
        return net_state["online"]

    def fake_gemini_probe(_cfg: AiConfig) -> tuple[bool, str]:
        return (net_state["online"], "OK" if net_state["online"] else "Offline")

    def recovered_http(url: str, headers: dict, payload: dict, timeout: int):
        return 200, _fake_gemini_json_body(
            {
                "is_administrative_document": True,
                "doc_number": "308/XL-01-TC",
                "issue_date": "2026-06-12",
                "issue_date_raw": "ngày 12 tháng 06 năm 2026",
                "doc_type": "Công văn",
                "issuer_name": "BAN QLDA HẠ TẦNG GIAO THÔNG MẪU",
                "signer_name": "Nguyễn Văn Minh",
                "signer_title": "GIÁM ĐỐC",
                "summary": "V/v đề nghị thanh toán đợt 3 Gói thầu XL-01 Dự án Cầu Sông Hồng (Căn cứ 452/QĐ-UBND)",
                "recipients_to": "Kho bạc Nhà nước khu vực Mẫu; Công ty CP Xây dựng An Bình",
                "document_group": "Tài chính/Thanh toán",
            }
        )

    def recovered_client_factory(ai_cfg: AiConfig) -> GeminiVisionClient:
        return GeminiVisionClient(
            ai_cfg,
            http_post=recovered_http,
            max_429_retries=0,
            sleep_fn=lambda _s: None,
        )

    emitted_alerts: list[ProjectNotificationItem] = []
    notif = NotificationService(beep_fn=lambda: None)
    notif.project_notifications_emitted.connect(emitted_alerts.extend)

    net_watcher = NetworkRecoveryWatcher(
        initialized_db,
        cfg,
        poll_interval_seconds=30.0,
        tcp_probe_fn=fake_tcp,
        gemini_probe_fn=fake_gemini_probe,
        ai_client_factory=recovered_client_factory,
        notification_service=notif,
        enable_executive_summary=False,
    )

    # 1) Poll while offline -> stays queued, file untouched
    res_off = net_watcher.poll_once()
    assert res_off is not None and res_off.skipped_offline is True
    assert q_mgr.pending_count() == 1
    assert pdf_a.is_file()
    assert "Mất mạng — Đang chờ AI: 1 văn bản" in net_watcher.get_status_snapshot().format_pill_text()

    # 2) Network recovers -> auto-drain runs AI, updates metadata, auto-renames & files, emits per-project Tray alert!
    net_state["online"] = True
    res_on = net_watcher.poll_once()
    assert res_on is not None and res_on.skipped_offline is False
    assert doc.id in res_on.succeeded_ids
    assert doc.id in res_on.auto_filed_ids
    assert q_mgr.pending_count() == 0

    updated = doc_repo.get_by_id(doc.id)
    assert updated is not None
    assert updated.ai_status == AI_STATUS_COMPLETED
    assert updated.doc_number == "308/XL-01-TC"
    assert updated.project_id == proj.id
    final_path = Path(updated.file_path)
    assert final_path.is_file()
    assert final_path.parent == (archive_root / "07_Thanh_quyet_toan_Giai_ngan").resolve()
    assert final_path.name.startswith("260612_CV_308-XL-01-TC_")
    assert not pdf_a.exists()

    # Verify per-project notification emitted
    assert len(emitted_alerts) >= 1
    assert emitted_alerts[0].project_name == "Dự án Cầu Sông Hồng"
    assert doc.id in emitted_alerts[0].document_ids


# ---------------------------------------------------------------------------
# 6. Qt UI: Settings Policy, Project Tree Wizard, Rename Panel & Requeue AI Button + Live Pill
# ---------------------------------------------------------------------------
def test_v130_manual_requeue_ocr_fallback_and_qt_ui_controls(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    cfg = AppConfig.create(base_dir=tmp_path / "qt_v130", portable=True)
    cfg.ai.api_keys = ["AIzaSy_TEST_UI_KEY"]
    cfg.ensure_directories()
    cfg.save()

    # A) SettingsView offline policy defaults to DEFER_AI & persists changes
    settings_svc = SettingsService(initialized_db, cfg)
    s_view = SettingsView(settings_svc)
    qtbot.addWidget(s_view)
    assert s_view.cmb_offline_policy.currentData() == OFFLINE_POLICY_DEFER_AI
    assert s_view.slider_smart_confidence.value() == 80

    idx_ocr = s_view.cmb_offline_policy.findData(OFFLINE_POLICY_IMMEDIATE_OCR)
    assert idx_ocr >= 0
    s_view.cmb_offline_policy.setCurrentIndex(idx_ocr)
    s_view.chk_smart_auto_filing.setChecked(True)
    s_view.slider_smart_confidence.setValue(85)
    s_view._save_settings()
    assert cfg.ai.offline_policy == OFFLINE_POLICY_IMMEDIATE_OCR
    assert cfg.smart_filing.auto_filing_enabled is True
    assert cfg.smart_filing.confidence_threshold == 0.85

    # B) ProjectTreeWizardDialog preset + 1-click 9-folder generation
    organizer = ProjectOrganizerService(initialized_db)
    wiz = ProjectTreeWizardDialog(organizer)
    qtbot.addWidget(wiz)
    wiz.preset_buttons["DA-CAU-SH"].click()
    assert wiz.txt_code.text() == "DA-CAU-SH"
    assert wiz.txt_name.text() == "Dự án Cầu Sông Hồng"
    arch_dir = tmp_path / "Wizard_Archive_SH"
    wiz.txt_root_dir.setText(str(arch_dir))
    created_proj = wiz.save_and_generate_tree(silent=True)
    assert created_proj is not None and created_proj.id is not None
    assert all((arch_dir / sub).is_dir() for sub in SMART_PROJECT_SUBFOLDERS)

    # C) RenameView SmartProjectFilingPanel shows live 9 subfolders
    r_view = RenameView(DocumentService(initialized_db), settings_svc)
    qtbot.addWidget(r_view)
    r_view.smart_filing_panel.reload()
    assert r_view.smart_filing_panel.tbl_folder_tree.rowCount() == 9

    # D) MainWindow + DocumentsView: select OCR_FALLBACK record [✓] -> click 'Đẩy vào hàng đợi chạy lại AI'
    docs_dir = tmp_path / "UiDocs"
    docs_dir.mkdir()
    pdf_ocr = create_text_pdf(docs_dir / "ocr_only_doc.pdf", [["Cong van mau XL-01"]])
    ScanService(initialized_db).scan_folder_path(docs_dir)
    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(pdf_ocr.resolve()))
    assert doc is not None and doc.id is not None
    doc_repo.update_ai_status(doc.id, AI_STATUS_OCR_FALLBACK)

    notif = NotificationService(beep_fn=lambda: None)
    win = MainWindow(initialized_db, cfg, notification_service=notif)
    win.network_watcher.stop()
    qtbot.addWidget(win)
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    win.documents_view.model.set_document_checked(doc.id, True)
    win.documents_view.btn_requeue_ai.click()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    assert win.network_watcher.queue_manager.pending_count() == 1
    assert doc_repo.get_by_id(doc.id).ai_status == AI_STATUS_PENDING  # type: ignore[union-attr]

    # Live status pill & manual drain button visible
    win.apply_ai_queue_status(
        NetworkQueueStatusSnapshot(
            is_offline=True,
            gemini_ready=False,
            pending_count=1,
            is_draining=False,
        )
    )
    assert "Mất mạng — Đang chờ AI: 1 văn bản" in win.lbl_ai_queue_pill.text()
    assert not win.lbl_ai_queue_pill.isHidden()
    assert not win.btn_drain_ai_queue.isHidden()
    assert win.btn_drain_ai_queue.isEnabled()
    win.close()


# ---------------------------------------------------------------------------
# 7. Strict Privacy Sanitization Audit on Public Docs, Scripts, Presets & Screenshots
# ---------------------------------------------------------------------------
def test_v130_privacy_sanitization_audit_on_public_docs_and_screenshots() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    forbidden_re = re.compile(
        r"Cẩm Lý|Cam Ly|CamLy|Bắc Ninh|Bac Ninh|Đường sắt|Duong sat|BQLDAĐS|BQLDADS|"
        r"Lào Cai|Lao Cai|Hải Phòng|Hai Phong|Mr Cuong|Hữu Tín|1-0zH6mEwub",
        re.IGNORECASE,
    )

    public_files = [
        repo_root / "README.md",
        repo_root / "docs" / "Huong_dan_su_dung.html",
        repo_root / "scripts" / "capture_screenshots.py",
        repo_root / "scripts" / "build_html_guide.py",
        repo_root / "scripts" / "publish_github_release.py",
    ]
    for path in public_files:
        assert path.is_file(), f"Missing public file: {path}"
        content = path.read_text(encoding="utf-8")
        # Strip base64 PNG payloads before scanning HTML text
        text_only = re.sub(r"data:image/png;base64,[A-Za-z0-9+/=]+", "", content)
        match = forbidden_re.search(text_only)
        assert match is None, f"Privacy violation ({match.group(0)!r}) detected in {path.name}!"

    # Presets must also be strictly neutral fictional infrastructure examples
    for preset in GENERIC_PROJECT_PRESETS:
        blob = " ".join([preset.code, preset.name, preset.description, *preset.keywords, *preset.contract_prefixes])
        assert forbidden_re.search(blob) is None, f"Real-world identifier leaked into preset {preset.code}"

    # Verify all 5 sanitized screenshots exist at 1280x800 and are embedded in HTML guide
    ss_dir = repo_root / "docs" / "screenshots"
    for fname in (
        "01_main_documents.png",
        "02_scan_and_watcher.png",
        "03_review_split_view.png",
        "04_rename_preview.png",
        "05_settings_multikey.png",
    ):
        p = ss_dir / fname
        assert p.is_file() and p.stat().st_size > 10_000
        with Image.open(p) as im:
            assert im.size == (1280, 800)

    html_content = (repo_root / "docs" / "Huong_dan_su_dung.html").read_text(encoding="utf-8")
    assert html_content.count("data:image/png;base64,") == 5
