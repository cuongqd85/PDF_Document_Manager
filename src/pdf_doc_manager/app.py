"""Application bootstrap and CLI entrypoint (Phase 0, 1, 2 & Phase 2 Validation)."""

from __future__ import annotations

import argparse
import logging
import multiprocessing
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from pdf_doc_manager.config import AppConfig, parse_api_keys
from pdf_doc_manager.constants import APP_NAME, APP_VERSION
from pdf_doc_manager.domain.enums import OcrMode
from pdf_doc_manager.infrastructure.concurrency import (
    SharedWorkerPoolManager,
    set_default_pool_manager,
    shutdown_default_pool_manager,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import normalize_scan_root
from pdf_doc_manager.logging_setup import (
    install_exception_hooks,
    log_startup_banner,
    setup_logging,
    shutdown_logging,
)


@dataclass
class AppContext:
    """Runtime container holding initialized core services."""

    config: AppConfig
    logger: logging.Logger
    db: DatabaseManager
    pool_manager: SharedWorkerPoolManager

    def close(self) -> None:
        self.pool_manager.shutdown(timeout_s=5.0)
        shutdown_default_pool_manager(timeout_s=2.0)
        self.db.close(final=True)
        shutdown_logging()

    def __enter__(self) -> AppContext:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()


def bootstrap_app(
    config: AppConfig | None = None,
    *,
    init_db: bool = True,
) -> AppContext:
    """Initialize configuration, directories, logging, and SQLite foundation."""
    cfg = config or AppConfig.load()
    cfg.validate()
    cfg.ensure_directories()

    logger = setup_logging(cfg)
    install_exception_hooks(logger)
    log_startup_banner(logger, cfg)

    pool_manager = SharedWorkerPoolManager()
    set_default_pool_manager(pool_manager)

    db = DatabaseManager(db_path=cfg.paths.db_path, config=cfg.database)
    if init_db:
        applied = db.initialize()
        if applied:
            logger.info("Đã áp dụng migration cơ sở dữ liệu: %s", ", ".join(applied))
        else:
            logger.info("Cơ sở dữ liệu SQLite đã ở phiên bản mới nhất.")

    return AppContext(config=cfg, logger=logger, db=db, pool_manager=pool_manager)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for foundation check, Phase 1 scan, and Phase 2 OCR/validation."""
    try:
        return _main_impl(argv)
    except KeyboardInterrupt:
        return 130


def _main_impl(argv: Sequence[str] | None = None) -> int:
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(
        prog="pdf_doc_manager",
        description=f"{APP_NAME} v{APP_VERSION}",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Khởi tạo và kiểm tra Config, Logging, SQLite Foundation rồi thoát.",
    )
    parser.add_argument(
        "--check-ocr",
        action="store_true",
        help="Kiểm tra tình trạng cài đặt Tesseract OCR và gói ngôn ngữ vie/eng.",
    )
    parser.add_argument(
        "--scan-folder",
        type=Path,
        default=None,
        help="Quét thử một thư mục PDF chỉ định (Phase 1) và in thống kê Scan Job.",
    )
    parser.add_argument(
        "--ocr-file",
        type=Path,
        default=None,
        help="Chạy thử OCR Pipeline (Phase 2) trên một tệp PDF chỉ định.",
    )
    parser.add_argument(
        "--validate-ocr",
        type=Path,
        default=None,
        help="Chạy kiểm tra OCR thực tế (Phase 2 Validation) trên 1 file hoặc 1 thư mục test.",
    )
    parser.add_argument(
        "--extract-doc-id",
        type=int,
        default=None,
        help="Chạy trích xuất thông tin văn bản hành chính (Phase 3) theo document_id.",
    )
    parser.add_argument(
        "--extract-folder",
        type=Path,
        default=None,
        help="Chạy trích xuất thông tin văn bản (Phase 3) cho các PDF đã quét trong thư mục.",
    )
    parser.add_argument(
        "--auto-ocr-main",
        action="store_true",
        help="OCR tuần tự theo trang và dừng sớm khi hết văn bản chính (dùng với --extract-*).",
    )
    parser.add_argument(
        "--enable-ai",
        action="store_true",
        help="Bật trích xuất AI Gemini Vision trong phiên CLI (đọc key từ config hoặc biến môi trường GEMINI_API_KEYS).",
    )
    parser.add_argument(
        "--export-excel",
        type=Path,
        default=None,
        help="Xuất toàn bộ danh mục tài liệu từ SQLite DB ra tệp Excel (.xlsx) chỉ định.",
    )
    parser.add_argument(
        "--save-report",
        action="store_true",
        help="Lưu báo cáo Markdown validation vào thư mục data/ của ứng dụng.",
    )
    parser.add_argument(
        "--ocr-mode",
        choices=[m.value for m in OcrMode],
        default=None,
        help="Chế độ OCR (AUTO, SCANNED_ONLY, LOW_QUALITY_ONLY, FORCE_ALL).",
    )
    parser.add_argument(
        "--tesseract-cmd",
        type=str,
        default=None,
        help="Đường dẫn tới tesseract.exe (hỗ trợ bản cài thường hoặc portable).",
    )
    parser.add_argument(
        "--tessdata-dir",
        type=str,
        default=None,
        help="Đường dẫn tới thư mục tessdata chứa vie.traineddata và eng.traineddata.",
    )
    parser.add_argument(
        "--force-rescan",
        action="store_true",
        help="Buộc quét lại toàn bộ file khi dùng kèm --scan-folder.",
    )
    parser.add_argument(
        "--portable",
        action="store_true",
        help="Chạy ở chế độ Portable (lưu dữ liệu trong portable_data/).",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Khởi chạy giao diện desktop Windows (PySide6 - Tiếng Việt).",
    )
    parser.add_argument(
        "--start-minimized",
        action="store_true",
        help="Khởi động thu nhỏ ngay xuống khay hệ thống Windows (System Tray).",
    )
    parser.add_argument(
        "--adhoc-rename",
        nargs="+",
        default=None,
        help="Mở nhanh hộp thoại Rà soát, trích xuất lại & Đề xuất đổi tên cho các file PDF hoặc thư mục chỉ định.",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Thư mục lưu dữ liệu cục bộ tùy chọn (ghi đè LocalAppData/Portable).",
    )
    parser.add_argument(
        "--backup",
        type=Path,
        default=None,
        help="Tạo file sao lưu ZIP an toàn với WAL tại đường dẫn chỉ định.",
    )
    parser.add_argument(
        "--verify-backup",
        type=Path,
        default=None,
        help="Kiểm tra tính toàn vẹn của file sao lưu ZIP.",
    )
    parser.add_argument(
        "--restore",
        type=Path,
        default=None,
        help="Khôi phục cơ sở dữ liệu và cấu hình từ file sao lưu ZIP.",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    adhoc_ipc_server = None
    if args.adhoc_rename:
        from pdf_doc_manager.infrastructure.watcher.win_context_menu import (
            acquire_or_forward_adhoc_ipc,
        )

        adhoc_ipc_server = acquire_or_forward_adhoc_ipc(args.adhoc_rename)
        if adhoc_ipc_server is None:
            return 0

    cfg = AppConfig.load(
        base_dir=args.data_dir,
        portable=True if args.portable else None,
    )
    if args.tesseract_cmd:
        cfg.ocr.tesseract_cmd = args.tesseract_cmd
    if args.tessdata_dir:
        cfg.ocr.tessdata_dir = args.tessdata_dir
    if args.enable_ai:
        cfg.ai.enabled = True
        env_raw = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or ""
        env_keys = parse_api_keys(env_raw)
        if env_keys:
            merged_keys: list[str] = list(cfg.ai.api_keys)
            for k in env_keys:
                if k not in merged_keys:
                    merged_keys.append(k)
            cfg.ai.api_keys = merged_keys

    try:
        with bootstrap_app(cfg, init_db=True) as ctx:
            if args.adhoc_rename:
                return _launch_adhoc_rename_gui(ctx, args.adhoc_rename, adhoc_ipc_server)
            return _run_ctx_actions(ctx, args)
    finally:
        if adhoc_ipc_server is not None:
            adhoc_ipc_server.close()


def _run_ctx_actions(ctx: AppContext, args: argparse.Namespace) -> int:
    if True:
        pragmas = ctx.db.get_pragma_status()
        ok, messages = ctx.db.check_integrity()
        ctx.logger.info(
            "Kiểm tra nền tảng hoàn tất | WAL=%s | FK=%s | Integrity=%s",
            pragmas.get("journal_mode"),
            pragmas.get("foreign_keys"),
            messages,
        )
        if args.check:
            print(f"{APP_NAME} v{APP_VERSION} - Foundation Check")
            print(f"Data dir   : {ctx.config.paths.base_dir}")
            print(f"Database   : {ctx.config.paths.db_path}")
            print(f"Log file   : {ctx.config.paths.app_log_path}")
            print(f"PDF engine : {ctx.config.pdf_engine.preferred_engine}")
            print(f"Pragmas    : {pragmas}")
            print(f"Integrity  : {ok} ({messages})")
            print(f"FTS5 ready : {ctx.db.check_fts5_support()}")

        if args.check_ocr:
            from pdf_doc_manager.application.ocr_service import OcrService

            ocr_svc = OcrService(ctx.db, ocr_config=ctx.config.ocr)
            st = ocr_svc.check_engine_status()
            print(f"OCR Engine : {st.engine_name}")
            print(f"Installed  : {st.is_installed}")
            print(f"Ready      : {st.is_ready}")
            print(f"Version    : {st.version or 'N/A'}")
            print(f"Executable : {st.executable_path or 'N/A'}")
            print(f"Tessdata   : {st.tessdata_dir or 'N/A'}")
            print(f"Langs      : {st.available_languages} (vie={st.has_vie}, eng={st.has_eng})")
            if st.missing_requirements:
                print(f"Missing    : {', '.join(st.missing_requirements)}")
            if st.install_guidance:
                print(st.install_guidance)

        if args.scan_folder is not None:
            from pdf_doc_manager.application.scan_service import ScanService

            pdf_engine = create_pdf_engine(ctx.config.pdf_engine.preferred_engine)
            scan_service = ScanService(ctx.db, pdf_engine=pdf_engine)
            job = scan_service.scan_folder_path(
                args.scan_folder,
                force_rescan=args.force_rescan,
            )
            print(f"Scan Job #{job.id} [{job.status.value}]")
            print(
                f"Total={job.total_files}, Processed={job.processed_files}, "
                f"New={job.new_files}, Updated={job.updated_files}, "
                f"Skipped={job.skipped_files}, Duplicate={job.duplicate_files}, "
                f"OnlineOnly={job.online_only_files}, Syncing={job.syncing_files}, "
                f"Locked={job.locked_files}, Missing={job.missing_files}, "
                f"Error={job.error_files}"
            )

        if args.ocr_file is not None:
            from pdf_doc_manager.application.ocr_service import OcrService

            pdf_engine = create_pdf_engine(ctx.config.pdf_engine.preferred_engine)
            ocr_svc = OcrService(
                ctx.db,
                ocr_config=ctx.config.ocr,
                pdf_engine=pdf_engine,
            )
            run = ocr_svc.process_file_path(
                args.ocr_file,
                mode=OcrMode(args.ocr_mode) if args.ocr_mode else None,
            )
            print(
                f"OCR Run #{run.id} [{run.status.value}] | "
                f"Pages={run.total_pages}, OCR={run.ocr_pages_count}, "
                f"Cache={run.cache_hits_count}, Failed={run.failed_pages_count}, "
                f"Retries={run.retry_count}, Time={run.processing_ms}ms"
            )
            if run.error_message:
                print(f"Message    : {run.error_message}")

        if args.validate_ocr is not None:
            from pdf_doc_manager.application.ocr_validation import (
                OcrValidationRunner,
                format_validation_markdown,
            )

            runner = OcrValidationRunner(ctx.db, ctx.config)
            summary = runner.validate(
                args.validate_ocr,
                mode=OcrMode(args.ocr_mode) if args.ocr_mode else OcrMode(ctx.config.ocr.mode),
            )
            report_md = format_validation_markdown(summary)
            print(report_md)
            if args.save_report:
                report_path = ctx.config.paths.data_dir / "ocr_validation_report.md"
                report_path.write_text(report_md, encoding="utf-8")
                print(f"Saved report: {report_path}")

        if args.extract_doc_id is not None:
            from pdf_doc_manager.application.extraction_service import ExtractionService

            ext_svc = ExtractionService(ctx.db)
            active_ai = ctx.config.ai if (args.enable_ai or ctx.config.ai.enabled) and ctx.config.ai.api_keys else None
            if args.auto_ocr_main:
                pdf_engine = create_pdf_engine(ctx.config.pdf_engine.preferred_engine)
                res, _ = ext_svc.extract_document_with_main_doc_ocr(
                    args.extract_doc_id,
                    ocr_config=ctx.config.ocr,
                    ai_config=active_ai,
                    pdf_engine=pdf_engine,
                    ocr_mode=OcrMode(args.ocr_mode) if args.ocr_mode else None,
                )
            else:
                res = ext_svc.extract_document(args.extract_doc_id)
            b_summary = ""
            if res.boundary is not None:
                b_summary = (
                    f" | MainPages={res.boundary.main_pages}"
                    f" | SkippedPages={res.boundary.skipped_pages}"
                    f" | EarlyStopOCR={res.boundary.stopped_early_ocr}"
                )
            print(
                f"Extract Doc #{args.extract_doc_id} [{res.review_status.value}] | "
                f"Conf={res.overall_confidence:.2f} | So={res.doc_number} | "
                f"Ngay={res.issue_date} | Loai={res.doc_type} | "
                f"CoQuan={res.issuer_name} | KinhGui={res.recipients_to}{b_summary}"
            )

        if args.extract_folder is not None:
            from pdf_doc_manager.application.extraction_service import ExtractionService
            from pdf_doc_manager.infrastructure.db.repositories import FolderRepository

            folder_repo = FolderRepository(ctx.db)
            norm_root = normalize_scan_root(args.extract_folder)
            folder = (
                folder_repo.get_by_path(str(norm_root))
                or folder_repo.get_by_path(str(args.extract_folder))
                or folder_repo.get_by_path(str(args.extract_folder.expanduser().resolve()))
            )
            if folder is None or folder.id is None:
                raise KeyError(
                    f"Thư mục chưa được quét vào cơ sở dữ liệu: {args.extract_folder}"
                )
            ext_svc = ExtractionService(ctx.db)
            active_ai = ctx.config.ai if (args.enable_ai or ctx.config.ai.enabled) and ctx.config.ai.api_keys else None
            if args.auto_ocr_main:
                pdf_engine = create_pdf_engine(ctx.config.pdf_engine.preferred_engine)
                outcomes = ext_svc.extract_folder(
                    folder.id,
                    auto_ocr_main=True,
                    ocr_config=ctx.config.ocr,
                    ai_config=active_ai,
                    pdf_engine=pdf_engine,
                    ocr_mode=OcrMode(args.ocr_mode) if args.ocr_mode else None,
                )
            else:
                outcomes = ext_svc.extract_folder(folder.id)
            print(f"Extracted {len(outcomes)} documents from folder #{folder.id}")
            for did, res in outcomes:
                if res.boundary is not None:
                    print(
                        f"  Doc #{did}: MainPages={res.boundary.main_pages}, "
                        f"Skipped={res.boundary.skipped_pages}, "
                        f"Kind={res.boundary.attachment_kind}, "
                        f"EarlyStopOCR={res.boundary.stopped_early_ocr}, "
                        f"Status={res.review_status.value}"
                    )

        if args.export_excel is not None:
            from pdf_doc_manager.application.excel_export_service import (
                ExcelExportRequest,
                ExcelExportService,
            )

            exp_svc = ExcelExportService(ctx.db)
            exp_res = exp_svc.export(
                ExcelExportRequest(
                    output_path=args.export_excel,
                    export_all=True,
                    sort_by="relative_path",
                    sort_desc=False,
                )
            )
            print(f"Export Excel OK: {exp_res.exported_count} rows -> {exp_res.output_path}")

        if args.backup is not None:
            from pdf_doc_manager.application.backup_service import BackupService

            bkp_svc = BackupService(ctx.db, ctx.config)
            res = bkp_svc.create_backup(args.backup)
            print(
                f"Backup OK  : {res.zip_path} ({res.size_bytes} bytes, "
                f"docs={res.manifest.counts.get('documents', 0)}, "
                f"schema={res.manifest.highest_schema_version})"
            )

        if args.verify_backup is not None:
            from pdf_doc_manager.application.backup_service import BackupService

            bkp_svc = BackupService(ctx.db, ctx.config)
            ver = bkp_svc.verify_backup(args.verify_backup)
            print(f"Verify ZIP : {ver.zip_path} -> valid={ver.is_valid}")
            if ver.manifest is not None:
                print(
                    f"Manifest   : app=v{ver.manifest.app_version}, "
                    f"schema={ver.manifest.highest_schema_version}, "
                    f"integrity={ver.integrity_messages}"
                )
            if not ver.is_valid:
                print(f"Error      : {ver.error_message}")
                return 1

        if args.restore is not None:
            from pdf_doc_manager.application.backup_service import BackupService

            bkp_svc = BackupService(ctx.db, ctx.config)
            rres = bkp_svc.restore_backup(args.restore)
            print(
                f"Restore OK : from={rres.source_zip_path} | "
                f"safety_backup={rres.pre_restore_backup_path} | "
                f"integrity={rres.integrity_ok} | fts5={rres.fts5_ok}"
            )

        has_cli_action = any(
            [
                args.check,
                args.check_ocr,
                args.scan_folder is not None,
                args.ocr_file is not None,
                args.validate_ocr is not None,
                args.extract_doc_id is not None,
                args.extract_folder is not None,
                args.export_excel is not None,
                args.backup is not None,
                args.verify_backup is not None,
                args.restore is not None,
            ]
        )
        if args.gui or not has_cli_action:
            return _launch_gui(ctx, start_minimized=bool(args.start_minimized))
    return 0


def _launch_gui(ctx: AppContext, *, start_minimized: bool = False) -> int:
    """Launch PySide6 desktop GUI using an already initialized AppContext."""
    import sys

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from pdf_doc_manager.application.settings_service import SettingsService
    from pdf_doc_manager.ui.main_window import MainWindow
    from pdf_doc_manager.ui.theme import apply_app_theme

    app = QApplication.instance() or QApplication(sys.argv)
    settings_svc = SettingsService(ctx.db, ctx.config)
    font_pt = int(settings_svc.get_ui_setting("font_size_pt", 10) or 10)
    apply_app_theme(app, font_size_pt=font_pt)  # type: ignore[arg-type]

    app.setQuitOnLastWindowClosed(False)
    window = MainWindow(
        ctx.db,
        ctx.config,
        pool_manager=ctx.pool_manager,
        close_db_on_exit=True,
    )
    window.enable_system_tray(True)
    if start_minimized:
        window.hide()
    else:
        window.show()
        if window.should_prompt_multi_key_onboarding():
            QTimer.singleShot(350, window.maybe_show_multi_key_onboarding)
    return int(app.exec())


def _launch_adhoc_rename_gui(
    ctx: AppContext,
    raw_paths: Sequence[str],
    ipc_server: object | None = None,
) -> int:
    """Launch standalone `AdHocRenameDialog` pre-loaded with files/folders from Windows Explorer."""
    import sys

    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication

    from pdf_doc_manager.application.document_service import DocumentService
    from pdf_doc_manager.application.settings_service import SettingsService
    from pdf_doc_manager.ui.theme import apply_app_theme
    from pdf_doc_manager.ui.widgets.adhoc_rename_dialog import AdHocRenameDialog

    class _IpcPathBridge(QObject):
        paths_received = Signal(list)

    app = QApplication.instance() or QApplication(sys.argv)
    settings_svc = SettingsService(ctx.db, ctx.config)
    font_pt = int(settings_svc.get_ui_setting("font_size_pt", 10) or 10)
    apply_app_theme(app, font_size_pt=font_pt)  # type: ignore[arg-type]

    doc_svc = DocumentService(ctx.db)
    dlg = AdHocRenameDialog(doc_svc, settings_svc)
    dlg.load_mixed_paths(list(raw_paths), append=True)
    dlg.schedule_auto_extract(delay_ms=400)

    bridge = _IpcPathBridge(dlg)

    def _on_incoming_paths(more_paths: list[str]) -> None:
        dlg.load_mixed_paths(more_paths, append=True)
        dlg.schedule_auto_extract(delay_ms=400)
        dlg.raise_()
        dlg.activateWindow()

    bridge.paths_received.connect(_on_incoming_paths)
    if ipc_server is not None and hasattr(ipc_server, "set_callback"):
        ipc_server.set_callback(bridge.paths_received.emit)

    dlg.exec()
    return 0
