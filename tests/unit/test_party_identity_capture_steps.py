"""Sending is the step's own command, and after the visit a request is closed or
filed by a step, the unsent photo first. Written new, not run."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from dotmac_party.identity_captures import CaptureProgress, IdentityCapture
from dotmac_work_orders import identity_paper_link
from dotmac_work_orders.lifecycle import TERMINAL_STATUSES


def test_a_sent_paper_has_a_step_nobody_presses() -> None:
    steps = {a.code: a for a in IdentityCapture.__kind__.lifecycle.actions}
    assert set(steps["file"].from_states) == {"sent"} and steps["file"].to == "filed"
    assert steps["file"].job_only
    assert set(steps["file"].follows) == set(steps["close"].follows) == {"visit_over"}
    assert not steps["send"].follows


def test_the_end_of_a_visit_closes_and_files_by_the_steps(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    done: list[str] = []

    @contextmanager
    def _acting(db, module, model, code, *, cause):  # type: ignore[no-untyped-def]
        done.append(f"{code}:{cause}")
        yield

    asked = SimpleNamespace(
        id=uuid4(), progress=CaptureProgress.ASKED, holder_party_id=uuid4()
    )
    sent = SimpleNamespace(
        id=uuid4(), progress=CaptureProgress.SENT, holder_party_id=uuid4()
    )
    ended = next(iter(TERMINAL_STATUSES)).value
    visit = SimpleNamespace(id=uuid4(), status=ended)
    monkeypatch.setattr(identity_paper_link, "acting", _acting)
    monkeypatch.setattr(identity_paper_link, "_visit", lambda *_: visit)
    monkeypatch.setattr(identity_paper_link, "_of_visit", lambda *_: [asked, sent])
    monkeypatch.setattr(
        identity_paper_link, "_release", lambda *_: done.append("released")
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(flush=lambda: None), tenant_id=uuid4(), now=None
    )
    identity_paper_link.close_requests(
        ctx, identity_paper_link.WorkOrder, "complete", visit.id, None
    )
    assert done == ["released", "close:visit_over", "file:visit_over"]
    assert asked.progress == CaptureProgress.CLOSED
    assert sent.progress == CaptureProgress.FILED
