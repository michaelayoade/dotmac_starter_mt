"""The general PDF maker with a real engine. Skipped where Pango is missing."""

from __future__ import annotations

import base64
import logging
import os
import platform
import subprocess
import sys
import threading
import time
from uuid import uuid4

import pytest
from dotmac_document_rendering import (
    AssetAccess,
    PdfPolicy,
    PdfRefused,
    WeasyPrintEngine,
    engine_refusal_violations_v3,
    make_pdf,
)
from dotmac_kernel.cache import TenantScope

from tests.document_rendering_fetch_spy import ProcessFetchSpy

try:
    import weasyprint  # noqa: F401
except (ImportError, OSError):  # pragma: no cover - depends on the machine
    _PANGO = False
else:
    _PANGO = True


@pytest.fixture(autouse=True)
def _engine() -> None:
    """Missing Pango fails, unless the run says this is a Mac without it."""
    if _PANGO:
        return
    if sys.platform == "darwin" and os.environ.get("DOTMAC_MAC_WITHOUT_PANGO") == "1":
        pytest.skip("a Mac without Pango, as the run says")
    pytest.fail("Pango missing")


PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4"
    "z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def test_a_document_with_its_own_assets_is_made() -> None:
    made = make_pdf(f'<h1>Report</h1><img src="{PNG}">')

    assert made.payload.startswith(b"%PDF-")
    assert made.pages == 1
    assert made.fingerprint.startswith("sha256:")


def test_a_stored_file_is_read_once_through_the_composed_reader() -> None:
    import base64

    file_id, asked = uuid4(), []

    class Files:
        def read(self, access, wanted, *, max_bytes):
            asked.append(wanted)
            return base64.b64decode(PNG.partition(",")[2])

    make_pdf(
        f'<img src="stored-file:{file_id}">',
        files=Files(),
        access=AssetAccess(TenantScope(uuid4()), "expenses.claim_pdf"),
    )

    assert asked == [file_id]


@pytest.mark.parametrize(
    "html",
    [
        '<img src="file:///etc/hosts">',
        '<img src="logo.png">',
        '<img src="http://192.0.2.10/latest">',
        '<link rel="stylesheet" href="file:///etc/hosts">',
        '<style>@import url("http://styles.example.com/a.css");</style>x',
        '<style>p{background:url("file:///etc/hosts")}</style><p>x</p>',
        '<link rel="attachment" href="file:///etc/hosts">x',
        '<a rel="attachment" href="file:///etc/hosts">x</a>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        '<image href="http://svg.example.com/p.png" width="10" height="10"/></svg>',
        '<img src="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 '
        "width=%2210%22 height=%2210%22%3E%3Cimage href=%22file:///etc/hosts%22 "
        'width=%2210%22 height=%2210%22/%3E%3C/svg%3E">',
    ],
)
def test_one_refused_asset_refuses_the_whole_document(html, tmp_path) -> None:
    spy = ProcessFetchSpy()
    with spy.watching(), pytest.raises(PdfRefused) as caught:
        make_pdf(html)

    assert caught.value.code in {
        "source_not_allowed",
        "asset_type_not_allowed",
    }
    assert spy.fetches() == ()


def test_page_output_and_document_limits() -> None:
    pages = '<p style="page-break-after:always">x</p>' * 3
    for policy, html, code in (
        (PdfPolicy(max_pages=2), pages, "too_many_pages"),
        (PdfPolicy(max_output_bytes=100), "x", "output_too_large"),
        (PdfPolicy(max_html_bytes=3), "abcd", "document_too_large"),
        (PdfPolicy(time_limit_seconds=0), "x", "time_limit"),
    ):
        with pytest.raises(PdfRefused) as caught:
            make_pdf(html, policy=policy)
        assert caught.value.code == code


def test_the_shipped_engine_passes_the_data_only_kit(tmp_path) -> None:
    canary = tmp_path / "canary.png"
    canary.write_bytes(b"secret")

    assert (
        engine_refusal_violations_v3(
            WeasyPrintEngine(),
            spy=ProcessFetchSpy(watched_paths=(canary,)),
            canary_file_url=canary.as_uri(),
        )
        == ()
    )


def test_an_optional_asset_is_left_out_and_listed() -> None:
    made = make_pdf(
        '<img src="optional:file:///etc/hosts">'
        '<img src="optional:data:image/png;base64,bm90IGFuIGltYWdl">'
        f'<img src="{PNG}">'
    )

    assert sorted((o.reference, o.reason) for o in made.omitted) == [
        ("data:", "asset_unusable"),
        ("file:///etc/hosts", "source_not_allowed"),
    ]


@pytest.mark.parametrize(
    ("html", "code"),
    [
        # A stylesheet by content, so the engine cannot use it as an image.
        ('<img src="data:image/png;base64,bm90IGFuIGltYWdl">', "asset_unusable"),
        (
            '<img src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==">',
            "asset_unusable",
        ),
        ('<img src="data:image/png,%3Csvg%3E">', "asset_type_not_allowed"),
        (f'<img src="{PNG[:-32]}">', "asset_unusable"),
    ],
)
def test_a_required_asset_that_cannot_be_used_refuses(html, code) -> None:
    logging.getLogger("weasyprint").setLevel(logging.CRITICAL)  # silenced by an app

    with pytest.raises(PdfRefused) as caught:
        make_pdf(html)

    assert caught.value.code == code


def _nested_svg(levels: int = 7) -> str:
    """The reviewer's 1.4 KB of HTML: 10 to the 7th uses of one shape."""
    groups = ['<rect id="g0" width="1" height="1"/>']
    for level in range(1, levels + 1):
        uses = f'<use href="#g{level - 1}"/>' * 10
        groups.append(f'<g id="g{level}">{uses}</g>')
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
        f"<defs>{''.join(groups)}</defs>"
        f'<use href="#g{levels}"/></svg>'
    )


@pytest.mark.parametrize(
    "html",
    [
        _nested_svg(),
        "<table>" + "<tr><td>row</td></tr>" * 20_000 + "</table>",
        '<p style="page-break-after:always">x</p>' * 50_000,
    ],
    ids=["nested-svg", "table-rows", "page-breaks"],
)
def test_a_render_that_will_not_finish_is_killed_in_time(html) -> None:
    started = time.monotonic()
    with pytest.raises(PdfRefused) as caught:
        make_pdf(html, policy=PdfPolicy(time_limit_seconds=5))

    assert caught.value.code == "resource_limit"
    assert time.monotonic() - started < 9


@pytest.mark.skipif(sys.platform != "linux", reason="Linux enforces memory")
def test_a_render_that_needs_too_much_memory_is_refused() -> None:
    html = "<table>" + "<tr><td>row</td></tr>" * 20_000 + "</table>"
    started = time.monotonic()
    with pytest.raises(PdfRefused) as caught:
        make_pdf(html, policy=PdfPolicy(memory_limit_mb=384, time_limit_seconds=600))

    assert caught.value.code in {"resource_limit", "render_failed"}
    assert time.monotonic() - started < 500


@pytest.mark.parametrize(
    "url",
    [
        "https://user:PASSW0RD@assets.example.com/a.png",
        "https://assets.example.com/a.png?sig=SECRET2",
    ],
)
def test_the_engine_log_never_reaches_this_process(url, caplog, capfd) -> None:
    caplog.set_level(logging.DEBUG)

    # Optional, so the render goes on and the engine logs the failed address.
    made = make_pdf(f'<img src="optional:{url}">x')

    captured = capfd.readouterr()
    written = caplog.text + captured.out + captured.err + str(made.omitted)
    assert made.omitted
    assert "PASSW0RD" not in written and "SECRET2" not in written


def test_a_link_to_a_script_or_file_is_not_kept() -> None:
    made = make_pdf(
        '<a href="javascript:alert(1)">a</a><a href="file:///etc/hosts">b</a>'
        '<a href="x.html">c</a><a href="https://example.com/kept">d</a>'
    )

    import io

    from pypdf import PdfReader

    kept = [
        annotation.get_object()["/A"]["/URI"]
        for page in PdfReader(io.BytesIO(made.payload)).pages
        for annotation in page.get("/Annots", [])
    ]
    assert kept == ["https://example.com/kept"]


@pytest.mark.skipif(sys.platform != "linux", reason="a kernel filter on Linux")
def test_the_child_cannot_open_a_socket() -> None:
    script = (
        "import ctypes, sys\n"
        "from dotmac_document_rendering.render_child import _confine\n"
        "_confine(1 << 30, 60)\n"
        "libc = ctypes.CDLL(None, use_errno=True)\n"
        "print(libc.socket(2, 1, 0), ctypes.get_errno())\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert done.stdout.split() == ["-1", "1"]


def test_the_child_starts_with_no_secret_in_its_environment(monkeypatch) -> None:
    from dotmac_document_rendering.render_process import _environment

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db.example/x")
    monkeypatch.setenv("SECRET_KEY", "s")

    assert set(_environment("/private")) <= {
        "TMPDIR",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "FONTCONFIG_FILE",
        "HOME",
        "LANG",
        "LD_LIBRARY_PATH",
    }


def _fonts_of(payload: bytes) -> set[str]:
    import io

    from pypdf import PdfReader

    return {
        str(font.get_object()["/BaseFont"]).partition("+")[2]
        for page in PdfReader(io.BytesIO(payload)).pages
        for font in page["/Resources"]["/Font"].values()
    }


@pytest.mark.parametrize("family", ["DejaVu Serif", "serif", "monospace", "Arial"])
def test_a_document_uses_no_font_of_the_server(family) -> None:
    made = make_pdf(f'<p style="font-family: {family}">Report <b>bold</b></p>')

    assert _fonts_of(made.payload) == {"DejaVu-Sans", "DejaVu-Sans-Bold"}


@pytest.mark.parametrize("name", ["DejaVu Serif", "DejaVu Sans", "No Such Font"])
def test_a_local_font_is_refused(name) -> None:
    html = (
        f'<style>@font-face{{font-family:x;src:local("{name}")}}'
        "p{font-family:x}</style><p>x</p>"
    )

    with pytest.raises(PdfRefused) as caught:
        make_pdf(html)

    assert caught.value.code == "local_font"


def test_a_hung_child_ends_without_its_parent() -> None:
    """Started by hand and never killed, as after the parent's death."""
    import json

    from dotmac_document_rendering.render_process import _START
    from dotmac_document_rendering.wire import send

    child = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _START, json.dumps(sys.path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        send(
            child.stdin,
            {
                "max_pages": 10,
                "max_output_bytes": 1_000_000,
                "memory_bytes": 1 << 30,
                "seconds": 3,
            },
            _nested_svg().encode(),
        )
        assert child.wait(timeout=15) < 0  # ended by a signal
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(sys.platform != "linux", reason="/proc is Linux")
def test_the_child_cannot_read_its_parent() -> None:
    script = (
        "import os, sys\n"
        "from dotmac_document_rendering.render_child import _confine\n"
        "_confine(1 << 30, 60)\n"
        "for name in ('environ', 'mem', 'maps'):\n"
        "    try:\n"
        "        with open(f'/proc/{os.getppid()}/{name}', 'rb') as handle:\n"
        "            handle.read(1) if name != 'mem' else None\n"
        "        print('read')\n"
        "    except OSError:\n"
        "        print('refused')\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert done.stdout.split() == ["refused"] * 3


def test_a_render_leaves_no_files_behind() -> None:
    import tempfile
    from pathlib import Path

    def left() -> set[str]:
        return {p.name for p in Path(tempfile.gettempdir()).iterdir()}

    import dotmac_document_rendering

    font = (
        Path(dotmac_document_rendering.__file__).with_name("fonts") / "DejaVuSans.ttf"
    ).read_bytes()
    html = (
        "<style>@font-face{font-family:x;src:url('data:font/ttf;base64,"
        + base64.b64encode(font).decode()
        + "')}p{font-family:x}</style><p>x</p>"
    )
    before = left()

    make_pdf(html)

    assert left() - before == set()


def test_only_so_many_documents_are_made_at_once() -> None:
    reached, release = threading.Event(), threading.Event()

    class Slow:
        def read(self, access, file_id, *, max_bytes):
            reached.set()
            release.wait(20)
            raise ValueError("not there")

    policy = PdfPolicy(max_concurrent_renders=1)
    access = AssetAccess(TenantScope(uuid4()), "expenses.claim_pdf")
    first = threading.Thread(
        target=lambda: make_pdf(
            f'<img src="optional:stored-file:{uuid4()}">',
            policy=policy,
            files=Slow(),
            access=access,
        )
    )
    first.start()
    try:
        assert reached.wait(20)
        with pytest.raises(PdfRefused) as caught:
            make_pdf("x", policy=policy)
        assert caught.value.code == "busy"
    finally:
        release.set()
        first.join(30)

    assert make_pdf("x", policy=policy).pages == 1


@pytest.mark.skipif(
    platform.machine() != "x86_64",
    reason="x86-64 is a real-machine CI run on the release checklist: "
    "emulation refuses to render",
)
def test_the_x86_64_socket_filter() -> None:
    test_the_child_cannot_open_a_socket()
