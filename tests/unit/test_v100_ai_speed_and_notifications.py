"""Unit & Qt UI tests for AI speed optimization, NotificationService, and Multi-Key onboarding."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.notification_service import (
    CompletionAlertPayload,
    NotificationService,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AppConfig
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiRateLimitError,
    GeminiVisionClient,
    types,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.ocr.image_preprocessor import (
    DEFAULT_AI_FOOTER_RATIO,
    DEFAULT_AI_HEADER_RATIO,
    DEFAULT_AI_JPEG_QUALITY,
    DEFAULT_AI_RENDER_DPI,
    compose_header_footer_jpeg,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.settings_view import (
    MultiKeyOnboardingDialog,
    SettingsView,
)
from tests.fixtures.pdf_factory import create_text_pdf


def test_ai_speed_composite_jpeg_and_binary_part() -> None:
    assert DEFAULT_AI_RENDER_DPI == 140
    assert DEFAULT_AI_HEADER_RATIO == pytest.approx(0.35)
    assert DEFAULT_AI_FOOTER_RATIO == pytest.approx(0.28)
    assert DEFAULT_AI_JPEG_QUALITY == 78

    header = np.full((300, 1600, 3), 245, dtype=np.uint8)
    footer = np.full((240, 1400, 3), 235, dtype=np.uint8)
    jpg_bytes = compose_header_footer_jpeg(header, footer, max_width_px=1280, jpeg_quality=78)
    assert jpg_bytes[:2] == b"\xff\xd8"

    part = types.Part.from_bytes(data=jpg_bytes, mime_type="image/jpeg")
    inline = part.to_inline_dict()
    assert inline["inlineData"]["mimeType"] == "image/jpeg"
    assert len(inline["inlineData"]["data"]) > 100


def test_gemini_client_emits_key_rotation_and_quota_exhausted_notifications() -> None:
    notif = NotificationService(beep_fn=lambda: None)
    rotations = []
    exhaustions = []
    notif.api_key_rotated.connect(rotations.append)
    notif.all_api_keys_exhausted.connect(exhaustions.append)

    def ok_body() -> str:
        return json.dumps({"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]})

    # Case 1: Key #1 hits 429 -> rotates to Key #2 and succeeds
    calls = {"n": 0}

    def first_429_then_ok(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        calls["n"] += 1
        if calls["n"] == 1:
            return 429, '{"error": "quota"}'
        return 200, ok_body()

    cfg = AiConfig(enabled=True, api_keys=["k1", "k2"], model="gemini-3.5-flash")
    client = GeminiVisionClient(
        cfg,
        http_post=first_429_then_ok,
        max_429_retries=0,
        notification_service=notif,
    )
    st = client.test_connection()
    assert st.ok is True
    assert len(rotations) == 1
    assert rotations[0].format_status_text() == "Key #1 hết quota -> đang dùng Key #2"
    assert len(exhaustions) == 0

    # Case 2: All keys hit 429 -> emits all_api_keys_exhausted
    def always_429(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        return 429, '{"error": "quota exhausted"}'

    client_exhaust = GeminiVisionClient(
        cfg,
        http_post=always_429,
        max_429_retries=0,
        notification_service=notif,
    )
    with pytest.raises(GeminiRateLimitError):
        client_exhaust.extract_metadata_from_image(b"\xff\xd8\xff\xd9", file_name="test.pdf")
    assert len(exhaustions) == 1
    assert exhaustions[0].total_keys == 2
    assert "Toàn bộ 2 Gemini API Key" in exhaustions[0].format_banner_text()


def test_scan_service_emits_completion_alert(
    tmp_path: Path,
    initialized_db: DatabaseManager,
) -> None:
    docs_dir = tmp_path / "scan_notify_docs"
    docs_dir.mkdir()
    create_text_pdf(docs_dir / "doc1.pdf", [["CONG VAN", "So: 10/CV"]])

    notif = NotificationService(beep_fn=lambda: None)
    alerts: list[CompletionAlertPayload] = []
    notif.completion_notified.connect(alerts.append)

    svc = ScanService(initialized_db, notification_service=notif)
    job = svc.scan_folder_path(docs_dir)
    assert job.processed_files == 1
    assert len(alerts) == 1
    assert alerts[0].source == "manual_scan"
    assert alerts[0].succeeded_count == 1
    assert "Thành công: 1 tệp" in alerts[0].format_message()


def test_main_window_multi_key_onboarding_quota_banner_and_sound_setting(
    qtbot,
    tmp_path: Path,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    cfg_dir = tmp_path / "cfg_notify_ui"
    cfg = AppConfig.create(base_dir=cfg_dir, portable=False)
    assert cfg.ai.enabled is True
    assert cfg.ai.api_keys == []
    assert cfg.tray.sound_enabled is True

    chimes: list[bool] = []
    notif = NotificationService(beep_fn=lambda: chimes.append(True))

    win = MainWindow(initialized_db, cfg, notification_service=notif)
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    tray_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        win,
        "notify_tray",
        lambda title, msg, duration_ms=4000: tray_calls.append((title, msg)),
    )

    # 1. Multi-Key onboarding dialog routes user to Settings -> API Keys input
    assert win.should_prompt_multi_key_onboarding() is True

    def fake_onboarding_exec(self: MultiKeyOnboardingDialog) -> int:
        assert self.btn_go_to_settings is not None
        self.btn_go_to_settings.click()
        return 1

    monkeypatch.setattr(MultiKeyOnboardingDialog, "exec", fake_onboarding_exec)
    assert win.maybe_show_multi_key_onboarding() is True
    assert win.stack.currentIndex() == MainWindow.IDX_SETTINGS
    assert win.should_prompt_multi_key_onboarding() is False

    # 2. Key rotation updates status bar; All-keys-exhausted shows high-priority banner + tray alert
    notif.notify_key_rotated(
        exhausted_key_index=1,
        next_key_index=2,
        total_keys=3,
        model="gemini-3.5-flash",
    )
    qtbot.waitUntil(
        lambda: "Key #1 hết quota -> đang dùng Key #2" in win.lbl_status_summary.text(),
        timeout=3000,
    )

    notif.notify_all_keys_exhausted(total_keys=3, model="gemini-3.5-flash")
    qtbot.waitUntil(lambda: win.quota_alert_banner.isVisible(), timeout=3000)
    assert "Toàn bộ 3 Gemini API Key" in win.lbl_quota_alert.text()
    assert any("Hết hạn mức Gemini API" in t for t, _ in tray_calls)

    # 3. Saving API key & toggling sound_enabled persists and auto-hides quota banner
    s_view: SettingsView = win.settings_view
    assert s_view.chk_tray_sound.isChecked() is True
    s_view.txt_ai_keys.setPlainText("AIzaSyNewProjectKey1\nAIzaSyNewProjectKey2")
    s_view.chk_tray_sound.setChecked(False)
    s_view._save_settings()
    assert win.quota_alert_banner.isVisible() is False
    reloaded_cfg = AppConfig.load(base_dir=cfg_dir, portable=False)
    assert reloaded_cfg.tray.sound_enabled is False
    assert len(reloaded_cfg.ai.api_keys) == 2

    # 4. Completion alert respects sound_enabled (False -> no chime, True -> plays chime)
    notif.notify_completion(
        CompletionAlertPayload(
            source="manual_scan",
            title="Hoàn tất quét thư mục",
            succeeded_count=5,
            needs_review_count=1,
            duration_ms=4200,
        )
    )
    qtbot.waitUntil(
        lambda: "Thành công: 5 tệp" in win.lbl_status_summary.text(),
        timeout=3000,
    )
    assert len(chimes) == 0

    cfg.tray.sound_enabled = True
    notif.notify_completion(
        CompletionAlertPayload(
            source="manual_scan",
            title="Hoàn tất quét thư mục 2",
            succeeded_count=2,
            needs_review_count=0,
            duration_ms=1500,
        )
    )
    qtbot.waitUntil(lambda: len(chimes) == 1, timeout=3000)
    win.close()
