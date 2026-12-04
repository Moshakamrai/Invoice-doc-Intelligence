"""Turns a clean digital PDF into a "scanned" looking document: rasterize
each page, then rotate/blur/noise/recompress/reduce contrast, mirroring the
degradation SPEC §17 asks for (150-200 DPI, rotate 1-5 deg, blur, noise,
JPEG quality 40-70, low contrast). Output as PDF (image-only), PNG, JPG,
or multi-frame TIFF.
"""

import io
import random
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from PIL import Image

MIN_DPI, MAX_DPI = 150, 200
MIN_ANGLE, MAX_ANGLE = 1.0, 5.0
MIN_JPEG_QUALITY, MAX_JPEG_QUALITY = 40, 70


def _rasterize_pages(pdf_path: Path, dpi: int) -> list[Image.Image]:
    doc = pymupdf.open(pdf_path)
    try:
        images = []
        zoom = dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        for page in doc:
            pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csRGB)
            images.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        return images
    finally:
        doc.close()


def _degrade_one_page(image: Image.Image, rng: random.Random) -> Image.Image:
    arr = np.array(image)

    angle = rng.uniform(MIN_ANGLE, MAX_ANGLE) * rng.choice([-1, 1])
    height, width = arr.shape[:2]
    center = (width // 2, height // 2)
    rotation_matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    arr = cv2.warpAffine(arr, rotation_matrix, (width, height), borderValue=(255, 255, 255))

    blur_kernel = rng.choice([3, 5])
    arr = cv2.GaussianBlur(arr, (blur_kernel, blur_kernel), 0)

    noise = np.random.default_rng(rng.randint(0, 2**31)).normal(0, 6, arr.shape).astype(np.int16)
    arr = np.clip(arr.astype(np.int16) + noise, 0, 255).astype(np.uint8)

    contrast_factor = rng.uniform(0.75, 0.9)
    mean = arr.mean()
    arr = np.clip((arr.astype(np.float32) - mean) * contrast_factor + mean, 0, 255).astype(np.uint8)

    degraded = Image.fromarray(arr)
    quality = rng.randint(MIN_JPEG_QUALITY, MAX_JPEG_QUALITY)
    buffer = io.BytesIO()
    degraded.save(buffer, format="JPEG", quality=quality)
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def make_scanned_variant(
    source_pdf: Path,
    out_path: Path,
    *,
    file_format: str,
    seed: int,
) -> None:
    """Renders `source_pdf` to scanned-looking page images and writes them
    to `out_path` in the requested format (pdf, png, jpg, tiff). PNG/JPG
    use only the first page (SPEC's scanned variants are per-document
    samples, not multi-page for single-frame formats)."""
    rng = random.Random(seed)
    dpi = rng.randint(MIN_DPI, MAX_DPI)
    pages = _rasterize_pages(source_pdf, dpi)
    degraded_pages = [_degrade_one_page(page, rng) for page in pages]

    out_path.parent.mkdir(parents=True, exist_ok=True)

    if file_format == "pdf":
        degraded_pages[0].save(
            out_path, format="PDF", save_all=True, append_images=degraded_pages[1:], resolution=dpi
        )
    elif file_format == "tiff":
        degraded_pages[0].save(
            out_path, format="TIFF", save_all=True, append_images=degraded_pages[1:], compression="tiff_lzw"
        )
    elif file_format in ("png", "jpg"):
        pillow_format = "PNG" if file_format == "png" else "JPEG"
        degraded_pages[0].save(out_path, format=pillow_format)
    else:
        raise ValueError(f"unsupported scanned file_format: {file_format!r}")
