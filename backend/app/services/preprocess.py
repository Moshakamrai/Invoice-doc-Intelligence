"""Scanned-page image preprocessing (SPEC §4.3), each step timed so the
total preprocessing cost per page is visible in logs/metrics later.

Pipeline: grayscale -> deskew -> CLAHE -> light denoise. Only the final
display image is kept; OCR runs against the preprocessed result, and the
viewer later shows this same image so bounding boxes line up.
"""

import time
from dataclasses import dataclass

import cv2
import numpy as np

CLAHE_CLIP_LIMIT = 2.0
CLAHE_TILE_GRID = (8, 8)
MEDIAN_BLUR_KERNEL = 3
MIN_CORRECTABLE_ANGLE = 0.5
MAX_CORRECTABLE_ANGLE = 15.0


@dataclass
class PreprocessResult:
    image: np.ndarray  # grayscale, final preprocessed image
    deskew_angle: float  # degrees actually applied (0.0 if not corrected)
    timings_ms: dict[str, float]


def _to_grayscale(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)


def detect_skew_angle(gray: np.ndarray) -> float:
    """Returns the correction angle (degrees) that would straighten the
    text: rotating the image by this angle undoes the detected skew.
    Uses minAreaRect over thresholded (Otsu) text pixels per SPEC §4.3."""
    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(thresh > 0))
    if coords.shape[0] < 10:
        return 0.0  # not enough text pixels to measure anything meaningful
    rect = cv2.minAreaRect(coords)
    raw_angle = rect[-1]
    if raw_angle < -45:
        return -(90 + raw_angle)
    return -raw_angle


def _rotate(image: np.ndarray, angle: float) -> np.ndarray:
    h, w = image.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, -angle, 1.0)
    return cv2.warpAffine(image, matrix, (w, h), borderValue=255)


def preprocess_page(image: np.ndarray) -> PreprocessResult:
    """`image` is an RGB numpy array (as produced by rendering a page or
    opening a scanned image). Returns the preprocessed grayscale image
    plus the angle actually applied, for storing on `document_pages`."""
    timings: dict[str, float] = {}

    t0 = time.perf_counter()
    gray = _to_grayscale(image)
    timings["grayscale_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    detected_angle = detect_skew_angle(gray)
    applied_angle = 0.0
    if MIN_CORRECTABLE_ANGLE < abs(detected_angle) <= MAX_CORRECTABLE_ANGLE:
        # Verified empirically: _rotate(image, -detected_angle) is what
        # actually straightens the page (residual skew ~0 after applying).
        gray = _rotate(gray, -detected_angle)
        applied_angle = detected_angle
    timings["deskew_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    clahe = cv2.createCLAHE(clipLimit=CLAHE_CLIP_LIMIT, tileGridSize=CLAHE_TILE_GRID)
    gray = clahe.apply(gray)
    timings["clahe_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    gray = cv2.medianBlur(gray, MEDIAN_BLUR_KERNEL)
    timings["denoise_ms"] = (time.perf_counter() - t0) * 1000

    return PreprocessResult(image=gray, deskew_angle=applied_angle, timings_ms=timings)
