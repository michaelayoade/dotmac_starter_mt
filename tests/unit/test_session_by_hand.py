"""D-537: a session nothing can end stands on "To stop by hand"."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_network_control import desired
from dotmac_services.network_link import _Network


@pytest.mark.parametrize(
    ("on", "ends", "seeing", "expected"),
    [
        (False, True, (), True),
        (False, True, (object(),), False),
        (False, False, (), False),
        (True, True, (), False),
    ],
)
def test_only_a_login_off_that_nothing_can_end(
    monkeypatch: pytest.MonkeyPatch,
    on: bool,
    ends: bool,
    seeing: tuple[object, ...],
    expected: bool,
) -> None:
    part = SimpleNamespace(
        section=desired.LOGIN,
        wanted=f'{{"on": {str(on).lower()}, "end_session": {str(ends).lower()}}}',
    )
    monkeypatch.setattr(desired, "_by_ref", lambda *a: SimpleNamespace(id=uuid4()))
    monkeypatch.setattr(desired, "_sections", lambda *a: [part])
    monkeypatch.setattr(desired, "active_contributions", lambda point: seeing)
    said = desired.session_unclosable(None, tenant_id=uuid4(), login_id=uuid4())
    assert said is expected


@pytest.mark.parametrize("taken", [False, True])
def test_only_a_stop_the_server_took_is_listed(
    monkeypatch: pytest.MonkeyPatch, taken: bool
) -> None:
    monkeypatch.setattr(desired, "session_unclosable", lambda *a, **k: True)
    monkeypatch.setattr(_Network, "stopped", lambda *a: taken)
    db = SimpleNamespace(scalar=lambda query: uuid4())
    assert _Network().session_by_hand(db, uuid4(), uuid4()) is taken
