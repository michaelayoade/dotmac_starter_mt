"""The list of blocked addresses: what is in it, and what "Write to it again"
lifts and never lifts."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from dotmac_customers import manifest as customers
from dotmac_customers.contracts import AccountStatus
from dotmac_customers.models import CustomerAccount, CustomerContact
from dotmac_kernel import consent, delivery
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.contributions import install_contributions
from dotmac_kernel.list_action import ActionForbidden, ActionNotFound, run_action
from dotmac_kernel.lists import (
    STAFF,
    ActionRefused,
    FieldErrors,
    ListContext,
    RecordChanged,
    counted_seal,
)
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.modules import ModuleRegistry
from dotmac_party import manifest as party
from dotmac_party.models import PartyContactPoint
from dotmac_party.openers import SEE_ALL
from dotmac_template_studio import blocked
from dotmac_template_studio import manifest as template_studio
from sqlalchemy import select
from sqlalchemy.orm import Session

_SPEC = blocked.LIST
_ADDRESS = "jane@example.com"


@pytest.fixture(autouse=True)
def _composed() -> None:
    """Party says whose a blocked address is."""
    registry = ModuleRegistry([party.module, customers.module, template_studio.module])
    install_contributions(registry.contributions, set())


class _Query:
    search = ""
    sort_by = "since"
    sort_dir = "desc"
    offset = 0
    per_page = 25

    def __init__(self, search: str = "", why: str = "") -> None:
        self.search, self._why = search, why

    def filter_value(self, key: str) -> str:
        return self._why if key == "why" else ""


def _ctx(
    db: Session, tenant: Tenant, rights=(blocked.READ, blocked.CHANGE, SEE_ALL)
) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset(rights),
        audience=STAFF,
    )


def _block(db, tenant, address=_ADDRESS, *, reason="bounce", scope="all"):
    return consent.suppress(
        db,
        tenant.id,
        channel="email",
        address=address,
        reason=reason,
        scope=scope,
    )


def _listed(db, tenant, **query) -> set[str]:
    reader, ctx = _SPEC.reader, _ctx(db, tenant)
    return {row["address"] for row in reader.page(ctx, _Query(**query))}


def _press(ctx, record_id, *, reason="the mailbox was repaired", version=None):
    record = _SPEC.reader.records(ctx, [record_id]).get(record_id)
    seal = None
    if record is not None:
        counts = _SPEC.action("write_again").counts(ctx, record)
        seal = counted_seal(ctx, "write_again", record_id, counts)
    return run_action(
        ctx,
        _SPEC,
        "write_again",
        record_id,
        {"reason": reason} if reason else {},
        version or (record or {}).get("version", ""),
        key=uuid.uuid4().hex,
        counted=seal,
    )


def _lines(db) -> list[AuditEvent]:
    return list(
        db.scalars(select(AuditEvent).where(AuditEvent.action == "list.action"))
    )


def test_only_bounces_and_hand_set_blocks_are_listed(db, tenant_row) -> None:
    _block(db, tenant_row, "bounce@example.com")
    _block(db, tenant_row, "hand@example.com", reason="manual")
    _block(db, tenant_row, "complaint@example.com", reason="complaint")
    _block(db, tenant_row, "erased@example.com", reason="erasure")
    _block(db, tenant_row, "stop@example.com", reason="unsubscribe")
    _block(db, tenant_row, "adverts@example.com", reason="manual", scope="marketing")

    both = {"bounce@example.com", "hand@example.com"}
    assert _listed(db, tenant_row) == both
    assert _listed(db, tenant_row, why="manual") == {"hand@example.com"}
    assert _listed(db, tenant_row, search="BOUNCE") == {"bounce@example.com"}
    assert _listed(db, tenant_row, search="%") == set()


@pytest.mark.parametrize("reason", ["bounce", "manual"])
def test_writing_to_it_again_keeps_the_row_and_adverts_blocked(
    db, tenant_row, reason
) -> None:
    row = _block(db, tenant_row, reason=reason)
    ctx = _ctx(db, tenant_row)

    _press(ctx, str(row.id))

    assert (row.scope, row.reason) == ("marketing", reason)
    assert consent.may_send(
        db,
        tenant_row.id,
        channel="email",
        address=_ADDRESS,
        category="password_reset",
    )
    assert _listed(db, tenant_row) == set()
    (line,) = _lines(db)
    assert line.entity_id == str(row.id)
    assert line.details["reason"] == "the mailbox was repaired"


def test_without_a_reason_nothing_is_lifted(db, tenant_row) -> None:
    row = _block(db, tenant_row)

    with pytest.raises(FieldErrors):
        _press(_ctx(db, tenant_row), str(row.id), reason="")

    assert row.scope == "all"
    assert _lines(db) == []


@pytest.mark.parametrize("later", ["complaint", "erasure"])
def test_a_complaint_or_erasure_that_came_since_is_not_opened(
    db, tenant_row, later
) -> None:
    row = _block(db, tenant_row)
    ctx = _ctx(db, tenant_row)
    seen = _SPEC.reader.records(ctx, [str(row.id)])[str(row.id)]["version"]
    _block(db, tenant_row, reason=later)

    with pytest.raises((ActionNotFound, ActionRefused, RecordChanged)):
        _press(ctx, str(row.id), version=seen)

    assert (row.scope, row.reason) == ("all", later)


@pytest.mark.parametrize("reason", ["complaint", "erasure", "unsubscribe"])
def test_the_command_itself_refuses_every_other_reason(db, tenant_row, reason) -> None:
    row = _block(db, tenant_row, reason=reason)

    with pytest.raises(ActionRefused):
        blocked._write_again(_ctx(db, tenant_row), str(row.id), {}, None)

    assert row.scope == "all"


def test_reading_without_the_change_right_lifts_nothing(db, tenant_row) -> None:
    row = _block(db, tenant_row)

    with pytest.raises(ActionForbidden):
        _press(_ctx(db, tenant_row, rights=(blocked.READ, SEE_ALL)), str(row.id))

    assert row.scope == "all"


def test_another_companys_block_is_neither_seen_nor_lifted(db, tenant_row) -> None:
    other = Tenant(slug="other-blocked", name="Other")
    db.add(other)
    db.flush()
    row = _block(db, other, "theirs@example.com")
    ctx = _ctx(db, tenant_row)

    assert _listed(db, tenant_row) == set()
    with pytest.raises(ActionNotFound):
        _press(ctx, str(row.id), version="bounce")
    assert row.scope == "all"


def test_the_preview_counts_the_reports_against_the_address(db, tenant_row) -> None:
    delivery.record_receipt(
        db,
        tenant_row.id,
        channel="email",
        address=_ADDRESS,
        provider="smtp",
        status="bounced",
        provider_message_id="m-blocked",
        response_code="550",
    )
    ctx = _ctx(db, tenant_row)
    (shown,) = _SPEC.reader.page(ctx, _Query())

    assert shown["why"]["label"] == "Bounced"
    assert _SPEC.action("write_again").counts(ctx, shown) == {"reports": 1}


def test_the_list_asks_the_rights_of_a_blocked_address() -> None:
    (action,) = _SPEC.actions
    assert _SPEC.read == "communications.suppression.read"
    assert action.permission == "communications.suppression.change"
    assert _SPEC.export_permission is None


def test_a_block_set_by_hand_says_who_when_and_why(db, tenant_row) -> None:
    person = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Ada Office",
        email="ada@example.com",
    )
    db.add(person)
    db.flush()
    _block(db, tenant_row)
    consent.suppress(
        db,
        tenant_row.id,
        channel="email",
        address=_ADDRESS,
        reason="manual",
        scope="all",
        note="asked at the desk",
        created_by=str(person.id),
    )
    ctx = _ctx(db, tenant_row)
    (shown,) = _SPEC.reader.page(ctx, _Query())

    assert shown["set_by"] == "Ada Office"
    assert shown["details"].startswith("asked at the desk (before: bounce since ")
    said = _SPEC.action("write_again").held(ctx, shown["id"])
    assert [value for _, value in said] == [
        "Ada Office",
        f"{shown['since']:%Y-%m-%d}",
        f"Set by hand - {shown['details']}",
    ]


def test_a_lifted_hand_block_that_bounces_names_nobody_who_did_not_set_it(
    db, tenant_row
) -> None:
    consent.suppress(
        db,
        tenant_row.id,
        channel="email",
        address=_ADDRESS,
        reason="manual",
        scope="all",
        created_by=str(uuid.uuid4()),
    )
    consent.restore_transactional(db, tenant_row.id, channel="email", address=_ADDRESS)
    row = _block(db, tenant_row)

    assert row.scope == "all"
    assert row.reason == "bounce"
    assert row.created_by is None
    assert row.note.startswith("before: manual since ")


def _person(db, tenant, name, email=None) -> Party:
    person = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name=name,
        email=email,
    )
    db.add(person)
    db.flush()
    return person


def _customer(db, tenant, party, *, status=AccountStatus.ACTIVE) -> CustomerAccount:
    account = CustomerAccount(
        tenant_id=tenant.id,
        account_number=uuid.uuid4().hex[:12],
        display_name=party.display_name,
        party_id=party.id,
        status=status,
    )
    db.add(account)
    db.flush()
    return account


def _without_see_all(db, tenant) -> ListContext:
    return _ctx(db, tenant, rights=(blocked.READ, blocked.CHANGE))


def test_without_the_right_on_everybody_only_customers_and_contacts(
    db, tenant_row
) -> None:
    buyer = _person(db, tenant_row, "Buyer", "buyer@example.com")
    account = _customer(db, tenant_row, buyer)
    helper = _person(db, tenant_row, "Helper")
    db.add(
        CustomerContact(
            tenant_id=tenant_row.id,
            account_id=account.id,
            party_id=helper.id,
            active=True,
        )
    )
    db.add(
        PartyContactPoint(
            tenant_id=tenant_row.id,
            party_id=helper.id,
            channel_type="email",
            normalized_value="helper@example.com",
        )
    )
    former = _person(db, tenant_row, "Former", "former@example.com")
    _customer(db, tenant_row, former, status=AccountStatus.CLOSED)
    _person(db, tenant_row, "Colleague", "staff@example.com")
    for name in ("buyer", "helper", "former", "staff", "nobody"):
        _block(db, tenant_row, f"{name}@example.com")
    mine = {"buyer@example.com", "helper@example.com"}

    reader, limited = _SPEC.reader, _without_see_all(db, tenant_row)
    assert {r["address"] for r in reader.page(limited, _Query())} == mine
    # the file, the count and the choice of all rows read the same
    assert {r["address"] for r in reader.rows(limited, _Query(), limit=10)} == mine
    assert reader.count(limited, _Query()) == 2
    assert len(reader.ids(limited, _Query(), limit=10)) == 2
    assert len(_listed(db, tenant_row)) == 5


def test_an_address_not_shown_is_not_lifted_either(db, tenant_row) -> None:
    _person(db, tenant_row, "Colleague", "staff@example.com")
    row = _block(db, tenant_row, "staff@example.com")
    limited = _without_see_all(db, tenant_row)

    with pytest.raises(ActionNotFound):
        _press(limited, str(row.id), version="bounce")
    with pytest.raises(ActionRefused):
        blocked._write_again(limited, str(row.id), {}, None)

    assert row.scope == "all"
