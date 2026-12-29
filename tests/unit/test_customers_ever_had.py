"""An account is closed as never used only when everybody asked says no."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import standing
from dotmac_kernel.contributions import ContributionError

_T = UUID(int=1)
_A = UUID(int=2)


@pytest.mark.parametrize("answer", [None, 0, ""])
def test_only_a_plain_no_lets_the_account_go(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    source = SimpleNamespace(label="Quotes", ever_in=lambda *a: answer)
    monkeypatch.setattr(standing, "_ever_sources", lambda: [("a", source)])
    assert standing.ever_had(None, _T, _A) is not None


def test_a_list_that_cannot_be_read_stops_the_closing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(_point: str) -> tuple[object, ...]:
        raise ContributionError("no contributions are installed in this process")

    monkeypatch.setattr(standing, "active_contributions", unreadable)
    with pytest.raises(ContributionError):
        standing.ever_had(None, _T, _A)


def test_every_module_whose_table_points_at_an_account_answers() -> None:
    """A module that keeps a key to a customer's account says in a manifest or
    a link of it what an account ever had."""
    packages = Path(__file__).resolve().parents[2] / "packages"
    silent = []
    for package in sorted(packages.iterdir()):
        sources = [p.read_text() for p in (package / "src").rglob("*.py")]
        keyed = any("mod_customers.customer_accounts.id" in s for s in sources)
        keyed = keyed or any("_CUSTOMERS.c.id" in s for s in sources)
        answers = any(
            word in s
            for s in sources
            for word in ('"customers.ever_had"', "EVER_HAD_POINT", "ever_in(")
        )
        if package.name != "dotmac-customers" and keyed and not answers:
            silent.append(package.name)
    assert not silent
