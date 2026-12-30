"""What the three page types share: the person asking and their words."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dotmac_kernel.wording import load_words
from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from dotmac_staff_workspace import service
from dotmac_staff_workspace.list_words import WordBook
from dotmac_staff_workspace.page_words import page_words
from dotmac_staff_workspace.web import ACCESS, NO_STORE


@dataclass(frozen=True, slots=True)
class Asking:
    holds: Callable[[Any], bool]
    #: ``page_words`` in the tenant's words.
    words: dict[str, str]
    #: The word of a declaration of the page's own module.
    label: Callable[[Any], str]
    path: str


def asking(
    request: Request, db: Any, tenant: Any, party: Any, page: Any
) -> Asking | None:
    """``None`` (answer the one plain 404) for a person without the workspace or
    the page's right, or an app without wording."""
    holds = service.holds_for(db, tenant, party)
    registry = getattr(request.app.state, "wording_registry", None)
    if registry is None or not holds(ACCESS) or not holds(page.read):
        return None
    words = WordBook(registry, db, tenant.id, load_words)
    owner = page.code.partition(".")[0]
    return Asking(
        holds,
        page_words(words),
        lambda text: words.text(text, owner),
        str(request.url.path),
    )


def redirect(address: str) -> Response:
    return RedirectResponse(address, status_code=303, headers=dict(NO_STORE))


def private(response: Any) -> Any:
    response.headers.update(NO_STORE)
    return response
