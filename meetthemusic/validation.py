"""Image upload validation and normalization.

Never trusts the file name or the declared content type: the bytes must decode as an allowed
image format. The output is a fresh RGB image, rotated upright per its orientation flag,
downscaled, and stripped of all metadata (EXIF location included).
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from .config import Settings
from .errors import AppError, ErrorCode

register_heif_opener()

# Raster image formats only. SVG is deliberately excluded: it's XML that can carry scripts,
# and a drawing isn't a photo of a page anyway.
ALLOWED_FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "HEIF", "AVIF", "TIFF", "BMP", "GIF"}
# MPO is a JPEG with more pictures behind the first, which is the photo: some phones save theirs so (for depth or brightness).
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".avif", ".tif", ".tiff", ".bmp", ".gif"}
FORMATS_TEXT = "JPEG, PNG, HEIC, WebP, AVIF, TIFF, BMP or GIF"
ONLY_IMAGES = f"Only image files can be uploaded ({FORMATS_TEXT})."

# Leading bytes of allowed formats: a cheap first check before any decoding.
_MAGIC = (
    (b"\xff\xd8\xff", 0),  # JPEG
    (b"\x89PNG\r\n\x1a\n", 0),  # PNG
    (b"RIFF", 0),  # WEBP (RIFF....WEBP)
    (b"ftyp", 4),  # HEIC / HEIF / AVIF (ISO base media)
    (b"II*\x00", 0),  # TIFF, little-endian
    (b"MM\x00*", 0),  # TIFF, big-endian
    (b"BM", 0),  # BMP
    (b"GIF87a", 0),  # GIF
    (b"GIF89a", 0),  # GIF
)


def check_declared_type(content_type: str | None, filename: str | None) -> None:
    """Reject uploads that announce themselves as non-images, before reading them.

    The bytes are still checked afterwards: the name and type are only claims.
    """
    ctype = (content_type or "").split(";")[0].strip().lower()
    if ctype == "image/svg+xml":
        raise AppError(ErrorCode.INVALID_IMAGE, ONLY_IMAGES + " SVG drawings aren't supported.")
    if ctype and ctype != "application/octet-stream" and not ctype.startswith("image/"):
        raise AppError(ErrorCode.INVALID_IMAGE, ONLY_IMAGES, {"content_type": ctype})
    suffix = Path(filename or "").suffix.lower()
    if suffix and suffix not in ALLOWED_EXTENSIONS:
        raise AppError(ErrorCode.INVALID_IMAGE, ONLY_IMAGES, {"extension": suffix})


@dataclass
class NormalizedImage:
    image: Image.Image  # RGB, upright, metadata-free
    sha256: str  # of the original upload, for logs (never log the image itself)
    original_format: str
    original_size: tuple[int, int]
    full: Image.Image | None = None  # the same picture before it was scaled down, for the photo check to crop from


def _looks_like_image(data: bytes) -> bool:
    return any(data[offset : offset + len(magic)] == magic for magic, offset in _MAGIC)


def validate_and_normalize(data: bytes, settings: Settings) -> NormalizedImage:
    if not data:
        raise AppError(ErrorCode.INVALID_IMAGE, "The upload was empty.")
    max_bytes = int(settings.max_upload_mb * 1024 * 1024)
    if len(data) > max_bytes:
        raise AppError(
            ErrorCode.IMAGE_TOO_LARGE,
            f"The image is larger than {settings.max_upload_mb:g} MB.",
            {"bytes": len(data), "max_bytes": max_bytes},
        )
    if not _looks_like_image(data):
        raise AppError(ErrorCode.INVALID_IMAGE, ONLY_IMAGES)

    Image.MAX_IMAGE_PIXELS = settings.max_pixels
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format or ""
            probe.verify()  # structural check without a full decode
        img = Image.open(io.BytesIO(data))
        img.load()
    except Image.DecompressionBombError as exc:
        raise AppError(ErrorCode.IMAGE_TOO_LARGE, "The image has too many pixels.") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise AppError(ErrorCode.INVALID_IMAGE, "The image could not be decoded.") from exc

    if fmt not in ALLOWED_FORMATS:
        raise AppError(ErrorCode.INVALID_IMAGE, ONLY_IMAGES, {"format": fmt or "unknown"})

    original_size = img.size
    img = ImageOps.exif_transpose(img)  # apply the phone's rotation flag to the pixels
    if min(img.size) < settings.min_short_side_px:
        raise AppError(
            ErrorCode.IMAGE_TOO_SMALL,
            f"The image is too small to read: the short side must be at least {settings.min_short_side_px} px.",
            {"size": list(img.size)},
        )

    full = img = img.convert("RGB")
    img = img.copy()
    img.thumbnail((settings.work_long_side_px, settings.work_long_side_px), Image.Resampling.LANCZOS)
    # Re-create the image from raw pixels: drops EXIF/XMP/ICC and any trailing payload.
    clean = Image.frombytes("RGB", img.size, img.tobytes())

    return NormalizedImage(
        image=clean,
        sha256=hashlib.sha256(data).hexdigest(),
        original_format=fmt,
        original_size=original_size,
        full=full,
    )


def to_png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def to_jpeg_bytes(img: Image.Image, long_side: int = 1568, quality: int = 85) -> bytes:
    """Smaller JPEG for sending to Claude vision (1568 px long side is its sweet spot)."""
    copy = img.copy()
    copy.thumbnail((long_side, long_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copy.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()
