"""Comprehensive unit & Qt UI tests for PDF Document Manager v1.1.0 upgrades:
1. Automated Multi-Project API Key Provisioner (Playwright mock + login/2FA pause + deduplication + live ping + fallback).
2. Task-Aware Dynamic Model Router (`client.models.list()`, no deprecated `gemini-2.5-*`, fast vs reasoning routing, fallback & SettingsView toggle).
3. Dedicated `Đổi tên & Lưu trữ` tab (`RenameView`), customizable tokens, editable target filenames, 3 save modes & Ban QLDA 6-folder archive filing; rename controls removed from `SettingsView`.
4. Selective Executive Summary & Urgency/Deadline Extraction (`summary_service.py`, `[✓]` checkboxes + `Tổng hợp ý chính (AI)` button, SQLite & Excel export).
5. 3-pane `Review & Liên kết VB` split-view (`ReviewView` + `ReferenceLinker`), citation extraction, SQLite parent/child links, click-to-jump & auto `Đã trả lời` / `Quá hạn`.
6. Enhanced Non-Standard Engineering Document Classification (all 9+ categories, landscape bottom-right title-block drawing extraction, and custom user-defined rules).
"""

from __future__ import annotations

import json
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.excel_export_service import (
    ExcelExportRequest,
    ExcelExportService,
)
from pdf_doc_manager.application.file_renamer import (
    FileOperationPlanItem,
    build_standardized_filename,
    execute_file_operation,
    resolve_ban_qlda_archive_subfolder,
)
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.application.summary_service import (
    ExecutiveSummaryService,
    format_list_field,
)
from pdf_doc_manager.config import AiConfig, AppConfig
from pdf_doc_manager.constants import (
    APP_VERSION,
    AUTO_MODEL_ROUTING_LABEL,
    AUTO_MODEL_ROUTING_MODE,
    BAN_QLDA_ARCHIVE_FOLDERS,
    MANUAL_MODEL_ROUTING_MODE,
    RENAME_TOKEN_DATE,
    RENAME_TOKEN_DOC_NUMBER,
    RENAME_TOKEN_DOC_TYPE,
    RENAME_TOKEN_ISSUER,
    RENAME_TOKEN_SUMMARY,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_PENDING,
    REPLY_STATUS_REPLIED,
    SAVE_MODE_ARCHIVE_BAN_QLDA,
    SAVE_MODE_COPY_TO_FOLDER,
    SAVE_MODE_IN_PLACE,
    SUPPORTED_GEMINI_MODELS,
)
from pdf_doc_manager.domain.enums import FileSyncState, PdfType, ReviewStatus, TextSource
from pdf_doc_manager.domain.models import (
    BoundingBox,
    DocumentRecord,
    ExtractionResult,
    PageContent,
    PageTextBlock,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    API_TEST_HTTP_OPTIONS,
    API_TEST_TIMEOUT_MS,
    API_TEST_TIMEOUT_SECONDS,
    GEMINI_FALLBACK_MODELS,
    GeminiVisionClient,
    build_genai_client_kwargs,
    build_model_fallback_chain,
    create_genai_client,
)
from pdf_doc_manager.infrastructure.ai.model_router import (
    DynamicModelRouter,
    TaskType,
    filter_usable_gemini_models,
    is_deprecated_gemini_model,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    extract_api_keys_from_text,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    DocumentRepository,
    FolderRepository,
)
from pdf_doc_manager.infrastructure.extraction.document_classifier import (
    CustomClassificationRule,
    apply_engineering_classification,
    classify_engineering_document,
    extract_landscape_drawing_title_block,
)
from pdf_doc_manager.infrastructure.extraction.reference_linker import (
    REL_CAN_CU,
    REL_KEM_THEO,
    REL_PHUC_DAP,
    ReferenceLinker,
    extract_document_citations,
)
from pdf_doc_manager.ui.main_window import MainWindow
from pdf_doc_manager.ui.views.rename_view import RenameView
from pdf_doc_manager.ui.views.settings_view import SettingsView
from tests.fixtures.pdf_factory import create_text_pdf


def _ok_gemini_json(obj: dict[str, Any]) -> tuple[int, str]:
    return (
        200,
        json.dumps(
            {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}
                ]
            },
            ensure_ascii=False,
        ),
    )


# ---------------------------------------------------------------------------
# 0. Version 1.3.1 consistency
# ---------------------------------------------------------------------------
def test_v110_version_metadata() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parsed = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    assert APP_VERSION == parsed["project"]["version"]
    assert tuple(int(p) for p in APP_VERSION.split(".")) >= (1, 4, 19)


# ---------------------------------------------------------------------------
# 2. Task-Aware Dynamic Model Router & Live Discovery
# ---------------------------------------------------------------------------
def test_v110_dynamic_model_router_discovery_and_task_routing() -> None:
    assert all(not is_deprecated_gemini_model(m) for m in SUPPORTED_GEMINI_MODELS)
    assert all(not is_deprecated_gemini_model(m) for m in GEMINI_FALLBACK_MODELS)
    assert is_deprecated_gemini_model("gemini-2.0-flash") is True
    assert is_deprecated_gemini_model("gemini-1.5-pro") is True
    assert is_deprecated_gemini_model("gemini-2.5-flash-lite") is False
    assert is_deprecated_gemini_model("gemini-flash-lite-latest") is False

    # Live model list includes deprecated 2.0 models + active flash-lite / 2.5 / flash-latest models
    live_payload = {
        "models": [
            {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-1.5-pro", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-flash-lite-latest", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
        ]
    }

    called_post_urls: list[str] = []

    def fake_get(url: str, headers: dict[str, str], timeout: int) -> tuple[int, str]:
        assert url.endswith("/v1beta/models")
        return 200, json.dumps(live_payload)

    def fake_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        called_post_urls.append(url)
        # Simulate free-tier restriction (403) on gemini-flash-latest -> must auto-fallback to gemini-flash-lite-latest!
        if "gemini-flash-latest" in url:
            return 403, '{"error": {"message": "Free tier permission denied for model"}}'
        return _ok_gemini_json({"ok": True})

    cfg = AiConfig(
        enabled=True,
        api_keys=["AIzaSyLiveKey1234567890123456789012"],
        model_routing_mode=AUTO_MODEL_ROUTING_MODE,
    )
    client = GeminiVisionClient(cfg, http_post=fake_post, http_get=fake_get, sleep_fn=lambda _: None)

    discovered = client.router.discover_models(force_refresh=True)
    assert "gemini-2.0-flash" not in discovered
    assert "gemini-1.5-pro" not in discovered
    assert "gemini-flash-lite-latest" in discovered
    assert "gemini-2.5-flash-lite" in discovered
    assert "gemini-flash-latest" in discovered

    # Fast tasks -> gemini-flash-lite-latest first
    assert client.router.select_model(TaskType.FAST_SCAN) == "gemini-flash-lite-latest"
    assert client.router.select_model(TaskType.NON_STANDARD_CLASSIFICATION) == "gemini-flash-lite-latest"

    # High-reasoning tasks -> gemini-flash-latest first
    assert client.router.select_model(TaskType.EXECUTIVE_SUMMARY) == "gemini-flash-latest"
    assert client.router.select_model(TaskType.REFERENCE_CHAIN_ANALYSIS) == "gemini-flash-latest"

    # Calling reasoning task with free-tier restriction gracefully falls back to gemini-flash-lite-latest
    out = client.generate_structured_json(
        "Phân tích văn bản",
        {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}},
        task_type=TaskType.EXECUTIVE_SUMMARY,
    )
    assert out["ok"] is True
    assert client.last_used_model == "gemini-flash-lite-latest"
    assert any("gemini-flash-latest" in u for u in called_post_urls)
    assert any("gemini-flash-lite-latest" in u for u in called_post_urls)

    # Deprecated 2.0 never appears in any fallback chain
    assert all("2.0" not in m for m in build_model_fallback_chain("gemini-2.0-flash"))

    # Manual mode respects user's chosen model
    manual_router = DynamicModelRouter(
        routing_mode=MANUAL_MODEL_ROUTING_MODE,
        manual_model="gemini-2.5-flash-lite",
    )
    assert manual_router.select_model(TaskType.EXECUTIVE_SUMMARY) == "gemini-2.5-flash-lite"


def test_v110_api_key_prefix_routing_30s_timeout_and_live_models_list_ping() -> None:
    # 1. Verify 30s timeout and http_options={"timeout": 30000}
    assert API_TEST_TIMEOUT_MS == 30_000
    assert API_TEST_TIMEOUT_SECONDS == 30
    assert API_TEST_HTTP_OPTIONS == {"timeout": 30_000}

    # 2. Verify genai.Client kwargs route BOTH AIzaSy... and AQ.Ab8RN6... to standard Google AI Studio
    aistudio_kwargs = build_genai_client_kwargs("AIzaSyStandardKey123456789012345678")
    assert aistudio_kwargs == {
        "api_key": "AIzaSyStandardKey123456789012345678",
        "http_options": {"timeout": 30_000},
    }
    assert "vertexai" not in aistudio_kwargs

    aq_kwargs = build_genai_client_kwargs("AQ.Ab8RN6AiStudioKey1234567890")
    assert aq_kwargs == {
        "api_key": "AQ.Ab8RN6AiStudioKey1234567890",
        "http_options": {"timeout": 30_000},
    }
    assert "vertexai" not in aq_kwargs

    # Vertex AI mode is only enabled when explicitly requested
    explicit_vertex_kwargs = build_genai_client_kwargs("AQ.Ab8RN6AiStudioKey1234567890", vertexai=True)
    assert explicit_vertex_kwargs["vertexai"] is True

    captured_clients: list[dict[str, Any]] = []

    class _FakeGenaiModule:
        @staticmethod
        def Client(**kwargs: Any) -> dict[str, Any]:
            captured_clients.append(kwargs)
            return kwargs

    create_genai_client("AIzaSyStandardKey123456789012345678", genai_module=_FakeGenaiModule)
    create_genai_client("AQ.Ab8RN6AiStudioKey1234567890", genai_module=_FakeGenaiModule)
    assert captured_clients[0].get("vertexai") is None
    assert captured_clients[1].get("vertexai") is None
    assert captured_clients[0]["http_options"] == {"timeout": 30_000}

    # 3. test_connection() tests selected model first and falls back across active models on 403/404
    live_models_payload = {
        "models": [
            {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3-flash-preview", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
        ]
    }
    called_get_timeouts: list[int] = []
    called_post_urls: list[str] = []
    called_post_timeouts: list[int] = []

    def fake_get(url: str, headers: dict[str, str], timeout: int) -> tuple[int, str]:
        called_get_timeouts.append(timeout)
        return 200, json.dumps(live_models_payload)

    def fake_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        called_post_urls.append(url)
        called_post_timeouts.append(timeout)
        if "gemini-flash-lite-latest" in url:
            return 404, '{"error": {"message": "Model not found"}}'
        return _ok_gemini_json({"ok": True})

    cfg_studio = AiConfig(
        enabled=True,
        api_keys=["AIzaSyLiveStudioKey12345678901234567"],
        model="gemini-flash-lite-latest",
    )
    st_studio = GeminiVisionClient(
        cfg_studio, http_post=fake_post, http_get=fake_get, sleep_fn=lambda _: None
    ).test_connection()
    assert st_studio.ok is True
    assert st_studio.model == "gemini-2.5-flash-lite"
    assert called_get_timeouts == [30]
    assert called_post_timeouts == [30, 30]
    assert "generativelanguage.googleapis.com" in called_post_urls[0]
    assert "gemini-flash-lite-latest:generateContent" in called_post_urls[0]
    assert "gemini-2.5-flash-lite:generateContent" in called_post_urls[1]

    # 4. AQ.Ab8RN6... key routes to standard Google AI Studio endpoint & falls back cleanly on auth failure
    aq_urls: list[str] = []

    def fake_aq_ok(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        aq_urls.append(url)
        return _ok_gemini_json({"ok": True})

    cfg_aq = AiConfig(enabled=True, api_keys=["AQ.Ab8RN6AiStudioKey1234567890"])
    st_aq_ok = GeminiVisionClient(
        cfg_aq, http_post=fake_aq_ok, sleep_fn=lambda _: None
    ).test_connection()
    assert st_aq_ok.ok is True
    assert any("generativelanguage.googleapis.com/v1beta/models/" in u for u in aq_urls)

    def fake_aq_denied(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int
    ) -> tuple[int, str]:
        return 401, '{"error": {"message": "API key not valid"}}'

    st_aq_fail = GeminiVisionClient(
        cfg_aq, http_post=fake_aq_denied, sleep_fn=lambda _: None
    ).test_connection()
    assert st_aq_fail.ok is False
    assert "AQ...." in st_aq_fail.message
    assert "AIzaSy..." in st_aq_fail.message
    assert "aistudio.google.com/apikey" in st_aq_fail.message


# ---------------------------------------------------------------------------
# 3. Dedicated Rename & Ban QLDA Archive Filing + SettingsView cleanup
# ---------------------------------------------------------------------------
def test_v110_file_renamer_tokens_save_modes_and_ban_qlda_archive(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
) -> None:
    # 1. Customizable naming tokens including [Cơ quan]
    name_with_issuer = build_standardized_filename(
        "scan_01.pdf",
        issue_date="2026-06-10",
        doc_type="Biên bản nghiệm thu",
        doc_number="31/BBNT-DA5",
        issuer_name="BAN QUẢN LÝ DỰ ÁN ĐƯỜNG SẮT",
        summary="Nghiệm thu cọc khoan nhồi trụ T1",
        tokens=[
            RENAME_TOKEN_DATE,
            RENAME_TOKEN_DOC_TYPE,
            RENAME_TOKEN_DOC_NUMBER,
            RENAME_TOKEN_ISSUER,
            RENAME_TOKEN_SUMMARY,
        ],
    )
    # Option A default: YYMMDD + auto-dedupe BBNT already inside 31-BBNT-DA5
    assert name_with_issuer.startswith("260610_31-BBNT-DA5_BQLDADS_")

    # 2. Ban QLDA 6 standard archive subfolders mapping
    assert resolve_ban_qlda_archive_subfolder(document_group="Pháp lý") == "01_Phap_ly"
    assert resolve_ban_qlda_archive_subfolder(doc_type="Bản vẽ") == "02_Thiet_ke_Du_toan"
    assert resolve_ban_qlda_archive_subfolder(doc_type="Phụ lục hợp đồng") == "03_Dau_thau_Hop_dong"
    assert resolve_ban_qlda_archive_subfolder(doc_type="Biên bản nghiệm thu") == "04_Thi_cong_QLCL"
    assert resolve_ban_qlda_archive_subfolder(document_group="Tài chính/Thanh toán") == "05_Thanh_quyet_toan"
    assert resolve_ban_qlda_archive_subfolder(document_group="GPMB") == "06_GPMB"

    # 3. Execute all 3 save modes cleanly
    src_dir = tmp_path / "src_pdfs"
    src_dir.mkdir()
    pdf_a = create_text_pdf(src_dir / "goc_a.pdf", [["Test A"]])
    pdf_b = create_text_pdf(src_dir / "goc_b.pdf", [["Test B"]])
    pdf_c = create_text_pdf(src_dir / "goc_c.pdf", [["Test C"]])

    # Mode 1: IN_PLACE
    out1 = execute_file_operation(
        FileOperationPlanItem(1, pdf_a, "2026-05-01_QD_01_A.pdf"),
        save_mode=SAVE_MODE_IN_PLACE,
    )
    assert out1.action == "RENAMED" and out1.db_path_changed is True
    assert not pdf_a.exists() and (src_dir / "2026-05-01_QD_01_A.pdf").is_file()

    # Mode 2: COPY_TO_FOLDER (original untouched)
    copy_dir = tmp_path / "copied_out"
    out2 = execute_file_operation(
        FileOperationPlanItem(2, pdf_b, "2026-05-02_CV_02_B.pdf"),
        save_mode=SAVE_MODE_COPY_TO_FOLDER,
        target_root=copy_dir,
    )
    assert out2.action == "COPIED" and out2.db_path_changed is False
    assert pdf_b.is_file() and (copy_dir / "2026-05-02_CV_02_B.pdf").is_file()

    # Mode 3: ARCHIVE_BAN_QLDA (Copy & Move into 01..06 subfolders)
    archive_root = tmp_path / "BanQLDA_Archive"
    out3 = execute_file_operation(
        FileOperationPlanItem(3, pdf_c, "2026-05-03_BBNT_03_C.pdf", archive_subfolder="04_Thi_cong_QLCL"),
        save_mode=SAVE_MODE_ARCHIVE_BAN_QLDA,
        target_root=archive_root,
        archive_action="MOVE",
    )
    assert out3.action == "MOVED" and out3.db_path_changed is True
    assert not pdf_c.exists()
    assert (archive_root / "04_Thi_cong_QLCL" / "2026-05-03_BBNT_03_C.pdf").is_file()

    # 4. SettingsView no longer holds rename controls; exposes routing mode & quick multi-provider clipboard import
    cfg = AppConfig.create(base_dir=tmp_path / "ui_set_cfg", portable=False)
    settings_svc = SettingsService(initialized_db, cfg)
    sview = SettingsView(settings_svc)
    qtbot.addWidget(sview)
    assert not hasattr(sview, "cmb_rename_mode")
    assert not hasattr(sview, "chk_auto_rename")
    assert sview.cmb_ai_routing_mode.currentText() == AUTO_MODEL_ROUTING_LABEL
    assert hasattr(sview, "btn_paste_bulk_keys")
    assert hasattr(sview, "btn_open_aistudio")
    assert hasattr(sview, "btn_open_groq_keys")
    assert hasattr(sview, "btn_open_openrouter_keys")
    sview.shutdown_async()


# ---------------------------------------------------------------------------
# 4. Selective Executive Summary & Urgency/Deadline Extraction + Excel Export
# ---------------------------------------------------------------------------
def test_v110_executive_summary_sqlite_documents_view_and_excel_export(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
) -> None:
    folder = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(tmp_path / "SumDocs"), display_name="SumDocs")
    )
    assert folder.id is not None
    pdf_p = create_text_pdf(tmp_path / "SumDocs" / "cv_khan.pdf", [["HỎA TỐC"]])
    repo = DocumentRepository(initialized_db)
    doc_id = repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(pdf_p),
            folder_path=str(pdf_p.parent),
            relative_path=pdf_p.name,
            file_name=pdf_p.name,
            file_size=pdf_p.stat().st_size,
            mtime_ns=pdf_p.stat().st_mtime_ns,
            sha256="a" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            file_sync_state=FileSyncState.READY,
            doc_number="88/UBND-XD",
            doc_number_normalized="88/UBND-XD",
            issue_date="2026-05-01",
            doc_type="Công văn",
            issuer_name="ỦY BAN NHÂN DÂN TỈNH BẮC NINH",
            recipients_to="Ban Quản lý dự án Đường sắt",
            summary="V/v khẩn trương bàn giao mặt bằng gói thầu số 02",
        ),
        pages=[
            PageContent(
                page_number=1,
                raw_text=(
                    "HỎA TỐC\nỦY BAN NHÂN DÂN TỈNH BẮC NINH\nSố: 88/UBND-XD\n"
                    "Kính gửi: Ban Quản lý dự án Đường sắt\n"
                    "Đề nghị Ban QLDA phối hợp hoàn thiện hồ sơ GPMB và báo cáo trước ngày 20/05/2026."
                ),
                text_source=TextSource.PDF_TEXT,
            )
        ],
    )

    # AI-backed structured JSON extraction routed through EXECUTIVE_SUMMARY task
    called_models: list[str] = []

    def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int):
        called_models.append(url)
        return _ok_gemini_json(
            {
                "executive_summary": "UBND tỉnh Bắc Ninh yêu cầu Ban QLDA khẩn trương bàn giao mặt bằng gói thầu số 02.",
                "key_requests_or_decisions": [
                    "Hoàn thiện hồ sơ GPMB gói thầu số 02",
                    "Báo cáo tiến độ về UBND tỉnh",
                ],
                "deadlines_or_assignees": ["Trước 2026-05-20 — Ban Quản lý dự án Đường sắt"],
                "urgency_level": "Hỏa tốc",
                "direction": "Văn bản Đến",
                "response_deadline": "2026-05-20",
            }
        )

    ai_cfg = AiConfig(enabled=True, api_keys=["AIzaSyKeySummary12345678901234567890"])
    ai_client = GeminiVisionClient(ai_cfg, http_post=fake_post, sleep_fn=lambda _: None)
    sum_svc = ExecutiveSummaryService(initialized_db, ai_cfg, ai_client=ai_client)
    res = sum_svc.summarize_document(doc_id, today=date(2026, 6, 1))

    assert any("gemini-flash-latest" in u for u in called_models)
    assert res.urgency_level == "Hỏa tốc"
    assert res.direction == "Văn bản Đến"
    assert res.response_deadline == "2026-05-20"
    assert len(res.key_requests_or_decisions) == 2

    # Persisted in SQLite and automatically marked Quá hạn since today=2026-06-01 > 2026-05-20
    saved = repo.get_by_id(doc_id)
    assert saved is not None
    assert "bàn giao mặt bằng" in (saved.executive_summary or "")
    assert saved.urgency_level == "Hỏa tốc"
    assert saved.direction == "Văn bản Đến"
    assert saved.reply_status == REPLY_STATUS_OVERDUE
    assert format_list_field(saved.key_requests_or_decisions) == res.key_requests_or_decisions

    # Export to Excel and confirm new executive columns exist with content
    xlsx_out = tmp_path / "executive_export.xlsx"
    ExcelExportService(initialized_db).export(
        ExcelExportRequest(output_path=xlsx_out, export_all=True)
    )
    wb = openpyxl.load_workbook(xlsx_out)
    ws = wb["Danh mục tài liệu"]
    headers = [ws.cell(1, c).value for c in range(1, ws.max_column + 1)]
    assert "Độ khẩn" in headers
    assert "Chiều văn bản" in headers
    assert "Trạng thái phản hồi" in headers
    assert "Tổng hợp ý chính (AI)" in headers
    assert "Yêu cầu / Quyết định chính" in headers
    assert "Thời hạn / Đơn vị thực hiện" in headers
    row2 = {headers[c - 1]: ws.cell(2, c).value for c in range(1, ws.max_column + 1)}
    assert row2["Độ khẩn"] == "Hỏa tốc"
    assert row2["Chiều văn bản"] == "Văn bản Đến"
    assert row2["Trạng thái phản hồi"] == REPLY_STATUS_OVERDUE
    assert "bàn giao mặt bằng" in str(row2["Tổng hợp ý chính (AI)"])
    wb.close()

    # DocumentsView [✓] selection column & Tổng hợp ý chính (AI) button
    cfg = AppConfig.create(base_dir=tmp_path / "ui_doc_cfg", portable=False)
    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    win.navigate_to(MainWindow.IDX_DOCUMENTS)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    assert win.documents_view.model.HEADERS[0] == "✓"
    assert "Tổng hợp ý chính (AI)" in win.documents_view.btn_summarize_ai.text()
    win.documents_view.model.set_all_checked(True)
    assert win.documents_view.selected_documents() == [doc_id]
    assert "(1)" in win.documents_view.btn_summarize_ai.text()
    win.close()


# ---------------------------------------------------------------------------
# 5. Reference Chain Linker & 3-Pane 'Review & Liên kết VB' Tab
# ---------------------------------------------------------------------------
def test_v110_reference_linker_auto_replied_and_review_split_view_jump(
    tmp_path: Path,
    qtbot,
    initialized_db: DatabaseManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    # 1. Pure citation extraction test
    sample_body = (
        "Căn cứ Quyết định số 452/QĐ-UBND ngày 22/04/2026 của UBND tỉnh;\n"
        "Phúc đáp Công văn số 128/SXD-QLXD ngày 18/05/2026 của Sở Xây dựng;\n"
        "Ban hành kèm theo Công văn số 99/BXD-KT ngày 01/03/2026.\n"
    )
    cits = extract_document_citations(sample_body, own_doc_number="215/BQLDA-KT")
    by_rel = {c.relation_type: c.cited_doc_number for c in cits}
    assert by_rel[REL_CAN_CU] == "452/QĐ-UBND"
    assert by_rel[REL_PHUC_DAP] == "128/SXD-QLXD"
    assert by_rel[REL_KEM_THEO] == "99/BXD-KT"

    # 2. Seed Parent (incoming) + Reply (outgoing) in SQLite
    docs_dir = tmp_path / "ChainDocs"
    docs_dir.mkdir()
    p_parent = create_text_pdf(docs_dir / "parent_128.pdf", [["So: 128/SXD-QLXD"]])
    p_reply = create_text_pdf(docs_dir / "reply_215.pdf", [["So: 215/BQLDA-KT"]])

    folder = FolderRepository(initialized_db).ensure_folder(
        WatchedFolder(path=str(docs_dir), display_name="ChainDocs")
    )
    assert folder.id is not None
    repo = DocumentRepository(initialized_db)

    parent_id = repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(p_parent),
            folder_path=str(docs_dir),
            relative_path=p_parent.name,
            file_name=p_parent.name,
            file_size=p_parent.stat().st_size,
            mtime_ns=p_parent.stat().st_mtime_ns,
            sha256="1" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            doc_number="128/SXD-QLXD",
            doc_number_normalized="128/SXD-QLXD",
            issue_date="2026-05-18",
            doc_type="Công văn",
            issuer_name="SỞ XÂY DỰNG",
            summary="V/v đề nghị bổ sung hồ sơ thẩm định thiết kế",
            direction="Văn bản Đến",
            reply_status=REPLY_STATUS_PENDING,
            review_status=ReviewStatus.NEEDS_REVIEW,
        ),
        pages=[PageContent(page_number=1, raw_text="Số: 128/SXD-QLXD\nĐề nghị Ban QLDA giải trình hồ sơ.", text_source=TextSource.PDF_TEXT)],
    )
    reply_id = repo.upsert_document(
        DocumentRecord(
            folder_id=folder.id,
            file_path=str(p_reply),
            folder_path=str(docs_dir),
            relative_path=p_reply.name,
            file_name=p_reply.name,
            file_size=p_reply.stat().st_size,
            mtime_ns=p_reply.stat().st_mtime_ns,
            sha256="2" * 64,
            page_count=1,
            pdf_type=PdfType.TEXT,
            doc_number="215/BQLDA-KT",
            doc_number_normalized="215/BQLDA-KT",
            issue_date="2026-05-22",
            doc_type="Công văn",
            issuer_name="BAN QUẢN LÝ DỰ ÁN",
            summary="V/v trả lời Công văn số 128/SXD-QLXD về hồ sơ thiết kế",
            direction="Văn bản Đi",
            reply_status=REPLY_STATUS_PENDING,
            review_status=ReviewStatus.NEEDS_REVIEW,
        ),
        pages=[
            PageContent(
                page_number=1,
                raw_text=(
                    "Số: 215/BQLDA-KT\n"
                    "Phúc đáp Công văn số 128/SXD-QLXD của Sở Xây dựng;\n"
                    "Căn cứ Quyết định số 999/QĐ-UBND (chưa lưu trên máy)."
                ),
                text_source=TextSource.PDF_TEXT,
            )
        ],
    )

    linker = ReferenceLinker(initialized_db)
    stats = linker.relink_all_documents()
    assert stats["links_resolved"] >= 1
    assert stats["marked_replied"] >= 1

    # Incoming parent document MUST be auto-marked 'Đã trả lời'
    updated_parent = repo.get_by_id(parent_id)
    assert updated_parent is not None
    assert updated_parent.reply_status == REPLY_STATUS_REPLIED

    # Verify chain from both directions
    parent_chain = linker.get_reference_chain(parent_id)
    assert len(parent_chain.child_replies) == 1
    assert parent_chain.child_replies[0].linked_doc_id == reply_id

    reply_chain = linker.get_reference_chain(reply_id)
    assert len(reply_chain.parent_references) == 1
    assert reply_chain.parent_references[0].linked_doc_id == parent_id
    assert len(reply_chain.unresolved_citations) == 1
    assert reply_chain.unresolved_citations[0].cited_doc_number == "999/QĐ-UBND"

    # 3. Verify 3-pane ReviewView + click-to-jump between reply and parent + RenameView tab
    cfg = AppConfig.create(base_dir=tmp_path / "ui_rev_cfg", portable=False)
    win = MainWindow(initialized_db, cfg)
    qtbot.addWidget(win)
    win.show()
    win.navigate_to(MainWindow.IDX_REVIEW)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)

    # Open reply doc and click its parent reference item to jump cleanly to parent_id
    win.review_view.open_document_by_id(reply_id)
    assert win.review_view._current_doc is not None
    assert win.review_view._current_doc.id == reply_id
    assert win.review_view.list_parent_refs.count() == 1
    assert win.review_view.list_unresolved_refs.count() == 1

    parent_item = win.review_view.list_parent_refs.item(0)
    win.review_view._on_reference_item_clicked(parent_item)
    assert win.review_view._current_doc is not None
    assert win.review_view._current_doc.id == parent_id
    assert win.review_view.list_child_replies.count() == 1

    # Also verify dedicated Rename & Archive tab loads cleanly
    win.navigate_to(MainWindow.IDX_RENAME)
    qtbot.waitUntil(lambda: not win.is_ui_loading(), timeout=5000)
    assert isinstance(win.rename_view, RenameView)
    assert win.rename_view.tbl_files.rowCount() == 2
    win.close()


# ---------------------------------------------------------------------------
# 6. Enhanced Non-Standard Engineering Document Classification
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("file_name", "text", "expected_type", "expected_code"),
    [
        ("HD_05_XayLap.pdf", "HỢP ĐỒNG XÂY LẮP\nSố: 05/2026/HĐXL-BQLDA", "Hợp đồng", "HĐ"),
        ("PLHD_01.pdf", "PHỤ LỤC HỢP ĐỒNG SỐ 01\nSố: 01/PLHĐ-2026", "Phụ lục hợp đồng", "PLHĐ"),
        ("CDKT_Phan_Cau.pdf", "CHỈ DẪN KỸ THUẬT\nHạng mục kết cấu phần dưới", "Chỉ dẫn kỹ thuật", "CDKT"),
        ("Du_toan_goi_02.pdf", "BẢNG TỔNG HỢP DỰ TOÁN XÂY DỰNG CÔNG TRÌNH", "Dự toán / Bảng giá", "DT"),
        ("E-HSMT_Goi04.pdf", "HỒ SƠ MỜI THẦU (E-HSMT)\nGói thầu xây lắp số 04", "Hồ sơ mời thầu", "HSMT"),
        ("HSDT_NhaThauA.pdf", "HỒ SƠ DỰ THẦU\nHồ sơ đề xuất kỹ thuật", "Hồ sơ dự thầu", "HSDT"),
        ("BCKS_DiaChat.pdf", "BÁO CÁO KHẢO SÁT ĐỊA CHẤT CÔNG TRÌNH", "Báo cáo khảo sát", "BCKS"),
        ("BCTT_ThietKe.pdf", "BÁO CÁO KẾT QUẢ THẨM TRA THIẾT KẾ BẢN VẼ THI CÔNG", "Báo cáo thẩm tra", "BCTT"),
        ("BBNT_CocKhoanNhoi.pdf", "BIÊN BẢN NGHIỆM THU CÔNG VIỆC XÂY DỰNG\nHạng mục cọc khoan nhồi", "Biên bản nghiệm thu", "BBNT"),
        ("CO_CQ_ThepHoaPhat.pdf", "CHỨNG CHỈ CHẤT LƯỢNG (CO-CQ)\nCertificate No.: HP-2026-881", "Chứng chỉ / CO-CQ", "CC"),
    ],
)
def test_v110_engineering_document_classification_all_categories(
    file_name: str,
    text: str,
    expected_type: str,
    expected_code: str,
) -> None:
    page = PageContent(page_number=1, raw_text=text, text_source=TextSource.PDF_TEXT)
    hit = classify_engineering_document([page], file_path=Path(file_name))
    assert hit is not None
    assert hit.doc_type == expected_type
    assert hit.doc_type_code == expected_code


def test_v110_landscape_drawing_bottom_right_title_block_and_custom_rules() -> None:
    # Landscape A1 sheet (width > height) with drawing code & title in bottom-right title block
    pw, ph = 2384.0, 1684.0
    blocks = [
        # Top-left notes (should be ignored in favor of bottom-right title block)
        PageTextBlock(text="GHI CHÚ CHUNG: BÊ TÔNG C30", bbox=BoundingBox(100, 100, 700, 140, pw, ph)),
        # Bottom-right title block (x >= 45% * pw, y >= 55% * ph)
        PageTextBlock(text="KHUNG TÊN BẢN VẼ THIẾT KẾ", bbox=BoundingBox(1450, 1200, 2280, 1240, pw, ph)),
        PageTextBlock(
            text="TÊN BẢN VẼ: Mặt bằng bố trí cọc khoan nhồi trụ T1-T4",
            bbox=BoundingBox(1450, 1320, 2280, 1370, pw, ph),
        ),
        PageTextBlock(
            text="KÝ HIỆU BẢN VẼ: KC-02/15",
            bbox=BoundingBox(1450, 1450, 2100, 1500, pw, ph),
        ),
        PageTextBlock(text="TỶ LỆ: 1:100", bbox=BoundingBox(1450, 1540, 1900, 1580, pw, ph)),
    ]
    page = PageContent(
        page_number=1,
        raw_text="\n".join(b.text for b in blocks),
        text_source=TextSource.PDF_TEXT,
        blocks=blocks,
        page_width=pw,
        page_height=ph,
    )

    dwg_code, dwg_title = extract_landscape_drawing_title_block(page)
    assert dwg_code == "KC-02/15"
    assert dwg_title == "Mặt bằng bố trí cọc khoan nhồi trụ T1-T4"

    res = ExtractionResult()
    enriched, matched = apply_engineering_classification(
        res, pages=[page], file_path=Path("BVTC_Tru_T1.pdf")
    )
    assert matched is True
    assert enriched.doc_type == "Bản vẽ"
    assert enriched.doc_number == "KC-02/15"
    assert enriched.summary == "Mặt bằng bố trí cọc khoan nhồi trụ T1-T4"
    assert enriched.document_group == "Thiết kế"

    # Custom user-defined rule takes priority
    custom_rule = CustomClassificationRule(
        name="Hồ sơ năng lực nhà thầu",
        code="HSNL",
        keywords=["hồ sơ năng lực thi công", "kinh nghiệm nhà thầu"],
        dossier_group="Đấu thầu",
        priority=50,
    )
    custom_page = PageContent(
        page_number=1,
        raw_text="CÔNG TY XÂY DỰNG ABC\nHỒ SƠ NĂNG LỰC THI CÔNG CÔNG TRÌNH GIAO THÔNG",
        text_source=TextSource.PDF_TEXT,
    )
    hit_custom = classify_engineering_document(
        [custom_page],
        file_path=Path("nang_luc.pdf"),
        custom_rules=[custom_rule],
    )
    assert hit_custom is not None
    assert hit_custom.is_custom_rule is True
    assert hit_custom.doc_type == "Hồ sơ năng lực nhà thầu"
    assert hit_custom.doc_type_code == "HSNL"
    assert hit_custom.document_group == "Đấu thầu"
