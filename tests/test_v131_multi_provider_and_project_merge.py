"""Comprehensive v1.3.1 test suite: Universal Multi-Provider AI Hub, Clipboard Bulk Import, Zero-Clipping Toolbars & Multi-Folder Project Consolidation."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QHeaderView

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.notification_service import build_project_notifications
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.stats_service import StatsService
from pdf_doc_manager.config import AiConfig, AiProviderEntry, AppConfig
from pdf_doc_manager.constants import (
    AI_STUDIO_APIKEY_URL,
    APP_VERSION,
    AUTO_MODEL_ROUTING_MODE,
    DEFAULT_GEMINI_MODEL,
    FAST_SCAN_GEMINI_MODELS,
    GROQ_APIKEY_URL,
    OPENAI_COMPATIBLE_PRESETS,
    OPENROUTER_APIKEY_URL,
)
from pdf_doc_manager.domain.enums import ReviewStatus
from pdf_doc_manager.domain.models import WatchedFolder
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiUnavailableError,
    GeminiVisionClient,
    classify_api_key,
    is_ai_studio_api_key,
)
from pdf_doc_manager.infrastructure.ai.model_router import (
    DynamicModelRouter,
    TaskType,
    build_connection_test_model_chain,
    is_deprecated_gemini_model,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    MultiProviderAiClient,
    OpenAICompatibleClient,
    bulk_import_keys_from_text,
    extract_multi_provider_keys,
    make_provider_from_preset,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.folders_view import FolderProjectConfigDialog
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump(app: QApplication, rounds: int = 6) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


def _init_db_and_cfg(base_dir: Path) -> tuple[DatabaseManager, AppConfig]:
    cfg = AppConfig.load(base_dir=base_dir)
    cfg.tray.minimize_to_tray = False
    cfg.automation.watch_enabled = False
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path)
    db.initialize()
    return db, cfg


# ---------------------------------------------------------------------------
# 1. Gemini flash-lite-latest Default Routing (AQ.... and AIzaSy... keys)
# ---------------------------------------------------------------------------


def test_v131_gemini_flash_lite_latest_default_routing_and_fallbacks() -> None:
    assert tuple(int(p) for p in APP_VERSION.split(".")) >= (1, 4, 19)
    assert DEFAULT_GEMINI_MODEL == "gemini-flash-lite-latest"
    assert FAST_SCAN_GEMINI_MODELS[:3] == (
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    )
    assert is_deprecated_gemini_model("gemini-flash-lite-latest") is False
    assert is_deprecated_gemini_model("gemini-2.5-flash-lite") is False
    assert is_deprecated_gemini_model("gemini-flash-latest") is False
    assert is_deprecated_gemini_model("gemini-2.0-flash") is True

    router = DynamicModelRouter(routing_mode=AUTO_MODEL_ROUTING_MODE)
    chain = router.get_fallback_chain(TaskType.FAST_SCAN)
    assert chain[:3] == [
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    ]
    ping_chain = build_connection_test_model_chain(DEFAULT_GEMINI_MODEL)
    assert ping_chain[:3] == [
        "gemini-flash-lite-latest",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    ]

    # Verify BOTH AQ.... and AIzaSy... keys route via standard Google AI Studio and fall back cleanly
    for sample_key in (
        "AQ.Ab8RN6StandardSampleKey0123456789ABCDEF",
        "AIzaSyStandardSampleKey0123456789ABCDEFGH",
    ):
        assert is_ai_studio_api_key(sample_key) is True
        assert classify_api_key(sample_key) == "ai_studio"

        attempted: list[str] = []

        def fake_post(
            url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
        ) -> tuple[int, str]:
            assert headers["x-goog-api-key"] == sample_key
            assert "generativelanguage.googleapis.com" in url
            model_name = url.split("/models/", 1)[1].split(":generateContent", 1)[0]
            attempted.append(model_name)
            if model_name == "gemini-flash-lite-latest":
                return 404, '{"error": {"message": "Not found"}}'
            if model_name == "gemini-2.5-flash-lite":
                return 403, '{"error": {"message": "Model restricted"}}'
            return 200, json.dumps(
                {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}
            )

        cfg = AiConfig(enabled=True, api_keys=[sample_key])
        assert cfg.model == "gemini-flash-lite-latest"
        client = GeminiVisionClient(cfg, http_post=fake_post, sleep_fn=lambda _: None)
        st = client.test_connection(timeout_seconds=15)
        assert st.ok is True
        assert st.model == "gemini-flash-latest"
        assert attempted == [
            "gemini-flash-lite-latest",
            "gemini-2.5-flash-lite",
            "gemini-flash-latest",
        ]


# ---------------------------------------------------------------------------
# 2. Universal Multi-Provider Failover (Gemini -> Groq -> OpenRouter -> Ollama)
# ---------------------------------------------------------------------------


def test_v131_multi_provider_failover_429_403_timeout_to_ollama_and_presets(
    tmp_path: Path,
) -> None:
    # Verify all 7 1-click OpenAI-Compatible presets exist
    for preset_id in ("groq", "openrouter", "mistral", "deepseek", "qwen", "ollama", "custom"):
        assert preset_id in OPENAI_COMPATIBLE_PRESETS
        ent = make_provider_from_preset(preset_id)
        assert ent.base_url.startswith("http")
        assert bool(ent.model)

    groq_ent = make_provider_from_preset("groq", api_keys=["gsk_TestGroqKey0123456789ABCDEF"], priority=2)
    or_ent = make_provider_from_preset("openrouter", api_keys=["sk-or-v1-TestOpenRouterKey0123456789"], priority=3)
    ollama_ent = make_provider_from_preset("ollama", priority=4)
    assert ollama_ent.requires_api_key is False
    assert ollama_ent.is_ready() is True

    # Persist providers round-trip through AppConfig
    cfg = AppConfig.create(base_dir=tmp_path / "mp_cfg", portable=False)
    cfg.ai.enabled = True
    cfg.ai.api_keys = ["AQ.Ab8RN6PrimaryGeminiKey0123456789ABCD"]
    cfg.ai.set_provider_entries([groq_ent, or_ent, ollama_ent])
    cfg.save()
    reloaded = AppConfig.load(base_dir=tmp_path / "mp_cfg", portable=False)
    assert [e.id for e in reloaded.ai.get_provider_entries()] == ["groq", "openrouter", "ollama"]
    assert reloaded.ai.has_any_active_provider() is True

    # Simulate cascading failover: Gemini 429 -> Groq 403 -> OpenRouter timeout -> Ollama 200
    visited_urls: list[str] = []

    def fake_http_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        visited_urls.append(url)
        if "generativelanguage.googleapis.com" in url:
            return 429, '{"error": {"message": "Quota exceeded"}}'
        if "api.groq.com" in url:
            assert headers["Authorization"] == "Bearer gsk_TestGroqKey0123456789ABCDEF"
            return 403, '{"error": {"message": "Forbidden"}}'
        if "openrouter.ai" in url:
            assert headers["Authorization"] == "Bearer sk-or-v1-TestOpenRouterKey0123456789"
            raise GeminiUnavailableError("Timeout connecting to OpenRouter")
        if "localhost:11434" in url:
            assert "Authorization" not in headers
            return 200, json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"is_administrative_document": true, "doc_number": "88/CV-MAU", "doc_type": "Công văn", "summary": "V/v nghiệm thu hạng mục cầu"}\n```'
                            }
                        }
                    ]
                },
                ensure_ascii=False,
            )
        raise AssertionError(f"Unexpected URL: {url}")

    hub = MultiProviderAiClient(
        reloaded.ai,
        http_post=fake_http_post,
        max_429_retries=0,
        sleep_fn=lambda _: None,
    )
    out = hub.extract_metadata_from_image(b"\xff\xd8\xff", file_name="88_cv.pdf", page_count=2)
    assert out["doc_number"] == "88/CV-MAU"
    assert out["doc_type"] == "Công văn"
    assert hub.last_used_provider == "ollama"
    assert hub.last_used_model == ollama_ent.model
    assert len(hub.failover_events) == 3
    assert any("api.groq.com" in u for u in visited_urls)
    assert any("openrouter.ai" in u for u in visited_urls)
    assert any("localhost:11434/v1/chat/completions" in u for u in visited_urls)

    # Per-provider connection test button backend
    st_groq = OpenAICompatibleClient(
        groq_ent,
        http_post=lambda url, h, p, t: (
            200,
            json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]}),
        ),
    ).test_connection(timeout_seconds=10)
    assert st_groq.ok is True
    assert st_groq.provider_id == "groq"
    assert "Groq" in st_groq.message


# ---------------------------------------------------------------------------
# 3. Clipboard Bulk Key Parsing, Deduplication, Validation & Zero Playwright
# ---------------------------------------------------------------------------


def test_v131_clipboard_bulk_key_import_and_playwright_removed(tmp_path: Path) -> None:
    raw_clipboard = """
    My keys exported from browser:
    Gemini new: AQ.Ab8RN6SampleBulkKey0123456789ABCDEFG
    Gemini legacy: AIzaSySampleLegacyBulkKey0123456789ABC
    Gemini dup: AQ.Ab8RN6SampleBulkKey0123456789ABCDEFG
    Groq key: gsk_SampleGroqBulkKey0123456789ABCDEFGHI
    Groq bad: gsk_InvalidExpiredKey0123456789ABCDEFGH
    OpenRouter: sk-or-v1-SampleOpenRouterBulkKey0123456789ABCD
    """
    parsed = extract_multi_provider_keys(raw_clipboard)
    assert parsed["gemini"] == [
        "AQ.Ab8RN6SampleBulkKey0123456789ABCDEFG",
        "AIzaSySampleLegacyBulkKey0123456789ABC",
    ]
    assert parsed["groq"] == [
        "gsk_SampleGroqBulkKey0123456789ABCDEFGHI",
        "gsk_InvalidExpiredKey0123456789ABCDEFGH",
    ]
    assert parsed["openrouter"] == [
        "sk-or-v1-SampleOpenRouterBulkKey0123456789ABCD",
    ]

    cfg = AppConfig.create(base_dir=tmp_path / "bulk_cfg", portable=False)
    cfg.ai.api_keys = ["AIzaSySampleLegacyBulkKey0123456789ABC"]  # already existing

    tested_pairs: list[tuple[str, str]] = []

    def fake_validator(provider_id: str, key: str) -> tuple[bool, str]:
        tested_pairs.append((provider_id, key))
        if "InvalidExpired" in key:
            return False, "HTTP 401 Unauthorized"
        return True, "OK"

    res = bulk_import_keys_from_text(
        raw_clipboard,
        cfg,
        validator_fn=fake_validator,
        validate_live=True,
        save=True,
    )
    assert res.saved is True
    assert res.duplicate_keys == ["AIzaSySampleLegacyBulkKey0123456789ABC"]
    assert res.added_by_provider["gemini"] == ["AQ.Ab8RN6SampleBulkKey0123456789ABCDEFG"]
    assert res.added_by_provider["groq"] == ["gsk_SampleGroqBulkKey0123456789ABCDEFGHI"]
    assert res.added_by_provider["openrouter"] == ["sk-or-v1-SampleOpenRouterBulkKey0123456789ABCD"]
    assert len(res.invalid_keys) == 1
    assert res.invalid_keys[0][0] == "groq"
    assert res.total_added == 3

    reloaded = AppConfig.load(base_dir=tmp_path / "bulk_cfg", portable=False)
    assert len(reloaded.ai.api_keys) == 2
    by_id = {e.id: e for e in reloaded.ai.get_provider_entries()}
    assert by_id["groq"].api_keys == ["gsk_SampleGroqBulkKey0123456789ABCDEFGHI"]
    assert by_id["openrouter"].api_keys == ["sk-or-v1-SampleOpenRouterBulkKey0123456789ABCD"]

    # Confirm Playwright & key_provisioner are completely removed from codebase and spec
    repo_root = Path(__file__).resolve().parents[1]
    assert not (
        repo_root / "src" / "pdf_doc_manager" / "infrastructure" / "ai" / "key_provisioner.py"
    ).exists()
    spec_text = (repo_root / "packaging" / "pyinstaller.spec").read_text(encoding="utf-8")
    assert "key_provisioner" not in spec_text
    assert 'collect_all' in spec_text
    assert '"playwright"' in spec_text  # present only inside excludes=[...]
    assert '"playwright",' not in spec_text.split("excludes = [", 1)[0]
    assert AI_STUDIO_APIKEY_URL == "https://aistudio.google.com/apikey"
    assert GROQ_APIKEY_URL == "https://console.groq.com/keys"
    assert OPENROUTER_APIKEY_URL == "https://openrouter.ai/keys"


# ---------------------------------------------------------------------------
# 4. Zero Button Clipping & Readable Table Headers at 1280x720 and 1366x768
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("win_w,win_h", [(1280, 720), (1366, 768)])
def test_v131_zero_toolbar_truncation_and_table_headers_at_1280x720(
    tmp_path: Path, win_w: int, win_h: int
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / f"geom_{win_w}x{win_h}")
    win = MainWindow(db, cfg)
    try:
        win.resize(win_w, win_h)
        win.show()
        _pump(app)

        # 1. ScanFoldersView (FoldersView): all action buttons visible & zero horizontal clipping
        win.navigate_to(MainWindow.IDX_FOLDERS)
        _pump(app)
        fv = win.folders_view
        assert fv.width() <= win.stack.width()
        assert len(fv._action_buttons) == 9
        for btn in fv._action_buttons:
            assert btn.isVisible() is True
            assert btn.width() >= btn.sizeHint().width(), (
                f"Button '{btn.text()}' truncated at {win_w}x{win_h}: "
                f"w={btn.width()} < sizeHint={btn.sizeHint().width()}"
            )
            top_left = btn.mapTo(fv, QPoint(0, 0))
            right_edge = top_left.x() + btn.width()
            assert right_edge <= fv.width(), (
                f"Button '{btn.text()}' clipped right edge at {win_w}x{win_h}: "
                f"right={right_edge} > view_w={fv.width()}"
            )

        # Verify tbl_folders header modes & readable widths
        fhdr = fv.tbl_folders.horizontalHeader()
        assert fhdr.sectionResizeMode(0) == QHeaderView.ResizeMode.ResizeToContents
        assert fhdr.sectionResizeMode(6) == QHeaderView.ResizeMode.ResizeToContents
        assert fhdr.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
        assert fhdr.sectionResizeMode(2) == QHeaderView.ResizeMode.Interactive
        assert fv.tbl_folders.columnWidth(1) >= 180
        assert fv.tbl_folders.columnWidth(2) >= 240

        # 2. DocumentsView: action buttons zero clipping
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _pump(app)
        docv = win.documents_view
        for btn in (
            docv.btn_summarize_ai,
            docv.btn_requeue_ai,
            docv.btn_rename_std,
            docv.btn_export_excel,
            docv.btn_delete,
        ):
            top_left = btn.mapTo(docv, QPoint(0, 0))
            assert top_left.x() + btn.width() <= docv.width()
            assert btn.width() >= btn.sizeHint().width()

        # 3. RenameView: action buttons zero clipping
        win.navigate_to(MainWindow.IDX_RENAME)
        _pump(app)
        rnv = win.rename_view
        for btn in (
            rnv.btn_select_all,
            rnv.btn_select_none,
            rnv.btn_smart_file_selected,
            rnv.btn_execute,
        ):
            top_left = btn.mapTo(rnv, QPoint(0, 0))
            assert top_left.x() + btn.width() <= rnv.width()
            assert btn.width() >= btn.sizeHint().width()

        # 4. SettingsView: Universal Multi-Provider buttons zero clipping
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump(app)
        sv = win.settings_view
        vp_w = sv.scroll_area.viewport().width()
        for btn in (
            sv.btn_open_aistudio,
            sv.btn_open_groq_keys,
            sv.btn_open_openrouter_keys,
            sv.btn_paste_bulk_keys,
            sv.btn_check_ai,
            sv.btn_add_provider_preset,
            sv.btn_test_selected_provider,
        ):
            top_left = btn.mapTo(sv.content_widget, QPoint(0, 0))
            assert top_left.x() + btn.width() <= vp_w, (
                f"SettingsView button '{btn.text()}' clipped at {win_w}x{win_h}"
            )
    finally:
        win.close()
        _pump(app)


# ---------------------------------------------------------------------------
# 5. Multi-Folder Project Consolidation (Local + Cloud -> 1 Unified Project)
# ---------------------------------------------------------------------------


def test_v131_multi_folder_project_consolidation_end_to_end(tmp_path: Path) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "proj_merge")

    # Simulate 2 distinct folders (Local E:\ style + Cloud G:\ style) assigned to ONE Unified Project
    local_dir = tmp_path / "DriveE_Local_CauSongHong"
    cloud_dir = tmp_path / "DriveG_Cloud_CauSongHong"
    other_dir = tmp_path / "DriveE_KhuDoThiMoi"
    for d in (local_dir, cloud_dir, other_dir):
        d.mkdir(parents=True, exist_ok=True)

    create_text_pdf(
        local_dir / "01_local_qd.pdf",
        [["QUYET DINH SO 101/QD-UBND", "Ngay 10 thang 05 nam 2026", "Du an Cau Song Hong"]],
    )
    create_text_pdf(
        local_dir / "02_local_cv.pdf",
        [["CONG VAN SO 102/CV-BQLDA", "Ngay 11 thang 05 nam 2026", "Du an Cau Song Hong"]],
    )
    create_text_pdf(
        cloud_dir / "03_cloud_tb.pdf",
        [["THONG BAO SO 205/TB-BQLDA", "Ngay 12 thang 05 nam 2026", "Du an Cau Song Hong"]],
    )
    create_text_pdf(
        other_dir / "04_other_bc.pdf",
        [["BAO CAO SO 301/BC-BQLDA", "Ngay 14 thang 05 nam 2026", "Du an Khu Do thi Moi"]],
    )

    folder_svc = FolderService(db)
    f_local = folder_svc.add_folder(
        local_dir,
        project_name="Dự án Cầu Sông Hồng",
        project_code="DA-CAU-SH",
    )
    f_cloud = folder_svc.add_folder(
        cloud_dir,
        project_name="Dự án Cầu Sông Hồng",
        project_code="DA-CAU-SH",
    )
    f_other = folder_svc.add_folder(
        other_dir,
        project_name="Dự án Khu Đô thị Mới",
        project_code="KDT-MOI",
    )
    assert f_local.id is not None and f_cloud.id is not None and f_other.id is not None

    # Verify FolderProjectConfigDialog "Gán vào Dự án có sẵn" picks existing Unified Project cleanly
    draft_fld = WatchedFolder(path=str(tmp_path / "ExtraFolder"), project_name="ExtraFolder")
    dlg = FolderProjectConfigDialog(
        draft_fld,
        existing_projects=folder_svc.list_unified_project_choices(),
    )
    dlg.rad_existing_project.setChecked(True)
    idx_sh = next(
        i
        for i in range(dlg.cmb_existing_project.count())
        if "Cầu Sông Hồng" in dlg.cmb_existing_project.itemText(i)
    )
    dlg.cmb_existing_project.setCurrentIndex(idx_sh)
    assert dlg.resolved_project_name() == "Dự án Cầu Sông Hồng"
    assert dlg.resolved_project_code() == "DA-CAU-SH"

    # Scan each folder independently (independent scan_jobs history per folder)
    scan_svc = ScanService(db)
    job_local = scan_svc.scan_folder(f_local)
    job_cloud = scan_svc.scan_folder(f_cloud)
    job_other = scan_svc.scan_folder(f_other)
    assert job_local.folder_id == f_local.id and job_local.new_files == 2
    assert job_cloud.folder_id == f_cloud.id and job_cloud.new_files == 1
    assert job_other.folder_id == f_other.id and job_other.new_files == 1

    # Verify FolderService consolidated summary merges the 2 folders into 1 Project (3 files total)
    consolidated = folder_svc.list_consolidated_projects()
    assert len(consolidated) == 2
    sh_proj = next(p for p in consolidated if p.project_name == "Dự án Cầu Sông Hồng")
    assert sh_proj.folder_count == 2
    assert set(sh_proj.folder_ids) == {f_local.id, f_cloud.id}
    assert sh_proj.total_files == 3

    # Verify consolidated DashboardStats & ReviewService & DocumentService across multi-folder scope
    stats_svc = StatsService(db)
    st_sh = stats_svc.get_dashboard_stats(folder_ids=sh_proj.folder_ids)
    assert st_sh.total_docs == 3
    assert st_sh.total_folders == 2
    assert len(st_sh.recent_jobs) == 2

    st_all = stats_svc.get_dashboard_stats()
    assert st_all.total_docs == 4
    assert st_all.total_projects == 2
    by_proj_dict = dict(st_all.by_project)
    assert by_proj_dict.get("Dự án Cầu Sông Hồng") == 3
    assert by_proj_dict.get("Dự án Khu Đô thị Mới") == 1

    doc_svc = DocumentService(db)
    docs_sh, total_sh, _ = doc_svc.list_documents(DocumentFilter(folder_ids=sh_proj.folder_ids))
    assert total_sh == 3
    assert {d.folder_id for d in docs_sh} == {f_local.id, f_cloud.id}

    # Mark 1 doc in local + 1 doc in cloud as NEEDS_REVIEW and verify ReviewService consolidates both
    doc_repo = DocumentRepository(db)
    for d in docs_sh[:2]:
        assert d.id is not None
        doc_repo.update_review_status(d.id, ReviewStatus.NEEDS_REVIEW)
    rev_docs, rev_total, _ = ReviewService(db).list_review_queue(folder_ids=sh_proj.folder_ids)
    assert rev_total >= 2
    assert any(d.folder_id == f_local.id for d in rev_docs)
    assert any(d.folder_id == f_cloud.id for d in rev_docs)

    # Verify System Tray project notifications consolidate documents from BOTH folders under 1 Project toast!
    all_sh_ids = [int(d.id) for d in docs_sh if d.id is not None]
    other_docs, _, _ = doc_svc.list_documents(DocumentFilter(folder_id=f_other.id))
    all_ids = all_sh_ids + [int(d.id) for d in other_docs if d.id is not None]
    notifs = build_project_notifications(db, all_ids)
    assert len(notifs) == 2
    sh_notif = next(n for n in notifs if n.project_name == "Dự án Cầu Sông Hồng")
    assert sh_notif.new_docs_count == 3
    assert set(sh_notif.folder_ids) == {f_local.id, f_cloud.id}
    assert "[Dự án Cầu Sông Hồng] +3 văn bản mới" in sh_notif.format_toast_message()

    # Verify MainWindow top-bar Dự án: filter & FoldersView + DashboardView summaries
    win = MainWindow(db, cfg)
    try:
        win.resize(1280, 720)
        win.show()
        _pump(app)

        # Top-bar Dự án: has "Tất cả dự án" + 2 Unified Projects (NOT 3 separate folders!)
        assert win.cmb_project_scope.count() == 3
        scope_labels = [win.cmb_project_scope.itemText(i) for i in range(win.cmb_project_scope.count())]
        assert any("Dự án Cầu Sông Hồng" in lbl and "2 thư mục" in lbl for lbl in scope_labels)

        # Switch top-bar scope to Unified Project (passing either folder_id resolves the full 2-folder project!)
        win.set_project_scope(f_local.id)
        _pump(app)
        assert set(win.active_folder_scope_ids()) == {f_local.id, f_cloud.id}
        assert win.dashboard_view.card_total.lbl_value.text() == "3"
        assert "2 thư mục" in win.dashboard_view.card_total.lbl_subtitle.text()
        assert win.dashboard_view.tbl_project_summary.rowCount() == 1

        # DocumentsView shows all 3 consolidated docs across both folders
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _pump(app)
        assert win.documents_view.model.rowCount() == 3

        # FoldersView shows both per-folder rows (3) AND consolidated project summary rows (2)
        win.navigate_to(MainWindow.IDX_FOLDERS)
        _pump(app)
        assert win.folders_view.tbl_folders.rowCount() == 3
        assert win.folders_view.tbl_project_summary.rowCount() == 2
    finally:
        win.close()
        _pump(app)


# ---------------------------------------------------------------------------
# 6. Privacy Sanitization Regression Check (README, docs/, tests/fixtures/)
# ---------------------------------------------------------------------------


def test_v131_privacy_sanitization_no_real_orgs_or_personal_paths() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    forbidden = re.compile(
        r"Cẩm Ly|Cam Ly|CAM_LY|Bắc Ninh|Bac Ninh|Đường sắt|Duong sat|BQLDAĐS|BQLDADS|"
        r"Mr Cuong|C:\\Users\\(?!DemoUser)|G:\\My Drive",
        re.IGNORECASE,
    )
    targets = [
        repo_root / "README.md",
        repo_root / "HUONG_DAN_THEM_API_NHANH.txt",
        repo_root / "docs",
        repo_root / "tests" / "fixtures",
    ]
    leaks: list[str] = []
    for target in targets:
        files = [target] if target.is_file() else sorted(target.rglob("*"))
        for fp in files:
            if not fp.is_file() or fp.suffix.lower() in {".png", ".pdf", ".pyc"}:
                continue
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            m = forbidden.search(txt)
            if m:
                leaks.append(f"{fp.relative_to(repo_root).as_posix()}: matched '{m.group(0)}'")
    assert leaks == [], f"Privacy leaks found: {leaks}"
