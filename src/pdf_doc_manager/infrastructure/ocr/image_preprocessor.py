"""Fast composite Header (35%) + Footer (28%) 140-DPI JPEG builder and OCR ImagePreprocessor re-exports."""

from __future__ import annotations

import cv2
import numpy as np

from pdf_doc_manager.infrastructure.ocr.preprocessor import (
    DEFAULT_MAX_DIMENSION,
    ImageDiagnostics,
    ImagePreprocessor,
)

DEFAULT_AI_RENDER_DPI = 140
DEFAULT_AI_HEADER_RATIO = 0.35
DEFAULT_AI_FOOTER_RATIO = 0.28
DEFAULT_AI_MAX_WIDTH_PX = 1280
DEFAULT_AI_JPEG_QUALITY = 78


def fit_bgr_to_width(img: np.ndarray, width: int) -> np.ndarray:
    """Resize BGR strip proportionally to `width` using area decimation when shrinking."""
    ih, iw = img.shape[:2]
    if iw == width:
        return img
    new_h = max(1, int(round(ih * (width / max(1, iw)))))
    interp = cv2.INTER_AREA if iw > width else cv2.INTER_CUBIC
    return cv2.resize(img, (width, new_h), interpolation=interp)


def compose_header_footer_jpeg(
    header_crop: np.ndarray,
    footer_crop: np.ndarray,
    *,
    max_width_px: int = DEFAULT_AI_MAX_WIDTH_PX,
    jpeg_quality: int = DEFAULT_AI_JPEG_QUALITY,
) -> bytes:
    """Vertically stack cropped Header (35%) + Footer (28%) strips into a compact JPEG (78% quality)."""
    target_w = min(
        max(int(header_crop.shape[1]), int(footer_crop.shape[1])),
        max(400, int(max_width_px)),
    )
    top_fit = fit_bgr_to_width(header_crop, target_w)
    bot_fit = fit_bgr_to_width(footer_crop, target_w)
    divider = np.full((6, target_w, 3), 40, dtype=np.uint8)
    stacked = np.vstack([top_fit, divider, bot_fit])

    q = max(30, min(100, int(jpeg_quality)))
    ok, enc = cv2.imencode(".jpg", stacked, [cv2.IMWRITE_JPEG_QUALITY, q])
    if not ok:
        raise RuntimeError("Không nén được ảnh ghép Header+Footer sang JPEG.")
    return enc.tobytes()


__all__ = [
    "DEFAULT_AI_FOOTER_RATIO",
    "DEFAULT_AI_HEADER_RATIO",
    "DEFAULT_AI_JPEG_QUALITY",
    "DEFAULT_AI_MAX_WIDTH_PX",
    "DEFAULT_AI_RENDER_DPI",
    "DEFAULT_MAX_DIMENSION",
    "ImageDiagnostics",
    "ImagePreprocessor",
    "compose_header_footer_jpeg",
    "fit_bgr_to_width",
]
