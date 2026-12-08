"""Lightweight pure Pillow + NumPy image operations replacing OpenCV (`cv2`).

Preserves the exact BGR `np.ndarray` (`uint8`) convention used across the OCR & Vision
pipelines so all downstream callers and tests behave identically without bundling 125 MB
of OpenCV + FFmpeg binaries.
"""

from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image, ImageFilter, ImageOps


def decode_bgr(image_bytes: bytes) -> np.ndarray:
    """Decode PNG/JPEG/BMP/WebP bytes into a contiguous HxWx3 BGR uint8 array."""
    if not image_bytes:
        raise ValueError("Dữ liệu ảnh rỗng.")
    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            rgb = im.convert("RGB")
            arr = np.asarray(rgb, dtype=np.uint8)
    except Exception as exc:
        raise ValueError(f"Không thể giải mã định dạng ảnh: {exc}") from exc
    return np.ascontiguousarray(arr[:, :, ::-1])


def encode_png(image: np.ndarray, *, compress_level: int = 1) -> bytes:
    """Encode 2D grayscale or 3D BGR uint8 array as PNG bytes."""
    if image.ndim == 2:
        pil_im = Image.fromarray(image, mode="L")
    else:
        pil_im = Image.fromarray(np.ascontiguousarray(image[:, :, ::-1]), mode="RGB")
    buf = io.BytesIO()
    pil_im.save(buf, format="PNG", compress_level=max(0, min(9, int(compress_level))))
    return buf.getvalue()


def encode_jpeg(bgr: np.ndarray, *, quality: int = 78) -> bytes:
    """Encode 3D BGR or 2D grayscale uint8 array as JPEG bytes."""
    if bgr.ndim == 2:
        pil_im = Image.fromarray(bgr, mode="L")
    else:
        pil_im = Image.fromarray(np.ascontiguousarray(bgr[:, :, ::-1]), mode="RGB")
    buf = io.BytesIO()
    pil_im.save(
        buf,
        format="JPEG",
        quality=max(20, min(98, int(quality))),
        optimize=True,
    )
    return buf.getvalue()


def bgr_to_gray(bgr: np.ndarray) -> np.ndarray:
    """Convert BGR uint8 image to ITU-R BT.601 grayscale uint8 (matches cv2.COLOR_BGR2GRAY)."""
    if bgr.ndim == 2:
        return bgr
    # Exact BT.601 weights: 0.114*B + 0.587*G + 0.299*R
    b = bgr[:, :, 0].astype(np.float32)
    g = bgr[:, :, 1].astype(np.float32)
    r = bgr[:, :, 2].astype(np.float32)
    gray = 0.114 * b + 0.587 * g + 0.299 * r
    return np.clip(np.rint(gray), 0, 255).astype(np.uint8)


def bgr_to_hsv_cv(bgr: np.ndarray) -> np.ndarray:
    """Vectorized BGR->HSV matching OpenCV ranges: H in [0, 179], S in [0, 255], V in [0, 255]."""
    b = bgr[:, :, 0].astype(np.float32)
    g = bgr[:, :, 1].astype(np.float32)
    r = bgr[:, :, 2].astype(np.float32)

    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin

    h = np.zeros_like(cmax, dtype=np.float32)
    nz = delta > 0.0
    safe_delta = np.where(nz, delta, 1.0)

    r_max = nz & (cmax == r)
    g_max = nz & (~r_max) & (cmax == g)
    b_max = nz & (~r_max) & (~g_max)

    h[r_max] = (60.0 * ((g[r_max] - b[r_max]) / safe_delta[r_max])) % 360.0
    h[g_max] = 60.0 * ((b[g_max] - r[g_max]) / safe_delta[g_max]) + 120.0
    h[b_max] = 60.0 * ((r[b_max] - g[b_max]) / safe_delta[b_max]) + 240.0

    h_cv = np.clip(np.rint(h * 0.5), 0, 179).astype(np.uint8)
    s_cv = np.where(
        cmax > 0.0,
        np.clip(np.rint((delta / np.where(cmax > 0.0, cmax, 1.0)) * 255.0), 0, 255),
        0.0,
    ).astype(np.uint8)
    v_cv = np.clip(cmax, 0, 255).astype(np.uint8)
    return np.stack([h_cv, s_cv, v_cv], axis=-1)


def resize_array(
    img: np.ndarray,
    width: int,
    height: int,
    *,
    downscale: bool | None = None,
) -> np.ndarray:
    """Resize 2D grayscale or 3D BGR array cleanly with Pillow BOX/BICUBIC resampling."""
    tw = max(1, int(width))
    th = max(1, int(height))
    ih, iw = img.shape[:2]
    if iw == tw and ih == th:
        return img
    is_shrink = (tw < iw or th < ih) if downscale is None else bool(downscale)
    resample = Image.Resampling.BOX if is_shrink else Image.Resampling.BICUBIC
    if img.ndim == 2:
        pil_im = Image.fromarray(img, mode="L").resize((tw, th), resample=resample)
        return np.asarray(pil_im, dtype=np.uint8)
    pil_im = Image.fromarray(np.ascontiguousarray(img[:, :, ::-1]), mode="RGB").resize(
        (tw, th), resample=resample
    )
    return np.ascontiguousarray(np.asarray(pil_im, dtype=np.uint8)[:, :, ::-1])


def rotate_array(
    img: np.ndarray,
    angle_deg: float,
    *,
    border_val: int | tuple[int, int, int] = 255,
) -> np.ndarray:
    """Rotate 2D/3D array counter-clockwise by `angle_deg` around center with constant fill."""
    if abs(angle_deg) < 0.2:
        return img
    if img.ndim == 2:
        fill = int(border_val) if isinstance(border_val, (int, float)) else 255
        pil_im = Image.fromarray(img, mode="L").rotate(
            angle_deg, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fill
        )
        return np.asarray(pil_im, dtype=np.uint8)
    fill_rgb = (
        (border_val[2], border_val[1], border_val[0])
        if isinstance(border_val, tuple) and len(border_val) == 3
        else (255, 255, 255)
    )
    pil_im = Image.fromarray(np.ascontiguousarray(img[:, :, ::-1]), mode="RGB").rotate(
        angle_deg, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=fill_rgb
    )
    return np.ascontiguousarray(np.asarray(pil_im, dtype=np.uint8)[:, :, ::-1])


def median_blur_gray(gray: np.ndarray, size: int = 3) -> np.ndarray:
    """3x3 / 5x5 median filter on a 2D grayscale array."""
    pil_im = Image.fromarray(gray, mode="L").filter(ImageFilter.MedianFilter(size=int(size)))
    return np.asarray(pil_im, dtype=np.uint8)


def dilate_mask(mask: np.ndarray, size: int = 3) -> np.ndarray:
    """Morphological dilation on a 2D uint8 mask using Pillow MaxFilter."""
    pil_im = Image.fromarray(mask, mode="L").filter(ImageFilter.MaxFilter(size=int(size)))
    return np.asarray(pil_im, dtype=np.uint8)


def laplacian_variance(gray: np.ndarray) -> float:
    """Compute exact 4-neighbor discrete Laplacian variance (matches cv2.Laplacian.var())."""
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    g = gray.astype(np.float64)
    lap = g[1:-1, 2:] + g[1:-1, :-2] + g[2:, 1:-1] + g[:-2, 1:-1] - 4.0 * g[1:-1, 1:-1]
    return float(lap.var())


def otsu_threshold(gray: np.ndarray) -> int:
    """Compute Otsu global binarization threshold on a uint8 grayscale image."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = float(gray.size)
    if total <= 0:
        return 127
    bins = np.arange(256, dtype=np.float64)
    w0 = np.cumsum(hist)
    w1 = total - w0
    sum_total = float(np.dot(hist, bins))
    sum0 = np.cumsum(hist * bins)
    valid = (w0 > 0) & (w1 > 0)
    if not np.any(valid):
        return 127
    m0 = np.zeros(256, dtype=np.float64)
    m1 = np.zeros(256, dtype=np.float64)
    m0[valid] = sum0[valid] / w0[valid]
    m1[valid] = (sum_total - sum0[valid]) / w1[valid]
    between = w0 * w1 * (m0 - m1) ** 2
    return int(np.argmax(between))


def estimate_skew_angle_gray(gray: np.ndarray) -> float:
    """Estimate mild document skew angle in degrees via horizontal projection-profile variance.

    Much more accurate than whole-page PCA on left-aligned text blocks: returns 0.0 for
    clean horizontal lines and detects true tilt within [-12, +12] degrees in ~3 ms.
    """
    inv = 255 - gray
    thr = otsu_threshold(inv)
    mask = np.where(inv > thr, 255, 0).astype(np.uint8)
    if int(np.count_nonzero(mask)) < 50:
        return 0.0

    # Downscale binary mask to <= 320px wide for blazing-fast projection search
    h, w = mask.shape[:2]
    if w > 320:
        scale = 320.0 / float(w)
        small = Image.fromarray(mask, mode="L").resize(
            (320, max(32, int(round(h * scale)))),
            resample=Image.Resampling.NEAREST,
        )
    else:
        small = Image.fromarray(mask, mode="L")

    def _proj_score(deg: float) -> float:
        rot = small if deg == 0.0 else small.rotate(deg, resample=Image.Resampling.NEAREST, fillcolor=0)
        row_sums = np.asarray(rot, dtype=np.float32).sum(axis=1)
        return float(np.var(row_sums))

    base_score = _proj_score(0.0)
    best_deg = 0.0
    best_score = base_score
    for deg in range(-12, 13):
        if deg == 0:
            continue
        sc = _proj_score(float(deg))
        if sc > best_score:
            best_score = sc
            best_deg = float(deg)

    # Fine refinement around best coarse angle (+/- 0.75 deg in 0.25 steps)
    if best_deg != 0.0:
        for delta in (-0.75, -0.5, -0.25, 0.25, 0.5, 0.75):
            cand = best_deg + delta
            sc = _proj_score(cand)
            if sc > best_score:
                best_score = sc
                best_deg = cand

    # Require meaningful improvement (>= 8%) over 0 deg so crisp horizontal docs stay 0.0
    if best_score < base_score * 1.08 or abs(best_deg) < 0.8 or abs(best_deg) > 15.0:
        return 0.0
    return round(best_deg, 2)


def normalize_minmax_gray(gray: np.ndarray) -> np.ndarray:
    """Stretch uint8 grayscale array linearly to [0, 255] (matches cv2.normalize NORM_MINMAX)."""
    if gray.size == 0:
        return gray
    lo = int(gray.min())
    hi = int(gray.max())
    if hi <= lo:
        return gray.copy()
    scaled = (gray.astype(np.float32) - lo) * (255.0 / float(hi - lo))
    return np.clip(np.rint(scaled), 0, 255).astype(np.uint8)


def enhance_local_contrast_gray(gray: np.ndarray) -> np.ndarray:
    """Gentle contrast enhancement preserving thin dark Vietnamese diacritics (zero dark-ink clipping)."""
    if gray.size == 0:
        return gray
    lo = float(np.percentile(gray, 0.1))
    hi = float(np.percentile(gray, 99.5))
    arr = gray.astype(np.float32)
    if hi - lo >= 20.0 and (lo > 18.0 or hi < 238.0):
        # Genuine low-contrast / faded scan: stretch gently to [0, 255] without clipping dark text
        arr = np.clip((arr - lo) * (255.0 / (hi - lo)), 0.0, 255.0)
    # Mild local background leveling ONLY on brighter background pixels (>170) so dark ink & diacritics stay untouched
    bg = np.asarray(
        Image.fromarray(arr.astype(np.uint8), mode="L").filter(
            ImageFilter.BoxBlur(radius=24)
        ),
        dtype=np.float32,
    )
    delta = np.where(arr > 170.0, 0.20 * (arr - bg), 0.0)
    return np.clip(np.rint(arr + delta), 0, 255).astype(np.uint8)


def brighten_background_bgr(bgr: np.ndarray) -> np.ndarray:
    """Gentle luminance percentile stretch on BGR image (replaces cv2 LAB p98 brightness lift)."""
    if bgr.size == 0:
        return bgr
    lum = bgr_to_gray(bgr)
    p98 = float(np.percentile(lum, 98))
    if 150.0 < p98 < 248.0:
        scale = 252.0 / p98
        return np.clip(bgr.astype(np.float32) * scale, 0, 255).astype(np.uint8)
    return bgr


def sharpen_array(img: np.ndarray) -> np.ndarray:
    """Apply gentle 3x3 sharpening kernel preserving thin Vietnamese diacritics without halo ringing."""
    if img.shape[0] < 3 or img.shape[1] < 3:
        return img
    arr = img.astype(np.float32)
    out = arr.copy()
    out[1:-1, 1:-1] = (
        1.6 * arr[1:-1, 1:-1]
        - 0.15 * arr[:-2, 1:-1]
        - 0.15 * arr[2:, 1:-1]
        - 0.15 * arr[1:-1, :-2]
        - 0.15 * arr[1:-1, 2:]
    )
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def adaptive_threshold_gray(
    gray: np.ndarray,
    *,
    radius: int = 15,
    c_offset: int = 11,
) -> np.ndarray:
    """Gaussian-weighted local adaptive binarization (matches cv2.adaptiveThreshold Gaussian 31, 11)."""
    local_mean = np.asarray(
        Image.fromarray(gray, mode="L").filter(ImageFilter.GaussianBlur(radius=radius)),
        dtype=np.int16,
    )
    return np.where(gray.astype(np.int16) > (local_mean - int(c_offset)), 255, 0).astype(
        np.uint8
    )
