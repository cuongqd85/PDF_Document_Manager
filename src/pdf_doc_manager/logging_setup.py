"""Structured rotating file and console logging setup for PDF Document Manager."""

from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from typing import Any

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import APP_NAME, APP_VERSION
from pdf_doc_manager.infrastructure.security.secret_scrubber import (
    RedactingFormatter,
    install_log_redaction,
    scrub_secret_text,
)

ROOT_LOGGER_NAME = "pdf_doc_manager"
LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def shutdown_logging() -> None:
    """Flush and close all handlers attached to the application logger."""
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for handler in list(logger.handlers):
        try:
            handler.flush()
            handler.close()
        finally:
            logger.removeHandler(handler)


def setup_logging(config: AppConfig) -> logging.Logger:
    """Configure rotating app/error log files and optional console output."""
    config.ensure_directories()
    shutdown_logging()

    logger = logging.getLogger(ROOT_LOGGER_NAME)
    level = getattr(logging, config.logging.level.upper(), logging.INFO)
    logger.setLevel(level)
    logger.propagate = False

    formatter = RedactingFormatter(
        logging.Formatter(fmt=LOG_FORMAT, datefmt=DATE_FORMAT)
    )

    app_handler = RotatingFileHandler(
        filename=config.paths.app_log_path,
        maxBytes=config.logging.max_bytes,
        backupCount=config.logging.backup_count,
        encoding="utf-8",
    )
    app_handler.setLevel(level)
    app_handler.setFormatter(formatter)
    logger.addHandler(app_handler)

    error_handler = RotatingFileHandler(
        filename=config.paths.error_log_path,
        maxBytes=config.logging.max_bytes,
        backupCount=config.logging.backup_count,
        encoding="utf-8",
    )
    error_handler.setLevel(logging.ERROR)
    error_handler.setFormatter(formatter)
    logger.addHandler(error_handler)

    if config.logging.console_output and sys.stdout is not None:
        if hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(errors="replace")
            except Exception:
                pass
        console_handler = logging.StreamHandler(stream=sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    install_log_redaction([logger])
    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the application namespace."""
    if name.startswith(ROOT_LOGGER_NAME):
        return logging.getLogger(name)
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}")


def install_exception_hooks(logger: logging.Logger) -> None:
    """Install global sys/threading exception hooks so unhandled crashes log to error.log."""
    prev_sys_hook = sys.excepthook
    prev_thread_hook = getattr(threading, "excepthook", None)

    def _sys_excepthook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: Any,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            prev_sys_hook(exc_type, exc_value, exc_traceback)
            return
        install_log_redaction([logger])
        logger.critical(
            "Lỗi không mong muốn (unhandled exception): %s",
            scrub_secret_text(f"{exc_type.__name__}: {exc_value}"),
            exc_info=(exc_type, exc_value, exc_traceback),
        )
        if prev_sys_hook is not sys.__excepthook__:
            prev_sys_hook(exc_type, exc_value, exc_traceback)

    def _threading_excepthook(args: Any) -> None:
        exc_type = getattr(args, "exc_type", Exception)
        exc_value = getattr(args, "exc_value", None)
        exc_traceback = getattr(args, "exc_traceback", None)
        if isinstance(exc_type, type) and issubclass(exc_type, KeyboardInterrupt):
            if callable(prev_thread_hook):
                prev_thread_hook(args)
            return
        thread_obj = getattr(args, "thread", None)
        thread_name = getattr(thread_obj, "name", "unknown")
        install_log_redaction([logger])
        logger.critical(
            "Lỗi không mong muốn trong luồng nền '%s': %s",
            thread_name,
            scrub_secret_text(f"{getattr(exc_type, '__name__', 'Error')}: {exc_value}"),
            exc_info=(exc_type, exc_value, exc_traceback),
        )
        if prev_thread_hook not in (None, getattr(threading, "__excepthook__", None)):
            prev_thread_hook(args)

    sys.excepthook = _sys_excepthook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _threading_excepthook


def log_startup_banner(logger: logging.Logger, config: AppConfig) -> None:
    """Write an informative startup entry to the application log."""
    mode = "Portable" if config.portable_mode else "LocalAppData"
    logger.info(
        "Khởi động %s v%s | Chế độ: %s | Offline: %s | PDF Engine mặc định: %s | DB: %s",
        APP_NAME,
        APP_VERSION,
        mode,
        config.offline_only,
        config.pdf_engine.preferred_engine,
        config.paths.db_path,
    )
