"""Guards that are asked while their module is switched off, and what their
askers then say and leave alone."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting.manifest import module as accounting
from dotmac_banking.manifest import module as banking
from dotmac_brand_profiles.manifest import module as brand_profiles
from dotmac_customers.manifest import module as customers
from dotmac_files import access
from dotmac_files.manifest import module as files
from dotmac_kernel import standing
from dotmac_kernel.contributions import Absence
from dotmac_kernel.lists import ActionRefused
from dotmac_payroll.manifest import module as payroll
from dotmac_records.manifest import module as records
from dotmac_reporting.manifest import module as reporting
from dotmac_sales import handover
from dotmac_sales.manifest import module as sales


@pytest.mark.parametrize(
    ("module", "point"),
    [
        (customers, "customers.still_stands"),
        (sales, "sales.line_work"),
        (accounting, "accounting.month_open_items"),
        (banking, "banking.payment_sources"),
        (brand_profiles, "brand_profiles.details_in_use"),
        (files, "files.record_access"),
        (reporting, "reporting.period_states"),
        (records, "records.record_reference"),
        (payroll, "payroll.payment_guards"),
    ],
)
def test_the_point_is_still_asked(module: object, point: str) -> None:
    declared = {one.name: one for one in module.extension_points}  # type: ignore[attr-defined]
    assert declared[point].absent is Absence.STILL_ASKED


@pytest.mark.parametrize("who", ["", "Services holds this and is switched off."])
def test_an_open_kind_says_who_holds_it(
    who: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(standing, "held_by", lambda point, entry: who)
    target = SimpleNamespace(label="Running services", step=10)
    source = standing.source_of("x.y", SimpleNamespace(target=target))
    assert source.step == 10
    assert source.label == (
        "Running services (Services holds this and is switched off)"
        if who
        else "Running services"
    )


def test_a_switched_off_maker_is_asked_and_never_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done: list[str] = []
    made = {"state": "open"}
    maker = SimpleNamespace(
        state=lambda db, tenant, line: made["state"],
        let_go=lambda ctx, line, right: done.append("let_go"),
        hold=lambda db, tenant, line: done.append("hold"),
    )
    entry = SimpleNamespace(target=maker)
    monkeypatch.setattr(handover, "active_contributions", lambda point: (entry,))
    monkeypatch.setattr(handover, "held_by", lambda point, one: "Off.")
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    with pytest.raises(ActionRefused):
        handover.let_go(ctx, uuid4(), "right")  # type: ignore[arg-type]
    made["state"] = ""
    handover.let_go(ctx, uuid4(), "right")  # type: ignore[arg-type]
    order = SimpleNamespace(
        tenant_id=uuid4(), lines=[SimpleNamespace(id=uuid4(), status="open")]
    )
    handover.hold_lines(None, order)  # type: ignore[arg-type]
    assert done == []


@pytest.mark.parametrize("off", [False, True])
def test_a_switched_off_file_owner_can_only_refuse(
    off: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = access.RecordFiles("x.y", lambda db, **asked: True)
    monkeypatch.setattr(access, "active_contributions", lambda point: (owner,))
    monkeypatch.setattr(access, "held_by", lambda point, one: "Off." if off else "")
    assert (access._record_check("x.y") is None) is off
    assert not access._held_refuses("x.y", None)  # type: ignore[arg-type]


def test_a_switched_off_maker_neither_frees_a_charge_nor_delivers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made = {"state": ""}
    maker = SimpleNamespace(
        bills_itself=lambda *a: True, state=lambda *a: made["state"]
    )
    entry = SimpleNamespace(target=maker)
    monkeypatch.setattr(handover, "active_contributions", lambda point: (entry,))
    monkeypatch.setattr(handover, "held_by", lambda point, one: "Off.")
    line = SimpleNamespace(id=uuid4(), line_kind="k", catalogue_ref=None, status="open")
    assert not handover.bills_itself(None, uuid4(), line)  # type: ignore[arg-type]
    made["state"] = "done"
    assert handover.bills_itself(None, uuid4(), line)  # type: ignore[arg-type]
    assert handover._delivered(None, uuid4(), [line]) == "Not tracked"  # type: ignore[arg-type]
