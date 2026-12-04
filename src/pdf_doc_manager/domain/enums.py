"""Domain enumerations for PDF Document Manager."""

from __future__ import annotations

from enum import Enum


class FileSyncState(str, Enum):
    """Synchronization and accessibility state of a PDF file on disk / Google Drive."""

    READY = "READY"
    SYNCING = "SYNCING"
    ONLINE_ONLY = "ONLINE_ONLY"
    LOCKED = "LOCKED"
    ERROR = "ERROR"
    MISSING = "MISSING"


class PdfType(str, Enum):
    """Classification of a PDF document's internal content type."""

    UNKNOWN = "UNKNOWN"
    TEXT = "TEXT"
    SCANNED = "SCANNED"
    HYBRID = "HYBRID"
    ENCRYPTED = "ENCRYPTED"
    CORRUPTED = "CORRUPTED"


class TextQualityStatus(str, Enum):
    """Quality classification for native text extracted from a PDF."""

    GOOD = "GOOD"
    LOW_TEXT = "LOW_TEXT"
    EMPTY = "EMPTY"
    IMAGE_ONLY_SUSPECTED = "IMAGE_ONLY_SUSPECTED"
    ENCODING_ERROR = "ENCODING_ERROR"
    ABNORMAL_CHARACTERS = "ABNORMAL_CHARACTERS"
    UNKNOWN = "UNKNOWN"


class PageOcrDecision(str, Enum):
    """Decision whether a PDF page requires OCR processing."""

    OCR_NOT_REQUIRED = "OCR_NOT_REQUIRED"
    OCR_REQUIRED = "OCR_REQUIRED"


class OcrMode(str, Enum):
    """Configurable OCR execution strategy."""

    AUTO = "AUTO"
    SCANNED_ONLY = "SCANNED_ONLY"
    LOW_QUALITY_ONLY = "LOW_QUALITY_ONLY"
    FORCE_ALL = "FORCE_ALL"


class OcrStatus(str, Enum):
    """Execution status of an OCR engine call or page OCR run."""

    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    CACHE_HIT = "CACHE_HIT"
    ENGINE_UNAVAILABLE = "ENGINE_UNAVAILABLE"
    CANCELLED = "CANCELLED"


class OcrQualityStatus(str, Enum):
    """Quality classification of OCR output text."""

    GOOD = "GOOD"
    ACCEPTABLE = "ACCEPTABLE"
    LOW_QUALITY = "LOW_QUALITY"
    FAILED = "FAILED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class ReviewStatus(str, Enum):
    """Verification state for extracted document metadata."""

    AUTO_VERIFIED = "AUTO_VERIFIED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    HUMAN_VERIFIED = "HUMAN_VERIFIED"
    IGNORED = "IGNORED"
    SKIPPED_NON_TEXT = "SKIPPED_NON_TEXT"
    ERROR = "ERROR"


class TextSource(str, Enum):
    """Origin of text used to extract a field or page."""

    PDF_TEXT = "PDF_TEXT"
    OCR = "OCR"
    HYBRID = "HYBRID"
    MANUAL = "MANUAL"
    AI_VISION = "AI_VISION"
    UNKNOWN = "UNKNOWN"


class ExtractionMethod(str, Enum):
    """Extraction technique that produced a metadata value."""

    LAYOUT_ZONE = "LAYOUT_ZONE"
    REGEX = "REGEX"
    DICTIONARY = "DICTIONARY"
    PATH_RULE = "PATH_RULE"
    HEURISTIC = "HEURISTIC"
    MANUAL = "MANUAL"
    AI_VISION = "AI_VISION"
    UNKNOWN = "UNKNOWN"


class AuditActionType(str, Enum):
    """Action recorded in the field/document audit history."""

    EXTRACT = "EXTRACT"
    EDIT = "EDIT"
    LOCK = "LOCK"
    UNLOCK = "UNLOCK"
    RESTORE_ORIGINAL = "RESTORE_ORIGINAL"
    VERIFY = "VERIFY"


class ScanJobStatus(str, Enum):
    """Lifecycle status of a folder scan job."""

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class ScanItemAction(str, Enum):
    """Outcome action recorded for each file processed during a scan job."""

    SKIPPED = "SKIPPED"
    INSERTED = "INSERTED"
    UPDATED = "UPDATED"
    MOVED = "MOVED"
    DUPLICATED = "DUPLICATED"
    ONLINE_ONLY = "ONLINE_ONLY"
    SYNCING = "SYNCING"
    LOCKED = "LOCKED"
    MISSING = "MISSING"
    FAILED = "FAILED"


class WarningCode(str, Enum):
    """Validation and quality warning codes for review triage."""

    MISSING_DOC_NUMBER = "MISSING_DOC_NUMBER"
    MISSING_OR_INVALID_DATE = "MISSING_OR_INVALID_DATE"
    DATE_NUMBER_YEAR_MISMATCH = "DATE_NUMBER_YEAR_MISMATCH"
    MISSING_SUMMARY = "MISSING_SUMMARY"
    LOW_RECIPIENTS_CONFIDENCE = "LOW_RECIPIENTS_CONFIDENCE"
    DUPLICATE_DOC_NUMBER = "DUPLICATE_DOC_NUMBER"
    DUPLICATE_CONTENT = "DUPLICATE_CONTENT"
    LOW_OCR_QUALITY = "LOW_OCR_QUALITY"
    MULTI_DOCUMENT_PDF = "MULTI_DOCUMENT_PDF"
    ENCRYPTED_PDF = "ENCRYPTED_PDF"
    CORRUPTED_PDF = "CORRUPTED_PDF"
    ONLINE_ONLY_SKIPPED = "ONLINE_ONLY_SKIPPED"
    DOC_TYPE_CONFLICT = "DOC_TYPE_CONFLICT"
    PROJECT_CONFLICT = "PROJECT_CONFLICT"
    FUTURE_DATE_WARNING = "FUTURE_DATE_WARNING"
    RECIPIENTS_END_UNCERTAIN = "RECIPIENTS_END_UNCERTAIN"
    TEXT_SOURCE_CONFLICT = "TEXT_SOURCE_CONFLICT"
    MAIN_DOCUMENT_BOUNDARY_UNCERTAIN = "MAIN_DOCUMENT_BOUNDARY_UNCERTAIN"
    DOC_NUMBER_CONFLICT = "DOC_NUMBER_CONFLICT"
    ISSUE_DATE_CONFLICT = "ISSUE_DATE_CONFLICT"
    NON_ADMINISTRATIVE_PDF = "NON_ADMINISTRATIVE_PDF"
