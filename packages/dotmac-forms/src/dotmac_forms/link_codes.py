"""What the link to a public form carries to whoever takes the answers: which
campaign, which advert and which page it came from.

A link says ``?c=<campaign code>&a=<advert reference>&p=<page>``; without ``p``
the page is the one the browser names. The module that takes the form reads them
among the answers as ``campaign_code``, ``advert_ref`` and ``page_ref``.
They are a visitor's words: only codes and a page's own address pass, never a
query string, so that no personal data rides along. A page is kept only on the
company's own hosts: a kept address is never one a visitor made up."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Any, Final
from urllib.parse import urlsplit

__all__ = ["ADVERT", "CAMPAIGN", "PAGE", "carried"]

CAMPAIGN: Final = "campaign_code"
ADVERT: Final = "advert_ref"
PAGE: Final = "page_ref"
_CAMPAIGN_CODE: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")
_REFERENCE: Final = re.compile(r"[A-Za-z0-9._:-]{1,120}")
_LONGEST: Final = 500


def _page(given: str, hosts: Collection[str]) -> str:
    try:
        parts = urlsplit(given.strip())
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or host not in hosts:
        return ""
    # without the login part, the query and the fragment
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return f"{parts.scheme}://{netloc}{parts.path}"[:_LONGEST]


def carried(
    given: Mapping[str, Any],
    referrer: str,
    *,
    hosts: Collection[str],
    short_names: bool = True,
) -> dict[str, str]:
    """From a link's query or a form's hidden fields; only what passes. A sent
    form is read by the long names only: ``c`` may be a question of its own."""

    def said(short: str, name: str) -> str:
        found = given.get(name) or (given.get(short) if short_names else None)
        return str(found or "").strip()

    out = {}
    code = said("c", CAMPAIGN).lower()
    if _CAMPAIGN_CODE.fullmatch(code):
        out[CAMPAIGN] = code
    advert = said("a", ADVERT)
    if _REFERENCE.fullmatch(advert):
        out[ADVERT] = advert
    if page := _page(said("p", PAGE) or referrer, hosts):
        out[PAGE] = page
    return out
