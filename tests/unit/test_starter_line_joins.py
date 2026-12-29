"""What the joining of the module branches had to add or settle."""

from __future__ import annotations

import runpy
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting.manifest import module as accounting
from dotmac_assets.models import Asset
from dotmac_banking.models import Reconciliation
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER
from dotmac_procurement.models import PurchaseOrder, PurchaseRequisition
from dotmac_workflow_runtime.automations import MANAGE
from dotmac_workflow_runtime.manifest import module as workflow_runtime
from sqlalchemy.orm import configure_mappers

_RANKS = {
    owner.owner: owner.lock_rank
    for owner in MIGRATION_OWNER_LEDGER
    if owner.lock_rank is not None
}


def test_lock_ranks_are_unique_and_banking_comes_before_what_it_pays() -> None:
    assert len(set(_RANKS.values())) == len(_RANKS)
    paid = [_RANKS[name] for name in ("payables", "expenses", "payroll")]
    assert paid == [750, 760, 770]
    assert _RANKS["banking"] < min(paid)
    assert max(paid) < _RANKS["assets"] < _RANKS["accounting"]
    assert _RANKS["inventory"] < _RANKS["procurement"] < _RANKS["payables"]


def test_a_reconciliation_s_account_has_a_key_to_the_bank_account() -> None:
    keys = [
        key
        for key in Reconciliation.__table__.foreign_key_constraints
        if "account_id" in key.column_keys
    ]
    assert [key.name for key in keys] == ["fk_reconciliations_account"]
    assert keys[0].column_keys == ["tenant_id", "account_id"]
    assert keys[0].ondelete == "RESTRICT"


@pytest.mark.parametrize(
    "model,name",
    [
        (PurchaseRequisition, "lines"),
        (PurchaseOrder, "lines"),
        (Asset, "disposals"),
        (Asset, "maintenance_records"),
    ],
)
def test_the_parent_takes_its_recorded_rows_with_it_through_the_orm(
    model: type, name: str
) -> None:
    configure_mappers()
    assert model.__mapper__.relationships[name].cascade.delete


def test_an_accounting_read_right_opens_nothing_further() -> None:
    for permission in accounting.permissions:
        if permission.code.endswith("journal.read") or permission.code.endswith(
            "account.read"
        ):
            assert not permission.opens, permission.code


def test_the_automation_limits_are_changed_with_the_right_to_change_rules() -> None:
    (page,) = [
        p for p in workflow_runtime.settings_pages if p.code == "workflow.automations"
    ]
    assert {field.key for field in page.fields} == {"chain_depth", "records_per_run"}
    assert (page.read, page.manage) == (MANAGE, MANAGE)


class _Points:
    def __init__(self, *points: object) -> None:
        self.points = points

    def scalars(self, _statement: object) -> _Points:
        return self

    def all(self) -> list[object]:
        return list(self.points)


def _point(value: str, primary: bool = True, identity: object = None) -> object:
    return SimpleNamespace(
        id=identity or uuid4(), is_primary=primary, normalized_value=value
    )


def test_a_changed_phone_changes_what_an_older_form_covers() -> None:
    from dotmac_customers.pages import _way_covers

    account = SimpleNamespace(party_id=uuid4())
    covers = _way_covers("phone", lambda ctx, record_id: account)
    identity = uuid4()

    def seen(*points: object) -> object:
        ctx = SimpleNamespace(tenant_id=uuid4(), db=_Points(*points))
        return covers(ctx, uuid4())

    opened = seen(_point("+10000000001", identity=identity))
    assert opened == seen(_point("+10000000001", identity=identity))
    assert opened != seen(_point("+10000000002", identity=identity))
    assert opened != seen(_point("+10000000001", False, identity))
    assert opened != seen()


def test_a_record_that_is_gone_covers_no_contact_way() -> None:
    from dotmac_customers.pages import _way_covers

    def gone(ctx: object, record_id: object) -> object:
        raise ActionRefused("gone")

    assert _way_covers("email", gone)(SimpleNamespace(), uuid4()) == {}


def test_the_example_s_job_runner_and_relay_load_the_example_assembly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_durable_timers import run

    from app.example import relay

    said: dict[str, list[str]] = {}
    monkeypatch.setattr(run, "main", lambda argv: said.update(jobs=argv) or 0)
    monkeypatch.setattr(
        relay.relay_process, "main", lambda argv: said.update(relay=argv) or 0
    )

    monkeypatch.setattr(sys, "argv", ["jobs", "--check"])
    with pytest.raises(SystemExit) as ended:
        runpy.run_module("app.example.jobs", run_name="__main__")
    assert ended.value.code == 0
    assert relay.main([]) == 0
    assert said["jobs"] == [
        "--assembly",
        "app.example.assembly:assembly",
        "--source-application",
        "example_company",
        "--check",
    ]
    assert said["relay"] == ["--assembly", "app.example.assembly:assembly"]
