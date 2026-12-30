"""The child process that runs the PDF engine. Started by ``render_process``.

It has no database connection, an almost empty environment and no network: every
asset is asked of the parent. It ends itself when its time is up, so it cannot
outlive a parent that died. On Linux the memory limit is a kernel limit, socket
calls are refused by a kernel filter and other processes cannot be read.
Elsewhere (macOS) there is no memory limit, only Python's own socket calls are
refused and nothing hides other processes. A Linux system on which any of these
cannot be set up renders nothing.
"""

from __future__ import annotations

import ctypes
import logging
import platform
import resource
import signal
import struct
import sys
from typing import IO, Any, ClassVar, Final

from dotmac_kernel.monitoring.logs import closed_handler

from dotmac_document_rendering.content import Unusable, decode
from dotmac_document_rendering.wire import receive, send

# Never resolves; it only makes a relative reference reach the loader.
_BASE_URL: Final = "https://asset.invalid/"
_LINK_SCHEMES: Final = ("http:", "https:", "mailto:", "tel:")
# The engine's messages for an asset it received and then dropped.
_UNUSABLE: Final = (
    "Failed to load image",
    "Failed to load stylesheet",
    "Failed to render SVG image",
)
# machine: (audit architecture, socket, connect)
_SYSCALLS: Final = {
    "x86_64": (0xC000003E, 41, 42),
    "aarch64": (0xC00000B7, 198, 203),
}
_IO_URING_SETUP: Final = 425
# The same numbers on both machines.
_LANDLOCK_CREATE_RULESET: Final = 444
_LANDLOCK_RESTRICT_SELF: Final = 446
_LANDLOCK_MAKE_BLOCK_DEVICE: Final = 1 << 11
_NO_NEW_PRIVILEGES: Final = 38
_MAX_ASSET_FRAME: Final = 64 * 1024 * 1024


class _Unsent(logging.Filter):
    """Tells the parent which asset the engine dropped, and passes nothing on.

    A filter sees the record before any handler does; the address is one of its
    arguments, which the closed handler does not give out.
    """

    def __init__(self, outward: IO[bytes]) -> None:
        super().__init__()
        self.outward = outward

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if str(record.msg).startswith(_UNUSABLE) and isinstance(args, tuple):
            send(self.outward, {"op": "unusable"}, str(args[0]).encode("utf-8"))
        return False


def _refuse_sockets_in_the_kernel() -> None:
    """A seccomp filter: socket, connect and io_uring fail with EPERM."""
    arch, socket_call, connect_call = _SYSCALLS[platform.machine()]
    load, equal, at_least, give = 0x20, 0x15, 0x35, 0x06
    allow, deny = 0x7FFF0000, 0x00050000 | 1
    refused = [socket_call, connect_call, _IO_URING_SETUP]
    # (code, jump-if-true, jump-if-false, value); the last instruction denies.
    checks: list[tuple[int, int]] = [(equal, number) for number in refused]
    if platform.machine() == "x86_64":
        checks.append((at_least, 0x40000000))  # the x32 numbering
    program = [
        (load, 0, 0, 4),
        (equal, 1, 0, arch),
        (give, 0, 0, deny),
        (load, 0, 0, 0),
        *(
            (code, len(checks) - index, 0, value)
            for index, (code, value) in enumerate(checks)
        ),
        (give, 0, 0, allow),
        (give, 0, 0, deny),
    ]
    encoded = ctypes.create_string_buffer(
        b"".join(struct.pack("HBBI", *step) for step in program)
    )

    class _Program(ctypes.Structure):
        _fields_: ClassVar = [
            ("length", ctypes.c_ushort),
            ("filter", ctypes.c_void_p),
        ]

    described = _Program(len(program), ctypes.cast(encoded, ctypes.c_void_p))
    libc = ctypes.CDLL(None, use_errno=True)
    set_seccomp, filtering = 22, 2
    if libc.prctl(_NO_NEW_PRIVILEGES, 1, 0, 0, 0) or libc.prctl(
        set_seccomp, filtering, ctypes.byref(described), 0, 0
    ):
        raise OSError(ctypes.get_errno(), "the socket filter was not accepted")


def _shut_out_of_other_processes() -> None:
    """Enter a Landlock domain.

    A process in one cannot trace a process outside it, and reading another
    process's environment or memory through /proc is a trace. The one rule-less
    right handled here (making block devices) is incidental: a ruleset needs one.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    handled = ctypes.c_uint64(_LANDLOCK_MAKE_BLOCK_DEVICE)
    ruleset = libc.syscall(
        _LANDLOCK_CREATE_RULESET, ctypes.byref(handled), ctypes.sizeof(handled), 0
    )
    if (
        ruleset < 0
        or libc.prctl(_NO_NEW_PRIVILEGES, 1, 0, 0, 0)
        or libc.syscall(_LANDLOCK_RESTRICT_SELF, ruleset, 0)
    ):
        raise OSError(ctypes.get_errno(), "the process boundary was not accepted")
    libc.close(ruleset)


def _refuse_python_sockets(event: str, args: object) -> None:
    if event.startswith("socket."):
        raise PermissionError("the renderer has no network")


def _confine(memory_bytes: int, seconds: int) -> None:
    # The parent kills on time. These end a hung child whose parent has died;
    # neither signal has a handler, so the kernel ends the process even inside C.
    signal.alarm(seconds)
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 1))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.addaudithook(_refuse_python_sockets)
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
        _shut_out_of_other_processes()
        _refuse_sockets_in_the_kernel()


def _render(
    request: dict[str, Any], html: str, inward: IO[bytes], outward: IO[bytes]
) -> None:
    try:
        import weasyprint
        from weasyprint.text.fonts import FontConfiguration
        from weasyprint.urls import URLFetcher, URLFetcherResponse
    except (ImportError, OSError):
        send(outward, {"op": "failed", "code": "engine_unavailable"})
        return

    class _AssetFetcher(URLFetcher):
        def __init__(self) -> None:
            super().__init__(allowed_protocols=(), allow_redirects=False)

        # The base class's own loading is never called.
        def fetch(self, url: str, headers: object = None) -> Any:
            send(outward, {"op": "fetch"}, url.encode("utf-8"))
            answer, content = receive(inward, max_body=_MAX_ASSET_FRAME)
            if not answer.get("ok"):
                raise ValueError("asset refused")
            try:
                decode(content, answer["type"])
            except Unusable:
                send(outward, {"op": "unusable"}, url.encode("utf-8"))
                raise ValueError("asset unusable") from None
            return URLFetcherResponse(url, content, {"Content-Type": answer["type"]})

    class _Fonts(FontConfiguration):
        def add_font_face(self, rule_descriptors: Any, url_fetcher: Any) -> Any:
            if any(kind == "local" for kind, _url in rule_descriptors["src"]):
                send(outward, {"op": "failed", "code": "local_font"})
                raise ValueError("local font refused")
            return super().add_font_face(rule_descriptors, url_fetcher)

    # The engine writes whole addresses, passwords included, to its log. Nothing
    # it logs leaves this process, and the parent discards this process's output.
    log = logging.getLogger("weasyprint")
    log.addFilter(_Unsent(outward))
    log.addHandler(closed_handler(logging.NullHandler()))
    log.propagate = False
    log.disabled = False
    log.setLevel(logging.ERROR)

    fonts = _Fonts()
    laid_out = weasyprint.HTML(
        string=html, base_url=_BASE_URL, url_fetcher=_AssetFetcher()
    ).render(font_config=fonts)
    pages = len(laid_out.pages)
    if pages > request["max_pages"]:
        send(outward, {"op": "failed", "code": "too_many_pages"})
        return
    for page in laid_out.pages:
        # A link to a script or a local file does not go into the PDF.
        page.links[:] = [
            link
            for link in page.links
            if link[0] != "external"
            or (
                str(link[1]).lower().startswith(_LINK_SCHEMES)
                and not str(link[1]).startswith(_BASE_URL)
            )
        ]
    payload = laid_out.write_pdf()
    if len(payload) > request["max_output_bytes"]:
        send(outward, {"op": "failed", "code": "output_too_large"})
        return
    send(outward, {"op": "done", "pages": pages}, payload)


def main() -> None:
    inward, outward = sys.stdin.buffer, sys.stdout.buffer
    # A library that prints must not reach the protocol stream.
    sys.stdout = sys.stderr
    request, html = receive(inward, max_body=_MAX_ASSET_FRAME)
    try:
        _confine(request["memory_bytes"], request["seconds"])
    except (OSError, ValueError, KeyError):
        send(outward, {"op": "failed", "code": "sandbox_unavailable"})
        return
    try:
        _render(request, html.decode("utf-8"), inward, outward)
    except MemoryError:
        send(outward, {"op": "failed", "code": "resource_limit"})
    except Exception:
        send(outward, {"op": "failed", "code": "render_failed"})


__all__ = ["main"]
