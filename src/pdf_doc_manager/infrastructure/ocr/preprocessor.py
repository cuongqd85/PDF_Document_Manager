"""Adaptive Pillow/NumPy image preprocessing preserving Vietnamese diacritics and stamped text."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from pdf_doc_manager.domain.models import PreprocessingProfile
from pdf_doc_manager.infrastructure.ocr.pil_image_ops import (
    adaptive_threshold_gray,
    bgr_to_gray,
    bgr_to_hsv_cv,
    decode_bgr,
    dilate_mask,
    encode_png,
    enhance_local_contrast_gray,
    estimate_skew_angle_gray,
    laplacian_variance,
    median_blur_gray,
    resize_array,
    rotate_array,
    sharpen_array,
)


DEFAULT_MAX_DIMENSION = 3600


@dataclass(slots=True)
class ImageDiagnostics:
    """Measured visual properties used to choose an appropriate preprocessing profile."""

    width: int
    height: int
    pixel_count: int
    is_low_resolution: bool
    blur_score: float
    is_blurry: bool
    contrast_std: float
    is_low_contrast: bool
    noise_level: float
    is_noisy: bool
    skew_angle_deg: float
    needs_deskew: bool
    red_pixel_ratio: float
    has_red_stamp: bool


class ImagePreprocessor:
    """Configurable, adaptive preprocessor operating entirely in memory."""

    def __init__(
        self,
        *,
        max_image_pixels: int = 25_000_000,
        max_dimension: int = DEFAULT_MAX_DIMENSION,
        enable_red_stamp_suppression: bool = True,
        min_upscale_width: int = 1200,
    ) -> None:
        self.max_image_pixels = max(1_000_000, max_image_pixels)
        self.max_dimension = max(400, int(max_dimension))
        self.enable_red_stamp_suppression = enable_red_stamp_suppression
        self.min_upscale_width = min_upscale_width

    @staticmethod
    def _decode_image(image_bytes: bytes) -> np.ndarray:
        return decode_bgr(image_bytes)

    @staticmethod
    def _encode_png(image: np.ndarray) -> bytes:
        return encode_png(image, compress_level=1)

    @staticmethod
    def _estimate_skew_angle(gray: np.ndarray) -> float:
        """Estimate mild document skew angle in degrees."""
        return estimate_skew_angle_gray(gray)

    @staticmethod
    def _estimate_red_ratio(bgr: np.ndarray) -> float:
        hsv = bgr_to_hsv_cv(bgr)
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        v = hsv[:, :, 2]
        red_mask = ((h <= 10) | (h >= 165)) & (s >= 70) & (v >= 50)
        return float(np.count_nonzero(red_mask)) / max(1, red_mask.size)

    def diagnose_bgr(self, bgr: np.ndarray) -> ImageDiagnostics:
        """Inspect BGR image resolution, blur, contrast, noise, skew, and red stamp presence."""
        height, width = bgr.shape[:2]
        gray = bgr_to_gray(bgr)
        blur_score = laplacian_variance(gray)

        # Downsample large scans purely for fast contrast/noise/skew/red-ratio heuristics
        max_dim = max(height, width)
        if max_dim > 1100:
            scale = 1100.0 / max_dim
            small_bgr = resize_array(
                bgr,
                max(1, int(width * scale)),
                max(1, int(height * scale)),
                downscale=True,
            )
            small_gray = resize_array(
                gray,
                small_bgr.shape[1],
                small_bgr.shape[0],
                downscale=True,
            )
        else:
            small_bgr = bgr
            small_gray = gray

        dynamic_range = float(np.percentile(small_gray, 98) - np.percentile(small_gray, 2))
        median = median_blur_gray(small_gray, 3)
        noise_level = float(
            np.mean(np.abs(small_gray.astype(np.float32) - median.astype(np.float32)))
        )
        skew_angle = self._estimate_skew_angle(small_gray)
        red_ratio = self._estimate_red_ratio(small_bgr)

        return ImageDiagnostics(
            width=width,
            height=height,
            pixel_count=width * height,
            is_low_resolution=width < self.min_upscale_width,
            blur_score=round(blur_score, 2),
            is_blurry=blur_score < 90.0,
            contrast_std=round(dynamic_range, 2),
            is_low_contrast=dynamic_range < 90.0,
            noise_level=round(noise_level, 2),
            is_noisy=noise_level > 6.0,
            skew_angle_deg=skew_angle,
            needs_deskew=abs(skew_angle) >= 0.8,
            red_pixel_ratio=round(red_ratio, 5),
            has_red_stamp=red_ratio >= 0.002,
        )

    def diagnose(self, image_bytes: bytes) -> ImageDiagnostics:
        """Inspect PNG/image bytes resolution, blur, contrast, noise, skew, and red stamp presence."""
        bgr = self._decode_image(image_bytes)
        return self.diagnose_bgr(bgr)

    def select_profile(
        self,
        diag: ImageDiagnostics,
        *,
        override_profile: str | None = None,
    ) -> PreprocessingProfile:
        """Select a tailored preprocessing profile based on page image diagnostics."""
        if override_profile == "none":
            return PreprocessingProfile(name="none", notes=["Giữ nguyên ảnh gốc."])

        if override_profile == "adaptive":
            return PreprocessingProfile(
                name="adaptive",
                grayscale=True,
                upscale_factor=1.5 if diag.is_low_resolution else 1.0,
                red_stamp_suppression=self.enable_red_stamp_suppression and diag.has_red_stamp,
                deskew_angle_deg=diag.skew_angle_deg if diag.needs_deskew else 0.0,
                denoise=diag.is_noisy,
                contrast_enhance=True,
                sharpen=diag.is_blurry,
                threshold_mode="adaptive",
                notes=["Áp dụng chế độ adaptive threshold phục vụ ảnh mờ/tương phản kém."],
            )

        if override_profile == "upscale_sharpen":
            return PreprocessingProfile(
                name="upscale_sharpen",
                grayscale=True,
                upscale_factor=min(2.0, max(1.5, self.min_upscale_width / max(diag.width, 1))),
                red_stamp_suppression=self.enable_red_stamp_suppression and diag.has_red_stamp,
                deskew_angle_deg=diag.skew_angle_deg if diag.needs_deskew else 0.0,
                denoise=diag.is_noisy,
                contrast_enhance=True,
                sharpen=True,
                threshold_mode="none",
                notes=["Phóng đại và tăng nét cho ảnh độ phân giải thấp/mờ."],
            )

        if override_profile == "red_stamp":
            return PreprocessingProfile(
                name="red_stamp",
                grayscale=True,
                upscale_factor=1.5 if diag.is_low_resolution else 1.0,
                red_stamp_suppression=True,
                deskew_angle_deg=diag.skew_angle_deg if diag.needs_deskew else 0.0,
                denoise=diag.is_noisy,
                contrast_enhance=diag.is_low_contrast,
                sharpen=False,
                threshold_mode="none",
                notes=["Khử dấu đỏ chọn lọc để giữ nét chữ và dấu tiếng Việt."],
            )

        if override_profile == "grayscale_contrast":
            return PreprocessingProfile(
                name="grayscale_contrast",
                grayscale=True,
                upscale_factor=1.5 if diag.is_low_resolution else 1.0,
                red_stamp_suppression=False,
                deskew_angle_deg=diag.skew_angle_deg if diag.needs_deskew else 0.0,
                denoise=diag.is_noisy,
                contrast_enhance=True,
                sharpen=diag.is_blurry,
                threshold_mode="none",
                notes=["Chuyển grayscale và tăng tương phản nhẹ (giữ nguyên số/ngày đóng dấu đỏ)."],
            )

        # Auto-selection based on actual image diagnostics
        if (
            not diag.is_low_resolution
            and not diag.is_blurry
            and not diag.is_low_contrast
            and not diag.is_noisy
            and not diag.needs_deskew
            and not (self.enable_red_stamp_suppression and diag.has_red_stamp)
        ):
            return PreprocessingProfile(
                name="light",
                grayscale=True,
                notes=["Ảnh rõ nét, chỉ chuyển grayscale nhẹ để giữ nguyên dấu tiếng Việt."],
            )

        upscale = 1.0
        if diag.is_low_resolution and diag.width > 0:
            upscale = round(min(2.0, max(1.25, self.min_upscale_width / diag.width)), 2)

        return PreprocessingProfile(
            name="auto_adaptive",
            grayscale=True,
            upscale_factor=upscale,
            red_stamp_suppression=self.enable_red_stamp_suppression and diag.has_red_stamp,
            deskew_angle_deg=diag.skew_angle_deg if diag.needs_deskew else 0.0,
            denoise=diag.is_noisy,
            contrast_enhance=diag.is_low_contrast or diag.is_blurry,
            sharpen=diag.is_blurry,
            threshold_mode="adaptive" if (diag.is_low_contrast and diag.is_noisy) else "none",
            notes=["Tự động chọn bước tiền xử lý theo đặc điểm ảnh."],
        )

    @staticmethod
    def _suppress_red_stamps(bgr: np.ndarray) -> np.ndarray:
        """Suppress red stamp ink smoothly using the Red channel while keeping dark text intact."""
        hsv = bgr_to_hsv_cv(bgr)
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        v = hsv[:, :, 2]
        red_mask = np.where(((h <= 14) | (h >= 160)) & (s >= 55) & (v >= 45), 255, 0).astype(
            np.uint8
        )

        # Dilate slightly to cover anti-aliased pink/red fringe around stamps
        red_mask = dilate_mask(red_mask, 3)

        # Red channel naturally keeps black ink dark while lifting red stamp pixels to light gray/white
        red_channel = bgr[:, :, 2].astype(np.float32)
        min_bg = np.minimum(bgr[:, :, 0], bgr[:, :, 1]).astype(np.float32)
        # Where red dominates green/blue and isn't dark ink underneath, lift toward white smoothly
        is_red_dominant = (
            (red_mask > 0)
            & (red_channel > 95.0)
            & ((red_channel - min_bg) > 45.0)
        )
        lifted = np.clip(red_channel * 1.15 + 20.0, 0, 255).astype(np.uint8)

        cleaned = bgr.copy()
        cleaned[is_red_dominant] = np.stack(
            [lifted[is_red_dominant]] * 3, axis=-1
        )
        return cleaned

    @staticmethod
    def _rotate_image(image: np.ndarray, angle_deg: float) -> np.ndarray:
        if abs(angle_deg) < 0.2:
            return image
        border_val: int | tuple[int, int, int] = (255, 255, 255) if image.ndim == 3 else 255
        return rotate_array(image, angle_deg, border_val=border_val)

    def _clamp_size(self, image: np.ndarray) -> np.ndarray:
        h, w = image.shape[:2]
        scale = 1.0
        longest = max(h, w)
        if longest > self.max_dimension:
            scale = min(scale, float(self.max_dimension) / float(longest))
        pixels = int(h * scale) * int(w * scale)
        if pixels > self.max_image_pixels and h > 0 and w > 0:
            scale = min(scale, float(np.sqrt(self.max_image_pixels / float(h * w))))
        if scale >= 0.999:
            return image
        new_w = max(1, int(w * scale))
        new_h = max(1, int(h * scale))
        return resize_array(image, new_w, new_h, downscale=True)

    def preprocess(
        self,
        image_bytes: bytes,
        *,
        override_profile: str | None = None,
    ) -> tuple[bytes, PreprocessingProfile]:
        """Run adaptive preprocessing in RAM and return (png_bytes, profile)."""
        bgr = self._decode_image(image_bytes)
        return self.preprocess_bgr(bgr, override_profile=override_profile)

    def preprocess_bgr(
        self,
        bgr: np.ndarray,
        *,
        override_profile: str | None = None,
        precomputed_diag: ImageDiagnostics | None = None,
    ) -> tuple[bytes, PreprocessingProfile]:
        """Run adaptive preprocessing directly on a BGR array (skipping PNG decode)."""
        diag = precomputed_diag or self.diagnose_bgr(bgr)
        bgr = self._clamp_size(bgr)
        profile = self.select_profile(diag, override_profile=override_profile)

        if profile.name == "none":
            return self._encode_png(bgr), profile

        work = bgr
        if profile.red_stamp_suppression:
            work = self._suppress_red_stamps(work)

        if profile.grayscale:
            work = bgr_to_gray(work)

        if profile.upscale_factor > 1.01:
            h, w = work.shape[:2]
            target_pixels = int(h * w * (profile.upscale_factor**2))
            factor = profile.upscale_factor
            if target_pixels > self.max_image_pixels:
                factor = float(np.sqrt(self.max_image_pixels / max(1, h * w)))
            if factor > 1.01:
                work = resize_array(
                    work,
                    max(1, int(w * factor)),
                    max(1, int(h * factor)),
                    downscale=False,
                )

        if abs(profile.deskew_angle_deg) >= 0.8:
            work = self._rotate_image(work, profile.deskew_angle_deg)

        if profile.denoise:
            if work.ndim == 2:
                work = median_blur_gray(work, 3)
            else:
                work = np.stack(
                    [median_blur_gray(work[:, :, ch], 3) for ch in range(3)],
                    axis=-1,
                )

        if profile.contrast_enhance and work.ndim == 2:
            work = enhance_local_contrast_gray(work)

        if profile.sharpen:
            work = sharpen_array(work)

        if profile.threshold_mode == "adaptive" and work.ndim == 2:
            work = adaptive_threshold_gray(work, radius=15, c_offset=11)

        work = self._clamp_size(work)
        return self._encode_png(work), profile
