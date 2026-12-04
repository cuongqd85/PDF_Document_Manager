"""Responsive UI geometry tests (1280x720 / 1366x768), Editable Model Selector, Vertex AQ.... Direct Ping & Key Provisioner."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtWidgets import QApplication, QFormLayout, QMessageBox

from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.config import AiConfig, AppConfig
from pdf_doc_manager.constants import (
    AUTO_MODEL_ROUTING_MODE,
    MANUAL_MODEL_ROUTING_MODE,
    VERTEX_EXPRESS_FALLBACK_MODELS,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import GeminiVisionClient
from pdf_doc_manager.infrastructure.ai.key_provisioner import (
    ApiKeyProvisioner,
    KeyProvisionConfig,
)
from pdf_doc_manager.infrastructure.ai.model_router import (
    DynamicModelRouter,
    TaskType,
    build_vertex_express_ping_chain,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.settings_view import (
    AutoKeyProvisionWizardDialog,
    SettingsView,
)


def _init_db_and_cfg(base_dir: Path) -> tuple[DatabaseManager, AppConfig]:
    cfg = AppConfig.load(base_dir=base_dir)
    cfg.tray.minimize_to_tray = False
    cfg.automation.watch_enabled = False
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path)
    db.initialize()
    return db, cfg


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    assert isinstance(app, QApplication)
    return app


def _process_layout(app: QApplication, rounds: int = 4) -> None:
    for _ in range(rounds):
        app.processEvents()


# ---------------------------------------------------------------------------
# 1. Responsive UI Auto-Resizing (Zero Horizontal Overflow at 1280x720 & 1366x768)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("win_w,win_h", [(1280, 720), (1366, 768)])
def test_responsive_ui_zero_horizontal_overflow_across_all_views(
    tmp_path: Path, win_w: int, win_h: int
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / f"ui_{win_w}x{win_h}")
    win = MainWindow(db, cfg)
    try:
        # Minimum window size must be 1100x680
        assert win.minimumSize() == QSize(1100, 680)

        win.resize(win_w, win_h)
        win.show()
        _process_layout(app)

        # Audit SettingsView specifically for scroll area, expanding form fields & button clipping
        win.navigate_to(MainWindow.IDX_SETTINGS)
        _process_layout(app)
        sv = win.settings_view
        assert sv.scroll_area.widgetResizable() is True
        assert (
            sv.scroll_area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        vp_w = sv.scroll_area.viewport().width()
        assert vp_w > 0
        assert sv.content_widget.width() <= vp_w, (
            f"SettingsView overflow at {win_w}x{win_h}: "
            f"content={sv.content_widget.width()} > viewport={vp_w}"
        )
        assert sv.scroll_area.horizontalScrollBar().maximum() == 0

        # Ensure every QFormLayout in SettingsView uses ExpandingFieldsGrow
        form_layouts = sv.content_widget.findChildren(QFormLayout)
        assert len(form_layouts) >= 5
        for fl in form_layouts:
            assert fl.fieldGrowthPolicy() == QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow

        # Ensure Gemini API action buttons are never clipped on the right edge
        for btn in (sv.btn_auto_provision_keys, sv.btn_api_key_guide, sv.btn_check_ai):
            top_left = btn.mapTo(sv.content_widget, QPoint(0, 0))
            right_edge = top_left.x() + btn.width()
            assert right_edge <= vp_w, (
                f"Button '{btn.text()}' clipped at {win_w}x{win_h}: "
                f"right_edge={right_edge} > viewport={vp_w}"
            )

        # Audit DashboardView scroll area
        win.navigate_to(MainWindow.IDX_DASHBOARD)
        _process_layout(app)
        dv = win.dashboard_view
        assert (
            dv.scroll_area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        assert dv.content_widget.width() <= dv.scroll_area.viewport().width()

        # Audit DocumentsView
        win.navigate_to(MainWindow.IDX_DOCUMENTS)
        _process_layout(app)
        assert win.documents_view.width() <= win.stack.width()

        # Audit ReviewView scroll area
        win.navigate_to(MainWindow.IDX_REVIEW)
        _process_layout(app)
        rv = win.review_view
        assert (
            rv.form_scroll_area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        assert rv.form_container.width() <= rv.form_scroll_area.viewport().width()
        assert rv.width() <= win.stack.width()

        # Audit RenameView
        win.navigate_to(MainWindow.IDX_RENAME)
        _process_layout(app)
        assert win.rename_view.width() <= win.stack.width()

        # Audit StatisticsView
        win.navigate_to(MainWindow.IDX_STATS)
        _process_layout(app)
        stv = win.statistics_view
        assert (
            stv.scroll_area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        assert stv.content_widget.width() <= stv.scroll_area.viewport().width()
    finally:
        win.close()
        _process_layout(app)


# ---------------------------------------------------------------------------
# 2. Editable Model Selector & Vertex AI (AQ....) Direct Ping
# ---------------------------------------------------------------------------


def test_editable_model_selector_and_custom_model_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _get_qapp()
    db, cfg = _init_db_and_cfg(tmp_path / "editable_model")
    settings_svc = SettingsService(db, cfg)
    sv = SettingsView(settings_svc)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    try:
        assert sv.cmb_ai_model.isEditable() is True
        items = [sv.cmb_ai_model.itemText(i) for i in range(sv.cmb_ai_model.count())]
        for expected in (
            "gemini-2.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-3-flash-preview",
            "gemini-flash-latest",
            "gemini-flash-lite-latest",
            "gemini-3.5-flash",
        ):
            assert expected in items

        # Type an arbitrary custom model ID (e.g. flash-lite) and save
        idx_manual = sv.cmb_ai_routing_mode.findData(MANUAL_MODEL_ROUTING_MODE)
        sv.cmb_ai_routing_mode.setCurrentIndex(idx_manual)
        sv.cmb_ai_model.setEditText("flash-lite")
        sv._save_settings()
        _process_layout(app)

        assert cfg.ai.model == "flash-lite"
        assert cfg.ai.model_routing_mode == MANUAL_MODEL_ROUTING_MODE

        # DynamicModelRouter honors custom typed model in manual mode
        router = DynamicModelRouter(
            routing_mode=MANUAL_MODEL_ROUTING_MODE,
            manual_model="gemini-2.5-flash-lite",
        )
        chain = router.get_fallback_chain(TaskType.FAST_SCAN)
        assert chain[0] == "gemini-2.5-flash-lite"

        router_custom = DynamicModelRouter(
            routing_mode=MANUAL_MODEL_ROUTING_MODE,
            manual_model="flash-lite",
        )
        assert router_custom.select_model(TaskType.FAST_SCAN) == "flash-lite"
    finally:
        sv.shutdown_async()


def test_aq_key_authenticates_via_standard_ai_studio_with_model_fallback() -> None:
    from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
        build_genai_client_kwargs,
        classify_api_key,
        is_ai_studio_api_key,
    )
    from pdf_doc_manager.infrastructure.ai.key_provisioner import extract_api_keys_from_text
    from pdf_doc_manager.infrastructure.ai.model_router import build_connection_test_model_chain

    aq_key = "AQ.Ab8RN6StandardAiStudioKey1234567890"
    assert is_ai_studio_api_key(aq_key) is True
    assert classify_api_key(aq_key) == "ai_studio"
    # Key provisioner regex accepts both AQ.... and AIzaSy... keys
    extracted = extract_api_keys_from_text(
        f"Keys: {aq_key} and AIzaSyLegacyKey123456789012345678"
    )
    assert extracted == [aq_key, "AIzaSyLegacyKey123456789012345678"]

    # Standard Google AI Studio kwargs MUST NOT force vertexai=True for AQ.Ab8RN6...
    std_kwargs = build_genai_client_kwargs(aq_key)
    assert std_kwargs == {
        "api_key": aq_key,
        "http_options": {"timeout": 30_000},
    }
    assert "vertexai" not in std_kwargs
    # Explicit vertexai=True still supported if requested
    assert build_genai_client_kwargs(aq_key, vertexai=True)["vertexai"] is True

    # 1. Verify selected model is tested FIRST, then active fallback models
    assert build_connection_test_model_chain("gemini-4-hydrogen") == [
        "gemini-4-hydrogen",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
        "gemini-3-flash-preview",
    ]

    # 2. Verify AQ.Ab8RN6... authenticates via standard genai.Client(api_key=key) (NO vertexai=True)
    #    and auto-falls back when gemini-4-hydrogen returns 403/404
    client_inits: list[dict[str, Any]] = []
    attempted_models: list[str] = []

    class _FakeModelsApi:
        def generate_content(self, *, model: str, contents: Any) -> dict[str, Any]:
            attempted_models.append(model)
            if model == "gemini-4-hydrogen":
                raise RuntimeError("403 PERMISSION_DENIED: model not available on project")
            if model == "gemini-2.5-flash":
                raise RuntimeError("404 NOT_FOUND: model disabled")
            return {"text": '{"ok": true}'}

    class _FakeGenaiClient:
        def __init__(self, **kwargs: Any) -> None:
            client_inits.append(kwargs)
            self.models = _FakeModelsApi()

    class _FakeGenaiModule:
        Client = _FakeGenaiClient

    cfg = AiConfig(
        enabled=True,
        api_keys=[aq_key],
        model="gemini-4-hydrogen",
        model_routing_mode=MANUAL_MODEL_ROUTING_MODE,
    )
    client = GeminiVisionClient(
        cfg,
        genai_module=_FakeGenaiModule,
        sleep_fn=lambda _: None,
    )
    st = client.test_connection(timeout_seconds=30)

    assert len(client_inits) == 1
    assert "vertexai" not in client_inits[0]
    assert client_inits[0]["api_key"] == aq_key
    assert client_inits[0]["http_options"] == {"timeout": 30_000}
    assert attempted_models == ["gemini-4-hydrogen", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    assert st.ok is True
    assert st.model == "gemini-2.5-flash-lite"
    assert client.last_used_endpoint_type == "ai_studio"


# ---------------------------------------------------------------------------
# 3. Keep Browser Open on Manual Project Creation & Support Existing Cloud Projects
# ---------------------------------------------------------------------------


def test_key_provisioner_supports_existing_project_fallback(tmp_path: Path) -> None:
    created_key = "AIzaSyExistingProjKey0123456789ABCDEFGH"
    clicked_selectors: list[str] = []
    context_closed = {"closed": False}

    class _FakeLocator:
        def __init__(self, page: Any, selector: str) -> None:
            self._page = page
            self._selector = selector
            self.first = self

        def click(self, timeout: int = 5000) -> None:
            clicked_selectors.append(self._selector)
            low_sel = self._selector.lower()
            if "new project" in low_sel or "new-project" in low_sel:
                raise RuntimeError("New project option restricted by Google")
            if "existing project" in low_sel or "existing-project" in low_sel:
                self._page.html_body = f"<div>Your key: {created_key}</div>"

        def inner_text(self, timeout: int = 3000) -> str:
            return self._page.html_body

    class _FakePage:
        def __init__(self) -> None:
            self.url = "https://aistudio.google.com/apikey"
            self.html_body = "<div>API Keys</div>"

        def goto(self, url: str, timeout: int = 5000) -> None:
            self.url = url

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(self, selector)

        def content(self) -> str:
            return self.html_body

    class _FakeContext:
        def __init__(self) -> None:
            self.pages = [_FakePage()]

        def close(self) -> None:
            context_closed["closed"] = True

    class _FakePlaywright:
        def __init__(self) -> None:
            self.chromium = self

        def launch_persistent_context(self, **kwargs: Any) -> _FakeContext:
            return _FakeContext()

        def __enter__(self) -> _FakePlaywright:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    prov = ApiKeyProvisioner(
        playwright_factory=lambda: _FakePlaywright(),
        validator_fn=lambda k: (True, "OK"),
        sleep_fn=lambda _: None,
    )
    res = prov.provision_keys(
        KeyProvisionConfig(
            target_count=1,
            user_data_dir=tmp_path / "prof_existing",
            prefer_cdp=False,
            allow_existing_project=True,
            keep_browser_open_on_error=True,
        )
    )
    assert res.ok is True
    assert res.used_existing_project is True
    assert res.added_keys == [created_key]
    assert res.browser_kept_open is False
    assert context_closed["closed"] is True
    assert any("existing project" in s.lower() for s in clicked_selectors)


def test_key_provisioner_keeps_browser_open_on_google_cloud_console_error(
    tmp_path: Path,
) -> None:
    app = _get_qapp()
    context_closed = {"closed": False}

    class _FakeLocator:
        def __init__(self, page: Any, selector: str) -> None:
            self._page = page
            self._selector = selector
            self.first = self

        def click(self, timeout: int = 5000) -> None:
            if "Create API key')" in self._selector:
                self._page.html_body = (
                    "<div>Unable to create API key. Please open Google Cloud Console "
                    "to create or select a project.</div>"
                )
                return
            raise RuntimeError("Option not available")

        def inner_text(self, timeout: int = 3000) -> str:
            return self._page.html_body

    class _FakePage:
        def __init__(self) -> None:
            self.url = "https://aistudio.google.com/apikey"
            self.html_body = "<div>API Keys</div>"

        def goto(self, url: str, timeout: int = 5000) -> None:
            self.url = url

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(self, selector)

        def content(self) -> str:
            return self.html_body

    class _FakeContext:
        def __init__(self) -> None:
            self.pages = [_FakePage()]

        def close(self) -> None:
            context_closed["closed"] = True

    class _FakePlaywright:
        def __init__(self) -> None:
            self.chromium = self

        def launch_persistent_context(self, **kwargs: Any) -> _FakeContext:
            return _FakeContext()

        def __enter__(self) -> _FakePlaywright:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    prov = ApiKeyProvisioner(
        playwright_factory=lambda: _FakePlaywright(),
        validator_fn=lambda k: (True, "OK"),
        sleep_fn=lambda _: None,
    )
    res = prov.provision_keys(
        KeyProvisionConfig(
            target_count=1,
            user_data_dir=tmp_path / "prof_keep_open",
            prefer_cdp=False,
            keep_browser_open_on_error=True,
            manual_wait_seconds=2.0,
        )
    )
    assert res.ok is False
    assert res.manual_intervention_needed is True
    assert res.browser_kept_open is True
    assert context_closed["closed"] is False, "Browser context must stay open for manual Cloud Console action!"
    joined_logs = "\n".join(res.logs)
    assert "Google Cloud Console" in joined_logs
    assert "GIỮ MỞ" in joined_logs

    # Also verify AutoKeyProvisionWizardDialog defaults keep_browser_open_on_error to checked
    db, cfg = _init_db_and_cfg(tmp_path / "wiz_ctx")
    wiz = AutoKeyProvisionWizardDialog(SettingsService(db, cfg))
    assert wiz.chk_keep_browser_open.isChecked() is True
    wiz._on_finished(res)
    _process_layout(app)
    assert "GIỮ MỞ" in wiz.lbl_status.text()
    assert "Google Cloud Console" in wiz.lbl_status.text()
