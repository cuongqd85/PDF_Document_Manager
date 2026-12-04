"""Unit tests for OcrCacheManager key isolation and invalidation."""

from __future__ import annotations

from pdf_doc_manager.domain.enums import OcrQualityStatus, OcrStatus
from pdf_doc_manager.domain.models import OcrPageResult, OcrQualityReport
from pdf_doc_manager.infrastructure.db.connection import DatabaseManager
from pdf_doc_manager.infrastructure.db.repositories import OcrRepository
from pdf_doc_manager.infrastructure.ocr.cache import OcrCacheManager


def test_ocr_cache_hit_miss_and_invalidation(
    initialized_db: DatabaseManager,
) -> None:
    repo = OcrRepository(initialized_db)
    cache = OcrCacheManager(repo)

    res = OcrPageResult(
        page_number=1,
        text="Quyết định số 125/QĐ-UBND",
        mean_confidence=0.91,
        engine_name="tesseract",
        engine_version="5.4.0",
        language="vie+eng",
        status=OcrStatus.SUCCESS,
    )
    q_rep = OcrQualityReport(
        status=OcrQualityStatus.GOOD,
        char_count=25,
        non_whitespace_char_count=21,
        word_count=4,
        vietnamese_char_ratio=0.1,
        alphanumeric_ratio=0.8,
        abnormal_char_ratio=0.0,
        invalid_char_ratio=0.0,
        mean_confidence=0.91,
        score=0.9,
        needs_retry=False,
    )

    cache.put(
        file_sha256="sha_v1",
        page_number=1,
        ocr_result=res,
        dpi=300,
        preprocessing_signature="prep_v1",
        ocr_config_signature="cfg_v1",
        quality=q_rep,
    )

    # Exact match -> cache hit
    hit = cache.get(
        file_sha256="sha_v1",
        page_number=1,
        engine="tesseract",
        engine_version="5.4.0",
        language="vie+eng",
        dpi=300,
        preprocessing_signature="prep_v1",
        ocr_config_signature="cfg_v1",
    )
    assert hit is not None
    assert hit.ocr_text == "Quyết định số 125/QĐ-UBND"

    # File changed (new sha256) -> cache miss
    assert (
        cache.get(
            file_sha256="sha_v2",
            page_number=1,
            engine="tesseract",
            engine_version="5.4.0",
            language="vie+eng",
            dpi=300,
            preprocessing_signature="prep_v1",
            ocr_config_signature="cfg_v1",
        )
        is None
    )

    # Config / DPI changed -> cache miss
    assert (
        cache.get(
            file_sha256="sha_v1",
            page_number=1,
            engine="tesseract",
            engine_version="5.4.0",
            language="vie+eng",
            dpi=400,
            preprocessing_signature="prep_v1",
            ocr_config_signature="cfg_v1",
        )
        is None
    )

    # Engine version changed -> cache miss
    assert (
        cache.get(
            file_sha256="sha_v1",
            page_number=1,
            engine="tesseract",
            engine_version="5.5.0",
            language="vie+eng",
            dpi=300,
            preprocessing_signature="prep_v1",
            ocr_config_signature="cfg_v1",
        )
        is None
    )

    removed = cache.clear(file_sha256="sha_v1")
    assert removed == 1
