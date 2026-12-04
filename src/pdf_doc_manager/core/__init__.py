"""Core application utilities (GitHub auto-updater & safe user-data storage migration)."""

from __future__ import annotations

from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    ReleaseInfo,
    StorageMigrationResult,
    UpdateApplyResult,
    UpdateCheckResult,
    is_newer_version,
    is_protected_user_data_path,
    migrate_user_data_storage,
    parse_semver,
)

__all__ = [
    "GitHubUpdater",
    "ReleaseInfo",
    "StorageMigrationResult",
    "UpdateApplyResult",
    "UpdateCheckResult",
    "is_newer_version",
    "is_protected_user_data_path",
    "migrate_user_data_storage",
    "parse_semver",
]
