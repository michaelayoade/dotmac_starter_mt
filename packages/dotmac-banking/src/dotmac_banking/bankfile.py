"""The one bank file for every payment, and each payment taken once.

A module that owes money hands over a `PaymentSource` (`dotmac_banking.paying`).
A file takes what is ready: the account number is sealed into the line, its name
check is read from the integrator, and the payment is claimed, so that no second
file and no payment by hand takes it until the bank is said not to have paid it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

from dotmac_kernel.app_keys import LastRestore, outside_paused, restores
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import record_type, signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Call,
    Command,
    Effect,
    Key,
    Locked,
    Move,
    lock_together,
    run_command,
    run_together,
)
from dotmac_kernel.contributions import active_contributions, held_by
from dotmac_kernel.dataset_query import record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.record_actions import actions_of, carried_by, gives_file
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select, text
from sqlalchemy.orm import Session, object_session

from dotmac_banking import commands as _commands  # noqa: F401 - declares first
from dotmac_banking import confirmations, names, outside, paid_out
from dotmac_banking.filelines import BANK_FILE_LINES, TAKING
from dotmac_banking.manifest import module
from dotmac_banking.models import (
    AccountConfirmation,
    BankAccount,
    BankFile,
    BankFileLine,
    BankFileTake,
    BankStatement,
    BankStatementLine,
    LineDirection,
    PaymentClaim,
)
from dotmac_banking.paying import (
    PAYMENT_SOURCES,
    Paid,
    PaidByBankV1,
    PaymentSource,
    ReadyToPayV1,
)
from dotmac_banking.private_lines import PRIVATE_READ
from dotmac_banking.takes import take_file

NAME_CHECK = "bank.account.check.v1"
#: The integrator's words for what a name check answered.
_FITS, _DIFFERS, _NOT_FOUND = "fits", "differs", "not_found"

NEEDS_NAME_CHECK: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("banking"),
    key="bank_file_needs_name_check",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Check the account name before a payment goes into a bank file",
    description=(
        "A name that differs or an account that is not found is always refused."
    ),
)
BANK_FILE_DAYS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("banking"),
    key="bank_file_days",
    value_type=SettingValueType("integer"),
    default=5,
    min_value=3,
    max_value=31,
    label="Days in which the bank may still carry out a file",
    description=(
        "After a restore, statements must show this many days past the pause "
        "before a bank file is made from an account again."
    ),
)
register_specs([NEEDS_NAME_CHECK, BANK_FILE_DAYS])


def _sources() -> dict[str, PaymentSource]:
    """What may be paid. A switched-off module's kind is still asked for what to
    hide (`private_lines`), never paid."""
    return {
        item.source_kind: item  # type: ignore[attr-defined]
        for item in active_contributions(PAYMENT_SOURCES)
        if not held_by(PAYMENT_SOURCES, item)
    }  # type: ignore[misc]


def _note_paid_lines(
    ctx: ListContext, lines: Iterable[Any], account: Any, day: date
) -> None:
    """Each line's money left the account: noted, so a bank line can be matched."""
    for line in lines:
        private = bool(_source(line.source_kind).private_lines)
        paid_out.note_line(ctx, line, account, day, private)


def _source(kind: str) -> PaymentSource:
    found = _sources().get(kind)
    if found is None:
        raise BadRequestError("No such kind of payment.")
    return found


def _may(ctx: ListContext, right: str) -> bool:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person: Any = signed_in_person(ctx.db)
    return (
        tenant is not None
        and person is not None
        and str(person.id) == ctx.actor_id
        and authorize_party(ctx.db, tenant=tenant, party=person, code=right)
    )


def _holds(ctx: ListContext, source: PaymentSource) -> bool:
    """The source's right, and for private lines the right that sees them."""
    return _may(ctx, source.right) and (
        not source.private_lines or _may(ctx, source.private_lines)
    )


def _ask_right(ctx: ListContext, source: PaymentSource) -> None:
    if not _holds(ctx, source):
        raise ForbiddenError("You do not have the right to pay these.")


# ── Paid once ────────────────────────────────────────────────────────────────


def _one_at_a_time(db: Session, tenant_id: UUID, kind: str, source_id: UUID) -> None:
    """Held until the save ends: whoever asks where a payment stands, and whoever
    takes it, go one after the other, so a void and a file can't both succeed."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"banking.paid_once:{tenant_id}:{kind}:{source_id}"},
        )


def _claim(db: Session, tenant_id: UUID, kind: str, source_id: UUID) -> Any:
    return db.scalar(
        select(PaymentClaim).where(
            PaymentClaim.tenant_id == tenant_id,
            PaymentClaim.source_kind == kind,
            PaymentClaim.source_id == source_id,
            PaymentClaim.released_at.is_(None),
        )
    )


def payment_standing(
    db: Session, tenant_id: UUID, source_kind: str, source_id: UUID
) -> str | None:
    """None, "in a file", "paid by hand" or "paid". While it is not None the
    source refuses void, reject and a change of amount or account."""
    _one_at_a_time(db, tenant_id, source_kind, source_id)
    claim = _claim(db, tenant_id, source_kind, source_id)
    if claim is None:
        return None
    if claim.way == "hand":
        return "paid by hand"
    line = db.get(BankFileLine, claim.file_line_id)
    return "paid" if line is not None and line.status == "paid" else "in a file"


def claim_by_hand(
    ctx: ListContext, source_kind: str, source_id: UUID, reference: str
) -> None:
    """A source records a payment by hand: call in the same save. Refused while
    the payment is in a file or paid. The source has checked its own right."""
    if standing := payment_standing(ctx.db, ctx.tenant_id, source_kind, source_id):
        raise ConflictError(f"This payment is already {standing}.", code="blocked")
    ctx.db.add(
        PaymentClaim(
            tenant_id=ctx.tenant_id,
            source_kind=source_kind,
            source_id=source_id,
            way="hand",
            reference=reference.strip()[:200],
            claimed_by_id=UUID(ctx.actor_id),
            claimed_at=ctx.now,
        )
    )
    ctx.db.flush()


def release_by_hand(
    ctx: ListContext,
    source_kind: str,
    source_id: UUID,
    reason: str,
    *,
    day: date | None = None,
    left: bool | None = None,
) -> None:
    """The source reversed a payment: made by hand, or a file line that the bank
    paid and sent back. A line still waiting is refused: say it on the file.

    ``left``: whether the money left the bank, as the person says; ``None``
    where nobody was asked (`told.note_money_taken_back` then decides). "No" is
    refused where banking holds the note: a match, an approved reconciliation."""
    if not reason.strip():
        raise BadRequestError("Say why.")
    _one_at_a_time(ctx.db, ctx.tenant_id, source_kind, source_id)
    claim = _claim(ctx.db, ctx.tenant_id, source_kind, source_id)
    if claim is None:
        return
    if claim.way == "file":
        line = ctx.db.get(BankFileLine, claim.file_line_id)
        if line is None or line.status != "paid":
            raise ConflictError(
                "It is in a bank file. Say there that the bank did not pay it.",
                code="blocked",
            )
    if left is False and claim.note_ref:
        if held := paid_out.note_held(ctx.db, ctx.tenant_id, claim.note_ref):
            raise ConflictError(held, code="blocked")
    claim.released_at = ctx.now
    claim.released_by_id = UUID(ctx.actor_id)
    claim.release_reason = reason.strip()[:500]
    ctx.db.flush()
    paid_out.settle_note(ctx, claim, day, reason.strip(), left)


# ── Names ────────────────────────────────────────────────────────────────────


def _number_of(ready: ReadyToPayV1) -> str:
    number = open_secret_of(ready.account_row, ready.account_column)
    if not number:
        raise ConflictError(f"{ready.payee_name}: no account number.", code="blocked")
    return number


def name_refusal(
    check: Any, *, needed: bool, connected: bool = True, confirmed: bool = False
) -> str:
    """Why a payment with this name check may not go into a file; "" when it may.
    ``check`` is the integrator's last answer about the number now, or None."""
    status = None if check is None else check.status
    if status == _NOT_FOUND:
        return "the bank does not know this account"
    if status == _DIFFERS and check.confirmed_at is None:
        return "the account is in another name; confirm it or correct it"
    if status in (_FITS, _DIFFERS) or not needed:
        return ""
    if not connected:
        # a person's word stands in only where nobody else can be asked
        if confirmed and status is None:
            return ""
        return (
            "no name check is connected: connect one, confirm the account by "
            "hand, or an administrator may switch the requirement off"
        )
    return "the account name is not checked yet"


def _no_longer_stands(db: Session, tenant_id: UUID, line: Any) -> str | None:
    """Why a line of a file is not what its source would pay now, or None. The
    source is asked again: much can happen after a file is made."""
    ready = _source(line.source_kind).read(db, tenant_id, line.source_id)
    if ready is None:
        return "there is no such payment any more"
    if not isinstance(ready, ReadyToPayV1):
        return ready.reason
    if (
        ready.amount.amount != line.amount
        or ready.amount.currency.code != line.currency_code
    ):
        return "the amount changed after the file was made"
    # the number too: it can change at the same bank
    if ready.bank_code != line.bank_code or _number_of(ready) != open_secret_of(
        line, "account_secret_sealed"
    ):
        return "the account changed after the file was made"
    return None


def _name_no_longer_stands(db: Session, tenant_id: UUID, line: Any) -> str:
    """Why a line that has not left yet may not be sent for its name: asked after
    `_no_longer_stands` passed. Not the whole question of `_make`: an account in a
    file is not asked about again, so only a no stops it."""
    if line.confirmation_id is not None and confirmations.withdrawn(
        db, tenant_id, line.confirmation_id
    ):
        return "the confirmation of the account was withdrawn"
    ready = _source(line.source_kind).read(db, tenant_id, line.source_id)
    assert isinstance(ready, ReadyToPayV1)
    check = outside.check_of(
        db,
        tenant_id=tenant_id,
        subject=ready.check_subject,
        number=_number_of(ready),
        bank_code=ready.bank_code,
    )
    return name_refusal(check, needed=False)


def _all_stand(db: Session, tenant_id: UUID, lines: Sequence[Any], way: str) -> None:
    """Nothing that no longer stands is sent: each is named with its reason."""
    gone = [
        f"{line.line_number} {line.payee_name}: {why}"
        for line in sorted(lines, key=lambda x: x.line_number)
        if (
            why := _no_longer_stands(db, tenant_id, line)
            or _name_no_longer_stands(db, tenant_id, line)
        )
    ]
    if gone:
        raise ConflictError(f"{way}: {'; '.join(gone)}."[:500], code="blocked")


def check_names(ctx: ListContext, items: Sequence[tuple[str, UUID]]) -> int:
    """Ask the integrator for each account not yet asked about; how many."""
    asked = 0
    for kind, source_id in items:
        source = _source(kind)
        _ask_right(ctx, source)
        ready = source.read(ctx.db, ctx.tenant_id, source_id)
        if not isinstance(ready, ReadyToPayV1):
            continue
        number = _number_of(ready)
        subject = ready.check_subject
        if outside.check_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            subject=subject,
            number=number,
            bank_code=ready.bank_code,
        ):
            continue
        outside.ask(
            ctx.db,
            tenant_id=ctx.tenant_id,
            subject=subject,
            number=number,
            bank_code=ready.bank_code,
            expected_name=ready.payee_name,
            asked_by=UUID(ctx.actor_id),
        )
        asked += 1
    return asked


def waiting_to_pay(ctx: ListContext) -> list[tuple[str, UUID]]:
    """What is approved, unpaid, not yet taken, and the person may pay."""
    found: list[tuple[str, UUID]] = []
    for kind, source in sorted(_sources().items()):
        if not _holds(ctx, source):
            continue
        for source_id in source.waiting(ctx.db, ctx.tenant_id):
            if _claim(ctx.db, ctx.tenant_id, kind, source_id) is None:
                found.append((kind, source_id))
    return found


def _not_while_paused(db: Session) -> None:
    """A file for the bank is money going out. On a restored database the files
    taken since the backup are not known, so nothing is made, finished or taken
    until it is confirmed (D-1628)."""
    if outside_paused(db):
        raise ConflictError(
            "Work outside is paused until this database is confirmed on the server.",
            code="blocked",
        )


# ── After a restore ──────────────────────────────────────────────────────────

_A_DAY = timedelta(days=1)


def _shown_by_statements(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    restore: LastRestore,
    until: date,
) -> bool:
    """The account's statements show the lost days and the days past them in
    which the bank may still carry out a file, and no money left in them that
    nothing here accounts for.

    Only a statement with both balances counts (the import has then checked
    that its lines add up; a feed gives neither), and it shows a day only if it
    was imported after that day had ended. Where the backup's time is unknown
    no statement can show the lost days: a person compares."""
    if restore.restored_from is None:
        return False
    first = company_day(db, tenant_id, restore.restored_from)
    periods = db.execute(
        select(
            BankStatement.period_start,
            BankStatement.period_end,
            BankStatement.opening_balance,
            BankStatement.closing_balance,
            BankStatement.imported_at,
        )
        .where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatement.period_end >= first,
        )
        .order_by(BankStatement.period_start)
    )
    reached = first - _A_DAY
    for start, end, opening, closing, imported_at in periods:
        if opening is None or closing is None:
            continue
        # a day in no statement may hide a payment
        if start > reached + _A_DAY:
            break
        ended = company_day(db, tenant_id, imported_at) - _A_DAY
        reached = max(reached, min(end, ended))
    last = until + _bank_days(db, tenant_id)
    if reached < last:
        return False
    unaccounted = (
        select(BankStatementLine.id)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatementLine.direction == LineDirection.DEBIT,
            BankStatementLine.is_matched.is_(False),
            BankStatementLine.check_state != "double",
            BankStatementLine.transaction_date <= last,
            BankStatementLine.transaction_date >= first,
        )
        .limit(1)
    )
    return db.scalar(unaccounted) is None


def _bank_days(db: Session, tenant_id: UUID) -> timedelta:
    return timedelta(days=resolve(db, BANK_FILE_DAYS, tenant_id=tenant_id))


def _not_before_compared(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """After a restore the files taken since the backup are not known here, so
    each company account stays shut until it is compared with the bank: by its
    statements, or by a person who says so (D-1795). Every restore is asked
    about, not only the last."""
    found = restores(db)
    if not found:
        return
    account = db.get(BankAccount, account_id)
    compared = None if account is None else account.compared_until
    for restore in found:
        until = company_day(db, tenant_id, restore.restored_until)
        said_at = None if account is None else account.compared_at
        if (
            compared is not None
            and compared >= until
            and said_at is not None
            # said before the pause: it lies in the backup, and nobody has
            # looked since the restore
            and said_at > restore.restored_until
        ):
            continue
        if not _shown_by_statements(db, tenant_id, account_id, restore, until):
            road = "compare it with the bank and say so on the account."
            if restore.restored_from is None:
                road = f"The backup's time isn't known: {road}"
            else:
                last = until + _bank_days(db, tenant_id)
                road = (
                    f"Import its statements up to {last:%d %B %Y} and match what "
                    f"went out, or {road}"
                )
            raise ConflictError(
                f"A restore lost payments made from this account. {road}",
                code="blocked",
            )


# ── Making a file ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MakeFile:
    #: The company account to pay from, chosen by whoever makes the file.
    account_id: UUID
    #: "kind:source id", sorted.
    items: tuple[str, ...]
    request_ref: str
    #: The setting as it stood when asked.
    needs_name_check: bool


def _items(value: MakeFile) -> list[tuple[str, UUID]]:
    return [
        (kind, UUID(source_id))
        for kind, _, source_id in (item.rpartition(":") for item in value.items)
    ]


def _digest(value: MakeFile) -> str:
    return hashlib.sha256("\n".join(value.items).encode()).hexdigest()


def _find_make(
    db: Session, tenant_id: UUID, value: MakeFile
) -> Mapping[type, Iterable[UUID]]:
    for kind, source_id in _items(value):
        _one_at_a_time(db, tenant_id, kind, source_id)
    return {BankAccount: [value.account_id]}


def _make(locked: Locked, value: MakeFile, now: datetime) -> Sequence[Any]:
    account = next(iter(locked.all(BankAccount)), None)
    if account is None or account.status != "active":
        raise ConflictError("Choose an active bank account.", code="blocked")
    if account.holds != "our_money":
        raise ConflictError("Nothing is paid from a card account.", code="blocked")
    db = object_session(account)
    assert db is not None
    # What the sources say is read again, now that the locks are held.
    db.expire_all()
    person = UUID(locked.actor_id)
    file = BankFile(
        id=uuid4(),
        tenant_id=locked.tenant_id,
        account_id=account.id,
        currency_code=account.currency_code,
        status="draft",
        request_ref=value.request_ref,
        items_digest=_digest(value),
        line_count=len(value.items),
        total=Decimal(0),
        made_by_id=person,
        made_at=now,
    )
    lines: list[Any] = []
    claims: list[Any] = []
    for number, (kind, source_id) in enumerate(_items(value), start=1):
        ready = _source(kind).read(db, locked.tenant_id, source_id)
        if not isinstance(ready, ReadyToPayV1):
            why = "no such payment" if ready is None else ready.reason
            raise ConflictError(f"A payment is not ready: {why}.", code="blocked")
        if _claim(db, locked.tenant_id, kind, source_id) is not None:
            raise ConflictError(
                f"{ready.payee_name}: already in a file or paid.", code="blocked"
            )
        amount = ready.amount.amount
        if ready.amount.currency.code != account.currency_code or amount <= 0:
            raise ConflictError(
                f"{ready.payee_name}: not an amount in the account's currency.",
                code="blocked",
            )
        account_number = _number_of(ready)
        check = outside.check_of(
            db,
            tenant_id=locked.tenant_id,
            subject=ready.check_subject,
            number=account_number,
            bank_code=ready.bank_code,
        )
        word = None  # a person's, where nobody has answered
        if check is None:
            word = confirmations.standing(db, locked.tenant_id, ready, account_number)
        if why := name_refusal(
            check,
            needed=value.needs_name_check,
            connected=outside.checker_connected(db, locked.tenant_id),
            confirmed=word is not None,
        ):
            raise ConflictError(f"{ready.payee_name}: {why}.", code="blocked")
        line = BankFileLine(
            id=uuid4(),
            tenant_id=locked.tenant_id,
            file_id=file.id,
            line_number=number,
            source_kind=kind,
            source_id=source_id,
            payee_ref=ready.payee_ref[:200],
            payee_name=ready.payee_name[:200],
            bank_code=ready.bank_code,
            amount=amount,
            currency_code=account.currency_code,
            reference=ready.reference[:35],
            status="waiting",
            confirmation_id=word,
        )
        put_secret(line, "account_secret_sealed", account_number)
        file.total += amount
        lines.append(line)
        claims.append(
            PaymentClaim(
                id=uuid4(),
                tenant_id=locked.tenant_id,
                source_kind=kind,
                source_id=source_id,
                way="file",
                file_line_id=line.id,
                reference=line.reference,
                claimed_by_id=person,
                claimed_at=now,
            )
        )
    return (file, *lines, *claims)


MAKE_FILE = Command(
    name=names.MAKE_BANK_FILE,
    module=module,
    permission="banking.bank_file.make",
    action=names.MAKE_BANK_FILE,
    record=BankFile,
    find=_find_make,
    rule=_make,
    writes=(BankFile, BankFileLine, PaymentClaim),
    stamp=lambda row: (str(row.made_by_id), row.made_at),
    effect=Effect(
        constraint="uq_bank_files_request",
        identity=lambda v: {"request_ref": v.request_ref},
        content=lambda v: {"account_id": v.account_id, "items_digest": _digest(v)},
        live=("draft", "made"),
    ),
    person_only=True,
)


def make_bank_file(
    ctx: ListContext,
    account_id: UUID,
    items: Sequence[tuple[str, UUID]],
    *,
    key: Key,
) -> Answer:
    """Take these payments into one file paid from ``account_id``; all or none."""
    if not items:
        raise BadRequestError("Choose what to pay.")
    for kind in {kind for kind, _ in items}:
        _ask_right(ctx, _source(kind))
    _not_while_paused(ctx.db)
    _not_before_compared(ctx.db, ctx.tenant_id, account_id)
    value = MakeFile(
        account_id,
        tuple(sorted({f"{kind}:{source_id}" for kind, source_id in items})),
        f"{key.kind}:{key.value}"[:200],
        bool(resolve(ctx.db, NEEDS_NAME_CHECK, tenant_id=ctx.tenant_id)),
    )
    return run_command(ctx, MAKE_FILE, value, key)


# ── What the bank did ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Said:
    record_id: UUID
    day: date | None = None
    reference: str = ""
    reason: str = ""


def _find_line(
    db: Session, tenant_id: UUID, value: Said
) -> Mapping[type, Iterable[UUID]]:
    line = db.get(BankFileLine, value.record_id)
    if line is None or line.tenant_id != tenant_id:
        return {BankFileLine: [value.record_id]}
    _one_at_a_time(db, tenant_id, line.source_kind, line.source_id)
    claim = _claim(db, tenant_id, line.source_kind, line.source_id)
    return {
        BankFile: [line.file_id],
        BankFileLine: [line.id],
        PaymentClaim: []
        if claim is None or claim.file_line_id != line.id
        else [claim.id],
    }


def _said(locked: Locked, value: Said, now: datetime) -> Any:
    line = next(x for x in locked.all(BankFileLine) if x.id == value.record_id)
    line.said_by_id = UUID(locked.actor_id)
    line.said_at = now
    return line


def _not_taken_yet(locked: Locked, value: Said) -> ConflictError | None:
    if any(x.status == "draft" for x in locked.all(BankFile)):
        return ConflictError("Finish the file first.", code="blocked")
    return None


def _only_in_draft(locked: Locked, value: Said) -> ConflictError | None:
    if any(x.status != "draft" for x in locked.all(BankFile)):
        return ConflictError(
            "The file is finished. Say what the bank did instead.", code="blocked"
        )
    return None


def _release(locked: Locked, line: Any, now: datetime, why: str) -> None:
    for claim in locked.all(PaymentClaim):
        claim.released_at = now
        claim.released_by_id = line.said_by_id
        claim.release_reason = why


def _leave_out(locked: Locked, value: Said, now: datetime) -> Sequence[Any]:
    line = _said(locked, value, now)
    line.status = "left_out"
    _release(locked, line, now, "left out of the file")
    return ()


def _unknown(locked: Locked, value: Said, now: datetime) -> Sequence[Any]:
    """The claim stays: nothing pays it again until somebody has looked."""
    line = _said(locked, value, now)
    line.status = "unknown"
    line.reason = value.reason.strip()[:500]
    return ()


def _paid(locked: Locked, value: Said, now: datetime) -> Sequence[Any]:
    line = _said(locked, value, now)
    line.status = "paid"
    line.paid_on = value.day
    line.bank_reference = value.reference.strip()[:200]
    return ()


def _not_paid(locked: Locked, value: Said, now: datetime) -> Sequence[Any]:
    line = _said(locked, value, now)
    line.status = "not_paid"
    line.reason = value.reason.strip()[:500]
    _release(locked, line, now, line.reason)
    return ()


LINE_PAID = Command(
    name=names.LINE_PAID,
    module=module,
    permission="banking.bank_file.confirm",
    action=names.LINE_PAID,
    record=BankFileLine,
    find=_find_line,
    rule=_paid,
    writes=(BankFileLine,),
    stamp=lambda row: (str(row.said_by_id), row.said_at),
    move=Move(
        record_id=lambda v: v.record_id,
        end="paid",
        from_states=("waiting", "unknown"),
    ),
    blocked=_not_taken_yet,
    person_only=True,
)

LINE_NOT_PAID = Command(
    name=names.LINE_NOT_PAID,
    module=module,
    permission="banking.bank_file.release",
    action=names.LINE_NOT_PAID,
    record=BankFileLine,
    find=_find_line,
    rule=_not_paid,
    writes=(BankFileLine, PaymentClaim),
    stamp=lambda row: (str(row.said_by_id), row.said_at),
    move=Move(
        record_id=lambda v: v.record_id,
        end="not_paid",
        from_states=("waiting", "unknown"),
    ),
    blocked=_not_taken_yet,
    needs_reason=True,
    person_only=True,
)

LINE_UNKNOWN = Command(
    name=names.LINE_UNKNOWN,
    module=module,
    permission="banking.bank_file.confirm",
    action=names.LINE_UNKNOWN,
    record=BankFileLine,
    find=_find_line,
    rule=_unknown,
    writes=(BankFileLine,),
    stamp=lambda row: (str(row.said_by_id), row.said_at),
    move=Move(record_id=lambda v: v.record_id, end="unknown", from_states=("waiting",)),
    blocked=_not_taken_yet,
    needs_reason=True,
    person_only=True,
)

LEAVE_OUT_LINE = Command(
    name=names.LEAVE_OUT_LINE,
    module=module,
    permission="banking.bank_file.make",
    action=names.LEAVE_OUT_LINE,
    record=BankFileLine,
    find=_find_line,
    rule=_leave_out,
    writes=(BankFileLine, PaymentClaim),
    stamp=lambda row: (str(row.said_by_id), row.said_at),
    move=Move(
        record_id=lambda v: v.record_id, end="left_out", from_states=("waiting",)
    ),
    blocked=_only_in_draft,
    person_only=True,
)


def _find_finish(
    db: Session, tenant_id: UUID, value: Said
) -> Mapping[type, Iterable[UUID]]:
    return {
        BankFile: [value.record_id],
        BankFileLine: list(
            db.scalars(
                select(BankFileLine.id).where(
                    BankFileLine.tenant_id == tenant_id,
                    BankFileLine.file_id == value.record_id,
                )
            )
        ),
    }


def _nothing_left(locked: Locked, value: Said) -> ConflictError | None:
    if not any(x.status == "waiting" for x in locked.all(BankFileLine)):
        return ConflictError("Every payment was left out.", code="blocked")
    return None


def _finish(locked: Locked, value: Said, now: datetime) -> Sequence[Any]:
    file = next(iter(locked.all(BankFile)))
    kept = [x for x in locked.all(BankFileLine) if x.status == "waiting"]
    db = object_session(file)
    assert db is not None
    db.expire_all()  # what the sources say is read again under the locks
    _all_stand(db, locked.tenant_id, kept, "Leave these out first")
    file.status = "made"
    file.line_count = len(kept)
    file.total = sum((x.amount for x in kept), Decimal(0))
    return ()


FINISH_FILE = Command(
    name=names.FINISH_BANK_FILE,
    module=module,
    permission="banking.bank_file.make",
    action=names.FINISH_BANK_FILE,
    record=BankFile,
    find=_find_finish,
    rule=_finish,
    writes=(BankFile,),
    stamp=lambda row: (None, None),
    move=Move(record_id=lambda v: v.record_id, end="made", from_states=("draft",)),
    blocked=_nothing_left,
    person_only=True,
)


#: A source refusing one line of a file. A right that is missing is not here.
_NOT_TAKEN = (BadRequestError, ConflictError, NotFoundError, ValueError)


def _day_may_be(ctx: ListContext, file: BankFile, day: date) -> None:
    """The day the bank paid: it has come, and the file was there."""
    if day > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise BadRequestError("That day is still to come.")
    if day < company_day(ctx.db, ctx.tenant_id, file.made_at):
        raise BadRequestError("The file was made after that day.")


def mark_line_paid(
    ctx: ListContext, line_id: UUID, *, day: date, reference: str, key: Key
) -> Answer:
    """The bank paid it: the line, then the source's own record, in one save."""
    line = ctx.db.get(BankFileLine, line_id)
    if line is None or line.tenant_id != ctx.tenant_id:
        raise BadRequestError("No such line.")
    source = _source(line.source_kind)
    _ask_right(ctx, source)
    file = ctx.db.get(BankFile, line.file_id)
    assert file is not None
    account = ctx.db.get(BankAccount, file.account_id)
    assert account is not None
    source_id = line.source_id
    if source.lock_first is not None:
        source.lock_first(ctx.db, ctx.tenant_id, [source_id])
    # Two confirmations of one line go one after the other.
    _one_at_a_time(ctx.db, ctx.tenant_id, line.source_kind, source_id)
    ctx.db.refresh(line)
    waiting = line.status in ("waiting", "unknown")
    if waiting:  # before the source is asked
        _day_may_be(ctx, file, day)
    value = Said(line_id, day, reference)
    with conflict_savepoint(ctx.db):
        if not waiting:  # a repeat, or refused: the command says which
            return run_command(ctx, LINE_PAID, value, key)
        done = PaidByBankV1(
            source_id=source_id,
            day=day,
            reference=reference,
            bank_account_id=account.id,
            cash_account_ref=account.cash_account_ref,
            key=Key(key.kind, f"{key.value}:{line_id}"),
        )
        theirs = source.paid(ctx, done) or ()
        calls = [Call(LINE_PAID, value, key)]
        calls += [
            Call(
                one.command,
                one.value,
                Key(done.key.kind, f"{done.key.value}:{number}"),
                one.then,
            )
            for number, one in enumerate(Paid(*given) for given in theirs)
        ]
        answer = run_together(ctx, calls)[0]
        _note_paid_lines(ctx, [line], account, day)
        return answer


def mark_file_paid(
    ctx: ListContext, file_id: UUID, *, day: date, reference: str, key: Key
) -> int:
    """The bank paid every waiting line of the file on one day: the lines and
    each source's records, in one save. A source that takes its lines together
    is given them together. Each line is settled by itself: one its source does
    not take is set to unknown with the reason, and holds the others back no
    longer. Returns how many lines were recorded as paid."""
    if not reference.strip():
        raise BadRequestError("Say the reference of the payment.")
    lines = ctx.db.scalars(
        select(BankFileLine)
        .where(
            BankFileLine.tenant_id == ctx.tenant_id,
            BankFileLine.file_id == file_id,
            BankFileLine.status.in_(("waiting", "unknown")),
        )
        .order_by(BankFileLine.line_number)
    ).all()
    file = ctx.db.get(BankFile, file_id)
    if file is None or file.tenant_id != ctx.tenant_id:
        raise BadRequestError("No such bank file.")
    if not lines:
        raise ConflictError("No line of this file is waiting.", code="blocked")
    _day_may_be(ctx, file, day)  # once: a wrong day turns no line to unknown
    account = ctx.db.get(BankAccount, file.account_id)
    assert account is not None
    by_kind: dict[str, list[Any]] = {}
    for line in lines:
        by_kind.setdefault(line.source_kind, []).append(line)
    for kind, found in by_kind.items():
        source = _source(kind)
        _ask_right(ctx, source)
        if source.lock_first is not None:
            source.lock_first(ctx.db, ctx.tenant_id, [x.source_id for x in found])
    # one order for everybody, as one confirmation at a time takes them
    for line in sorted(lines, key=lambda x: (x.source_kind, str(x.source_id))):
        _one_at_a_time(ctx.db, ctx.tenant_id, line.source_kind, line.source_id)
        ctx.db.refresh(line)
        if line.status not in ("waiting", "unknown"):
            raise ConflictError("A line changed. Look again.", code="blocked")
    #: line id -> why its source did not take it, found so far.
    refused: dict[UUID, str] = {}
    while True:
        try:
            with conflict_savepoint(ctx.db):
                _record_file(ctx, file, account, by_kind, day, reference, key, refused)
        except _Refused as exc:
            # everything of this try is undone; again without these
            refused.update((line_id, exc.why) for line_id in exc.line_ids)
        else:
            return len(lines) - len(refused)


class _Refused(Exception):
    """A command of a source refused these lines while it ran."""

    def __init__(self, line_ids: Sequence[UUID], why: str) -> None:
        super().__init__(why)
        self.line_ids = tuple(line_ids)
        self.why = why


def _record_file(
    ctx: ListContext,
    file: Any,
    account: Any,
    by_kind: Mapping[str, Sequence[Any]],
    day: date,
    reference: str,
    key: Key,
    refused: dict[UUID, str],
) -> None:
    """One try at the whole file, without the lines already refused. What a
    source refuses before it runs a command is added to ``refused``; what one of
    its commands refuses raises `_Refused`, and the caller tries again."""
    #: (line ids, their commands): what stands or falls together.
    groups: list[tuple[list[UUID], list[Call]]] = []
    for kind, found in by_kind.items():
        source = _source(kind)
        done = [
            (
                line,
                PaidByBankV1(
                    source_id=line.source_id,
                    day=day,
                    reference=reference,
                    bank_account_id=account.id,
                    cash_account_ref=account.cash_account_ref,
                    key=Key(key.kind, f"{key.value}:{line.id}"),
                ),
            )
            for line in found
            if line.id not in refused
        ]
        taken: list[tuple[list[Any], Any]] = []
        if source.paid_together is not None:
            # taken as one, so what no longer stands is set aside first
            together = []
            for line, one in done:
                why = _no_longer_stands(ctx.db, ctx.tenant_id, line)
                if why:
                    refused[line.id] = why
                else:
                    together.append((line, one))
            if together:
                theirs = source.paid_together(ctx, [o for _, o in together])
                taken.append((together, theirs or ()))
        else:
            # one by one: the source says which it does not take. It may
            # take one that no longer stands, since the money has left.
            for line, one in done:
                try:
                    with conflict_savepoint(ctx.db):
                        theirs = source.paid(ctx, one) or ()
                except _NOT_TAKEN as exc:
                    refused[line.id] = str(exc)
                else:
                    taken.append(([(line, one)], theirs))
        for pairs, given in taken:
            calls = [
                Call(LINE_PAID, Said(line.id, day, reference), one.key)
                for line, one in pairs
            ]
            first = pairs[0][0].id
            calls += [
                Call(
                    one.command,
                    one.value,
                    Key(key.kind, f"{key.value}:{first}:{number}"),
                    one.then,
                )
                for number, one in enumerate(Paid(*x) for x in given)
            ]
            groups.append(([line.id for line, _ in pairs], calls))
    # shown on the line, which keeps its claim until somebody has looked
    left = [
        Call(
            LINE_UNKNOWN,
            Said(line.id, reason=f"Not recorded: {refused[line.id]}"[:500]),
            Key(key.kind, f"{key.value}:{line.id}:left"),
        )
        for found in by_kind.values()
        for line in found
        if line.id in refused and line.status == "waiting"
    ]
    calls = [*(call for _, some in groups for call in some), *left]
    if not calls:
        return
    lock_together(ctx, [(c.command, c.value, c.key) for c in calls])
    for line_ids, some in groups:
        for call in some:
            try:
                run_together(ctx, [call])
            except _NOT_TAKEN as exc:
                if getattr(exc, "code", None) in ("busy", "record_changed"):
                    raise  # somebody else at work: nothing is said of the line
                raise _Refused(line_ids, str(exc)) from exc
    for call in left:
        run_together(ctx, [call])
    paid = {line_id for line_ids, _ in groups for line_id in line_ids}
    _note_paid_lines(
        ctx,
        [line for found in by_kind.values() for line in found if line.id in paid],
        account,
        day,
    )


def _said_paid(
    values: Mapping[str, Any] | None, day_box: str, reference_box: str
) -> tuple[date, str]:
    """The day and the reference a "paid" press was given."""
    said = values or {}
    day = said.get(day_box)
    if not day:
        raise BadRequestError("Say which day the bank paid it.")
    if not isinstance(day, date):
        day = date.fromisoformat(str(day))
    return day, str(said.get(reference_box) or "").strip()


def _paid_all_button(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    values: Mapping[str, Any] | None = None,
    **_: Any,
) -> Answer:
    day, reference = _said_paid(values, "paid_on", "reference")
    mark_file_paid(ctx, record_id, day=day, reference=reference, key=key)
    file = ctx.db.get(BankFile, record_id)
    assert file is not None
    return Answer(DONE, file.id, ctx.actor_id, ctx.now, str(file.status))


def _line_of(ctx: ListContext, line_id: UUID) -> Any:
    """The line, for who holds its source's right."""
    line = ctx.db.get(BankFileLine, line_id)
    if line is None or line.tenant_id != ctx.tenant_id:
        raise BadRequestError("No such line.")
    _ask_right(ctx, _source(line.source_kind))
    return line


def mark_line_not_paid(
    ctx: ListContext, line_id: UUID, *, reason: str, key: Key
) -> Answer:
    _line_of(ctx, line_id)
    return run_command(ctx, LINE_NOT_PAID, Said(line_id, reason=reason), key)


def mark_line_unknown(
    ctx: ListContext, line_id: UUID, *, reason: str, key: Key
) -> Answer:
    _line_of(ctx, line_id)
    return run_command(ctx, LINE_UNKNOWN, Said(line_id, reason=reason), key)


def leave_out(ctx: ListContext, line_id: UUID, *, key: Key) -> Answer:
    """Before the file is finished: the payment stays ready."""
    _line_of(ctx, line_id)
    return run_command(ctx, LEAVE_OUT_LINE, Said(line_id), key)


def finish_bank_file(ctx: ListContext, file_id: UUID, *, key: Key) -> Answer:
    _not_while_paused(ctx.db)
    file = ctx.db.get(BankFile, file_id)
    if file is not None and file.tenant_id == ctx.tenant_id:
        _not_before_compared(ctx.db, ctx.tenant_id, file.account_id)
    return run_command(ctx, FINISH_FILE, Said(file_id), key)


# ── Taking the file to the bank ──────────────────────────────────────────────


def take_bank_file(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    file_id: UUID,
    code: str,
    version: int,
    reason: str,
    now: datetime,
    snapshot: Callable[[], Any],
    may: Callable[[str], bool],
) -> Any:
    """The file of every waiting line in the layout ``code``, and who took it.

    Taken before, it asks why again. ``may`` answers for each source's right."""
    _not_while_paused(db)
    file = db.scalar(
        select(BankFile)
        .where(BankFile.tenant_id == scope.tenant_id, BankFile.id == file_id)
        .with_for_update()
    )
    if file is None or file.status != "made":
        raise ConflictError("No finished file of that name.", code="blocked")
    _not_before_compared(db, scope.tenant_id, file.account_id)
    lines = db.scalars(
        select(BankFileLine).where(
            BankFileLine.tenant_id == scope.tenant_id,
            BankFileLine.file_id == file_id,
            BankFileLine.status == "waiting",
        )
    ).all()
    if not lines:
        raise ConflictError("No line of this file is waiting.", code="blocked")
    for kind in {line.source_kind for line in lines}:
        source = _source(kind)
        if not may(source.right) or (
            source.private_lines and not may(source.private_lines)
        ):
            raise ForbiddenError("You do not have the right to pay these.")
    _all_stand(db, scope.tenant_id, lines, "Say the bank did not pay these first")
    before = db.scalar(
        select(BankFileTake.id)
        .where(
            BankFileTake.tenant_id == scope.tenant_id,
            BankFileTake.file_id == file_id,
        )
        .limit(1)
    )
    if before is not None and not reason.strip():
        raise BadRequestError("This file was taken before. Say why again.")
    _record_taken(db, scope, viewer, file_id, lines)
    taking = TAKING.set(file_id)
    try:
        made = outside.maker().make(
            db,
            scope=scope,
            viewer=viewer,
            code=code,
            version=version,
            dataset_code=BANK_FILE_LINES.code,
            snapshot=snapshot,
            now=now,
            ids=[str(line.id) for line in lines],
        )
    finally:
        TAKING.reset(taking)
    db.add(
        BankFileTake(
            tenant_id=scope.tenant_id,
            file_id=file_id,
            taken_by_id=viewer.person_id,
            taken_at=now,
            reason=reason.strip()[:500],
            layout_code=code,
            layout_version=version,
            line_count=len(lines),
        )
    )
    db.flush()
    return made


def _record_taken(
    db: Session,
    scope: TenantScope,
    viewer: Viewer,
    file_id: UUID,
    lines: Sequence[Any],
) -> None:
    """The file shows every name and number: the private lines in it are written
    down, whoever takes it (the source's right lets them, not seeing all)."""
    ids = [line.id for line in lines]
    record_shown(db, scope, viewer, "bank_payment", ids)
    private = [line for line in lines if _source(line.source_kind).private_lines]
    if private:
        write_audit_event(
            db,
            tenant_id=scope.tenant_id,
            actor_type="user",
            actor_id=str(viewer.person_id),
            actor_party_id=viewer.person_id,
            action=PRIVATE_READ,
            entity_type=record_type(cast(Any, BankFile.__table__)),
            entity_id=str(file_id),
            details={"download": True, "lines": [str(line.id) for line in private]},
        )


# ── Buttons ──────────────────────────────────────────────────────────────────


def _paid_button(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    values: Mapping[str, Any] | None = None,
    **_: Any,
) -> Answer:
    day, reference = _said_paid(values, "day_paid", "payment_reference")
    return mark_line_paid(ctx, record_id, day=day, reference=reference, key=key)


def _not_paid_button(
    ctx: ListContext, record_id: UUID, *, key: Key, reason: str = "", **_: Any
) -> Answer:
    return mark_line_not_paid(ctx, record_id, reason=reason, key=key)


def _ready_for(
    ctx: ListContext, account: Any
) -> tuple[list[tuple[str, UUID]], list[str]]:
    """What may go into a file from this account now, and why the rest may not."""
    needed = bool(resolve(ctx.db, NEEDS_NAME_CHECK, tenant_id=ctx.tenant_id))
    ready_items: list[tuple[str, UUID]] = []
    refused: list[str] = []
    for kind, source_id in waiting_to_pay(ctx):
        ready = _source(kind).read(ctx.db, ctx.tenant_id, source_id)
        if not isinstance(ready, ReadyToPayV1):
            refused.append("not ready" if ready is None else ready.reason)
            continue
        if ready.amount.currency.code != account.currency_code:
            continue
        check = outside.check_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            subject=ready.check_subject,
            number=_number_of(ready),
            bank_code=ready.bank_code,
        )
        if why := name_refusal(
            check,
            needed=needed,
            connected=outside.checker_connected(ctx.db, ctx.tenant_id),
            confirmed=confirmations.standing(
                ctx.db, ctx.tenant_id, ready, _number_of(ready)
            )
            is not None,
        ):
            refused.append(f"{ready.payee_name}: {why}")
            continue
        ready_items.append((kind, source_id))
    return ready_items, refused


def _account_answer(ctx: ListContext, account: Any) -> Answer:
    return Answer(DONE, account.id, ctx.actor_id, ctx.now, str(account.status))


def _account(ctx: ListContext, account_id: UUID) -> Any:
    found = ctx.db.get(BankAccount, account_id)
    if found is None or found.tenant_id != ctx.tenant_id:
        raise BadRequestError("No such bank account.")
    return found


def _file_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    """One file of everything ready in the account's currency."""
    account = _account(ctx, record_id)
    made = ctx.db.scalar(
        select(BankFile.id).where(
            BankFile.tenant_id == ctx.tenant_id,
            BankFile.request_ref == f"{key.kind}:{key.value}"[:200],
        )
    )
    if made is None:
        items, refused = _ready_for(ctx, account)
        if not items:
            why = refused[0] if refused else "nothing is waiting"
            raise ConflictError(f"Nothing to pay: {why}.", code="blocked")
        make_bank_file(ctx, record_id, items, key=key)
    return _account_answer(ctx, account)


def _names_button(ctx: ListContext, record_id: UUID, **_: Any) -> Answer:
    account = _account(ctx, record_id)
    check_names(ctx, waiting_to_pay(ctx))
    return _account_answer(ctx, account)


def _name_of_asker(ctx: ListContext) -> str:
    person: Any = signed_in_person(ctx.db)
    if person is None or str(person.id) != ctx.actor_id:
        raise ForbiddenError("A person confirms an account.")
    return str(person.display_name)[:200]


def _unconfirmed(ctx: ListContext) -> list[tuple[str, Any, str]]:
    """What waits to be paid, has no answer about its name and no confirmation."""
    found = []
    for kind, source_id in waiting_to_pay(ctx):
        ready = _source(kind).read(ctx.db, ctx.tenant_id, source_id)
        if not isinstance(ready, ReadyToPayV1):
            continue
        number = _number_of(ready)
        if outside.check_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            subject=ready.check_subject,
            number=number,
            bank_code=ready.bank_code,
        ) or confirmations.standing(ctx.db, ctx.tenant_id, ready, number):
            continue
        found.append((f"{kind}:{source_id}", ready, number))
    return found


def unconfirmed_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    if outside.checker_connected(ctx.db, ctx.tenant_id):
        return []
    return [
        Suggestion(
            value,
            f"{ready.payee_name}: bank {ready.bank_code}, ends {number[-4:]}",
        )
        for value, ready, number in _unconfirmed(ctx)
    ]


def _confirm_button(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    values: Mapping[str, Any] | None = None,
    **_: Any,
) -> Answer:
    """A person says this account is the payee's, where no check can be asked."""
    account = _account(ctx, record_id)
    if not reason.strip():
        raise BadRequestError("Say why the account is right.")
    if outside.checker_connected(ctx.db, ctx.tenant_id):
        raise ConflictError(
            "A name check is connected: check the account name there.",
            code="blocked",
        )
    chosen = str((values or {}).get("payment") or "")
    for value, ready, number in _unconfirmed(ctx):
        if value != chosen:
            continue
        ctx.db.add(
            AccountConfirmation(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                number_fingerprint=confirmations.fingerprint(
                    ctx.tenant_id, ready, number
                ),
                source_kind=ready.source_kind,
                payee_name=ready.payee_name[:200],
                bank_code=ready.bank_code,
                number_end=number[-4:],
                reason=reason.strip()[:500],
                status="standing",
                confirmed_by_id=UUID(ctx.actor_id),
                confirmed_by=_name_of_asker(ctx),
                confirmed_at=ctx.now,
            )
        )
        ctx.db.flush()
        break
    else:
        # pressed twice: it is confirmed already, and no longer offered
        kind, _sep, source_id = chosen.rpartition(":")
        ready = _source(kind).read(ctx.db, ctx.tenant_id, UUID(source_id))
        if not isinstance(ready, ReadyToPayV1) or not confirmations.standing(
            ctx.db, ctx.tenant_id, ready, _number_of(ready)
        ):
            raise ConflictError("That payment is not waiting.", code="blocked")
    return _account_answer(ctx, account)


def _leave_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    return leave_out(ctx, record_id, key=key)


def _unknown_button(
    ctx: ListContext, record_id: UUID, *, key: Key, reason: str = "", **_: Any
) -> Answer:
    return mark_line_unknown(ctx, record_id, reason=reason, key=key)


def _finish_button(ctx: ListContext, record_id: UUID, *, key: Key, **_: Any) -> Answer:
    return finish_bank_file(ctx, record_id, key=key)


actions_of(BankFile, module=module)
gives_file(BankFile, "take", take_file)
actions_of(BankFileLine, module=module)
carried_by(BankFile, "finish", _finish_button)
carried_by(BankFile, "paid_all", _paid_all_button)
carried_by(BankFileLine, "leave_out", _leave_button)
carried_by(BankFileLine, "unknown", _unknown_button, moves_value=False)
carried_by(BankAccount, "bank_file", _file_button)
carried_by(BankAccount, "check_names", _names_button, moves_value=False)
carried_by(BankAccount, "confirm_payee", _confirm_button, moves_value=False)
carried_by(BankFileLine, "paid", _paid_button)
carried_by(BankFileLine, "not_paid", _not_paid_button)

__all__ = [
    "FINISH_FILE",
    "LEAVE_OUT_LINE",
    "LINE_NOT_PAID",
    "LINE_UNKNOWN",
    "finish_bank_file",
    "leave_out",
    "mark_line_unknown",
    "take_bank_file",
    "LINE_PAID",
    "MAKE_FILE",
    "MakeFile",
    "NAME_CHECK",
    "NEEDS_NAME_CHECK",
    "Said",
    "check_names",
    "claim_by_hand",
    "make_bank_file",
    "mark_file_paid",
    "mark_line_not_paid",
    "mark_line_paid",
    "name_refusal",
    "payment_standing",
    "release_by_hand",
    "waiting_to_pay",
]
