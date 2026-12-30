"""Leave taken back no longer counts as away for who is on duty (W6)."""

from __future__ import annotations

import inspect

from dotmac_workforce import groups


def test_on_duty_leaves_withdrawn_absences_out() -> None:
    assert "withdrawn_at.is_(None)" in inspect.getsource(groups.on_duty)
