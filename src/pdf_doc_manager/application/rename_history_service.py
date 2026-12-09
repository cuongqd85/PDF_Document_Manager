"""Rename batch history & safe Undo (v1.4.6).

Every file rename performed by the app writes a `document_audit_logs` row
(`field_name = 'file_name'`, `old_value -> new_value`). This service groups those rows
into batches (by explicit `[batch:...]` tag, or for legacy rows by identical reason +
close timestamps) and can restore the previous filenames safely:

- Never overwrites an existing file (conflicts are skipped and reported).
- Skips documents renamed again afterwards (current name != batch `new_value`).
- Skips archive MOVE operations (original folder is unknown) instead of guessing.
"""

from __future__ import annotations

import os
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pdf_doc_manager.application.file_renamer import (
    _is_file_safe,
    _move_file_safe,
    _path_exists_safe,
    _stat_safe,
)
from pdf_doc_manager.domain.enums import AuditActionType
from pdf_doc_manager.domain.models import AuditLogEntry
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.rename_history")

UNDO_REASON_PREFIX = "Hoàn tác đổi tên"
_BATCH_TAG_RE = re.compile(r"\[batch:([A-Za-z0-9_\-]+)\]")
_LEGACY_GAP_SECONDS = 120.0


def new_rename_batch_id() -> str:
    """Return a short sortable batch id, e.g. `20261207T110443-a1b2c3`."""
    return f"{datetime.now().strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"


def tag_reason_with_batch(reason: str, batch_id: str) -> str:
    return f"{reason} [batch:{batch_id}]"


def _strip_batch_tag(reason: str | None) -> str:
    return _BATCH_TAG_RE.sub("", reason or "").strip()


def _parse_ts(value: str | None) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass(slots=True)
class RenameBatchEntry:
    audit_id: int
    document_id: int
    old_name: str
    new_name: str


@dataclass(slots=True)
class RenameBatch:
    key: str
    reason: str
    started_at: datetime | None
    finished_at: datetime | None
    entries: list[RenameBatchEntry] = field(default_factory=list)
    undoable_count: int = 0

    @property
    def total(self) -> int:
        return len(self.entries)

    @property
    def is_archive_move(self) -> bool:
        return "ARCHIVE" in self.reason.upper() and "MOVED" in self.reason.upper()

    def label(self) -> str:
        when = (
            self.finished_at.astimezone().strftime("%d/%m/%Y %H:%M:%S")
            if self.finished_at is not None
            else "?"
        )
        return (
            f"{when} — {self.total} tệp ({self.undoable_count} có thể hoàn tác) — {self.reason}"
        )


@dataclass(slots=True)
class UndoOutcome:
    restored: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    skipped_details: list[str] = field(default_factory=list)


class RenameHistoryService:
    """Lists rename batches from the audit log and restores previous filenames safely."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.audit_repo = AuditRepository(db)
        self.doc_repo = DocumentRepository(db)

    def list_batches(self, *, max_batches: int = 15, scan_limit: int = 20000) -> list[RenameBatch]:
        rows = self.audit_repo.list_file_name_changes(limit=scan_limit)
        batches: list[RenameBatch] = []
        current: RenameBatch | None = None
        last_ts: datetime | None = None

        for row in rows:  # newest first
            reason_raw = row.reason or ""
            if reason_raw.startswith(UNDO_REASON_PREFIX):
                continue
            if not row.old_value or not row.new_value or row.old_value == row.new_value:
                continue
            tag_match = _BATCH_TAG_RE.search(reason_raw)
            base_reason = _strip_batch_tag(reason_raw) or "Đổi tên"
            ts = _parse_ts(row.created_at)
            key = f"batch:{tag_match.group(1)}" if tag_match else None

            same_batch = False
            if current is not None:
                if key is not None:
                    same_batch = current.key == key
                elif not current.key.startswith("batch:") and current.reason == base_reason:
                    if ts is None or last_ts is None:
                        same_batch = True
                    else:
                        same_batch = abs((last_ts - ts).total_seconds()) <= _LEGACY_GAP_SECONDS

            if not same_batch:
                if len(batches) >= max_batches:
                    break
                current = RenameBatch(
                    key=key or f"legacy:{row.id}",
                    reason=base_reason,
                    started_at=ts,
                    finished_at=ts,
                )
                batches.append(current)
            assert current is not None
            current.entries.append(
                RenameBatchEntry(
                    audit_id=int(row.id or 0),
                    document_id=int(row.document_id),
                    old_name=str(row.old_value),
                    new_name=str(row.new_value),
                )
            )
            if ts is not None:
                current.started_at = ts
            last_ts = ts

        for b in batches:
            b.undoable_count = 0 if b.is_archive_move else self._count_undoable(b)
        return batches

    def _count_undoable(self, batch: RenameBatch) -> int:
        cnt = 0
        for entry in batch.entries:
            doc = self.doc_repo.get_by_id(entry.document_id)
            if doc is not None and os.path.normcase(doc.file_name) == os.path.normcase(entry.new_name):
                cnt += 1
        return cnt

    def find_batch(self, key: str) -> RenameBatch | None:
        for b in self.list_batches(max_batches=50):
            if b.key == key:
                return b
        return None

    def undo_batch(
        self,
        batch: RenameBatch | str,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
    ) -> UndoOutcome:
        target = self.find_batch(batch) if isinstance(batch, str) else batch
        outcome = UndoOutcome()
        if target is None:
            outcome.errors.append("Không tìm thấy lô đổi tên cần hoàn tác.")
            return outcome
        if target.is_archive_move:
            outcome.errors.append(
                "Lô này đã DI CHUYỂN tệp sang kho lưu trữ khác thư mục — không thể tự hoàn tác an toàn."
            )
            return outcome

        undo_reason = f"{UNDO_REASON_PREFIX} (lô {target.key})"
        for entry in target.entries:
            doc = self.doc_repo.get_by_id(entry.document_id)
            if doc is None:
                outcome.skipped += 1
                outcome.skipped_details.append(f"#{entry.document_id}: không còn trong CSDL")
                continue
            cur = Path(doc.file_path)
            if os.path.normcase(cur.name) != os.path.normcase(entry.new_name):
                outcome.skipped += 1
                outcome.skipped_details.append(f"{cur.name}: đã đổi tên khác sau lô này")
                continue
            if not _is_file_safe(cur):
                outcome.skipped += 1
                outcome.skipped_details.append(f"{cur.name}: không tìm thấy tệp trên ổ đĩa")
                continue
            dest = cur.parent / Path(entry.old_name).name
            if _path_exists_safe(dest):
                outcome.skipped += 1
                outcome.skipped_details.append(f"{dest.name}: đã tồn tại tệp trùng tên (không ghi đè)")
                continue
            try:
                if suppress_cb is not None:
                    suppress_cb(cur)
                    suppress_cb(dest)
                _move_file_safe(cur, dest)
                st = _stat_safe(dest)
                try:
                    rel_path = dest.relative_to(Path(doc.folder_path)).as_posix()
                except ValueError:
                    rel_path = dest.name
                self.doc_repo.mark_moved(
                    doc.id,  # type: ignore[arg-type]
                    new_folder_id=doc.folder_id,
                    new_file_path=str(dest),
                    new_folder_path=doc.folder_path,
                    new_relative_path=rel_path,
                    new_file_name=dest.name,
                    file_size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                )
                self.doc_repo.sync_fts_document(int(doc.id))  # type: ignore[arg-type]
                self.audit_repo.record(
                    AuditLogEntry(
                        document_id=int(doc.id),  # type: ignore[arg-type]
                        field_name="file_name",
                        action_type=AuditActionType.EDIT,
                        old_value=cur.name,
                        new_value=dest.name,
                        changed_by="USER",
                        reason=undo_reason,
                    )
                )
                outcome.restored += 1
            except Exception as exc:  # pragma: no cover - OS specific failures
                outcome.errors.append(f"{cur.name}: {exc}")
        logger.info(
            "Hoàn tác lô đổi tên %s: khôi phục=%d, bỏ qua=%d, lỗi=%d",
            target.key,
            outcome.restored,
            outcome.skipped,
            len(outcome.errors),
        )
        return outcome
