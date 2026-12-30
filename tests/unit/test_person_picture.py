"""A staff person's picture is made anew: nothing of the sent file stays."""

from __future__ import annotations

import io
from typing import Any
from uuid import uuid4

import pytest
from dotmac_files import pictures
from dotmac_files.contracts import UnsafeFile
from dotmac_kernel import person_picture
from PIL import Image


def _sent(size: tuple[int, int] = (40, 20), **extra: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, format="JPEG", **extra)
    return out.getvalue()


def test_nothing_the_sent_file_carried_stays() -> None:
    exif = Image.Exif()
    exif[0x010F] = "A phone maker"
    exif[0x8825] = {2: (6.0, 30.0, 0.0)}  # where it was taken
    made = pictures.remake(_sent(exif=exif, comment=b"a note"), most_pixels=1_000_000)
    with Image.open(io.BytesIO(made)) as found:
        assert found.format == "JPEG"
        assert found.size == (256, 256)
        assert not found.getexif()
        assert "comment" not in found.info
    assert b"phone maker" not in made


def test_it_is_turned_as_the_camera_meant_before_the_note_goes() -> None:
    picture = Image.new("RGB", (20, 20), "blue")
    picture.paste("red", (0, 0, 10, 20))
    exif = Image.Exif()
    exif[0x0112] = 6  # turn a quarter to the right
    out = io.BytesIO()
    picture.save(out, format="PNG", exif=exif)
    made = pictures.remake(out.getvalue(), most_pixels=1_000_000)
    with Image.open(io.BytesIO(made)) as found:
        top, bottom = found.getpixel((128, 20)), found.getpixel((128, 236))
    assert top[0] > 200 and bottom[2] > 200


@pytest.mark.parametrize("content", [b"", b"not a picture", b"%PDF-1.4"])
def test_what_is_no_picture_is_refused(content: bytes) -> None:
    with pytest.raises(UnsafeFile):
        pictures.remake(content, most_pixels=1_000_000)


def test_too_many_pixels_are_refused_from_the_header() -> None:
    with pytest.raises(UnsafeFile, match="too large"):
        pictures.remake(_sent((2000, 2000)), most_pixels=100_000)


def test_off_shows_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pictures, "resolve", lambda *a, **k: False)
    assert pictures.versions(None, uuid4(), [uuid4()]) == {}
    assert pictures.read(None, uuid4(), uuid4()) is None


def test_without_a_road_nothing_is_drawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(person_picture, "_ROAD", [])
    found = person_picture.pictures_of(None, None, uuid4(), object, ["1"])
    assert found == {}
