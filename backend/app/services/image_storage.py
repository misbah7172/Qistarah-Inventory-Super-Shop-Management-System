"""Shared image handling: safe decoding, WebP encoding and atomic file writes.

Used by document attachments and item photos. Uploaded pictures are never stored as they come:
they are decoded, shrunk, turned upright (EXIF orientation) and re-encoded without metadata
(EXIF incl. GPS position, XMP, comments).

Memory: Pillow keeps four bytes per pixel. JPEG (phone photos) is decoded at a reduced scale, other
formats only at full size, so those have a lower pixel cap. ``MAX_PARALLEL_ENCODES`` bounds the
total per process.
"""

import io
import os
import struct
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from PIL import ExifTags, Image, UnidentifiedImageError

from app.core.exceptions import AppError, ValidationDomainError

WEBP_QUALITY = 82
# Refuse decompression bombs well before they exhaust memory.
Image.MAX_IMAGE_PIXELS = 60_000_000
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF", "MPO"}
# Formats the decoder can read at 1/2, 1/4 or 1/8 of the size (MPO: JPEG with extra frames).
SCALED_DECODE_FORMATS = {"JPEG", "MPO"}
MAX_PARALLEL_ENCODES = 2
ENCODE_WAIT_SECONDS = 30
_encode_slots = threading.BoundedSemaphore(MAX_PARALLEL_ENCODES)

# EXIF orientation -> turn that makes the picture upright.
_UPRIGHT = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


@dataclass(frozen=True)
class EncodedImage:
    data: bytes
    width: int
    height: int


@dataclass(frozen=True)
class DimensionLimits:
    """Allowed source size, checked from the header before any pixel is decoded."""

    min_edge: int
    max_edge: int
    max_pixels: int  # JPEG, decoded at a reduced scale
    max_pixels_other: int  # everything else, decoded at full size


@contextmanager
def _encode_slot() -> Iterator[None]:
    if not _encode_slots.acquire(timeout=ENCODE_WAIT_SECONDS):
        raise AppError("The server is busy with other pictures; try again shortly", 503)
    try:
        yield
    finally:
        _encode_slots.release()


def _check_dimensions(width: int, height: int, fmt: str, limits: DimensionLimits) -> None:
    scaled = fmt in SCALED_DECODE_FORMATS
    max_pixels = limits.max_pixels if scaled else limits.max_pixels_other
    if min(width, height) < limits.min_edge:
        raise ValidationDomainError(
            f"The picture is too small ({width} x {height}); "
            f"each side needs at least {limits.min_edge} pixels"
        )
    if max(width, height) > limits.max_edge or width * height > max_pixels:
        raise ValidationDomainError(
            f"The picture is too large ({width} x {height} pixels); "
            + ("use a smaller one" if scaled else "use a smaller one or save it as JPG")
        )


def _load_small(opened: Image.Image, edge: int) -> Image.Image:
    """Upright RGB(A) picture of at most ``edge`` pixels, shrunk before anything copies it."""
    has_alpha = opened.mode in ("RGBA", "LA", "PA") or (
        opened.mode == "P" and "transparency" in opened.info
    )
    if opened.format in SCALED_DECODE_FORMATS:
        opened.draft("RGB", (edge, edge))
    opened.load()
    # Read after loading: the TIFF decoder turns the picture itself and drops the tag.
    turn = _UPRIGHT.get(opened.getexif().get(ExifTags.Base.Orientation, 1))
    img: Image.Image = opened
    if img.mode not in ("RGB", "RGBA", "L", "LA", "CMYK", "YCbCr"):
        img = img.convert("RGBA" if has_alpha else "RGB")  # palettes cannot be resampled
    img.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    if turn is not None:
        img = img.transpose(turn)
    return img.convert("RGBA" if has_alpha else "RGB")


def encode_webp(
    data: bytes,
    *,
    edges: tuple[int, ...],
    message: str,
    limits: DimensionLimits,
) -> list[EncodedImage]:
    """Decode an uploaded picture once and encode it as WebP for every long-edge size.

    ``message`` is the 422 text for anything that is not a readable picture.
    """
    try:
        with Image.open(io.BytesIO(data)) as probe:
            fmt = probe.format
            if fmt is None or fmt not in ALLOWED_IMAGE_FORMATS:
                raise UnidentifiedImageError(fmt)
            _check_dimensions(probe.width, probe.height, fmt, limits)
            probe.verify()
        with _encode_slot(), Image.open(io.BytesIO(data)) as opened:
            opened.seek(0)  # first frame of GIF/TIFF
            # Keep only the colour profile; drop EXIF, XMP and comments.
            profile = opened.info.get("icc_profile")
            img = _load_small(opened, max(edges))
            img.info = {"icc_profile": profile} if profile else {}
            results: list[EncodedImage] = []
            for edge in sorted(edges, reverse=True):
                img.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                img.save(out, format="WEBP", quality=WEBP_QUALITY, method=6)
                results.append(EncodedImage(out.getvalue(), img.width, img.height))
            return results
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
        EOFError,
        OverflowError,
        struct.error,
    ) as exc:
        raise ValidationDomainError(message) from exc


def write_file(target: Path, data: bytes) -> None:
    """Write through a temporary name so readers never see a half-written file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
