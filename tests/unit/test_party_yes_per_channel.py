"""A yes belongs to a person, a number and a channel. New tests, unrun."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_party import directory, lists
from dotmac_party.models import PartyContactPoint
from dotmac_surveys.party_link import contact_address
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

_NUMBER = "+2348000000001"
_AT = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    tables = (PartyContactPoint.__table__, CommunicationSuppression.__table__)
    engine = engine.execution_options(
        schema_translate_map={table.schema: None for table in tables}
    )
    for table in tables:
        table.create(engine)
    with Session(engine) as session:
        yield session


def _row(db: Session, tenant: UUID, party: UUID, kind: str, **more: Any) -> Any:
    row = PartyContactPoint(
        tenant_id=tenant,
        party_id=party,
        channel_type=kind,
        normalized_value=_NUMBER,
        display_value=_NUMBER,
        **more,
    )
    db.add(row)
    db.flush()
    return row


def _yes(db: Session, tenant: UUID, party: UUID, channel: str) -> int:
    return directory.say_yes(
        db,
        scope=TenantScope(tenant),
        party_id=party,
        channel=channel,
        value=_NUMBER,
        source="test",
        at=_AT,
    )


def test_a_yes_for_sms_is_no_yes_for_whatsapp(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    _row(db, tenant, party, "phone", verification_status="unverified")
    assert _yes(db, tenant, party, "sms") == 1
    assert directory.agreed_to_marketing(db, tenant, "sms", _NUMBER)
    assert not directory.agreed_to_marketing(db, tenant, "whatsapp", _NUMBER)


def test_a_yes_opens_offers_and_nothing_else(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    _row(db, tenant, party, "phone", verification_status="verified")
    _yes(db, tenant, party, "whatsapp")
    offers = directory.contact_addresses(db, tenant, [party], "whatsapp", offers=True)
    other = directory.contact_addresses(db, tenant, [party], "whatsapp", offers=False)
    assert [address for _, address in offers] == [_NUMBER]
    assert other == []


@pytest.mark.parametrize(
    ("by", "opens"), [("staff", False), ("employer", False), ("customer", True)]
)
def test_a_claimed_number_gets_nothing_until_its_holder_confirms_it(
    db: Session, by: str, opens: bool
) -> None:
    """D-1748."""
    tenant, party = uuid4(), uuid4()
    phone = _row(db, tenant, party, "phone", verification_status=directory.CLAIMED)
    _yes(db, tenant, party, "whatsapp")
    assert not directory.receives_offers(db, tenant, "whatsapp", _NUMBER)
    directory.confirm_contact_value(
        db, scope=TenantScope(tenant), contact_point_id=phone.id, by=by
    )
    assert directory.receives_offers(db, tenant, "whatsapp", _NUMBER) is opens
    assert (
        directory.contact_addresses(db, tenant, [party], "whatsapp", offers=False) == []
    )


def test_a_no_on_the_number_counts_on_every_channel_of_it(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    _row(db, tenant, party, "phone", consent_status="opted_out")
    assert _yes(db, tenant, party, "sms") == 0
    assert directory.refused_marketing(db, tenant, "whatsapp", _NUMBER)


def test_an_address_open_only_for_offers_gets_no_survey(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    db.add(
        PartyContactPoint(
            tenant_id=tenant,
            party_id=party,
            channel_type="email",
            normalized_value="offers@example.test",
            display_value="offers@example.test",
            verification_status=directory.CLAIMED,
            verification_source=directory.BY_OFFERS,
        )
    )
    db.flush()
    assert contact_address(db, tenant, party) is None


def test_who_is_left_out_is_counted_by_why_and_never_named(db: Session) -> None:
    tenant = uuid4()
    reached, phone_only, said_no, no_number = (uuid4() for _ in range(4))
    for party, value, consent in (
        (reached, "+2348000000002", "unknown"),
        (phone_only, "+2348000000003", "opted_in"),
        (said_no, "+2348000000004", "opted_out"),
    ):
        db.add(
            PartyContactPoint(
                tenant_id=tenant,
                party_id=party,
                channel_type="phone",
                normalized_value=value,
                display_value=value,
                consent_status=consent,
            )
        )
    for party, value in ((reached, "a@example.test"), (no_number, "b@example.test")):
        db.add(
            PartyContactPoint(
                tenant_id=tenant,
                party_id=party,
                channel_type="email",
                normalized_value=value,
                display_value=value,
                consent_status="opted_in",
            )
        )
    db.flush()
    counted = directory.left_out_of_offers(db, tenant, "sms", ["+2348000000002"])
    assert counted == directory.LeftOut(no_address=1, stopped=1, no_yes=1)


def test_a_yes_is_words_beside_the_number_and_no_second_number(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    phone = _row(db, tenant, party, "phone", verification_status="unverified")
    _yes(db, tenant, party, "sms")
    _yes(db, tenant, party, "whatsapp")
    listed = db.scalars(
        sa.select(PartyContactPoint.channel_type).where(
            lists._no_row_for_a_yes_only(None)
        )
    ).all()
    assert listed == ["phone"]
    said = lists._offers_by(db, TenantScope(tenant), [phone.id], None)
    assert said == {phone.id: "SMS, WhatsApp"}


def test_a_second_yes_at_a_number_had_before_brings_the_row_back(db: Session) -> None:
    tenant, party = uuid4(), uuid4()
    phone = _row(db, tenant, party, "phone", verification_status="verified")
    ended = _row(
        db,
        tenant,
        party,
        "sms",
        is_active=False,
        verification_status="verified",
    )
    assert _yes(db, tenant, party, "sms") == 1
    rows = db.scalars(
        sa.select(PartyContactPoint).where(PartyContactPoint.channel_type == "sms")
    ).all()
    assert [row.id for row in rows] == [ended.id]
    assert ended.is_active and ended.verification_status == directory.CLAIMED
    assert directory.receives_offers(db, tenant, "sms", phone.normalized_value)
    assert directory.contact_addresses(db, tenant, [party], "sms", offers=False) == []


def test_a_yes_that_is_only_claimed_counts_for_nobody(db: Session) -> None:
    tenant, typed_for, holder = uuid4(), uuid4(), uuid4()
    _row(db, tenant, holder, "phone", verification_status="unverified")
    assert _yes(db, tenant, typed_for, "sms") == 1
    assert not directory.agreed_to_marketing(db, tenant, "sms", _NUMBER)
    # the press on the link sent to the number
    directory.say_yes(
        db,
        scope=TenantScope(tenant),
        party_id=typed_for,
        channel="sms",
        value=_NUMBER,
        source="confirmed-link:test",
        at=_AT,
        shown=True,
    )
    assert directory.agreed_to_marketing(db, tenant, "sms", _NUMBER)
