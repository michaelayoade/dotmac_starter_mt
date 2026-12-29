"""Runs one render in a child process with hard time and memory limits.

The parent keeps the asset rule: the child asks for an address, the parent
decides, loads and answers. The child is killed when the time is up.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final

from dotmac_document_rendering.assets import AssetLoader, PdfRefused
from dotmac_document_rendering.wire import Closed, receive, send

_START: Final = (
    "import json, sys; sys.path[:0] = json.loads(sys.argv[1]); "
    "from dotmac_document_rendering.render_child import main; main()"
)
# Only what the graphics libraries need to be found.
_INHERITED: Final = ("DYLD_FALLBACK_LIBRARY_PATH", "LD_LIBRARY_PATH")
# The child's whole view of fonts, so no document depends on the server's.
_FONTS: Final = Path(__file__).with_name("fonts") / "fonts.conf"
_running = 0
_count = threading.Lock()
_MESSAGES: Final = {
    "busy": "too many documents are being made; try again",
    "engine_unavailable": "no PDF engine is installed on this system",
    "sandbox_unavailable": "this system cannot confine the renderer",
    "too_many_pages": "the document has too many pages",
    "output_too_large": "the PDF is larger than allowed",
    "resource_limit": "making the document passed its time or memory limit",
    "render_failed": "the document could not be made",
    "local_font": "a template may not use a font installed on the server",
}


def _refusal(code: object) -> PdfRefused:
    known = str(code) if str(code) in _MESSAGES else "render_failed"
    return PdfRefused(known, _MESSAGES[known])


@contextmanager
def _slot(limit: int) -> Iterator[None]:
    """At most ``limit`` renders at once in this process; no waiting."""
    global _running
    with _count:
        if _running >= limit:
            raise _refusal("busy")
        _running += 1
    try:
        yield
    finally:
        with _count:
            _running -= 1


def _environment(private: str) -> dict[str, str]:
    from os import environ

    kept = {name: environ[name] for name in _INHERITED if name in environ}
    return {
        **kept,
        "FONTCONFIG_FILE": str(_FONTS),
        "HOME": private,
        "TMPDIR": private,
        "LANG": "C.UTF-8",
    }


def render_in_child(
    html: bytes,
    loader: AssetLoader,
    *,
    max_pages: int,
    max_output_bytes: int,
    memory_bytes: int,
    max_concurrent: int,
) -> tuple[bytes, int]:
    """Return ``(pdf, pages)`` or raise :class:`PdfRefused`."""
    loader.remaining()
    # Everything the engine writes goes into a folder that goes with the render.
    with _slot(max_concurrent), tempfile.TemporaryDirectory() as private:
        return _run(
            html,
            loader,
            private,
            {
                "max_pages": max_pages,
                "max_output_bytes": max_output_bytes,
                "memory_bytes": memory_bytes,
            },
        )


def _run(
    html: bytes, loader: AssetLoader, private: str, limits: dict[str, int]
) -> tuple[bytes, int]:
    seconds = loader.remaining()
    child = subprocess.Popen(  # noqa: S603 - fixed program, no shell
        [sys.executable, "-I", "-c", _START, json.dumps(sys.path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=_environment(private),
        cwd=private,
        close_fds=True,
        start_new_session=True,
    )
    killed = threading.Event()

    def kill() -> None:
        killed.set()
        child.kill()

    timer = threading.Timer(seconds, kill)
    timer.daemon = True
    timer.start()
    # An address is at most the document itself, re-encoded.
    largest = max(limits["max_output_bytes"], 4 * len(html) + 65536)
    try:
        assert child.stdin is not None and child.stdout is not None
        # The child's own end comes a little after the parent's.
        send(child.stdin, {**limits, "seconds": math.ceil(seconds) + 2}, html)
        while True:
            message, body = receive(child.stdout, max_body=largest)
            if killed.is_set():
                raise _refusal("resource_limit")
            operation = message.get("op")
            if operation == "done":
                return body, int(message["pages"])
            if operation == "failed":
                raise _refusal(message.get("code"))
            url = body.decode("utf-8", "replace")
            if operation == "unusable":
                loader.unusable(url)
            elif operation == "fetch":
                try:
                    asset = loader.load(url)
                except Exception:  # recorded by the loader
                    asset = None
                if asset is None:
                    if not loader.refusals:
                        send(child.stdin, {"ok": False})
                else:
                    send(
                        child.stdin,
                        {"ok": True, "type": asset.media_type},
                        asset.content,
                    )
            else:
                raise _refusal("render_failed")
            # The first refusal of a required asset ends the render at once.
            if loader.refusals:
                raise loader.refusals[0]
    except (Closed, OSError):
        # It died without an answer: killed for time, or out of memory.
        raise _refusal("resource_limit") from None
    except PdfRefused:
        raise
    except Exception:
        # Whatever else a child sends is one refusal, never its own error.
        raise _refusal("render_failed") from None
    finally:
        timer.cancel()
        child.kill()
        child.wait()
        for stream in (child.stdin, child.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


__all__ = ["render_in_child"]
