"""Preprocessing pipeline unit tests (SPEC §4.3)."""

import cv2
import numpy as np

from app.services.preprocess import (
    MAX_CORRECTABLE_ANGLE,
    MIN_CORRECTABLE_ANGLE,
    detect_skew_angle,
    preprocess_page,
)


def _make_text_like_image(size: tuple[int, int] = (400, 300)) -> np.ndarray:
    """A synthetic image with enough thresholdable 'text' pixels (a grid
    of small rectangles) for minAreaRect to measure something stable,
    without depending on real font rendering."""
    height, width = size
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    for y in range(40, height - 40, 20):
        cv2.rectangle(image, (30, y), (width - 30, y + 8), (0, 0, 0), thickness=-1)
    return image


def _rotate(image: np.ndarray, angle: float) -> np.ndarray:
    h, w = image.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    return cv2.warpAffine(image, matrix, (w, h), borderValue=(255, 255, 255))


def test_deskew_recovers_known_angle_within_one_degree():
    base = _make_text_like_image()
    known_skew = 3.5
    skewed = _rotate(base, known_skew)

    result = preprocess_page(skewed)

    assert abs(result.deskew_angle - (-known_skew)) < 1.0


def test_deskew_not_applied_below_minimum_threshold():
    base = _make_text_like_image()
    tiny_skew = _rotate(base, 0.2)  # below MIN_CORRECTABLE_ANGLE (0.5)

    result = preprocess_page(tiny_skew)

    assert result.deskew_angle == 0.0


def test_deskew_not_applied_above_maximum_threshold():
    base = _make_text_like_image()
    huge_skew = _rotate(base, 20.0)  # above MAX_CORRECTABLE_ANGLE (15)

    gray = cv2.cvtColor(huge_skew, cv2.COLOR_RGB2GRAY)
    detected = detect_skew_angle(gray)
    assert abs(detected) > MAX_CORRECTABLE_ANGLE

    result = preprocess_page(huge_skew)
    assert result.deskew_angle == 0.0


def test_correctable_angle_bounds_are_sane():
    assert MIN_CORRECTABLE_ANGLE < MAX_CORRECTABLE_ANGLE


def test_preprocess_page_returns_grayscale_image():
    base = _make_text_like_image()
    result = preprocess_page(base)
    assert result.image.ndim == 2  # grayscale, not RGB


def test_preprocess_page_reports_timings_for_every_step():
    base = _make_text_like_image()
    result = preprocess_page(base)
    assert set(result.timings_ms) == {"grayscale_ms", "deskew_ms", "clahe_ms", "denoise_ms"}
    assert all(v >= 0 for v in result.timings_ms.values())
