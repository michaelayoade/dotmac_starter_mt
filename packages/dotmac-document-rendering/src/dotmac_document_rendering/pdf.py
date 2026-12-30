"""The general PDF maker: complete HTML in, PDF bytes or a clear refusal out.

It needs the ``pdf`` extra (WeasyPrint and its system libraries). Every render,
small or large, runs in a child process of its own that is killed when it passes
its time limit; on Linux its memory is limited too. The child has no network and
asks this process for each asset, so the rule in :class:`AssetLoader` is applied
here. One refusal refuses the whole document.

An asset is required unless the template writes ``optional:`` before its
reference. A required asset that cannot be loaded or used refuses the document;
an optional one is left out and listed in :attr:`MadePdf.omitted`. Nothing is
left out silently.

The HTML must come from the calling module's templates. The limits bound what it
can cost; they do not make arbitrary markup meaningful or trustworthy.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from typing import Final

from dotmac_document_rendering.assets import (
    AssetAccess,
    AssetLoader,
    AssetPolicy,
    FileAssets,
    OmittedAsset,
    PdfRefused,
)
from dotmac_document_rendering.contracts_v3 import DATA_ONLY_RESOURCE_POLICY
from dotmac_document_rendering.render_process import render_in_child

_MEGABYTE: Final = 1024 * 1024


@dataclass(frozen=True, slots=True)
class PdfPolicy:
    assets: AssetPolicy = field(default_factory=AssetPolicy)
    max_html_bytes: int = 2 * 1024 * 1024
    max_pages: int = 200
    max_output_bytes: int = 16 * 1024 * 1024
    time_limit_seconds: int = 30
    memory_limit_mb: int = 1024
    max_concurrent_renders: int = 4


@dataclass(frozen=True, slots=True)
class MadePdf:
    payload: bytes
    pages: int
    fingerprint: str  # "sha256:<hex>" of the bytes
    omitted: tuple[OmittedAsset, ...] = ()


def make_pdf(
    html: str,
    *,
    policy: PdfPolicy | None = None,
    files: FileAssets | None = None,
    access: AssetAccess | None = None,
) -> MadePdf:
    """Make one PDF, or raise :class:`PdfRefused` and produce nothing.

    Stored files are read only when both ``files`` and ``access`` are given.
    """
    policy = policy or PdfPolicy()
    encoded = html.encode("utf-8")
    if len(encoded) > policy.max_html_bytes:
        raise PdfRefused("document_too_large", "the document is larger than allowed")
    loader = AssetLoader(
        policy.assets,
        files=files,
        access=access,
        deadline=time.monotonic() + policy.time_limit_seconds,
    )
    payload, pages = render_in_child(
        encoded,
        loader,
        max_pages=policy.max_pages,
        max_output_bytes=policy.max_output_bytes,
        memory_bytes=policy.memory_limit_mb * _MEGABYTE,
        max_concurrent=policy.max_concurrent_renders,
    )
    return MadePdf(
        payload,
        pages,
        f"sha256:{hashlib.sha256(payload).hexdigest()}",
        tuple(loader.omitted.values()),
    )


class WeasyPrintEngine:
    """The shipped engine for the invoice and statement renderers.

    Loads ``data:`` assets only, so it satisfies both ``PdfEngine`` and
    ``PdfEngineV3``.
    """

    code = "weasyprint"
    resource_policy = DATA_ONLY_RESOURCE_POLICY

    @property
    def version(self) -> str:
        try:
            return version("weasyprint")
        except PackageNotFoundError:
            raise PdfRefused(
                "engine_unavailable", "no PDF engine is installed on this system"
            ) from None

    def render_pdf(self, html: str, *, deadline_seconds: float) -> bytes:
        seconds = max(1, int(deadline_seconds))
        started = time.monotonic()
        try:
            return make_pdf(html, policy=PdfPolicy(time_limit_seconds=seconds)).payload
        except PdfRefused as exc:
            late = time.monotonic() - started >= seconds
            if exc.code == "time_limit" or (exc.code == "resource_limit" and late):
                raise TimeoutError(str(exc)) from exc
            raise


__all__ = ["MadePdf", "PdfPolicy", "WeasyPrintEngine", "make_pdf"]
