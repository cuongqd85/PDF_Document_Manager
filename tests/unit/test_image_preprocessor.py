"""Unit tests for adaptive OpenCV ImagePreprocessor."""

from __future__ import annotations

import cv2
import numpy as np

from pdf_doc_manager.infrastructure.ocr.preprocessor import ImagePreprocessor
from tests.fixtures.ocr_fixtures import (
    create_clean_document_image_bytes,
    create_noisy_blurry_skewed_image_bytes,
)


def test_clean_image_selects_light_profile_preserving_sharpness() -> None:
    clean_png = create_clean_document_image_bytes()
    prep = ImagePreprocessor()

    diag = prep.diagnose(clean_png)
    assert diag.width == 1240
    assert diag.has_red_stamp is False

    out_png, profile = prep.preprocess(clean_png)
    assert out_png.startswith(b"\x89PNG")
    assert profile.name == "light"
    assert profile.threshold_mode == "none"


def test_degraded_red_stamp_skewed_low_res_image_selects_adaptive_steps() -> None:
    degraded_png = create_noisy_blurry_skewed_image_bytes(
        skew_deg=3.5,
        add_red_stamp=True,
        low_res=True,
    )
    prep = ImagePreprocessor(enable_red_stamp_suppression=True, min_upscale_width=1200)

    diag = prep.diagnose(degraded_png)
    assert diag.is_low_resolution is True
    assert diag.has_red_stamp is True

    out_png, profile = prep.preprocess(degraded_png)
    assert out_png.startswith(b"\x89PNG")
    assert profile.red_stamp_suppression is True
    assert profile.upscale_factor > 1.0

    # Verify upscaled dimensions are larger than original 620x380
    out_arr = np.frombuffer(out_png, dtype=np.uint8)
    decoded = cv2.imdecode(out_arr, cv2.IMREAD_UNCHANGED)
    assert decoded is not None
    assert decoded.shape[1] > 620


def test_red_stamp_suppression_preserves_dark_text_pixels() -> None:
    # Build synthetic image: black text horizontal bar crossed by red vertical stamp bar
    bgr = np.full((200, 300, 3), 255, dtype=np.uint8)
    bgr[90:105, 40:260] = (15, 15, 15)  # Black text stroke
    bgr[40:160, 140:155] = (30, 30, 230)  # Bright red stamp
    ok, enc = cv2.imencode(".png", bgr)
    assert ok

    prep = ImagePreprocessor(enable_red_stamp_suppression=True, min_upscale_width=200)
    out_png, profile = prep.preprocess(enc.tobytes(), override_profile="red_stamp")
    assert profile.red_stamp_suppression is True

    out_gray = cv2.imdecode(np.frombuffer(out_png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    assert out_gray is not None
    # Red-only region should be suppressed toward white (>200), while dark stroke remains dark (<80)
    assert float(np.mean(out_gray[50:70, 142:152])) > 200.0
    assert float(np.mean(out_gray[92:102, 60:100])) < 80.0


def test_max_image_pixels_limit_prevents_memory_spike() -> None:
    # 2000 x 1500 = 3,000,000 pixels, set cap to 1,200,000
    large_png = create_clean_document_image_bytes(width=2000, height=1500)
    prep = ImagePreprocessor(max_image_pixels=1_200_000)

    out_png, _ = prep.preprocess(large_png)
    out_img = cv2.imdecode(np.frombuffer(out_png, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    assert out_img is not None
    assert out_img.shape[0] * out_img.shape[1] <= 1_250_000
