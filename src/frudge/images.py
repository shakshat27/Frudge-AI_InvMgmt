"""Validate uploads and normalise them before anything else sees them."""

from __future__ import annotations

import hashlib
import struct
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 40_000_000  # refuse decompression bombs early
MAX_SIDE = 1280  # enough for item recognition; keeps the model request small
ALLOWED = {"JPEG", "PNG", "WEBP"}
MAX_IMAGES = 3


class ImageRejected(ValueError):
    pass


def normalise(data: bytes) -> tuple[bytes, str]:
    """Return (jpeg_bytes, sha256_of_original). Re-encoding drops EXIF (GPS etc.)."""
    if not data:
        raise ImageRejected("Empty file")
    if len(data) > MAX_BYTES:
        raise ImageRejected(f"Image larger than {MAX_BYTES // 1024 // 1024} MB")
    try:
        with Image.open(BytesIO(data)) as probe:
            fmt = probe.format
            if fmt not in ALLOWED:
                raise ImageRejected(f"Unsupported image type {fmt}; use JPEG, PNG or WebP")
            if probe.width * probe.height > MAX_PIXELS:
                raise ImageRejected("Image dimensions too large")
            probe.verify()
        with Image.open(BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            img = img.convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            out = BytesIO()
            img.save(out, "JPEG", quality=85)
    except ImageRejected:
        raise
    # Pillow reports damaged files with any of these, depending on the format and the damage.
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, struct.error, Image.DecompressionBombError) as e:
        raise ImageRejected("Not a readable image") from e
    return out.getvalue(), hashlib.sha256(data).hexdigest()
