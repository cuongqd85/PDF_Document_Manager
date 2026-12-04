"""Integration/unit tests for SQLite WAL, Foreign Keys, Transactions, FTS5, and Single-Writer."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from pdf_doc_manager.infrastructure.db.connection import DatabaseManager


def test_sqlite_pragmas_and_integrity(initialized_db: DatabaseManager) -> None:
    pragmas = initialized_db.get_pragma_status()
    assert pragmas["journal_mode"] == "wal"
    assert pragmas["foreign_keys"] == 1
    assert pragmas["busy_timeout"] >= 5000

    ok, messages = initialized_db.check_integrity()
    assert ok is True
    assert messages == ["ok"]
    assert initialized_db.check_fts5_support() is True


def test_transaction_commit_and_rollback(initialized_db: DatabaseManager) -> None:
    with initialized_db.transaction() as conn:
        conn.execute(
            "INSERT INTO projects (code, name) VALUES (?, ?)",
            ("DA-001", "Dự án Cao tốc Bắc Nam"),
        )

    with pytest.raises(RuntimeError, match="forced failure"):
        with initialized_db.transaction() as conn:
            conn.execute(
                "INSERT INTO projects (code, name) VALUES (?, ?)",
                ("DA-002", "Dự án phải rollback"),
            )
            raise RuntimeError("forced failure")

    with initialized_db.read_connection() as conn:
        rows = conn.execute("SELECT code FROM projects ORDER BY code").fetchall()
    assert [row["code"] for row in rows] == ["DA-001"]


def test_foreign_key_constraint_enforced(initialized_db: DatabaseManager) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        with initialized_db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO documents (
                    folder_id, file_path, folder_path, relative_path,
                    file_name, file_size, mtime_ns, sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    99999,
                    "C:/Docs/test.pdf",
                    "C:/Docs",
                    "test.pdf",
                    "test.pdf",
                    100,
                    1,
                    "abc",
                ),
            )


def test_fts5_vietnamese_accent_and_no_accent_with_recipients(
    initialized_db: DatabaseManager,
) -> None:
    with initialized_db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO documents_fts (
                document_id, doc_number, doc_type, issuer_name, signer_name,
                summary, recipients_to, project_name, document_group, keywords,
                full_text, full_text_no_accent
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                1,
                "125/QĐ-UBND",
                "Quyết định",
                "UBND Thành phố Hà Nội",
                "Nguyễn Văn A",
                "Phê duyệt dự án đầu tư xây dựng",
                "Bộ Xây dựng; Ban Quản lý dự án Đường sắt",
                "Dự án Đường sắt đô thị",
                "Pháp lý",
                "phê duyệt, dự án",
                "Quyết định phê duyệt dự án gửi Bộ Xây dựng",
                "Quyet dinh phe duyet du an gui Bo Xay dung",
            ),
        )

    with initialized_db.read_connection() as conn:
        by_recipients = conn.execute(
            "SELECT document_id FROM documents_fts WHERE recipients_to MATCH ?",
            ('"Bộ Xây dựng"',),
        ).fetchall()
        by_no_accent = conn.execute(
            "SELECT document_id FROM documents_fts WHERE full_text_no_accent MATCH ?",
            ("quyet AND duyet",),
        ).fetchall()

    assert [r["document_id"] for r in by_recipients] == [1]
    assert [r["document_id"] for r in by_no_accent] == [1]


def test_single_writer_concurrent_threads_no_lock_errors(
    initialized_db: DatabaseManager,
) -> None:
    def write_setting(idx: int) -> None:
        with initialized_db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json
                """,
                (f"setting_{idx}", f"{idx}"),
            )

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(write_setting, i) for i in range(40)]
        for fut in futures:
            fut.result()

    with initialized_db.read_connection() as conn:
        count = conn.execute("SELECT count(*) FROM app_settings").fetchone()[0]
    assert count == 40
