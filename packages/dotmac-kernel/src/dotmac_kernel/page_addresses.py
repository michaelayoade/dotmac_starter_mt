"""Where a record's page is, for who has no request: lists, mails, reminders.

The application chooses the prefix of its staff pages, so a module says what a
thing IS (its kind, or its own page's path below that prefix) and the address is
put together here. The outside address for mail is the app's own, from the brand
setting ``app_url``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Final
from urllib.parse import quote, urlsplit
from uuid import UUID

from dotmac_kernel.branding import load_branding
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import LocalizedText

#: The facet the staff pages are served on.
STAFF_FACET: Final = "staff_admin"
#: Said wherever something cannot go out because of it.
ADDRESS_NOT_SET: Final = LocalizedText(
    "kernel.address_not_set", "The address of this application isn't set"
)

_PREFIX: list[str] = []
_KIND_PAGES: dict[str, str] = {}
_EXPECTED: set[tuple[str, str]] = set()
#: Pages a notice names by route: name -> (facet, path below its prefix).
_ROUTE_PAGES: dict[str, tuple[str, str]] = {}
_EXPECTED_ROUTES: set[str] = set()
#: Of those, the ones named for somebody who is not staff.
_OUTSIDE_ROUTES: set[str] = set()
#: Prefixes of the other facets (the portals).
_FACET_PREFIXES: dict[str, str] = {}


def set_staff_prefix(prefix: str) -> None:
    """Said by the application's assembly."""
    _PREFIX[:] = [prefix.rstrip("/")]


def set_facet_prefix(facet: str, prefix: str) -> None:
    """Said by the application's assembly, for each web facet."""
    if facet == STAFF_FACET:
        set_staff_prefix(prefix)
    else:
        _FACET_PREFIXES[facet] = prefix.rstrip("/")


def set_route_page(route: str, path: str, *, facet: str = STAFF_FACET) -> None:
    """Said by the web part that has the route: the name a notice may use."""
    _ROUTE_PAGES[route] = (facet, path)


#: The sign-in page of each web facet and portal audience this app mounts.
_SIGN_IN: dict[str, str] = {}


def set_sign_in_pages(pages: Mapping[str, str]) -> None:
    """Said by the application when its web surfaces are built: the whole path
    of each sign-in page, by facet and by portal audience."""
    _SIGN_IN.clear()
    _SIGN_IN.update(pages)


def sign_in_pages() -> dict[str, str]:
    return dict(_SIGN_IN)


def sign_in_address(db: Any, tenant_id: UUID, who: str) -> str:
    """The sign-in page's address for what goes outside, "" where the app has no
    such page or its address is not set."""
    path, base = _SIGN_IN.get(who, ""), app_address(db, tenant_id)
    return f"{base}{path}" if path and base else ""


def _prefix(facet: str) -> str:
    if facet == STAFF_FACET:
        return _PREFIX[0] if _PREFIX else ""
    return _FACET_PREFIXES.get(facet, "")


@dataclass(frozen=True, slots=True)
class NoticePage:
    """What a notice links to: a named route, or a kind of record, and the
    record. Never an address: delivery makes it for whoever reads it. It is a
    page for staff; a customer or applicant gets ``outside``, or no link."""

    route: str = ""
    kind: str = ""
    #: A record page a declaration already names (``{subject_id}`` in it).
    link: str = ""
    record: str = ""
    query: str = ""
    outside: NoticePage | None = None

    def of(self, record: str) -> NoticePage:
        return replace(self, record=record)


def notice_page(route: str, *, query: str = "", outside: str = "") -> NoticePage:
    """A module's named page, declared where the notice is: the app's start
    refuses one that no route answers."""
    _EXPECTED_ROUTES.add(route)
    other = None
    if outside:
        _EXPECTED_ROUTES.add(outside)
        _OUTSIDE_ROUTES.add(outside)
        other = NoticePage(route=outside)
    return NoticePage(route=route, query=query, outside=other)


def reader_page(page: NoticePage, *, staff: bool) -> str:
    """The local path of ``page`` for this reader; "" where they have none.
    Somebody who isn't staff only ever gets a named route of another facet."""
    if not staff:
        other = page.outside
        if other is None:
            return ""
        facet = _ROUTE_PAGES.get(other.route, (STAFF_FACET, ""))[0]
        if facet == STAFF_FACET:
            return ""
        return reader_page(other, staff=True)
    if page.route:
        facet, path = _ROUTE_PAGES.get(page.route, (STAFF_FACET, ""))
        path = path.replace("{record_id}", quote(page.record, safe=""))
        path = f"{_prefix(facet)}{path}" if path else ""
    else:
        path = page_of(page.record, kind=page.kind, link=page.link)
    return f"{path}?{page.query}" if path and page.query else path


def set_kind_page(kind: str, address: str) -> None:
    """Said by a resource that has a record page: its list's address."""
    _KIND_PAGES[kind] = address


def expect_page(*, kind: str = "", link: str = "") -> None:
    """A page something will send people to: the app's start checks it."""
    _EXPECTED.add((kind, link))


def page_of(record_id: str, *, kind: str = "", link: str = "") -> str:
    """The local path, with the app's prefix; "" where there is no such page.
    ``link`` is a path below the prefix with ``{subject_id}`` in it."""
    key = quote(record_id, safe="")
    if kind:
        address = _KIND_PAGES.get(kind)
        path = "" if address is None else f"{address}/{key}"
    else:
        path = link.format(subject_id=key) if link else ""
    return f"{_PREFIX[0] if _PREFIX else ''}{path}" if path else ""


def usable_address(value: object) -> str:
    """``value`` as this application's own address, without a closing slash; ""
    where it is none. A developer's local address counts. ``example.com``, once
    the made-up default, never does."""
    base = str(value or "").strip().rstrip("/")
    try:
        parts = urlsplit(base)
    except ValueError:  # "http://[": not an address, not a failing page
        return ""
    made_up = (None, "example.com", "www.example.com")
    if parts.scheme not in ("http", "https") or parts.hostname in made_up:
        return ""
    return base


APP_ADDRESS: Final = SettingSpec(
    domain=SettingDomain("installation"),
    key="app_address",
    value_type=SettingValueType("string"),
    default="",
    label="The application's address",
    owned_by="installation.address",
    change_in="Health",
)
register_specs([APP_ADDRESS])


def checked_address(value: object) -> str:
    """What a person typed, as the address; "" where it isn't a plain one (no
    name and password, no question or anchor)."""
    base = usable_address(value)
    if not base:
        return ""
    parts = urlsplit(base)
    if parts.username or parts.password or parts.query or parts.fragment:
        return ""
    if " " in base:
        return ""
    return base


def typed_address(db: Any) -> str:
    """The installation's value, entered on its own screen. One for the whole
    installation: a company's own setting is never read."""
    return usable_address(resolve(db, APP_ADDRESS, tenant_id=None))


def app_address(db: Any, tenant_id: UUID) -> str:
    """This application's address for what goes outside, "" where it is not set
    (typed on the installation's Health screen, or ``BRAND_APP_URL``). With "",
    nothing that carries a link may go out."""
    return typed_address(db) or usable_address(
        load_branding(db, tenant_id).get("app_url")
    )


def outside_address(db: Any, tenant_id: UUID, path: str) -> str:
    """The path as a whole address; the bare path where the app's address is not
    set, which is good on a page here and nowhere else."""
    base = app_address(db, tenant_id)
    if not path or not base:
        return path
    return f"{base}{path}"


def unanswered_pages(
    paths: frozenset[str], records: frozenset[str] = frozenset()
) -> tuple[str, ...]:
    """What was expected and no route answers, given the app's GET paths. A page
    of a part this app doesn't serve is not expected of it. ``records`` are the
    kinds the app serves a record page for: each needs its address, or nothing
    that names one by its kind links to it."""

    def shape(path: str) -> str:
        return re.sub(r"\{[^}]*\}", "{}", path)

    served = {shape(path) for path in paths}
    prefix = _PREFIX[0] if _PREFIX else ""
    missing = [
        f"{kind} (a record page with no address)"
        for kind in sorted(records - _KIND_PAGES.keys())
    ]
    for kind, link in sorted(_EXPECTED):
        if kind:
            address = _KIND_PAGES.get(kind)
            if address is None:
                continue
            link = f"{address}/{{subject_id}}"
        below = f"{prefix}/{link.strip('/').split('/', 1)[0]}/"
        if not any(path.startswith(below) for path in served):
            continue
        if shape(prefix + link) not in served:
            missing.append(prefix + link)
    for route in sorted(_EXPECTED_ROUTES):
        if route not in _ROUTE_PAGES:
            missing.append(f"{route} (a notice names it)")
            continue
        facet, path = _ROUTE_PAGES[route]
        whole = _prefix(facet) + path
        below = f"{_prefix(facet)}/{path.strip('/').split('/', 1)[0]}"
        if any(p == below or p.startswith(f"{below}/") for p in served):
            if shape(whole) not in served:
                missing.append(whole)
    for route in sorted(_OUTSIDE_ROUTES):
        if _ROUTE_PAGES.get(route, ("", ""))[0] == STAFF_FACET:
            missing.append(f"{route} (a staff page named for an outsider)")
    return tuple(missing)


__all__ = [
    "ADDRESS_NOT_SET",
    "STAFF_FACET",
    "NoticePage",
    "app_address",
    "expect_page",
    "notice_page",
    "outside_address",
    "page_of",
    "reader_page",
    "set_facet_prefix",
    "set_kind_page",
    "set_route_page",
    "set_sign_in_pages",
    "set_staff_prefix",
    "sign_in_address",
    "sign_in_pages",
    "unanswered_pages",
    "usable_address",
]
