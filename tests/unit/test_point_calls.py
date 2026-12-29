"""The words of an extension point, kept around the owner's call."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_kernel import point_calls
from dotmac_kernel.audit_record import AuditEvent  # noqa: F401  (its table)
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    ContributionError,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.messaging.models import OutboxEvent


class _Target:
    words = "Billed"

    def state(self, db, tenant_id):
        raise RuntimeError("broken")

    def says_no(self, db, tenant_id):
        raise NotFoundError("no")

    def writes(self, db, tenant_id):
        db.add(OutboxEvent(tenant_id=tenant_id, event_type="a.b", payload={}))
        db.flush()
        return "written"

    def other(self):
        return 1


def _partner(*asks: Ask):
    point = ExtensionPoint("made.up", Partner, asks=asks)
    return point_calls.wrapped(point, Partner("maker", _Target())).target


@pytest.fixture(autouse=True)
def nothing_seen():
    point_calls._listed.clear()
    point_calls._said.set(())


@pytest.mark.parametrize(
    "ask",
    [
        Ask("x", when="later"),
        Ask("x", when="page", writes=True),
        Ask("x", when="save", fails="leave_out"),
        Ask("x", when="save", fails="leave_out", instead=0),
        Ask("x", when="job", fails="leave_out", instead=None),
    ],
)
def test_what_cannot_be_kept_cannot_be_said(ask) -> None:
    with pytest.raises(ContributionError):
        ExtensionPoint("made.up", Partner, asks=(ask,))


@pytest.mark.parametrize(
    "how",
    [{"entry_type": Check, "absent": Absence.STILL_ASKED}, {"absent": Absence.REFUSED}],
)
def test_a_guard_is_never_left_out(how) -> None:
    ask = Ask("ask", when="save", fails="leave_out", instead=None)
    with pytest.raises(ContributionError, match="guard"):
        ExtensionPoint("made.up", how.pop("entry_type", Partner), asks=(ask,), **how)


def test_a_point_that_says_nothing_is_left_as_it_is() -> None:
    entry = Partner("maker", _Target())
    assert point_calls.wrapped(ExtensionPoint("made.up", Partner), entry) is entry


def test_what_a_target_lacks_stays_absent_and_plain_values_pass() -> None:
    target = _partner(Ask("state", when="save"))
    assert getattr(target, "delivery", None) is None
    assert target.words == "Billed"
    assert target.other() == 1
    assert ("made.up", "other", "unnamed") in point_calls.listed()


def test_a_check_that_breaks_answers_no(db, tenant_row) -> None:
    def broken(db, **_):
        raise RuntimeError("broken")

    point = ExtensionPoint(
        "made.up",
        Check,
        absent=Absence.STILL_ASKED,
        asks=(Ask("ask", when="save"),),
    )
    check = point_calls.wrapped(point, Check("maker", broken))
    assert check.ask(db, tenant_id=tenant_row.id) == point_calls.COULD_NOT_CHECK


def test_a_no_passes_on_and_marks_nothing(db, tenant_row) -> None:
    with pytest.raises(NotFoundError):
        _partner(Ask("says_no", when="save")).says_no(db, tenant_row.id)
    assert not db.info.get(point_calls._MARKS)


def test_a_swallowed_fault_that_is_committed_is_listed(db, tenant_row) -> None:
    target = _partner(Ask("state", when="save"))
    with pytest.raises(RuntimeError):
        target.state(db, tenant_row.id)
    db.commit()
    assert ("made.up", "state", "swallowed") in point_calls.listed()


def test_a_write_said_not_to_happen_is_listed(db, tenant_row) -> None:
    target = _partner(Ask("writes", when="save"))
    assert target.writes(db, tenant_row.id) == "written"
    assert ("made.up", "writes", "write") in point_calls.listed()


def test_left_out_of_a_page_is_said(db) -> None:
    ask = Ask("state", when="page", fails="leave_out", instead=None)
    assert _partner(ask).state(db, uuid4()) is None
    assert point_calls.left_out_said() == ("Part of this could not be read (maker).",)


class _Own:
    key = "maker"

    def state(self):
        return "own"


def test_an_entry_of_its_own_class_stays_one() -> None:
    point = ExtensionPoint("made.up", _Own, asks=(Ask("state", when="page"),))
    entry = point_calls.wrapped(point, _Own())
    assert isinstance(entry, _Own)
    assert entry.state() == "own"


def test_a_target_that_is_the_call_is_wrapped() -> None:
    def lies_behind(db, tenant_id):
        raise NotFoundError("no")

    point = ExtensionPoint("made.up", Partner, asks=(Ask("target", when="save"),))
    entry = point_calls.wrapped(point, Partner("maker", lies_behind))
    with pytest.raises(NotFoundError):
        entry.target(None, uuid4())


def test_a_call_from_within_a_save_is_listed_unless_left_out(db, tenant_row) -> None:
    db._flushing = True
    try:
        assert _partner(Ask("writes", when="save", writes=True)).other() == 1
        with pytest.raises(RuntimeError):
            _partner(Ask("state", when="save")).state(db, tenant_row.id)
        leave = Ask("state", when="save", fails="leave_out", instead=None)
        with pytest.raises(ContributionError, match="within a save"):
            _partner(leave).state(db, tenant_row.id)
    finally:
        db._flushing = False
    assert ("made.up", "state", "flush") in point_calls.listed()


def test_a_pair_that_holds_the_call_is_kept_around_it() -> None:
    def reads(db, tenant_id):
        raise NotFoundError("no")

    point = ExtensionPoint("made.up", Partner, asks=(Ask("target", when="save"),))
    audience, call = point_calls.wrapped(
        point, Partner("maker", ("staff", reads))
    ).target
    assert audience == "staff"
    with pytest.raises(NotFoundError):
        call(None, uuid4())


@pytest.mark.parametrize("target", [{"a": 1}, ("staff", len), _Target])
def test_a_shape_that_cannot_be_kept_is_refused_at_the_start(target) -> None:
    point = ExtensionPoint("made.up", Partner, asks=(Ask("state", when="save"),))
    with pytest.raises(ContributionError, match="made.up"):
        point_calls.wrapped(point, Partner("maker", target))
