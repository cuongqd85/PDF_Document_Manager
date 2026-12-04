"""Phase 2 Validation runner for real-world PDF OCR verification and file integrity checks."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

from pdf_doc_manager.application.ocr_service import OcrService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AppConfig, OcrConfig
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    OcrMode,
    OcrQualityStatus,
    OcrStatus,
    PageOcrDecision,
    PdfType,
)
from pdf_doc_manager.domain.interfaces import IOcrEngine, IPdfEngine
from pdf_doc_manager.domain.models import OcrRuntimeStatus
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    OcrRepository,
)
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner


@dataclass(slots=True)
class FileIntegritySnapshot:
    """Read-only snapshot of a PDF source file before or after validation."""

    sha256: str
    file_size: int
    mtime_ns: int


@dataclass(slots=True)
class FileIntegrityCheck:
    """Comparison proving a source PDF remained untouched across validation."""

    before: FileIntegritySnapshot
    after: FileIntegritySnapshot
    unchanged: bool


@dataclass(slots=True)
class PageValidationDetail:
    """Per-page validation metrics produced during Phase 2 OCR verification."""

    page_number: int
    decision: str
    text_source: str
    ocr_status: str
    ocr_quality_status: str
    mean_confidence: float | None
    bbox_count: int
    preprocessing_profile: str
    retry_count: int
    from_cache: bool
    processing_ms: int
    needs_manual_review: bool
    issues: list[str] = field(default_factory=list)
    sample_text: str = ""


@dataclass(slots=True)
class FileValidationReport:
    """Detailed validation report for a single PDF document."""

    file_name: str
    file_path: str
    file_sync_state: str
    page_count: int
    pdf_type: str
    ocr_pages_count: int
    skipped_pages_count: int
    failed_pages_count: int
    cache_hits_pass2: int
    processing_ms: int
    avg_confidence: float | None
    manual_review_pages_count: int
    issues: list[str] = field(default_factory=list)
    sample_ocr_snippets: list[str] = field(default_factory=list)
    pages: list[PageValidationDetail] = field(default_factory=list)
    integrity_check: FileIntegrityCheck | None = None
    run_status: str = ""
    error_message: str | None = None


@dataclass(slots=True)
class OcrValidationSummary:
    """Overall Phase 2 OCR validation outcome (never fakes real readiness with stubs)."""

    runtime_status: OcrRuntimeStatus
    tsv_smoke_ok: bool
    tsv_smoke_details: str
    real_ocr_executed: bool
    data_dir_outside_source: bool
    total_files: int
    files_reports: list[FileValidationReport] = field(default_factory=list)
    ready_for_phase3: bool = False
    blocking_reasons: list[str] = field(default_factory=list)


def capture_file_snapshot(file_path: Path) -> FileIntegritySnapshot:
    """Capture SHA-256, file size, and mtime_ns in strict read-only mode."""
    stat = file_path.stat()
    hasher = hashlib.sha256()
    with open(file_path, "rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return FileIntegritySnapshot(
        sha256=hasher.hexdigest(),
        file_size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
    )


def _create_smoke_test_png() -> bytes:
    """Create a small high-contrast PNG in RAM to smoke-test Tesseract TSV, bbox & confidence."""
    img = Image.new("RGB", (600, 140), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((30, 45), "Quyet dinh 125/QD-UBND Project 2026", fill=(10, 10, 10))
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        img.close()


class OcrValidationRunner:
    """Runs controlled read-only OCR validation on user-specified test files or folders."""

    def __init__(
        self,
        db: DatabaseManager,
        app_config: AppConfig,
        *,
        pdf_engine: IPdfEngine | None = None,
        ocr_engine: IOcrEngine | None = None,
        readiness_checker: FileReadinessChecker | None = None,
    ) -> None:
        self.db = db
        self.app_config = app_config
        self.pdf_engine = pdf_engine or create_pdf_engine(
            app_config.pdf_engine.preferred_engine
        )
        self.ocr_engine = ocr_engine or OcrEngineFactory.create(app_config.ocr)
        self.readiness_checker = readiness_checker or FileReadinessChecker()
        self.doc_repo = DocumentRepository(db)
        self.ocr_repo = OcrRepository(db)

    @staticmethod
    def _is_path_outside(candidate: Path, source_root: Path) -> bool:
        try:
            candidate.resolve().relative_to(source_root.resolve())
            return False
        except ValueError:
            return True

    def _run_tsv_smoke_check(self, status: OcrRuntimeStatus) -> tuple[bool, str]:
        if not status.is_installed or not status.is_ready:
            return (
                False,
                "Không thể chạy TSV smoke check vì Tesseract hoặc vie/eng traineddata chưa sẵn sàng.",
            )
        lang = "vie+eng" if (status.has_vie and status.has_eng) else (
            "vie" if status.has_vie else "eng"
        )
        res = self.ocr_engine.ocr_image(
            _create_smoke_test_png(),
            page_number=1,
            language=lang,
        )
        if res.status != OcrStatus.SUCCESS:
            return False, f"TSV smoke check thất bại: {res.error_message}"
        has_bbox = any(b.bbox is not None for b in res.blocks)
        if not res.text.strip() or not has_bbox:
            return (
                False,
                "Tesseract chạy nhưng không trả về text hoặc bounding box hợp lệ trong TSV.",
            )
        return (
            True,
            f"TSV OK | lang={lang} | words={len(res.blocks)} | mean_conf={res.mean_confidence:.2f} | bbox=True",
        )

    def validate(
        self,
        target_path: Path,
        *,
        mode: OcrMode = OcrMode.AUTO,
        verify_cache: bool = True,
    ) -> OcrValidationSummary:
        """Validate OCR pipeline on a specific PDF file or directory without modifying source files."""
        resolved_target = target_path.expanduser().resolve()
        if not resolved_target.exists():
            raise FileNotFoundError(
                f"Đường dẫn kiểm tra không tồn tại: {resolved_target}"
            )

        source_root = resolved_target if resolved_target.is_dir() else resolved_target.parent
        data_outside = all(
            self._is_path_outside(p, source_root)
            for p in (
                self.app_config.paths.db_path,
                self.app_config.paths.cache_dir,
                self.app_config.paths.logs_dir,
            )
        )

        runtime_status = self.ocr_engine.check_status()
        tsv_ok, tsv_details = self._run_tsv_smoke_check(runtime_status)

        # Discover target PDFs strictly under user-specified path
        if resolved_target.is_file():
            if resolved_target.suffix.lower() != ".pdf":
                raise ValueError(f"Tệp được chọn không phải PDF: {resolved_target}")
            state, size, mtime_ns, detail = self.readiness_checker.classify(resolved_target)
            target_files = [(resolved_target, state, detail)]
        else:
            scanner = FolderScanner(readiness_checker=self.readiness_checker)
            entries = scanner.scan_folder(resolved_target)
            target_files = [
                (e.file_path, e.sync_state, e.error_message) for e in entries
            ]

        scan_svc = ScanService(
            self.db,
            pdf_engine=self.pdf_engine,
            scanner=FolderScanner(readiness_checker=self.readiness_checker),
        )
        ocr_svc = OcrService(
            self.db,
            ocr_config=self.app_config.ocr,
            pdf_engine=self.pdf_engine,
            ocr_engine=self.ocr_engine,
            readiness_checker=self.readiness_checker,
        )

        # Index folder once if directory, or file's parent via scan_folder_path
        if resolved_target.is_dir():
            scan_svc.scan_folder_path(resolved_target)

        reports: list[FileValidationReport] = []
        any_real_ocr_success = False

        for file_path, pre_state, pre_detail in target_files:
            before_snap: FileIntegritySnapshot | None = None
            if pre_state == FileSyncState.READY and file_path.exists():
                before_snap = capture_file_snapshot(file_path)

            if pre_state != FileSyncState.READY:
                reports.append(
                    FileValidationReport(
                        file_name=file_path.name,
                        file_path=str(file_path),
                        file_sync_state=pre_state.value,
                        page_count=0,
                        pdf_type=PdfType.UNKNOWN.value,
                        ocr_pages_count=0,
                        skipped_pages_count=0,
                        failed_pages_count=0,
                        cache_hits_pass2=0,
                        processing_ms=0,
                        avg_confidence=None,
                        manual_review_pages_count=0,
                        issues=[pre_detail or f"Tệp ở trạng thái {pre_state.value}, bỏ qua OCR."],
                        run_status=OcrStatus.SKIPPED.value,
                        error_message=pre_detail,
                    )
                )
                continue

            if resolved_target.is_file():
                doc = self.doc_repo.get_by_path(str(file_path))
                if doc is None:
                    scan_svc.scan_folder_path(file_path.parent)
                    doc = self.doc_repo.get_by_path(str(file_path))
            else:
                doc = self.doc_repo.get_by_path(str(file_path))

            if doc is None or doc.id is None:
                reports.append(
                    FileValidationReport(
                        file_name=file_path.name,
                        file_path=str(file_path),
                        file_sync_state=pre_state.value,
                        page_count=0,
                        pdf_type=PdfType.UNKNOWN.value,
                        ocr_pages_count=0,
                        skipped_pages_count=0,
                        failed_pages_count=0,
                        cache_hits_pass2=0,
                        processing_ms=0,
                        avg_confidence=None,
                        manual_review_pages_count=0,
                        issues=["Không thể lập chỉ mục PDF vào SQLite."],
                        run_status=OcrStatus.FAILED.value,
                    )
                )
                continue

            # Pass 1: Execute OCR pipeline
            run1 = ocr_svc.process_document_by_id(doc.id, mode=mode)
            history = self.ocr_repo.list_page_history(doc.id)
            run1_rows = [r for r in history if int(r["run_id"]) == int(run1.id or -1)]

            # Group attempts per page for Pass 1
            by_page: dict[int, list[dict[str, object]]] = {}
            for row in run1_rows:
                by_page.setdefault(int(row["page_number"]), []).append(row)

            page_details: list[PageValidationDetail] = []
            confs: list[float] = []
            snippets: list[str] = []
            file_issues: list[str] = []
            skipped_count = 0
            manual_review_count = 0

            for page_num in sorted(by_page):
                attempts = by_page[page_num]
                active = next((a for a in attempts if int(a["is_active"]) == 1), attempts[-1])
                retry_cnt = max(0, len(attempts) - 1)
                ocr_status_str = str(active["ocr_status"])
                q_status_str = str(active["quality_status"])
                decision_str = str(active["decision"])
                conf_val = active["mean_confidence"]
                mean_conf = float(conf_val) if conf_val is not None else None
                blocks_raw = json.loads(str(active["blocks_json"] or "[]"))
                bbox_count = sum(1 for b in blocks_raw if b.get("bbox") is not None)
                prep_profile = str(active["preprocessing_profile"] or "none")
                final_text = str(active["final_text"] or "")

                if decision_str == PageOcrDecision.OCR_NOT_REQUIRED.value:
                    skipped_count += 1
                elif ocr_status_str in (OcrStatus.SUCCESS.value, OcrStatus.CACHE_HIT.value):
                    any_real_ocr_success = True
                    if mean_conf is not None:
                        confs.append(mean_conf)

                page_issues: list[str] = []
                needs_review = False
                if ocr_status_str in (OcrStatus.FAILED.value, OcrStatus.ENGINE_UNAVAILABLE.value):
                    needs_review = True
                    page_issues.append(str(active["error_message"] or f"OCR {ocr_status_str}"))
                elif decision_str == PageOcrDecision.OCR_REQUIRED.value and q_status_str in (
                    OcrQualityStatus.LOW_QUALITY.value,
                    OcrQualityStatus.FAILED.value,
                    OcrQualityStatus.REVIEW_REQUIRED.value,
                ):
                    needs_review = True
                    page_issues.append(f"Chất lượng OCR: {q_status_str}")

                if needs_review:
                    manual_review_count += 1
                    for iss in page_issues:
                        file_issues.append(f"Trang {page_num}: {iss}")

                sample = " ".join(final_text.split())[:500]
                if (
                    decision_str == PageOcrDecision.OCR_REQUIRED.value
                    and ocr_status_str in (OcrStatus.SUCCESS.value, OcrStatus.CACHE_HIT.value)
                    and sample
                    and len(snippets) < 5
                ):
                    snippets.append(f"[Trang {page_num}] {sample}")

                page_details.append(
                    PageValidationDetail(
                        page_number=page_num,
                        decision=decision_str,
                        text_source=str(active["text_source"]),
                        ocr_status=ocr_status_str,
                        ocr_quality_status=q_status_str,
                        mean_confidence=mean_conf,
                        bbox_count=bbox_count,
                        preprocessing_profile=prep_profile,
                        retry_count=retry_cnt,
                        from_cache=bool(active["from_cache"]),
                        processing_ms=int(active["processing_ms"] or 0),
                        needs_manual_review=needs_review,
                        issues=page_issues,
                        sample_text=sample,
                    )
                )

            # Pass 2: Verify OCR cache hit (if Pass 1 performed any real OCR)
            cache_hits_pass2 = 0
            if verify_cache and run1.ocr_pages_count > 0 and run1.status == OcrStatus.SUCCESS:
                run2 = ocr_svc.process_document_by_id(doc.id, mode=mode)
                cache_hits_pass2 = run2.cache_hits_count

            if doc.pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
                file_issues.append(doc.last_error_message or f"PDF {doc.pdf_type.value}")
                manual_review_count = max(1, manual_review_count)

            after_snap = capture_file_snapshot(file_path)
            integrity = (
                FileIntegrityCheck(
                    before=before_snap,
                    after=after_snap,
                    unchanged=(
                        before_snap.sha256 == after_snap.sha256
                        and before_snap.file_size == after_snap.file_size
                        and before_snap.mtime_ns == after_snap.mtime_ns
                    ),
                )
                if before_snap is not None
                else None
            )

            avg_conf = round(sum(confs) / len(confs), 4) if confs else None
            reports.append(
                FileValidationReport(
                    file_name=doc.file_name,
                    file_path=doc.file_path,
                    file_sync_state=doc.file_sync_state.value,
                    page_count=doc.page_count,
                    pdf_type=doc.pdf_type.value,
                    ocr_pages_count=run1.ocr_pages_count,
                    skipped_pages_count=skipped_count,
                    failed_pages_count=run1.failed_pages_count,
                    cache_hits_pass2=cache_hits_pass2,
                    processing_ms=run1.processing_ms,
                    avg_confidence=avg_conf,
                    manual_review_pages_count=manual_review_count,
                    issues=file_issues,
                    sample_ocr_snippets=snippets,
                    pages=page_details,
                    integrity_check=integrity,
                    run_status=run1.status.value,
                    error_message=run1.error_message,
                )
            )

        blocking: list[str] = []
        if not runtime_status.is_installed:
            blocking.append("Tesseract OCR chưa được cài đặt trên hệ thống.")
        if not runtime_status.has_vie:
            blocking.append("Thiếu gói ngôn ngữ tiếng Việt (vie.traineddata).")
        if not runtime_status.has_eng:
            blocking.append("Thiếu gói ngôn ngữ tiếng Anh (eng.traineddata).")
        if runtime_status.is_ready and not tsv_ok:
            blocking.append(f"TSV smoke check không đạt: {tsv_details}")
        if not data_outside:
            blocking.append("Thư mục dữ liệu DB/Cache/Log đang nằm bên trong thư mục PDF nguồn.")

        real_ocr_executed = bool(runtime_status.is_ready and tsv_ok and any_real_ocr_success)
        if runtime_status.is_ready and not any_real_ocr_success:
            # Check if there were actually pages needing OCR that failed vs only native-text PDFs
            any_attempted_ocr = any(
                p.decision == PageOcrDecision.OCR_REQUIRED.value
                for r in reports
                for p in r.pages
            )
            if not any_attempted_ocr:
                blocking.append("Chưa có trang PDF scan thực tế nào được chạy OCR trong tập kiểm tra.")
            else:
                blocking.append("Không có trang OCR nào chạy thành công.")

        ready_for_phase3 = bool(
            runtime_status.is_ready
            and tsv_ok
            and real_ocr_executed
            and data_outside
            and all(
                r.integrity_check is None or r.integrity_check.unchanged
                for r in reports
            )
        )

        return OcrValidationSummary(
            runtime_status=runtime_status,
            tsv_smoke_ok=tsv_ok,
            tsv_smoke_details=tsv_details,
            real_ocr_executed=real_ocr_executed,
            data_dir_outside_source=data_outside,
            total_files=len(reports),
            files_reports=reports,
            ready_for_phase3=ready_for_phase3,
            blocking_reasons=blocking,
        )


def format_validation_markdown(summary: OcrValidationSummary) -> str:
    """Format an OcrValidationSummary into a human-readable Vietnamese Markdown report."""
    st = summary.runtime_status
    lines: list[str] = [
        "# BÁO CÁO PHASE 2 OCR VALIDATION",
        "",
        "## 1. Trạng thái Tesseract OCR",
        f"- Đã cài đặt: `{st.is_installed}` | Sẵn sàng (`vie`+`eng`): `{st.is_ready}`",
        f"- Phiên bản: `{st.version or 'Chưa có'}`",
        f"- Executable: `{st.executable_path or 'Chưa tìm thấy'}`",
        f"- Tessdata: `{st.tessdata_dir or 'Chưa tìm thấy'}`",
        f"- Ngôn ngữ khả dụng: `{st.available_languages}` (`vie={st.has_vie}`, `eng={st.has_eng}`)",
        f"- TSV Smoke Check: `{summary.tsv_smoke_ok}` ({summary.tsv_smoke_details})",
        f"- OCR thực tế đã chạy: `{summary.real_ocr_executed}`",
        f"- Dữ liệu DB/Cache/Log tách khỏi nguồn PDF: `{summary.data_dir_outside_source}`",
        f"- Đủ điều kiện chuyển Phase 3: `{summary.ready_for_phase3}`",
    ]
    if summary.blocking_reasons:
        lines.append("- Lý do chặn:")
        for reason in summary.blocking_reasons:
            lines.append(f"  - {reason}")
    if st.install_guidance:
        lines.extend(["", "### Hướng dẫn cài đặt Tesseract trên Windows", st.install_guidance])

    lines.extend(["", f"## 2. Chi tiết kiểm tra PDF ({summary.total_files} tệp)"])
    for r in summary.files_reports:
        if r.integrity_check and r.integrity_check.unchanged:
            b = r.integrity_check.before
            a = r.integrity_check.after
            integ = (
                f"UNCHANGED (SHA-256={a.sha256}, size={a.file_size} B, mtime_ns={a.mtime_ns})"
            )
        elif r.integrity_check:
            integ = "CHANGED (CẢNH BÁO!)"
        else:
            integ = "N/A"
        lines.extend(
            [
                f"### {r.file_name}",
                f"- Loại PDF: `{r.pdf_type}` | Trạng thái file: `{r.file_sync_state}` | Số trang: `{r.page_count}`",
                f"- Run Status: `{r.run_status}` | Trang OCR: `{r.ocr_pages_count}` | Trang bỏ qua: `{r.skipped_pages_count}` | Trang lỗi: `{r.failed_pages_count}`",
                f"- Cache hit lần 2: `{r.cache_hits_pass2}` | Thời gian: `{r.processing_ms} ms` | Confidence TB: `{r.avg_confidence}` | Cần kiểm tra tay: `{r.manual_review_pages_count}` trang",
                f"- Bảo toàn tệp gốc: `{integ}`",
            ]
        )
        if r.pages:
            lines.extend(
                [
                    "",
                    "| Trang | Quyết định | Nguồn | Trạng thái OCR | Quality | Confidence | BBox | Profile tiền xử lý | Retry | Thời gian (ms) |",
                    "|---|---|---|---|---|---|---|---|---|---|",
                ]
            )
            for p in r.pages:
                conf_str = f"{p.mean_confidence:.4f}" if p.mean_confidence is not None else "N/A"
                lines.append(
                    f"| {p.page_number} | {p.decision} | {p.text_source} | {p.ocr_status} | "
                    f"{p.ocr_quality_status} | {conf_str} | {p.bbox_count} | "
                    f"{p.preprocessing_profile} | {p.retry_count} | {p.processing_ms} |"
                )
        if r.issues:
            lines.append(f"- Vấn đề phát hiện: {'; '.join(r.issues)}")
        for snip in r.sample_ocr_snippets:
            lines.append(f"- Text OCR thực tế: `{snip}`")
        lines.append("")

    return "\n".join(lines)
