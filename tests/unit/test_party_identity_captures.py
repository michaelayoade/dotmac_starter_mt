"""What a technician sends about a customer's identity: once, during the visit,
and gone from them afterwards. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_party import identity_captures
from dotmac_work_orders import identity_paper_link


def test_the_technician_sees_asked_and_sent_during_the_visit_and_no_detail() -> None:
    kind = identity_captures.IdentityCapture.__kind__
    (said,) = kind.shown
    assert said.audience == "installer"
    assert dict(said.only) == {"progress": ("asked", "sent")}
    assert set(said.fields) == {"reference", "progress"}
    assert not said.files
    # who reads the photo reads the number on it
    assert kind.read == "party.identity_capture.show"


def test_the_history_holds_neither_the_birth_date_nor_how_they_agreed() -> None:
    kind = identity_captures.IdentityCapture.__kind__
    assert {"born_on", "consent_said"} <= set(kind.unrecorded)


def test_it_is_off_until_switched_on() -> None:
    assert identity_paper_link.ON.default is False


@pytest.mark.parametrize("born", ["1899-12-31", "2999-01-01", "yesterday"])
def test_a_date_of_birth_that_cannot_be_is_refused(born: str) -> None:
    with pytest.raises(ActionRefused):
        identity_captures._born(born)


def test_nothing_is_sent_where_nobody_answers_for_the_visit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    monkeypatch.setattr(identity_captures, "active_contributions", lambda point: ())
    ctx = SimpleNamespace(actor_id=str(person), db=None, tenant_id=uuid4())
    row = SimpleNamespace(holder_party_id=person, visit_id=uuid4())
    assert not identity_captures._on_visit(ctx, row)  # type: ignore[arg-type]


def test_a_merge_takes_the_papers_and_nothing_is_asked_without_the_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import party_held
    from dotmac_work_orders import identity_paper_link

    moved = {(table, column) for _, table, column in party_held.movable()}
    assert ("identity_captures", "party_id") in moved
    assert identity_paper_link.MERGE_COVERED is True
    monkeypatch.setattr(identity_paper_link, "_days", lambda db, tenant: 0)
    assert not identity_paper_link.ready(None, uuid4())  # type: ignore[arg-type]
