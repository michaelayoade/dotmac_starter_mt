"""SU1 and SU2: what a suspended person still reads and is still sent. Not run."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_approvals import reminders
from dotmac_expenses import money
from dotmac_kernel.contributions import ContributionError
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import payslip_mail
from dotmac_people import staff_dates
from dotmac_publishing import waiting
from dotmac_sales import messages as sales_messages
from dotmac_template_studio import mine, notice_service, notices, sending
from dotmac_ticketing.screens import notices as ticket_notices
from dotmac_work_orders import notices as visit_notices


def test_only_the_case_is_marked_and_only_a_message_to_one_may_be() -> None:
    assert [n.code for n in staff_dates.NOTICES if n.way_in] == [
        "people.case_to_answer",
        "people.decision_withdrawn",
    ]
    assert "screen" in staff_dates.CASE_TO_ANSWER.channels
    with pytest.raises(ValueError, match="way_in"):
        NoticeDeclaration("made.up", "Made up", (), ("a", "b"), way_in=True)


@pytest.mark.parametrize(("suspended", "added"), [(False, 0), (True, 2)])
def test_a_suspended_person_reads_only_marked_messages(
    monkeypatch: pytest.MonkeyPatch, suspended: bool, added: int
) -> None:
    monkeypatch.setattr(
        mine, "reads_own_only", stand_in(mine.reads_own_only, lambda *a: suspended)
    )
    monkeypatch.setattr(mine, "installed_notices", lambda: {})
    found = mine._own(None, uuid4(), uuid4(), None)  # type: ignore[arg-type]
    assert len(found) == 4 + added


def test_a_role_a_group_and_an_owner_leave_out_the_suspended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, owner, holder, member, person = (uuid4() for _ in range(5))
    monkeypatch.setattr(
        notice_service.access_holds,
        "suspended",
        stand_in(
            notice_service.access_holds.suspended, lambda *a: {out, owner, member}
        ),
    )
    monkeypatch.setattr(
        notice_service,
        "_contacts",
        stand_in(notice_service._contacts, lambda *a: set()),
    )
    monkeypatch.setattr(notice_service, "_active", lambda db, t, named: set(named))
    monkeypatch.setattr(
        notice_service,
        "_holders",
        stand_in(notice_service._holders, lambda *a: {out, holder}),
    )
    monkeypatch.setattr(
        notice_service,
        "recipient_source",
        lambda kind: SimpleNamespace(members=lambda *a: [member]),
    )
    rule = SimpleNamespace(audiences=("owner", "person"), roles=("r",), groups=())
    found, held_back = notice_service._targets(
        None,  # type: ignore[arg-type]
        uuid4(),
        # "person" is a customer: told what is theirs also while suspended
        SimpleNamespace(
            outside=("person",), way_in=False, privately=False, else_right=None
        ),  # type: ignore[arg-type]
        rule,  # type: ignore[arg-type]
        audiences={"owner": [owner], "person": [person, out]},
        roles=(),
        groups=[("team", uuid4())],
        addresses=(),
        about=None,
    )
    assert {t.party_id for t in found} == {person, out, holder}
    assert held_back == {owner, member}


@pytest.mark.parametrize(
    ("way_in", "else_right", "told"),
    [(False, None, 0), (False, "made.up.give", 1), (True, None, 1)],
)
def test_when_a_suspension_leaves_nobody(
    monkeypatch: pytest.MonkeyPatch, way_in: bool, else_right: str | None, told: int
) -> None:
    out, other = uuid4(), uuid4()
    monkeypatch.setattr(
        notice_service.access_holds,
        "suspended",
        stand_in(notice_service.access_holds.suspended, lambda *a: {out}),
    )
    monkeypatch.setattr(
        notice_service,
        "_contacts",
        stand_in(notice_service._contacts, lambda *a: set()),
    )
    monkeypatch.setattr(notice_service, "_active", lambda db, t, named: set(named))
    monkeypatch.setattr(
        notice_service, "_holders", stand_in(notice_service._holders, lambda *a: set())
    )
    monkeypatch.setattr(
        notice_service, "holders", lambda *a: (SimpleNamespace(id=other),)
    )
    found, held_back = notice_service._targets(
        None,  # type: ignore[arg-type]
        uuid4(),
        SimpleNamespace(
            outside=(), way_in=way_in, privately=False, else_right=else_right
        ),  # type: ignore[arg-type]
        SimpleNamespace(audiences=("handler",), roles=(), groups=()),  # type: ignore[arg-type]
        audiences={"handler": [out]},
        roles=(),
        groups=[],
        addresses=(),
        about=None,
    )
    assert len(found) == told
    assert held_back == (set() if way_in else {out})


def test_a_message_that_says_nobody_about_outsiders_is_refused_at_the_start() -> None:
    declared = NoticeDeclaration("made.up", "Made up", (), ("handler",))
    with pytest.raises(ContributionError, match="outside"):
        notices._messages_are_complete({"template_studio.declared": (declared,)})
    with pytest.raises(ValueError, match="outside"):
        NoticeDeclaration("made.up", "Made up", (), ("a",), outside=("b",))


def test_a_channel_without_a_text_is_refused_at_composition() -> None:
    declared = NoticeDeclaration("made.up", "Made up", (), channels=("email", "screen"))
    entries = {
        "template_studio.declared": (declared,),
        "template_studio.texts": (MessageText("made.up", "s", "b"),),
    }
    with pytest.raises(ContributionError, match="made.up:screen"):
        notices._messages_are_complete(entries)


def test_a_customer_told_does_not_stand_in_for_the_suspended_installer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, customer, other = uuid4(), uuid4(), uuid4()
    monkeypatch.setattr(
        notice_service.access_holds,
        "suspended",
        stand_in(notice_service.access_holds.suspended, lambda *a: {out}),
    )
    monkeypatch.setattr(
        notice_service,
        "_contacts",
        stand_in(notice_service._contacts, lambda *a: set()),
    )
    monkeypatch.setattr(notice_service, "_active", lambda db, t, named: set(named))
    monkeypatch.setattr(
        notice_service,
        "_customers_still",
        stand_in(notice_service._customers_still, lambda *a: set()),
    )
    monkeypatch.setattr(
        notice_service, "_holders", stand_in(notice_service._holders, lambda *a: set())
    )
    monkeypatch.setattr(
        notice_service, "holders", lambda *a: (SimpleNamespace(id=other),)
    )
    found, _ = notice_service._targets(
        None,  # type: ignore[arg-type]
        uuid4(),
        SimpleNamespace(  # type: ignore[arg-type]
            outside=("customer",), way_in=False, privately=False, else_right="a.b"
        ),
        SimpleNamespace(audiences=("customer", "installer"), roles=(), groups=()),  # type: ignore[arg-type]
        audiences={"customer": [customer], "installer": [out]},
        roles=(),
        groups=[],
        addresses=(),
        about=None,
    )
    assert {t.party_id for t in found} == {customer, other}


def test_a_marked_contact_does_not_stand_in_for_the_suspended_installer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out, customer, contact, other = (uuid4() for _ in range(4))
    monkeypatch.setattr(
        notice_service.access_holds,
        "suspended",
        stand_in(notice_service.access_holds.suspended, lambda *a: {out}),
    )
    monkeypatch.setattr(
        notice_service,
        "_contacts",
        stand_in(notice_service._contacts, lambda *a: {contact}),
    )
    monkeypatch.setattr(notice_service, "_active", lambda db, t, named: set(named))
    monkeypatch.setattr(
        notice_service,
        "_customers_still",
        stand_in(notice_service._customers_still, lambda *a: set()),
    )
    monkeypatch.setattr(
        notice_service, "_holders", stand_in(notice_service._holders, lambda *a: set())
    )
    monkeypatch.setattr(
        notice_service, "holders", lambda *a: (SimpleNamespace(id=other),)
    )
    found, _ = notice_service._targets(
        None,  # type: ignore[arg-type]
        uuid4(),
        SimpleNamespace(  # type: ignore[arg-type]
            outside=("customer",), way_in=False, privately=False, else_right="a.b"
        ),
        SimpleNamespace(audiences=("customer", "installer"), roles=(), groups=()),  # type: ignore[arg-type]
        audiences={"customer": [customer], "installer": [out]},
        roles=(),
        groups=[],
        addresses=(),
        about=None,
    )
    assert {t.party_id for t in found} == {customer, contact, other}


@pytest.mark.parametrize(
    ("kind", "for_customer", "customer_too", "held"),
    [
        ({"audiences": ("handler",), "outside": ()}, True, False, True),
        (
            {"audiences": ("handler",), "outside": (), "way_in": True},
            True,
            False,
            False,
        ),
        (
            {"audiences": ("payee",), "outside": (), "privately": True},
            True,
            False,
            False,
        ),
        ({"audiences": ("customer",), "outside": ("customer",)}, True, False, False),
        # a role holder of a customer's message is staff
        ({"audiences": ("customer",), "outside": ("customer",)}, False, False, True),
        (
            {"audiences": ("customer", "installer"), "outside": ("customer",)},
            True,
            False,
            True,
        ),
        (
            {"audiences": ("customer", "installer"), "outside": ("customer",)},
            True,
            True,
            False,
        ),
    ],
)
def test_the_suspension_is_asked_again_when_a_message_leaves(
    monkeypatch: pytest.MonkeyPatch,
    kind: dict[str, object],
    for_customer: bool,
    customer_too: bool,
    held: bool,
) -> None:
    person = uuid4()
    said = SimpleNamespace(**{"way_in": False, "privately": False, **kind})
    monkeypatch.setattr(
        sending.access_holds,
        "suspended",
        stand_in(sending.access_holds.suspended, lambda *a: {person}),
    )
    monkeypatch.setattr(sending, "installed_notices", lambda: {"made.up": said})
    monkeypatch.setattr(
        sending,
        "access_of_party",
        stand_in(sending.access_of_party, lambda *a, **k: customer_too or None),
    )
    row = SimpleNamespace(
        party_id=person, notice_code="made.up", for_customer=for_customer
    )
    assert sending._held_by_suspension(None, uuid4(), row) is held  # type: ignore[arg-type]


def test_a_private_word_carries_the_day_only_and_goes_by_email() -> None:
    assert notices.OWN_MONEY.privately
    assert notices.OWN_MONEY.variables == ("day",)
    with pytest.raises(ContributionError, match="privately"):
        notices.NoticeType(
            code="made.up",
            label="Made up",
            variables=("amount",),
            audiences=("payee",),
            outside=(),
            privately=True,
        )


def test_the_private_word_cannot_be_switched_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not notice_service.default_rule(notices.OWN_MONEY).may_opt_out
    saved = SimpleNamespace(
        enabled=True,
        channels={},
        audiences=(),
        roles=(),
        groups=(),
        quiet_start=None,
        quiet_end=None,
        may_opt_out=True,
        stale_after_hours=None,
    )
    monkeypatch.setattr(
        notice_service,
        "_rule_row",
        stand_in(notice_service._rule_row, lambda *a: saved),
    )
    assert not notice_service.get_rule(None, uuid4(), notices.OWN_MONEY).may_opt_out  # type: ignore[arg-type]


@pytest.mark.parametrize(("own_money", "words"), [(True, 1), (False, 0)])
def test_a_payment_mail_held_back_is_replaced_by_the_private_word(
    monkeypatch: pytest.MonkeyPatch, own_money: bool, words: int
) -> None:
    person = uuid4()
    row = SimpleNamespace(
        status="queued",
        reason=None,
        not_after=None,
        needs_check=False,
        party_id=person,
        notice_code="made.up",
        for_customer=True,
        dedupe_key="paid:1",
    )
    said = SimpleNamespace(
        way_in=False, privately=False, outside=(), own_money=own_money
    )
    made: list[object] = []
    monkeypatch.setattr(
        sending.access_holds,
        "suspended",
        stand_in(sending.access_holds.suspended, lambda *a: {person}),
    )
    monkeypatch.setattr(sending, "installed_notices", lambda: {"made.up": said})
    monkeypatch.setattr(
        sending,
        "_private_word",
        stand_in(sending._private_word, lambda *a: made.append(a[-1])),
    )
    db = SimpleNamespace(scalar=lambda *a: row, flush=lambda: None)
    assert sending.check_notice(db, uuid4(), uuid4()) == sending.SUSPENDED  # type: ignore[arg-type]
    assert (row.status, len(made)) == (sending.SUSPENDED, words)


@pytest.mark.parametrize(("actor_is_claimant", "told"), [(False, 1), (True, 0)])
def test_a_claim_taken_back_is_said_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, actor_is_claimant: bool, told: int
) -> None:
    claimant = uuid4()
    said: list[str] = []
    monkeypatch.setattr(money, "_taken_back_notice", lambda *a: said.append(a[-1]))
    claim = SimpleNamespace(claimant_party_id=claimant)
    actor = claimant if actor_is_claimant else uuid4()
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(actor))
    money._told_taken_back(ctx, claim, "Entered twice")  # type: ignore[arg-type]
    assert said == ["Entered twice"] * told


@pytest.mark.parametrize(("suspended", "made"), [(False, 0), (True, 2)])
def test_who_manages_runs_hears_when_every_approver_is_suspended(
    monkeypatch: pytest.MonkeyPatch, suspended: bool, made: int
) -> None:
    """A reader of the item gets the message; another its number and age."""
    approver, reader, other = uuid4(), uuid4(), uuid4()
    said: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        reminders.access_holds,
        "suspended",
        stand_in(
            reminders.access_holds.suspended,
            lambda *a: {approver} if suspended else set(),
        ),
    )
    monkeypatch.setattr(
        reminders,
        "_numbered",
        stand_in(reminders._numbered, lambda *a: ("CL-1", "claims.read")),
    )
    monkeypatch.setattr(
        reminders,
        "holders",
        lambda db, t, right: [
            SimpleNamespace(id=one)
            for one in ((reader,) if right == "claims.read" else (reader, other))
        ],
    )
    monkeypatch.setattr(reminders, "notice_page", lambda *a: "runs")
    monkeypatch.setattr(
        reminders,
        "raise_notice",
        stand_in(
            reminders.raise_notice,
            lambda db, t, notice, **kw: said.append((notice.code, kw["values"])) or 1,
        ),
    )
    item = SimpleNamespace(
        people=(approver,),
        run=SimpleNamespace(id=uuid4(), subject_id=str(uuid4())),
        step=SimpleNamespace(position=1),
    )
    count = reminders._in_their_place(
        None,  # type: ignore[arg-type]
        uuid4(),
        item,
        None,
        reminders.TO_DECIDE,
        {"title": "Claim of somebody"},
        key="decide:x:1",
        days=3,
    )
    assert count == made
    if suspended:
        assert said == [
            ("approvals.to_decide", {"title": "Claim of somebody"}),
            (
                "approvals.approver_suspended",
                {"number": "CL-1", "days": "3", "link": "runs"},
            ),
        ]


@pytest.mark.parametrize("suspended", [False, True])
def test_a_suspended_person_gets_the_word_and_no_payslip_file(
    monkeypatch: pytest.MonkeyPatch, suspended: bool
) -> None:
    """Not held: as before. Lifted while the run is still looked at, the same
    loop sends the file then."""
    party, slip, actor = uuid4(), uuid4(), uuid4()
    sent: list[object] = []
    words: list[str] = []
    employee = SimpleNamespace(
        person=party, employee_id=uuid4(), address="", over=False
    )
    rows = SimpleNamespace(all=lambda: [(slip, str(party), actor)])
    db = SimpleNamespace(execute=lambda *a: rows, begin_nested=nullcontext)
    for name, answer in {
        "resolve": lambda *a, **k: True,
        "_employee": lambda *a: employee,
        "signs_in": lambda *a: False,
        "_by_hand": lambda *a: "a@work.example",
        "_send": lambda *a: sent.append(a),
        "payslip_address": SimpleNamespace(write=lambda *a, **k: None),
        "raise_notice": lambda db, t, code, **kw: words.append(code) or 1,
    }.items():
        monkeypatch.setattr(payslip_mail, name, answer)
    monkeypatch.setattr(
        payslip_mail.access_holds,
        "suspended",
        stand_in(
            payslip_mail.access_holds.suspended,
            lambda *a: {party} if suspended else set(),
        ),
    )
    payslip_mail.mail_payslips(db, uuid4(), datetime.now(UTC))  # type: ignore[arg-type]
    assert len(sent) == (0 if suspended else 1)
    assert words == (["template_studio.own_money"] if suspended else [])
    if suspended:
        said = payslip_mail._where(db, uuid4(), employee)  # type: ignore[arg-type]
        assert said == "suspended: give it by hand"


def test_each_newer_message_names_who_hears_it_when_nobody_can() -> None:
    """The right that already opens its record (D-1520)."""
    declared = {
        entry.code: entry.else_right
        for module in (ticket_notices, visit_notices, sales_messages, waiting)
        for entry in vars(module).values()
        if isinstance(entry, notices.NoticeType | NoticeDeclaration)
    }
    named = {
        "ticketing.visit_sent_back": "ticketing.work",
        "ticketing.customer_wrote": "ticketing.work",
        "ticketing.outage_over": "ticketing.work",
        "work_orders.visit_sent_back": "work_orders.visit.change",
        "work_orders.visit_waits_for_payment": "work_orders.visit.change",
        "work_orders.visit_disputed": "work_orders.visit.change",
        "sales.line_not_taken": "sales.order.change",
        "sales.choice_to_confirm": "sales.lead.give",
        "publishing.unanswered": "publishing.release.change",
    }
    assert {code: declared[code] for code in named} == named
