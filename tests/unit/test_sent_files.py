"""A sending is prepared, looked at, then recorded as sent."""

from __future__ import annotations

from dotmac_compliance_reporting import (
    definitions,  # noqa: F401
    sent,
)
from dotmac_compliance_reporting.models import SentFile
from dotmac_kernel.doctype import kind_of


def test_the_file_is_fixed_once_looked_at() -> None:
    kind = kind_of(SentFile.__table__)
    assert kind.files == (sent.PREPARING,)
    steps = {a.code: (a.from_states, a.to) for a in kind.lifecycle.actions}
    assert steps["send"] == ((sent.LOOKED,), sent.SENT)
    assert steps["back"] == ((sent.LOOKED,), sent.PREPARING)
