"""Unit tests for rotating logging configuration."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.logging_setup import (
    get_logger,
    log_startup_banner,
    setup_logging,
    shutdown_logging,
)


def test_logging_creates_app_and_error_logs(tmp_config: AppConfig) -> None:
    logger = setup_logging(tmp_config)
    log_startup_banner(logger, tmp_config)

    child = get_logger("test_component")
    child.info("Thông báo hoạt động mức INFO")
    child.warning("Cảnh báo mức WARNING")
    child.error("Lỗi giả lập mức ERROR")
    shutdown_logging()

    app_log = tmp_config.paths.app_log_path.read_text(encoding="utf-8")
    error_log = tmp_config.paths.error_log_path.read_text(encoding="utf-8")

    assert "Khởi động PDF Document Manager" in app_log
    assert "Thông báo hoạt động mức INFO" in app_log
    assert "Cảnh báo mức WARNING" in app_log
    assert "Lỗi giả lập mức ERROR" in app_log

    assert "Lỗi giả lập mức ERROR" in error_log
    assert "Thông báo hoạt động mức INFO" not in error_log


def test_rotating_handlers_configured(tmp_config: AppConfig) -> None:
    tmp_config.logging.max_bytes = 1024 * 1024
    tmp_config.logging.backup_count = 3
    logger = setup_logging(tmp_config)

    rotating_handlers = [
        h for h in logger.handlers if isinstance(h, RotatingFileHandler)
    ]
    assert len(rotating_handlers) == 2
    for handler in rotating_handlers:
        assert handler.maxBytes == 1024 * 1024
        assert handler.backupCount == 3
    assert any(h.level == logging.ERROR for h in rotating_handlers)
    shutdown_logging()
