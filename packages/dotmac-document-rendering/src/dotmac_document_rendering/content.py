"""What an asset is, decided from its bytes, and whether it can be decoded.

A declared media type is never believed. Only the kinds below are accepted;
markup, and so SVG, is refused. Only an image header is read here; decoding
happens in the render child, under its limits.
"""

from __future__ import annotations

from io import BytesIO
from typing import Final

_SIGNATURES: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"\x00\x01\x00\x00", "font/ttf"),
    (b"true", "font/ttf"),
    (b"OTTO", "font/otf"),
    (b"wOFF", "font/woff"),
    (b"wOF2", "font/woff2"),
)
_PIL_FORMATS: Final[dict[str, str]] = {
    "image/png": "PNG",
    "image/jpeg": "JPEG",
    "image/gif": "GIF",
    "image/webp": "WEBP",
}
STYLESHEET: Final[str] = "text/css"


class Unusable(Exception):
    """The bytes are of an accepted kind but cannot be read."""


class TooManyPixels(Exception):
    """The image is larger than the pixel limit."""


class NoDecoder(Exception):
    """The image or font library is not installed."""


def media_type_of(content: bytes) -> str | None:
    """The accepted media type of ``content``, or ``None`` when refused."""
    for signature, media_type in _SIGNATURES:
        if content.startswith(signature):
            return media_type
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    # A stylesheet: UTF-8 text which is not markup.
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\x00" in text or text.lstrip().startswith("<"):
        return None
    return STYLESHEET


def image_pixels(content: bytes, media_type: str, *, max_pixels: int) -> int:
    """The pixel count, read from the header without decoding the image."""
    try:
        from PIL import Image
    except ImportError:
        raise NoDecoder() from None
    try:
        with Image.open(BytesIO(content), formats=[_PIL_FORMATS[media_type]]) as image:
            pixels = image.width * image.height
    except Image.DecompressionBombError:
        raise TooManyPixels() from None
    except Exception:
        raise Unusable() from None
    if pixels > max_pixels:
        raise TooManyPixels()
    return pixels


def decode(content: bytes, media_type: str) -> None:
    """Prove an image or font can be read in full.

    For the render child only: it runs under the memory limit and has one
    thread, so it may set the image library's process-wide strictness.
    """
    if media_type == STYLESHEET:
        return
    try:
        if media_type in _PIL_FORMATS:
            from PIL import Image, ImageFile

            lenient = ImageFile.LOAD_TRUNCATED_IMAGES
            ImageFile.LOAD_TRUNCATED_IMAGES = False
            try:
                with Image.open(
                    BytesIO(content), formats=[_PIL_FORMATS[media_type]]
                ) as image:
                    image.load()
            finally:
                ImageFile.LOAD_TRUNCATED_IMAGES = lenient
        else:
            from fontTools.ttLib import TTFont

            with TTFont(BytesIO(content), lazy=True) as font:
                font["cmap"].getBestCmap()
                font["head"]
    except MemoryError:
        raise
    except Exception:
        raise Unusable() from None


__all__ = [
    "STYLESHEET",
    "NoDecoder",
    "TooManyPixels",
    "Unusable",
    "decode",
    "image_pixels",
    "media_type_of",
]
