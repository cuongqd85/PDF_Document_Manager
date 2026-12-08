"""Mandatory Pre-Release Automated UI/UX & Privacy QA Audit Gate for PDF Document Manager.

Runs programmatic checks at 1280x720 and 1366x768, captures high-DPI tab screenshots in `_qa_audit/`,
and exits with code 0 ONLY when 0 defects are detected.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import DEFAULT_POLLING_FALLBACK_SECONDS, AppConfig
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    STATUS_RATE_LIMITED,
    STATUS_READY,
    get_quota_tracker,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.reference_linker import ReferenceLinker
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.theme import apply_app_theme
from pdf_doc_manager.ui.workers.api_key_check_worker import (
    KeyCheckOutcome,
    KeyCheckTarget,
)
from pdf_doc_manager.ui.workers.async_runner import wait_ui_thread_pool_done
from tests.fixtures.pdf_factory import create_text_pdf

QA_OUTPUT_DIR = REPO_ROOT / "_qa_audit"

FORBIDDEN_PRIVACY_RE = re.compile(
    r"Cẩm Ly|Cam Ly|CAM_LY|Bắc Ninh|Bac Ninh|Đường sắt|Duong sat|BQLDAĐS|BQLDADS|"
    r"Mr Cuong|C:\\Users\\(?!DemoUser)|G:\\My Drive",
    re.IGNORECASE,
)


def _pump(app: QApplication, rounds: int = 8) -> None:
    wait_ui_thread_pool_done(5000)
    for _ in range(rounds):
        app.processEvents()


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


def audit_privacy(defects: list[str]) -> None:
    targets = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "HUONG_DAN_THEM_API_NHANH.txt",
        REPO_ROOT / "docs",
        REPO_ROOT / "tests" / "fixtures",
    ]
    for target in targets:
        files = [target] if target.is_file() else sorted(target.rglob("*"))
        for fp in files:
            if not fp.is_file() or fp.suffix.lower() in {".png", ".pdf", ".pyc"}:
                continue
            txt = fp.read_text(encoding="utf-8", errors="ignore")
            m = FORBIDDEN_PRIVACY_RE.search(txt)
            if m:
                defects.append(
                    f"[PRIVACY] {fp.relative_to(REPO_ROOT).as_posix()}: matched '{m.group(0)}'"
                )


def run_audit() -> list[str]:
    defects: list[str] = []
    QA_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Privacy sanitization check
    audit_privacy(defects)

    from PySide6.QtGui import QFontDatabase

    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    apply_app_theme(app, font_size_pt=10)
    # Warm Qt offscreen font database before benchmarking MainWindow instantiation
    QFontDatabase.families()

    with tempfile.TemporaryDirectory(prefix="pdm_qa_audit_") as tmp_str:
        tmp_path = Path(tmp_str)
        cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
        cfg.tray.minimize_to_tray = False
        cfg.automation.watch_enabled = False
        cfg.save()
        db = DatabaseManager(cfg.paths.db_path, config=cfg.database)
        db.initialize()

        try:
            # 2. SQLite WAL, PRAGMAs, Composite Indexes & 180s Watchdog
            pragmas = db.get_pragma_status()
            if pragmas.get("journal_mode") != "wal":
                defects.append(f"[SQLITE] Expected journal_mode=wal, got {pragmas.get('journal_mode')}")
            if pragmas.get("cache_size") != -32000:
                defects.append(f"[SQLITE] Expected cache_size=-32000, got {pragmas.get('cache_size')}")
            if pragmas.get("temp_store") != 2:
                defects.append(f"[SQLITE] Expected temp_store=MEMORY(2), got {pragmas.get('temp_store')}")
            if DEFAULT_POLLING_FALLBACK_SECONDS != 180.0:
                defects.append(f"[WATCHDOG] Expected 180s default poll, got {DEFAULT_POLLING_FALLBACK_SECONDS}")
            if cfg.auto_link_references_on_scan is not False:
                defects.append("[CONFIG] auto_link_references_on_scan must default to False")

            with db.read_connection() as rconn:
                idxs = {
                    str(r[0])
                    for r in rconn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
                }
                if "idx_documents_project_status_date" not in idxs:
                    defects.append("[SQLITE] Missing composite index idx_documents_project_status_date")

            # Seed sample multi-folder unified project + linked documents
            f_local_dir = tmp_path / "Local_ProjectA"
            f_cloud_dir = tmp_path / "Cloud_ProjectA"
            f_local_dir.mkdir()
            f_cloud_dir.mkdir()
            p1 = create_text_pdf(
                f_local_dir / "cv_101.pdf",
                [["BAN QUAN LY DU AN", "So: 101/CV-BQLDA", "Ha Noi, ngay 02 thang 05 nam 2026", "V/v trinh duyet ho so"]],
            )
            p2 = create_text_pdf(
                f_cloud_dir / "cv_202_reply.pdf",
                [["SO XAY DUNG", "So: 202/SXD-QLXD", "Ha Noi, ngay 06 thang 05 nam 2026", "V/v phuc dap Cong van so 101/CV-BQLDA"]],
            )
            fsvc = FolderService(db)
            fl1 = fsvc.add_folder(f_local_dir, project_name="Dự án Cầu Sông Hồng", project_code="DA-SH")
            fl2 = fsvc.add_folder(f_cloud_dir, project_name="Dự án Cầu Sông Hồng", project_code="DA-SH")
            ScanService(db).scan_folder(fl1)
            ScanService(db).scan_folder(fl2)
            drepo = DocumentRepository(db)
            d1 = drepo.get_by_path(str(p1.resolve()))
            d2 = drepo.get_by_path(str(p2.resolve()))
            assert d1 and d1.id and d2 and d2.id
            ext = ExtractionService(db)
            ext.extract_document(d1.id)
            ext.extract_document(d2.id)

            # Confirm default scan did NOT auto-link references
            linker = ReferenceLinker(db)
            if len(linker.get_reference_chain(d2.id).parent_references) != 0:
                defects.append("[LINKING] Extraction unexpectedly auto-linked references when toggle is OFF")

            # 3. Lazy Startup Timing (< 1.5s, only DashboardView eager)
            t0 = time.perf_counter()
            win = MainWindow(db, cfg)
            startup_s = time.perf_counter() - t0
            if startup_s >= 1.5:
                defects.append(f"[STARTUP] MainWindow startup took {startup_s:.2f}s (>= 1.5s)")
            if set(win._instantiated_views.keys()) != {MainWindow.IDX_DASHBOARD}:
                defects.append(
                    f"[LAZY_UI] Expected only DashboardView eager, got {sorted(win._instantiated_views.keys())}"
                )

            try:
                # 4. Multi-resolution geometry, preview heights, zero clipping & screenshots
                tab_specs = [
                    (MainWindow.IDX_DASHBOARD, "01_dashboard"),
                    (MainWindow.IDX_DOCUMENTS, "02_documents"),
                    (MainWindow.IDX_REVIEW, "03_review"),
                    (MainWindow.IDX_RENAME, "04_rename"),
                    (MainWindow.IDX_FOLDERS, "05_folders"),
                    (MainWindow.IDX_STATS, "06_statistics"),
                    (MainWindow.IDX_SETTINGS, "07_settings"),
                ]

                for win_w, win_h in ((1280, 720), (1366, 768)):
                    win.resize(win_w, win_h)
                    win.show()
                    _pump(app)

                    for idx, slug in tab_specs:
                        win.navigate_to(idx)
                        _pump(app)
                        shot_path = QA_OUTPUT_DIR / f"{win_w}x{win_h}_{slug}.png"
                        win.grab().save(str(shot_path))

                    # DocumentsView checks
                    win.navigate_to(MainWindow.IDX_DOCUMENTS)
                    _pump(app)
                    dv = win.documents_view
                    if dv.pdf_viewer.height() < 320:
                        defects.append(
                            f"[PREVIEW {win_w}x{win_h}] DocumentsView.pdf_viewer height {dv.pdf_viewer.height()} < 320"
                        )
                    for btn in (
                        dv.btn_search_fts,
                        dv.btn_summarize_ai,
                        dv.btn_requeue_ai,
                        dv.btn_rename_std,
                        dv.btn_export_excel,
                        dv.btn_delete,
                    ):
                        if btn.width() < btn.sizeHint().width() or (
                            btn.mapTo(dv, QPoint(0, 0)).x() + btn.width() > dv.width()
                        ):
                            defects.append(f"[CLIP {win_w}x{win_h}] DocumentsView button '{btn.text()}'")

                    # ReviewView checks
                    win.navigate_to(MainWindow.IDX_REVIEW)
                    _pump(app)
                    rv = win.review_view
                    if rv.pdf_viewer.height() < 320:
                        defects.append(
                            f"[PREVIEW {win_w}x{win_h}] ReviewView.pdf_viewer height {rv.pdf_viewer.height()} < 320"
                        )
                    if rv.form_scroll_area.height() < 220:
                        defects.append(
                            f"[METADATA {win_w}x{win_h}] ReviewView.form_scroll_area height {rv.form_scroll_area.height()} < 220"
                        )
                    if rv.form_scroll_area.horizontalScrollBar().maximum() != 0:
                        defects.append(f"[HSCROLL {win_w}x{win_h}] ReviewView form_scroll_area has horizontal scrollbar")

                    # RenameView checks
                    win.navigate_to(MainWindow.IDX_RENAME)
                    _pump(app)
                    rnv = win.rename_view
                    if rnv.tbl_files.height() < 250:
                        defects.append(
                            f"[TABLE {win_w}x{win_h}] RenameView.tbl_files height {rnv.tbl_files.height()} < 250"
                        )
                    if not rnv.smart_filing_collapsible.is_collapsed():
                        defects.append(f"[COLLAPSE {win_w}x{win_h}] RenameView smart_filing_collapsible not collapsed")
                    for btn in (
                        rnv.btn_select_all,
                        rnv.btn_select_none,
                        rnv.btn_prev_page,
                        rnv.btn_next_page,
                        rnv.btn_undo_rename,
                        rnv.btn_open_fullscreen,
                        rnv.btn_smart_file_selected,
                        rnv.btn_execute,
                    ):
                        if btn.width() < btn.sizeHint().width() or (
                            btn.mapTo(rnv, QPoint(0, 0)).x() + btn.width() > rnv.width()
                        ):
                            defects.append(f"[CLIP {win_w}x{win_h}] RenameView button '{btn.text()}'")

                    # FoldersView checks
                    win.navigate_to(MainWindow.IDX_FOLDERS)
                    _pump(app)
                    fv = win.folders_view
                    for btn in fv._action_buttons:
                        if btn.width() < btn.sizeHint().width() or (
                            btn.mapTo(fv, QPoint(0, 0)).x() + btn.width() > fv.width()
                        ):
                            defects.append(f"[CLIP {win_w}x{win_h}] FoldersView button '{btn.text()}'")

                    # SettingsView checks
                    win.navigate_to(MainWindow.IDX_SETTINGS)
                    _pump(app)
                    sv = win.settings_view
                    vp_w = sv.scroll_area.viewport().width()
                    if sv.scroll_area.horizontalScrollBar().maximum() != 0 or sv.content_widget.width() > vp_w:
                        defects.append(f"[HSCROLL {win_w}x{win_h}] SettingsView horizontal overflow")
                    for btn in (
                        sv.btn_open_aistudio,
                        sv.btn_open_groq_keys,
                        sv.btn_open_openrouter_keys,
                        sv.btn_paste_bulk_keys,
                        sv.btn_check_all_keys,
                        sv.btn_reset_quota,
                        sv.btn_add_provider_preset,
                    ):
                        if btn.mapTo(sv.content_widget, QPoint(0, 0)).x() + btn.width() > vp_w:
                            defects.append(f"[CLIP {win_w}x{win_h}] SettingsView button '{btn.text()}'")

                # 5. WheelGuard safety check
                win.navigate_to(MainWindow.IDX_SETTINGS)
                _pump(app)
                sv = win.settings_view
                for ctrl, getter in (
                    (win.cmb_project_scope, lambda w: w.currentIndex()),
                    (sv.cmb_offline_policy, lambda w: w.currentIndex()),
                    (sv.cmb_ai_routing_mode, lambda w: w.currentIndex()),
                    (sv.spin_ai_delay, lambda w: w.value()),
                    (sv.spin_font_size, lambda w: w.value()),
                    (sv.slider_smart_confidence, lambda w: w.value()),
                ):
                    b_val = getter(ctrl)
                    _send_unfocused_wheel(ctrl, -120)
                    _pump(app, rounds=2)
                    if getter(ctrl) != b_val:
                        defects.append(f"[WHEEL_GUARD] Unfocused {ctrl.__class__.__name__} changed {b_val} -> {getter(ctrl)}")

                # 6. Non-blocking 10-key async validation (< 100ms GUI block)
                get_quota_tracker().reset_daily_counters()
                keys10 = [f"AQ.Ab8RN6AuditKey{i:02d}ABCDEFGHIJKLMN" for i in range(1, 11)]
                sv.txt_ai_keys.setPlainText("\n".join(keys10))
                _pump(app, rounds=2)
                done_flag: list[list[KeyCheckOutcome]] = []

                def _fake_check(t: KeyCheckTarget) -> KeyCheckOutcome:
                    time.sleep(0.04)
                    return KeyCheckOutcome(
                        row_index=t.row_index,
                        provider_id=t.provider_id,
                        provider_name=t.provider_name,
                        api_key=t.api_key,
                        masked_key="m",
                        ok=(t.row_index != 4),
                        status_label=(STATUS_RATE_LIMITED if t.row_index == 4 else STATUS_READY),
                        model="gemini-flash-lite-latest",
                        message=("HTTP 429" if t.row_index == 4 else "OK"),
                    )

                sv.all_keys_checked.connect(lambda outs: done_flag.append(list(outs)))
                t_chk = time.perf_counter()
                wkr = sv.start_check_all_keys(check_fn=_fake_check)
                block_ms = (time.perf_counter() - t_chk) * 1000.0
                if wkr is None or block_ms >= 100.0:
                    defects.append(f"[ASYNC_KEYS] GUI block {block_ms:.1f}ms >= 100ms")
                deadline = time.perf_counter() + 5.0
                while not done_flag and time.perf_counter() < deadline:
                    app.processEvents()
                    time.sleep(0.02)
                if not done_flag or len(done_flag[0]) != 10 or sv.tbl_key_quota.rowCount() != 10:
                    defects.append("[ASYNC_KEYS] Failed to validate all 10 keys incrementally")

                # 7. On-demand reference linking + multi-folder project consolidation
                win.set_project_scope(fl1.id)
                _pump(app)
                if set(win.active_folder_scope_ids()) != {fl1.id, fl2.id}:
                    defects.append("[PROJECT_MERGE] Multi-folder unified scope failed to merge fl1+fl2")
                win.navigate_to(MainWindow.IDX_REVIEW)
                _pump(app)
                stats = win.review_view.relink_on_demand(doc_ids=[d2.id], silent=True)
                if stats["links_resolved"] < 1:
                    defects.append("[LINKING] On-demand relink_on_demand failed to resolve link d2 -> d1")
            finally:
                win.close()
                _pump(app)
        finally:
            db.close()

    return defects


def main() -> int:
    from pdf_doc_manager.constants import APP_VERSION
    print(f"=== PDF Document Manager v{APP_VERSION} — Pre-Release Automated QA Preflight Audit ===")
    defects = run_audit()
    shots = sorted(QA_OUTPUT_DIR.glob("*.png"))
    print(f"Screenshots saved in {QA_OUTPUT_DIR}: {len(shots)} files")
    if defects:
        print(f"QA PREFLIGHT FAILED: {len(defects)} defect(s) detected:")
        for d in defects:
            print(f"  - {d}")
        return 1
    print("QA PREFLIGHT AUDIT: 100% PASS (0 defects / 0 clipped / 0 overflows / 0 leaks)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
