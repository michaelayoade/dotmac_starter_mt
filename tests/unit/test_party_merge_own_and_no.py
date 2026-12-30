"""Putting two persons together: a "no" wins, nobody decides about their own
record, and what is done stays. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import contracts, directory
from dotmac_template_studio.models import NoticeOptOut
from dotmac_work_orders.models import WorkOrder, WorkOrderAssignment


def _point(channel: str, said: str):  # type: ignore[no-untyped-def]
    return SimpleNamespace(id=uuid4(), channel_type=channel, consent_status=said)


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> list:
    made: list = []

    def set_consent(_db, **said):  # type: ignore[no-untyped-def]
        made.append((said["contact_point_id"], said["status"].value, said["source"]))

    monkeypatch.setattr(directory, "set_contact_consent", set_consent)
    return made


def test_a_no_on_one_record_ends_the_yes_of_the_other(written: list) -> None:
    refused = _point("email", "opted_out")
    agreed = _point("email", "opted_in")
    elsewhere = _point("sms", "opted_in")
    for kept, dropped in (([refused], [agreed, elsewhere]), ([agreed], [refused])):
        written.clear()
        ids = directory._carry_no(None, uuid4(), kept, dropped)  # type: ignore[arg-type]
        assert ids == [str(agreed.id)]
        assert written == [(agreed.id, "opted_out", "merge")]


def test_a_records_own_two_answers_stay(written: list) -> None:
    both = [_point("email", "opted_out"), _point("email", "opted_in")]
    unsaid = [_point("email", "unknown")]
    assert directory._carry_no(None, uuid4(), both, unsaid) == []  # type: ignore[arg-type]
    assert written == []


@pytest.mark.parametrize(
    ("others", "super_admin", "may"),
    [
        ((), True, True),
        ((), False, False),
        (("somebody",), True, False),
    ],
)
def test_who_may_merge_their_own_record(
    monkeypatch: pytest.MonkeyPatch, others, super_admin, may
) -> None:
    actor = uuid4()
    holding = [
        SimpleNamespace(id=actor),
        *(SimpleNamespace(id=uuid4()) for _ in others),
    ]
    monkeypatch.setattr(directory, "holders", lambda *_: holding)
    monkeypatch.setattr(
        directory,
        "is_super_administrator",
        stand_in(directory.is_super_administrator, lambda *_: super_admin),
    )
    assert directory.may_merge_own(None, uuid4(), actor) is may  # type: ignore[arg-type]


@pytest.mark.parametrize("side", ["keep_id", "drop_id"])
def test_a_merge_into_or_of_oneself_is_refused(
    monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    actor = uuid4()
    monkeypatch.setattr(directory, "may_merge_own", lambda *_: False)
    named = {"keep_id": uuid4(), "drop_id": uuid4(), side: actor}
    with pytest.raises(contracts.PartyMergeRefused) as refused:
        directory.merge(
            None,  # type: ignore[arg-type]
            scope=SimpleNamespace(tenant_id=uuid4()),  # type: ignore[arg-type]
            can=lambda _right: True,
            actor=actor,
            reason="Kept twice",
            **named,
        )
    assert refused.value.why == contracts.OWN_MERGE


def _said(model, column: str):  # type: ignore[no-untyped-def]
    return model.__table__.c[column].info


def test_the_same_stop_on_both_does_not_block_a_merge() -> None:
    (said,) = _said(NoticeOptOut, "party_id").values()
    assert said.keeps_one


def test_a_finished_visit_keeps_who_did_it() -> None:
    for model, column in (
        (WorkOrder, "current_assignee_id"),
        (WorkOrder, "installer_id"),
        (WorkOrderAssignment, "assignee_id"),
    ):
        (said,) = _said(model, column).values()
        assert "'approved', 'canceled'" in said.in_merge
