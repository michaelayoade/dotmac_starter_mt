"""Who runs the expiry of commercial agreements."""

from __future__ import annotations

from dotmac_commercial_agreements.manifest import module as core
from dotmac_commercial_agreements.screens import module as with_screens


def test_only_the_control_plane_takes_the_job() -> None:
    assert [(j.code, j.plane) for j in core.jobs] == [
        ("commercial_agreements.expire", "platform")
    ]
    # the app with signing screens takes its contracts' days, never the expiry
    assert [(j.code, str(j.plane)) for j in with_screens.jobs] == [
        ("commercial_agreements.contract_days", "tenant")
    ]
