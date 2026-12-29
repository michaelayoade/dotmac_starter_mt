"""How a supplier payment is paid is said at approval and holds, and a bank's
reference is used once, on a real database. Written, never run.

A bill of 50,000 and 3,750 of VAT; where 5% is withheld, 53,750 paid is 51,250 at
the bank and 2,500 of tax."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking import NotReadyV1, ReadyToPayV1
from dotmac_banking.models import BankFile
from dotmac_kernel.action_preview import asking
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payables import withholding
from dotmac_payables.bank_link import SUPPLIER_PAYMENTS
from dotmac_payables.bank_questions import BY_BANK
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, needs, refused
from tests.database_cases.supplier_money import (
    approved,
    books,
    by_day,
    cancelled,
    kept_on,
    our_bank,
    paid,
    payment_of,
    prepared,
    supplier_account,
    taken_back,
    today,
    told,
    typed_bill,
)
from tests.database_cases.visit_bills import Contractor, _setting, contractor, owed_on
from tests.scenarios.journey import act, carry_out, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    APPROVE_PAYMENT,
    BANK_CONFIRMER,
    BANK_FILE_MAKER,
    PAY_SUPPLIER,
    SETUP,
    TREASURY,
    of,
)
from tests.scenarios.supplying import approve_payment, by_hand

ZERO = Decimal(0)
OFFICER = of(PAY_SUPPLIER, BANK_FILE_MAKER, BANK_CONFIRMER, TREASURY)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payables", "tax", "accounting", "banking", "durable_timers")


def _offered(
    made: Contractor, name: str
) -> tuple[Sequence[UUID], ReadyToPayV1 | NotReadyV1 | None]:
    """What a bank file is offered, and what it reads of the payment ``name``."""
    payment = payment_of(made, name)
    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        return (
            SUPPLIER_PAYMENTS.waiting(ctx.db, ctx.tenant_id),
            SUPPLIER_PAYMENTS.read(ctx.db, ctx.tenant_id, payment),
        )


def _pays(made: Contractor, name: str, key: str, **said: str):  # type: ignore[no-untyped-def]
    def press(ctx) -> None:  # type: ignore[no-untyped-def]
        act(
            ctx,
            made.held,
            f"{made.key}:{key}",
            name,
            "supplier_payment",
            "pay",
            values=by_hand(ctx, made.held, name, **said),
        )

    return press


def _in_a_file(made: Contractor, account: str) -> UUID:
    """One finished bank file of everything ready, paid from ``account``. There is
    no name check provider here, so the company does without the check."""
    made.cast.hired("officer", "head_of_finance")
    with made.cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("banking"),
            "bank_file_needs_name_check",
            "false",
            tenant_id=ctx.tenant_id,
        )
    with made.cast.staff("officer", OFFICER) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "bank_file",
            UUID(made.held.ids[account]),
            key=f"{made.key}:file",
        )
    with made.cast.staff("officer", OFFICER) as ctx:
        file = ctx.db.scalars(
            select(BankFile).where(BankFile.tenant_id == ctx.tenant_id)
        ).one()
        if str(file.status) == "draft":
            carry_out(ctx, BankFile, "finish", file.id, key=f"{made.key}:finish")
        return file.id


def _the_bank_paid(made: Contractor, file: UUID, reference: str) -> None:
    with made.cast.staff("officer", OFFICER) as ctx:
        carry_out(
            ctx,
            BankFile,
            "paid_all",
            file,
            key=f"{made.key}:paid",
            values={"paid_on": today(), "reference": reference},
        )


def _planned(made: Contractor, bill: UUID, name: str, day: date) -> None:
    """The whole bill approved for a bank file from ``one``, planned for ``day``."""
    supplier_account(made)
    ledger = our_bank(made, "one")
    prepared(
        made,
        bill,
        "53750.00",
        name,
        paid_from_account=ledger,
        value_date=day.isoformat(),
    )
    approved(made, name, BY_BANK)


def test_the_bank_paid_before_the_planned_day_and_tax_was_withheld(
    cast: Cast,
) -> None:
    """Before the repair Tax refused the earlier day: the line of the file stayed
    unknown and money that had left was in no books. The planned day keeps
    nothing, so no return gets a minus."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    left = date.fromisoformat(today())
    planned = left + timedelta(days=2)
    _planned(made, bill, "early", planned)
    assert by_day(made, "early") == {planned: (ZERO, ZERO)}

    _the_bank_paid(made, _in_a_file(made, "one"), "FT 1")
    kept = kept_on(made, "early")
    assert (str(kept.status), kept.value_date) == ("RECORDED", left)
    assert (made.stands("owed"), made.stands("ledger:one"), made.stands("wht")) == (
        ZERO,
        Decimal("-51250.00"),
        Decimal("-2500.00"),
    )
    assert owed_on(made, bill) == ZERO
    assert by_day(made, "early") == {
        planned: (ZERO, ZERO),
        left: (Decimal("50000.00"), Decimal("2500.00")),
    }

    taken_back(made, "early", left="yes")
    assert (made.stands("owed"), made.stands("ledger:one"), made.stands("wht")) == (
        Decimal("-53750.00"),
        ZERO,
        ZERO,
    )
    assert by_day(made, "early") == {planned: (ZERO, ZERO), left: (ZERO, ZERO)}


def test_a_file_reads_no_payment_approved_under_another_answer(cast: Cast) -> None:
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    _planned(made, bill, "whole", date.fromisoformat(today()))
    assert isinstance(_offered(made, "whole")[1], ReadyToPayV1)
    _setting(cast, withholding.ANSWER, "no")
    read = _offered(made, "whole")[1]
    assert isinstance(read, NotReadyV1) and "prepare it again" in read.reason


def test_what_the_bank_paid_is_booked_though_the_answer_changed_since(
    cast: Cast,
) -> None:
    """The money left with 2,500 kept back: the books say what happened."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    _planned(made, bill, "whole", date.fromisoformat(today()))
    file = _in_a_file(made, "one")
    _setting(cast, withholding.ANSWER, "no")
    _the_bank_paid(made, file, "FT 1")
    assert (made.stands("owed"), made.stands("ledger:one"), made.stands("wht")) == (
        ZERO,
        Decimal("-51250.00"),
        Decimal("-2500.00"),
    )


def test_by_bank_is_not_paid_by_hand_and_by_hand_not_offered_to_a_file(
    cast: Cast,
) -> None:
    made = contractor(cast)
    supplier_account(made)
    bill = typed_bill(made)

    prepared(made, bill, "30000.00", "banked")
    approved(made, "banked", BY_BANK)
    waiting, read = _offered(made, "banked")
    assert waiting == [payment_of(made, "banked")]
    assert isinstance(read, ReadyToPayV1)
    refused(
        cast,
        "payer",
        of(PAY_SUPPLIER),
        _pays(made, "banked", "by hand"),
        "approved to be paid in a bank file",
    )
    assert books(made) == (Decimal("-53750.00"), ZERO, ZERO)

    cancelled(made, "banked")
    prepared(made, bill, "30000.00", "handed")
    approved(made, "handed")
    waiting, read = _offered(made, "handed")
    assert waiting == []
    assert isinstance(read, NotReadyV1) and "by hand" in read.reason
    paid(made, "handed")
    assert books(made) == (Decimal("-23750.00"), Decimal("-30000.00"), ZERO)
    assert owed_on(made, bill) == Decimal("23750.00")


def test_how_it_is_paid_is_said_and_a_file_needs_the_suppliers_account(
    cast: Cast,
) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    prepared(made, bill, "30000.00", "part")
    person, rights = "payment approver", of(APPROVE_PAYMENT)

    def silent(ctx) -> None:  # type: ignore[no-untyped-def]
        act(ctx, made.held, f"{made.key}:0", "part", "supplier_payment", "approve")

    def banked(ctx) -> None:  # type: ignore[no-untyped-def]
        approve_payment(ctx, made.held, f"{made.key}:1", "part", BY_BANK)

    refused(cast, person, rights, silent, "Say how it is paid")
    refused(cast, person, rights, banked, "the supplier has no bank account")
    supplier_account(made)
    approved(made, "part", BY_BANK)
    assert isinstance(_offered(made, "part")[1], ReadyToPayV1)


def test_paid_from_our_bank_account_and_taken_back(cast: Cast) -> None:
    """Pressed as the page presses it, which asks to be shown first: these two
    are done at once, for what they queue at the bank can't be shown. 30,000
    paid is 28,604.65 at the bank."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    prepared(made, bill, "30000.00", "part", paid_from_account=ledger)
    approved(made, "part")
    for _ in range(2):
        with asking(""):
            paid(made, "part")
    (out,) = told(made, "note_money_out")
    assert Decimal(str(out["amount"])) == Decimal("28604.65")
    assert out["account_id"] == made.held.ids["one"]
    assert made.stands("ledger:one") == Decimal("-28604.65")

    for _ in range(2):
        with asking(""):
            taken_back(made, "part", left="no")
    (back,) = told(made, "note_money_taken_back")
    assert (back["ref"], back["left"]) == (out["ref"], False)
    assert made.stands("ledger:one") == ZERO
    assert owed_on(made, bill) == Decimal("53750.00")


def test_a_reference_is_used_once_for_each_bank_account(cast: Cast) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    one, two = our_bank(made, "one"), our_bank(made, "two")

    def pay(name: str, ledger: str, reference: str) -> None:
        prepared(
            made,
            bill,
            "1000.00",
            name,
            paid_from_account=ledger,
            reference=reference,
        )
        approved(made, name)

    pay("first", one, "FT 0042")
    paid(made, "first")
    # the same number at another bank is another payment
    pay("other bank", two, "FT 0042")
    paid(made, "other bank")
    # capitals and spaces don't make a new one; nor does taking it back
    pay("again", one, "ft0042")
    payer = "payer", of(PAY_SUPPLIER)
    refused(cast, *payer, _pays(made, "again", "a"), "already used for")
    taken_back(made, "first", left="yes")
    refused(cast, *payer, _pays(made, "again", "b"), "already used for")
    # from the till, which is no bank account, nobody knows which one it was
    pay("till", made.account("bank"), "FT 0042")
    refused(cast, *payer, _pays(made, "till", "c"), "already used for")
    assert owed_on(made, bill) == Decimal("52750.00")


def _references(made: Contractor, name: str) -> list[tuple[object, object]]:
    """(before, after) of the payment's reference, from its history."""
    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        rows = ctx.db.scalars(
            select(AuditEvent.details)
            .where(
                AuditEvent.tenant_id == ctx.tenant_id,
                AuditEvent.entity_id == made.held.ids[name],
            )
            .order_by(AuditEvent.created_at)
        ).all()
    changes: list[dict[str, object]] = [
        change
        for details in rows
        for change in details.get("changes") or ()  # type: ignore[attr-defined]
    ]
    return [
        (change["old"], change["new"])
        for change in changes
        if change["field"] == "reference" and "old" in change
    ]


def test_an_approved_payment_with_a_used_reference_is_paid_with_another(
    cast: Cast,
) -> None:
    """The bank's reference is known when it is paid. An approved payment can't be
    changed, so a used one was the end of it: it had to be cancelled."""
    made = contractor(cast)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    for name in ("first", "second"):
        prepared(
            made, bill, "1000.00", name, paid_from_account=ledger, reference="FT 0042"
        )
        approved(made, name)
    paid(made, "first")
    payer = "payer", of(PAY_SUPPLIER)
    with cast.staff(*payer) as ctx:
        assert by_hand(ctx, made.held, "second")["bank_reference"] == "FT 0042"
    refused(cast, *payer, _pays(made, "second", "a"), "already used for")
    paid(made, "second", bank_reference="FT 0043")

    assert kept_on(made, "second").bank_reference == "FT 0043"
    assert _references(made, "first") == []
    assert _references(made, "second") == [("FT 0042", "FT 0043")]
    assert len(told(made, "note_money_out")) == 2
    assert owed_on(made, bill) == Decimal("51750.00")


def test_two_payments_with_one_reference_at_once(cast: Cast) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    for name in ("left", "right"):
        prepared(
            made, bill, "1000.00", name, paid_from_account=ledger, reference="FT 7"
        )
        approved(made, name)
    rights = of(PAY_SUPPLIER)
    first, second, waited = at_once(
        cast,
        Press("payer", rights, _pays(made, "left", "l")),
        Press("other payer", rights, _pays(made, "right", "r")),
    )
    assert waited and first.error is None
    assert "already used for" in str(second.error)
    assert owed_on(made, bill) == Decimal("52750.00")
