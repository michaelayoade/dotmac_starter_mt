"""An invitation's status moves by a declared action nobody presses (written,
not run)."""

from __future__ import annotations

import inspect

from dotmac_kernel.doctype import kind_of
from dotmac_surveys.models import SurveyInvitation
from dotmac_surveys.screens import (
    due,
    invitations,  # noqa: F401  (declares the kind)
)


def test_every_end_of_an_invitation_has_its_own_step() -> None:
    kind = kind_of(SurveyInvitation.__table__)
    assert kind is not None
    followed = {
        one.to: (one.follows, one.job_only) for one in kind.lifecycle.actions if one.to
    }
    assert followed == {
        "completed": (("response_received",), True),
        "expired": (("link_ended",), True),
        "withdrawn": (("subject_ended",), True),
    }


def test_the_timed_work_ends_a_link_by_its_step() -> None:
    """The write stands inside the step, not beside it."""
    source = inspect.getsource(due.run_job)
    step_at = source.index('step(db, "expired", "link_ended")')
    assert step_at < source.index("row.status = InvitationStatus.EXPIRED.value")
