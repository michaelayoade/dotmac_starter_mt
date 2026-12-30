"""Issued documents here: where their bytes are kept, and how a message carries
one. No relay worker runs in this application; the resolver is what one would
use."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from dotmac_document_rendering import ATTACHMENT_KIND, issued_attachment
from dotmac_document_rendering.files_link import issued_store
from dotmac_files import (
    application_storage,
)
from dotmac_files.own import sent_attachment
from dotmac_kernel.delivery_relay import (
    AttachmentResolverRegistry,
    install_attachment_resolvers,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_reporting.emailing import ATTACHMENT_KIND as REPORT_FILE
from dotmac_reporting.emailing import export_attachment

from app.example import quote_link

_OWNER: Final = "example_issued"

module = ModuleManifest(
    code=_OWNER,
    version="0.1.0",
    core=False,
    dependencies=("document_rendering", "files"),
)


def install() -> None:
    # the link with files said where; each module's papers follow at the start
    files = issued_store()
    assert files is not None  # this application said its storage
    quote_link.install()
    declared: Iterable[tuple[str, str, Any]] = (
        (_OWNER, ATTACHMENT_KIND, issued_attachment(files)),
        # the files staff send with an inbox reply
        ("files", "stored_file", sent_attachment),
        # a report file a person e-mails outside
        ("reporting", REPORT_FILE, export_attachment(application_storage())),
    )
    install_attachment_resolvers(AttachmentResolverRegistry(declared))


__all__ = ["install", "module"]
