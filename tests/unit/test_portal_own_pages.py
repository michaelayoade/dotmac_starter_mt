"""A page of one's own that is no record, as the portal offers it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.own_pages import OwnPage
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER, LocalizedText
from dotmac_portal import web

_NAME = LocalizedText("claims.page", "Mine")
_PAGE = OwnPage(
    "claims.mine", _NAME, (CUSTOMER,), ticks=lambda ctx: (), save=lambda ctx, t: None
)


def _asker(*, on: frozenset[str], audience: str = CUSTOMER, looking: bool = False):
    state = SimpleNamespace(surface_context=SimpleNamespace(enabled_modules=on))
    return SimpleNamespace(
        audience=audience,
        request=SimpleNamespace(state=state),
        person=SimpleNamespace(read_only=looking, on_behalf_of=None),
    )


def test_a_page_shows_to_its_audience_while_its_module_is_on(monkeypatch):
    monkeypatch.setattr(web, "active_contributions", lambda point: (_PAGE,))
    assert web._own_pages(_asker(on=frozenset({"claims"}))) == [_PAGE]
    assert web._own_pages(_asker(on=frozenset())) == []
    assert web._own_pages(_asker(on=frozenset({"claims"}), audience=RESELLER)) == []


def test_whoever_only_looks_on_changes_nothing():
    with pytest.raises(ForbiddenError):
        web._theirs_to_change(_asker(on=frozenset(), looking=True))


def test_a_page_is_read_or_ticked_and_ticks_are_saved():
    for said in (
        {},
        {"lines": lambda c, p: ((), False), "ticks": lambda c: ()},
        {"ticks": lambda c: ()},
    ):
        with pytest.raises(ValueError):
            OwnPage("claims.bad", _NAME, (CUSTOMER,), **said)
