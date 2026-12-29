"""``made_by=``: a name that does not exist, or may not write, is refused."""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import lifecycle_register as register
import pytest
from dotmac_accounting.manifest import module as accounting
from dotmac_billing.manifest import module as billing
from dotmac_integration.manifest import module as integration
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Lifecycle,
    kind,
)
from dotmac_party.models import OpenerRegistration, PartyContactPoint
from dotmac_payables.manifest import module as payables
from dotmac_publishing.manifest import module as publishing
from dotmac_publishing.models import PublicationObservation
from dotmac_tax.manifest import module as tax
from lifecycle_register import as_loaded, made_by_problems, made_note_problem

_TABLE = SimpleNamespace(name="runs", schema="mod_x")


class _Run:
    pass


def _kind(
    names: tuple[str, ...], *, steps: bool = True, **more: str
) -> SimpleNamespace:
    life = SimpleNamespace(actions=("start",) if steps else ())
    return SimpleNamespace(code="run", made_by=names, lifecycle=life, **more)


def _module(*, money: tuple[str, ...] | None = None) -> SimpleNamespace:
    held = SimpleNamespace(
        status="road", table="runs", writers=money if money is not None else ()
    )
    return SimpleNamespace(
        code="x",
        short_code="x",
        tables=("runs",),
        commands=("x.built_late",),
        event_handlers=(SimpleNamespace(name="x.heard"),),
        jobs=(SimpleNamespace(code="nightly"),),
        tasks=(),
        money_tables=() if money is None else (held,),
    )


def _said(*names: str, written_by: str = "", **module: object) -> list[str]:
    kind = _kind(names, written_by=written_by)
    commands = {"x.run.start": {_Run}, "x.other": set()}
    return made_by_problems(kind, _Run, _TABLE, commands, [_module(**module)])


def test_a_command_that_writes_it_and_a_job_or_event_stand() -> None:
    assert _said("x.run.start", "x.nightly", "x.heard") == []


def test_a_name_that_does_not_exist_is_refused() -> None:
    assert _said("x.nothing") == ["run: nothing is named x.nothing"]


def test_a_command_that_does_not_write_the_table_is_refused() -> None:
    assert _said("x.other") == ["run: x.other does not write runs"]
    assert _said("x.built_late") == ["run: what x.built_late writes is not declared"]


def test_a_guarded_table_takes_a_command_or_its_own_door_only() -> None:
    assert _said("x:door", "x.run.start", money=("x:door",)) == []
    assert _said("x.nightly", money=()) == ["run: x.nightly may not write runs"]
    assert _said("x.heard", written_by="command") == ["run: x.heard may not write runs"]


def _child(
    *names: str, parent: tuple[type, tuple[str, ...]] | None = None, **module: object
) -> list[str]:
    kind = _kind(names, written_by="", read="x.run.read")
    commands = {"x.parent.save": {_Parent}, "x.other": set()}
    modules = [_module(**module)]
    modules[0].contributions = (SimpleNamespace(point="y.heard_at"),)
    modules[0].open_pages = (
        SimpleNamespace(method="POST", path="/in"),
        SimpleNamespace(method="GET", path="/see"),
    )
    actions = frozenset({"x.list.add"})
    return made_by_problems(kind, _Run, _TABLE, commands, modules, actions, parent)


class _Parent:
    pass


def test_an_unguarded_table_takes_an_action_a_page_and_a_point() -> None:
    assert _child("x.list.add", "x:POST /in", "y.heard_at") == []
    assert _child("x:GET /see") == ["run: nothing is named x:GET /see"]


def test_a_guarded_table_takes_none_of_them() -> None:
    assert _child("x.list.add", money=()) == ["run: x.list.add may not write runs"]
    assert _child("x.parent.save", parent=(_Parent, ()), money=()) == [
        "run: x.parent.save does not write runs"
    ]


def test_an_owned_child_takes_a_command_that_writes_its_parent() -> None:
    assert _child("x.parent.save", parent=(_Parent, ())) == []
    assert _child("x.built_late", parent=(_Parent, ("x.built_late",))) == []
    assert _child("x.other", parent=(_Parent, ())) == [
        "run: x.other does not write runs"
    ]
    assert _child("x.parent.save") == ["run: x.parent.save does not write runs"]


def test_a_command_is_judged_as_one_though_an_action_has_its_name() -> None:
    kind = _kind(("x.run.start",), written_by="")
    commands: dict[str, set[type]] = {"x.run.start": {_Parent}}
    actions = frozenset({"x.run.start"})
    assert made_by_problems(kind, _Run, _TABLE, commands, [_module()], actions) == [
        "run: x.run.start does not write runs"
    ]


def test_without_steps_a_command_of_that_name_stands_as_the_action() -> None:
    kind = _kind(("x.run.start",), steps=False, written_by="")
    commands: dict[str, set[type]] = {"x.run.start": {_Parent}}
    actions = frozenset({"x.run.start"})
    said = made_by_problems(kind, _Run, _TABLE, commands, [_module()], actions)
    assert said == []


def test_only_the_records_own_module_or_a_link_joined_to_it_counts() -> None:
    other = SimpleNamespace(
        code="y",
        short_code="y",
        jobs=(SimpleNamespace(code="nightly"),),
        open_pages=(SimpleNamespace(method="POST", path="/in"),),
        contributions=(SimpleNamespace(point="y.heard_at"),),
    )
    link = SimpleNamespace(
        code="y_x",
        short_code="",
        joins=("y", "x"),
        contributions=(SimpleNamespace(point="y.told"),),
    )
    actions = frozenset({"y.list.add"})

    def said(name: str) -> list[str]:
        kind = _kind((name,), written_by="")
        return made_by_problems(
            kind, _Run, _TABLE, {}, [_module(), other, link], actions
        )

    for name in ("y.nightly", "y.list.add", "y:POST /in", "y.heard_at"):
        assert said(name) == [f"run: {name} may not write runs"]
    assert said("y.told") == []


def test_the_hourly_job_is_a_named_writer_of_the_checks_asked_only() -> None:
    named = {
        money.table
        for money in accounting.money_tables
        if "accounting.open_months" in money.writers
    }
    assert named == {"month_checks_asked"}


def test_a_point_filled_by_a_link_the_app_loads_stands() -> None:
    kind = PublicationObservation.__kind__
    table = PublicationObservation.__table__
    name = "integration.delivery_outcomes"
    refused = f"{kind.code}: {name} may not write {table.name}"

    def said(modules: list[object]) -> list[str]:
        return made_by_problems(kind, PublicationObservation, table, {}, modules)

    composed = [integration, publishing]
    assert refused in said(composed)
    assert refused not in said(as_loaded(composed))


_REMEMBER = "dotmac_party.openers:remember"


def _opener(name: str, **module: object) -> list[str]:
    kind = SimpleNamespace(
        code="run",
        made_by=(name,),
        lifecycle=SimpleNamespace(actions=()),
        written_by="",
        read="party.opener.read",
    )
    return made_by_problems(kind, OpenerRegistration, _TABLE, {}, [_module(**module)])


def test_a_called_function_of_its_own_package_that_builds_it_stands() -> None:
    assert _opener(_REMEMBER) == []


def test_a_function_that_cannot_stand_is_refused_by_name() -> None:
    other = "dotmac_customers.addresses:add_address"
    assert _opener(other) == [f"run: {other} is not of the record's own package"]
    reads = "dotmac_party.openers:loaded_openers"
    assert _opener(reads) == [f"run: {reads} does not build OpenerRegistration"]
    gone = "dotmac_party.openers:forget"
    assert _opener(gone) == [f"run: nothing is named {gone}"]
    assert _opener(_REMEMBER, money=()) == [f"run: {_REMEMBER} may not write runs"]


def test_a_function_nobody_calls_is_refused() -> None:
    name = "dotmac_party.service:add_contact_point"
    kind = SimpleNamespace(
        code="run",
        made_by=(name,),
        lifecycle=SimpleNamespace(actions=()),
        written_by="",
        read="party.contact_point.read",
    )
    assert made_by_problems(kind, PartyContactPoint, _TABLE, {}, [_module()]) == [
        f"run: nobody calls {name}"
    ]


def test_a_job_of_a_link_that_joins_the_owner_stands() -> None:
    def link(*joins: str) -> SimpleNamespace:
        return SimpleNamespace(
            code="y_link",
            short_code="",
            joins=joins,
            jobs=(SimpleNamespace(code="nightly"),),
        )

    def said(*joins: str) -> list[str]:
        kind = _kind(("y_link.nightly",), written_by="")
        return made_by_problems(kind, _Run, _TABLE, {}, [_module(), link(*joins)])

    assert said("y", "x") == []
    assert said("y", "z") == ["run: y_link.nightly may not write runs"]


def test_each_named_writer_of_a_record_stands_on_its_table_only() -> None:
    """What the money review named: each on its own table and on no other."""
    named = {
        (accounting, "money_exceptions"): {"accounting.money_checks"},
        (billing, "daily_totals"): {"billing.daily_total"},
        (payables, "supplier_invoices"): {
            "payables.supplier_bill.book",
            "payables.supplier_bill.approve",
        },
        (payables, "supplier_payments"): {"payables.supplier_payment.approve"},
        (payables, "credit_notes"): {
            "payables.supplier_credit.book",
            "payables.supplier_bill.reverse",
        },
        (tax, "statutory_reports"): {
            "tax.filing_period.make_return",
            "tax.return.correct",
            "tax.tax_return.amend",
        },
        (tax, "tax_subject_classifications"): {
            "tax.code.classify",
            "tax.customer_treatment.create",
            "tax.customer_treatment.change",
        },
    }
    for (module, _), names in named.items():
        for name in names:
            stands = {
                money.table for money in module.money_tables if name in money.writers
            }
            expected = {t for (m, t), n in named.items() if m is module and name in n}
            assert stands == expected, name


def test_a_named_writer_stands_though_a_command_has_its_name() -> None:
    assert _said("x.other", money=("x.other",)) == []


class _Row:
    pass


_Row.__module__ = "dotmac_x.models"

_PLANTED = """
def handed():
    return _Row()


def alone():
    return _Row()


def itself():
    _Row()
    return itself()


def typed():
    return _Row()


class Made:
    def keep(self):
        return _Row()


class Unmade:
    def keep(self):
        return _Row()

    def again(self):
        return Unmade


class Empty:
    def keep(self):
        return None


def look(value: typed, other):
    return isinstance(other, Unmade)


add(handed, Made(), Empty())
"""


@pytest.fixture
def planted(monkeypatch: pytest.MonkeyPatch) -> object:
    sources = {"dotmac_x.work": (ast.parse(_PLANTED), "dotmac_x")}
    monkeypatch.setattr(register, "_sources", lambda: sources)
    register._imported.cache_clear()
    register._mentions.cache_clear()
    yield
    register._imported.cache_clear()
    register._mentions.cache_clear()


def _planted(function: str, **module: object) -> list[str]:
    kind_ = _kind((f"dotmac_x.work:{function}",), written_by="")
    return made_by_problems(kind_, _Row, _TABLE, {}, [_module(**module)])


@pytest.mark.usefixtures("planted")
def test_a_function_handed_on_or_of_a_class_that_is_made_stands() -> None:
    assert _planted("handed") == []
    assert _planted("Made.keep") == []


@pytest.mark.usefixtures("planted")
@pytest.mark.parametrize("function", ["alone", "itself", "typed", "Unmade.keep"])
def test_what_nobody_reaches_is_refused(function: str) -> None:
    name = f"dotmac_x.work:{function}"
    assert _planted(function) == [f"run: nobody calls {name}"]


@pytest.mark.usefixtures("planted")
def test_a_method_that_builds_nothing_and_a_money_table_are_refused() -> None:
    assert _planted("Empty.keep") == [
        "run: dotmac_x.work:Empty.keep does not build _Row"
    ]
    assert _planted("handed", money=()) == [
        "run: dotmac_x.work:handed may not write runs"
    ]


def _noted(note: str, **module: object) -> str:
    kind_ = _kind((), written_by="", made_note=note)
    return made_note_problem(kind_, _Row, _TABLE, [_module(**module)], "x")


@pytest.mark.usefixtures("planted")
def test_the_function_of_a_note_exists_is_used_and_is_its_own() -> None:
    assert _noted("dotmac_x.work:handed; through the plane's alias.") == ""
    assert _noted("Only words; dotmac_x.work:alone.", money=()) == ""
    gone = "dotmac_x.work:gone"
    assert _noted(f"{gone}; words.") == f"run: nothing is named {gone}"
    alone = "dotmac_x.work:alone"
    assert _noted(f"{alone}; words.") == f"run: nobody calls {alone}"
    other = "dotmac_y.work:handed"
    assert (
        _noted(f"{other}; words.") == f"run: {other} is not of the record's own package"
    )
    assert _noted("dotmac_x.work:handed; words.", money=()) == (
        "run: dotmac_x.work:handed may not write runs"
    )


@pytest.mark.parametrize(
    "said", [{"made_note": "  "}, {"made_note": "Words.", "made_by": ("x.run",)}]
)
def test_a_note_of_spaces_or_beside_made_by_is_refused(said: dict) -> None:
    with pytest.raises(KindError, match="made_note="):
        kind(
            "run",
            "Run",
            read="x.run.read",
            change="x.run.change",
            lifecycle=Lifecycle(),
            sees=EVERYONE_WITH_THE_RIGHT,
            **said,
        )
