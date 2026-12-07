"""Duplicate PDF detection, best-copy recommendation, and safe cleanup service (v1.4.4).

Two-tier duplicate detection:
  1. `EXACT_SHA256`: Byte-for-byte identical files (`sha256` identical, COUNT >= 2).
     Automatically scores copies and recommends 1 best copy to KEEP while flagging
     redundant copies for safe deletion.
  2. `SAME_DOC_METADATA`: Same normalized `doc_number_normalized` + `issue_date`
     with different `sha256` (e.g., blurry scan vs. VGCA digitally signed PDF).
     Flagged for side-by-side visual PDF comparison — NEVER auto-selected for deletion.

Hard safety invariants:
  - NEVER deletes all copies of any duplicate group (at least 1 copy is always protected).
  - Default action sends files to Windows Recycle Bin (`FOF_ALLOWUNDO`) via built-in
    `ctypes` + `shell32.SHFileOperationW` (zero external dependencies).
  - Alternative modes: Quarantine (`_TrungLap_ChoXoa/`) or DB-only removal.
  - Repairs surviving sibling DB rows (`is_duplicate_content = 0`, strips stale
    `DUPLICATE_CONTENT` warning) after cleanup.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import re
import shutil
import sys
from typing import Callable, Sequence

from pdf_doc_manager.application.file_renamer import is_standardized_filename
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, WarningCode
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories.document_repo import DocumentRepository

logger = logging.getLogger(__name__)

GROUP_KIND_EXACT_SHA256 = "EXACT_SHA256"
GROUP_KIND_SAME_DOC_METADATA = "SAME_DOC_METADATA"

ACTION_RECYCLE_BIN = "RECYCLE_BIN"
ACTION_QUARANTINE = "QUARANTINE"
ACTION_DB_ONLY = "DB_ONLY"

VALID_CLEANUP_ACTIONS = (ACTION_RECYCLE_BIN, ACTION_QUARANTINE, ACTION_DB_ONLY)
QUARANTINE_DIR_NAME = "_TrungLap_ChoXoa"

_ARCHIVE_SUBFOLDER_RE = re.compile(r"^0[1-9]_[A-Za-z]", re.IGNORECASE)
_INBOX_OR_TEMP_RE = re.compile(
    r"(?:^|[\\/])(?:00_inbox|inbox|temp|tmp|downloads?|ban\s*nhap|_trunglap)",
    re.IGNORECASE,
)
_COPY_SUFFIX_RE = re.compile(
    r"(?:\s*\(\d+\)|\s*-\s*copy(?:\s*\(\d+\))?|\s*_copy\d*|\s*ban\s*sao)\s*$",
    re.IGNORECASE,
)

# Windows SHFileOperationW constants
_FO_DELETE = 3
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040
_FOF_NOERRORUI = 0x0400


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


def send_file_to_recycle_bin(path: Path) -> bool:
    """Move `path` to the Windows Recycle Bin safely (`FOF_ALLOWUNDO`).

    Returns True if moved successfully or if the file already does not exist on disk.
    Never permanently unlinks files on Windows.
    """
    target = Path(path)
    if not target.exists():
        return True
    if sys.platform != "win32":
        logger.warning("send_file_to_recycle_bin called on non-Windows platform: %s", target)
        return False
    try:
        resolved = str(target.resolve())
        # SHFileOperationW requires a double-null-terminated string for pFrom
        buf = ctypes.create_unicode_buffer(resolved + "\0")
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = _FO_DELETE
        op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
        op.pTo = None
        op.fFlags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if rc != 0 or op.fAnyOperationsAborted:
            logger.error("SHFileOperationW failed (rc=%s, aborted=%s) for %s", rc, op.fAnyOperationsAborted, resolved)
            return False
        return not target.exists()
    except Exception as exc:
        logger.exception("Failed sending file to Recycle Bin (%s): %s", target, exc)
        return False


def format_bytes_human(num_bytes: int) -> str:
    """Format byte size as a compact Vietnamese-friendly string (KB / MB / GB)."""
    size = max(0, int(num_bytes or 0))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


@dataclass(slots=True)
class DuplicateCandidateItem:
    """One document copy participating in a duplicate or same-document group."""

    doc_id: int
    folder_id: int
    folder_path: str
    file_name: str
    file_path: str
    relative_path: str
    file_size: int
    sha256: str
    page_count: int = 1
    doc_number: str = ""
    doc_number_normalized: str = ""
    issue_date: str = ""
    doc_type: str = ""
    issuer_name: str = ""
    summary: str = ""
    review_status: str = ""
    pdf_type: str = ""
    overall_confidence: float = 0.0
    file_sync_state: str = ""
    exists_on_disk: bool = True
    is_standardized_name: bool = False
    in_archive_folder: bool = False
    keep_score: float = 0.0
    recommended_keep: bool = False
    recommend_reason: str = ""


@dataclass(slots=True)
class DuplicateGroup:
    """A cluster of duplicate or same-metadata documents."""

    group_key: str
    kind: str  # GROUP_KIND_EXACT_SHA256 | GROUP_KIND_SAME_DOC_METADATA
    label: str
    items: list[DuplicateCandidateItem] = field(default_factory=list)
    recommended_keep_doc_id: int = 0
    reclaimable_bytes: int = 0

    @property
    def redundant_count(self) -> int:
        return max(0, len(self.items) - 1)


@dataclass(slots=True)
class DuplicateScanSummary:
    """Full duplicate scan report separated into Exact (SHA-256) and Similar (Same Doc+Date)."""

    exact_groups: list[DuplicateGroup] = field(default_factory=list)
    similar_groups: list[DuplicateGroup] = field(default_factory=list)
    exact_redundant_count: int = 0
    exact_reclaimable_bytes: int = 0
    similar_item_count: int = 0
    similar_group_count: int = 0

    def all_groups(self) -> list[DuplicateGroup]:
        return [*self.exact_groups, *self.similar_groups]

    def default_selected_doc_ids(self) -> list[int]:
        """Return non-kept doc IDs from Tier 1 (EXACT_SHA256) only. Tier 2 is never auto-selected."""
        out: list[int] = []
        for grp in self.exact_groups:
            for item in grp.items:
                if not item.recommended_keep:
                    out.append(item.doc_id)
        return out


@dataclass(slots=True)
class DuplicateCleanupResult:
    """Outcome summary after executing a duplicate cleanup action."""

    action: str
    requested_count: int = 0
    removed_doc_ids: list[int] = field(default_factory=list)
    skipped_last_copy_ids: list[int] = field(default_factory=list)
    failed_items: list[tuple[int, str]] = field(default_factory=list)
    reclaimed_bytes: int = 0
    quarantine_paths: list[str] = field(default_factory=list)

    @property
    def removed_count(self) -> int:
        return len(self.removed_doc_ids)


def _is_in_standard_archive_folder(relative_path: str) -> bool:
    """Return True if the file sits inside a numbered archive folder (01_..09_), excluding 00_Inbox."""
    parts = [p for p in Path(relative_path or "").parts[:-1] if p not in ("", ".")]
    if not parts:
        return False
    for part in parts:
        if part.lower().startswith("00_") or part.lower() == QUARANTINE_DIR_NAME.lower():
            return False
        if _ARCHIVE_SUBFOLDER_RE.match(part):
            return True
    return False


def _score_candidate(item: DuplicateCandidateItem, *, kind: str) -> tuple[float, list[str]]:
    """Compute a deterministic priority score for keeping this copy (higher = better to keep)."""
    score = 0.0
    reasons: list[str] = []

    if item.exists_on_disk and item.file_sync_state != FileSyncState.MISSING.value:
        score += 2000.0
    else:
        reasons.append("Thiếu file trên ổ đĩa")

    review_scores = {
        ReviewStatus.HUMAN_VERIFIED.value: (1000.0, "Đã duyệt tay"),
        ReviewStatus.AUTO_VERIFIED.value: (500.0, "Đạt tự động"),
        ReviewStatus.NEEDS_REVIEW.value: (200.0, ""),
        ReviewStatus.REVIEW_REQUIRED.value: (100.0, ""),
        ReviewStatus.IGNORED.value: (50.0, ""),
        ReviewStatus.SKIPPED_NON_TEXT.value: (50.0, ""),
        ReviewStatus.ERROR.value: (0.0, ""),
    }
    r_score, r_label = review_scores.get(item.review_status, (0.0, ""))
    score += r_score
    if r_label:
        reasons.append(r_label)

    if item.is_standardized_name:
        score += 300.0
        reasons.append("Tên file chuẩn")

    if item.in_archive_folder:
        score += 200.0
        reasons.append("Trong thư mục lưu trữ")

    if not _INBOX_OR_TEMP_RE.search(item.relative_path or item.file_path):
        score += 50.0

    stem = Path(item.file_name).stem
    if not _COPY_SUFFIX_RE.search(stem):
        score += 40.0

    if kind == GROUP_KIND_SAME_DOC_METADATA:
        if item.pdf_type == PdfType.TEXT.value:
            score += 250.0
            reasons.append("PDF chữ gốc nét")
        elif item.pdf_type == PdfType.HYBRID.value:
            score += 150.0
            reasons.append("PDF hỗn hợp")
        elif item.pdf_type == PdfType.SCANNED.value:
            score += 50.0
        score += max(0.0, min(1.0, float(item.overall_confidence or 0.0))) * 100.0

    depth = len([p for p in Path(item.relative_path or "").parts if p not in ("", ".")])
    score += max(0.0, 20.0 - float(depth) * 2.5)
    # Slight deterministic tie-breaker preferring earlier original (smaller doc_id)
    score += max(0.0, 1.0 / (1.0 + max(0, int(item.doc_id)) * 0.0001))
    return score, reasons


def _unique_quarantine_path(quarantine_dir: Path, file_name: str) -> Path:
    """Compute a collision-free target path inside `_TrungLap_ChoXoa/`."""
    candidate = quarantine_dir / file_name
    if not candidate.exists():
        return candidate
    stem = Path(file_name).stem
    suffix = Path(file_name).suffix
    idx = 1
    while True:
        alt = quarantine_dir / f"{stem}_dup{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


class DuplicateService:
    """Detect exact & same-metadata duplicate documents and safely remove redundant copies."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)

    def _scope_clause(self, folder_ids: Sequence[int] | None) -> tuple[str, list[object]]:
        clean = [int(f) for f in (folder_ids or []) if f is not None]
        if not clean:
            return "", []
        placeholders = ", ".join("?" for _ in clean)
        return f" AND folder_id IN ({placeholders})", list(clean)

    def count_redundant_duplicates(
        self,
        folder_ids: Sequence[int] | None = None,
    ) -> tuple[int, int]:
        """Fast SQL-only badge counter returning `(exact_redundant_count, similar_group_count)`."""
        scope_sql, params = self._scope_clause(folder_ids)
        with self.db.read_connection() as conn:
            exact_row = conn.execute(
                f"""
                SELECT COALESCE(SUM(cnt - 1), 0) AS redundant_total
                FROM (
                    SELECT sha256, COUNT(*) AS cnt
                    FROM documents
                    WHERE sha256 IS NOT NULL
                      AND TRIM(sha256) <> ''
                      AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                      {scope_sql}
                    GROUP BY sha256
                    HAVING COUNT(*) >= 2
                )
                """,
                params,
            ).fetchone()
            similar_row = conn.execute(
                f"""
                SELECT COUNT(*) AS grp_cnt
                FROM (
                    SELECT doc_number_normalized, issue_date
                    FROM documents
                    WHERE doc_number_normalized IS NOT NULL
                      AND TRIM(doc_number_normalized) <> ''
                      AND issue_date IS NOT NULL
                      AND TRIM(issue_date) <> ''
                      AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                      {scope_sql}
                    GROUP BY doc_number_normalized, issue_date
                    HAVING COUNT(DISTINCT COALESCE(NULLIF(TRIM(sha256), ''), CAST(id AS TEXT))) >= 2
                )
                """,
                params,
            ).fetchone()
        exact_cnt = int(exact_row["redundant_total"] or 0) if exact_row else 0
        sim_cnt = int(similar_row["grp_cnt"] or 0) if similar_row else 0
        return exact_cnt, sim_cnt

    def find_duplicates(
        self,
        folder_ids: Sequence[int] | None = None,
        *,
        check_disk: bool = True,
    ) -> DuplicateScanSummary:
        """Scan SQLite catalog for Tier 1 (exact SHA-256) and Tier 2 (same doc number + date) duplicates."""
        scope_sql, params = self._scope_clause(folder_ids)
        base_cols = """
            id, folder_id, folder_path, file_name, file_path, relative_path,
            file_size, sha256, page_count, doc_number, doc_number_normalized, issue_date,
            doc_type, issuer_name, summary, review_status, pdf_type,
            overall_confidence, file_sync_state
        """

        with self.db.read_connection() as conn:
            exact_rows = conn.execute(
                f"""
                SELECT {base_cols}
                FROM documents
                WHERE sha256 IN (
                    SELECT sha256
                    FROM documents
                    WHERE sha256 IS NOT NULL
                      AND TRIM(sha256) <> ''
                      AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                      {scope_sql}
                    GROUP BY sha256
                    HAVING COUNT(*) >= 2
                )
                AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                {scope_sql}
                ORDER BY sha256, id ASC
                """,
                [*params, *params],
            ).fetchall()

            similar_rows = conn.execute(
                f"""
                SELECT {base_cols}
                FROM documents d
                WHERE (d.doc_number_normalized, d.issue_date) IN (
                    SELECT doc_number_normalized, issue_date
                    FROM documents
                    WHERE doc_number_normalized IS NOT NULL
                      AND TRIM(doc_number_normalized) <> ''
                      AND issue_date IS NOT NULL
                      AND TRIM(issue_date) <> ''
                      AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                      {scope_sql}
                    GROUP BY doc_number_normalized, issue_date
                    HAVING COUNT(DISTINCT COALESCE(NULLIF(TRIM(sha256), ''), CAST(id AS TEXT))) >= 2
                )
                AND COALESCE(d.file_sync_state, 'READY') <> 'MISSING'
                {scope_sql}
                ORDER BY d.issue_date DESC, d.doc_number_normalized ASC, d.id ASC
                """,
                [*params, *params],
            ).fetchall()

        def _row_to_item(row) -> DuplicateCandidateItem:
            fpath = str(row["file_path"] or "")
            rel = str(row["relative_path"] or "")
            fname = str(row["file_name"] or "")
            exists = Path(fpath).exists() if (check_disk and fpath) else True
            return DuplicateCandidateItem(
                doc_id=int(row["id"]),
                folder_id=int(row["folder_id"]),
                folder_path=str(row["folder_path"] or ""),
                file_name=fname,
                file_path=fpath,
                relative_path=rel,
                file_size=int(row["file_size"] or 0),
                sha256=str(row["sha256"] or ""),
                page_count=max(1, int(row["page_count"] or 1)),
                doc_number=str(row["doc_number"] or ""),
                doc_number_normalized=str(row["doc_number_normalized"] or ""),
                issue_date=str(row["issue_date"] or ""),
                doc_type=str(row["doc_type"] or ""),
                issuer_name=str(row["issuer_name"] or ""),
                summary=str(row["summary"] or ""),
                review_status=str(row["review_status"] or ""),
                pdf_type=str(row["pdf_type"] or ""),
                overall_confidence=float(row["overall_confidence"] or 0.0),
                file_sync_state=str(row["file_sync_state"] or FileSyncState.READY.value),
                exists_on_disk=exists,
                is_standardized_name=is_standardized_filename(fname),
                in_archive_folder=_is_in_standard_archive_folder(rel),
            )

        # --- Tier 1: Exact SHA-256 groups ---
        exact_by_hash: dict[str, list[DuplicateCandidateItem]] = {}
        for row in exact_rows:
            item = _row_to_item(row)
            exact_by_hash.setdefault(item.sha256, []).append(item)

        exact_groups: list[DuplicateGroup] = []
        exact_redundant_count = 0
        exact_reclaimable_bytes = 0

        for sha, items in exact_by_hash.items():
            if len(items) < 2:
                continue
            scored: list[tuple[float, list[str], DuplicateCandidateItem]] = []
            for it in items:
                sc, reasons = _score_candidate(it, kind=GROUP_KIND_EXACT_SHA256)
                it.keep_score = sc
                scored.append((sc, reasons, it))
            scored.sort(key=lambda t: (-t[0], t[2].doc_id))

            best_sc, best_reasons, best_item = scored[0]
            best_item.recommended_keep = True
            best_item.recommend_reason = (
                "Giữ bản gốc: " + ", ".join(best_reasons)
                if best_reasons
                else "Giữ bản gốc (quét sớm nhất)"
            )
            ordered_items = [best_item]
            reclaim_bytes = 0
            for _, _, dup_item in scored[1:]:
                dup_item.recommended_keep = False
                dup_item.recommend_reason = "Bản trùng y hệt 100% — đề xuất xóa"
                ordered_items.append(dup_item)
                reclaim_bytes += max(0, dup_item.file_size)

            label_parts = [p for p in (best_item.doc_number, best_item.issue_date) if p]
            label = " | ".join(label_parts) if label_parts else best_item.file_name
            grp = DuplicateGroup(
                group_key=f"sha256:{sha}",
                kind=GROUP_KIND_EXACT_SHA256,
                label=label,
                items=ordered_items,
                recommended_keep_doc_id=best_item.doc_id,
                reclaimable_bytes=reclaim_bytes,
            )
            exact_groups.append(grp)
            exact_redundant_count += grp.redundant_count
            exact_reclaimable_bytes += reclaim_bytes

        # Largest reclaimable groups first
        exact_groups.sort(key=lambda g: (-g.reclaimable_bytes, -len(g.items), g.label))

        # --- Tier 2: Same Doc Number + Issue Date (distinct SHA-256) ---
        sim_by_key: dict[tuple[str, str], list[DuplicateCandidateItem]] = {}
        for row in similar_rows:
            item = _row_to_item(row)
            key = (item.doc_number_normalized, item.issue_date)
            sim_by_key.setdefault(key, []).append(item)

        similar_groups: list[DuplicateGroup] = []
        similar_item_count = 0

        for (doc_norm, issue_dt), items in sim_by_key.items():
            # Keep at most 1 representative per distinct sha256 if exact dupes already exist,
            # or include all distinct-hash items so user sees the distinct variants clearly.
            distinct_hashes = {it.sha256 or f"id:{it.doc_id}" for it in items}
            if len(distinct_hashes) < 2:
                continue
            scored_sim: list[tuple[float, list[str], DuplicateCandidateItem]] = []
            for it in items:
                sc, reasons = _score_candidate(it, kind=GROUP_KIND_SAME_DOC_METADATA)
                it.keep_score = sc
                scored_sim.append((sc, reasons, it))
            scored_sim.sort(key=lambda t: (-t[0], t[2].doc_id))

            _, best_reasons, best_item = scored_sim[0]
            best_item.recommended_keep = True
            best_item.recommend_reason = (
                "Gợi ý giữ: " + ", ".join(best_reasons)
                if best_reasons
                else "Gợi ý giữ (chất lượng cao hơn)"
            )
            ordered_sim = [best_item]
            reclaim_bytes = 0
            for _, _, other in scored_sim[1:]:
                other.recommended_keep = False
                other.recommend_reason = "Cùng Số VB & Ngày (khác nội dung/file) — xem PDF trước khi xóa"
                ordered_sim.append(other)
                reclaim_bytes += max(0, other.file_size)

            display_no = best_item.doc_number or doc_norm
            grp = DuplicateGroup(
                group_key=f"meta:{doc_norm}|{issue_dt}",
                kind=GROUP_KIND_SAME_DOC_METADATA,
                label=f"{display_no} ({issue_dt})",
                items=ordered_sim,
                recommended_keep_doc_id=best_item.doc_id,
                reclaimable_bytes=reclaim_bytes,
            )
            similar_groups.append(grp)
            similar_item_count += len(ordered_sim)

        similar_groups.sort(key=lambda g: (-len(g.items), g.label))

        return DuplicateScanSummary(
            exact_groups=exact_groups,
            similar_groups=similar_groups,
            exact_redundant_count=exact_redundant_count,
            exact_reclaimable_bytes=exact_reclaimable_bytes,
            similar_item_count=similar_item_count,
            similar_group_count=len(similar_groups),
        )

    def cleanup_duplicates(
        self,
        doc_ids: Sequence[int],
        summary: DuplicateScanSummary | None = None,
        *,
        action: str = ACTION_RECYCLE_BIN,
        suppress_cb: Callable[[Path], None] | None = None,
        recycle_fn: Callable[[Path], bool] | None = None,
    ) -> DuplicateCleanupResult:
        """Safely remove selected duplicate copies while guaranteeing >= 1 surviving copy per group."""
        if action not in VALID_CLEANUP_ACTIONS:
            raise ValueError(f"Unsupported duplicate cleanup action: {action!r}")

        requested = list(dict.fromkeys(int(d) for d in doc_ids if d is not None))
        result = DuplicateCleanupResult(action=action, requested_count=len(requested))
        if not requested:
            return result

        # Always validate against duplicate groups so no group can ever be wiped out completely
        active_summary = summary if summary is not None else self.find_duplicates(check_disk=False)
        target_set = set(requested)
        protected_ids: set[int] = set()

        for grp in active_summary.all_groups():
            member_ids = [it.doc_id for it in grp.items]
            if not any(mid in target_set for mid in member_ids):
                continue
            remaining = [mid for mid in member_ids if mid not in target_set]
            if not remaining:
                # Hard safety guard: protect the recommended best copy
                keep_id = grp.recommended_keep_doc_id or member_ids[0]
                target_set.discard(keep_id)
                protected_ids.add(keep_id)

        result.skipped_last_copy_ids = sorted(protected_ids)
        if not target_set:
            return result

        # Fetch fresh DB metadata for the approved deletion targets
        placeholders = ", ".join("?" for _ in target_set)
        with self.db.read_connection() as conn:
            rows = conn.execute(
                f"""
                SELECT id, folder_path, file_name, file_path, file_size, sha256
                FROM documents
                WHERE id IN ({placeholders})
                """,
                list(target_set),
            ).fetchall()

        do_recycle = recycle_fn or send_file_to_recycle_bin
        affected_hashes: set[str] = set()
        approved_db_delete_ids: list[int] = []

        for row in rows:
            did = int(row["id"])
            fpath = Path(str(row["file_path"] or ""))
            folder_root = Path(str(row["folder_path"] or fpath.parent))
            fname = str(row["file_name"] or fpath.name)
            fsize = int(row["file_size"] or 0)
            sha = str(row["sha256"] or "").strip()

            if action == ACTION_RECYCLE_BIN:
                if suppress_cb is not None:
                    try:
                        suppress_cb(fpath)
                    except Exception:
                        pass
                ok = do_recycle(fpath)
                if not ok:
                    result.failed_items.append(
                        (did, f"Không thể chuyển tệp vào Thùng rác: {fpath.name}")
                    )
                    continue
                approved_db_delete_ids.append(did)
                result.reclaimed_bytes += max(0, fsize)
                if sha:
                    affected_hashes.add(sha)

            elif action == ACTION_QUARANTINE:
                try:
                    if fpath.exists():
                        q_dir = folder_root / QUARANTINE_DIR_NAME
                        q_dir.mkdir(parents=True, exist_ok=True)
                        dest = _unique_quarantine_path(q_dir, fname)
                        if suppress_cb is not None:
                            try:
                                suppress_cb(fpath)
                                suppress_cb(dest)
                            except Exception:
                                pass
                        shutil.move(str(fpath), str(dest))
                        result.quarantine_paths.append(str(dest))
                    approved_db_delete_ids.append(did)
                    result.reclaimed_bytes += max(0, fsize)
                    if sha:
                        affected_hashes.add(sha)
                except Exception as exc:
                    logger.exception("Failed moving duplicate to quarantine (%s): %s", fpath, exc)
                    result.failed_items.append(
                        (did, f"Không thể chuyển vào thư mục cách ly: {exc}")
                    )

            elif action == ACTION_DB_ONLY:
                approved_db_delete_ids.append(did)
                if sha:
                    affected_hashes.add(sha)

        if approved_db_delete_ids:
            self.doc_repo.delete_documents(approved_db_delete_ids)
            result.removed_doc_ids = sorted(approved_db_delete_ids)
            if affected_hashes:
                self._repair_surviving_duplicate_flags(affected_hashes)

        return result

    def _repair_surviving_duplicate_flags(self, affected_hashes: set[str]) -> None:
        """Clear stale `is_duplicate_content` and `DUPLICATE_CONTENT` warnings on surviving singletons."""
        if not affected_hashes:
            return
        dup_code = WarningCode.DUPLICATE_CONTENT.value
        with self.db.transaction() as conn:
            for sha in affected_hashes:
                survivors = conn.execute(
                    """
                    SELECT id, is_duplicate_content, duplicate_of_doc_id, review_reasons_json
                    FROM documents
                    WHERE sha256 = ?
                      AND COALESCE(file_sync_state, 'READY') <> 'MISSING'
                    ORDER BY id ASC
                    """,
                    (sha,),
                ).fetchall()
                if not survivors:
                    continue
                primary_id = int(survivors[0]["id"])
                for idx, srow in enumerate(survivors):
                    sid = int(srow["id"])
                    if len(survivors) == 1 or idx == 0:
                        reasons = _parse_reasons(srow["review_reasons_json"])
                        cleaned = [r for r in reasons if r != dup_code]
                        conn.execute(
                            """
                            UPDATE documents
                            SET is_duplicate_content = 0,
                                duplicate_of_doc_id = NULL,
                                review_reasons_json = ?
                            WHERE id = ?
                            """,
                            (json.dumps(cleaned, ensure_ascii=False), sid),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE documents
                            SET is_duplicate_content = 1,
                                duplicate_of_doc_id = ?
                            WHERE id = ?
                            """,
                            (primary_id, sid),
                        )


def _parse_reasons(raw: object) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x) for x in parsed]
    except Exception:
        pass
    return []
