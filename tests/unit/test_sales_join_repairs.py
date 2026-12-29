"""The architect's points before the portal and the legal pages open."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_customers import legal, lists
from dotmac_customers.manifest import module
from dotmac_kernel import portal_auth


def test_the_legal_page_is_a_declared_public_route() -> None:
    (declared,) = module.public_routes
    assert [r.path for r in declared.router.routes] == ["/legal"]
    assert legal.PUBLIC_PATHS == {"/legal"}
    assert legal.public_router not in module.api_routers


@pytest.mark.parametrize("name", ["terms of use", "a/b", "Terms", ""])
def test_a_page_name_an_address_cannot_reach_is_not_one(name: str) -> None:
    assert legal._PAGE_NAME.fullmatch(name) is None


@pytest.mark.parametrize(
    ("given", "ends"),
    [({}, True), ({"keep": uuid4()}, False), ({"session_id": uuid4()}, False)],
)
def test_signing_out_everywhere_also_ends_a_link_already_sent(
    monkeypatch: pytest.MonkeyPatch, given: dict[str, object], ends: bool
) -> None:
    ended: list[object] = []
    monkeypatch.setattr(portal_auth, "_end_links", lambda db, a: ended.append(a))
    db = SimpleNamespace(execute=lambda statement: None)
    access = SimpleNamespace(tenant_id=uuid4(), id=uuid4())
    portal_auth.end_sessions(db, access, **given)  # type: ignore[arg-type]
    assert bool(ended) is ends


def test_both_buttons_name_who_signs_in_before() -> None:
    for action in (lists.END_SESSIONS, lists.WITHDRAW_SIGN_IN):
        assert action.counts is not None
        assert "{names}" in action.counted.default  # type: ignore[union-attr]
