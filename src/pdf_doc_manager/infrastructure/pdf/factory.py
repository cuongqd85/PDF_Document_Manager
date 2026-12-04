"""Factory for creating pluggable IPdfEngine implementations."""

from __future__ import annotations

from pdf_doc_manager.constants import DEFAULT_PDF_ENGINE
from pdf_doc_manager.domain.interfaces import IPdfEngine


def create_pdf_engine(engine_name: str = DEFAULT_PDF_ENGINE) -> IPdfEngine:
    """Instantiate an IPdfEngine implementation lazily by configured name."""
    normalized = (engine_name or DEFAULT_PDF_ENGINE).strip().lower()
    if normalized == "pypdfium2":
        from pdf_doc_manager.infrastructure.pdf.pypdfium2_engine import Pypdfium2Engine

        return Pypdfium2Engine()
    raise ValueError(
        f"PDF engine '{engine_name}' chưa được hỗ trợ hoặc chưa cài đặt. "
        "Engine mặc định khả dụng: 'pypdfium2'."
    )
