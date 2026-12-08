"""Unit & UI tests for v1.4.15: Scoped Doc-Number/Content search, Clipboard CF_HDROP, Drag-Drop & External AI transfer."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.document_service import DocumentFilter, DocumentService
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import DocumentRecord, PageContent, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.external_ai_transfer import (
    EXTERNAL_AI_TARGETS,
    build_ai_prompt_context,
    copy_file_paths_to_clipboard,
    copy_files_to_clipboard,
    create_file_drag_mime_data,
    open_external_ai_with_files,
)
from pdf_doc_manager.ui.models.document_table_model import DocumentTableModel
from pdf_doc_manager.ui.views.documents_view import DocumentsView


def _seed_two_docs(tmp_path: Path, db: DatabaseManager) -> tuple[DocumentRecord, DocumentRecord]:
    folder_repo = FolderRepository(db)
    doc_repo = DocumentRepository(db)

    fdir = tmp_path / "DuAnMau"
    fdir.mkdir(exist_ok=True)
    folder = folder_repo.ensure_folder(WatchedFolder(path=str(fdir), display_name="Dự án mẫu"))
    assert folder.id is not None

    p1 = fdir / "PLHD_1508-SH-MP_XDSongHong-MinhPhat_Dieu-chinh-HD.pdf"
    p2 = fdir / "260822_CV_429-BQLDA_Phe-duyet-bien-phap-thi-cong.pdf"
    p1.write_bytes(b"%PDF-1.4 doc1")
    p2.write_bytes(b"%PDF-1.4 doc2")

    id1 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=p1.name,
            file_path=str(p1),
            file_name=p1.name,
            file_size=13,
            mtime_ns=1,
            sha256="1" * 64,
            page_count=2,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_number="1508/PLHĐ/SH-MP",
            doc_number_normalized="1508/PLHD/SH-MP",
            issue_date="2026-08-15",
            doc_type="Phụ lục hợp đồng",
            issuer_name="Công ty CP Xây dựng Sông Hồng - Công ty TNHH Minh Phát",
            summary="Điều chỉnh đơn giá vật liệu cát đá gói thầu số 01",
            review_status=ReviewStatus.AUTO_VERIFIED,
        ),
        pages=[
            PageContent(
                page_number=1,
                raw_text="Nội dung chi tiết điều chỉnh tiến độ cung cấp vật liệu bê tông nhựa nóng.",
                text_source=TextSource.PDF_TEXT,
            )
        ],
        sync_fts=True,
    )
    id2 = doc_repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            folder_path=str(fdir),
            relative_path=p2.name,
            file_path=str(p2),
            file_name=p2.name,
            file_size=13,
            mtime_ns=2,
            sha256="2" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_number="429/BQLDA-KT",
            doc_number_normalized="429/BQLDA-KT",
            issue_date="2026-08-22",
            doc_type="Công văn",
            issuer_name="Ban Quản lý dự án mẫu",
            summary="Phê duyệt biện pháp thi công cầu vượt số 1508",
            review_status=ReviewStatus.AUTO_VERIFIED,
        ),
        pages=[
            PageContent(
                page_number=1,
                raw_text="Triển khai biện pháp thi công lao dầm cầu vượt theo hồ sơ thiết kế.",
                text_source=TextSource.PDF_TEXT,
            )
        ],
        sync_fts=True,
    )
    d1 = doc_repo.get_by_id(id1)
    d2 = doc_repo.get_by_id(id2)
    assert d1 is not None and d2 is not None
    return d1, d2


def test_scoped_search_by_doc_number_vs_content(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """quick_search_scope separates DOC_NUMBER from CONTENT while ALL matches both."""
    d1, d2 = _seed_two_docs(tmp_path, initialized_db)
    svc = DocumentService(initialized_db)

    # 1. ALL finds "1508" in BOTH d1 (doc_number) and d2 (summary contains '1508')
    rows_all, total_all, _ = svc.list_documents(
        DocumentFilter(quick_search="1508", quick_search_scope="ALL")
    )
    assert total_all == 2
    assert {r.id for r in rows_all} == {d1.id, d2.id}

    # 2. DOC_NUMBER finds ONLY d1 ("1508/PLHĐ/SH-MP"), NOT d2 whose summary mentions 1508
    rows_num, total_num, _ = svc.list_documents(
        DocumentFilter(quick_search="1508", quick_search_scope="DOC_NUMBER")
    )
    assert total_num == 1
    assert rows_num[0].id == d1.id

    # 3. CONTENT searches full PDF text (unaccented!) and summary
    rows_cnt, total_cnt, _ = svc.list_documents(
        DocumentFilter(quick_search="be tong nhua nong", quick_search_scope="CONTENT")
    )
    assert total_cnt == 1
    assert rows_cnt[0].id == d1.id

    rows_cnt2, total_cnt2, _ = svc.list_documents(
        DocumentFilter(quick_search="lao dam cau vuot", quick_search_scope="CONTENT")
    )
    assert total_cnt2 == 1
    assert rows_cnt2[0].id == d2.id


def test_clipboard_cf_hdrop_external_ai_launch_and_prompt_builder(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """Copying PDF files puts pure file URLs (`CF_HDROP`) on Clipboard for direct Ctrl+V in Gemini/ChatGPT."""
    app = QApplication.instance() or QApplication([])
    d1, d2 = _seed_two_docs(tmp_path, initialized_db)

    # 1. Copy 2 PDF files to Clipboard -> pure file URLs, NO plain text hijack
    ok, count, msg = copy_files_to_clipboard([d1.file_path, d2.file_path])
    assert ok is True and count == 2
    assert "Ctrl+V" in msg
    cb = QApplication.clipboard()
    assert cb is not None
    mime = cb.mimeData()
    assert mime is not None and mime.hasUrls()
    urls = [Path(u.toLocalFile()).resolve() for u in mime.urls()]
    assert urls == [Path(d1.file_path).resolve(), Path(d2.file_path).resolve()]

    # 2. Open external AI copies file(s) AND opens target URL
    opened_urls: list[str] = []
    ok_ai, cnt_ai, msg_ai = open_external_ai_with_files(
        "gemini",
        [d1.file_path],
        url_opener=lambda u: opened_urls.append(u) or True,
    )
    assert ok_ai is True and cnt_ai == 1
    assert opened_urls == [EXTERNAL_AI_TARGETS["gemini"][1]]
    assert "Gemini" in msg_ai

    opened_urls.clear()
    ok_gpt, cnt_gpt, msg_gpt = open_external_ai_with_files(
        "chatgpt",
        [d1.file_path, d2.file_path],
        url_opener=lambda u: opened_urls.append(u) or True,
    )
    assert ok_gpt is True and cnt_gpt == 2
    assert opened_urls == [EXTERNAL_AI_TARGETS["chatgpt"][1]]
    assert "ChatGPT" in msg_gpt

    # 3. Copy plain paths
    ok_p, cnt_p, _ = copy_file_paths_to_clipboard([d1.file_path])
    assert ok_p is True and cnt_p == 1
    assert Path(cb.text().strip()) == Path(d1.file_path)

    # 4. Prompt builder includes metadata + page text excerpt
    prompt = build_ai_prompt_context(
        [d1],
        page_texts_by_doc={int(d1.id or 0): "Điều khoản thanh toán trong vòng 15 ngày."},
    )
    assert "1508/PLHĐ/SH-MP" in prompt
    assert "Điều chỉnh đơn giá vật liệu" in prompt
    assert "Điều khoản thanh toán" in prompt

    # 5. Missing file returns safe error
    ok_miss, cnt_miss, _ = copy_files_to_clipboard([tmp_path / "does_not_exist.pdf"])
    assert ok_miss is False and cnt_miss == 0
    assert create_file_drag_mime_data([tmp_path / "does_not_exist.pdf"]) is None
    app.processEvents()


def test_table_model_drag_mime_data_and_documents_view_ai_actions(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    """DocumentTableModel produces file URLs on drag; DocumentsView exposes scoped search & 1-click AI transfer."""
    app = QApplication.instance() or QApplication([])
    d1, d2 = _seed_two_docs(tmp_path, initialized_db)

    model = DocumentTableModel()
    model.update_data([d1, d2], {})

    # Dragging row 0 without checkboxes exports d1's file URL
    idx0 = model.index(0, 2)
    mime0 = model.mimeData([idx0])
    assert mime0.hasUrls()
    assert [Path(u.toLocalFile()).resolve() for u in mime0.urls()] == [Path(d1.file_path).resolve()]

    # Checking BOTH rows [✓] exports BOTH files on drag
    assert d1.id is not None and d2.id is not None
    model.set_document_checked(d1.id, True)
    model.set_document_checked(d2.id, True)
    mime_both = model.mimeData([idx0])
    assert [Path(u.toLocalFile()).resolve() for u in mime_both.urls()] == [
        Path(d1.file_path).resolve(),
        Path(d2.file_path).resolve(),
    ]

    # DocumentsView integration check
    svc = DocumentService(initialized_db)
    view = DocumentsView(svc)
    assert view.table.dragEnabled() is True
    assert view.cmb_search_scope.count() == 3

    opened: list[str] = []
    ok, cnt, msg = view.send_selected_to_external_ai(
        "gemini",
        [d1],
        url_opener=lambda u: opened.append(u) or True,
    )
    assert ok is True and cnt == 1
    assert opened == [EXTERNAL_AI_TARGETS["gemini"][1]]
    assert view.lbl_transfer_toast.isVisible() or bool(view.lbl_transfer_toast.text())
    assert "Gemini" in msg

    ok_pr, _ = view.copy_selected_ai_prompt_to_clipboard([d1])
    assert ok_pr is True
    cb = QApplication.clipboard()
    assert cb is not None and "bê tông nhựa nóng" in cb.text()

    view.shutdown_async()
    view.close()
    app.processEvents()
