"""D-2144, D-2145: a command under no root reads only with a declared lock.
Written with the change; not run."""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_kernel import commands as road
from dotmac_kernel.commands import Locked, NoRoot
from dotmac_kernel.modules import ModuleRegistryError

FOUR = (
    "billing.account.create",
    "billing.terms.record_default",
    "billing.payout.book",
    "billing.payout.unbook",
)


@pytest.fixture(scope="module")
def built():
    return billing_commands(BillingPorts())


@pytest.mark.parametrize("name", FOUR)
def test_the_four_stand_under_no_root_and_say_their_lock(built, name) -> None:
    said = built[name].no_root
    assert built[name].root is None and said is not None and said.reason
    assert said.keys is not None or said.rows


@pytest.mark.parametrize(
    "said",
    [NoRoot("  ", rows=True), NoRoot("words and no lock")],
)
def test_a_reason_or_a_lock_left_out_is_refused(built, said) -> None:
    with pytest.raises(ModuleRegistryError, match="without a root"):
        replace(built["billing.payout.book"], no_root=said)


def test_a_root_and_no_root_together_are_refused(built) -> None:
    with pytest.raises(ModuleRegistryError, match="no_root"):
        replace(built["billing.terms.record"], no_root=NoRoot("why", rows=True))


def test_every_other_command_without_a_root_still_cannot_read() -> None:
    with pytest.raises(RuntimeError, match="root"):
        Locked({}, "someone", uuid4()).session()


def test_names_given_once_are_not_used_up_by_their_check() -> None:
    """D-2187: an iterator that gives nothing is no lock."""
    command = SimpleNamespace(
        name="made.up", no_root=NoRoot("made up", keys=lambda v: iter(("",)))
    )
    with pytest.raises(RuntimeError, match="named no lock"):
        road._take_keys(None, [(command, None)])


def test_a_model_with_no_row_is_no_row(monkeypatch) -> None:
    monkeypatch.setattr(road, "_targets", lambda *args: {object: []})
    monkeypatch.setattr(road, "_forget", lambda db: None)
    command = SimpleNamespace(name="made.up", no_root=NoRoot("made up", rows=True))
    with pytest.raises(RuntimeError, match="no row to lock"):
        road._lock(SimpleNamespace(db=None), command, None)


@dataclass
class _Base:
    note: str


@dataclass
class _Given(_Base):
    reason: str


def test_a_class_only_a_helper_names_is_not_a_fault() -> None:
    """H3: the helper is typed for the base of what the rule is given."""
    from types import SimpleNamespace

    from dotmac_kernel import command_reading

    def helper(value: _Base) -> None:
        value.note  # noqa: B018

    def rule(ctx: object, value: _Given) -> None:
        helper(value)

    command = SimpleNamespace(
        rule=rule,
        consequence=None,
        blocked=None,
        ground_content=None,
        bookings=lambda: (),
        root=None,
        no_root=None,
        needs_reason=True,
        effect=None,
        move=None,
        person_only=False,
        job_only=False,
    )
    faults, unseen, _ = command_reading.judge(command)
    assert not faults
    assert any("named by a helper" in line for line in unseen)
