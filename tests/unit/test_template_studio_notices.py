"""Notices: declared types, administrator rules, people's choices, queueing."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_approvals import reminders
from dotmac_approvals.process_contracts import RunState
from dotmac_expenses import paid_notices
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.delivery_dispatch import load_dispatch
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.models import AccessHold, PartyRoleGrant, Role
from dotmac_kernel.modules import (
    ModuleManifest,
    ModuleRegistry,
    ModuleRegistryError,
)
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT, NoticeDeclaration
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payroll_days
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    module,
    notices,
    raise_notice,
    service,
    template_list,
)
from dotmac_template_studio import notice_service as notices_svc
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notices import EMAIL_CHANNEL, OWN_MONEY
from sqlalchemy import select

from tests.unit.test_template_studio_editor import (
    _build_client,
    _login,
    _party,
    allow_all,  # noqa: F401 - fixture
)

NOTICE = NoticeType(
    code="claims.decided",
    label="Claim decided",
    variables=("claim",),
    audiences=("requester",),
    outside=(),
)
CHANNELS = {"email": EMAIL_CHANNEL}
NOON = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


@pytest.fixture
def person(db, tenant_row):
    return _party(db, tenant_row, "person@example.test")


def _publish(db, tenant, slug="claims-decided"):
    notices_svc.register_notice_contexts((NOTICE,))
    template = service.create_template(
        db,
        tenant.id,
        slug=slug,
        channel="email",
        context=NOTICE.code,
        name="Claim decided",
    )
    version = service.create_version(
        db,
        tenant.id,
        template.id,
        body="Claim {claim} decided",
        subject="Claim {claim}",
    )
    service.publish_version(
        db, tenant.id, template.id, version.version, actor_party_id=None
    )


def _raise(db, tenant, person, key="claim:1", **kw):
    kw.setdefault("values", {"claim": "C-1"})
    kw.setdefault("audiences", {"requester": [person.id]})
    return raise_notice(db, tenant.id, NOTICE, key=key, **kw)


def _rows(db):
    return list(db.scalars(select(NoticeMessage)))


def _nobody(db):
    """Reaching nobody is kept for staff; nothing is queued."""
    [row] = _rows(db)
    assert (row.party_id, row.status) == (None, "no_recipient")


def _events(db):
    return db.scalars(
        select(OutboxEvent).where(OutboxEvent.event_type == "delivery.dispatch.v1")
    ).all()


def _rule(**kw):
    base = {
        "enabled": True,
        "channels": {"email": "claims-decided"},
        "audiences": ("requester",),
        "roles": (),
    }
    base.update(kw)
    return notices_svc.Rule(**base)


def _save(db, tenant, rule, **kw):
    notices_svc.save_rule(
        db, tenant.id, NOTICE, rule, channels=CHANNELS, actor_party_id=None, **kw
    )


def test_a_raised_notice_becomes_one_kernel_dispatch(db, tenant_row, person):
    _publish(db, tenant_row)
    file = AttachmentRef("document", "doc-1", "claim.pdf", "application/pdf")
    assert _raise(db, tenant_row, person, attachments=(file,)) == 1
    [row] = _rows(db)
    message = load_dispatch(db, tenant_row.id, row.dispatch_id).message
    assert message.address == "person@example.test"
    assert message.subject == "Claim C-1" and message.text == "Claim C-1 decided"
    assert [a.ref for a in message.attachments] == ["doc-1"]
    assert len(_events(db)) == 1


def test_the_same_occurrence_twice_sends_once(db, tenant_row, person):
    _publish(db, tenant_row)
    assert _raise(db, tenant_row, person) == 1
    assert _raise(db, tenant_row, person) == 0
    assert len(_rows(db)) == 1 and len(_events(db)) == 1
    assert _raise(db, tenant_row, person, key="claim:2") == 1


def test_a_missing_template_is_recorded_and_raises_nothing(db, tenant_row, person):
    assert _raise(db, tenant_row, person) == 0
    [row] = _rows(db)
    assert (row.status, row.reason) == ("failed", "NotFoundError")
    assert row.dispatch_id is None


def test_a_wrong_value_is_recorded(db, tenant_row, person):
    _publish(db, tenant_row)
    assert _raise(db, tenant_row, person, values={}) == 0
    assert _rows(db)[0].status == "failed" and not _events(db)


def test_a_person_without_an_address_is_recorded(db, tenant_row, person):
    _publish(db, tenant_row)
    person.email = None
    db.flush()
    assert _raise(db, tenant_row, person) == 0
    assert _rows(db)[0].status == "no_address"


def test_an_inactive_person_gets_nothing(db, tenant_row, person):
    _publish(db, tenant_row)
    person.is_active = False
    db.flush()
    assert _raise(db, tenant_row, person) == 0
    _nobody(db)


def test_a_disabled_rule_sends_nothing(db, tenant_row, person):
    _publish(db, tenant_row)
    _save(db, tenant_row, _rule(enabled=False))
    assert _raise(db, tenant_row, person) == 0 and not _rows(db)


def test_an_audience_the_administrator_left_out_gets_nothing(db, tenant_row, person):
    _publish(db, tenant_row)
    _save(db, tenant_row, _rule(audiences=()))
    assert _raise(db, tenant_row, person) == 0
    _nobody(db)


def test_role_holders_are_added_by_the_rule(db, tenant_row, person):
    _publish(db, tenant_row)
    holder = _party(db, tenant_row, "finance@example.test")
    role = Role(tenant_id=tenant_row.id, slug="finance", name="Finance")
    db.add(role)
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant_row.id, party_id=holder.id, role_id=role.id))
    db.flush()
    _save(db, tenant_row, _rule(audiences=(), roles=("finance",)))
    assert _raise(db, tenant_row, person, audiences={}) == 1
    assert _rows(db)[0].party_id == holder.id


def test_an_opt_out_is_honoured_unless_the_rule_forbids_it(db, tenant_row, person):
    _publish(db, tenant_row)
    pair = (NOTICE.code, "email")
    notices_svc.set_preferences(db, tenant_row.id, person.id, offered=[pair], wanted=[])
    assert _raise(db, tenant_row, person) == 0
    assert _rows(db)[0].status == "opted_out"
    _save(db, tenant_row, _rule(may_opt_out=False))
    assert _raise(db, tenant_row, person, key="claim:2") == 1
    notices_svc.set_preferences(
        db, tenant_row.id, person.id, offered=[pair], wanted=[pair]
    )
    assert not notices_svc.opted_out(db, tenant_row.id, person.id)


def test_quiet_hours_delay_the_send(db, tenant_row, person):
    _publish(db, tenant_row)
    _save(db, tenant_row, _rule(quiet_start="11:00", quiet_end="14:00"))
    assert _raise(db, tenant_row, person, now=NOON) == 1
    available = _events(db)[0].available_at.replace(tzinfo=UTC)
    assert available == datetime(2026, 12, 22, 14, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("start", "end", "hour", "until"),
    [
        ("22:00", "07:00", 23, datetime(2026, 12, 23, 7, 0, tzinfo=UTC)),
        ("22:00", "07:00", 3, datetime(2026, 12, 22, 7, 0, tzinfo=UTC)),
        ("22:00", "07:00", 12, None),
        ("11:00", "12:00", 12, None),
        (None, None, 12, None),
    ],
)
def test_quiet_until(start, end, hour, until):
    now = datetime(2026, 12, 22, hour, 0, tzinfo=UTC)
    assert notices_svc.quiet_until(now, start, end, "UTC") == until


@pytest.mark.parametrize(
    "rule",
    [
        _rule(channels={"sms": "claims-decided"}),
        _rule(channels={"email": "nothing-here"}),
        _rule(audiences=("everyone",)),
        _rule(roles=("nobody",)),
        _rule(quiet_start="22:00"),
        _rule(quiet_start="25:00", quiet_end="07:00"),
    ],
)
def test_a_bad_rule_is_refused(db, tenant_row, rule):
    with pytest.raises(BadRequestError):
        _save(db, tenant_row, rule)


def test_an_undeclared_audience_from_the_raiser_is_refused(db, tenant_row, person):
    with pytest.raises(ValueError, match="no audience"):
        _raise(db, tenant_row, person, audiences={"approvers": [person.id]})


def _raiser(**kw):
    kw.setdefault("dependencies", ("template_studio",))
    return ModuleManifest(
        code="claims",
        version="1",
        contributions=(
            Contribution(NOTICE_POINT, NOTICE),
            Contribution(
                MESSAGE_TEXTS_POINT, MessageText(NOTICE.code, "Claim", "{claim}")
            ),
        ),
        **kw,
    )


def test_a_module_must_depend_on_template_studio_to_declare():
    with pytest.raises(ModuleRegistryError):
        ModuleRegistry([module, _raiser(dependencies=())])
    registry = ModuleRegistry([module, _raiser()])
    assert registry.contributions.entries(NOTICE_POINT) == (NOTICE,)


def test_screens_save_the_rule_and_the_choices(
    db,
    tenant_row,
    allow_all,  # noqa: F811
):
    me = _party(db, tenant_row, "admin@example.test")
    client = _build_client(db, tenant_row)
    client.app.state.module_registry = ModuleRegistry([module, _raiser()])
    client.app.state.module_inventory = ()
    cookies = _login(db, tenant_row, me)
    page = client.get("/admin/notices", cookies=cookies)
    assert page.status_code == 200 and "Claim decided" in page.text
    saved = client.post(
        "/admin/notices/claims.decided",
        cookies=cookies,
        data={
            "enabled": "true",
            "channel__email": "true",
            "template__email": "claims-decided",
            "audience__requester": "true",
            "may_opt_out": "true",
            "quiet_start": "22:00",
            "quiet_end": "07:00",
        },
    )
    assert saved.status_code == 200 and "Saved" in saved.text
    assert notices_svc.get_rule(db, tenant_row.id, NOTICE).quiet_start == "22:00"
    off = client.post("/admin/notices/preferences", cookies=cookies, data={})
    assert off.status_code == 200
    assert notices_svc.opted_out(db, tenant_row.id, me.id) == {
        ("claims.decided", "email")
    }
    offered = [value for value, _ in template_list._contexts(None)]
    assert "claims.decided" in offered


def test_a_declared_notice_keeps_that_its_recipient_is_hidden(monkeypatch) -> None:
    declared = NoticeDeclaration(
        code="claims.asked",
        label="Asked",
        variables=(),
        hides_recipient=True,
    )
    monkeypatch.setattr(
        notices,
        "_installed",
        lambda point: (declared,) if point == NOTICE_DECLARATIONS_POINT else (),
    )
    assert notices.installed_notices()["claims.asked"].hides_recipient


def test_who_a_suspension_holds_back_is_sent_the_private_word_instead(
    db, tenant_row, person, monkeypatch
):
    """The message itself is not made for them, and nothing says it reached
    nobody: the word in its place has its own row."""
    private = NoticeType(
        code="claims.own_money",
        label="Own money",
        variables=("day",),
        audiences=("payee",),
        outside=(),
        privately=True,
    )
    monkeypatch.setattr(
        notices_svc.access_holds,
        "suspended",
        stand_in(notices_svc.access_holds.suspended, lambda *a: {person.id}),
    )
    _raise(db, tenant_row, person, instead=private)

    rows = _rows(db)
    assert [r.notice_code for r in rows] == [private.code]
    # nothing confirmed, no company domain said: no private address, never the
    # one they sign in with
    assert rows[0].status == notices_svc.NO_ADDRESS
    assert rows[0].reason == notices_svc.NO_PRIVATE


_HOLDS = {
    "ordinary": None,
    "suspended": {"read_only": True, "own_only": True},
    "held completely": {"read_only": False, "own_only": False},
}


def _held_as(db, tenant, person, how):
    if _HOLDS[how] is None:
        return
    db.add(
        AccessHold(
            tenant_id=tenant.id,
            party_id=person.id,
            reason="made up",
            starts_at=datetime(2026, 1, 1, tzinfo=UTC),
            **_HOLDS[how],
        )
    )
    db.flush()


@pytest.mark.parametrize("how", list(_HOLDS))
@pytest.mark.parametrize(
    ("kind", "values"),
    [
        (paid_notices.PAID, {"what": "Your claim", "number": "CL-1"}),
        (reminders.DECIDED, {"title": "CL-1", "outcome": "refused", "link": "/"}),
        (reminders.LOWERED, {"title": "CL-1", "amounts": "less", "link": "/"}),
    ],
)
def test_a_claims_news_reaches_an_ordinary_and_a_held_person(
    db, tenant_row, person, how, kind, values
):
    _held_as(db, tenant_row, person, how)
    raise_notice(
        db,
        tenant_row.id,
        kind,
        key="claim:1",
        values=values,
        audiences={kind.audiences[0]: [person.id]},
        instead=OWN_MONEY,
    )
    said = {row.notice_code for row in _rows(db)}
    assert said == {kind.code if how == "ordinary" else OWN_MONEY.code}


@pytest.mark.parametrize("how", list(_HOLDS))
@pytest.mark.parametrize(
    ("kind", "values"),
    [
        (paid_notices.EXPIRED, {"number": "CL-1", "days": "30"}),
        (
            notices._from_declaration(payroll_days.DIFFERENCE_NEXT),
            {"month": "November 2026"},
        ),
        (
            notices._from_declaration(payroll_days.DIFFERENCE_LOOKED_AT),
            {"month": "November 2026"},
        ),
    ],
)
def test_news_of_own_money_needs_no_word_named(
    db, tenant_row, person, how, kind, values
):
    _held_as(db, tenant_row, person, how)
    raise_notice(
        db,
        tenant_row.id,
        kind,
        key="claim:1",
        values=values,
        audiences={kind.audiences[0]: [person.id]},
    )
    said = {row.notice_code for row in _rows(db)}
    assert said == {kind.code if how == "ordinary" else OWN_MONEY.code}


def test_a_message_held_back_at_its_sending_is_said_to_be(db, tenant_row, person):
    _raise(db, tenant_row, person)
    row = _rows(db)[0]
    asked = (db, tenant_row.id, row.notice_code, row.dedupe_key)
    assert not notices_svc.message_held_back(*asked)
    for each in _rows(db):
        each.status = notices_svc.SUSPENDED
    db.flush()
    assert notices_svc.message_held_back(*asked)
    # another channel without an address does not undo it
    other = NoticeMessage(
        tenant_id=tenant_row.id,
        notice_code=row.notice_code,
        dedupe_key=row.dedupe_key,
        party_id=row.party_id,
        for_customer=row.for_customer,
        channel="sms",
        status=notices_svc.NO_ADDRESS,
        needs_check=False,
        sent_again=0,
    )
    db.add(other)
    db.flush()
    assert notices_svc.message_held_back(*asked)
    other.status = notices_svc.QUEUED
    db.flush()
    assert not notices_svc.message_held_back(*asked)


def test_a_refused_claim_of_a_held_person_does_not_stop_the_run(
    db, tenant_row, person, monkeypatch
):
    """Two finished runs, the first a held person's refused claim: both are
    told."""
    other = _party(db, tenant_row, "other@example.test")
    _held_as(db, tenant_row, person, "held completely")
    runs = [
        SimpleNamespace(
            id=uuid4(),
            process_code="made.up",
            state=RunState.REJECTED,
            title="CL-1",
            subject_id=str(uuid4()),
            submitted_by=who.id,
        )
        for who in (person, other)
    ]
    declaration = SimpleNamespace(
        code="made.up", title="Claim", kind="", link="", record="", own_money=True
    )
    monkeypatch.setattr(
        reminders.registry,
        "registered_processes",
        lambda: {"made.up": SimpleNamespace(declaration=declaration)},
    )
    monkeypatch.setattr(
        reminders, "waited_steps", stand_in(reminders.waited_steps, lambda *a, **k: ())
    )
    monkeypatch.setattr(
        reminders, "_tell_nobody", stand_in(reminders._tell_nobody, lambda *a: 0)
    )
    monkeypatch.setattr(reminders, "resolve", lambda *a, **k: 30)

    class _Runs:
        def scalars(self, statement, *a, **k):
            if "process_runs" in str(statement):
                return SimpleNamespace(all=lambda: runs)
            return db.scalars(statement, *a, **k)

        def __getattr__(self, name):
            return getattr(db, name)

    reminders.tell(_Runs(), tenant_row.id, NOON)

    told = {(row.party_id, row.notice_code) for row in _rows(db)}
    assert told == {
        (person.id, OWN_MONEY.code),
        (other.id, reminders.DECIDED.code),
    }
