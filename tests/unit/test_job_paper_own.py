"""Who handed a paper in doesn't accept it while somebody else holds the right.
Stand-ins only; no database. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_projects import wiring


def test_your_own_paper_waits_for_somebody_else_where_there_is_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    me, other = uuid4(), uuid4()
    monkeypatch.setattr(wiring, "object_session", lambda _: object())
    held = [SimpleNamespace(id=me), SimpleNamespace(id=other)]
    monkeypatch.setattr(wiring, "holders", lambda *_: held)
    paper = SimpleNamespace(handed_in_by=me, tenant_id=uuid4())
    mine = SimpleNamespace(actor_id=str(me))
    assert wiring._own_paper(mine, paper)  # type: ignore[arg-type]
    theirs = SimpleNamespace(actor_id=str(other))
    assert wiring._own_paper(theirs, paper) is None  # type: ignore[arg-type]
    del held[1]
    assert wiring._own_paper(mine, paper) is None  # type: ignore[arg-type]


@pytest.mark.parametrize("own", [True, False])
def test_the_history_says_who_accepted_their_own_paper(
    monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    # D-1211
    me = uuid4()
    written: list[str] = []
    monkeypatch.setattr(wiring, "object_session", lambda _: object())
    monkeypatch.setattr(
        wiring, "write_audit_event", lambda db, **said: written.append(said["action"])
    )
    paper = SimpleNamespace(
        handed_in_by=me if own else uuid4(), tenant_id=uuid4(), id=uuid4()
    )
    wiring._accepted(SimpleNamespace(actor_id=str(me)), paper, None, None)  # type: ignore[arg-type]
    assert written == (["projects.job_paper.accepted_own"] if own else [])
