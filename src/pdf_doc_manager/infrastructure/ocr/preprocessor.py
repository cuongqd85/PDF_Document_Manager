"""Adaptive OpenCV image preprocessing preserving Vietnamese diacritics and stamped text."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from pdf_doc_manager.domain.models import PreprocessingProfile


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
        if not image_bytes:
            raise ValueError("Dữ liệu ảnh rỗng.")
        buf = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Không thể giải mã định dạng ảnh.")
        return img

    @staticmethod
    def _encode_png(image: np.ndarray) -> bytes:
        ok, encoded = cv2.imencode(
            ".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1]
        )
        if not ok:
            raise RuntimeError("Không thể mã hóa ảnh PNG sau tiền xử lý.")
        return encoded.tobytes()

    @staticmethod
    def _estimate_skew_angle(gray: np.ndarray) -> float:
        """Estimate mild document skew angle (degrees to pass to getRotationMatrix2D)."""
        inv = cv2.bitwise_not(gray)
        _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        ys, xs = np.where(thresh > 0)
        if len(xs) < 50:
            return 0.0
        pts = np.column_stack((xs, ys)).astype(np.float32)
        (_, _), (w, h), angle = cv2.minAreaRect(pts)
        raw_angle = float(angle)
        if w < h:
            correction = raw_angle + 90.0 if raw_angle < 0 else raw_angle - 90.0
        else:
            correction = raw_angle
        if abs(correction) > 15.0:
            return 0.0
        return round(correction, 2)

    @staticmethod
    def _estimate_red_ratio(bgr: np.ndarray) -> float:
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        mask1 = cv2.inRange(hsv, np.array([0, 70, 50]), np.array([10, 255, 255]))
        mask2 = cv2.inRange(hsv, np.array([165, 70, 50]), np.array([180, 255, 255]))
        red_mask = cv2.bitwise_or(mask1, mask2)
        return float(np.count_nonzero(red_mask)) / max(1, red_mask.size)

    def diagnose_bgr(self, bgr: np.ndarray) -> ImageDiagnostics:
        """Inspect BGR image resolution, blur, contrast, noise, skew, and red stamp presence."""
        height, width = bgr.shape[:2]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        blur_score = float(cv2.Laplacian(gray, cv2.CV_64F).var())

        # Downsample large scans purely for fast contrast/noise/skew/red-ratio heuristics
        max_dim = max(height, width)
        if max_dim > 1100:
            scale = 1100.0 / max_dim
            small_bgr = cv2.resize(
                bgr,
                (max(1, int(width * scale)), max(1, int(height * scale))),
                interpolation=cv2.INTER_AREA,
            )
            small_gray = cv2.resize(
                gray,
                (small_bgr.shape[1], small_bgr.shape[0]),
                interpolation=cv2.INTER_AREA,
            )
        else:
            small_bgr = bgr
            small_gray = gray

        dynamic_range = float(np.percentile(small_gray, 98) - np.percentile(small_gray, 2))
        median = cv2.medianBlur(small_gray, 3)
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
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        mask1 = cv2.inRange(hsv, np.array([0, 55, 45]), np.array([14, 255, 255]))
        mask2 = cv2.inRange(hsv, np.array([160, 55, 45]), np.array([180, 255, 255]))
        red_mask = cv2.bitwise_or(mask1, mask2)

        # Dilate slightly to cover anti-aliased pink/red fringe around stamps
        kernel = np.ones((3, 3), dtype=np.uint8)
        red_mask = cv2.dilate(red_mask, kernel, iterations=1)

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
        h, w = image.shape[:2]
        center = (w / 2.0, h / 2.0)
        mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
        border_val: object = (255, 255, 255) if image.ndim == 3 else 255
        return cv2.warpAffine(
            image,
            mat,
            (w, h),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=border_val,  # type: ignore[arg-type]
        )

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
        return cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)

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
            work = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)

        if profile.upscale_factor > 1.01:
            h, w = work.shape[:2]
            target_pixels = int(h * w * (profile.upscale_factor**2))
            factor = profile.upscale_factor
            if target_pixels > self.max_image_pixels:
                factor = float(np.sqrt(self.max_image_pixels / max(1, h * w)))
            if factor > 1.01:
                work = cv2.resize(
                    work,
                    (max(1, int(w * factor)), max(1, int(h * factor))),
                    interpolation=cv2.INTER_CUBIC,
                )

        if abs(profile.deskew_angle_deg) >= 0.8:
            work = self._rotate_image(work, profile.deskew_angle_deg)

        if profile.denoise:
            if work.ndim == 2:
                work = cv2.medianBlur(work, 3)
            else:
                work = cv2.fastNlMeansDenoisingColored(work, None, 5, 5, 7, 21)

        if profile.contrast_enhance and work.ndim == 2:
            clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
            work = clahe.apply(work)

        if profile.sharpen:
            kernel = np.array([[0, -0.5, 0], [-0.5, 3.0, -0.5], [0, -0.5, 0]], dtype=np.float32)
            work = cv2.filter2D(work, -1, kernel)

        if profile.threshold_mode == "adaptive" and work.ndim == 2:
            work = cv2.adaptiveThreshold(
                work,
                255,
                cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                cv2.THRESH_BINARY,
                31,
                11,
            )

        work = self._clamp_size(work)
        return self._encode_png(work), profile
