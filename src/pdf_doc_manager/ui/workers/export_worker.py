"""Background QThread worker for non-blocking Excel catalog export."""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal

from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportResult,
    ExcelExportService,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.export.excel_exporter import ExcelExportError
from pdf_doc_manager.infrastructure.ocr.pipeline import CancellationToken


class ExcelExportWorker(QThread):
    """Runs ExcelExportService.export off the Qt UI thread independently of UiJobManager."""

    progress_changed = Signal(int, int)
    finished_ok = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        db: DatabaseManager,
        request: ExcelExportRequest,
        *,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.request = request
        self.cancellation_token = CancellationToken()

    def request_cancel(self) -> None:
        self.cancellation_token.cancel()

    def run(self) -> None:
        service = ExcelExportService(self.db)
        try:
            result: ExcelExportResult = service.export(
                self.request,
                progress_callback=lambda done, total: self.progress_changed.emit(done, total),
                cancellation_token=self.cancellation_token,
            )
            if self.cancellation_token.is_cancelled():
                self.cancelled.emit()
            else:
                self.finished_ok.emit(result)
        except ExcelExportError as exc:
            if self.cancellation_token.is_cancelled():
                self.cancelled.emit()
            else:
                self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(f"Lỗi không mong đợi khi xuất Excel: {exc}")
