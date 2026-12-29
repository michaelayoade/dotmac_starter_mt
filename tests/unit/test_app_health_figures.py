"""Only counts leave: by section, state and alarm."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    WORKING,
    HealthLine,
    HealthSection,
    ReadSection,
)
from dotmac_kernel.app_health_figures import counts
from dotmac_kernel.web_surfaces import LocalizedText


def test_counts_hold_no_line_name() -> None:
    section = HealthSection(
        "a.b", LocalizedText("a.b.title", "B"), lambda _: (), alarm="now"
    )
    read = ReadSection("a", section, (HealthLine("a name", "7", WORKING),))
    found = counts([read])
    assert found[("a.b", WORKING, "now")] == 1
    assert "a name" not in str(found)
