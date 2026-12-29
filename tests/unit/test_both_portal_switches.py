"""A portal right can be held back by the module's setting or by the company's
switch, and either one alone closes it. Written new, not run."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.web_surfaces import CUSTOMER

_BY_SETTING = "made.thing.customer.read"
_BY_COMPANY = "other.thing.customer.read"


@pytest.mark.parametrize("setting", [False, True])
@pytest.mark.parametrize("company", [False, True])
def test_each_switch_closes_its_own_right(
    monkeypatch: pytest.MonkeyPatch, setting: bool, company: bool
) -> None:
    monkeypatch.setattr(
        portal_auth, "audience_rights", lambda _: {_BY_SETTING, _BY_COMPANY}
    )
    monkeypatch.setattr(portal_auth, "_SWITCHED", {("made", CUSTOMER): object()})
    monkeypatch.setattr(portal_auth, "resolve", lambda *_, **__: setting)
    monkeypatch.setattr(
        portal_auth,
        "closed_rights",
        lambda *_: set() if company else {_BY_COMPANY},
    )
    held = portal_auth.open_rights(object(), uuid4(), CUSTOMER)
    assert (_BY_SETTING in held) is setting
    assert (_BY_COMPANY in held) is company
