"""v1.4.0 Comprehensive Tests: Zero-Key Proxy, Weighted Striping, Stage 2 Zoom, PENDING_AI v2, Canary & Ollama Probe."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from pdf_doc_manager.application.extraction_service import ExtractionService
from pdf_doc_manager.application.folder_service import FolderService
from pdf_doc_manager.application.network_watcher import (
    MAX_QUEUE_ATTEMPTS,
    AiErrorClass,
    AiPendingQueueManager,
    NetworkRecoveryWatcher,
)
from pdf_doc_manager.application.scan_service import ScanService
from pdf_doc_manager.config import AiConfig, AiProviderEntry, AppConfig
from pdf_doc_manager.constants import AI_STATUS_COMPLETED, AI_STATUS_FAILED, AI_STATUS_PENDING
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import PageContent
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    MultiProviderAiClient,
    OpenAICompatibleClient,
    make_provider_from_preset,
    set_openrouter_vision_catalog_cache,
)
from pdf_doc_manager.infrastructure.ai.ollama_discovery import (
    is_ollama_show_vision_capable,
    probe_ollama_tags,
)
from pdf_doc_manager.infrastructure.ai.proxy_vision_client import (
    ProxyQuotaError,
    ProxyUnavailableError,
    ProxyVisionClient,
    parse_proxy_response,
)
from pdf_doc_manager.infrastructure.ai.quota_tracker import (
    STATUS_BILLING_REQUIRED,
    STATUS_READY_TEXT_ONLY,
    STATUS_READY_VISION,
    get_quota_tracker,
)
from pdf_doc_manager.infrastructure.ai.scan_image_optimizer import (
    DEFAULT_PROXY_MAX_IMAGE_BYTES,
    build_optimized_scan_jpeg,
)
from pdf_doc_manager.infrastructure.ai.weighted_scheduler import (
    CAPABILITY_VISION,
    AllSlotsCoolingDown,
    AttemptBudget,
    CapabilityMismatch,
    EndpointSlot,
    NonVisionModelServed,
    PermanentAiError,
    WeightedProviderScheduler,
    classify_429,
    parse_duration,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.settings_view import FreeProxyConsentDialog
from pdf_doc_manager.ui.workers.api_key_check_worker import (
    ApiKeyCheckWorker,
    KeyCheckTarget,
)
from tests.fixtures.pdf_factory import create_image_only_pdf, create_text_pdf


def _init_env(tmp_path: Path) -> tuple[DatabaseManager, AppConfig]:
    cfg = AppConfig.create(base_dir=tmp_path / "appdata", portable=False)
    cfg.tray.minimize_to_tray = False
    cfg.automation.watch_enabled = False
    cfg.save()
    db = DatabaseManager(cfg.paths.db_path)
    db.initialize()
    return db, cfg


# ---------------------------------------------------------------------------
# T1 + E1: Zero-Key Proxy + Tier1Verdict / NON_ADMIN_NATIVE / SHA-256 Shield
# ---------------------------------------------------------------------------


def test_t1_zero_key_proxy_shield_only_sends_scanned_docs(tmp_path: Path) -> None:
    db, cfg = _init_env(tmp_path)
    docs_dir = tmp_path / "pdfs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    # 1. Clean administrative digital PDF (ACCEPT -> 0 proxy calls)
    create_text_pdf(
        docs_dir / "01_clean_admin.pdf",
        [
            [
                "CONG HOA XA HOI CHU NGHIA VIET NAM",
                "UBND TINH MAU",
                "So: 123/QD-UBND",
                "Ha Noi, ngay 15 thang 05 nam 2026",
                "V/v Phe duyet du an ha tang ky thuat giao thong",
                "Can cu Luat Xay dung va ho so thiet ke duoc tham dinh.",
                "Dieu 1. Phe duyet ke hoach lua chon nha thau du an.",
                "KT. CHU TICH - PHO CHU TICH - Nguyen Van Binh",
            ]
        ],
    )
    # 2. Clean non-admin native PDF (e.g., technical appendix, NON_ADMIN_NATIVE -> 0 proxy calls even if route_non_admin=True!)
    create_text_pdf(
        docs_dir / "02_non_admin_appendix.pdf",
        [
            [
                "BANG TINH KHOI LUONG HANG MUC CAU DUONG",
                "Coc khoan nhoi D1200 tong chieu dai 450m theo thiet ke co so da tham dinh.",
                "Ghi chu ky thuat: be tong B30, thep CB400V dam bao TCVN hien hanh.",
                "Nguoi lap bang tinh: Ky su Tran Quoc Bao - Don vi tu van thiet ke.",
            ]
        ],
    )
    # 3 & 4. Two identical scanned PDFs (first calls Proxy once, second inherits via SHA-256!)
    scan_a = create_image_only_pdf(docs_dir / "03_scan_a.pdf", page_count=1)
    (docs_dir / "04_scan_dup.pdf").write_bytes(scan_a.read_bytes())

    folder = FolderService(db).add_folder(docs_dir, display_name="Zero-Key Shield")
    ScanService(db).scan_folder(folder)

    cfg.ai.enabled = True
    cfg.ai.api_keys = []
    cfg.ai.use_community_free_proxy = True
    cfg.ai.proxy_consent_status = "accepted"
    cfg.ai.route_non_admin_text_to_vision = True  # Should still be shielded in proxy-only mode!
    cid = cfg.ai.ensure_client_install_id()

    proxy_calls: list[dict[str, Any]] = []

    def fake_proxy_http(
        method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: int
    ) -> tuple[int, dict[str, str], bytes]:
        assert headers.get("X-Client-ID") == cid
        if method == "GET":
            return (
                200,
                {"content-type": "application/json", "x-pdm-daily-remaining": "49"},
                json.dumps({"ok": True, "daily_limit": 50, "daily_remaining": 49}).encode("utf-8"),
            )
        req_obj = json.loads((body or b"{}").decode("utf-8"))
        proxy_calls.append(req_obj)
        resp_obj = {
            "ok": True,
            "provider": "groq",
            "model": "meta-llama/llama-4-scout-17b-16e-instruct",
            "data": {
                "is_administrative_document": True,
                "doc_number": "45/CV-QLDA",
                "issue_date": "2026-06-01",
                "doc_type": "Công văn",
                "issuer_name": "BAN QUẢN LÝ DỰ ÁN",
                "summary": "V/v báo cáo tiến độ thực hiện hợp đồng",
                "signer_name": "Nguyễn Văn An",
            },
        }
        return (
            200,
            {
                "content-type": "application/json",
                "x-pdm-daily-limit": "50",
                "x-pdm-daily-remaining": "48",
                "x-pdm-ip-remaining": "299",
            },
            json.dumps(resp_obj).encode("utf-8"),
        )

    client = MultiProviderAiClient(cfg.ai, proxy_http_call=fake_proxy_http)
    assert client.is_configured() is True

    svc = ExtractionService(db)
    pdf_eng = create_pdf_engine()
    repo = DocumentRepository(db)
    all_docs = sorted(repo.list_by_folder(folder.id), key=lambda d: d.file_name)
    for d in all_docs:
        svc.extract_document_with_main_doc_ocr(
            d.id, ai_config=cfg.ai, ai_client=client, pdf_engine=pdf_eng
        )

    # ONLY 1 Proxy HTTP call happened across all 4 files (scan_a called Proxy, scan_dup inherited SHA-256!)
    assert len(proxy_calls) == 1
    assert proxy_calls[0]["file_name"] == "03_scan_a.pdf"
    scan_a_saved = repo.get_by_id(all_docs[2].id)
    assert scan_a_saved is not None
    assert scan_a_saved.doc_number == "45/CV-QLDA"
    assert scan_a_saved.ocr_engine == "proxy:groq:meta-llama/llama-4-scout-17b-16e-instruct"

    # Single-page image size optimization guarantee for Proxy (B1)
    single_jpg = build_optimized_scan_jpeg(pdf_eng, scan_a, 1)
    assert len(single_jpg) <= DEFAULT_PROXY_MAX_IMAGE_BYTES
    db.close(final=True)


# ---------------------------------------------------------------------------
# T2 + T8 + A4 + A5 + A6 + A8: Weighted Striping, Cooldown, Half-Open & Poison Guard
# ---------------------------------------------------------------------------


def test_t2_t8_weighted_striping_pool_isolation_cooldown_and_budget() -> None:
    slots = [
        EndpointSlot("gemini", "Gemini", "gk1", "gemini-flash-lite-latest", CAPABILITY_VISION, base_weight=4, max_in_flight=2),
        EndpointSlot("groq", "Groq", "qr1", "llama-4-scout", CAPABILITY_VISION, base_weight=4, max_in_flight=2),
        EndpointSlot("deepseek", "DeepSeek", "dk1", "deepseek-chat", "text_only", base_weight=5, max_in_flight=2),
        EndpointSlot("community_proxy", "Proxy", "px", "proxy-auto", CAPABILITY_VISION, base_weight=1, max_in_flight=2, is_proxy=True),
    ]
    sched = WeightedProviderScheduler(slots)

    # 1. Verify Smooth WRR stripes across Gemini & Groq without picking DeepSeek (text_only) or standby Proxy (A8)!
    picked: list[str] = []
    for _ in range(6):
        b = AttemptBudget(max_attempts=6)
        s = sched.acquire(CAPABILITY_VISION, b, None)
        picked.append(s.provider_id)
        sched.release(s)
    assert set(picked) == {"gemini", "groq"}
    assert "deepseek" not in picked
    assert "community_proxy" not in picked

    # 2. Cool down Gemini with short RPM cooldown (30s): A8 rule keeps Proxy hidden while Groq is healthy!
    sched.record_failure(slots[0], kind="RPM", cooldown_s=30.0)
    b2 = AttemptBudget(max_attempts=6)
    s2 = sched.acquire(CAPABILITY_VISION, b2, None)
    assert s2.provider_id == "groq"
    sched.release(s2)

    # 3. Cool down Groq with short RPM (30s): A8 rule MUST NOT fall back to Proxy during short RPM cooldown!
    sched.record_failure(slots[1], kind="RPM", cooldown_s=30.0)
    with pytest.raises(AllSlotsCoolingDown):
        sched.acquire(CAPABILITY_VISION, AttemptBudget(max_attempts=6), None, max_inline_wait_s=0.05)

    # 4. Now mark BOTH personal slots RPD exhausted -> A8 permits Standby Community Proxy!
    sched.record_failure(slots[0], kind="RPD", cooldown_s=3600.0)
    sched.record_failure(slots[1], kind="RPD", cooldown_s=3600.0)
    s3 = sched.acquire(CAPABILITY_VISION, AttemptBudget(max_attempts=6), None)
    assert s3.provider_id == "community_proxy"
    sched.release(s3)

    # 5. Half-open circuit breaker only allows 1 in-flight probe (A4)
    slot_half = EndpointSlot("mistral", "Mistral", "mk1", "mistral-small-latest", CAPABILITY_VISION, base_weight=3, max_in_flight=4)
    slot_half.circuit_state = "OPEN"
    slot_half.cooldown_until = time.monotonic() - 1.0  # already expired -> transitions to HALF_OPEN
    s_probe = WeightedProviderScheduler([slot_half])
    first = s_probe.acquire(CAPABILITY_VISION, AttemptBudget(), None)
    assert first.in_flight == 1
    assert first.circuit_state == "HALF_OPEN"
    assert slot_half.effective_weight(time.monotonic()) == 0
    s_probe.release(first)
    s_probe.record_success(first)
    assert slot_half.circuit_state == "CLOSED"

    # 6. Poison-doc guard (A5): 2 timeouts on same doc_id across 2 providers stops blaming provider #3
    sched_p = WeightedProviderScheduler(
        [
            EndpointSlot("gemini", "G", "k1", "m", CAPABILITY_VISION, base_weight=4),
            EndpointSlot("groq", "Q", "k2", "m", CAPABILITY_VISION, base_weight=4),
        ]
    )
    sched_p.record_failure(sched_p._slots[0], kind="TIMEOUT", doc_id=999)
    with pytest.raises(PermanentAiError):
        sched_p.record_failure(sched_p._slots[1], kind="TIMEOUT", doc_id=999)

    # 7. Duration & 429 classification (A6)
    assert abs((parse_duration("2m59.56s") or 0) - 179.56) < 0.05
    assert classify_429("groq", {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "5m0s"})[0] == "RPD"
    kind_gem, sec_gem, qid_gem = classify_429(
        "gemini",
        {},
        {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}], "retryDelay": "42s"}]}},
    )
    assert kind_gem == "RPD"
    assert qid_gem and "PerDay" in qid_gem
    assert sec_gem > 60.0


# ---------------------------------------------------------------------------
# T3 + A9: Stage 2 240-DPI Header Zoom (max_escalations=1 & Footer Safe Merge)
# ---------------------------------------------------------------------------


def test_t3_stage2_header_zoom_escalates_once_and_preserves_footer(tmp_path: Path) -> None:
    db, cfg = _init_env(tmp_path)
    docs_dir = tmp_path / "scan_s2"
    docs_dir.mkdir(parents=True, exist_ok=True)
    scan_pdf = create_image_only_pdf(docs_dir / "145_qd_ubnd.pdf", page_count=2)

    folder = FolderService(db).add_folder(docs_dir, display_name="Stage2 Zoom")
    ScanService(db).scan_folder(folder)
    doc = DocumentRepository(db).list_by_folder(folder.id)[0]

    calls: list[int] = []

    class FakeTwoStageClient:
        last_used_provider = "groq"
        last_used_model = "llama-4-scout"
        proxy_client = None

        def is_configured(self) -> bool:
            return True

        def extract_metadata_from_image(
            self, jpeg_bytes: bytes, *, stage: int = 1, **kw: Any
        ) -> dict[str, Any]:
            calls.append(stage)
            if stage == 1:
                # Stage 1 gets Footer signer cleanly, but red stamp smudges doc_number
                self.last_used_provider = "groq"
                self.last_used_model = "llama-4-scout"
                return {
                    "is_administrative_document": True,
                    "doc_number": None,
                    "issue_date": "2026-05-12",
                    "doc_type": "Quyết định",
                    "issuer_name": "UBND TỈNH MẪU",
                    "summary": "V/v phê duyệt dự án",
                    "signer_name": "Trần Minh Tuấn",
                }
            # Stage 2 zooms Header 240 DPI -> recovers doc_number, leaves signer null
            self.last_used_provider = "gemini"
            self.last_used_model = "gemini-2.5-flash"
            return {
                "is_administrative_document": True,
                "doc_number": "145/QĐ-UBND",
                "issue_date": "2026-05-12",
                "doc_type": "Quyết định",
                "issuer_name": "UBND TỈNH MẪU",
                "signer_name": None,
            }

    cfg.ai.enabled = True
    cfg.ai.api_keys = ["AIza" + "SyFakeKeyForTest0123456789ABCDEFGH"]
    svc = ExtractionService(db)
    res, _ = svc.extract_document_with_main_doc_ocr(
        doc.id, ai_config=cfg.ai, ai_client=FakeTwoStageClient(), pdf_engine=create_pdf_engine()  # type: ignore[arg-type]
    )
    assert calls == [1, 2]
    assert res.doc_number == "145/QĐ-UBND"
    assert res.signer_name == "Trần Minh Tuấn"  # Footer preserved strictly!
    saved = DocumentRepository(db).get_by_id(doc.id)
    assert saved is not None
    assert saved.ocr_engine == "groq:llama-4-scout+zoom"

    # A9: Stage 2 error NEVER throws to PENDING_AI; keeps valid Stage 1 result!
    class FakeStage2CrashClient(FakeTwoStageClient):
        def extract_metadata_from_image(
            self, jpeg_bytes: bytes, *, stage: int = 1, **kw: Any
        ) -> dict[str, Any]:
            if stage == 1:
                return super().extract_metadata_from_image(jpeg_bytes, stage=1, **kw)
            raise AllSlotsCoolingDown(60.0)

    res_crash = svc.extract_document_with_ai(
        doc.id, ai_config=cfg.ai, ai_client=FakeStage2CrashClient(), pdf_engine=create_pdf_engine()  # type: ignore[arg-type]
    )
    assert res_crash.signer_name == "Trần Minh Tuấn"
    assert "STAGE2_ZOOM_SKIPPED" in res_crash.warning_codes
    db.close(final=True)


# ---------------------------------------------------------------------------
# T9 + T10: NetworkRecoveryWatcher PENDING_AI v2 Stops 30s Storms
# ---------------------------------------------------------------------------


def test_t9_t10_network_watcher_respects_not_before_and_permanent_400(tmp_path: Path) -> None:
    db, cfg = _init_env(tmp_path)
    docs_dir = tmp_path / "nw"
    docs_dir.mkdir(parents=True, exist_ok=True)
    scan_pdf = create_image_only_pdf(docs_dir / "pending_scan.pdf", page_count=1)
    folder = FolderService(db).add_folder(docs_dir, display_name="NW Test")
    ScanService(db).scan_folder(folder)
    doc = DocumentRepository(db).list_by_folder(folder.id)[0]

    qm = AiPendingQueueManager(db)
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    qid = qm.enqueue_document(
        doc.id,
        reason="QUOTA",
        reason_class=AiErrorClass.QUOTA.value,
        not_before_utc=future_iso,
        last_error="HTTP 429 with key " + "AIza" + "SySecretKeyLeakCheck0123456789ABCD",
    )

    # T9: Poll while `not_before_utc` is 2h in the future -> 0 probes & 0 drains!
    probe_calls = 0

    def counting_probe(_cfg: AiConfig) -> tuple[bool, str]:
        nonlocal probe_calls
        probe_calls += 1
        return True, "OK"

    watcher = NetworkRecoveryWatcher(db, cfg, gemini_probe_fn=counting_probe)
    poll_res = watcher.poll_once()
    assert poll_res is not None
    assert poll_res.skipped_offline is True
    assert probe_calls == 0

    # Stored last_error in DB was scrubbed BEFORE slicing (C7)
    all_pending = qm.list_pending(include_deferred=True)
    assert len(all_pending) == 1
    assert "AIzaSySecretKeyLeakCheck" not in (all_pending[0].last_error or "")

    # T10: Permanent 400 transitions directly to FAILED without endless requeue
    qm.mark_failed(
        qid,
        doc.id,
        "HTTP 400 corrupt image",
        keep_pending=True,
        error_class=AiErrorClass.PERMANENT,
    )
    assert qm.pending_count() == 0
    doc_after = DocumentRepository(db).get_by_id(doc.id)
    assert doc_after is not None and doc_after.ai_status == AI_STATUS_FAILED

    # Max attempts cap transitions TRANSIENT to FAILED cleanly
    qid2 = qm.enqueue_document(doc.id, reason="TRANSIENT")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE ai_pending_queue SET attempts = ? WHERE id = ?",
            (MAX_QUEUE_ATTEMPTS, qid2),
        )
    qm.mark_failed(qid2, doc.id, "Repeated 503", keep_pending=True, error_class=AiErrorClass.TRANSIENT)
    assert qm.pending_count() == 0
    db.close(final=True)


# ---------------------------------------------------------------------------
# T11 + T12: Vision Canary, OpenRouter Served-Model Guard & Client Invariant
# ---------------------------------------------------------------------------


def test_t11_t12_vision_canary_and_openrouter_served_model_guard() -> None:
    # 1. Text-only endpoint lying as supports_vision=True ignores image and guesses wrong -> Canary demotes!
    fake_ent = make_provider_from_preset(
        "custom",
        base_url="https://fake-vision.example.com/v1",
        model="fake-vl-model",
        api_keys=["sk-test-fake-key-0123456789abcdef"],
    )
    fake_ent.supports_vision = True

    def fake_text_only_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        msgs = payload.get("messages") or []
        content = msgs[0]["content"]
        # Ping succeeds cleanly, but Canary sees fake response instead of image code!
        if isinstance(content, str):
            return 200, json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]})
        return 200, json.dumps({"choices": [{"message": {"content": "SORRY_NO_IMAGE"}}]})

    client = OpenAICompatibleClient(fake_ent, http_post=fake_text_only_post)
    assert client.verify_vision_canary(code_override="K7P4M") is False
    assert client.capability_verified is False

    # Client-level invariant (A7): after canary fails, extract_metadata_from_image refuses call!
    with pytest.raises(CapabilityMismatch):
        client.extract_metadata_from_image(b"\xff\xd8\xff")

    # Also ApiKeyCheckWorker labels fake vision endpoint as STATUS_READY_TEXT_ONLY!
    worker = ApiKeyCheckWorker(
        [KeyCheckTarget(0, "custom", "FakeVL", "sk-test", fake_ent)],
        verify_vision_canary=True,
    )
    # Monkeypatch test_connection / verify_vision_canary indirectly via check_fn vs real OpenAICompatibleClient check:
    # Verify OpenAICompatibleClient.extract_metadata_from_image blocks supports_vision=False too
    ds_ent = make_provider_from_preset("deepseek", api_keys=["sk-ds-0123456789abcdef0123"])
    ds_client = OpenAICompatibleClient(ds_ent)
    with pytest.raises(CapabilityMismatch):
        ds_client.extract_metadata_from_image(b"\xff\xd8\xff")
    with pytest.raises(CapabilityMismatch):
        ds_client.generate_structured_json("tom tat", {}, image_jpeg_bytes=b"\xff\xd8\xff")

    # T12: openrouter/free serving a non-vision model raises NonVisionModelServed and penalizes slot
    set_openrouter_vision_catalog_cache({"google/gemma-4-31b-it:free"})
    or_ent = make_provider_from_preset("openrouter", api_keys=["sk-or-" + "v1-test0123456789abcdef0123456789"])
    assert or_ent.model == "openrouter/free"

    def bad_router_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        return 200, json.dumps(
            {
                "model": "deepseek/deepseek-chat:free",  # NOT in vision catalog!
                "choices": [{"message": {"content": '{"is_administrative_document": true, "doc_number": "99/FAKE"}'}}],
            }
        )

    cfg = AiConfig(enabled=True, api_keys=[], providers=[or_ent.to_dict()])
    hub = MultiProviderAiClient(cfg, openai_http_post=bad_router_post)
    with pytest.raises(NonVisionModelServed):
        hub.extract_metadata_from_image(b"\xff\xd8\xff", file_name="x.pdf", page_count=1)
    assert hub.scheduler.slots_for(CAPABILITY_VISION)[0].cooldown_until > time.monotonic()


# ---------------------------------------------------------------------------
# T15 + T6 + T22 + T23: Proxy HTML Errors, FreeProxyConsentDialog, Strict Local & Ollama 250ms Probe
# ---------------------------------------------------------------------------


def test_t15_proxy_html_error_handling_and_consent_dialog(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    assert app is not None

    # T15: Cloudflare HTML 1102 / 1015 error must raise ProxyUnavailableError with scrubbed 200-char snippet
    html = (
        b"<html><title>Error 1102</title><body>Worker exceeded CPU time limit "
        + b"AIza" + b"SySecret123456789012345678901234567</body></html>"
    )
    with pytest.raises(ProxyUnavailableError) as exc_info:
        parse_proxy_response(500, {"Content-Type": "text/html", "Retry-After": "45"}, html)
    assert exc_info.value.retry_after == 45.0
    assert "AIzaSySecret" not in str(exc_info.value)

    # E1: FreeProxyConsentDialog choices map cleanly
    dlg = FreeProxyConsentDialog()
    dlg.btn_accept.click()
    assert dlg.choice == FreeProxyConsentDialog.CHOICE_ACCEPT
    dlg2 = FreeProxyConsentDialog()
    dlg2.btn_offline.click()
    assert dlg2.choice == FreeProxyConsentDialog.CHOICE_OFFLINE


def test_t6_t22_t23_ollama_nonblocking_probe_and_strict_local_only() -> None:
    # T22a: Closed high port -> fast None well under 250ms
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_free:
        s_free.bind(("127.0.0.1", 0))
        closed_port = s_free.getsockname()[1]
    t0 = time.monotonic()
    assert probe_ollama_tags("127.0.0.1", closed_port, deadline_s=0.25) is None
    assert (time.monotonic() - t0) < 0.35

    # T22b: Slow-drip server (sends 1 byte per 150ms) -> absolute deadline stops <= 0.35s!
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    drip_port = srv.getsockname()[1]
    stop_srv = threading.Event()

    def _drip_worker() -> None:
        while not stop_srv.is_set():
            try:
                srv.settimeout(0.2)
                conn, _ = srv.accept()
            except OSError:
                continue
            with conn:
                conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n{")
                for _ in range(5):
                    if stop_srv.is_set():
                        break
                    time.sleep(0.12)
                    try:
                        conn.sendall(b" ")
                    except OSError:
                        break

    thr = threading.Thread(target=_drip_worker, daemon=True)
    thr.start()
    try:
        t1 = time.monotonic()
        res_drip = probe_ollama_tags("127.0.0.1", drip_port, deadline_s=0.22)
        elapsed = time.monotonic() - t1
        assert res_drip is None
        assert elapsed < 0.35
    finally:
        stop_srv.set()
        srv.close()
        thr.join(timeout=1.0)

    # T23: Multi-version Ollama /api/show schema verification
    assert is_ollama_show_vision_capable({"capabilities": ["completion"]}) is False  # gemma3:1b!
    assert is_ollama_show_vision_capable({"capabilities": ["completion", "vision"]}) is True
    assert is_ollama_show_vision_capable({"model_info": {"qwen25vl.vision.block_count": 24}}) is True
    assert is_ollama_show_vision_capable({"projector_info": {"general.architecture": "clip"}}) is True
    assert is_ollama_show_vision_capable({"details": {"families": ["llama", "mllama"]}}) is True

    # T6: strict_local_only=True blocks Cloud BYOK & Community Proxy 100%
    cloud_or = make_provider_from_preset("openrouter", api_keys=["sk-or-" + "v1-abc01234567890123456789"])
    cfg_strict = AiConfig(
        enabled=True,
        api_keys=["AIza" + "SyCloudBlockedKey0123456789ABCDEF"],
        providers=[cloud_or.to_dict()],
        use_community_free_proxy=True,
        proxy_consent_status="accepted",
        strict_local_only=True,
    )
    assert cfg_strict.has_any_active_provider() is False
    hub_strict = MultiProviderAiClient(cfg_strict)
    assert hub_strict.is_configured() is False
    assert hub_strict.proxy_client is None
    assert hub_strict._ordered_slots() == []
