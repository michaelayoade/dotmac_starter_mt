"""A module that is switched off is never read as "nothing to ask" (D-2107 to
D-2110). Written new, not run.

Stand-ins: no database; which modules run is given by each case.
"""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_collections import chasing
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import SaidRefusal
from dotmac_money_flows import charging, jobs, period_port, void_answer

TENANT = uuid.uuid4()
KEY = SimpleNamespace(source_system="usage_rating", source_kind="usage_rating.period")


def _no_source_runs(monkeypatch: pytest.MonkeyPatch, *, off: bool) -> None:
    keys = frozenset({KEY.source_kind}) if off else frozenset()
    monkeypatch.setattr(charging, "active_contributions", lambda point: ())
    monkeypatch.setattr(charging, "switched_off_keys", lambda point: keys)


def test_stop_is_refused_while_the_charges_owner_is_switched_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_source_runs(monkeypatch, off=True)
    with pytest.raises(ConflictError, match="Usage rating holds this charge"):
        charging.stop_would_end_billing(None, TENANT, KEY)  # type: ignore[arg-type]


def test_stop_passes_where_the_charges_owner_was_never_here(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_source_runs(monkeypatch, off=False)
    assert not charging.stop_would_end_billing(None, TENANT, KEY)  # type: ignore[arg-type]


@pytest.mark.parametrize("again", [False, True])
def test_a_void_is_refused_while_the_charges_owner_is_switched_off(
    monkeypatch: pytest.MonkeyPatch, again: bool
) -> None:
    _no_source_runs(monkeypatch, off=True)
    monkeypatch.setattr(void_answer, "active_contributions", lambda point: ())
    key = (KEY.source_system, KEY.source_kind, "1", "1")
    with pytest.raises(SaidRefusal) as said:
        void_answer._answer(None, TENANT, key, again, None, "")  # type: ignore[arg-type]
    assert said.value.word is not None
    assert "Usage rating holds this charge" in said.value.word.default


def test_nothing_is_marked_not_kept_while_nobody_can_end_the_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chasing, "partner", lambda point: None)
    monkeypatch.setattr(
        chasing, "switched_off_keys", lambda point: frozenset({"collections_billing"})
    )
    # no session: any read or save would fail
    assert chasing.mark_not_kept(None, TENANT, datetime.now(UTC)) == 0  # type: ignore[arg-type]


def test_where_nobody_ever_kept_one_the_run_still_looks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chasing, "partner", lambda point: None)
    monkeypatch.setattr(chasing, "switched_off_keys", lambda point: frozenset())
    looked: list[object] = []

    def scalars(said: object) -> SimpleNamespace:
        looked.append(said)
        return SimpleNamespace(all=list)

    db = SimpleNamespace(scalars=scalars)
    assert chasing.mark_not_kept(db, TENANT, datetime.now(UTC)) == 0  # type: ignore[arg-type]
    assert len(looked) == 1


def test_a_let_go_the_owner_never_heard_of_waits_until_it_is_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account, gone, standing = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    told: list[uuid.UUID] = []
    owner = SimpleNamespace(
        still_held=lambda db, tenant: [(account, gone), (account, standing)],
        let_go=lambda db, tenant, hold_id: told.append(hold_id),
    )
    monkeypatch.setattr(
        period_port,
        "open_holds",
        lambda db, scope, account_id: [SimpleNamespace(id=standing)],
    )
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))

    def switched_off_sessions() -> None:
        pytest.fail("a save was opened with nobody to tell")

    monkeypatch.setattr(jobs, "period_owner", lambda: None)
    nobody = SimpleNamespace(transaction=switched_off_sessions)
    assert jobs._pass_on_let_go(nobody, TENANT) == set()
    monkeypatch.setattr(jobs, "period_owner", lambda: owner)
    assert jobs._pass_on_let_go(sessions, TENANT) == set()
    assert told == [gone]


def test_a_let_go_that_fails_is_counted_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def let_go(db: object, tenant: uuid.UUID, hold_id: uuid.UUID) -> None:
        raise RuntimeError("no answer")

    missed = [uuid.uuid4()]
    for name, value in {
        "running_job": lambda: "job",
        "reaches_real_people": lambda db, tenant: False,
        "begun_with": lambda db, tenant: None,
        "company_day": lambda db, tenant, at: at,
        "may_charge": lambda db, tenant, day: False,
        "get_paid_time_changes": lambda db, tenant, unpaid_only: [],
        "drop_settled": lambda db, tenant: None,
        "period_owner": lambda: SimpleNamespace(let_go=let_go),
        "not_passed_on": lambda db, tenant, owner: missed,
    }.items():
        monkeypatch.setattr(jobs, name, value)
    db = SimpleNamespace(scalars=lambda said: [])
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    context = SimpleNamespace(tenant_id=TENANT, scheduled_for=datetime.now(UTC))
    done = jobs.waiting_charges(sessions, None, context)
    assert done.counters is not None
    assert done.counters["failed"] == 1
    assert done.detail == "RuntimeError"
