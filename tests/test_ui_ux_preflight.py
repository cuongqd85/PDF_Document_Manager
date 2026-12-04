"""Automated Pre-Release UI/UX & Architecture Preflight QA Suite for PDF Document Manager v1.3.1.

Audits at 1280x720 and 1366x768:
- (a) Zero clipped buttons & zero horizontal scrollbars across all views
- (b) Generous preview & table heights (ReviewView >= 320px, DocumentsView >= 320px, RenameView >= 250px) + RenameFullScreenDialog
- (c) Unfocused QWheelEvent safety (WheelGuardEventFilter) + parent QScrollArea forwarding
- (d) Non-blocking 10-key async validation (< 100ms GUI block, 100% keys checked, Per-Key Quota table)
- (e) On-demand reference linking (default OFF on scan; batch [✓] or project relink in ReviewView) & Multi-Folder Project Consolidation
- (f) Lazy View Instantiation (< 1.5s startup, only DashboardView eager), SQLite WAL/PRAGMAs/composite indexes, 180s Watchdog, 100/page pagination
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import DEFAULT_POLLING_FALLBACK_SECONDS, AppConfig
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    STATUS_ERROR,
    STATUS_RATE_LIMITED,
    STATUS_READY,
    get_quota_tracker,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.workers.api_key_check_worker import (
    KeyCheckOutcome,
    KeyCheckTarget,
)
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _pump(app: QApplication, rounds: int = 8) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


def _init_db_and_cfg(base_dir: Path) -> tuple[DatabaseManager, AppConfig]:
    cfg = AppConfig.load(base_dir=base_dir)
    cfg.tray.minimize_to_tray = False
    cfg.automation.watch_enabled = False
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
    db.initialize()
    return db, cfg


def _send_unfocused_wheel(widget, delta_y: int = -120) -> None:
    widget.clearFocus()
    ev = QWheelEvent(
        QPointF(10.0, 10.0),
        QPointF(10.0, 10.0),
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, ev)


# ---------------------------------------------------------------------------
# 1. SQLite WAL, Cache Size, Temp Store, Composite Indexes & 180s Watchdog
# ---------------------------------------------------------------------------


def test_preflight_sqlite_wal_pragmas_composite_indexes_and_180s_watchdog(
    tmp_path: Path,
) -> None:
    db, cfg = _init_db_and_cfg(tmp_path / "db_perf")
    try:
        assert DEFAULT_POLLING_FALLBACK_SECONDS == pytest.approx(180.0)
        assert cfg.automation.polling_interval_seconds == pytest.approx(180.0)
        assert cfg.auto_link_references_on_scan is False

        pragmas = db.get_pragma_status()
        assert pragmas["journal_mode"] == "wal"
        assert pragmas["synchronous"] == 1  # NORMAL
        assert pragmas["cache_size"] == -32000
        assert pragmas["temp_store"] == 2  # MEMORY

        with db.read_connection() as rconn:
            assert str(rconn.execute("PRAGMA journal_mode;").fetchone()[0]).lower() == "wal"
            assert int(rconn.execute("PRAGMA cache_size;").fetchone()[0]) == -32000
            assert int(rconn.execute("PRAGMA temp_store;").fetchone()[0]) == 2
            idx_names = {
                str(r[0])
                for r in rconn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            assert "idx_documents_project_status_date" in idx_names
            assert "idx_documents_folder_status_date" in idx_names
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 2. Lazy View Instantiation (< 1.5s Startup) & Merged Sidebar Navigation
# ---------------------------------------------------------------------------


def test_preflight_lazy_startup_and_merged_fts5_sidebar(tmp_path: Path) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "lazy_startup")
    t0 = time.perf_counter()
    win = MainWindow(db, cfg)
    startup_elapsed = time.perf_counter() - t0
    try:
        # Only DashboardView instantiated at startup (all other tabs lazy)
        assert set(win._instantiated_views.keys()) == {MainWindow.IDX_DASHBOARD}
        assert startup_elapsed < 1.5, f"Startup took {startup_elapsed:.2f}s (> 1.5s)"

        # Standalone 'TÌM KIẾM' sidebar tab merged into 'DANH MỤC VĂN BẢN'
        nav_texts = [btn.text() for btn in win.nav_buttons.values()]
        assert "TÌM KIẾM" not in nav_texts
        assert MainWindow.IDX_SEARCH == MainWindow.IDX_DOCUMENTS

        # Navigating lazily instantiates only the requested view
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _pump(app)
        assert MainWindow.IDX_DOCUMENTS in win._instantiated_views
        assert MainWindow.IDX_SETTINGS not in win._instantiated_views
    finally:
        win.close()
        _pump(app)
        db.close()


# ---------------------------------------------------------------------------
# 3. Geometry, Zero Clipped Buttons, Generous Previews (>= 320px) & Rename Table (>= 250px)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("win_w,win_h", [(1280, 720), (1366, 768)])
def test_preflight_geometry_zero_clipping_and_generous_previews(
    tmp_path: Path, win_w: int, win_h: int
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / f"geom_{win_w}x{win_h}")
    win = MainWindow(db, cfg)
    try:
        win.resize(win_w, win_h)
        win.show()
        _pump(app)

        # 1. DocumentsView: generous embedded PDF preview >= 320px + balanced splitter + zero clipped buttons
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _pump(app)
        dv = win.documents_view
        assert dv.pdf_viewer.height() >= 320, (
            f"DocumentsView pdf_viewer height {dv.pdf_viewer.height()} < 320 at {win_w}x{win_h}"
        )
        splitter_w = max(1, dv.content_splitter.width())
        assert dv.pdf_viewer.width() / splitter_w >= 0.40
        for btn in (
            dv.btn_search_fts,
            dv.btn_summarize_ai,
            dv.btn_requeue_ai,
            dv.btn_rename_std,
            dv.btn_export_excel,
            dv.btn_delete,
        ):
            assert btn.isVisible()
            assert btn.width() >= btn.sizeHint().width()
            right = btn.mapTo(dv, QPoint(0, 0)).x() + btn.width()
            assert right <= dv.width(), f"DocumentsView button clipped: {btn.text()}"

        # 2. ReviewView: generous PDF preview >= 320px + 100/page pagination controls
        win.navigate_to(MainWindow.IDX_REVIEW)
        _pump(app)
        rv = win.review_view
        assert rv.pdf_viewer.height() >= 320, (
            f"ReviewView pdf_viewer height {rv.pdf_viewer.height()} < 320 at {win_w}x{win_h}"
        )
        assert rv.btn_prev_page.isVisible()
        assert rv.btn_next_page.isVisible()
        assert rv.MAX_QUEUE_BATCH == 100
        assert rv.form_scroll_area.horizontalScrollBar().maximum() == 0

        # 3. RenameView: generous file table >= 250px, collapsible Smart Project Filing collapsed by default, pop-out fullscreen dialog
        win.navigate_to(MainWindow.IDX_RENAME)
        _pump(app)
        rnv = win.rename_view
        assert rnv.smart_filing_collapsible.is_collapsed() is True
        assert rnv.tbl_files.height() >= 250, (
            f"RenameView tbl_files height {rnv.tbl_files.height()} < 250 at {win_w}x{win_h}"
        )
        for btn in (
            rnv.btn_select_all,
            rnv.btn_select_none,
            rnv.btn_open_fullscreen,
            rnv.btn_smart_file_selected,
            rnv.btn_execute,
        ):
            assert btn.isVisible()
            assert btn.width() >= btn.sizeHint().width()
            right = btn.mapTo(rnv, QPoint(0, 0)).x() + btn.width()
            assert right <= rnv.width(), f"RenameView button clipped: {btn.text()}"

        fs_dlg = rnv.build_fullscreen_dialog()
        assert fs_dlg.tbl_full.columnCount() == 5
        fs_dlg.close()

        # 4. FoldersView (ScanFoldersView): zero clipped buttons at 1280x720 & 1366x768
        win.navigate_to(MainWindow.IDX_FOLDERS)
        _pump(app)
        fv = win.folders_view
        for btn in fv._action_buttons:
            assert btn.isVisible()
            assert btn.width() >= btn.sizeHint().width()
            right = btn.mapTo(fv, QPoint(0, 0)).x() + btn.width()
            assert right <= fv.width(), f"FoldersView button clipped: {btn.text()}"

        # 5. SettingsView: zero horizontal scrollbar, secondary panels collapsed by default, quota table & buttons unclipped
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump(app)
        sv = win.settings_view
        vp_w = sv.scroll_area.viewport().width()
        assert sv.scroll_area.horizontalScrollBar().maximum() == 0
        assert sv.content_widget.width() <= vp_w
        assert sv.box_ocr_diagnostics.is_collapsed() is True
        assert sv.box_log_level.is_collapsed() is True
        assert sv.box_custom_rules.is_collapsed() is True
        assert sv.tbl_key_quota.columnCount() == 6
        for btn in (
            sv.btn_open_aistudio,
            sv.btn_open_groq_keys,
            sv.btn_open_openrouter_keys,
            sv.btn_paste_bulk_keys,
            sv.btn_check_all_keys,
            sv.btn_reset_quota,
            sv.btn_add_provider_preset,
        ):
            right = btn.mapTo(sv.content_widget, QPoint(0, 0)).x() + btn.width()
            assert right <= vp_w, f"SettingsView button clipped: {btn.text()}"
    finally:
        win.close()
        _pump(app)
        db.close()


# ---------------------------------------------------------------------------
# 4. WheelGuardEventFilter: Unfocused QWheelEvent Safety & Parent Scroll Forwarding
# ---------------------------------------------------------------------------


def test_preflight_wheel_guard_protects_all_unfocused_controls(tmp_path: Path) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "wheel_guard")
    win = MainWindow(db, cfg)
    try:
        win.resize(1280, 720)
        win.show()
        _pump(app)

        # Populate top-bar Project Scope with multiple entries to verify wheel cannot switch project accidentally
        win.cmb_project_scope.addItem("Dự án Alpha", 101)
        win.cmb_project_scope.addItem("Dự án Beta", 102)
        win.cmb_project_scope.setCurrentIndex(0)
        _send_unfocused_wheel(win.cmb_project_scope, -120)
        assert win.cmb_project_scope.currentIndex() == 0

        # Navigate to SettingsView and verify all guarded controls ignore unfocused wheel events
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump(app)
        sv = win.settings_view
        sv.box_log_level.set_collapsed(False)
        _pump(app)

        controls = [
            (sv.cmb_log_level, lambda w: w.currentIndex()),
            (sv.cmb_offline_policy, lambda w: w.currentIndex()),
            (sv.cmb_ai_routing_mode, lambda w: w.currentIndex()),
            (sv.cmb_ai_model, lambda w: w.currentIndex()),
            (sv.spin_ai_delay, lambda w: w.value()),
            (sv.spin_font_size, lambda w: w.value()),
            (sv.slider_smart_confidence, lambda w: w.value()),
            (sv.spin_watch_poll_seconds, lambda w: w.value()),
        ]
        sv.scroll_area.verticalScrollBar().setValue(0)
        for ctrl, getter in controls:
            before = getter(ctrl)
            _send_unfocused_wheel(ctrl, -120)
            _pump(app, rounds=2)
            assert getter(ctrl) == before, (
                f"WheelGuard failed on {ctrl.__class__.__name__}: {before} -> {getter(ctrl)}"
            )

        # Verify wheel forwarding actually scrolls the parent QScrollArea when scrollable
        if sv.scroll_area.verticalScrollBar().maximum() > 0:
            sv.scroll_area.verticalScrollBar().setValue(0)
            _send_unfocused_wheel(sv.cmb_offline_policy, -240)
            _pump(app, rounds=2)
            assert sv.scroll_area.verticalScrollBar().value() > 0
    finally:
        win.close()
        _pump(app)
        db.close()


# ---------------------------------------------------------------------------
# 5. Non-Blocking 10-Key Async Validation (< 100ms GUI Block) & Quota Monitor Table
# ---------------------------------------------------------------------------


def test_preflight_non_blocking_10_key_async_validation_and_quota_monitor(
    tmp_path: Path,
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "async_10keys")
    get_quota_tracker().reset_daily_counters()
    win = MainWindow(db, cfg)
    try:
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _pump(app)
        sv = win.settings_view

        # Paste 10 distinct keys (mix of AQ.... and AIzaSy...) + 1 duplicate to verify 100% parsed & deduped (NO [:2] cap!)
        ten_keys = [
            f"AQ.Ab8RN6PreflightTestKey{i:02d}ABCDEFGHIJKL"
            if i % 2 == 0
            else f"AIzaSyPreflightTestKey{i:02d}ABCDEFGHIJKLMN"
            for i in range(1, 11)
        ]
        sv.txt_ai_keys.setPlainText("\n".join([*ten_keys, ten_keys[0]]))
        _pump(app, rounds=2)
        assert sv.tbl_key_quota.rowCount() == 10

        incremental_rows: list[int] = []
        final_outcomes: list[list[KeyCheckOutcome]] = []

        def fake_check(target: KeyCheckTarget) -> KeyCheckOutcome:
            time.sleep(0.06)  # 10 * 60ms = 600ms if sequential; ~180ms with 4 workers, < 100ms on GUI thread
            if target.row_index == 3:
                return KeyCheckOutcome(
                    row_index=target.row_index,
                    provider_id=target.provider_id,
                    provider_name=target.provider_name,
                    api_key=target.api_key,
                    masked_key="masked",
                    ok=False,
                    status_label=STATUS_RATE_LIMITED,
                    model="gemini-flash-lite-latest",
                    message="HTTP 429 Quota exceeded",
                )
            if target.row_index == 7:
                return KeyCheckOutcome(
                    row_index=target.row_index,
                    provider_id=target.provider_id,
                    provider_name=target.provider_name,
                    api_key=target.api_key,
                    masked_key="masked",
                    ok=False,
                    status_label=STATUS_ERROR,
                    model="gemini-flash-lite-latest",
                    message="HTTP 401 Invalid API key",
                )
            return KeyCheckOutcome(
                row_index=target.row_index,
                provider_id=target.provider_id,
                provider_name=target.provider_name,
                api_key=target.api_key,
                masked_key="masked",
                ok=True,
                status_label=STATUS_READY,
                model="gemini-flash-lite-latest",
                message="OK",
            )

        t_start = time.perf_counter()
        worker = sv.start_check_all_keys(check_fn=fake_check)
        gui_block_ms = (time.perf_counter() - t_start) * 1000.0
        assert worker is not None
        assert gui_block_ms < 100.0, f"GUI thread blocked for {gui_block_ms:.1f}ms (>= 100ms)"

        worker.key_checked.connect(lambda out: incremental_rows.append(out.row_index))
        sv.all_keys_checked.connect(lambda outs: final_outcomes.append(list(outs)))

        deadline = time.perf_counter() + 5.0
        while not final_outcomes and time.perf_counter() < deadline:
            app.processEvents()
            time.sleep(0.02)

        assert len(final_outcomes) == 1
        assert len(final_outcomes[0]) == 10
        assert sv.tbl_key_quota.rowCount() == 10
        assert sv.tbl_key_quota.item(0, 2).text() == STATUS_READY
        assert sv.tbl_key_quota.item(3, 2).text() == STATUS_RATE_LIMITED
        assert sv.tbl_key_quota.item(7, 2).text() == STATUS_ERROR

        # Reset quota counters button clears 429/error state and resets daily calls to 0
        sv._reset_quota_counters()
        assert sv.tbl_key_quota.item(0, 3).text() == "0"
        assert sv.tbl_key_quota.item(3, 5).text() == "—"
    finally:
        win.close()
        _pump(app)
        db.close()


# ---------------------------------------------------------------------------
# 6. On-Demand Reference Linking & Multi-Folder Project Consolidation
# ---------------------------------------------------------------------------


def test_preflight_on_demand_reference_linking_and_multifolder_merge(
    tmp_path: Path,
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "relink_merge")
    local_dir = tmp_path / "Local_CauSongHong"
    cloud_dir = tmp_path / "Cloud_CauSongHong"
    local_dir.mkdir()
    cloud_dir.mkdir()

    p1 = create_text_pdf(
        local_dir / "cv_100.pdf",
        [
            [
                "BAN QUAN LY DU AN",
                "So: 100/CV-BQLDA",
                "Ha Noi, ngay 01 thang 05 nam 2026",
                "V/v de nghi tham dinh thiet ke",
            ]
        ],
    )
    p2 = create_text_pdf(
        cloud_dir / "cv_200_reply.pdf",
        [
            [
                "SO XAY DUNG",
                "So: 200/SXD-QLXD",
                "Ha Noi, ngay 05 thang 05 nam 2026",
                "V/v phuc dap Cong van so 100/CV-BQLDA ngay 01/05/2026",
                "Can cu Cong van so 100/CV-BQLDA cua Ban QLDA.",
            ]
        ],
    )

    folder_svc = FolderService(db)
    f1 = folder_svc.add_folder(local_dir, project_name="Dự án Cầu Sông Hồng", project_code="DA-SH")
    f2 = folder_svc.add_folder(cloud_dir, project_name="Dự án Cầu Sông Hồng", project_code="DA-SH")
    ScanService(db).scan_folder(f1)
    ScanService(db).scan_folder(f2)

    doc_repo = DocumentRepository(db)
    d1 = doc_repo.get_by_path(str(p1.resolve()))
    d2 = doc_repo.get_by_path(str(p2.resolve()))
    assert d1 is not None and d1.id is not None
    assert d2 is not None and d2.id is not None

    # Default auto_link_references=False -> extraction MUST NOT auto-create reference links!
    ext = ExtractionService(db)
    ext.extract_document(d1.id)
    ext.extract_document(d2.id)
    linker = ReferenceLinker(db)
    assert len(linker.get_reference_chain(d2.id).parent_references) == 0

    # On-demand relink via ReviewView (explicitly for selected [✓] row OR entire unified project)
    win = MainWindow(db, cfg)
    try:
        win.set_project_scope(f1.id)
        _pump(app)
        assert set(win.active_folder_scope_ids()) == {f1.id, f2.id}

        win.navigate_to(MainWindow.IDX_REVIEW)
        _pump(app)
        rv = win.review_view
        stats = rv.relink_on_demand(doc_ids=[d2.id], silent=True)
        assert stats["documents_scanned"] == 1
        assert stats["links_resolved"] >= 1
        chain_d2 = linker.get_reference_chain(d2.id)
        assert any(e.linked_doc_id == d1.id for e in chain_d2.parent_references)
    finally:
        win.close()
        _pump(app)
        db.close()
