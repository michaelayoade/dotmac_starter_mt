"""The owner of a kind of record ties and unties that kind (D-1371, D-1402):
whoever may change a bank account ties it to its feed, and nothing else of the
integrator's opens. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_banking.statement_feed import ACCOUNT_KIND, module_connected
from dotmac_integration import mapping
from dotmac_integration.mapping import (
    CORRECT_PERMISSION,
    OWNERS_POINT,
    MappingNotPermitted,
)
from dotmac_payables.supplier_feed import module as supplier_feed
from dotmac_projects.project_feed import module as project_feed

_OWNERS = tuple(
    entry.entry
    for module in (module_connected, supplier_feed, project_feed)
    for entry in module.contributions
    if entry.point == OWNERS_POINT
)


def test_each_owner_declares_its_own_kind_and_right() -> None:
    assert {(o.kind, o.right) for o in _OWNERS} == {
        ("banking.bank_account", "banking.account.change"),
        ("supplier", "payables.supplier_offer.change"),
        ("project", "projects.project_offer.change"),
    }


@pytest.fixture
def holding(monkeypatch: pytest.MonkeyPatch):
    """A person holding the rights named, with the three owners composed."""
    held: set[str] = set()
    monkeypatch.setattr(mapping, "active_contributions", lambda _point: _OWNERS)
    monkeypatch.setattr(
        "dotmac_kernel.deps.authorize_party",
        lambda db, *, tenant, party, code: code in held,
    )
    return held


def _asked(kind: str = "", **party: bool) -> None:
    mapping._require_right(None, None, SimpleNamespace(**party), kind)


def test_the_owners_right_ties_its_kind_and_no_other(holding: set[str]) -> None:
    holding.add("banking.account.change")
    _asked(ACCOUNT_KIND)
    for kind in ("customer", "supplier", "project"):
        with pytest.raises(MappingNotPermitted):
            _asked(kind)


def test_an_import_asks_the_integrators_right_alone(holding: set[str]) -> None:
    holding.update(o.right for o in _OWNERS)
    with pytest.raises(MappingNotPermitted):
        _asked()
    holding.add(CORRECT_PERMISSION)
    _asked()


def test_a_reader_only_is_refused_whatever_they_hold(holding: set[str]) -> None:
    holding.update({CORRECT_PERMISSION, "banking.account.change"})
    with pytest.raises(MappingNotPermitted):
        _asked(ACCOUNT_KIND, read_only=True)
