"""D-2446: "yes" on a sign-in question that no longer holds is refused in words
that say why, and nothing is changed. Made-up data. Written, never run.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.models import AccessLink, PortalAccess
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_party import directory
from dotmac_party import sign_in_address as asked
from dotmac_party.models import PartyContactPoint
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)
POINT = PartyContactPoint(party_id=uuid4(), normalized_value="a@example.test")
QUESTION = AccessLink(made_by=uuid4(), created_at=NOW)
SIGN_IN = PortalAccess(email="b@example.test", updated_at=NOW + timedelta(hours=1))


def _refused(code: str):
    def refuse(*_a, **_k):
        raise portal_auth.InviteRefused(code)

    return refuse


@pytest.mark.parametrize(
    ("now", "says"),
    [
        ({"_point": lambda *_: None}, "not on your contact details"),
        ({"links_of": lambda *_a, **_k: []}, "no longer holds"),
        ({"_not_taken": lambda *_: False}, "another sign-in uses this address"),
        ({"_access": lambda *_: SIGN_IN}, "changed or withdrawn after we asked"),
        ({"app_address": lambda *_: ""}, "can't be done now"),
        ({"invite": _refused("portal_shut")}, "portal is not open"),
        ({"invite": _refused("somebody_else")}, "another sign-in uses this address"),
        ({"invite": _refused("person_off")}, "no longer holds"),
    ],
    ids=[
        "address removed",
        "taken back",
        "address used",
        "sign-in moved",
        "no address of the app",
        "portal shut",
        "used at the last moment",
        "person off",
    ],
)
def test_the_page_says_why(monkeypatch, now, says) -> None:
    kept: list[object] = []
    usual = {
        "_point": lambda *_: POINT,
        "links_of": lambda *_a, **_k: [QUESTION],
        "_not_taken": lambda *_: True,
        "_access": lambda *_: None,
        "app_address": lambda *_: "https://app.example.test",
    }
    for name, answer in {**usual, **now}.items():
        if name != "invite":
            real = getattr(asked, name)
            monkeypatch.setattr(asked, name, stand_in(real, answer))
    for name, answer in {
        "who_stays": lambda _db, _tenant, party: party,
        "invite": now.get("invite", lambda **_: kept.append("invited")),
    }.items():
        real = getattr(portal_auth, name)
        monkeypatch.setattr(portal_auth, name, stand_in(real, answer))
    record = directory.record_own_confirmation
    monkeypatch.setattr(
        directory,
        "record_own_confirmation",
        stand_in(record, lambda *_a, **_k: None),
    )
    code = asked.PURPOSES[0].code
    with pytest.raises(LinkRefused) as refused:
        asked._answered(Session(), uuid4(), CUSTOMER, code, uuid4(), {"answer": "yes"})
    # what `access_link_web.act` puts on the page
    assert says in refused.value.words.default
    assert "Nothing was changed" in refused.value.words.default
    assert not kept
