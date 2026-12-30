"""Checks of what a file contains, never of what its name says.

Persistence-free. ``check_csv`` refuses undecodable or binary text, oversized
tables and cells a spreadsheet would run as formulas. ``check_structure`` proves
a PNG, JPEG, GIF, WebP or PDF is complete and an image is not implausibly large.
It does not decode pixels, inspect PDF scripts, or check HEIC/HEIF, audio, video
or office documents beyond their signature.
"""

from __future__ import annotations

import csv
import io
import json
import re
from typing import IO
from xml.etree import ElementTree

from dotmac_files.contracts import CsvRules, UnsafeFile

#: A cell starting with one of these, after any leading spaces, may run.
_FORMULA_START = frozenset("=+-@\t\r")
_NUMBER = re.compile(r"[+-]?[0-9][0-9 ,]*(\.[0-9]+)?([eE][+-]?[0-9]+)?%?")
_CSV_ENCODINGS = {"utf-8": "utf-8-sig", "cp1252": "cp1252"}
SUPPORTED_CSV_ENCODINGS = tuple(_CSV_ENCODINGS)


def _decode(payload: bytes, encodings: tuple[str, ...]) -> str:
    for encoding in encodings:
        try:
            text = payload.decode(_CSV_ENCODINGS[encoding])
        except UnicodeDecodeError:
            continue
        if any(ord(char) < 32 and char not in "\t\r\n\f\v" for char in text):
            raise UnsafeFile("text file contains binary control characters")
        return text
    raise UnsafeFile(f"text is not in an accepted encoding: {', '.join(encodings)}")


def check_csv(content: IO[bytes], rules: CsvRules) -> None:
    content.seek(0)
    text = _decode(content.read(), rules.encodings)
    content.seek(0)
    first = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=first.count)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        for number, row in enumerate(reader, start=1):
            if number > rules.max_rows:
                raise UnsafeFile(f"CSV has more than {rules.max_rows} rows")
            if len(row) > rules.max_columns:
                raise UnsafeFile(f"CSV has more than {rules.max_columns} columns")
            if not rules.refuse_formulas:
                continue
            for column, cell in enumerate(row, start=1):
                probe = cell.lstrip(" ")
                if (
                    probe
                    and probe[0] in _FORMULA_START
                    and not _NUMBER.fullmatch(probe)
                    and probe != "-"
                ):
                    raise UnsafeFile(
                        f"CSV row {number}, column {column} starts like a formula"
                    )
    except csv.Error as exc:
        raise UnsafeFile("CSV is malformed") from exc


def check_json(content: IO[bytes]) -> None:
    content.seek(0)
    try:
        json.loads(content.read().decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise UnsafeFile("content is not valid JSON") from exc
    finally:
        content.seek(0)


_SVG_NAMESPACE = "http://www.w3.org/2000/svg"
#: Editors' own bookkeeping, which a browser does not act on.
_EDITOR_NAMESPACES = frozenset(
    {
        "http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd",
        "http://www.inkscape.org/namespaces/inkscape",
        "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "http://purl.org/dc/elements/1.1/",
        "http://creativecommons.org/ns#",
    }
)
#: Drawing elements only: nothing that runs, animates or embeds a document.
_SVG_ELEMENTS = frozenset(
    "svg g defs title desc metadata switch style path rect circle ellipse line "
    "polyline polygon text tspan textPath linearGradient radialGradient stop "
    "clipPath mask pattern symbol use marker image filter feBlend "
    "feColorMatrix feComponentTransfer feComposite feConvolveMatrix "
    "feDiffuseLighting feDisplacementMap feDistantLight feDropShadow feFlood "
    "feFuncA feFuncB feFuncG feFuncR feGaussianBlur feMerge feMergeNode "
    "feMorphology feOffset fePointLight feSpecularLighting feSpotLight feTile "
    "feTurbulence".split()
)
_DATA_IMAGE = re.compile(r"data:image/(png|jpeg|gif|webp);base64,")
_OUTSIDE_URL = re.compile(r"url\(\s*(?!['\"]?#)", re.IGNORECASE)


def _check_svg_style(text: str) -> None:
    # A backslash can spell any of the refused words another way.
    if "\\" in text or "@import" in text.lower() or _OUTSIDE_URL.search(text):
        raise UnsafeFile("SVG style reaches outside the picture")


def check_svg(content: IO[bytes]) -> None:
    """Refuse an SVG that could run something or fetch something."""
    content.seek(0)
    data = content.read()
    content.seek(0)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UnsafeFile("SVG must be UTF-8 text") from exc
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered or "<?xml-stylesheet" in lowered:
        raise UnsafeFile("SVG declares a document type or a stylesheet")
    try:
        root = ElementTree.fromstring(text)  # noqa: S314 - no DTD or entities
    except (ElementTree.ParseError, ValueError, RecursionError) as exc:
        raise UnsafeFile("SVG is not well-formed") from exc
    if root.tag != f"{{{_SVG_NAMESPACE}}}svg":
        raise UnsafeFile("SVG has no svg root")
    for element in root.iter():
        namespace, _, local = element.tag.rpartition("}")
        namespace = namespace.lstrip("{")
        if namespace in _EDITOR_NAMESPACES:
            pass
        elif namespace != _SVG_NAMESPACE or local not in _SVG_ELEMENTS:
            raise UnsafeFile(f"SVG element {local!r} is not allowed")
        if local == "style" and element.text:
            _check_svg_style(element.text)
        for key, value in element.attrib.items():
            name = key.rpartition("}")[2].lower()
            compact = "".join(value.split()).lower()
            if name.startswith("on") or "javascript:" in compact:
                raise UnsafeFile("SVG carries script")
            if name in {"href", "src"} and not (
                value.startswith("#") or _DATA_IMAGE.match(value)
            ):
                raise UnsafeFile("SVG links outside the picture")
            _check_svg_style(value)


def _png_size(data: bytes) -> tuple[int, int] | None:
    position, size = 8, None
    while position + 12 <= len(data):
        length = int.from_bytes(data[position : position + 4], "big")
        kind = data[position + 4 : position + 8]
        end = position + 12 + length
        if end > len(data):
            return None
        if position == 8:
            if kind != b"IHDR" or length != 13:
                return None
            size = (
                int.from_bytes(data[position + 8 : position + 12], "big"),
                int.from_bytes(data[position + 12 : position + 16], "big"),
            )
        if kind == b"IEND":
            return size
        position = end
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    position, size = 2, None
    while position + 4 <= len(data):
        if data[position] != 0xFF:
            return None
        marker = data[position + 1]
        if marker == 0xFF:
            position += 1
            continue
        length = int.from_bytes(data[position + 2 : position + 4], "big")
        if length < 2 or position + 2 + length > len(data):
            return None
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            size = (
                int.from_bytes(data[position + 7 : position + 9], "big"),
                int.from_bytes(data[position + 5 : position + 7], "big"),
            )
        if marker == 0xDA:
            return size if data.find(b"\xff\xd9", position) != -1 else None
        position += 2 + length
    return None


def _gif_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 14 or not data.rstrip(b"\0").endswith(b";"):
        return None
    return (
        int.from_bytes(data[6:8], "little"),
        int.from_bytes(data[8:10], "little"),
    )


def _webp_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30 or int.from_bytes(data[4:8], "little") + 8 > len(data):
        return None
    kind = data[12:16]
    if kind == b"VP8X":
        return (
            int.from_bytes(data[24:27], "little") + 1,
            int.from_bytes(data[27:30], "little") + 1,
        )
    if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
        return (
            int.from_bytes(data[26:28], "little") & 0x3FFF,
            int.from_bytes(data[28:30], "little") & 0x3FFF,
        )
    if kind == b"VP8L" and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    return None


_IMAGE_SIZE = {
    "image/png": _png_size,
    "image/jpeg": _jpeg_size,
    "image/gif": _gif_size,
    "image/webp": _webp_size,
}


def check_structure(content: IO[bytes], media_type: str, *, max_pixels: int) -> None:
    """Refuse a truncated image or PDF and an image over ``max_pixels``."""
    measure = _IMAGE_SIZE.get(media_type)
    if measure is None and media_type != "application/pdf":
        return
    content.seek(0)
    data = content.read()
    content.seek(0)
    if measure is None:
        tail = data[-2048:]
        if not re.match(rb"%PDF-[12]\.[0-9]", data) or not (
            b"%%EOF" in tail and b"startxref" in tail
        ):
            raise UnsafeFile("PDF is incomplete or damaged")
        return
    size = measure(data)
    if size is None or 0 in size:
        raise UnsafeFile("image is incomplete or damaged")
    if size[0] * size[1] > max_pixels:
        raise UnsafeFile(f"image is larger than {max_pixels} pixels")


__all__ = [
    "SUPPORTED_CSV_ENCODINGS",
    "check_csv",
    "check_json",
    "check_structure",
    "check_svg",
]
