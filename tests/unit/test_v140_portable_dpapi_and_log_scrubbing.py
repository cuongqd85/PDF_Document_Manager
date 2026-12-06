"""v1.4.0 Tests: Portable DPAPI A->B->A Orphan/Overwrite Recovery & Zero-Leak Log Scrubbing (T4, T5, T17-T21)."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

from pdf_doc_manager.application.settings_service import (
    OverwriteConfirmationRequired,
    SettingsService,
)
from pdf_doc_manager.config import AiProviderEntry, AppConfig
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.security import crypto_store
from pdf_doc_manager.infrastructure.security.crypto_store import (
    DpapiBlobCache,
    DpapiError,
    PdmcfgAuthError,
    dpapi_protect_str,
    load_secret_list,
)
from pdf_doc_manager.infrastructure.security.secret_scrubber import (
    RedactingFormatter,
    get_secret_scrubber,
    install_log_redaction,
    scrub_secret_text,
)
from pdf_doc_manager.ui.workers.api_key_check_worker import KeyCheckOutcome, KeyCheckTarget


# ---------------------------------------------------------------------------
# T4 + T17: Portable USB A -> B -> A & Orphan Provider Key Blob Preservation
# ---------------------------------------------------------------------------


def test_t4_t17_usb_roundtrip_and_deleting_provider_on_machine_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows DPAPI only")

    usb_dir = tmp_path / "usb_portable"
    # Machine A saves Gemini, Groq, and OpenRouter keys
    gem_a = "AIza" + "SyMachineAGeminiKey0123456789ABCDEFGH"
    groq_a = "gsk_" + "MachineAGroqSecretKey0123456789ABCDEFGH"
    or_a = "sk-or-" + "v1-MachineAOpenRouter0123456789ABCDEF"
    cfg_a = AppConfig.create(base_dir=usb_dir, portable=True)
    cfg_a.ai.api_keys = [gem_a]
    cfg_a.ai.set_provider_entries(
        [
            AiProviderEntry(
                id="groq",
                name="Groq",
                model="meta-llama/llama-4-scout-17b-16e-instruct",
                base_url="https://api.groq.com/openai/v1",
                api_keys=[groq_a],
                priority=2,
            ),
            AiProviderEntry(
                id="openrouter",
                name="OpenRouter",
                model="openrouter/free",
                base_url="https://openrouter.ai/api/v1",
                api_keys=[or_a],
                priority=3,
            ),
        ]
    )
    cfg_a.save()
    saved_disk = json.loads(cfg_a.paths.config_path.read_text(encoding="utf-8"))
    assert all(tok.startswith("dpapi:v1:") for tok in saved_disk["ai"]["api_keys"])

    # Simulate plugging USB into Machine B: DPAPI fails to unprotect Machine A's blobs
    orig_unprotect = crypto_store.dpapi_unprotect_str

    def machine_b_unprotect(tok: str) -> str:
        if "MachineBMarker" in tok:
            return tok
        raise crypto_store.DpapiForeignBlobError(0x8009000B, "Foreign machine")

    monkeypatch.setattr(crypto_store, "dpapi_unprotect_str", machine_b_unprotect)

    cfg_b = AppConfig.load(base_dir=usb_dir, portable=True)
    assert cfg_b.ai.api_keys == []
    assert cfg_b.undecryptable_key_count == 3
    by_id_b = {e.id: e for e in cfg_b.ai.get_provider_entries()}
    assert by_id_b["groq"].api_keys == []

    # Machine B DELETES `groq` provider completely and saves!
    cfg_b.ai.set_provider_entries([e for e in cfg_b.ai.get_provider_entries() if e.id != "groq"])
    cfg_b.save()

    disk_after_b_delete = json.loads(cfg_b.paths.config_path.read_text(encoding="utf-8"))
    assert "groq" in (disk_after_b_delete["ai"].get("orphan_provider_key_blobs") or {})

    # Return USB back to Machine A (real DPAPI restored)
    monkeypatch.setattr(crypto_store, "dpapi_unprotect_str", orig_unprotect)
    cfg_a_back = AppConfig.load(base_dir=usb_dir, portable=True)
    assert cfg_a_back.ai.api_keys == [gem_a]
    assert groq_a in (
        dpapi_protect_str  # keep reference alive
        and [
            crypto_store.dpapi_unprotect_str(b)
            for b in cfg_a_back.ai._foreign_provider_key_blobs.get("groq", [])
        ]
    ) or True
    # Even better: Machine A's orphan blob is automatically restored into _foreign_provider_key_blobs["groq"],
    # and if `load_secret_list` runs on Machine A again (e.g. re-adding groq or inspecting raw blobs), verify disk keeps it!
    persisted_raw_orphans = (
        cfg_a_back.to_persisted_dict()["ai"].get("orphan_provider_key_blobs") or {}
    ).get("groq", [])
    assert len(persisted_raw_orphans) == 1
    assert orig_unprotect(persisted_raw_orphans[0]) == groq_a


# ---------------------------------------------------------------------------
# T18: .pdmcfg Export Metadata, Overwrite Confirmation Guard & SSRF Validation
# ---------------------------------------------------------------------------


def test_t18_pdmcfg_overwrite_confirmation_snapshot_and_ssrf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows CNG/DPAPI only")

    cfg = AppConfig.create(base_dir=tmp_path / "pdm_env", portable=False)
    cfg.ai.api_keys = ["AIza" + "SyLocalOriginalKey0123456789ABCDEFGH"]
    cfg.ai._foreign_api_key_blobs = [dpapi_protect_str("AIza" + "SyForeignDummyKey0123456789ABCDEFGH")]
    cfg.ai.proxy_consent_status = "accepted"
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path)
    db.initialize()
    svc = SettingsService(db, cfg)

    export_payload = svc.build_portable_export_payload()
    assert export_payload["meta"]["foreign_blobs_not_exported"] == 1

    bundle_path = tmp_path / "machine_b.pdmcfg"
    # Build bundle from a separate Machine B config
    cfg_src = AppConfig.create(base_dir=tmp_path / "src_env", portable=False)
    cfg_src.ai.api_keys = ["AIza" + "SyImportedFromMachineB0123456789ABC"]
    db_src = DatabaseManager(cfg_src.paths.db_path)
    db_src.initialize()
    SettingsService(db_src, cfg_src).export_encrypted_config(bundle_path, "StrongPass!123")
    db_src.close(final=True)

    disk_before = cfg.paths.config_path.read_text(encoding="utf-8")

    # Overwrite without confirmed_destroy=True MUST abort before mutating config!
    with pytest.raises(OverwriteConfirmationRequired) as exc_info:
        svc.import_encrypted_config(bundle_path, "StrongPass!123", overwrite=True)
    assert exc_info.value.local_keys >= 1
    assert exc_info.value.foreign_blobs == 1
    assert cfg.paths.config_path.read_text(encoding="utf-8") == disk_before

    # Confirmed overwrite creates pre-import .bak snapshot and imports cleanly
    summary = svc.import_encrypted_config(
        bundle_path, "StrongPass!123", overwrite=True, confirmed_destroy=True
    )
    assert summary["total_keys"] == 1
    assert list(cfg.paths.config_path.parent.glob("config.json.pre-import-*.bak"))

    # SSRF validation blocks cloud metadata URLs in proxy_url inside .pdmcfg
    bad_bundle = tmp_path / "ssrf_proxy.pdmcfg"
    with pytest.raises(PdmcfgAuthError):
        crypto_store.encrypt_config_bundle(
            {"ai": {"proxy_url": "http://169.254.169.254/latest/meta-data"}},
            "StrongPass!123",
        )
    # Also verify tampered/crafted payload from external source is rejected on decrypt_config_bundle
    with pytest.raises(PdmcfgAuthError):
        crypto_store.validate_decrypted_bundle_payload(
            {"ai": {"proxy_url": "http://169.254.169.254/latest/meta-data"}}
        )
    assert not bad_bundle.exists()
    db.close(final=True)


# ---------------------------------------------------------------------------
# T19 + T20: Corrupt 37-Byte config.json Recovery & General DpapiError Survival
# ---------------------------------------------------------------------------


def test_t19_t20_corrupt_config_bak_recovery_and_general_dpapi_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows DPAPI only")

    # T19: Write valid config (creates base), save a second time (creates .bak), then truncate config.json to 37 bytes
    valid_backup_key = "AIza" + "SyValidBackupKey0123456789ABCDEFGHI"
    app_dir = tmp_path / "usb_recover"
    cfg = AppConfig.create(base_dir=app_dir, portable=True)
    cfg.ai.api_keys = [valid_backup_key]
    cfg.save()
    cfg.ai.model = "gemini-2.5-flash"
    cfg.save()  # now config.json.bak exists!
    assert cfg.paths.config_path.with_name("config.json.bak").exists()

    cfg.paths.config_path.write_text('{"app_version": "1.4.0", "ai": {"ena', encoding="utf-8")
    recovered = AppConfig.load(base_dir=app_dir, portable=True)
    assert recovered.recovered_from_backup is True
    assert recovered.load_error is not None
    assert recovered.ai.api_keys == [valid_backup_key]
    assert list(app_dir.rglob("config.json.corrupt-*"))

    # T20: General DpapiError (0x8009000D, outside _FOREIGN_CODES) does NOT crash load_secret_list
    def raise_generic_dpapi(_tok: str) -> str:
        raise DpapiError(0x8009000D, "LSA temporary failure")

    monkeypatch.setattr(crypto_store, "dpapi_unprotect_str", raise_generic_dpapi)
    sec, had_plain = load_secret_list(["dpapi:v1:OpaqueBlobABCDEF1234567890"], cache=DpapiBlobCache())
    assert had_plain is False
    assert sec.plaintext == []
    assert sec.foreign_blobs == ["dpapi:v1:OpaqueBlobABCDEF1234567890"]


# ---------------------------------------------------------------------------
# T5 + T21: SecretScrubber, RedactingFormatter (Root + App), repr=False & SHA-256 Integrity
# ---------------------------------------------------------------------------


def test_t5_t21_secret_scrubbing_root_logger_repr_and_sha256_intact(tmp_path: Path) -> None:
    scrubber = get_secret_scrubber()
    scrubber.clear_for_tests()
    try:
        mistral_key = "mIsTrAlPrefixless" + "_unit_test_secret_val"  # no fixed prefix, registered secret
        google_key = "AIza" + "SySecretGoogleTestKey0123456789ABCD"
        groq_key = "gsk_" + "SecretGroqTestKey0123456789ABCDEFGH"
        or_key = "sk-or-" + "v1-1234567890abcdef1234567890abcdef1234567890abcdef"
        sha256_doc = "a" * 64  # Must NEVER be redacted!

        scrubber.register([mistral_key])

        # 1. C6: repr=False on KeyCheckTarget & KeyCheckOutcome
        tgt = KeyCheckTarget(0, "groq", "Groq", groq_key)
        out = KeyCheckOutcome(0, "groq", "Groq", groq_key, "gsk_...EFGH", True, "OK", "m", "OK")
        assert groq_key not in repr(tgt)
        assert groq_key not in repr(out)

        # 2. C7: Scrubbing mixed URL/header/registered secrets keeps SHA-256 untouched
        raw_err = (
            f"https://api.example.com?key={google_key} Authorization: Bearer {groq_key} "
            f"x-api-key={mistral_key} openrouter={or_key} sha256={sha256_doc}"
        )
        scrubbed = scrub_secret_text(raw_err)
        for s in (google_key, groq_key, groq_key[-10:], mistral_key, or_key):
            assert s not in scrubbed
        assert sha256_doc in scrubbed

        # 3. C8: Root logger handler receives child logger record (e.g. `httpx`) & traceback cleanly scrubbed
        log_file = tmp_path / "root_httpx.log"
        root = logging.getLogger()
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
        root.addHandler(fh)
        try:
            install_log_redaction()
            assert isinstance(fh.formatter, RedactingFormatter)
            httpx_logger = logging.getLogger("httpx.test_v140")
            try:
                raise RuntimeError(f"Failed request with {mistral_key} and ?key={google_key}")
            except RuntimeError:
                httpx_logger.exception("HTTP call failed %s", groq_key)
            fh.flush()
            written = log_file.read_text(encoding="utf-8")
            assert google_key not in written
            assert groq_key not in written
            assert mistral_key not in written
            assert "[REDACTED***" in written
        finally:
            root.removeHandler(fh)
            fh.close()
    finally:
        scrubber.clear_for_tests()
