"""Pytest fixtures for Phase 0 foundation tests."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.logging_setup import shutdown_logging


@pytest.fixture()
def tmp_config(tmp_path: Path) -> Iterator[AppConfig]:
    """Provide an isolated AppConfig pointing to a temporary directory."""
    cfg = AppConfig.create(base_dir=tmp_path / "app_data", portable=False)
    cfg.logging.console_output = False
    cfg.ensure_directories()
    yield cfg
    shutdown_logging()


@pytest.fixture()
def initialized_db(tmp_config: AppConfig) -> Iterator[DatabaseManager]:
    """Provide an initialized SQLite DatabaseManager with migrations applied."""
    db = DatabaseManager(db_path=tmp_config.paths.db_path, config=tmp_config.database)
    db.initialize()
    yield db
    db.close()
