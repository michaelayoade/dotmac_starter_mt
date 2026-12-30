"""For web tests of something else than the code: the person's own code is
taken as typed rightly. The check itself has its own tests
(``test_confirm_own_code``, ``test_access_presses``)."""

from __future__ import annotations

import pytest
from dotmac_kernel import list_action
from dotmac_kernel.confirm_self import Confirmed
from dotmac_staff_workspace.access import own_code


def stand_in(monkeypatch: pytest.MonkeyPatch) -> None:
    for road in (list_action, own_code):
        monkeypatch.setattr(
            road, "confirm_self", lambda tenant, actor, code: Confirmed(actor)
        )
