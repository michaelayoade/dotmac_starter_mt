"""The books of M3 start with nothing of ``app/`` and nothing of Billing: they
know Billing's roles from the contract package. Written new, not run."""

from __future__ import annotations

import copy
import os
import subprocess
import sys
from pathlib import Path

import pytest
from dotmac_accounting.ledger import compose_ledger
from dotmac_accounting.manifest import BOOKS_POINT
from dotmac_accounting.posting_catalogue import (
    CatalogueError,
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.totals_flow import module_with_totals
from dotmac_billing.declared import core
from dotmac_kernel.contributions import Partner
from dotmac_posting_contracts import billing

ROOT = Path(__file__).resolve().parents[2]


def _composed(*asked: str) -> subprocess.CompletedProcess[str]:
    paths = [str(ROOT), *(str(p) for p in (ROOT / "packages").glob("*/src"))]
    address = "postgresql+psycopg://x:x@127.0.0.1:1/x"
    return subprocess.run(  # noqa: S603 - this interpreter on a file of this tree
        [sys.executable, str(ROOT / "tests" / "composition_books.py"), *asked],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(paths),
            "DATABASE_URL": address,
            "PLATFORM_DATABASE_URL": address,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("variant", [(), ("--plain",)], ids=["totals", "plain"])
def test_the_books_compose_and_bind_their_own_ledger(variant: tuple[str, ...]) -> None:
    done = _composed(*variant)
    assert done.returncode == 0, done.stdout[-2000:]
    books = "nobody" if variant else "['billing']"
    assert f"ledger bound; books by role: {books}" in done.stdout
    assert "approval of a month" not in done.stdout
    # else the ledger's half of a day's VAT is always 0 (the join, step 7)
    known = "output_tax_settled" in done.stdout.partition("VAT of a total")[2]
    assert known is not bool(variant)


@pytest.mark.parametrize("variant", [(), ("--plain",)], ids=["totals", "plain"])
def test_the_books_compose_with_accounting_switched_off(
    variant: tuple[str, ...],
) -> None:
    done = _composed(*variant, "--off")
    assert done.returncode == 0, done.stdout[-2000:]
    assert "composed:" in done.stdout
    assert "unregistered on the books' pages: none" in done.stdout
    assert "missing: a bound ledger" in done.stdout  # it was off


@pytest.mark.parametrize("variant", [(), ("--plain",)], ids=["totals", "plain"])
def test_every_setting_the_books_page_names_is_registered(
    variant: tuple[str, ...],
) -> None:
    done = _composed(*variant)
    assert done.returncode == 0, done.stdout[-2000:]
    assert "unregistered on the books' pages: none" in done.stdout


def test_bookkeeping_alone_starts_and_loads_nothing_of_the_daily_totals() -> None:
    """Their VAT registers a setting that only they give a page: with it loaded the
    start is refused (sender-restored, the reading's point 1)."""
    done = _composed("--alone")
    assert done.returncode == 0, done.stdout[-2000:]
    assert "set: accounting, numbering +" in done.stdout
    assert "composed:" in done.stdout
    assert "the VAT of daily totals is loaded: no" in done.stdout


def _given(manifest) -> list[Partner]:
    return [c.entry for c in manifest.contributions if c.point == BOOKS_POINT]


def test_billing_in_the_same_application_gives_the_same_catalogue() -> None:
    (ours,), (theirs,) = _given(module_with_totals), _given(core)
    assert (ours.code, theirs.code) == ("received_billing", "billing")
    assert ours.target is theirs.target is billing.catalogue_data
    registry = RoleCatalogueRegistry()
    for partner in (ours, theirs):
        registry.register(RoleCatalogue.from_data(partner.target()))
    assert registry.owners() == frozenset({"billing"})


def test_another_catalogue_for_the_same_owner_stops_the_start() -> None:
    other = copy.deepcopy(billing.catalogue_data())
    other["roles"].pop()
    (ours,) = _given(module_with_totals)
    with pytest.raises(CatalogueError, match="different catalogue"):
        compose_ledger((ours, Partner("billing", lambda: other)))
