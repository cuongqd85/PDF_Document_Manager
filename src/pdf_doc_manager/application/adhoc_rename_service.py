"""Ad-hoc folder & file picker service for re-extracting and proposing standardized renames
on ANY local folder or arbitrary selection of PDF files (tracked in SQLite or external)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from pdf_doc_manager.application.file_renamer import (
    FileOperationPlanItem,
    _is_file_safe,
    _lp,
    _move_file_safe,
    _path_exists_safe,
    _stat_safe,
    build_standardized_filename,
    execute_file_operation,
    fit_filename_to_path_limit,
    is_contract_or_minutes_doc,
    is_design_or_survey_dossier_doc,
    is_standard_doc,
    is_standardized_filename,
    is_technical_dossier_doc,
)
from pdf_doc_manager.application.rename_history_service import (
    new_rename_batch_id,
    tag_reason_with_batch,
)
from pdf_doc_manager.config import AiConfig, AutoRenameConfig, OcrConfig
from pdf_doc_manager.constants import SAVE_MODE_IN_PLACE
from pdf_doc_manager.domain.enums import AuditActionType, TextSource
from pdf_doc_manager.domain.interfaces import IPdfEngine
from pdf_doc_manager.domain.models import AuditLogEntry, ExtractionResult, PageContent
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    build_extraction_result_from_ai_payload,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    build_full_page1_high_dpi_jpeg,
    build_optimized_scan_jpeg,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import AuditRepository, DocumentRepository
from pdf_doc_manager.infrastructure.extraction.pipeline import AdminDocumentExtractionPipeline
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    strip_windows_long_path_prefix,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("application.adhoc_rename")


@dataclass(slots=True)
class AdHocFileItem:
    """Single PDF file row inside the Ad-Hoc Folder / File Rename Assistant."""

    file_path: Path
    db_doc_id: int | None = None
    folder_path: str | None = None
    page_count: int = 1
    issue_date: str | None = None
    doc_type: str | None = None
    doc_number: str | None = None
    issuer_name: str | None = None
    summary: str | None = None
    document_language: str | None = None
    proposed_name: str = ""
    source_info: str = ""
    selected: bool = True
    already_standardized: bool = False
    error_message: str = ""

    @property
    def will_change(self) -> bool:
        return bool(self.proposed_name) and os.path.normcase(self.proposed_name) != os.path.normcase(
            self.file_path.name
        )


def discover_pdfs_in_folder(folder: Path | str, *, recursive: bool = False) -> list[Path]:
    """Return sorted `.pdf` file paths inside `folder` (long-path safe on Windows)."""
    root = Path(strip_windows_long_path_prefix(str(folder)))
    if not _path_exists_safe(root):
        return []
    found: list[Path] = []
    if recursive:
        for dirpath, _dirnames, filenames in os.walk(_lp(root)):
            clean_dir = Path(strip_windows_long_path_prefix(dirpath))
            for fn in filenames:
                if fn.lower().endswith(".pdf"):
                    found.append(clean_dir / fn)
    else:
        try:
            with os.scandir(_lp(root)) as it:
                for entry in it:
                    try:
                        if entry.is_file() and entry.name.lower().endswith(".pdf"):
                            found.append(Path(strip_windows_long_path_prefix(entry.path)))
                    except OSError:
                        continue
        except OSError:
            return []
    found.sort(key=lambda p: (str(p.parent).lower(), p.name.lower()))
    return found


class AdHocRenameService:
    """Loads arbitrary PDFs, runs fresh AI / local extraction to propose clean filenames, and executes safe renames with undo."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        pdf_engine: IPdfEngine | None = None,
    ) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.audit_repo = AuditRepository(db)
        self.pdf_engine = pdf_engine or create_pdf_engine()
        self.pipeline = AdminDocumentExtractionPipeline()

    def build_proposal(
        self,
        item: AdHocFileItem,
        rename_config: AutoRenameConfig,
    ) -> str:
        """Compute standardized filename fitted to Windows path limit for `item`."""
        raw = build_standardized_filename(
            item.file_path.name,
            issue_date=item.issue_date,
            doc_type=item.doc_type,
            doc_number=item.doc_number,
            issuer_name=item.issuer_name,
            summary=item.summary,
            document_language=item.document_language,
            source_path=item.file_path,
            rename_config=rename_config,
        )
        return fit_filename_to_path_limit(item.file_path.parent, raw)

    def load_items(
        self,
        file_paths: Sequence[Path | str],
        rename_config: AutoRenameConfig,
        *,
        select_only_unrenamed: bool = False,
    ) -> list[AdHocFileItem]:
        """Build `AdHocFileItem` list from arbitrary PDF paths, auto-hydrating metadata from SQLite if tracked.

        When `select_only_unrenamed=True` (typical when opening a whole folder), files whose filename is already
        standardized are automatically marked `already_standardized=True`, left unchecked (`selected=False`),
        and sorted below un-renamed files so the user never has to manually sift through already-renamed files.
        """
        items: list[AdHocFileItem] = []
        seen: set[str] = set()
        for raw_p in file_paths:
            clean_p = Path(strip_windows_long_path_prefix(str(raw_p)))
            key = os.path.normcase(os.path.abspath(str(clean_p)))
            if key in seen:
                continue
            if not _is_file_safe(clean_p) or clean_p.suffix.lower() != ".pdf":
                continue
            seen.add(key)

            already_std = is_standardized_filename(clean_p.name)
            db_doc = self.doc_repo.get_by_path(str(clean_p))
            if db_doc is not None:
                item = AdHocFileItem(
                    file_path=clean_p,
                    db_doc_id=db_doc.id,
                    folder_path=db_doc.folder_path,
                    page_count=max(1, int(db_doc.page_count or 1)),
                    issue_date=db_doc.issue_date,
                    doc_type=db_doc.doc_type,
                    doc_number=db_doc.doc_number,
                    issuer_name=db_doc.issuer_name,
                    summary=db_doc.summary,
                    document_language=(db_doc.pdf_metadata or {}).get("document_language"),
                    already_standardized=already_std,
                    selected=(not already_std) if select_only_unrenamed else True,
                    source_info=(
                        "✔ Đã chuẩn (bỏ qua)"
                        if (already_std and select_only_unrenamed)
                        else f"Từ CSDL · {db_doc.doc_type or 'Chưa phân loại'}"
                    ),
                )
            else:
                item = AdHocFileItem(
                    file_path=clean_p,
                    already_standardized=already_std,
                    selected=(not already_std) if select_only_unrenamed else True,
                    source_info=(
                        "✔ Đã chuẩn (bỏ qua)"
                        if (already_std and select_only_unrenamed)
                        else "Chưa đổi tên · Sẵn sàng trích xuất"
                    ),
                )
            item.proposed_name = (
                clean_p.name
                if (already_std and select_only_unrenamed)
                else self.build_proposal(item, rename_config)
            )
            items.append(item)
        if select_only_unrenamed:
            items.sort(key=lambda it: (1 if it.already_standardized else 0, it.file_path.name.lower()))
        return items

    def extract_and_propose_item(
        self,
        item: AdHocFileItem,
        *,
        rename_config: AutoRenameConfig,
        ai_config: AiConfig | None = None,
        ocr_config: OcrConfig | None = None,
        use_ai: bool = True,
        high_dpi_full_page: bool = False,
        ai_client: Any | None = None,
        pdf_engine: IPdfEngine | None = None,
        cancellation_token: Any | None = None,
    ) -> AdHocFileItem:
        """Re-extract metadata from `item.file_path` (AI Vision or local Text/OCR) and update `item.proposed_name`."""
        item.error_message = ""
        if not _is_file_safe(item.file_path):
            item.error_message = "Không tìm thấy tệp trên ổ đĩa."
            item.source_info = "⚠ Không tìm thấy tệp"
            return item

        eng = pdf_engine or self.pdf_engine
        try:
            fast_count_fn = getattr(eng, "get_page_count", None)
            if callable(fast_count_fn):
                cnt = int(fast_count_fn(item.file_path) or 0)
                item.page_count = max(1, cnt or int(item.page_count or 1))
            else:
                info = eng.inspect_document(item.file_path)
                item.page_count = max(1, int(info.page_count or 1))
        except Exception as exc:
            logger.debug("page_count lookup fallback for %s: %s", item.file_path.name, exc)
            item.page_count = max(1, int(item.page_count or 1))

        result: ExtractionResult | None = None
        source_tag = ""

        # 1. AI Vision path (when requested & configured)
        if use_ai and ai_config is not None:
            client = ai_client or MultiProviderAiClient(ai_config)
            if getattr(client, "is_configured", lambda: False)():
                is_std_or_cover = bool(
                    is_standard_doc(item.doc_type, item.doc_number, item.summary, item.file_path.name)
                    or is_design_or_survey_dossier_doc(item.doc_type, item.summary, item.file_path.name)
                    or is_technical_dossier_doc(item.doc_type, item.file_path.name)
                    or item.page_count >= 30
                )
                use_full_page = bool(
                    high_dpi_full_page
                    or is_std_or_cover
                    or is_contract_or_minutes_doc(item.doc_type, item.file_path.name)
                )
                try:
                    if use_full_page:
                        want_footer = (
                            2 <= item.page_count <= 15
                            and not is_std_or_cover
                        )
                        # Fast crisp cover render (150 DPI / 1120px) when high_dpi_full_page=False so thick
                        # standards & dossiers never waste time rendering 200+ DPI or probing interior pages.
                        eff_dpi = 220 if high_dpi_full_page else (150 if is_std_or_cover else 185)
                        eff_width = 1360 if high_dpi_full_page else (1120 if is_std_or_cover else 1240)
                        eff_max_bytes = 220_000 if high_dpi_full_page else (145_000 if is_std_or_cover else 185_000)
                        jpeg_bytes = build_full_page1_high_dpi_jpeg(
                            eng,
                            item.file_path,
                            dpi=eff_dpi,
                            max_width_px=eff_width,
                            jpeg_quality=int(getattr(ai_config, "jpeg_quality", 78) or 78),
                            max_bytes=eff_max_bytes,
                            page_count=item.page_count,
                            include_last_page_footer=want_footer,
                        )
                    else:
                        jpeg_bytes = build_optimized_scan_jpeg(
                            eng,
                            item.file_path,
                            item.page_count,
                            dpi=int(getattr(ai_config, "render_dpi", 140) or 140),
                            header_ratio=max(0.45, float(getattr(ai_config, "header_crop_ratio", 0.35))),
                            footer_ratio=float(getattr(ai_config, "footer_crop_ratio", 0.28)),
                            max_width_px=min(1024, int(getattr(ai_config, "max_width_px", 1024) or 1024)),
                            jpeg_quality=int(getattr(ai_config, "jpeg_quality", 78) or 78),
                        )
                    try:
                        payload = client.extract_metadata_from_image(
                            jpeg_bytes,
                            file_name=item.file_path.name,
                            page_count=item.page_count,
                            cancellation_token=cancellation_token,
                        )
                    except TypeError:
                        payload = client.extract_metadata_from_image(
                            jpeg_bytes,
                            file_name=item.file_path.name,
                            page_count=item.page_count,
                        )
                    result = build_extraction_result_from_ai_payload(
                        payload,
                        file_path=item.file_path,
                        page_count=item.page_count,
                        allow_non_admin_metadata=True,
                    )
                    source_tag = "✨ AI Vision"
                except Exception as exc:
                    logger.warning("Ad-hoc AI extraction failed for %s: %s", item.file_path.name, exc)
                    item.error_message = f"AI lỗi ({exc}) — dùng trích xuất cục bộ"

        # 2. Local PDF text / offline OCR fallback
        if result is None:
            pages: list[PageContent] = []
            max_p = min(item.page_count, 3)
            for pno in range(1, max_p + 1):
                try:
                    pages.append(eng.extract_page_text(item.file_path, pno))
                except Exception:
                    continue
            has_text = any(len((p.raw_text or "").strip()) >= 30 for p in pages)
            if not has_text:
                try:
                    ocr_eng = OcrEngineFactory.create(ocr_config or OcrConfig())
                    if ocr_eng.is_available():
                        png_bytes = eng.render_page_image(item.file_path, 1, dpi=220)
                        ocr_res = ocr_eng.ocr_image(png_bytes, page_number=1)
                        if (ocr_res.raw_text or "").strip():
                            pages = [
                                PageContent(
                                    page_number=1,
                                    raw_text=ocr_res.raw_text,
                                    text_source=TextSource.OCR,
                                    ocr_confidence=ocr_res.average_confidence,
                                )
                            ]
                            source_tag = "🔍 OCR cục bộ"
                except Exception as exc:
                    logger.debug("Ad-hoc offline OCR fallback skipped for %s: %s", item.file_path.name, exc)
            if pages:
                result = self.pipeline.extract(pages, item.file_path)
                if not source_tag:
                    source_tag = "📄 Text cục bộ"

        if result is not None:
            item.doc_type = result.doc_type or item.doc_type
            item.issue_date = result.issue_date
            item.doc_number = result.doc_number
            item.issuer_name = result.issuer_name
            item.summary = result.summary or item.summary
            item.document_language = result.document_language or item.document_language
            lang_disp = f" ({item.document_language})" if (item.document_language and is_standard_doc(item.doc_type, item.doc_number, item.summary, item.file_path.name)) else ""
            item.source_info = f"{source_tag} · {item.doc_type or 'Văn bản'}{lang_disp}"
        elif not item.error_message:
            item.source_info = "Từ tên file (không đọc được text)"

        item.proposed_name = self.build_proposal(item, rename_config)
        return item

    def execute_renames(
        self,
        items: Sequence[AdHocFileItem],
        *,
        suppress_cb: Callable[[Path], None] | None = None,
    ) -> tuple[list[tuple[Path, Path, int | None]], int, list[str]]:
        """Rename selected items in place (long-path safe) and sync SQLite/FTS/AuditLog for tracked files."""
        renamed_pairs: list[tuple[Path, Path, int | None]] = []
        skipped = 0
        errors: list[str] = []
        batch_id = new_rename_batch_id()

        for item in items:
            if not item.selected:
                continue
            src = item.file_path
            if suppress_cb is not None:
                suppress_cb(src)
            try:
                outcome = execute_file_operation(
                    FileOperationPlanItem(
                        doc_id=int(item.db_doc_id or 0),
                        source_path=src,
                        target_filename=item.proposed_name or src.name,
                    ),
                    save_mode=SAVE_MODE_IN_PLACE,
                )
            except Exception as exc:
                errors.append(f"{src.name}: {exc}")
                continue

            if outcome.dest_path is not None and suppress_cb is not None:
                suppress_cb(outcome.dest_path)

            if outcome.action == "ERROR":
                errors.append(f"{src.name}: {outcome.message}")
            elif outcome.action == "SKIPPED":
                skipped += 1
            elif outcome.dest_path is not None:
                dest = outcome.dest_path
                item.file_path = dest
                item.proposed_name = dest.name
                item.already_standardized = True
                item.selected = False
                item.source_info = "✔ Đã đổi tên xong"
                renamed_pairs.append((src, dest, item.db_doc_id))

                if item.db_doc_id is not None:
                    db_doc = self.doc_repo.get_by_id(int(item.db_doc_id))
                    if db_doc is not None:
                        st = _stat_safe(dest)
                        folder_root = Path(db_doc.folder_path)
                        try:
                            rel_path = dest.relative_to(folder_root).as_posix()
                        except ValueError:
                            rel_path = dest.name
                        self.doc_repo.mark_moved(
                            int(item.db_doc_id),
                            new_folder_id=db_doc.folder_id,
                            new_file_path=str(dest),
                            new_folder_path=db_doc.folder_path,
                            new_relative_path=rel_path,
                            new_file_name=dest.name,
                            file_size=int(st.st_size),
                            mtime_ns=int(st.st_mtime_ns),
                        )
                        self.doc_repo.sync_fts_document(int(item.db_doc_id))
                        self.audit_repo.record(
                            AuditLogEntry(
                                document_id=int(item.db_doc_id),
                                field_name="file_name",
                                action_type=AuditActionType.EDIT,
                                old_value=src.name,
                                new_value=dest.name,
                                changed_by="USER",
                                reason=tag_reason_with_batch(
                                    "Đổi tên trực tiếp từ thư mục/file bất kỳ", batch_id
                                ),
                            )
                        )
        return renamed_pairs, skipped, errors

    def undo_renames(
        self,
        renamed_pairs: Sequence[tuple[Path, Path, int | None]],
        *,
        suppress_cb: Callable[[Path], None] | None = None,
    ) -> tuple[int, list[str]]:
        """Safely restore a batch of `(old_path, new_path, db_doc_id)` back to `old_path` without overwriting."""
        restored = 0
        errors: list[str] = []
        for old_path, new_path, db_doc_id in reversed(list(renamed_pairs)):
            if not _is_file_safe(new_path):
                errors.append(f"{new_path.name}: không tìm thấy tệp để hoàn tác.")
                continue
            if _path_exists_safe(old_path):
                errors.append(f"{old_path.name}: đã tồn tại tệp trùng tên (không ghi đè).")
                continue
            try:
                if suppress_cb is not None:
                    suppress_cb(new_path)
                    suppress_cb(old_path)
                _move_file_safe(new_path, old_path)
                if db_doc_id is not None:
                    db_doc = self.doc_repo.get_by_id(int(db_doc_id))
                    if db_doc is not None:
                        st = _stat_safe(old_path)
                        folder_root = Path(db_doc.folder_path)
                        try:
                            rel_path = old_path.relative_to(folder_root).as_posix()
                        except ValueError:
                            rel_path = old_path.name
                        self.doc_repo.mark_moved(
                            int(db_doc_id),
                            new_folder_id=db_doc.folder_id,
                            new_file_path=str(old_path),
                            new_folder_path=db_doc.folder_path,
                            new_relative_path=rel_path,
                            new_file_name=old_path.name,
                            file_size=int(st.st_size),
                            mtime_ns=int(st.st_mtime_ns),
                        )
                        self.doc_repo.sync_fts_document(int(db_doc_id))
                        self.audit_repo.record(
                            AuditLogEntry(
                                document_id=int(db_doc_id),
                                field_name="file_name",
                                action_type=AuditActionType.EDIT,
                                old_value=new_path.name,
                                new_value=old_path.name,
                                changed_by="USER",
                                reason="Hoàn tác đổi tên từ thư mục/file bất kỳ",
                            )
                        )
                restored += 1
            except Exception as exc:
                errors.append(f"{new_path.name}: {exc}")
        return restored, errors
