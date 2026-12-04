"""Selective Executive Summary & Urgency/Deadline Extraction Service (v1.1.0).

Uses Task-Aware Gemini high-reasoning models (`gemini-4-hydrogen` / `gemini-4-neon` /
`gemini-3.8-flash` fallback) when AI keys are configured, and provides a deterministic
Vietnamese administrative heuristic extractor as an offline fallback.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Callable

from pdf_doc_manager.config import AiConfig
from pdf_doc_manager.constants import (
    DOC_DIRECTIONS,
    REPLY_STATUS_OVERDUE,
    REPLY_STATUS_PENDING,
    URGENCY_LEVELS,
)
from pdf_doc_manager.domain.models import DocumentRecord
from pdf_doc_manager.infrastructure.ai.gemini_vision_client import (
    GeminiApiError,
    GeminiVisionClient,
)
from pdf_doc_manager.infrastructure.ai.multi_provider_client import (
    MultiProviderAiClient,
)
from pdf_doc_manager.infrastructure.ai.model_router import TaskType
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import DocumentRepository
from pdf_doc_manager.infrastructure.extraction.normalizer import (
    normalize_inline_whitespace,
    to_matching_upper,
)
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("app.summary_service")

EXECUTIVE_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "executive_summary": {"type": "STRING"},
        "key_requests_or_decisions": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
        },
        "deadlines_or_assignees": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
        },
        "urgency_level": {
            "type": "STRING",
            "enum": list(URGENCY_LEVELS),
        },
        "direction": {
            "type": "STRING",
            "enum": list(DOC_DIRECTIONS),
        },
        "response_deadline": {"type": "STRING", "nullable": True},
    },
    "required": [
        "executive_summary",
        "key_requests_or_decisions",
        "deadlines_or_assignees",
        "urgency_level",
        "direction",
    ],
}

_SUMMARY_PROMPT_TEMPLATE = (
    "Bạn là chuyên viên tổng hợp cao cấp của Ban Quản lý dự án (Ban QLDA) đầu tư xây dựng tại Việt Nam.\n"
    "Hãy đọc kỹ metadata và nội dung văn bản dưới đây để tổng hợp ngắn gọn, chính xác cho Lãnh đạo Ban QLDA.\n"
    "Trả về đúng JSON theo schema:\n"
    "- executive_summary: Tóm tắt cốt lõi 2–3 câu rõ ràng (ai ban hành, nội dung trọng tâm, tác động đến dự án).\n"
    "- key_requests_or_decisions: Danh sách 1–5 yêu cầu/chỉ đạo/quyết định chính (mỗi mục ngắn gọn, cụ thể).\n"
    "- deadlines_or_assignees: Danh sách thời hạn hoàn thành (nếu có) và phòng/đơn vị/nhà thầu chịu trách nhiệm.\n"
    "- urgency_level: Chọn đúng 1 giá trị: 'Hỏa tốc', 'Thượng khẩn', 'Khẩn', hoặc 'Thường'.\n"
    "- direction: Xác định chiều văn bản đối với Ban QLDA: 'Văn bản Đến', 'Văn bản Đi', hoặc 'Nội bộ'.\n"
    "- response_deadline: Ngày hạn chót trả lời/thực hiện định dạng ISO YYYY-MM-DD nếu có, nếu không trả null.\n\n"
    "--- METADATA ---\n"
    "Số văn bản: {doc_number}\n"
    "Ngày ban hành: {issue_date}\n"
    "Loại văn bản: {doc_type}\n"
    "Cơ quan ban hành: {issuer_name}\n"
    "Kính gửi: {recipients_to}\n"
    "Trích yếu: {summary}\n"
    "Tên file: {file_name}\n\n"
    "--- NỘI DUNG VĂN BẢN ---\n"
    "{body_text}\n"
)

_DEADLINE_DATE_RE = re.compile(
    r"(?:trước\s+ngày|chậm\s+nhất(?:\s+là)?\s+ngày|hạn\s+(?:chót|cuối)(?:\s+ngày)?|"
    r"hoàn\s+thành\s+trước\s+ngày|gửi\s+về\s+.*?\s+trước\s+ngày|deadline\s*[:\-]?)\s*"
    r"(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{4})",
    re.IGNORECASE,
)

_DEADLINE_VN_WORDS_RE = re.compile(
    r"(?:trước|chậm\s+nhất|hạn)\s+ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})",
    re.IGNORECASE,
)

_ACTION_LINE_RE = re.compile(
    r"(?:đề\s+nghị|yêu\s+cầu|giao\s+|phê\s+duyệt|chấp\s+thuận|thống\s+nhất|kết\s+luận|quyết\s+định|khẩn\s+trương)",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ExecutiveSummaryResult:
    """Structured executive summary payload persisted to SQLite & exported to Excel."""

    document_id: int
    executive_summary: str
    key_requests_or_decisions: list[str] = field(default_factory=list)
    deadlines_or_assignees: list[str] = field(default_factory=list)
    urgency_level: str = "Thường"
    direction: str = "Văn bản Đến"
    response_deadline: str | None = None
    model_used: str = "offline-heuristic"
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "executive_summary": self.executive_summary,
            "key_requests_or_decisions": list(self.key_requests_or_decisions),
            "deadlines_or_assignees": list(self.deadlines_or_assignees),
            "urgency_level": self.urgency_level,
            "direction": self.direction,
            "response_deadline": self.response_deadline,
        }


def format_list_field(raw_value: str | list[str] | None) -> list[str]:
    """Parse stored JSON array or bullet-separated string into clean list of items."""
    if raw_value is None:
        return []
    if isinstance(raw_value, list):
        return [normalize_inline_whitespace(str(x)) for x in raw_value if str(x).strip()]
    txt = str(raw_value).strip()
    if not txt:
        return []
    if txt.startswith("["):
        try:
            parsed = json.loads(txt)
            if isinstance(parsed, list):
                return [normalize_inline_whitespace(str(x)) for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    lines = [ln.strip(" •-;\t") for ln in txt.splitlines() if ln.strip(" •-;\t")]
    return lines


def format_list_for_display(raw_value: str | list[str] | None) -> str:
    """Render stored JSON/list field as clean multi-line bullet points for UI & Excel."""
    items = format_list_field(raw_value)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "\n".join(f"• {it}" for it in items)


def _normalize_urgency(raw: str | None) -> str:
    up = to_matching_upper(raw or "")
    if "HOA TOC" in up:
        return "Hỏa tốc"
    if "THUONG KHAN" in up:
        return "Thượng khẩn"
    if "KHAN" in up or "URGENT" in up:
        return "Khẩn"
    return "Thường"


def _normalize_direction(raw: str | None) -> str:
    up = to_matching_upper(raw or "")
    if "DI" in up and "DEN" not in up and "NOI BO" not in up:
        return "Văn bản Đi"
    if "NOI BO" in up or "INTERNAL" in up:
        return "Nội bộ"
    if "OUTGOING" in up:
        return "Văn bản Đi"
    return "Văn bản Đến"


def _normalize_iso_deadline(raw: str | None) -> str | None:
    txt = (raw or "").strip()
    if not txt:
        return None
    if len(txt) >= 10:
        try:
            return date.fromisoformat(txt[:10]).isoformat()
        except ValueError:
            pass
    m = re.search(r"(\d{1,2})[/\-\.](\d{1,2})[/\-\.](\d{4})", txt)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            return None
    return None


def infer_urgency_offline(text: str) -> str:
    """Detect Vietnamese administrative urgency stamp (`Hỏa tốc`, `Thượng khẩn`, `Khẩn`, `Thường`)."""
    up = to_matching_upper(text[:4000])
    if "HOA TOC" in up:
        return "Hỏa tốc"
    if "THUONG KHAN" in up:
        return "Thượng khẩn"
    if re.search(r"\bKHAN\b", up) or "URGENT" in up:
        return "Khẩn"
    return "Thường"


def infer_direction_offline(
    doc: DocumentRecord,
    *,
    board_keywords: tuple[str, ...] = ("BAN QUAN LY DU AN", "BQLDA"),
) -> str:
    """Infer whether a document is incoming (`Văn bản Đến`) or outgoing (`Văn bản Đi`) for Ban QLDA."""
    issuer_up = to_matching_upper(doc.issuer_name or "")
    rcpt_up = to_matching_upper(doc.recipients_to or "")
    num_up = to_matching_upper(doc.doc_number or "")
    issuer_is_board = any(k in issuer_up for k in board_keywords) or "BQLDA" in num_up
    rcpt_is_board = any(k in rcpt_up for k in board_keywords)
    if issuer_is_board and rcpt_is_board:
        return "Nội bộ"
    if issuer_is_board:
        return "Văn bản Đi"
    return "Văn bản Đến"


def extract_deadline_iso_offline(text: str) -> tuple[str | None, list[str]]:
    """Extract explicit response deadline ISO date and human-readable deadline phrases."""
    found_iso: str | None = None
    phrases: list[str] = []
    for rx in (_DEADLINE_DATE_RE, _DEADLINE_VN_WORDS_RE):
        for m in rx.finditer(text or ""):
            try:
                d_iso = date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
            except ValueError:
                continue
            if found_iso is None:
                found_iso = d_iso
            snippet = normalize_inline_whitespace(m.group(0))
            if snippet and snippet not in phrases:
                phrases.append(snippet)
    return found_iso, phrases[:4]


def build_offline_executive_summary(
    doc: DocumentRecord,
    body_text: str,
) -> ExecutiveSummaryResult:
    """Deterministic offline executive summary fallback when no Gemini API key or network is available."""
    combined = "\n".join(filter(None, [doc.summary or "", body_text or ""]))
    urgency = infer_urgency_offline(combined)
    direction = infer_direction_offline(doc)
    deadline_iso, deadline_phrases = extract_deadline_iso_offline(combined)

    # Extract key action/request sentences
    key_requests: list[str] = []
    for raw_ln in (body_text or "").splitlines():
        ln = normalize_inline_whitespace(raw_ln)
        if len(ln) < 18 or len(ln) > 260:
            continue
        if _ACTION_LINE_RE.search(ln) and ln not in key_requests:
            key_requests.append(ln)
        if len(key_requests) >= 3:
            break
    if not key_requests and doc.summary:
        key_requests.append(doc.summary)

    deadlines_assignees = list(deadline_phrases)
    if doc.recipients_to:
        deadlines_assignees.append(f"Đơn vị nhận / phối hợp: {normalize_inline_whitespace(doc.recipients_to)[:140]}")

    parts: list[str] = []
    if doc.doc_type or doc.doc_number:
        parts.append(f"{doc.doc_type or 'Văn bản'} số {doc.doc_number or '(chưa rõ số)'}")
    if doc.issuer_name:
        parts.append(f"do {doc.issuer_name} ban hành")
    if doc.issue_date:
        parts.append(f"ngày {doc.issue_date}")
    head_sentence = " ".join(parts).strip()
    if doc.summary:
        exec_sum = f"{head_sentence}: {doc.summary}." if head_sentence else doc.summary
    else:
        exec_sum = head_sentence or f"Tài liệu {doc.file_name} ({doc.page_count} trang)."
    if deadline_iso:
        exec_sum += f" Thời hạn xử lý/phản hồi: {deadline_iso}."

    return ExecutiveSummaryResult(
        document_id=int(doc.id or 0),
        executive_summary=exec_sum,
        key_requests_or_decisions=key_requests,
        deadlines_or_assignees=deadlines_assignees,
        urgency_level=urgency,
        direction=direction,
        response_deadline=deadline_iso,
        model_used="offline-heuristic",
    )


class ExecutiveSummaryService:
    """Extracts and persists AI executive summaries, urgency, direction, and deadlines."""

    def __init__(
        self,
        db: DatabaseManager,
        ai_config: AiConfig | None = None,
        *,
        ai_client: GeminiVisionClient | None = None,
    ) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.ai_config = ai_config
        self._ai_client = ai_client

    def _get_ai_client(self) -> Any:
        if self._ai_client is not None:
            return self._ai_client if self._ai_client.is_configured() else None
        if self.ai_config is not None and self.ai_config.has_any_active_provider():
            self._ai_client = MultiProviderAiClient(self.ai_config)
            return self._ai_client
        return None

    def summarize_document(
        self,
        document_id: int,
        *,
        cancellation_token: Any | None = None,
        today: date | None = None,
    ) -> ExecutiveSummaryResult:
        """Generate structured executive summary for one document and persist into SQLite."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None:
            raise KeyError(f"Không tìm thấy văn bản #{document_id}.")

        pages = self.doc_repo.get_pages(document_id)
        body_text = "\n\n".join(
            f"[Trang {p.page_number}]\n{p.raw_text}"
            for p in pages[:6]
            if (p.raw_text or "").strip()
        )[:12_000]

        client = self._get_ai_client()
        result: ExecutiveSummaryResult | None = None

        if client is not None:
            prompt = _SUMMARY_PROMPT_TEMPLATE.format(
                doc_number=doc.doc_number or "(Chưa có số)",
                issue_date=doc.issue_date or "(Chưa rõ ngày)",
                doc_type=doc.doc_type or "(Chưa rõ loại)",
                issuer_name=doc.issuer_name or "(Chưa rõ cơ quan)",
                recipients_to=doc.recipients_to or "(Chưa rõ)",
                summary=doc.summary or "(Chưa có trích yếu)",
                file_name=doc.file_name,
                body_text=body_text or "(Chưa có nội dung text; phân tích theo metadata)",
            )
            try:
                raw_json = client.generate_structured_json(
                    prompt,
                    EXECUTIVE_SUMMARY_SCHEMA,
                    task_type=TaskType.EXECUTIVE_SUMMARY,
                    cancellation_token=cancellation_token,
                )
                exec_summary = normalize_inline_whitespace(
                    str(raw_json.get("executive_summary") or "")
                )
                reqs = format_list_field(raw_json.get("key_requests_or_decisions"))
                dls = format_list_field(raw_json.get("deadlines_or_assignees"))
                urgency = _normalize_urgency(raw_json.get("urgency_level"))
                direction = _normalize_direction(raw_json.get("direction"))
                deadline_iso = _normalize_iso_deadline(raw_json.get("response_deadline"))
                if not deadline_iso:
                    deadline_iso, _ = extract_deadline_iso_offline(
                        "\n".join(dls) + "\n" + body_text
                    )
                result = ExecutiveSummaryResult(
                    document_id=document_id,
                    executive_summary=exec_summary or (doc.summary or doc.file_name),
                    key_requests_or_decisions=reqs,
                    deadlines_or_assignees=dls,
                    urgency_level=urgency,
                    direction=direction,
                    response_deadline=deadline_iso,
                    model_used=client.last_used_model or "gemini-reasoning",
                )
            except GeminiApiError as exc:
                logger.warning(
                    "Tổng hợp ý chính AI lỗi trên #%d (%s) — chuyển sang phân tích Offline.",
                    document_id,
                    exc,
                )

        if result is None:
            result = build_offline_executive_summary(doc, body_text)

        # Compute reply status transition if overdue
        ref_today = today or date.today()
        next_reply_status: str | None = None
        if (
            result.direction == "Văn bản Đến"
            and result.response_deadline
            and doc.reply_status in (None, "", REPLY_STATUS_PENDING)
        ):
            try:
                if date.fromisoformat(result.response_deadline) < ref_today:
                    next_reply_status = REPLY_STATUS_OVERDUE
            except ValueError:
                pass

        self.doc_repo.update_executive_summary(
            document_id,
            executive_summary=result.executive_summary,
            key_requests_or_decisions=json.dumps(
                result.key_requests_or_decisions, ensure_ascii=False
            ),
            deadlines_or_assignees=json.dumps(
                result.deadlines_or_assignees, ensure_ascii=False
            ),
            urgency_level=result.urgency_level,
            direction=result.direction,
            response_deadline=result.response_deadline,
            reply_status=next_reply_status,
        )
        return result

    def summarize_batch(
        self,
        document_ids: list[int],
        *,
        progress_callback: Callable[[int, int, str], None] | None = None,
        cancellation_token: Any | None = None,
    ) -> list[ExecutiveSummaryResult]:
        """Summarize multiple selected documents sequentially with cancellation & progress reporting."""
        unique_ids = [int(d) for d in dict.fromkeys(document_ids) if d is not None]
        results: list[ExecutiveSummaryResult] = []
        total = len(unique_ids)
        for idx, doc_id in enumerate(unique_ids, start=1):
            if cancellation_token is not None and (
                getattr(cancellation_token, "should_stop", lambda: False)()
                or cancellation_token.is_cancelled()
            ):
                break
            res = self.summarize_document(doc_id, cancellation_token=cancellation_token)
            results.append(res)
            if progress_callback is not None:
                progress_callback(idx, total, res.model_used)
        return results
