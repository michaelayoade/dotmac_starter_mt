"""A payment reference is asked only at its own account (D-654)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import payments as integrator
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payments import references, references_provider
from dotmac_payments.integration_link import _Integrator


@pytest.fixture(autouse=True)
def _linked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(references_provider, "partner", lambda code: _Integrator())


def _chosen(monkeypatch, chosen, *, live=True, accounts=None) -> SimpleNamespace:
    named = accounts or {}
    monkeypatch.setattr(
        integrator,
        "status_connection",
        stand_in(integrator.status_connection, lambda db, **kw: chosen),
    )
    monkeypatch.setattr(
        integrator,
        "connection_facts",
        stand_in(integrator.connection_facts, lambda db, **kw: ("X", live)),
    )
    monkeypatch.setattr(
        integrator,
        "account_named",
        stand_in(
            integrator.account_named,
            lambda db, **kw: named.get(kw["connection_id"], ""),
        ),
    )
    return SimpleNamespace(db=None, tenant_id=uuid4())


def test_the_connection_that_gave_it_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    issuer = uuid4()
    ctx = _chosen(monkeypatch, issuer)
    assert references._fits(ctx, issuer, True) == issuer


@pytest.mark.parametrize(
    ("live", "theirs", "found"),
    [
        (True, "m-1", True),
        (True, "m-2", False),
        (False, "m-1", False),
        (True, "", False),
    ],
)
def test_another_connection_only_of_the_same_account(
    monkeypatch: pytest.MonkeyPatch, live: bool, theirs: str, found: bool
) -> None:
    issuer, chosen = uuid4(), uuid4()
    ctx = _chosen(
        monkeypatch, chosen, live=live, accounts={issuer: "m-1", chosen: theirs}
    )
    assert references._fits(ctx, issuer, True) == (chosen if found else None)


def test_once_found_it_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    kept = uuid4()
    ctx = _chosen(monkeypatch, uuid4())
    row = SimpleNamespace(connection_id=kept, issued_by_connection_id=kept, live=True)
    assert references._asked_of(ctx, row) == kept


@pytest.mark.parametrize(
    ("on", "status", "silent"),
    [
        (False, "answered", True),
        (True, "not_checked", True),
        (True, "waiting", True),
        (True, "answered", False),
    ],
)
def test_one_that_is_off_or_silent_can_be_ended_by_a_word(
    monkeypatch: pytest.MonkeyPatch, on: bool, status: str, silent: bool
) -> None:
    from dotmac_integration import checks

    monkeypatch.setattr(
        integrator,
        "connection_on",
        stand_in(integrator.connection_on, lambda db, **kw: on),
    )
    monkeypatch.setattr(
        checks, "check_of", lambda db, **kw: SimpleNamespace(status=status)
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    row = SimpleNamespace(id=uuid4(), number="12345678", connection_id=uuid4())
    assert references._silent(ctx, row) is silent
