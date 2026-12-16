"""Tests for v2.0.5 lean personal optimizations:
- Migration 011 SQLite performance indexes
- Reference Chain enhancements (DIEU_CHINH, CN red-header, contracts, standards, Decree-30 citation formatter)
- Audit / Inspection Excel export (Tổng hợp kiểm kê sheet + relative links)
- Auto-safety backup checkpoints with rotation
- Free Proxy prompt sync & clean AI model fallback chain
"""

from __future__ import annotations

from pathlib import Path
import time

import openpyxl

from pdf_doc_manager.application.backup_service import BackupService
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import (
    EXTRACTION_PIPELINE_VERSION,
    FAST_SCAN_GEMINI_MODELS,
)
from pdf_doc_manager.domain.enums import (
    FileSyncState,
    PdfType,
    ReviewStatus,
    TextQualityStatus,
)
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories.document_repo import DocumentRepository
from pdf_doc_manager.infrastructure.db.repositories.folder_repo import FolderRepository
from pdf_doc_manager.infrastructure.export.excel_exporter import AUDIT_EXPORT_COLUMN_KEYS
from pdf_doc_manager.infrastructure.extraction.reference_linker import (
    REL_CAN_CU,
    REL_DIEU_CHINH,
    LinkedDocumentEntry,
    ReferenceChainSummary,
    extract_document_citations,
    format_decree30_citation_clauses,
)


def test_migration_011_creates_performance_indexes(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "perf.db")
    db.initialize()
    try:
        with db.read_connection() as conn:
            names = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
        assert "idx_documents_first_seen_id" in names
        assert "idx_documents_updated_at" in names
        assert "idx_documents_file_name" in names
        assert "idx_audit_logs_doc_field_id" in names
    finally:
        db.close()


def test_reference_linker_dieu_chinh_cn_contracts_standards_and_decree30_copy() -> None:
    text = (
        "Điều chỉnh Quyết định số 2132/QĐ-BXD ngày 11/12/2026 của Bộ Xây dựng;\n"
        "Căn cứ văn bản số 四院老河海研〔2026〕068号 của Viện 4;\n"
        "Thực hiện Hợp đồng tư vấn số 11-2026-HDTV và tiêu chuẩn TB 10093-2017."
    )
    cites = extract_document_citations(text, own_doc_number="999/BQLDA-DA5")
    by_norm = {c.cited_doc_number_normalized: c for c in cites}

    assert "2132/QĐ-BXD" in by_norm
    assert by_norm["2132/QĐ-BXD"].relation_type == REL_DIEU_CHINH
    assert "四院老河海研〔2026〕068号" in by_norm
    assert by_norm["四院老河海研〔2026〕068号"].relation_type == REL_CAN_CU
    assert "11-2026-HDTV" in by_norm
    assert "TB 10093-2017" in by_norm

    cur_doc = DocumentRecord(
        id=10,
        folder_id=1,
        file_path="a.pdf",
        folder_path=".",
        relative_path="a.pdf",
        file_name="a.pdf",
        file_size=1,
        mtime_ns=1,
        sha256="x",
        doc_type="Thông báo",
        doc_number="712/TB-BXD",
        issue_date="2026-12-14",
        issuer_name="Bộ Xây dựng",
        summary="V/v Kết luận của Bộ trưởng tại cuộc họp về DATP2",
    )
    chain = ReferenceChainSummary(
        document_id=10,
        parent_references=[
            LinkedDocumentEntry(
                link_id=1,
                source_doc_id=10,
                target_doc_id=2,
                cited_doc_number="2132/QĐ-BXD",
                relation_type=REL_DIEU_CHINH,
                context="",
                role="PARENT_REF",
                linked_doc_id=2,
                linked_doc_number="2132/QĐ-BXD",
                linked_doc_type="Quyết định",
                linked_issue_date="2026-12-11",
                linked_issuer="Bộ Xây dựng",
                linked_summary="Điều chỉnh kế hoạch đầu tư",
            )
        ],
    )
    clauses = format_decree30_citation_clauses(cur_doc, chain)
    assert "- Căn cứ Thông báo số 712/TB-BXD ngày 14/12/2026 của Bộ Xây dựng về việc" in clauses
    assert "- Căn cứ Quyết định số 2132/QĐ-BXD ngày 11/12/2026 của Bộ Xây dựng về việc điều chỉnh kế hoạch đầu tư;" in clauses


def test_audit_excel_export_creates_summary_sheet_and_relative_links(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "audit.db")
    db.initialize()
    try:
        folder_repo = FolderRepository(db)
        doc_repo = DocumentRepository(db)
        sub = tmp_path / "01_Phap_ly"
        sub.mkdir()
        pdf_file = sub / "261214_TB_712-TB-BXD_Ket luan cua Bo truong.pdf"
        pdf_file.write_bytes(b"%PDF-1.4\n")

        folder = folder_repo.ensure_folder(WatchedFolder(path=str(tmp_path)))
        assert folder.id is not None
        doc_repo.upsert_document(
            DocumentRecord(
                folder_id=folder.id,
                file_path=str(pdf_file),
                folder_path=str(sub),
                relative_path=f"01_Phap_ly/{pdf_file.name}",
                file_name=pdf_file.name,
                file_size=10,
                mtime_ns=1,
                sha256="abc123",
                file_sync_state=FileSyncState.READY,
                page_count=3,
                pdf_type=PdfType.TEXT,
                text_quality_status=TextQualityStatus.GOOD,
                doc_type="Thông báo",
                doc_number="712/TB-BXD",
                issue_date="2026-12-14",
                issuer_name="Bộ Xây dựng",
                summary="Kết luận của Bộ trưởng",
                document_group="Pháp lý",
                review_status=ReviewStatus.AUTO_VERIFIED,
            )
        )

        out_xlsx = tmp_path / "Bang_ke_kiem_toan.xlsx"
        svc = ExcelExportService(db)
        res = svc.export(
            ExcelExportRequest(
                output_path=out_xlsx,
                export_all=True,
                selected_columns=list(AUDIT_EXPORT_COLUMN_KEYS),
                use_relative_links=True,
                include_audit_summary_sheet=True,
            )
        )
        assert res.exported_count == 1
        assert out_xlsx.is_file()

        wb = openpyxl.load_workbook(out_xlsx)
        try:
            assert wb.sheetnames[0] == "Tổng hợp kiểm kê"
            assert "Danh mục tài liệu" in wb.sheetnames
            ws_sum = wb["Tổng hợp kiểm kê"]
            assert "KIỂM KÊ HỒ SƠ" in str(ws_sum["A1"].value)
            ws_cat = wb["Danh mục tài liệu"]
            link_cell = ws_cat.cell(row=2, column=len(AUDIT_EXPORT_COLUMN_KEYS))
            assert link_cell.hyperlink is not None
            assert "01_Phap_ly" in str(link_cell.hyperlink.target)
        finally:
            wb.close()
    finally:
        db.close()


def test_auto_safety_checkpoint_backup_and_rotation(tmp_path: Path) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "app_data")
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path)
    db.initialize()
    try:
        svc = BackupService(db, cfg)
        created = []
        for idx in range(4):
            r = svc.create_auto_safety_checkpoint(f"bulk_{idx}", max_keep=2)
            assert r is not None and r.zip_path.is_file()
            created.append(r.zip_path)
            time.sleep(0.05)

        ckpt_dir = svc.default_backup_dir() / "auto_checkpoints"
        remaining = list(ckpt_dir.glob("AutoCheckpoint_*.zip"))
        assert len(remaining) == 2
        ver = svc.verify_backup(remaining[0])
        assert ver.is_valid is True
    finally:
        db.close()


def test_proxy_prompt_synced_and_no_dead_models() -> None:
    worker_js = (
        Path(__file__).resolve().parents[2] / "cloudflare_proxy" / "worker.js"
    ).read_text(encoding="utf-8")
    assert "document_language" in worker_js
    assert "Tiêu chuẩn" in worker_js
    assert "Bảng biểu" in worker_js
    assert "gemini-3.8-flash-lite" not in FAST_SCAN_GEMINI_MODELS
    assert "gemini-3.5-flash-lite" not in FAST_SCAN_GEMINI_MODELS
    assert tuple(int(x) for x in EXTRACTION_PIPELINE_VERSION.split(".")) >= (3, 11, 0)
