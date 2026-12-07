"""v1.4.8: New-document notifications show WHAT the document is + the proposed standard filename."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.notification_service import (
    NotificationService,
    build_project_notifications,
    describe_document_for_notification,
)
from pdf_doc_manager.domain.enums import FileSyncState, PdfType
from pdf_doc_manager.domain.models import DocumentRecord, WatchedFolder
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository, FolderRepository
from pdf_doc_manager.ui.widgets.notification_drawer import ProjectNotificationCenterDrawer


def _add(repo: DocumentRepository, folder_id: int, root: Path, name: str, idx: int, **meta) -> int:
    p = root / name
    p.write_bytes(b"%PDF-1.4 " + str(idx).encode())
    return repo.upsert_document(
        DocumentRecord(
            folder_id=folder_id,
            file_path=str(p),
            folder_path=str(root),
            relative_path=name,
            file_name=name,
            file_size=p.stat().st_size,
            mtime_ns=p.stat().st_mtime_ns,
            sha256=f"{idx:064x}",
            page_count=1,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            **meta,
        ),
        pages=None,
        sync_fts=False,
    )


def test_new_doc_notification_includes_document_info_and_rename_proposal(
    qtbot, tmp_path: Path, initialized_db: DatabaseManager
) -> None:
    root = tmp_path / "DuAnMau"
    root.mkdir()
    fid = FolderRepository(initialized_db).add_folder(
        WatchedFolder(path=str(root), display_name="Dự án Mẫu", project_name="Dự án Mẫu")
    )
    repo = DocumentRepository(initialized_db)
    raw_id = _add(
        repo, fid, root, "scan 0012.pdf", 1,
        doc_type="Công văn", doc_number="128/BQLDA-KT", issue_date="2026-05-18",
        summary="V/v thẩm định hồ sơ thiết kế bản vẽ thi công gói thầu XL-01",
    )
    std_id = _add(
        repo, fid, root, "260520_QD_55-QD-UBND_Phe-duyet.pdf", 2,
        doc_type="Quyết định", doc_number="55/QĐ-UBND", issue_date="2026-05-20",
        summary="Phê duyệt dự toán",
    )

    alerts = build_project_notifications(initialized_db, [raw_id, std_id])
    assert len(alerts) == 1
    it = alerts[0]
    assert len(it.doc_previews) == 2
    first = it.doc_previews[0]
    assert "Công văn 128/BQLDA-KT (18/05/2026)" in first
    assert "thẩm định hồ sơ" in first
    assert "Đề xuất tên: 260518_CV_128-BQLDA-KT_" in first
    # Already-standardized file → described, but no rename proposal
    assert "Quyết định 55/QĐ-UBND (20/05/2026)" in it.doc_previews[1]
    assert "Đề xuất tên" not in it.doc_previews[1]

    assert it.format_toast_message() == "[Dự án Mẫu] +2 văn bản mới"
    msg = it.format_toast_body()
    assert "+2 văn bản mới" in msg
    assert "📄 Công văn 128/BQLDA-KT" in msg
    assert "(+1 văn bản khác)" in msg

    # Persist → reload rebuilds previews from current metadata
    svc = NotificationService()
    svc.notify_project_alerts(alerts, db=initialized_db)
    loaded = NotificationService.load_persisted_project_notifications(initialized_db)
    assert loaded and loaded[0].doc_previews and "Đề xuất tên" in loaded[0].doc_previews[0]

    # Notification drawer shows the per-document lines
    drawer = ProjectNotificationCenterDrawer()
    qtbot.addWidget(drawer)
    drawer.set_notifications(alerts)
    group = drawer.tree.topLevelItem(0)
    text = group.child(0).text(0)
    assert "Công văn 128/BQLDA-KT" in text and "Đề xuất tên" in text


def test_describe_document_without_metadata_falls_back_to_filename() -> None:
    doc = DocumentRecord(
        folder_id=1, file_path="C:/x/abc.pdf", folder_path="C:/x", relative_path="abc.pdf",
        file_name="abc.pdf", file_size=1, mtime_ns=1, sha256="0" * 64,
    )
    headline, proposal = describe_document_for_notification(doc)
    assert headline == "abc.pdf"
    assert proposal is None
