"""A yes pressed on a link for offers says "wants offers here", not "this
address is theirs, confirmed for papers": a claimed address stays claimed and
is opened to offers only. A merge takes confirmations off what
moves."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_party import addresses, directory, service
from dotmac_party.contracts import ContactVerificationStatus
from dotmac_party.models import PartyContactPoint
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

_ADDRESS = "made.up@example.test"


def _point(party_id: Any, consent: str = "unknown", **more: Any) -> Any:
    held: dict[str, Any] = {
        "id": uuid4(),
        "party_id": party_id,
        "is_active": True,
        "consent_status": consent,
        "verification_status": directory.CLAIMED,
        "verification_source": None,
        "verified_at": None,
        "channel_type": "email",
        "normalized_value": _ADDRESS,
        "scope_key": "",
        "is_primary": False,
    }
    return SimpleNamespace(**{**held, **more})


def _press(monkeypatch: pytest.MonkeyPatch, points: list[Any], party_id: Any) -> None:
    monkeypatch.setattr(directory, "set_contact_consent", lambda *a, **k: None)
    db = SimpleNamespace(
        scalars=lambda _query: SimpleNamespace(all=lambda: points), flush=lambda: None
    )
    directory.agree_to_marketing(
        db,  # type: ignore[arg-type]
        uuid4(),
        "email",
        _ADDRESS,
        party_id=party_id,
        source="confirmed-link:x",
        at=datetime.now(UTC),
    )


def test_the_press_leaves_the_address_claimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    theirs = uuid4()
    mine, someone = _point(theirs), _point(uuid4())
    _press(monkeypatch, [mine, someone], theirs)
    assert (mine.verification_status, mine.verification_source) == (
        directory.CLAIMED,
        directory.BY_OFFERS,
    )
    assert mine.verified_at is None
    assert someone.verification_status == directory.CLAIMED


def test_a_no_anywhere_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    theirs = uuid4()
    mine = _point(theirs)
    _press(monkeypatch, [mine, _point(uuid4(), "opted_out")], theirs)
    assert mine.verification_status == directory.CLAIMED


@pytest.mark.parametrize("by", [directory.BY_CUSTOMER, directory.BY_EMPLOYER])
def test_a_merge_takes_the_confirmation_off_what_moves(by: str) -> None:
    keep, drop = uuid4(), uuid4()
    moved = _point(
        drop,
        verification_status="verified",
        verification_source=by,
        verified_at=datetime.now(UTC),
    )
    found = iter(([], [moved]))
    db = SimpleNamespace(scalars=lambda _query: next(found), flush=lambda: None)
    directory._move_points(db, uuid4(), keep, drop)  # type: ignore[arg-type]
    assert moved.party_id == keep
    assert (moved.verification_source, moved.verified_at) == (None, None)
    assert moved.verification_status == "unverified"


@pytest.mark.parametrize(
    ("stays", "gone", "after"),
    [
        # ended on the one that stays, in use on the other (D-1695)
        (
            {"is_active": False},
            {"verification_status": "unverified"},
            (True, "unverified"),
        ),
        # ...and the other only claimed it: claimed it stays
        ({"is_active": False}, {"verification_status": "pending"}, (True, "pending")),
        # only claimed on the one that stays
        ({}, {"verification_status": "unverified"}, (True, "unverified")),
        # ended on both, or claimed on both: as it was
        ({"is_active": False}, {"is_active": False}, (False, "pending")),
        ({}, {}, (True, "pending")),
    ],
)
def test_a_merge_keeps_the_number_in_use(
    stays: dict[str, Any], gone: dict[str, Any], after: tuple[bool, str]
) -> None:
    keep, drop = uuid4(), uuid4()
    mine, other = _point(keep, **stays), _point(drop, **gone)
    found = iter(([mine], [other]))
    db = SimpleNamespace(scalars=lambda _query: next(found), flush=lambda: None)
    directory._move_points(db, uuid4(), keep, drop)  # type: ignore[arg-type]
    assert (mine.is_active, mine.verification_status) == after
    assert other.party_id == drop and mine.consent_status == "unknown"


@pytest.mark.parametrize(
    ("said", "source", "after", "reached"),
    [
        ("opted_in", None, "unknown", False),
        ("opted_out", None, "opted_out", False),
        # said by whoever holds it: it counted before and still does
        ("opted_in", directory.BY_OFFERS, "opted_in", True),
    ],
)
def test_a_merge_opens_no_offer_on_a_claimed_way(
    said: str, source: str | None, after: str, reached: bool
) -> None:
    """D-1708: only claimed on the record that stays, in use on the other."""
    engine = create_engine("sqlite:///:memory:")
    PartyContactPoint.__table__.create(engine)
    tenant, keep, drop = uuid4(), uuid4(), uuid4()
    with Session(engine) as db:
        rows = []
        for party, status, consent, by in (
            (keep, directory.CLAIMED, said, source),
            (drop, "unverified", "unknown", None),
        ):
            rows.append(
                PartyContactPoint(
                    tenant_id=tenant,
                    party_id=party,
                    channel_type="email",
                    display_value=_ADDRESS,
                    normalized_value=_ADDRESS,
                    verification_status=status,
                    verification_source=by,
                    consent_status=consent,
                    is_active=True,
                )
            )
        db.add_all(rows)
        db.flush()
        directory._move_points(db, tenant, keep, drop)
        assert rows[0].consent_status == after
        assert directory.receives_offers(db, tenant, "email", _ADDRESS) is reached


@pytest.mark.parametrize("claimed", [False, True])
@pytest.mark.parametrize(
    ("said", "after"), [("opted_in", "unknown"), ("opted_out", "opted_out")]
)
def test_an_ended_way_comes_back_when_added_again(
    monkeypatch: pytest.MonkeyPatch, said: str, after: str, claimed: bool
) -> None:
    """D-1709."""
    engine = create_engine("sqlite:///:memory:")
    PartyContactPoint.__table__.create(engine)
    monkeypatch.setattr(directory.openers, "require_way_change", lambda *a, **k: None)
    monkeypatch.setattr(directory.openers, "notify_changed", lambda *a: None)
    monkeypatch.setattr(directory, "_audit", lambda *a: None)
    tenant, party = uuid4(), uuid4()
    with Session(engine) as db:
        ended = PartyContactPoint(
            tenant_id=tenant,
            party_id=party,
            channel_type="email",
            display_value=_ADDRESS,
            normalized_value=_ADDRESS,
            verification_status="verified",
            verification_source=directory.BY_CUSTOMER,
            verified_at=datetime.now(UTC),
            consent_status=said,
            is_active=False,
        )
        db.add(ended)
        db.flush()
        directory.add_contact_value(
            db,
            scope=TenantScope(tenant),
            can=lambda _right: True,
            actor=uuid4(),
            through=None,  # type: ignore[arg-type]
            party_id=party,
            channel="email",
            value=_ADDRESS,
            claimed=claimed,
        )
        assert (ended.is_active, ended.is_primary) == (True, False)
        assert ended.verification_status == (
            directory.CLAIMED if claimed else "unverified"
        )
        assert (ended.verification_source, ended.verified_at) == (None, None)
        assert ended.consent_status == after


def _table_with(**held: Any) -> tuple[Session, Any]:
    engine = create_engine("sqlite:///:memory:")
    PartyContactPoint.__table__.create(engine)
    given: dict[str, Any] = {
        "tenant_id": uuid4(),
        "party_id": uuid4(),
        "channel_type": "email",
        "display_value": _ADDRESS,
        "normalized_value": _ADDRESS,
        "consent_status": "opted_in",
        "is_active": True,
    }
    db = Session(engine)
    point = PartyContactPoint(**{**given, **held})
    db.add(point)
    db.flush()
    return db, point


def _road(db: Session, point: Any, road: str) -> None:
    scope = TenantScope(point.tenant_id)
    given: dict[str, Any] = {"scope": scope, "contact_point_id": point.id}
    theirs: dict[str, Any] = {"scope": scope, "party_id": point.party_id}
    if road == "staff confirms":
        directory.confirm_contact_value(db, by=directory.BY_STAFF, **given)
    elif road == "employer notes":
        directory.note_work_address(db, actor=uuid4(), value=_ADDRESS, **theirs)
    elif road == "holder confirms":
        directory.record_own_confirmation(db, channel="email", value=_ADDRESS, **theirs)
    elif road == "value changed":
        directory.change_contact_value(
            db,
            can=lambda _right: True,
            actor=uuid4(),
            through=None,  # type: ignore[arg-type]
            value="other@example.test",
            **given,
        )
    elif road == "command activates":
        service.set_contact_active(db, active=True, **given)
    else:
        service.set_contact_verification(
            db,
            status=ContactVerificationStatus.VERIFIED,
            source="challenge",
            occurred_at=datetime.now(UTC),
            **given,
        )


_CLAIMED_WAY: dict[str, Any] = {"verification_status": directory.CLAIMED}
_ENDED_WAY: dict[str, Any] = {"is_active": False, "verification_status": "unverified"}
_PRESSED_WAY = {**_CLAIMED_WAY, "verification_source": directory.BY_OFFERS}


@pytest.mark.parametrize(
    ("road", "way", "after"),
    [
        ("staff confirms", _CLAIMED_WAY, "unknown"),
        ("staff confirms", _PRESSED_WAY, "opted_in"),
        ("staff confirms", {"verification_status": "unverified"}, "opted_in"),
        ("employer notes", _CLAIMED_WAY, "unknown"),
        ("employer notes", _ENDED_WAY, "unknown"),
        ("holder confirms", _CLAIMED_WAY, "unknown"),
        ("holder confirms", _ENDED_WAY, "unknown"),
        ("holder confirms", _PRESSED_WAY, "opted_in"),
        ("value changed", {"verification_status": "unverified"}, "unknown"),
        ("value changed", _PRESSED_WAY, "unknown"),
        ("command activates", _ENDED_WAY, "unknown"),
        ("command verifies", _CLAIMED_WAY, "unknown"),
    ],
)
@pytest.mark.parametrize("said", ["opted_in", "opted_out"])
def test_an_old_yes_starts_to_count_on_no_road(
    monkeypatch: pytest.MonkeyPatch,
    road: str,
    way: dict[str, Any],
    after: str,
    said: str,
) -> None:
    for name in ("require_way_change", "notify_changed"):
        monkeypatch.setattr(directory.openers, name, lambda *a, **k: None)
    for name in ("_audit", "_keep_old", "_tell_old"):
        monkeypatch.setattr(directory, name, lambda *a, **k: None)
    monkeypatch.setattr(directory, "_signs_in", lambda *a: False)
    monkeypatch.setattr(directory, "_relied_on", lambda *a: set())
    db, point = _table_with(**way, consent_status=said)
    with db:
        _road(db, point, road)
        db.flush()
        assert point.consent_status == ("opted_out" if said == "opted_out" else after)


@pytest.mark.parametrize(
    ("said", "after"), [("opted_in", "unknown"), ("opted_out", "opted_out")]
)
def test_an_address_given_up_keeps_no_yes(
    monkeypatch: pytest.MonkeyPatch, said: str, after: str
) -> None:
    """D-1747."""
    monkeypatch.setattr(directory.openers, "notify_changed", lambda *a: None)
    for name in ("_audit", "_keep_old"):
        monkeypatch.setattr(directory, name, lambda *a, **k: None)
    db, point = _table_with(
        verification_status="verified",
        verification_source=directory.BY_CUSTOMER,
        consent_status=said,
    )
    with db:
        assert directory.stop_own_confirmation(
            db,
            scope=TenantScope(point.tenant_id),
            party_id=point.party_id,
            point_id=str(point.id),
        )
        assert point.consent_status == after


@pytest.mark.parametrize(
    ("said", "after"), [("opted_in", "unknown"), ("opted_out", "opted_out")]
)
def test_a_number_given_up_gets_no_offer_on_another_channel(
    monkeypatch: pytest.MonkeyPatch, said: str, after: str
) -> None:
    """D-1753: the yes is on the WhatsApp row, not on the row that is stopped."""
    monkeypatch.setattr(directory.openers, "notify_changed", lambda *a: None)
    for name in ("_audit", "_keep_old"):
        monkeypatch.setattr(directory, name, lambda *a, **k: None)
    number = "+2348000000001"
    db, point = _table_with(
        channel_type="phone",
        display_value=number,
        normalized_value=number,
        verification_status="verified",
        verification_source=directory.BY_CUSTOMER,
    )
    with db:
        other = PartyContactPoint(
            tenant_id=point.tenant_id,
            party_id=point.party_id,
            channel_type="whatsapp",
            display_value=number,
            normalized_value=number,
            consent_status=said,
            is_active=True,
        )
        db.add(other)
        db.flush()
        assert directory.stop_own_confirmation(
            db,
            scope=TenantScope(point.tenant_id),
            party_id=point.party_id,
            point_id=str(point.id),
        )
        assert other.consent_status == after
        assert point.verification_status == "unverified"
        held = addresses._held(db, point.tenant_id, point.party_id, "whatsapp")
        assert not any(one.proved for one in held)


def test_a_merge_takes_the_yes_of_a_way_that_was_ended() -> None:
    db, stays = _table_with(**_ENDED_WAY)
    with db:
        gone = PartyContactPoint(
            tenant_id=stays.tenant_id,
            party_id=uuid4(),
            channel_type="email",
            display_value=_ADDRESS,
            normalized_value=_ADDRESS,
            verification_status="unverified",
            is_active=True,
        )
        db.add(gone)
        db.flush()
        directory._move_points(db, stays.tenant_id, stays.party_id, gone.party_id)
        assert (stays.is_active, stays.consent_status) == (True, "unknown")


@pytest.mark.parametrize(
    ("main", "order"),
    [
        (False, ["own@example.test", "work@example.test"]),
        (True, ["work@example.test", "own@example.test"]),
    ],
)
def test_a_work_mailbox_is_never_proved_and_comes_last_unless_chosen(
    monkeypatch: pytest.MonkeyPatch, main: bool, order: list[str]
) -> None:
    from dotmac_party import addresses

    monkeypatch.setattr(directory, "agreed_to_marketing", lambda *a: False)
    rows = [
        ("work@example.test", "verified", directory.BY_EMPLOYER, main),
        ("own@example.test", "unverified", None, False),
    ]
    db = SimpleNamespace(execute=lambda _query: rows)
    held = addresses._held(db, uuid4(), uuid4(), "email")  # type: ignore[arg-type]
    assert [one.value for one in held] == order
    assert not any(one.proved for one in held)


def test_an_address_given_to_somebody_later_is_the_later_ones() -> None:
    """D-2014: Ada confirmed the mailbox, then HR recorded it as Bob's."""
    db, ada = _table_with(
        verification_status="verified",
        verification_source=directory.BY_CUSTOMER,
        verified_at=datetime(2030, 1, 1, tzinfo=UTC),
    )
    with db:
        bob = PartyContactPoint(
            tenant_id=ada.tenant_id,
            party_id=uuid4(),
            channel_type="email",
            display_value=_ADDRESS,
            normalized_value=_ADDRESS,
            verification_status="verified",
            verification_source=directory.BY_EMPLOYER,
            verified_at=datetime(2030, 2, 1, tzinfo=UTC),
            is_active=True,
        )
        db.add(bob)
        db.flush()

        def taken(who: Any) -> bool:
            return addresses.held_by_another_since(
                db, ada.tenant_id, who.party_id, _ADDRESS
            )

        assert (taken(ada), taken(bob)) == (True, False)
        bob.is_active = False
        db.flush()
        assert not taken(ada)
