"""Unit tests for Phase 4 Application Services (pure Python, real SQLite)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.review_service import ReviewService
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.search_service import SearchService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.application.stats_service import StatsService
from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.domain.enums import FileSyncState, ReviewStatus
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.watcher.file_readiness import FileReadinessChecker
from pdf_doc_manager.infrastructure.watcher.scanner import FolderScanner
from pdf_doc_manager.infrastructure.watcher.win_fs_utils import (
    FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS,
)
from tests.fixtures.pdf_factory import create_text_pdf


def _seed_sample_folder(tmp_path: Path, db: DatabaseManager) -> tuple[Path, int, int]:
    root = tmp_path / "docs"
    root.mkdir()
    p1 = create_text_pdf(
        root / "qd_125.pdf",
        [
            [
                "UY BAN NHAN DAN THANH PHO HA NOI",
                "So: 125/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "QUYET DINH",
                "Ve viec phe duyet du toan thiet ke metro 2",
                "Kinh gui: Bo Giao thong van tai; Ban Quan ly du an.",
                "CHU TICH",
                "Nguyen Van An",
            ]
        ],
    )
    p2 = create_text_pdf(
        root / "cv_200.pdf",
        [
            [
                "BO TAI CHINH",
                "So: 200/CV-BTC",
                "Ha Noi, ngay 18 thang 05 nam 2026",
                "V/v huong dan thanh toan von ODA",
                "Kinh gui: Uy ban nhan dan Ha Noi.",
            ]
        ],
    )
    ScanService(db).scan_folder_path(root)
    doc_repo = DocumentRepository(db)
    d1 = doc_repo.get_by_path(str(p1.resolve()))
    d2 = doc_repo.get_by_path(str(p2.resolve()))
    assert d1 is not None and d1.id is not None
    assert d2 is not None and d2.id is not None

    ext = ExtractionService(db)
    ext.extract_document(d1.id)
    ext.extract_document(d2.id)
    return root, d1.id, d2.id


def test_document_search_review_stats_folder_and_settings_services(
    tmp_path: Path,
    tmp_config: AppConfig,
    initialized_db: DatabaseManager,
) -> None:
    root, id1, id2 = _seed_sample_folder(tmp_path, initialized_db)

    settings_svc = SettingsService(initialized_db, tmp_config)
    proj_id = settings_svc.upsert_project("METRO-2", "Dự án Metro số 2")
    settings_svc.add_project_alias(proj_id, "metro 2")
    settings_svc.set_ui_setting("font_size_pt", 11)
    assert settings_svc.get_ui_setting("font_size_pt") == 11
    settings_svc.save_config()

    doc_svc = DocumentService(initialized_db)
    rows, total, _ = doc_svc.list_documents(DocumentFilter(doc_type="Quyết định"))
    assert total == 1
    assert rows[0].id == id1

    # Render PNG read-only
    png_bytes, err = doc_svc.render_pdf_page(id1, 1, dpi=100)
    assert err is None and png_bytes is not None and len(png_bytes) > 100

    # FTS5 SearchService (no accent + partial + scoped)
    search_svc = SearchService(initialized_db)
    hits_no_acc = search_svc.search("phe duyet du toan")
    assert any(h.document.id == id1 for h in hits_no_acc)
    hits_rcpt = search_svc.search("Bo Giao thong", field_scope="recipients_to")
    assert any(h.document.id == id1 for h in hits_rcpt)

    # ReviewService: edit, lock, verify, restore, re-extract preservation
    rev_svc = ReviewService(initialized_db)
    q_rows, q_total, _ = rev_svc.list_review_queue()
    assert q_total >= 1 and len(q_rows) == q_total

    rev_svc.edit_field(id1, "doc_number", "125/QĐ-CHÍNH-SỬA", lock=True)
    rev_svc.edit_project(id1, proj_id, lock=True)
    rev_svc.mark_verified(id1, lock_fields=["doc_number"])

    detail = doc_svc.get_document_detail(id1)
    assert detail is not None
    assert detail.document.doc_number == "125/QĐ-CHÍNH-SỬA"
    assert detail.document.project_id == proj_id
    assert detail.document.review_status == ReviewStatus.HUMAN_VERIFIED
    assert any(a.action_type.value == "VERIFY" for a in detail.audit_logs)

    # Re-extraction must NOT overwrite locked doc_number or project or HUMAN_VERIFIED
    ExtractionService(initialized_db).extract_document(id1)
    after = doc_svc.get_document_detail(id1)
    assert after is not None
    assert after.document.doc_number == "125/QĐ-CHÍNH-SỬA"
    assert after.document.project_id == proj_id
    assert after.document.review_status == ReviewStatus.HUMAN_VERIFIED

    # Restore original restores raw value
    rev_svc.restore_original(id1, "doc_number", unlock=True)
    restored = doc_svc.get_document_detail(id1)
    assert restored is not None
    assert restored.document.doc_number == "125/QD-UBND"

    # StatsService returns real SQLite counts
    stats = StatsService(initialized_db).get_dashboard_stats()
    assert stats.total_docs == 2
    assert stats.extracted_docs == 2
    assert stats.total_projects == 1
    assert stats.verified_count >= 1

    # FolderService safe remove does not delete files on disk
    folder_svc = FolderService(initialized_db)
    summaries = folder_svc.list_folders_with_stats()
    assert len(summaries) == 1
    assert summaries[0].ready_files == 2
    fid = summaries[0].folder.id
    assert fid is not None
    folder_svc.remove_folder(fid)
    assert (root / "qd_125.pdf").exists()


def test_online_only_google_drive_refuses_render_and_tracks_state(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    gdrive = tmp_path / "My Drive" / "HoSo"
    gdrive.mkdir(parents=True)
    online_pdf = create_text_pdf(gdrive / "cloud_only.pdf", [["Placeholder"]])

    # Simulate Windows Google Drive ONLINE_ONLY attribute
    checker = FileReadinessChecker(
        attr_getter=lambda p: FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    )
    ScanService(initialized_db, scanner=FolderScanner(checker)).scan_folder_path(gdrive)

    doc_repo = DocumentRepository(initialized_db)
    doc = doc_repo.get_by_path(str(online_pdf.resolve()))
    assert doc is not None and doc.id is not None
    assert doc.file_sync_state == FileSyncState.ONLINE_ONLY

    # Render must refuse safely without attempting download or raising
    png, err = DocumentService(initialized_db).render_pdf_page(doc.id, 1)
    assert png is None and err is not None and "ONLINE_ONLY" in err

    summaries = FolderService(initialized_db).list_folders_with_stats()
    assert len(summaries) == 1
    assert summaries[0].online_only_files == 1
    assert summaries[0].error_files == 0
