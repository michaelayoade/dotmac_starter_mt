"""Which channel a template may be written for: those of the connections that
are set up, and the two that are read and not sent; never a typed one."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_template_studio.layout import LAYOUT_CHANNEL
from dotmac_template_studio.notices import SCREEN, choosable, installed_channels

DOCUMENT: Final = "document"


def offered(db: Session, tenant_id: UUID) -> dict[str, str]:
    """``{code: name}``. The screen and the layout send through no connection.
    An app with nothing that sets connections up offers its installed
    channels."""
    found = {
        code: one.label
        for code, one in choosable(db, tenant_id, installed_channels()).items()
    }
    found.setdefault(SCREEN, "On screen")
    # terms and other text that is read, as a confirmed order's: nothing is sent
    found.setdefault(DOCUMENT, "Document")
    found[LAYOUT_CHANNEL] = "E-mail layout"
    return found


__all__ = ["offered"]
