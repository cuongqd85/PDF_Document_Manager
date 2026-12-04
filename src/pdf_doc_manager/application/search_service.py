"""Application service wrapping FTS5 Vietnamese search (accented & accent-stripped)."""

from __future__ import annotations

from dataclasses import dataclass

from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository


@dataclass(slots=True)
class SearchHit:
    """Single full-text search hit with snippet context and matched page."""

    document: DocumentRecord
    project_name: str | None
    snippet: str
    matched_page: int


class SearchService:
    """Provides full-text Vietnamese search over SQLite FTS5 without duplicating index logic."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)

    def search(
        self,
        query: str,
        *,
        field_scope: str = "ALL",
        limit: int = 100,
    ) -> list[SearchHit]:
        rows = self.doc_repo.search_fts_with_snippets(
            query,
            field_scope=field_scope,
            limit=limit,
        )
        return [
            SearchHit(
                document=r["document"],
                project_name=r["project_name"],
                snippet=r["snippet"],
                matched_page=r["matched_page"],
            )
            for r in rows
        ]
