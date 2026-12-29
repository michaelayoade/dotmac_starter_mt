"""The kernel's status tones and the design system's badge tones agree.

`dotmac_kernel.status_vocabulary.STATUS_TONES` is the set a module may declare;
`dotmac_ui.STATUS_BADGE` is what can paint it. The kernel never imports
`dotmac_ui`, so nothing else would notice one side growing a tone.
"""

from __future__ import annotations

import dotmac_ui
import pytest
from dotmac_kernel.status_vocabulary import STATUS_TONES


@pytest.mark.parametrize("tone", sorted(STATUS_TONES))
def test_every_kernel_tone_has_a_badge_modifier(tone: str) -> None:
    assert f"dmui-status-badge--{tone}" in dotmac_ui.STATUS_BADGE.classes


def test_every_badge_tone_modifier_is_a_kernel_tone() -> None:
    modifiers = {
        cls.removeprefix("dmui-status-badge--")
        for cls in dotmac_ui.STATUS_BADGE.classes
        if cls.startswith("dmui-status-badge--")
    }
    assert modifiers == set(STATUS_TONES)


def test_the_parity_check_would_fire() -> None:
    """Sensitivity: a tone with no modifier is detected."""
    assert "dmui-status-badge--bogus" not in dotmac_ui.STATUS_BADGE.classes
