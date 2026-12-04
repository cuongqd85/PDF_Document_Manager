"""Factory for creating pluggable IOcrEngine implementations."""

from __future__ import annotations

from pdf_doc_manager.config import OcrConfig
from pdf_doc_manager.domain.interfaces import IOcrEngine


class OcrEngineFactory:
    """Factory creating offline IOcrEngine instances lazily from OcrConfig."""

    @staticmethod
    def create(config: OcrConfig | None = None) -> IOcrEngine:
        cfg = config or OcrConfig()
        normalized = cfg.engine.strip().lower()
        if normalized == "auto":
            from pdf_doc_manager.infrastructure.ocr.winrt_engine import (
                create_auto_ocr_engine,
            )

            return create_auto_ocr_engine(cfg)
        if normalized == "winrt":
            from pdf_doc_manager.infrastructure.ocr.winrt_engine import (
                create_winrt_ocr_engine,
            )

            return create_winrt_ocr_engine(cfg)
        if normalized == "tesseract":
            from pdf_doc_manager.infrastructure.ocr.tesseract_engine import (
                create_default_tesseract_engine,
            )

            return create_default_tesseract_engine(cfg)
        raise ValueError(
            f"OCR engine '{cfg.engine}' chưa được hỗ trợ. "
            "Engine khả dụng: 'auto', 'winrt', 'tesseract'."
        )
