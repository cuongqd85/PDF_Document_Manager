"""Unit tests for application configuration and storage modes."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_doc_manager.config import AppConfig
from pdf_doc_manager.constants import DEFAULT_PDF_ENGINE, PORTABLE_FLAG_FILENAME


def test_default_pdf_engine_and_watcher_settings(tmp_path: Path) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "cfg")
    cfg.validate()
    assert cfg.pdf_engine.preferred_engine == DEFAULT_PDF_ENGINE
    assert cfg.pdf_engine.preferred_engine == "pypdfium2"
    assert 3.0 <= cfg.watcher.debounce_seconds <= 5.0
    assert cfg.watcher.skip_online_only_files is True
    assert cfg.offline_only is True


def test_portable_mode_via_flag_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.delenv("PDF_DOC_MANAGER_DATA_DIR", raising=False)
    monkeypatch.delenv("PDF_DOC_MANAGER_PORTABLE", raising=False)
    app_root = tmp_path / "app_root"
    app_root.mkdir()
    (app_root / PORTABLE_FLAG_FILENAME).write_text("1", encoding="utf-8")

    cfg = AppConfig.create(app_root=app_root)
    assert cfg.portable_mode is True
    assert cfg.paths.base_dir == (app_root / "portable_data").resolve()


def test_local_appdata_mode_when_no_portable_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_local = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local))
    monkeypatch.delenv("PDF_DOC_MANAGER_DATA_DIR", raising=False)
    monkeypatch.delenv("PDF_DOC_MANAGER_PORTABLE", raising=False)
    app_root = tmp_path / "app_root_non_portable"
    app_root.mkdir()

    cfg = AppConfig.create(app_root=app_root)
    assert cfg.portable_mode is False
    assert cfg.paths.base_dir == (fake_local / "PDFDocumentManager").resolve()


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    base = tmp_path / "roundtrip"
    cfg = AppConfig.create(base_dir=base)
    cfg.review_confidence_threshold = 0.80
    cfg.watcher.debounce_seconds = 3.5
    cfg.logging.level = "WARNING"
    saved_path = cfg.save()
    assert saved_path.exists()

    loaded = AppConfig.load(base_dir=base)
    assert loaded.review_confidence_threshold == pytest.approx(0.80)
    assert loaded.watcher.debounce_seconds == pytest.approx(3.5)
    assert loaded.logging.level == "WARNING"
    assert loaded.paths.data_dir.is_dir()
    assert loaded.paths.logs_dir.is_dir()
    assert loaded.paths.cache_dir.is_dir()


def test_invalid_pdf_engine_raises(tmp_path: Path) -> None:
    cfg = AppConfig.create(base_dir=tmp_path / "bad")
    cfg.pdf_engine.preferred_engine = "unknown_engine"
    with pytest.raises(ValueError, match="Unsupported PDF engine"):
        cfg.validate()
