"""What a giver lets another module show of its records (``LetsSee``).

It grants nothing. The start refuses whatever may never be let out, and the
register takes it as the answer only where every giver that shows something
says it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import dotmac_banking.models  # noqa: F401  declares its records
import dotmac_customers.models  # noqa: F401  declares its records
import dotmac_payroll.models  # noqa: F401  declares its records
import dotmac_people.models  # noqa: F401  declares its records
import pytest
import sqlalchemy as sa
from dotmac_approvals import lists, processes, registry
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ContributionError,
    LetsSee,
    Partner,
    _not_to_be_let_out,
    check_lets_see,
)

from scripts.relationship_contract import _shown_to
from scripts.relationship_register import render_let_out

#: Every manifest that says a ``lets_see``.
_DECLARING = (
    "dotmac_assets:module",
    "dotmac_banking.tax_bank:module_told",
    "dotmac_billing.manifest:module",
    "dotmac_customers:module",
    "dotmac_expenses:module",
    "dotmac_inbox.screens.manifest:module",
    "dotmac_ipam:module",
    "dotmac_network_access:module",
    "dotmac_network_assurance:module",
    "dotmac_network_control:module",
    "dotmac_network_observability:module",
    "dotmac_network_topology:module",
    "dotmac_payables:module",
    "dotmac_procurement.manifest:module",
    "dotmac_projects:module",
    "dotmac_service_changes:module",
    "dotmac_subscriptions:module",
    "dotmac_tax:module",
    "dotmac_work_orders:module",
)


def _giver(code: str, *fields: str, staff_money: bool = False) -> Any:
    return SimpleNamespace(
        code=code,
        holds_staff_money=staff_money,
        contributions=(
            Contribution("m.p", object(), lets_see=LetsSee(fields, "To choose.")),
        ),
    )


def test_a_plain_name_of_the_giver_is_let_out() -> None:
    check_lets_see((_giver("customers", "customers.customer.display_name"),))


@pytest.mark.parametrize(
    "code,field,why",
    [
        ("billing", "customers.customer.display_name", "not a record of the giver"),
        ("customers", "customers.nothing.display_name", "no such record"),
        ("customers", "customers.customer.nothing", "no such field"),
        ("people", "people.discipline_case.title", "never go outward"),
        ("people", "people.dependant.name", "a private field"),
        # sealed, and a right of its own, are declared private too
        ("banking", "banking.bank_account.number_secret_sealed", "private|sealed"),
        ("customers", "customers.customer_contact.notes", "private|right of its own"),
    ],
)
def test_what_may_never_be_let_out_stops_the_start(
    code: str, field: str, why: str
) -> None:
    with pytest.raises(ContributionError, match=why):
        check_lets_see((_giver(code, field),))


def _link(field: str, *joins: str) -> tuple[Any, ...]:
    """A link that names ``field``, and the modules it joins."""
    link = _giver("made_link", field)
    link.joins = joins
    owners = tuple(
        SimpleNamespace(
            code=code, holds_staff_money=code == "payroll", contributions=()
        )
        for code in joins
    )
    return (link, *owners)


def test_a_link_names_a_field_of_a_module_it_joins() -> None:
    check_lets_see(_link("customers.customer.display_name", "customers", "billing"))


@pytest.mark.parametrize(
    "field,joins,why",
    [
        (
            "customers.customer.display_name",
            ("billing", "tax"),
            "not a record of the giver",
        ),
        ("people.dependant.name", ("people", "billing"), "a private field"),
        (
            "banking.bank_account.number_secret_sealed",
            ("banking", "billing"),
            "private|sealed",
        ),
        ("payroll.payslip.status", ("payroll", "billing"), "staff's pay"),
    ],
)
def test_what_a_link_may_not_let_out(
    field: str, joins: tuple[str, ...], why: str
) -> None:
    with pytest.raises(ContributionError, match=why):
        check_lets_see(_link(field, *joins))


@pytest.mark.parametrize("field", ["iban", "birth_date", "phone", "home_address"])
def test_a_private_looking_name_of_a_table_that_is_not_recorded(field: str) -> None:
    table = sa.Table(
        "things",
        sa.MetaData(),
        sa.Column("id", sa.Uuid()),
        sa.Column(field, sa.String()),
    )
    kind = SimpleNamespace(read="made.thing.read", shown=())
    module = SimpleNamespace(code="made", holds_staff_money=False)

    said = _not_to_be_let_out(module, f"made.thing.{field}", {"thing": (kind, table)})

    assert said == "a name that looks private"


def test_a_module_with_staff_pay_lets_nothing_out() -> None:
    with pytest.raises(ContributionError, match="staff's pay"):
        check_lets_see((_giver("payroll", "payroll.payslip.status", staff_money=True),))


@pytest.mark.parametrize(
    "fields,why",
    [
        ((), "why"),
        (("customers.customer",), "why"),
        (("a.b.c", "a.b.c"), "why"),
        (("a.b.c",), "  "),
    ],
)
def test_it_names_fields_and_says_why(fields: tuple[str, ...], why: str) -> None:
    with pytest.raises(ContributionError):
        LetsSee(fields, why)


def test_what_the_modules_declare_passes_the_start() -> None:
    """A field that gets a right of its own, or is renamed, stops the start:
    seen here before an application finds it."""
    modules = [
        getattr(import_module(path), name)
        for path, name in (one.split(":") for one in _DECLARING)
    ]
    check_lets_see(modules)
    for module in modules:
        assert any(one.lets_see for one in module.contributions), module.code


# ── the register ─────────────────────────────────────────────────────────────

_POINT = SimpleNamespace(
    name="m.p", asks=(Ask("target", when="save"),), shown="", shown_by=""
)


def _said(*givers: Contribution) -> Any:
    return SimpleNamespace(
        modules={
            f"g{n}": SimpleNamespace(contributions=(one,))
            for n, one in enumerate(givers)
        },
        lists={},
        datasets={},
    )


def _worded(kept: bool = False) -> Contribution:
    return Contribution(
        "m.p",
        Partner("a", len),
        lets_see=LetsSee(("a.b.c",), "why", kept=kept),
    )


def test_every_giver_saying_it_answers_who_sees() -> None:
    out: dict[str, str] = {}
    _shown_to(out, _POINT, _said(_worded(kept=True)))
    assert out["visibility"] == (
        "by hand: whom the asker shows it: a.b.c (kept by the asker)"
    )
    assert out["read"].startswith("by hand: let out by the giver")


def test_one_giver_without_a_word_opens_it_again() -> None:
    out: dict[str, str] = {}
    silent = Contribution("m.p", Partner("b", len))
    _shown_to(out, _POINT, _said(_worded(), silent))
    assert not out


def test_a_giver_without_the_unsaid_call_needs_no_word() -> None:
    point = SimpleNamespace(
        name="m.p",
        asks=(
            Ask("decide", when="save", shown="nothing"),
            Ask("explain", when="page"),
        ),
        shown="",
        shown_by="",
    )
    without = Contribution("m.p", SimpleNamespace(decide=len, explain=None))
    out: dict[str, str] = {}
    _shown_to(out, point, _said(_worded(), without))
    assert out["visibility"].endswith("a.b.c")


def test_one_giver_may_be_listed_twice_for_one_point() -> None:
    giver = SimpleNamespace(
        code="m",
        contributions=tuple(
            Contribution("o.p", object(), lets_see=LetsSee((field,), "why"))
            for field in ("m.b.c", "m.a.c")
        ),
    )
    rows = [line for line in render_let_out([giver]) if line.startswith("| m ")]
    assert [line.split(" | ")[2] for line in rows] == ["m.a.c", "m.b.c"]


# ── what an approver reads ───────────────────────────────────────────────────


@pytest.mark.parametrize("asked,texts", [(True, ["Purpose: fuel"]), (False, [])])
def test_what_the_owner_explains_is_read_only_by_who_decides_now(
    monkeypatch: pytest.MonkeyPatch, asked: bool, texts: list[str]
) -> None:
    tenant = uuid4()
    run = SimpleNamespace(
        tenant_id=tenant,
        process_code="m.process",
        subject_id=str(uuid4()),
        created_at=datetime.now(UTC),
    )
    process = SimpleNamespace(
        explain=lambda db, tenant_id, subject: (("Purpose", "fuel"),),
        record=None,
        declaration=None,
    )
    monkeypatch.setattr(lists, "_concerns", lambda ctx, run_id: True)
    monkeypatch.setattr(lists, "_people", lambda ctx: None)
    monkeypatch.setattr(lists, "_me", lambda ctx: uuid4())
    monkeypatch.setattr(processes, "decides_now", lambda *args: asked)
    monkeypatch.setattr(
        registry, "registered_processes", lambda: {"m.process": process}
    )
    ctx = SimpleNamespace(
        tenant_id=tenant,
        can=lambda right: True,
        db=SimpleNamespace(get=lambda model, key: run),
    )
    found = lists._explained(ctx, str(uuid4()), limit=10, offset=0)
    assert [entry.text for entry in found] == texts
