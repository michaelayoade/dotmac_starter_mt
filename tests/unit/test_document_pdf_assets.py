"""What a general PDF may load: its own data and stored files, within limits."""

from __future__ import annotations

import logging
import time
from io import BytesIO
from uuid import uuid4

import pytest
from dotmac_document_rendering import (
    AssetAccess,
    AssetPolicy,
    PdfPolicy,
    PdfRefused,
    file_assets_violations,
    make_pdf,
    pdf_policy,
    render_process,
)
from dotmac_document_rendering.assets import (
    AssetLoader,
    _Skipped,
)
from dotmac_kernel import settings_resolver
from dotmac_kernel.cache import TenantScope
from PIL import Image

ACCESS = AssetAccess(TenantScope(uuid4()), "expenses.claim_pdf")


def png(width: int = 1, height: int = 1) -> bytes:
    out = BytesIO()
    Image.new("1", (width, height)).save(out, format="PNG")
    return out.getvalue()


LOGO = png()


class FakeFiles:
    def __init__(self, stored):
        self.stored = stored

    def read(self, access, file_id, *, max_bytes):
        content = self.stored[file_id]
        if len(content) > max_bytes:
            raise ValueError("too large")
        return content


def loader(files=None, access=ACCESS, **policy):
    return AssetLoader(
        AssetPolicy(**policy),
        files=files,
        access=access,
        deadline=time.monotonic() + 30,
    )


def refusal(asset_loader, url) -> str:
    with pytest.raises(PdfRefused) as caught:
        asset_loader.load(url)
    assert asset_loader.refusals == [caught.value]
    return caught.value.code


@pytest.mark.parametrize(
    "url",
    ["file:///etc/hosts", "ftp://files.example.com/a", "/etc/hosts", "gopher://x"],
)
def test_no_other_source_exists(url) -> None:
    assert refusal(loader(), url) == "source_not_allowed"


def test_stored_files_come_from_the_composed_reader_only() -> None:
    file_id = uuid4()
    files = FakeFiles({file_id: LOGO})

    assert loader(files=files).load(f"stored-file:{file_id}").content == LOGO
    assert (
        refusal(loader(files=files, access=None), f"stored-file:{file_id}")
        == "file_not_available"
    )
    for url in (f"stored-file:{uuid4()}", "stored-file:../secret"):
        assert refusal(loader(files=files), url) == "file_not_available"
    assert refusal(loader(), f"stored-file:{file_id}") == "file_not_available"


def test_an_unexpected_failure_is_recorded_as_a_refusal(monkeypatch) -> None:
    def broken(self, url):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(AssetLoader, "_data", broken)
    assert refusal(loader(), "data:text/css,a") == "asset_invalid"


def test_data_assets_are_decoded_in_the_document() -> None:
    assert loader().load("data:image/png;base64,aGVsbG8=").content == b"hello"
    assert loader().load("data:image/png;base64,aGVsbG8=").media_type == "text/css"
    assert loader().load("data:text/css,a%7B%7D").content == b"a{}"
    assert refusal(loader(), "data:text/css;base64,!!!!") == "asset_invalid"


def test_size_and_count_limits() -> None:
    assert (
        refusal(loader(max_asset_bytes=2), "data:text/plain,abc") == "asset_too_large"
    )
    big = uuid4()
    assert (
        refusal(
            loader(files=FakeFiles({big: LOGO}), max_asset_bytes=2),
            f"stored-file:{big}",
        )
        == "file_not_available"
    )
    combined = loader(max_combined_bytes=5)
    combined.load("data:text/plain,abc")
    assert refusal(combined, "data:text/plain,def") == "asset_too_large"

    counted = loader(max_assets=1)
    counted.load("data:text/plain,a")
    counted.load("data:text/plain,a")  # the same asset is read once
    assert refusal(counted, "data:text/plain,b") == "too_many_assets"


def test_the_time_limit_refuses() -> None:
    expired = AssetLoader(AssetPolicy(), files=None, deadline=time.monotonic() - 1)
    assert refusal(expired, "data:text/plain,a") == "time_limit"


def test_settings_become_the_policy() -> None:
    registered = {
        s.key: s
        for s in settings_resolver.all_specs()
        if s.domain == "document_rendering"
    }
    assert "allowed_asset_addresses" not in registered

    values = {key: spec.default for key, spec in registered.items()}
    values["max_pages"] = 7
    assert pdf_policy(values.__getitem__).max_pages == 7


def test_failed_loads_count_and_a_refused_document_loads_nothing_more() -> None:
    for prefix in ("", "optional:"):
        limited = loader(max_assets=2)
        for n in range(100):
            with pytest.raises(_Skipped if prefix else PdfRefused, match=""):
                limited.load(f"{prefix}stored-file:{uuid4()}")
        assert len(limited.refusals) == (0 if prefix else 1)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/a.png",
        "http://localhost:8080/a.png",
        "https://assets.example.com/brand/a.png",
        "//assets.example.com/a.png",
        "file:///etc/hosts",
        "ftp://example.com/a.png",
    ],
)
def test_nothing_is_loaded_from_an_address(url) -> None:
    assert refusal(loader(), url) == "source_not_allowed"


@pytest.mark.parametrize(
    "url",
    [
        "https://user:PASSW0RD@assets.example.com/brand/a.png",
        "https://assets.example.com/brand/a.png?sig=SECRET2",
        "https://user:PASSW0RD@assets.example.com:bad/brand/a.png",
        "https://assets.example.com:PASSW0RD/brand/a.png",
        "https:user:PASSW0RD@assets.example.com/brand/a.png",
        "gopher:user:PASSW0RD@example.com",
    ],
)
def test_no_password_or_signed_query_is_written_anywhere(url, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    for marked in (url, f"optional:{url}"):
        attempt = loader()
        expected = _Skipped if marked.startswith("optional:") else PdfRefused
        with pytest.raises(expected, match="") as caught:
            attempt.load(marked)
        written = str(caught.value) + str(attempt.omitted) + caplog.text
        written += "".join(str(r) + str(r.__cause__) for r in attempt.refusals)
        assert "PASSW0RD" not in written and "SECRET2" not in written
        for refused in attempt.refusals:
            assert refused.__cause__ is None


def test_the_files_contract_kit_finds_a_careless_reader() -> None:
    mine, theirs = uuid4(), uuid4()

    class Careless:
        def read(self, access, file_id, *, max_bytes):
            return b"content"

    asked: list[int] = []

    class Careful(FakeFiles):
        def read(self, access, file_id, *, max_bytes):
            asked.append(max_bytes)
            return super().read(access, file_id, max_bytes=max_bytes)

    ids = {"readable": mine, "other_organisation": theirs, "unknown": uuid4()}
    assert file_assets_violations(Careful({mine: b"xy"}), ACCESS, **ids) == ()
    assert max(asked) == AssetPolicy().max_asset_bytes
    assert len(file_assets_violations(Careless(), ACCESS, **ids)) == 3


_HOSTILE_CHILD = """
import json, struct, sys, time
def frame(header, body=b""):
    sys.stdout.buffer.write(struct.pack(">II", len(header), len(body)) + header + body)
    sys.stdout.buffer.flush()
frame(HEADER)
time.sleep(5)
"""


@pytest.mark.parametrize(
    "header",
    [
        b"[" * 50_000,
        b'{"op":"done"}',
        b'{"op":"done","pages":"many"}',
        b'{"op":"done","pages":[1]}',
        b'{"op":"anything"}',
        b"[1]",
        b"not json",
    ],
    ids=["deep", "no-pages", "text-pages", "list-pages", "unknown", "array", "junk"],
)
def test_a_malformed_child_reply_is_one_refusal(header, monkeypatch) -> None:
    monkeypatch.setattr(
        render_process, "_START", _HOSTILE_CHILD.replace("HEADER", repr(header))
    )

    with pytest.raises(PdfRefused) as caught:
        make_pdf("x", policy=PdfPolicy(time_limit_seconds=3))

    assert caught.value.code in {"render_failed", "resource_limit"}
    assert caught.value.__cause__ is None
