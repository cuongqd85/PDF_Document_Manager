"""Application service for runtime configuration, UI preferences, Tesseract diagnostics, and Projects."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tempfile
import time
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import Any

from pdf_doc_manager.config import (
    DEFAULT_GEMINI_MODEL,
    AiConfig,
    AiProviderEntry,
    AppConfig,
    OcrConfig,
    parse_api_keys,
)
from pdf_doc_manager.constants import APP_VERSION
from pdf_doc_manager.infrastructure.security.crypto_store import (
    DEFAULT_ITER,
    decrypt_config_bundle,
    encrypt_config_bundle,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import (
    register_runtime_secrets,
    scrub_secret_text,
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
from pdf_doc_manager.infrastructure.ai.proxy_vision_client import (
    ProxyHealthStatus,
    ProxyVisionClient,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import ProjectRepository
from pdf_doc_manager.infrastructure.ocr.factory import OcrEngineFactory


class OverwriteConfirmationRequired(ValueError):
    """Raised before destructive .pdmcfg overwrite unless confirmed_destroy=True (C2)."""

    def __init__(self, local_keys: int, foreign_blobs: int) -> None:
        self.local_keys = int(local_keys)
        self.foreign_blobs = int(foreign_blobs)
        super().__init__(
            f"Ghi đè sẽ xóa {self.local_keys} key cục bộ và {self.foreign_blobs} key của máy khác."
        )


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

    def build_portable_export_payload(self) -> dict[str, Any]:
        """Build portable-safe decrypted payload for `.pdmcfg` export (excludes machine-local paths)."""
        ai_dict = self.config.ai.to_dict()
        rename_dict = asdict(self.config.auto_rename)
        rename_dict["target_dir"] = None
        return {
            "ai": ai_dict,
            "auto_rename": rename_dict,
            "custom_classification_rules": list(self.config.custom_classification_rules),
            "meta": {
                "foreign_blobs_not_exported": int(self.config.undecryptable_key_count),
            },
        }

    def export_encrypted_config(
        self,
        dest_path: Path,
        master_password: str,
        *,
        iterations: int = DEFAULT_ITER,
    ) -> Path:
        """Encrypt portable AI & rules configuration into `.pdmcfg` using Master Password (AES-256-GCM)."""
        target = Path(dest_path).expanduser().resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self.build_portable_export_payload()
        raw = encrypt_config_bundle(
            payload,
            master_password,
            app_version=APP_VERSION,
            iterations=iterations,
        )
        fd, tmp_name = tempfile.mkstemp(
            prefix=target.name + ".",
            suffix=".tmp",
            dir=str(target.parent),
        )
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, target)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp_name)
        return target

    def import_encrypted_config(
        self,
        src_path: Path,
        master_password: str,
        *,
        overwrite: bool = False,
        confirmed_destroy: bool = False,
    ) -> dict[str, int]:
        """Decrypt `.pdmcfg` with Master Password, merge or overwrite AI config, and re-bind to local DPAPI."""
        source = Path(src_path).expanduser().resolve()
        raw = source.read_bytes()
        payload = decrypt_config_bundle(raw, master_password)

        if overwrite:
            local_n = len(self.config.ai.api_keys) + sum(
                len(p.api_keys) for p in self.config.ai.get_provider_entries()
            )
            foreign_n = int(self.config.undecryptable_key_count)
            if (local_n > 0 or foreign_n > 0) and not confirmed_destroy:
                raise OverwriteConfirmationRequired(local_n, foreign_n)
            cfg_path = self.config.paths.config_path
            if cfg_path.exists():
                with contextlib.suppress(OSError):
                    shutil.copy2(
                        cfg_path,
                        cfg_path.with_name(f"{cfg_path.name}.pre-import-{int(time.time())}.bak"),
                    )

        ai_in = payload.get("ai")
        added_keys = 0
        added_providers = 0
        if isinstance(ai_in, dict):
            incoming_keys = parse_api_keys(ai_in.get("api_keys", []))
            register_runtime_secrets(incoming_keys)
            if overwrite:
                self.config.clear_foreign_secret_blobs()
                self.config.ai.api_keys = list(incoming_keys)
                added_keys = len(incoming_keys)
            else:
                merged = list(self.config.ai.api_keys)
                for k in incoming_keys:
                    if k not in merged:
                        merged.append(k)
                        added_keys += 1
                self.config.ai.api_keys = merged

            if "enabled" in ai_in:
                self.config.ai.enabled = bool(ai_in["enabled"])
            if ai_in.get("model"):
                self.config.ai.model = str(ai_in["model"]).strip()
            if ai_in.get("model_routing_mode"):
                self.config.ai.model_routing_mode = str(ai_in["model_routing_mode"]).strip().lower()
            if ai_in.get("offline_policy"):
                self.config.ai.offline_policy = str(ai_in["offline_policy"]).strip().upper()
            if "request_delay_seconds" in ai_in:
                self.config.ai.request_delay_seconds = float(ai_in["request_delay_seconds"])
            if "ai_first_bypass" in ai_in:
                self.config.ai.ai_first_bypass = bool(ai_in["ai_first_bypass"])
            if "route_non_admin_text_to_vision" in ai_in:
                self.config.ai.route_non_admin_text_to_vision = bool(
                    ai_in["route_non_admin_text_to_vision"]
                )
            if "use_community_free_proxy" in ai_in:
                self.config.ai.use_community_free_proxy = bool(ai_in["use_community_free_proxy"])
            if ai_in.get("proxy_consent_status"):
                st_c = str(ai_in["proxy_consent_status"]).strip().lower()
                if st_c in ("unset", "accepted", "declined"):
                    self.config.ai.proxy_consent_status = st_c
            if "proxy_url" in ai_in:
                self.config.ai.proxy_url = str(ai_in.get("proxy_url") or "").strip().rstrip("/")
            if "strict_local_only" in ai_in:
                self.config.ai.strict_local_only = bool(ai_in["strict_local_only"])
            if "stage2_header_zoom_enabled" in ai_in:
                self.config.ai.stage2_header_zoom_enabled = bool(ai_in["stage2_header_zoom_enabled"])
            if ai_in.get("routing_strategy"):
                self.config.ai.routing_strategy = str(ai_in["routing_strategy"]).strip().lower()

            incoming_providers = [
                AiProviderEntry.from_dict(p)
                for p in (ai_in.get("providers") or [])
                if isinstance(p, dict)
            ]
            for inc in incoming_providers:
                register_runtime_secrets(inc.api_keys)
            if overwrite:
                self.config.ai.set_provider_entries(incoming_providers)
                added_providers = len(incoming_providers)
            else:
                existing_entries = self.config.ai.get_provider_entries()
                by_id = {e.id: e for e in existing_entries}
                for inc in incoming_providers:
                    if inc.id in by_id:
                        cur = by_id[inc.id]
                        for k in inc.api_keys:
                            if k not in cur.api_keys:
                                cur.api_keys.append(k)
                                added_keys += 1
                        cur.enabled = cur.enabled or inc.enabled
                        if inc.base_url and not cur.base_url:
                            cur.base_url = inc.base_url
                        if inc.model and not cur.model:
                            cur.model = inc.model
                    else:
                        existing_entries.append(inc)
                        by_id[inc.id] = inc
                        added_providers += 1
                self.config.ai.set_provider_entries(existing_entries)

        rules_in = payload.get("custom_classification_rules")
        if isinstance(rules_in, list):
            if overwrite:
                self.config.custom_classification_rules = [
                    dict(r) for r in rules_in if isinstance(r, dict)
                ]
            else:
                existing_codes = {
                    str(r.get("code") or "").strip().upper()
                    for r in self.config.custom_classification_rules
                }
                for r in rules_in:
                    if isinstance(r, dict):
                        code = str(r.get("code") or "").strip().upper()
                        if code and code not in existing_codes:
                            self.config.custom_classification_rules.append(dict(r))
                            existing_codes.add(code)

        # Save immediately so imported secrets are encrypted under THIS machine's Windows DPAPI
        self.save_config()
        return {
            "added_keys": added_keys,
            "added_providers": added_providers,
            "total_keys": len(self.config.ai.api_keys),
            "total_providers": len(self.config.ai.providers),
        }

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

    def check_proxy_health(self, *, timeout_seconds: int = 10) -> ProxyHealthStatus:
        """Query `GET /v1/health` on configured Free Proxy if enabled and not strict_local_only."""
        if getattr(self.config.ai, "strict_local_only", False):
            return ProxyHealthStatus(ok=False, message="Đang bật chế độ Hồ sơ Mật / Chỉ Offline.")
        url = self.config.ai.effective_proxy_url()
        if not url:
            return ProxyHealthStatus(ok=False, message="URL Free Proxy không hợp lệ.")
        try:
            client = ProxyVisionClient(
                url,
                client_install_id=self.config.ai.ensure_client_install_id(),
                timeout_seconds=max(5, int(timeout_seconds or 10)),
            )
            return client.check_health(timeout_seconds=timeout_seconds)
        except Exception as exc:
            return ProxyHealthStatus(ok=False, message=scrub_secret_text(str(exc))[:180])

    def bulk_import_clipboard_keys(
        self,
        raw_text: str | None,
        *,
        validate_live: bool = True,
        save: bool = True,
        apply_to_config: bool = True,
        timeout_seconds: int = 15,
    ) -> BulkKeyImportResult:
        """Parse pasted keys (`AQ....`, `AIzaSy...`, `gsk_...`, `sk-or-...`), validate live & persist."""
        return bulk_import_keys_from_text(
            raw_text,
            self.config,
            validate_live=validate_live,
            save=save,
            apply_to_config=apply_to_config,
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
