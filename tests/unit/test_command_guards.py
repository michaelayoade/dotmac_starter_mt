"""A wrong command is not declared and a right one has no finding.
Written with the change; not run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from uuid import UUID

import pytest
from dotmac_billing.manifest import module
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_kernel.commands import NoRoot
from dotmac_kernel.modules import ModuleRegistryError
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)

from scripts.command_guards import judge, together, untold


@dataclass(frozen=True)
class NoDay:
    record_id: UUID
    reason: str


def _takes(db, value: NoDay):
    return value


def _reads_through_another(locked, value, now):
    return _takes(locked.session(), value)


@pytest.fixture(autouse=True)
def rights():
    before = active_permissions()
    install_permissions(PermissionCatalogue.from_manifests([module]))
    yield
    install_permissions(before)


@pytest.fixture(scope="module")
def built():
    return billing_commands(BillingPorts())


@pytest.mark.parametrize(
    "name",
    [
        "billing.account.create",
        "billing.terms.record_default",
        "billing.payout.book",
        "billing.payout.unbook",
    ],
)
def test_a_right_command_has_no_finding_and_is_seen_to_ask(built, name) -> None:
    faults, _, asks = judge(built[name])
    assert faults == [] and asks


def test_asking_for_the_session_under_no_lock_is_not_declared(built) -> None:
    with pytest.raises(ModuleRegistryError, match="asks for the session"):
        replace(built["billing.payout.book"], no_root=None)


def test_a_reversal_whose_input_has_no_day_is_not_declared(built) -> None:
    with pytest.raises(ModuleRegistryError, match="'day'"):
        replace(
            built["billing.payout.unbook"],
            rule=_reads_through_another,
            no_root=NoRoot("made up", rows=True),
        )


def test_a_command_nobody_can_ask_is_not_declared(built) -> None:
    with pytest.raises(ModuleRegistryError, match="nobody can"):
        replace(built["billing.payout.unbook"], job_only=True)


def test_a_reason_alone_is_no_lock(built) -> None:
    with pytest.raises(ModuleRegistryError, match="what it locks"):
        replace(built["billing.payout.book"], no_root=NoRoot("made up"))


def test_an_invented_name_instead_of_the_root_is_found(built) -> None:
    rooted = built["billing.invoice.issue"]
    invented = replace(
        rooted, root=None, no_root=NoRoot("made up", keys=lambda v: ("made-up",))
    )
    found = together([invented, built["billing.account.close"]], ())
    assert any("under no root" in said for said in found)


def test_the_account_being_made_is_not(built) -> None:
    both = [built["billing.account.create"], built["billing.account.close"]]
    assert not any("under no root" in said for said in together(both, ()))


def test_a_row_of_another_modules_money_table_needs_told() -> None:
    """Written, not run."""
    from types import SimpleNamespace

    from dotmac_kernel import command_guard

    class Theirs:
        __table__ = SimpleNamespace(schema="theirs", name="money")

    def rule(ctx: object) -> None:
        Theirs()

    rule.__module__ = "dotmac_made_up"
    command = SimpleNamespace(
        module=SimpleNamespace(db_schema="mine"),
        writes=(),
        rule=rule,
        consequence=None,
        blocked=None,
        ground_content=None,
        bookings=lambda: (),
    )
    command_guard._money[("theirs", "money")] = "open"
    try:
        assert untold(command)
    finally:
        del command_guard._money[("theirs", "money")]


def _gives_none(_locked, _value, _now) -> None:
    return None


def test_a_rule_that_says_it_gives_none_is_not_declared(built) -> None:
    """D-2459: the road makes a list of the rule's answer, and None is none."""
    with pytest.raises(ModuleRegistryError, match="_gives_none"):
        replace(built["billing.account.close"], rule=_gives_none)
