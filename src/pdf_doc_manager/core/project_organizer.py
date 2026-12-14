"""Smart Project Folder Tree Generator, Routing Rules Engine & Undoable Auto-Filing (v1.3.0)."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from pdf_doc_manager.application.file_renamer import (
    _copy_file_safe,
    _is_file_safe,
    _lp,
    _makedirs_safe,
    _move_file_safe,
    _stat_safe,
    _unique_destination,
    build_standardized_filename,
)
from pdf_doc_manager.config import AutoRenameConfig
from pdf_doc_manager.constants import (
    AI_STATUS_PENDING,
    DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    SMART_PROJECT_SUBFOLDER_LABELS,
    SMART_PROJECT_SUBFOLDERS,
)
from pdf_doc_manager.domain.enums import AuditActionType
from pdf_doc_manager.domain.models import (
    AuditLogEntry,
    DocumentRecord,
    ExtractionResult,
    Project,
    ProjectAlias,
)
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import (
    AuditRepository,
    DocumentRepository,
    FolderRepository,
    ProjectRepository,
)
from pdf_doc_manager.infrastructure.extraction.normalizer import to_matching_upper
from pdf_doc_manager.logging_setup import get_logger

logger = get_logger("core.project_organizer")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class ProjectSamplePreset:
    """Generic fictional infrastructure project preset (zero real-world agency/project names)."""

    code: str
    name: str
    description: str
    keywords: tuple[str, ...]
    contract_prefixes: tuple[str, ...]


GENERIC_PROJECT_PRESETS: tuple[ProjectSamplePreset, ...] = (
    ProjectSamplePreset(
        code="DA-CAU-SH",
        name="Dự án Cầu Sông Hồng",
        description="Dự án xây dựng cầu vượt sông và đường dẫn hai đầu cầu (mẫu)",
        keywords=("Cầu Sông Hồng", "Cau Song Hong", "DA-CAU-SH", "Ban QLDA Hạ tầng Giao thông Mẫu"),
        contract_prefixes=("XL-01", "TV-01", "SH-"),
    ),
    ProjectSamplePreset(
        code="CT-BAC-NAM",
        name="Dự án Cao tốc Bắc Nam Đoạn Mẫu",
        description="Dự án đầu tư xây dựng tuyến đường bộ cao tốc phân đoạn mẫu",
        keywords=("Cao tốc Bắc Nam", "Cao toc Bac Nam", "CT-BAC-NAM", "Gói thầu XL-02"),
        contract_prefixes=("CTBN-", "XL-02", "GPMB-BN"),
    ),
    ProjectSamplePreset(
        code="KDT-MOI",
        name="Dự án Hạ tầng Khu Đô thị Mới",
        description="Dự án xây dựng hạ tầng kỹ thuật khu đô thị và tái định cư mẫu",
        keywords=("Khu Đô thị Mới", "Khu Do thi Moi", "KDT-MOI", "Công ty CP Xây dựng An Bình"),
        contract_prefixes=("KDT-", "XL-03", "HTKT-"),
    ),
)


@dataclass(slots=True)
class SubfolderRoutingRule:
    """Editable routing rule mapping document attributes/keywords to one of the 9 standard subfolders."""

    subfolder_name: str
    display_label: str
    doc_types: list[str] = field(default_factory=list)
    dossier_groups: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    priority: int = 100
    is_active: bool = True
    project_id: int | None = None
    id: int | None = None


DEFAULT_SUBFOLDER_ROUTING_RULES: tuple[dict[str, Any], ...] = (
    {
        "subfolder_name": "01_Phap_ly_Chu_truong_Dau_tu",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["01_Phap_ly_Chu_truong_Dau_tu"],
        "doc_types": ["Quyết định", "Nghị quyết", "Chỉ thị"],
        "dossier_groups": ["Pháp lý", "Quản lý dự án"],
        "keywords": [
            "chủ trương đầu tư",
            "phê duyệt dự án",
            "nghiên cứu tiền khả thi",
            "nghiên cứu khả thi",
            "giấy phép xây dựng",
            "quy hoạch",
            "pháp lý",
            "điều chỉnh dự án",
        ],
        "priority": 10,
    },
    {
        "subfolder_name": "02_Thiet_ke_Du_toan_Tham_dinh",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["02_Thiet_ke_Du_toan_Tham_dinh"],
        "doc_types": [
            "Hồ sơ thiết kế",
            "Thiết kế kỹ thuật",
            "Thiết kế bản vẽ thi công",
            "Thiết kế cơ sở",
            "Thuyết minh",
            "Bản tính",
            "Bản vẽ",
            "Chỉ dẫn kỹ thuật",
            "Dự toán / Bảng giá",
            "Báo cáo khảo sát",
            "Báo cáo thẩm tra",
            "Tiêu chuẩn",
            "Quy chuẩn",
        ],
        "dossier_groups": ["Khảo sát", "Thiết kế", "Thẩm tra/Thẩm định"],
        "keywords": [
            "hồ sơ thiết kế",
            "thuyết minh thiết kế",
            "thiết kế",
            "bản vẽ",
            "dự toán",
            "thẩm định",
            "thẩm tra",
            "khảo sát",
            "hstkkt",
            "tkkt",
            "tkbvtc",
            "tkcs",
            "bvtc",
            "chỉ dẫn kỹ thuật",
            "bảng tính",
            "bản tính",
        ],
        "priority": 20,
    },
    {
        "subfolder_name": "03_Dau_thau_Hop_dong",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["03_Dau_thau_Hop_dong"],
        "doc_types": [
            "Hợp đồng",
            "Phụ lục hợp đồng",
            "Hồ sơ mời thầu",
            "Hồ sơ dự thầu",
            "Contract",
        ],
        "dossier_groups": ["Đấu thầu", "Hợp đồng"],
        "keywords": [
            "đấu thầu",
            "lựa chọn nhà thầu",
            "hsmt",
            "hsdt",
            "hợp đồng",
            "phụ lục hợp đồng",
            "trúng thầu",
            "thương thảo",
            "gói thầu",
        ],
        "priority": 30,
    },
    {
        "subfolder_name": "04_Giai_phong_Mat_bang_Tai_dinh_cu",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["04_Giai_phong_Mat_bang_Tai_dinh_cu"],
        "doc_types": [],
        "dossier_groups": ["GPMB"],
        "keywords": [
            "giải phóng mặt bằng",
            "gpmb",
            "bồi thường",
            "tái định cư",
            "thu hồi đất",
            "bàn giao mặt bằng",
            "kiểm đếm",
        ],
        "priority": 40,
    },
    {
        "subfolder_name": "05_Quan_ly_Chat_luong_Thi_cong",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["05_Quan_ly_Chat_luong_Thi_cong"],
        "doc_types": ["Biên bản nghiệm thu", "Chứng chỉ / CO-CQ"],
        "dossier_groups": ["Thi công", "Chất lượng/Nghiệm thu", "An toàn/RAMS"],
        "keywords": [
            "nghiệm thu",
            "quản lý chất lượng",
            "chất lượng thi công",
            "thi công",
            "thí nghiệm",
            "co-cq",
            "hoàn công",
            "biện pháp thi công",
            "an toàn lao động",
            "giám sát thi công",
        ],
        "priority": 50,
    },
    {
        "subfolder_name": "06_Tien_do_Bao_cao_Giao_ban",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["06_Tien_do_Bao_cao_Giao_ban"],
        "doc_types": ["Bảng tiến độ", "Báo cáo", "Thông báo", "Biên bản", "Kế hoạch", "Minutes of Meeting", "Report"],
        "dossier_groups": ["Báo cáo"],
        "keywords": [
            "bảng tiến độ",
            "tiến độ thi công",
            "tiến độ tổng thể",
            "biểu đồ tiến độ",
            "tiến độ",
            "giao ban",
            "kiểm điểm",
            "báo cáo tuần",
            "báo cáo tháng",
            "báo cáo quý",
            "kết luận cuộc họp",
            "đôn đốc tiến độ",
        ],
        "priority": 60,
    },
    {
        "subfolder_name": "07_Thanh_quyet_toan_Giai_ngan",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["07_Thanh_quyet_toan_Giai_ngan"],
        "doc_types": [],
        "dossier_groups": ["Tài chính/Thanh toán", "Quyết toán"],
        "keywords": [
            "thanh toán",
            "quyết toán",
            "giải ngân",
            "tạm ứng",
            "kho bạc",
            "bảo lãnh tạm ứng",
            "khối lượng hoàn thành",
            "kế hoạch vốn",
        ],
        "priority": 70,
    },
    {
        "subfolder_name": "08_Van_ban_Den_Di_Chung",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["08_Van_ban_Den_Di_Chung"],
        "doc_types": ["Công văn", "Giấy mời", "Tờ trình", "Letter", "Notice"],
        "dossier_groups": ["Khác"],
        "keywords": ["giấy mời", "mời họp", "công văn", "phối hợp", "hành chính"],
        "priority": 80,
    },
    {
        "subfolder_name": "00_Inbox_Cho_phan_loai",
        "display_label": SMART_PROJECT_SUBFOLDER_LABELS["00_Inbox_Cho_phan_loai"],
        "doc_types": [],
        "dossier_groups": [],
        "keywords": [],
        "priority": 900,
    },
)


@dataclass(slots=True)
class SmartFilingDecision:
    """Computed project & standard subfolder classification with confidence score."""

    project: Project | None
    subfolder_name: str
    confidence: float
    project_confidence: float
    subfolder_confidence: float
    reason: str
    routed_to_inbox: bool = False


@dataclass(slots=True)
class SmartFilingOutcome:
    """Outcome of running Smart Project Auto-Filing on a document."""

    document_id: int
    status: str  # "FILED" | "SKIPPED_LOW_CONFIDENCE" | "DEFERRED_PENDING_AI" | "NO_PROJECT_ROOT" | "ERROR"
    source_path: Path
    dest_path: Path | None = None
    project_id: int | None = None
    project_code: str | None = None
    project_name: str | None = None
    subfolder_name: str | None = None
    confidence: float = 0.0
    history_id: int | None = None
    message: str = ""


@dataclass(slots=True)
class SmartFilingHistoryEntry:
    """Persisted record of an auto-filing move supporting 1-click Undo Move."""

    id: int
    document_id: int | None
    project_id: int | None
    project_code: str | None
    project_name: str | None
    subfolder_name: str
    source_path: str
    dest_path: str
    source_file_name: str
    dest_file_name: str
    action_type: str
    match_confidence: float
    match_reason: str | None
    is_undone: bool
    undone_at: str | None
    created_at: str


@dataclass(slots=True)
class UndoMoveOutcome:
    """Result of executing 1-click Hoàn tác (Undo Move)."""

    ok: bool
    history_id: int
    restored_path: Path | None = None
    message: str = ""


def parse_comma_or_newline_tokens(raw: str | Sequence[str] | None) -> list[str]:
    """Parse comma, semicolon, or newline-separated keywords/prefixes without duplicates."""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    result: list[str] = []
    seen_upper: set[str] = set()
    for item in items:
        for part in str(item).replace(";", "\n").replace(",", "\n").splitlines():
            cleaned = part.strip()
            if not cleaned:
                continue
            key = cleaned.upper()
            if key not in seen_upper:
                seen_upper.add(key)
                result.append(cleaned)
    return result


def create_standard_project_tree(
    root_archive_folder: str | Path,
    *,
    subfolders: Sequence[str] | None = None,
) -> list[Path]:
    """Create the 9 standard infrastructure project subfolders idempotently inside `root_archive_folder`."""
    root = Path(root_archive_folder).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target_subs = list(subfolders) if subfolders else list(SMART_PROJECT_SUBFOLDERS)
    created: list[Path] = []
    for sub_name in target_subs:
        clean_sub = str(sub_name).strip().strip("/\\")
        if not clean_sub:
            continue
        sub_path = root / clean_sub
        sub_path.mkdir(parents=True, exist_ok=True)
        created.append(sub_path)
    logger.info("Đã khởi tạo %d thư mục chuẩn dự án tại %s", len(created), root)
    return created


def count_project_subfolders(
    root_archive_folder: str | Path | None,
    *,
    subfolders: Sequence[str] | None = None,
    extensions: tuple[str, ...] = (".pdf", ".docx", ".doc"),
) -> dict[str, int]:
    """Count documents inside each standard subfolder under `root_archive_folder`."""
    target_subs = list(subfolders) if subfolders else list(SMART_PROJECT_SUBFOLDERS)
    counts: dict[str, int] = {sub: 0 for sub in target_subs}
    if not root_archive_folder:
        return counts
    root = Path(root_archive_folder).expanduser()
    if not root.is_dir():
        return counts
    ext_set = {e.lower() for e in extensions}
    for sub in target_subs:
        sub_dir = root / sub
        if not sub_dir.is_dir():
            counts[sub] = 0
            continue
        cnt = 0
        try:
            for dirpath, _dirnames, filenames in os.walk(str(sub_dir)):
                for fname in filenames:
                    if fname.startswith("~$") or fname.startswith("."):
                        continue
                    if Path(fname).suffix.lower() in ext_set:
                        cnt += 1
        except OSError:
            cnt = 0
        counts[sub] = cnt
    return counts


class ProjectOrganizerService:
    """Manages standard 9-folder infrastructure project trees, editable routing rules, auto-filing, and Undo Move."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.project_repo = ProjectRepository(db)
        self.doc_repo = DocumentRepository(db)
        self.folder_repo = FolderRepository(db)
        self.audit_repo = AuditRepository(db)

    @staticmethod
    def get_sample_presets() -> list[ProjectSamplePreset]:
        """Return generic fictional infrastructure project presets (`DA-CAU-SH`, `CT-BAC-NAM`, `KDT-MOI`)."""
        return list(GENERIC_PROJECT_PRESETS)

    def create_standard_tree(
        self,
        root_archive_folder: str | Path,
        *,
        subfolders: Sequence[str] | None = None,
    ) -> list[Path]:
        return create_standard_project_tree(root_archive_folder, subfolders=subfolders)

    def setup_project_profile(
        self,
        *,
        code: str,
        name: str,
        root_archive_folder: str | Path | None = None,
        keywords: Sequence[str] | str | None = None,
        contract_prefixes: Sequence[str] | str | None = None,
        auto_filing_enabled: bool = False,
        confidence_threshold: float = DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
        description: str | None = None,
        create_folders: bool = True,
    ) -> Project:
        """Create/update a Project with keywords, contract prefixes, archive root, and standard 9-folder tree."""
        clean_code = code.strip().upper()
        clean_name = name.strip()
        if not clean_code or not clean_name:
            raise ValueError("Mã dự án và Tên dự án không được để trống.")

        kw_list = parse_comma_or_newline_tokens(keywords)
        cp_list = parse_comma_or_newline_tokens(contract_prefixes)
        resolved_root: str | None = None
        if root_archive_folder and str(root_archive_folder).strip():
            resolved_root = str(Path(root_archive_folder).expanduser().resolve())

        project = Project(
            code=clean_code,
            name=clean_name,
            description=description,
            keywords=kw_list,
            contract_prefixes=cp_list,
            root_archive_folder=resolved_root,
            auto_filing_enabled=bool(auto_filing_enabled),
            confidence_threshold=max(0.0, min(1.0, float(confidence_threshold))),
        )
        project_id = self.project_repo.upsert_project(project)
        project.id = project_id

        # Sync project_aliases cleanly so existing ProjectMatcher also benefits
        existing_aliases = {
            a.alias_normalized for a in self.project_repo.list_aliases(project_id)
        }
        for prio, token in enumerate([clean_code, *cp_list, *kw_list], start=1):
            norm = to_matching_upper(token)
            if norm and norm not in existing_aliases:
                self.project_repo.add_alias(
                    ProjectAlias(
                        project_id=project_id,
                        alias_text=token,
                        alias_normalized=norm,
                        match_source="BOTH",
                        priority=prio,
                    )
                )
                existing_aliases.add(norm)

        # Ensure default 9 subfolder routing rules are seeded for this project
        self.ensure_default_routing_rules(project_id)

        if create_folders and resolved_root:
            self.create_standard_tree(resolved_root)

        return self.project_repo.get_by_id(project_id) or project

    def list_project_profiles(self) -> list[Project]:
        return self.project_repo.list_projects()

    def get_project_subfolder_counts(
        self,
        project_id_or_root: int | str | Path | None,
    ) -> dict[str, int]:
        if isinstance(project_id_or_root, int):
            proj = self.project_repo.get_by_id(project_id_or_root)
            if proj is None:
                return {s: 0 for s in SMART_PROJECT_SUBFOLDERS}
            return count_project_subfolders(proj.root_archive_folder)
        return count_project_subfolders(project_id_or_root)

    def ensure_default_routing_rules(self, project_id: int | None = None) -> list[SubfolderRoutingRule]:
        """Seed editable 9-subfolder routing rules if missing for `project_id`."""
        existing = self.list_routing_rules(project_id, fallback_to_defaults=False)
        if existing:
            return existing
        return self.reset_default_routing_rules(project_id)

    def reset_default_routing_rules(self, project_id: int | None = None) -> list[SubfolderRoutingRule]:
        """Reset routing rules for `project_id` (or global when None) back to the 9 standard defaults."""
        with self.db.transaction() as conn:
            if project_id is None:
                conn.execute("DELETE FROM project_filing_rules WHERE project_id IS NULL")
            else:
                conn.execute(
                    "DELETE FROM project_filing_rules WHERE project_id = ?",
                    (int(project_id),),
                )
            for spec in DEFAULT_SUBFOLDER_ROUTING_RULES:
                conn.execute(
                    """
                    INSERT INTO project_filing_rules (
                        project_id, subfolder_name, display_label,
                        doc_types_json, dossier_groups_json, keywords_json,
                        priority, is_active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        project_id,
                        spec["subfolder_name"],
                        spec["display_label"],
                        json.dumps(spec["doc_types"], ensure_ascii=False),
                        json.dumps(spec["dossier_groups"], ensure_ascii=False),
                        json.dumps(spec["keywords"], ensure_ascii=False),
                        int(spec["priority"]),
                    ),
                )
        return self.list_routing_rules(project_id)

    def list_routing_rules(
        self,
        project_id: int | None = None,
        *,
        fallback_to_defaults: bool = True,
    ) -> list[SubfolderRoutingRule]:
        """List active/editable subfolder routing rules for a project (falling back to defaults if unseeded)."""
        with self.db.read_connection() as conn:
            if project_id is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM project_filing_rules
                    WHERE project_id = ?
                    ORDER BY priority ASC, id ASC
                    """,
                    (int(project_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM project_filing_rules
                    WHERE project_id IS NULL
                    ORDER BY priority ASC, id ASC
                    """
                ).fetchall()

        if rows:
            return [
                SubfolderRoutingRule(
                    id=int(r["id"]),
                    project_id=r["project_id"],
                    subfolder_name=str(r["subfolder_name"]),
                    display_label=str(r["display_label"]),
                    doc_types=json.loads(r["doc_types_json"] or "[]"),
                    dossier_groups=json.loads(r["dossier_groups_json"] or "[]"),
                    keywords=json.loads(r["keywords_json"] or "[]"),
                    priority=int(r["priority"]),
                    is_active=bool(r["is_active"]),
                )
                for r in rows
            ]

        if not fallback_to_defaults:
            return []

        return [
            SubfolderRoutingRule(
                project_id=project_id,
                subfolder_name=str(spec["subfolder_name"]),
                display_label=str(spec["display_label"]),
                doc_types=list(spec["doc_types"]),
                dossier_groups=list(spec["dossier_groups"]),
                keywords=list(spec["keywords"]),
                priority=int(spec["priority"]),
                is_active=True,
            )
            for spec in DEFAULT_SUBFOLDER_ROUTING_RULES
        ]

    def save_routing_rule(self, rule: SubfolderRoutingRule) -> int:
        """Upsert an editable subfolder routing rule in SQLite."""
        now = _utc_now_iso()
        doc_types_json = json.dumps(parse_comma_or_newline_tokens(rule.doc_types), ensure_ascii=False)
        groups_json = json.dumps(parse_comma_or_newline_tokens(rule.dossier_groups), ensure_ascii=False)
        kws_json = json.dumps(parse_comma_or_newline_tokens(rule.keywords), ensure_ascii=False)
        label = (rule.display_label or "").strip() or SMART_PROJECT_SUBFOLDER_LABELS.get(
            rule.subfolder_name, rule.subfolder_name
        )
        with self.db.transaction() as conn:
            if rule.project_id is None:
                existing = conn.execute(
                    """
                    SELECT id FROM project_filing_rules
                    WHERE project_id IS NULL AND subfolder_name = ?
                    """,
                    (rule.subfolder_name,),
                ).fetchone()
            else:
                existing = conn.execute(
                    """
                    SELECT id FROM project_filing_rules
                    WHERE project_id = ? AND subfolder_name = ?
                    """,
                    (int(rule.project_id), rule.subfolder_name),
                ).fetchone()

            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO project_filing_rules (
                        project_id, subfolder_name, display_label,
                        doc_types_json, dossier_groups_json, keywords_json,
                        priority, is_active, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rule.project_id,
                        rule.subfolder_name,
                        label,
                        doc_types_json,
                        groups_json,
                        kws_json,
                        int(rule.priority),
                        int(bool(rule.is_active)),
                        now,
                    ),
                )
                rule.id = int(cur.lastrowid)
                return rule.id

            rid = int(existing["id"])
            conn.execute(
                """
                UPDATE project_filing_rules
                SET display_label = ?, doc_types_json = ?, dossier_groups_json = ?,
                    keywords_json = ?, priority = ?, is_active = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    label,
                    doc_types_json,
                    groups_json,
                    kws_json,
                    int(rule.priority),
                    int(bool(rule.is_active)),
                    now,
                    rid,
                ),
            )
            rule.id = rid
            return rid

    def match_project_and_subfolder(
        self,
        doc: DocumentRecord | ExtractionResult,
        *,
        full_text: str = "",
        file_name: str = "",
        projects: Sequence[Project] | None = None,
        target_project_id: int | None = None,
        confidence_threshold: float = DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD,
    ) -> SmartFilingDecision:
        """Match a document to its best Project and 1 of the 9 standard subfolders with confidence score."""
        all_projects = list(projects) if projects is not None else self.project_repo.list_projects()
        doc_number = getattr(doc, "doc_number", None) or ""
        doc_type = getattr(doc, "doc_type", None) or ""
        doc_group = getattr(doc, "document_group", None) or ""
        summary = getattr(doc, "summary", None) or ""
        issuer = getattr(doc, "issuer_name", None) or ""
        recipients = getattr(doc, "recipients_to", None) or ""
        exec_summary = getattr(doc, "executive_summary", None) or ""
        fname = file_name or getattr(doc, "file_name", None) or ""
        doc_proj_id = getattr(doc, "project_id", None)
        doc_proj_name = getattr(doc, "project_name", None) or ""
        doc_conf = float(getattr(doc, "overall_confidence", 0.0) or 0.0)

        haystack = to_matching_upper(
            " ".join(
                part
                for part in (
                    fname,
                    doc_number,
                    doc_type,
                    doc_group,
                    issuer,
                    recipients,
                    summary,
                    exec_summary,
                    doc_proj_name,
                    full_text[:6000],
                )
                if part
            )
        )
        doc_num_up = to_matching_upper(doc_number)
        fname_up = to_matching_upper(fname)

        # 1. Resolve Project
        matched_project: Project | None = None
        proj_conf = 0.0
        proj_reason = "Chưa khớp dự án"

        if target_project_id is not None:
            for p in all_projects:
                if p.id == target_project_id:
                    matched_project = p
                    proj_conf = 1.0
                    proj_reason = f"Chỉ định dự án [{p.code}]"
                    break

        if matched_project is None:
            best_score = 0.0
            best_proj: Project | None = None
            best_why = ""
            for p in all_projects:
                score = 0.0
                why = ""

                # Check contract prefixes (highest precision)
                for pref in p.contract_prefixes:
                    pref_up = to_matching_upper(pref)
                    if not pref_up:
                        continue
                    if pref_up in doc_num_up or pref_up in fname_up or pref_up in haystack:
                        score = max(score, 0.96)
                        why = f"Khớp tiền tố hợp đồng/gói thầu '{pref}'"
                        break

                # Check project code
                code_up = to_matching_upper(p.code)
                if code_up and len(code_up) >= 3 and code_up in haystack:
                    if 0.94 > score:
                        score = 0.94
                        why = f"Khớp mã dự án '{p.code}'"

                # Check explicit keywords + project name + aliases
                kw_pool = [*p.keywords, p.name]
                if p.id is not None:
                    for al in self.project_repo.list_aliases(p.id):
                        if al.alias_text:
                            kw_pool.append(al.alias_text)
                for kw in kw_pool:
                    kw_up = to_matching_upper(kw)
                    if kw_up and len(kw_up) >= 3 and kw_up in haystack:
                        cand = 0.92 if len(kw_up) >= 6 else 0.86
                        if cand > score:
                            score = cand
                            why = f"Khớp từ khóa dự án '{kw}'"

                # Check pre-assigned project_id from AI/Extraction pipeline
                if doc_proj_id is not None and p.id == doc_proj_id:
                    cand = max(0.85, min(0.95, doc_conf if doc_conf > 0 else 0.88))
                    if cand > score:
                        score = cand
                        why = f"Khớp dự án từ AI/CSDL [{p.code}]"

                if score > best_score:
                    best_score = score
                    best_proj = p
                    best_why = why

            matched_project = best_proj
            proj_conf = best_score
            proj_reason = best_why or proj_reason

        # 2. Resolve Subfolder via editable routing rules
        rules = self.list_routing_rules(matched_project.id if matched_project else None)
        dtype_up = to_matching_upper(doc_type)
        grp_up = to_matching_upper(doc_group)
        meta_text_up = to_matching_upper(f"{doc_type} {doc_group} {summary} {exec_summary} {fname}")

        best_sub = "00_Inbox_Cho_phan_loai"
        best_sub_conf = 0.0
        best_sub_reason = "Chưa rõ nhóm hồ sơ → đưa vào 00_Inbox_Cho_phan_loai"

        for rule in rules:
            if not rule.is_active or rule.subfolder_name == "00_Inbox_Cho_phan_loai":
                continue
            r_score = 0.0
            reasons: list[str] = []

            # Match dossier_group
            for dg in rule.dossier_groups:
                dg_up = to_matching_upper(dg)
                if dg_up and (dg_up == grp_up or (grp_up and dg_up in grp_up)):
                    r_score = max(r_score, 0.90)
                    reasons.append(f"nhóm '{dg}'")
                    break

            # Match keywords in summary / filename / full text
            kw_hits: list[str] = []
            for kw in rule.keywords:
                kw_up = to_matching_upper(kw)
                if kw_up and kw_up in meta_text_up:
                    kw_hits.append(kw)
            if kw_hits:
                kw_score = min(0.96, 0.86 + 0.04 * min(2, len(kw_hits) - 1))
                if r_score >= 0.85:
                    r_score = min(0.98, max(r_score, kw_score) + 0.04)
                else:
                    r_score = max(r_score, kw_score)
                reasons.append(f"từ khóa '{kw_hits[0]}'")

            # Match doc_type
            for dt in rule.doc_types:
                dt_up = to_matching_upper(dt)
                if dt_up and dtype_up == dt_up:
                    # Generic doc types (Công văn, Quyết định, Thông báo) have lower standalone priority
                    # than specific domain matches (GPMB, Thanh toán, Đấu thầu)
                    base_dt = 0.82 if rule.subfolder_name == "08_Van_ban_Den_Di_Chung" else 0.85
                    if r_score >= 0.85:
                        r_score = min(0.97, r_score + 0.03)
                    else:
                        r_score = max(r_score, base_dt)
                    reasons.append(f"loại VB '{dt}'")
                    break

            if r_score > best_sub_conf:
                best_sub_conf = r_score
                best_sub = rule.subfolder_name
                best_sub_reason = f"Khớp quy tắc {rule.subfolder_name} ({', '.join(reasons)})"

        if matched_project is None:
            combined_conf = round(best_sub_conf * 0.5, 4)
        else:
            combined_conf = round(min(proj_conf, best_sub_conf) if best_sub_conf > 0 else proj_conf * 0.65, 4)

        routed_to_inbox = False
        eff_thr = max(0.0, min(1.0, float(confidence_threshold)))
        if combined_conf < eff_thr or best_sub == "00_Inbox_Cho_phan_loai":
            best_sub = "00_Inbox_Cho_phan_loai"
            routed_to_inbox = True

        full_reason = f"{proj_reason} | {best_sub_reason}"
        return SmartFilingDecision(
            project=matched_project,
            subfolder_name=best_sub,
            confidence=combined_conf,
            project_confidence=round(proj_conf, 4),
            subfolder_confidence=round(best_sub_conf, 4),
            reason=full_reason,
            routed_to_inbox=routed_to_inbox,
        )

    def auto_file_document(
        self,
        document_id: int,
        *,
        auto_rename: bool = True,
        rename_config: AutoRenameConfig | None = None,
        confidence_threshold: float | None = None,
        target_project_id: int | None = None,
        target_subfolder: str | None = None,
        route_low_confidence_to_inbox: bool = True,
        force: bool = False,
        action_type: str = "MOVE",
        suppress_cb: Callable[[Path], None] | None = None,
    ) -> SmartFilingOutcome:
        """Auto-rename & file an indexed document into its Project's 9-folder standard tree with Undo log."""
        doc = self.doc_repo.get_by_id(document_id)
        if doc is None or doc.id is None:
            raise KeyError(f"Không tìm thấy document #{document_id} để phân loại tự động.")

        src_path = Path(doc.file_path)

        # Critical v1.3.0 rule: NEVER auto-rename or auto-file while awaiting deferred AI!
        if doc.ai_status == AI_STATUS_PENDING and not force:
            return SmartFilingOutcome(
                document_id=doc.id,
                status="DEFERRED_PENDING_AI",
                source_path=src_path,
                message="Văn bản đang ở hàng đợi Chờ AI (PENDING_AI) — hoãn đổi tên & xếp thư mục để tránh sai lệch.",
            )

        if not _is_file_safe(src_path):
            return SmartFilingOutcome(
                document_id=doc.id,
                status="ERROR",
                source_path=src_path,
                message=f"Không tìm thấy tệp gốc trên đĩa: {src_path}",
            )

        pages = self.doc_repo.get_pages(doc.id)
        full_text = "\n".join(p.raw_text or "" for p in pages)
        eff_threshold = (
            float(confidence_threshold)
            if confidence_threshold is not None
            else DEFAULT_SMART_FILING_CONFIDENCE_THRESHOLD
        )

        decision = self.match_project_and_subfolder(
            doc,
            full_text=full_text,
            file_name=doc.file_name,
            target_project_id=target_project_id,
            confidence_threshold=eff_threshold,
        )

        project = decision.project
        if project is None or not project.root_archive_folder:
            return SmartFilingOutcome(
                document_id=doc.id,
                status="NO_PROJECT_ROOT",
                source_path=src_path,
                confidence=decision.confidence,
                message="Chưa xác định được Dự án có Thư mục gốc kho lưu trữ (Root Archive Folder).",
            )

        chosen_subfolder = (target_subfolder or "").strip() or decision.subfolder_name
        if (
            not force
            and target_subfolder is None
            and decision.confidence < eff_threshold
            and not route_low_confidence_to_inbox
        ):
            return SmartFilingOutcome(
                document_id=doc.id,
                status="SKIPPED_LOW_CONFIDENCE",
                source_path=src_path,
                project_id=project.id,
                project_code=project.code,
                project_name=project.name,
                subfolder_name=chosen_subfolder,
                confidence=decision.confidence,
                message=(
                    f"Độ tin cậy phân loại ({decision.confidence:.2f}) thấp hơn ngưỡng "
                    f"({eff_threshold:.2f}) — giữ nguyên vị trí."
                ),
            )

        root_dir = Path(project.root_archive_folder).expanduser().resolve()
        self.create_standard_tree(root_dir)
        dest_dir = root_dir / chosen_subfolder
        dest_dir.mkdir(parents=True, exist_ok=True)

        rcfg = rename_config or AutoRenameConfig()
        if auto_rename:
            target_name = build_standardized_filename(
                src_path.name,
                issue_date=doc.issue_date,
                doc_type=doc.doc_type,
                doc_number=doc.doc_number,
                issuer_name=doc.issuer_name,
                summary=doc.summary,
                document_language=(doc.pdf_metadata or {}).get("document_language"),
                source_path=src_path,
                rename_config=rcfg,
            )
        else:
            target_name = src_path.name

        dest_path = _unique_destination(dest_dir, target_name, src_path)
        norm_action = (action_type or "MOVE").strip().upper()
        if norm_action not in ("MOVE", "COPY"):
            norm_action = "MOVE"

        if suppress_cb is not None:
            suppress_cb(src_path)
            suppress_cb(dest_path)

        try:
            if norm_action == "COPY":
                if os.path.normcase(os.path.abspath(str(src_path))) != os.path.normcase(os.path.abspath(str(dest_path))):
                    _copy_file_safe(src_path, dest_path)
            else:
                if os.path.normcase(os.path.abspath(str(src_path))) != os.path.normcase(os.path.abspath(str(dest_path))):
                    _move_file_safe(src_path, dest_path)
        except OSError as exc:
            return SmartFilingOutcome(
                document_id=doc.id,
                status="ERROR",
                source_path=src_path,
                project_id=project.id,
                project_code=project.code,
                project_name=project.name,
                subfolder_name=chosen_subfolder,
                confidence=decision.confidence,
                message=f"Lỗi di chuyển/sao chép tệp: {exc}",
            )

        if suppress_cb is not None:
            suppress_cb(dest_path)

        if norm_action == "MOVE":
            st = dest_path.stat()
            try:
                rel_path = dest_path.relative_to(root_dir).as_posix()
            except ValueError:
                rel_path = f"{chosen_subfolder}/{dest_path.name}"
            self.doc_repo.mark_moved(
                doc.id,
                new_folder_id=doc.folder_id,
                new_file_path=str(dest_path.resolve()),
                new_folder_path=str(dest_path.parent.resolve()),
                new_relative_path=rel_path,
                new_file_name=dest_path.name,
                file_size=int(st.st_size),
                mtime_ns=int(st.st_mtime_ns),
            )
            if project.id is not None and doc.project_id != project.id:
                try:
                    self.doc_repo.update_project(
                        doc.id,
                        project.id,
                        lock=False,
                        changed_by="SYSTEM",
                        reason=f"Tự động gán dự án khi xếp thư mục ({project.code})",
                    )
                except Exception:
                    pass
            self.doc_repo.sync_fts_document(doc.id)

        history_id = self._record_filing_history(
            document_id=doc.id,
            project_id=project.id,
            project_code=project.code,
            project_name=project.name,
            subfolder_name=chosen_subfolder,
            source_path=str(src_path.resolve()),
            dest_path=str(dest_path.resolve()),
            source_file_name=src_path.name,
            dest_file_name=dest_path.name,
            action_type=norm_action,
            match_confidence=decision.confidence,
            match_reason=decision.reason,
        )
        self.audit_repo.record(
            AuditLogEntry(
                document_id=doc.id,
                field_name="file_path",
                action_type=AuditActionType.EDIT,
                old_value=str(src_path),
                new_value=str(dest_path),
                changed_by="SYSTEM",
                reason=f"Smart Auto-Filing -> [{project.code}]/{chosen_subfolder} (conf={decision.confidence:.2f})",
            )
        )
        return SmartFilingOutcome(
            document_id=doc.id,
            status="FILED",
            source_path=src_path,
            dest_path=dest_path,
            project_id=project.id,
            project_code=project.code,
            project_name=project.name,
            subfolder_name=chosen_subfolder,
            confidence=decision.confidence,
            history_id=history_id,
            message=f"Đã xếp vào [{project.code}]/{chosen_subfolder}/{dest_path.name}",
        )

    def _record_filing_history(
        self,
        *,
        document_id: int | None,
        project_id: int | None,
        project_code: str | None,
        project_name: str | None,
        subfolder_name: str,
        source_path: str,
        dest_path: str,
        source_file_name: str,
        dest_file_name: str,
        action_type: str,
        match_confidence: float,
        match_reason: str | None,
    ) -> int:
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO smart_filing_history (
                    document_id, project_id, project_code, project_name,
                    subfolder_name, source_path, dest_path,
                    source_file_name, dest_file_name, action_type,
                    match_confidence, match_reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    project_id,
                    project_code,
                    project_name,
                    subfolder_name,
                    source_path,
                    dest_path,
                    source_file_name,
                    dest_file_name,
                    action_type,
                    float(match_confidence),
                    match_reason,
                ),
            )
            return int(cur.lastrowid)

    def list_filing_history(
        self,
        *,
        limit: int = 50,
        include_undone: bool = False,
    ) -> list[SmartFilingHistoryEntry]:
        sql = "SELECT * FROM smart_filing_history"
        if not include_undone:
            sql += " WHERE is_undone = 0"
        sql += " ORDER BY id DESC LIMIT ?"
        with self.db.read_connection() as conn:
            rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
        return [
            SmartFilingHistoryEntry(
                id=int(r["id"]),
                document_id=r["document_id"],
                project_id=r["project_id"],
                project_code=r["project_code"],
                project_name=r["project_name"],
                subfolder_name=str(r["subfolder_name"]),
                source_path=str(r["source_path"]),
                dest_path=str(r["dest_path"]),
                source_file_name=str(r["source_file_name"]),
                dest_file_name=str(r["dest_file_name"]),
                action_type=str(r["action_type"]),
                match_confidence=float(r["match_confidence"] or 0.0),
                match_reason=r["match_reason"],
                is_undone=bool(r["is_undone"]),
                undone_at=r["undone_at"],
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def undo_move(
        self,
        history_id: int,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
    ) -> UndoMoveOutcome:
        """1-click Hoàn tác (Undo Move): restore file back to original path/name and sync SQLite & FTS5."""
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM smart_filing_history WHERE id = ?",
                (int(history_id),),
            ).fetchone()
        if row is None:
            return UndoMoveOutcome(
                ok=False,
                history_id=history_id,
                message=f"Không tìm thấy bản ghi lịch sử di chuyển #{history_id}.",
            )
        if bool(row["is_undone"]):
            return UndoMoveOutcome(
                ok=False,
                history_id=history_id,
                message="Thao tác này đã được hoàn tác trước đó.",
            )

        src_orig = Path(str(row["source_path"]))
        dest_cur = Path(str(row["dest_path"]))
        action = str(row["action_type"] or "MOVE").upper()
        doc_id = row["document_id"]

        if suppress_cb is not None:
            suppress_cb(dest_cur)
            suppress_cb(src_orig)

        restored_target = src_orig
        try:
            if action == "COPY":
                if _is_file_safe(dest_cur):
                    os.unlink(_lp(dest_cur))
            else:
                if not _is_file_safe(dest_cur):
                    return UndoMoveOutcome(
                        ok=False,
                        history_id=history_id,
                        message=f"Không tìm thấy tệp hiện tại để hoàn tác: {dest_cur}",
                    )
                _makedirs_safe(src_orig.parent)
                restored_target = _unique_destination(src_orig.parent, src_orig.name, dest_cur)
                _move_file_safe(dest_cur, restored_target)
        except OSError as exc:
            return UndoMoveOutcome(
                ok=False,
                history_id=history_id,
                message=f"Không thể hoàn tác di chuyển tệp: {exc}",
            )

        if suppress_cb is not None:
            suppress_cb(restored_target)

        if action == "MOVE" and doc_id is not None:
            doc = self.doc_repo.get_by_id(int(doc_id))
            if doc is not None and _is_file_safe(restored_target):
                st = _stat_safe(restored_target)
                folder = self.folder_repo.get_by_id(doc.folder_id)
                rel_path = restored_target.name
                if folder is not None:
                    try:
                        rel_path = restored_target.relative_to(Path(folder.path)).as_posix()
                    except ValueError:
                        rel_path = restored_target.name
                self.doc_repo.mark_moved(
                    int(doc_id),
                    new_folder_id=doc.folder_id,
                    new_file_path=str(restored_target.resolve()),
                    new_folder_path=str(restored_target.parent.resolve()),
                    new_relative_path=rel_path,
                    new_file_name=restored_target.name,
                    file_size=int(st.st_size),
                    mtime_ns=int(st.st_mtime_ns),
                )
                self.doc_repo.sync_fts_document(int(doc_id))
                self.audit_repo.record(
                    AuditLogEntry(
                        document_id=int(doc_id),
                        field_name="file_path",
                        action_type=AuditActionType.RESTORE_ORIGINAL,
                        old_value=str(dest_cur),
                        new_value=str(restored_target),
                        changed_by="USER",
                        reason=f"Hoàn tác di chuyển (Undo Move #{history_id})",
                    )
                )

        now = _utc_now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE smart_filing_history SET is_undone = 1, undone_at = ? WHERE id = ?",
                (now, int(history_id)),
            )

        return UndoMoveOutcome(
            ok=True,
            history_id=history_id,
            restored_path=restored_target,
            message=f"Đã hoàn tác tệp về: {restored_target}",
        )
