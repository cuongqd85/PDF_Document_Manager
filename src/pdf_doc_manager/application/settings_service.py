"""Application service for runtime configuration, UI preferences, Tesseract diagnostics, and Projects."""

from __future__ import annotations

import json
import unicodedata
from typing import Any

from pdf_doc_manager.config import (
    DEFAULT_GEMINI_MODEL,
    AiConfig,
    AiProviderEntry,
    AppConfig,
    OcrConfig,
    parse_api_keys,
)
from pdf_doc_manager.domain.models import OcrRuntimeStatus, Project, ProjectAlias
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_TIMEOUT_SECONDS,
    GeminiConnectionStatus,
    GeminiVisionClient,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    BulkKeyImportResult,
    OpenAICompatibleClient,
    ProviderConnectionStatus,
    bulk_import_keys_from_text,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import ProjectRepository
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory


def _normalize_alias(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


class SettingsService:
    """Manages AppConfig persistence, SQLite app_settings, OCR check, and project aliases."""

    def __init__(self, db: DatabaseManager, config: AppConfig) -> None:
        self.db = db
        self.config = config
        self.project_repo = ProjectRepository(db)

    def get_config(self) -> AppConfig:
        return self.config

    def save_config(self) -> None:
        self.config.save()

    def check_tesseract(self, *, engine: str | None = None) -> OcrRuntimeStatus:
        """Inspect readiness of configured OCR engine (WinRT/Auto/Tesseract)."""
        cfg = self.config.ocr
        if engine and engine.strip():
            cfg = OcrConfig(
                engine=engine.strip().lower(),
                mode=cfg.mode,
                language=cfg.language,
                fallback_language=cfg.fallback_language,
                default_dpi=cfg.default_dpi,
                retry_dpi=cfg.retry_dpi,
                max_retries=cfg.max_retries,
                max_image_pixels=cfg.max_image_pixels,
                max_workers=cfg.max_workers,
                timeout_seconds=cfg.timeout_seconds,
                tesseract_cmd=cfg.tesseract_cmd,
                tessdata_dir=cfg.tessdata_dir,
                enable_preprocessing=cfg.enable_preprocessing,
                enable_red_stamp_suppression=cfg.enable_red_stamp_suppression,
                enable_cache=cfg.enable_cache,
                smart_early_stop_ocr=cfg.smart_early_stop_ocr,
                smart_early_stop_min_pages=cfg.smart_early_stop_min_pages,
            )
        ocr_engine = OcrEngineFactory.create(cfg)
        return ocr_engine.check_status()

    def check_gemini_api(
        self,
        *,
        api_keys: str | list[str] | None = None,
        model: str | None = None,
        model_routing_mode: str | None = None,
        timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    ) -> GeminiConnectionStatus:
        """Test Gemini API connectivity using provided keys/model or persisted config (30s timeout)."""
        parsed_keys = (
            parse_api_keys(api_keys)
            if api_keys is not None
            else list(self.config.ai.api_keys)
        )
        eff_timeout = max(1, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS))
        cfg = AiConfig(
            enabled=True,
            api_keys=parsed_keys,
            model=(model or self.config.ai.model or DEFAULT_GEMINI_MODEL).strip(),
            model_routing_mode=(
                model_routing_mode or self.config.ai.model_routing_mode
            ),
            timeout_seconds=max(5, eff_timeout),
        )
        return GeminiVisionClient(cfg).test_connection(timeout_seconds=eff_timeout)

    def check_provider_api(
        self,
        entry: AiProviderEntry,
        *,
        timeout_seconds: int = 15,
    ) -> ProviderConnectionStatus:
        """Test connectivity for a specific external OpenAI-Compatible AI provider."""
        eff_timeout = max(3, int(timeout_seconds or 15))
        return OpenAICompatibleClient(entry, timeout_seconds=eff_timeout).test_connection(
            timeout_seconds=eff_timeout
        )

    def bulk_import_clipboard_keys(
        self,
        raw_text: str | None,
        *,
        validate_live: bool = True,
        save: bool = True,
        timeout_seconds: int = 15,
    ) -> BulkKeyImportResult:
        """Parse pasted keys (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`), validate live & persist."""
        return bulk_import_keys_from_text(
            raw_text,
            self.config,
            validate_live=validate_live,
            save=save,
            timeout_seconds=timeout_seconds,
        )

    def discover_gemini_models(
        self,
        *,
        api_keys: str | list[str] | None = None,
        timeout_seconds: int = API_TEST_TIMEOUT_SECONDS,
    ) -> list[str]:
        """Query live non-deprecated Gemini models via `client.models.list()`."""
        parsed_keys = (
            parse_api_keys(api_keys)
            if api_keys is not None
            else list(self.config.ai.api_keys)
        )
        cfg = AiConfig(
            enabled=True,
            api_keys=parsed_keys,
            model=self.config.ai.model,
            model_routing_mode=self.config.ai.model_routing_mode,
            timeout_seconds=max(5, int(timeout_seconds or API_TEST_TIMEOUT_SECONDS)),
        )
        client = GeminiVisionClient(cfg)
        return client.router.discover_models(force_refresh=True)

    def list_projects(self) -> list[Project]:
        return self.project_repo.list_projects()

    def upsert_project(self, code: str, name: str, description: str | None = None) -> int:
        return self.project_repo.upsert_project(
            Project(code=code.strip(), name=name.strip(), description=description)
        )

    def delete_project(self, project_id: int) -> None:
        self.project_repo.delete_project(project_id)

    def list_project_aliases(self, project_id: int) -> list[ProjectAlias]:
        return self.project_repo.list_aliases(project_id)

    def add_project_alias(
        self,
        project_id: int,
        alias_text: str,
        *,
        match_source: str = "BOTH",
    ) -> int:
        cleaned = alias_text.strip()
        return self.project_repo.add_alias(
            ProjectAlias(
                project_id=project_id,
                alias_text=cleaned,
                alias_normalized=_normalize_alias(cleaned),
                match_source=match_source,
            )
        )

    def get_ui_setting(self, key: str, default: Any = None) -> Any:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return default

    def set_ui_setting(self, key: str, value: Any) -> None:
        payload = json.dumps(value, ensure_ascii=False)
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (key, payload),
            )
