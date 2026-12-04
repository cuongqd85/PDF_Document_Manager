"""Unit tests for project matching priority, 15 railway dossier groups, and confidence tiers."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_doc_manager.domain.confidence import (
    ConfidenceConfig,
    ConfidenceScorer,
    FuzzyMatchTier,
)
from pdf_doc_manager.domain.enums import ReviewStatus, TextSource, WarningCode
from pdf_doc_manager.domain.models import (
    PageContent,
    Project,
    ProjectAlias,
    WatchedFolder,
)
from pdf_doc_manager.infrastructure.extraction.dossier_group_classifier import (
    classify_dossier_group,
)
from pdf_doc_manager.infrastructure.extraction.pipeline import (
    AdminDocumentExtractionPipeline,
)
from pdf_doc_manager.infrastructure.extraction.project_matcher import match_project


def _sample_projects() -> tuple[list[Project], dict[int, list[ProjectAlias]]]:
    p1 = Project(id=1, code="METRO-02", name="Tuyến đường sắt đô thị số 2")
    p2 = Project(id=2, code="HSR-NS", name="Đường sắt tốc độ cao Bắc Nam")
    aliases = {
        1: [
            ProjectAlias(project_id=1, alias_text="tuyen so 2", alias_normalized="tuyen so 2"),
            ProjectAlias(project_id=1, alias_text="metro 2", alias_normalized="metro 2"),
        ],
        2: [
            ProjectAlias(project_id=2, alias_text="bac nam", alias_normalized="bac nam"),
            ProjectAlias(project_id=2, alias_text="hsr", alias_normalized="hsr"),
        ],
    }
    return [p1, p2], aliases


def test_project_matching_priority_chain() -> None:
    projects, aliases = _sample_projects()

    # 1. USER_LOCKED overrides FOLDER_DEFAULT and PATH_ALIAS
    out_locked = match_project(
        file_path=Path("F:/Docs/bac nam/file.pdf"),
        summary_text="Dự án đường sắt Bắc Nam",
        full_text="Nội dung liên quan HSR",
        projects=projects,
        aliases_by_project=aliases,
        folder_context=WatchedFolder(path="F:/Docs", default_project_id=2),
        locked_project_id=1,
    )
    assert out_locked.project_id == 1
    assert out_locked.match_source == "USER_LOCKED"

    # 2. FOLDER_DEFAULT overrides PATH_ALIAS
    out_folder = match_project(
        file_path=Path("F:/Docs/metro 2/file.pdf"),
        summary_text="Nội dung khác",
        full_text="",
        projects=projects,
        aliases_by_project=aliases,
        folder_context=WatchedFolder(path="F:/Docs", default_project_id=2),
    )
    assert out_folder.project_id == 2
    assert out_folder.match_source == "FOLDER_DEFAULT"

    # 3. PATH_ALIAS overrides SUMMARY_ALIAS
    out_path = match_project(
        file_path=Path("F:/Docs/DuAn_Metro 2/cv01.pdf"),
        summary_text="Khảo sát tuyến Bắc Nam",
        full_text="",
        projects=projects,
        aliases_by_project=aliases,
    )
    assert out_path.project_id == 1
    assert out_path.match_source == "PATH_ALIAS"

    # 4. SUMMARY_ALIAS overrides CONTENT_ALIAS
    out_summary = match_project(
        file_path=Path("F:/Docs/general/cv01.pdf"),
        summary_text="Phê duyệt hồ sơ tuyến số 2",
        full_text="Tham khảo tuyến Bắc Nam",
        projects=projects,
        aliases_by_project=aliases,
    )
    assert out_summary.project_id == 1
    assert out_summary.match_source == "SUMMARY_ALIAS"

    # 5. CONTENT_ALIAS
    out_content = match_project(
        file_path=Path("F:/Docs/general/cv02.pdf"),
        summary_text="Báo cáo định kỳ",
        full_text="Tiến độ triển khai dự án Bắc Nam quý II",
        projects=projects,
        aliases_by_project=aliases,
    )
    assert out_content.project_id == 2
    assert out_content.match_source == "CONTENT_ALIAS"


def test_project_conflict_never_auto_assigns_and_flags_review() -> None:
    projects, aliases = _sample_projects()
    pages = [
        PageContent(
            page_number=1,
            raw_text=(
                "BAN QUẢN LÝ DỰ ÁN\n"
                "Số: 101/BC-BQL\n"
                "Hà Nội, ngày 05 tháng 05 năm 2026\n"
                "BÁO CÁO\n"
                "Về việc tổng hợp tiến độ Metro 2 và tuyến Bắc Nam\n"
                "Báo cáo gồm cả hai dự án.\n"
            ),
            text_source=TextSource.PDF_TEXT,
        )
    ]
    pipeline = AdminDocumentExtractionPipeline()
    result = pipeline.extract(
        pages,
        Path("F:/Docs/general/report.pdf"),
        projects=projects,
        aliases_by_project=aliases,
    )

    assert result.project_id is None
    assert WarningCode.PROJECT_CONFLICT.value in result.warning_codes
    assert len(result.candidate_projects) >= 2
    assert result.review_status == ReviewStatus.REVIEW_REQUIRED


@pytest.mark.parametrize(
    ("summary", "doc_type", "file_name", "expected_group"),
    [
        ("Phê duyệt chủ trương đầu tư dự án đường sắt", "Quyết định", "legal.pdf", "Pháp lý"),
        ("Điều chỉnh tiến độ và giao nhiệm vụ quản lý dự án", "Thông báo", "pm.pdf", "Quản lý dự án"),
        ("Nhiệm vụ khảo sát địa hình và khảo sát địa chất", "Quyết định", "survey.pdf", "Khảo sát"),
        ("Phê duyệt thiết kế kỹ thuật và bản vẽ thi công", "Quyết định", "design.pdf", "Thiết kế"),
        ("Kết quả thẩm tra và thẩm định tổng mức đầu tư", "Báo cáo", "appraisal.pdf", "Thẩm tra/Thẩm định"),
        ("Kế hoạch giải phóng mặt bằng và thu hồi đất GPMB", "Kế hoạch", "land.pdf", "GPMB"),
        ("Phê duyệt kế hoạch lựa chọn nhà thầu KHLCNT", "Quyết định", "bidding.pdf", "Đấu thầu"),
        ("Ký kết phụ lục hợp đồng tư vấn giám sát", "Công văn", "contract.pdf", "Hợp đồng"),
        ("Chấp thuận biện pháp thi công cầu cạn", "Công văn", "construction.pdf", "Thi công"),
        ("Biên bản nghiệm thu hoàn công hạng mục nhà ga", "Biên bản", "qa.pdf", "Chất lượng/Nghiệm thu"),
        ("Báo cáo đánh giá an toàn hệ thống RAMS và PCCC", "Báo cáo", "rams.pdf", "An toàn/RAMS"),
        ("Hồ sơ đề nghị thanh toán và giải ngân vốn ODA", "Công văn", "finance.pdf", "Tài chính/Thanh toán"),
        ("Thẩm tra quyết toán vốn đầu tư dự án hoàn thành", "Báo cáo", "settlement.pdf", "Quyết toán"),
        ("Báo cáo tình hình tiến độ tháng 05/2026", "Báo cáo", "monthly_report.pdf", "Báo cáo"),
        ("Giấy mời họp giao ban tuần", "Giấy mời", "invite.pdf", "Khác"),
    ],
)
def test_classify_all_15_railway_dossier_groups(
    summary: str,
    doc_type: str,
    file_name: str,
    expected_group: str,
) -> None:
    trace = classify_dossier_group(
        summary_text=summary,
        doc_type=doc_type,
        file_path=Path(file_name),
        full_text=summary,
        text_source=TextSource.PDF_TEXT,
    )
    assert trace.current_value == expected_group


def test_dossier_group_insufficient_evidence_returns_none() -> None:
    trace = classify_dossier_group(
        summary_text="Trao đổi công tác hành chính thông thường",
        doc_type="Công văn",
        file_path=Path("doc001.pdf"),
        full_text="Kính chuyển đơn vị nghiên cứu theo chức năng.",
        text_source=TextSource.PDF_TEXT,
    )
    assert trace.current_value is None
    assert trace.extraction_rule == "insufficient_dossier_evidence"


def test_confidence_thresholds_and_fuzzy_tiers() -> None:
    scorer = ConfidenceScorer(ConfidenceConfig())

    assert scorer.evaluate_fuzzy_tier(96.0) == FuzzyMatchTier.STRONG
    assert scorer.evaluate_fuzzy_tier(95.0) == FuzzyMatchTier.STRONG
    assert scorer.evaluate_fuzzy_tier(89.0) == FuzzyMatchTier.SUGGESTION_REVIEW
    assert scorer.evaluate_fuzzy_tier(85.0) == FuzzyMatchTier.SUGGESTION_REVIEW
    assert scorer.evaluate_fuzzy_tier(84.9) == FuzzyMatchTier.REJECTED

    assert scorer.classify_confidence(0.92) == ReviewStatus.AUTO_VERIFIED
    assert scorer.classify_confidence(0.89) == ReviewStatus.NEEDS_REVIEW
    assert scorer.classify_confidence(0.75) == ReviewStatus.NEEDS_REVIEW
    assert scorer.classify_confidence(0.74) == ReviewStatus.REVIEW_REQUIRED
    assert (
        scorer.classify_confidence(0.95, has_blocking_warning=True)
        == ReviewStatus.REVIEW_REQUIRED
    )
    assert (
        scorer.classify_confidence(0.95, has_soft_warning=True)
        == ReviewStatus.NEEDS_REVIEW
    )
