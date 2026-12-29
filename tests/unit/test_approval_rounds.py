"""A round ends when its record leaves it, and a vote is for one version
(D-1015, D-1002). The record is a stand-in: what is under test is approvals'
own part, whatever the kind."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_approvals import (
    DecisionAction,
    RunState,
    Shown,
    get_run,
    registry,
    rounds,
)
from dotmac_approvals.contracts import OlderVersion
from dotmac_approvals.models import ProcessSetting
from sqlalchemy.orm import Session

from tests.unit.test_approvals_processes import (
    ADMIN,
    DIGEST,
    FIONA,
    JOURNAL,
    TENANT,
    Organisation,
    _journal,
    db,  # noqa: F401
    org,  # noqa: F401
)

OTHER = "sha256:" + "f" * 64


class _Record:
    """What the record waits with now, per round."""

    def __init__(self) -> None:
        self.waits: str | None = DIGEST
        self.voted: list[object] = []

    def stands(self, *_: object) -> str | None:
        return self.waits


def _register(
    monkeypatch: pytest.MonkeyPatch, record: _Record, *, ends_on_change: bool = False
) -> None:
    held = registry.RegisteredProcess(
        JOURNAL.code,
        JOURNAL,
        lambda *said: record.voted.append(said),
        stands=record.stands,
        watched=((ProcessSetting, "process_code"),),
        ends_on_change=ends_on_change,
    )
    monkeypatch.setattr(registry, "registered_processes", lambda: {JOURNAL.code: held})


def _ballot(run_id: object) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=TENANT,
        subject_id="j1",
        shown=Shown(run_id, DIGEST, 1),  # type: ignore[arg-type]
        actor_id=FIONA,
        vote=DecisionAction.APPROVE,
        lowered=(),
    )


@pytest.mark.parametrize("now", [OTHER, None], ids=["changed", "left"])
def test_a_vote_for_an_older_version_is_refused(
    db: Session,  # noqa: F811
    org: Organisation,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    now: str | None,
) -> None:
    run = _journal(db, org)
    record = _Record()
    _register(monkeypatch, record)
    record.waits = now
    with pytest.raises(OlderVersion):
        registry.decide(
            db,
            ballot=_ballot(run.id),  # type: ignore[arg-type]
            people=org,
            code=JOURNAL.code,
        )
    assert not record.voted


def _touched(db: Session) -> None:  # noqa: F811
    db.info[rounds.TOUCHED] = {(TENANT, JOURNAL.code, "j1")}


@pytest.mark.parametrize(
    ("now", "ends_on_change", "state"),
    [
        (None, False, RunState.CANCELLED),
        (DIGEST, False, RunState.OPEN),
        # a record that stands in a waiting status keeps its round
        (OTHER, False, RunState.OPEN),
        (OTHER, True, RunState.CANCELLED),
    ],
    ids=["went_back", "as_asked", "waiting_status", "draft_changed"],
)
def test_the_save_ends_the_round_its_record_left(
    db: Session,  # noqa: F811
    org: Organisation,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    now: str | None,
    ends_on_change: bool,
    state: RunState,
) -> None:
    run = _journal(db, org)
    record = _Record()
    _register(monkeypatch, record, ends_on_change=ends_on_change)
    record.waits = now
    _touched(db)
    rounds.settle(db)
    assert get_run(db, tenant_id=TENANT, run_id=run.id).state == state


def test_a_savepoint_ends_nothing(
    db: Session,  # noqa: F811
    org: Organisation,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a submit moves the record before it notes the new round
    run = _journal(db, org)
    record = _Record()
    record.waits = None
    _register(monkeypatch, record)
    with db.begin_nested():
        _touched(db)
        rounds.settle(db)
        assert get_run(db, tenant_id=TENANT, run_id=run.id).state == RunState.OPEN


def test_a_written_record_is_noted(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _register(monkeypatch, _Record())
    db.add(
        ProcessSetting(
            tenant_id=TENANT,
            process_code="j1",
            approval_required=False,
            allow_own_approval=True,
            allow_repeat_approver=True,
            require_approver_limit=False,
            above_approved="ignore",
            skip_within_approved=False,
            updated_by=ADMIN,
        )
    )
    rounds.noted(db)
    assert db.info[rounds.TOUCHED] == {(TENANT, JOURNAL.code, "j1")}
