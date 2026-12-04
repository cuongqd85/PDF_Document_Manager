"""Deterministic OCR page cache keyed by SHA-256, page, engine version, and config."""

from __future__ import annotations

import hashlib
import json

from pdf_doc_manager.domain.interfaces import IOcrRepository
from pdf_doc_manager.domain.models import (
    BoundingBox,
    OcrCacheEntry,
    OcrPageResult,
    OcrQualityReport,
    PageTextBlock,
)


def compute_ocr_cache_key(
    *,
    file_sha256: str,
    page_number: int,
    engine: str,
    engine_version: str,
    language: str,
    dpi: int,
    preprocessing_signature: str,
    ocr_config_signature: str,
) -> str:
    """Compute a stable SHA-256 cache key isolating content, engine, and config changes."""
    payload = "|".join(
        [
            file_sha256,
            str(page_number),
            engine,
            engine_version,
            language,
            str(dpi),
            preprocessing_signature,
            ocr_config_signature,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def serialize_blocks(blocks: list[PageTextBlock]) -> str:
    payload = [
        {
            "text": b.text,
            "confidence": b.confidence,
            "bbox": b.bbox.to_dict() if b.bbox is not None else None,
        }
        for b in blocks
    ]
    return json.dumps(payload, ensure_ascii=False)


def deserialize_blocks(blocks_json: str) -> list[PageTextBlock]:
    if not blocks_json:
        return []
    raw = json.loads(blocks_json)
    blocks: list[PageTextBlock] = []
    for item in raw:
        bbox_raw = item.get("bbox")
        bbox = None
        if isinstance(bbox_raw, dict):
            bbox = BoundingBox(
                x0=float(bbox_raw["x0"]),
                y0=float(bbox_raw["y0"]),
                x1=float(bbox_raw["x1"]),
                y1=float(bbox_raw["y1"]),
                page_width=bbox_raw.get("page_width"),
                page_height=bbox_raw.get("page_height"),
            )
        blocks.append(
            PageTextBlock(
                text=str(item.get("text", "")),
                bbox=bbox,
                confidence=float(item.get("confidence", 0.0)),
            )
        )
    return blocks


class OcrCacheManager:
    """Manages reading, writing, and invalidating OCR page results outside source PDF folders."""

    def __init__(self, ocr_repo: IOcrRepository) -> None:
        self.ocr_repo = ocr_repo

    def get(
        self,
        *,
        file_sha256: str,
        page_number: int,
        engine: str,
        engine_version: str,
        language: str,
        dpi: int,
        preprocessing_signature: str,
        ocr_config_signature: str,
    ) -> OcrCacheEntry | None:
        if not file_sha256:
            return None
        key = compute_ocr_cache_key(
            file_sha256=file_sha256,
            page_number=page_number,
            engine=engine,
            engine_version=engine_version,
            language=language,
            dpi=dpi,
            preprocessing_signature=preprocessing_signature,
            ocr_config_signature=ocr_config_signature,
        )
        return self.ocr_repo.get_cache(key)

    def find_before_render(
        self,
        *,
        file_sha256: str,
        page_number: int,
        engine: str,
        engine_version: str,
        language: str,
        dpi: int,
        ocr_config_signature: str,
        profile_prefixes: tuple[str, ...] | None = None,
    ) -> OcrCacheEntry | None:
        """Check valid ocr_cache before rendering PDF or running OpenCV preprocessing."""
        if not file_sha256:
            return None
        find_fn = getattr(self.ocr_repo, "find_cache_entry", None)
        if not callable(find_fn):
            return None
        return find_fn(
            file_sha256=file_sha256,
            page_number=page_number,
            engine=engine,
            engine_version=engine_version,
            language=language,
            dpi=dpi,
            ocr_config_signature=ocr_config_signature,
            profile_prefixes=profile_prefixes,
        )

    def put(
        self,
        *,
        file_sha256: str,
        page_number: int,
        ocr_result: OcrPageResult,
        dpi: int,
        preprocessing_signature: str,
        ocr_config_signature: str,
        quality: OcrQualityReport,
    ) -> OcrCacheEntry | None:
        if not file_sha256:
            return None
        key = compute_ocr_cache_key(
            file_sha256=file_sha256,
            page_number=page_number,
            engine=ocr_result.engine_name,
            engine_version=ocr_result.engine_version,
            language=ocr_result.language,
            dpi=dpi,
            preprocessing_signature=preprocessing_signature,
            ocr_config_signature=ocr_config_signature,
        )
        entry = OcrCacheEntry(
            cache_key=key,
            file_sha256=file_sha256,
            page_number=page_number,
            engine=ocr_result.engine_name,
            engine_version=ocr_result.engine_version,
            language=ocr_result.language,
            dpi=dpi,
            preprocessing_signature=preprocessing_signature,
            ocr_config_signature=ocr_config_signature,
            ocr_text=ocr_result.text,
            mean_confidence=ocr_result.mean_confidence,
            blocks_json=serialize_blocks(ocr_result.blocks),
            quality_status=quality.status.value,
            quality_score=quality.score,
        )
        self.ocr_repo.put_cache(entry)
        return entry

    def clear(self, *, file_sha256: str | None = None) -> int:
        return self.ocr_repo.clear_cache(file_sha256=file_sha256)
