"""The sender's one control figure a day, held against the books.

It comes over the integrator like a daily total, is kept as it came and books
nothing. A row cut into pieces counts only when every piece is here. Each daily
total's arrival is noted too, so that one that never came is told apart from one
that books nothing. The row says what the sender's own documents moved and
hold; the books say
what stands in them from the totals the row names, up to a number and never up
to a time. A total that is not booked yet, or was refused, is waiting with its
reason and is no difference until the late hours have passed; then it is a
finding. One taken back, or one naming the other application's own account,
counts as not booked. The receivable in the books is read from the journal lines
of the entries the totals made. The first row says where the two
stood at the start, shown once and by itself; after it, only the change counts.

Every line here is a finding for a person. Nothing is repaired, sent again or
booked. It does not prove that the right customer was credited, or that a role
points to the right account. Nor does it see two opposite mistakes on one day in
one role (+100 and -100), two opposite entries by hand, or a wrong exchange rate.
Only the sender's receivable and tax are counted from documents; everything else
comes from the kept orders the totals themselves are made from.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_integration import confirmed_since, present_mark, refused_records
from dotmac_integration.flows import FlowSpec, RecordRefused
from dotmac_kernel.app_health import aware
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_strict
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from dotmac_accounting import refused_deliveries, total_vat
from dotmac_accounting.commands import DailyTotal
from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.ledger import _content, _rate, restored_turn
from dotmac_accounting.models import (
    NOT_CONTENT,
    SCHEMA,
    ControlFigureReceived,
    JournalEntry,
    ReceivedTotal,
    RefusedBooking,
    TotalBookingNothing,
    received_before,
)
from dotmac_accounting.money_checks import Keyed, _ids_in
from dotmac_accounting.posting_settings import DOMAIN, rules_spec
from dotmac_accounting.service import BOOKED_LIKE
from dotmac_accounting.total_vat import said_vat, words

_ZERO: Final = Decimal(0)
_ROLE: Final = "role:"
_UNEXPLAINED: Final = "not explained"
_NOT_RECEIVED: Final = "not received"
_NOT_BOOKED: Final = "received and not booked"
_SOLVE: Final = (
    "Find the cause and correct it where it is; nothing here repairs. Not proven by "
    "this: that the right customer was credited, or that a role points to the "
    "right account; that two opposite mistakes or hand entries on one day did "
    "not cancel; that an exchange rate is right; or anything beyond receivable "
    "and tax against the documents."
)

LATE_HOURS: SettingSpec[int] = SettingSpec(
    domain=DOMAIN,
    key="control_figure_late_hours",
    value_type=SettingValueType.integer,
    default=30,
    label="Hours a control figure or a total may be missing before it is reported",
    description=(
        "How long a control figure, or a daily total it names, may be missing "
        "before the money checks report it."
    ),
)
register_specs([LATE_HOURS])


#: What a sender's restore asks of the module that reads its totals (D-1806),
#: said by ``totals_flow``: a total not seen before, the lost totals that kept no
#: content, and those a person's word sets against the sender.
ARRIVED: Final[list[Callable[..., None]]] = []
#: An old total, told again under a new mark (D-1971).
BACK: Final[list[Callable[..., None]]] = []
WORDS: Final[list[Callable[..., list[Any]]]] = []
LOST: Final[list[Callable[..., list[Any]]]] = []
#: What a closing month says of the totals of a restored sender up to a day, by
#: receipt: its line, or "" for one of which nothing is to be booked. One it does not
#: name goes the ordinary way.
AT_THE_CLOSE: Final[list[Callable[[Session, UUID, date], dict[UUID, str]]]] = []


def receive(db: Session, record: Any) -> None:
    """The flow's ``apply``: keep the row as it came. The same row again is
    nothing; another content under its number is refused."""
    said = record.payload
    if said.get("deleted"):
        raise RecordRefused("a control figure is never removed")
    body = dict(said["record"])
    checksum = body.pop("checksum")
    if fingerprint_of(body) != checksum:
        raise RecordRefused("the control figure does not match its checksum")
    row = ControlFigureReceived
    sender = str(record.installation_id)
    application = said.get("source_application") or None
    mark = str(said.get("restore") or "")
    at = (
        row.tenant_id == record.tenant_id,
        row.sender == sender,
        row.number == int(body["number"]),
    )
    held = db.scalar(select(row.checksum).where(*at, row.mark == mark))
    if held is None and (
        application is None
        or confirmed_since(db, record.tenant_id, str(application)) is None
    ):
        # with no restore confirmed a number never says anything else
        held = db.scalar(select(row.checksum).where(*at).limit(1))
    if held is not None:
        if held != checksum:
            raise RecordRefused("a control figure never changes")
        return
    db.add(
        row(
            tenant_id=record.tenant_id,
            sender=sender,
            number=int(body["number"]),
            content=body,
            checksum=checksum,
            application=application,
            mark=mark,
        )
    )
    db.flush()


def total_fingerprint(said: Mapping[str, Any]) -> str:
    """Of the whole message."""
    return fingerprint_of({k: v for k, v in said.items() if k not in NOT_CONTENT})


def amounts_fingerprint(said: Mapping[str, Any]) -> str | None:
    """Of a summed total: all of it but its documents' ids (D-1801). Equal
    ones say equal amounts, not the same documents: nothing is taken for
    another by this alone (D-2057).
    None, so that only the whole content counts: one document's own total,
    whose id is what a later payment names, or members of another shape."""
    members = said["members"]
    if any(name in said for name in ("document", "undoes", "settles")) or any(
        not isinstance(member, list) or len(member) != 4 for member in members
    ):
        return None
    # takes_back names totals by number, which a restored sender counts again
    left_out = (*NOT_CONTENT, "members", "number", "takes_back")  # number: the key
    body = {k: v for k, v in said.items() if k not in left_out}
    body["members"] = sorted([owner, kind, part] for owner, kind, _, part in members)
    return fingerprint_of(body)


def _differs(found: ReceivedTotal, said: Mapping[str, Any]) -> str:
    """What the refusal of another total under a used number says differs."""
    if found.day not in (None, date.fromisoformat(said["day"])):
        return "the day"
    if found.documents != len(said["members"]):
        return "the number of documents"
    if found.figures != (said.get("tax") or None):
        return "the VAT"
    if found.amounts_fingerprint is None or amounts_fingerprint(said) is None:
        return "the content (not comparable by amounts alone)"
    return "the lines by type, the rate or the kinds of its documents"


def note_total(db: Session, record: Any) -> ReceivedTotal:
    """In the save that takes a daily total in: that it arrived, and what it
    says of VAT. The same number again is the first receipt where the content is
    the same, or, after a confirmed restore of the sender, only its documents'
    ids differ; anything else is refused."""
    said = record.payload["record"]
    row = ReceivedTotal
    sender = str(record.installation_id)
    at = (
        row.tenant_id == record.tenant_id,
        row.sender == sender,
        row.currency == said["currency"],
        row.number == int(said["number"]),
    )
    fingerprint = total_fingerprint(said)
    amounts = amounts_fingerprint(said)
    application = record.payload.get("source_application") or None
    mark = str(record.payload.get("restore") or "")
    told = str(record.payload.get("id") or "") or None
    confirmed = None
    if application and confirmed_since(db, record.tenant_id, str(application)):
        restored_turn(db, record.tenant_id)  # before any receipt is touched
    found = db.scalar(select(row).where(*at).order_by(row.received_at.desc()).limit(1))
    if (
        found is not None
        and application
        and (found.mark or "") != mark
        and (confirmed := confirmed_since(db, record.tenant_id, str(application)))
        is not None
        and received_before(found, mark, confirmed)
    ):
        if told is not None and (found.told_id or found.total_id) == told:
            # the sender still has it: its receipt moves to the new mark
            found.mark, found.told_id = mark, told
            found.application = str(application)
            db.flush()
            for say in BACK:
                say(db, record.tenant_id, found)
        else:
            found = None  # its number, used again
    if found is not None:
        if found.fingerprint in (None, fingerprint):
            return found
        if found.message and total_fingerprint(found.message) == fingerprint:
            return found  # a word that was unknown when it first came is no content
        if amounts is None or found.amounts_fingerprint != amounts:
            differs = _differs(found, said)
        else:  # equal amounts may be another sale: never taken by themselves
            differs = "its documents only: the same amounts, other documents"
        raise RecordRefused(
            f"another total came under this number: it differs in {differs}. "
            "The first stays booked"
        )
    found = row(
        tenant_id=record.tenant_id,
        sender=sender,
        currency=said["currency"],
        number=int(said["number"]),
        documents=len(said["members"]),
        fingerprint=fingerprint,
        amounts_fingerprint=amounts,
        total_id=told,
        told_id=told,
        day=date.fromisoformat(said["day"]),
        application=None if application is None else str(application),
        mark=mark,
        module=said.get("owner"),
        rate=str(said.get("rate") or ""),
        amount=sum((Decimal(line[1]) for line in said.get("lines", ())), _ZERO),
        message=dict(said),
        held="",
    )
    said_vat(found, said)
    db.add(found)
    db.flush()
    if application and (
        confirmed := confirmed_since(db, record.tenant_id, str(application))
    ):
        for judged in ARRIVED:
            judged(db, record.tenant_id, found, str(application), mark, confirmed)
    return found


CONTROL_FIGURES: Final = FlowSpec(
    code="control_figures",
    label=LocalizedText("accounting.flow.control_figures", "Control figures"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=refused_deliveries.FIGURES,
    source_application="",
    apply=receive,
    record_kinds=(),
    names=refused_deliveries.figure_called,
)


@dataclass(frozen=True)
class _Total:
    """A total a row names, and how it stands in the books."""

    said: dict[str, Any]
    #: "booked", "waiting" (no difference yet) or "not_counted".
    state: str
    reason: str = ""
    journal_id: UUID | None = None
    #: How many documents it holds, as it arrived; None when it has not.
    documents: int | None = None

    @property
    def name(self) -> str:
        return refused_deliveries.total_named(
            self.said["owner"], self.said["currency"], self.said["number"]
        )


@dataclass(frozen=True)
class _Row:
    """One control figure, its pieces put together."""

    number: int
    content: dict[str, Any]
    received_at: datetime


@dataclass(frozen=True)
class _Sender:
    #: Only the rows that are here whole.
    rows: list[_Row]
    #: (currency, number) of every total they name.
    totals: dict[tuple[str, int], _Total]
    #: Every number that came, pieces included.
    numbers: set[int]
    owner: str
    last_number: int
    last_at: datetime
    #: (first number, pieces here, pieces said, last arrival).
    incomplete: tuple[tuple[int, int, int, datetime], ...] = ()
    #: The connection the rows come by.
    sender_id: str = ""

    def of(self, row: _Row) -> list[_Total]:
        return [
            self.totals[(t["currency"], t["number"])] for t in row.content["totals"]
        ]


def _whole(
    held: list[Any],
) -> tuple[list[_Row], list[tuple[int, int, int, datetime]]]:
    """``held`` in number order. All or nothing: a row with a piece missing is
    not counted at all."""
    by_first: dict[int, list[Any]] = {}
    for row in held:
        index, _ = row.content["piece"]
        by_first.setdefault(row.number - index + 1, []).append(row)
    rows, incomplete = [], []
    for first, pieces in sorted(by_first.items()):
        said = pieces[0].content["piece"][1]
        arrived = max(aware(piece.received_at) for piece in pieces)
        if len(pieces) != said:
            incomplete.append((first, len(pieces), said, arrived))
            continue
        totals = [total for piece in pieces for total in piece.content["totals"]]
        content = {**pieces[0].content, "totals": totals}
        rows.append(_Row(first, content, arrived))
    return rows, incomplete


def _identity(
    db: Session,
    tenant_id: UUID,
    source: str,
    said: dict[str, Any],
    mapped: Mapping[str, str] | None = None,
) -> tuple[DailyTotal, str]:
    """The identity the total is booked under, and what its entry must say."""
    from dotmac_accounting.totals_flow import entry_of_total

    entry = entry_of_total(said, words(db, tenant_id) if mapped is None else mapped)
    document = said.get("document")
    total = DailyTotal(
        source=source,
        owner=said["owner"],
        entry=entry,
        tenant_id=tenant_id,
        number=int(said["number"]),
        document=None if document is None else (str(document[0]), UUID(document[1])),
    )
    return total, _content(entry, _rate(entry))


def _count_held(receipts: Mapping[tuple[str, int], Any], where: tuple[str, int]) -> Any:
    """How many documents the total holds; None: it has not come."""
    receipt = receipts.get(where)
    return None if receipt is None else receipt.documents


def _states(
    db: Session,
    tenant_id: UUID,
    sender: str,
    listed: list[tuple[dict[str, Any], bool]],
    receipts: Mapping[tuple[str, int], Any] | None = None,
) -> dict[tuple[str, int], _Total]:
    """``listed``: each total, and whether its row has been here too long to
    keep waiting for it. ``receipts``: theirs, where the newest one of a number is
    not meant."""
    if receipts is None:
        receipts = {
            (r.currency, r.number): r
            # where a number was used again, the newest receipt
            for r in db.scalars(
                select(ReceivedTotal)
                .where(
                    ReceivedTotal.tenant_id == tenant_id,
                    ReceivedTotal.sender == sender,
                )
                .order_by(ReceivedTotal.received_at)
            )
        }
    known, unreadable, empty = [], [], []
    for said, late in listed:
        if not said["lines"]:
            empty.append(said)  # only VAT: there is nothing to book
            continue
        receipt = receipts.get((said["currency"], int(said["number"])))
        source = (receipt and receipt.total_id) or sender
        mapped = getattr(receipt, "tax_words", None)
        # one that took a lost total's place is booked under that one's number
        booked = getattr(receipt, "booked_number", None)
        under = said if booked is None else {**said, "number": booked}
        try:
            known.append((said, late, *_identity(db, tenant_id, source, under, mapped)))
        except ValueError as error:
            # one such total must not stop the figures of all the others
            foreign = any(
                not line[0].startswith(_ROLE) or line[3] for line in said["lines"]
            )
            reason = "names another app's account" if foreign else str(error)
            unreadable.append((said, reason))
    # a total booked before the sender was part of its identity is found by the
    # old one
    ids = sorted(
        {
            str(one.document_id)
            for _, _, total, _ in known
            for one in (total, replace(total, source=""))
        }
    )
    entries = {
        (e.source_owner, e.source_document_kind, e.source_document_id): e
        # the standing one of a document last, so that it is the one kept
        for e in db.scalars(
            select(JournalEntry)
            .where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.source_version.like(BOOKED_LIKE),
                JournalEntry.source_document_id.in_(ids),
            )
            .order_by(
                JournalEntry.status == JournalStatus.POSTED,
                func.length(JournalEntry.source_version),
                JournalEntry.source_version,
            )
        )
    }
    refused = {
        (r.owner, r.document_kind, r.document_id): r.reason
        for r in db.scalars(
            select(RefusedBooking).where(
                RefusedBooking.tenant_id == tenant_id,
                RefusedBooking.settled_at.is_(None),
                RefusedBooking.document_id.in_(ids),
            )
        )
    }
    nothing = {
        (r.owner, r.document_kind, r.document_id)
        for r in db.scalars(
            select(TotalBookingNothing).where(
                TotalBookingNothing.tenant_id == tenant_id,
                TotalBookingNothing.document_id.in_(ids),
            )
        )
    }
    found = {}
    for said in empty:
        where = (said["currency"], int(said["number"]))
        found[where] = _Total(said, "booked", "", None, _count_held(receipts, where))
    for said, reason in unreadable:
        where = (said["currency"], int(said["number"]))
        found[where] = _Total(
            said, "not_counted", reason, None, _count_held(receipts, where)
        )
    for said, late, total, content in known:
        at = (total.owner, total.document_kind, str(total.document_id))
        if at not in entries and at not in refused and at not in nothing:
            old = replace(total, source="")
            former = (old.owner, old.document_kind, str(old.document_id))
            if former in entries or former in refused or former in nothing:
                at = former
        where = (said["currency"], int(said["number"]))
        documents = _count_held(receipts, where)
        entry = entries.get(at)
        journal_id = None if entry is None else entry.id
        receipt = receipts.get(where)
        if getattr(receipt, "counts", None) is False:
            why = f"left out by a person: {receipt.counts_why}"
            found[where] = _Total(said, "not_counted", why, journal_id, documents)
            continue
        if entry is None:
            if at in refused:
                state = "not_counted" if late else "waiting"
                reason = refused[at]
            elif at in nothing:
                state, reason = "booked", ""  # by the rules, as noted then
            else:
                state = "not_counted" if late else "waiting"
                reason = _NOT_RECEIVED if documents is None else _NOT_BOOKED
        elif entry.status != JournalStatus.POSTED:
            state, reason = "not_counted", f"entry {entry.number} was taken back"
        elif entry.source_fingerprint != content:
            state = "not_counted"
            reason = f"booked as {entry.number} with other content"
        else:
            state, reason = "booked", ""
        found[where] = _Total(said, state, reason, journal_id, documents)
    return found


def _late_before(db: Session, tenant_id: UUID) -> datetime:
    hours = resolve_strict(db, LATE_HOURS, scope=SettingScope.tenant(tenant_id))
    return datetime.now(UTC) - timedelta(hours=int(hours))


def _present_figures(db: Session, tenant_id: UUID, held: list[Any]) -> list[Any]:
    """One row a number, and after a confirmed restore those of the present mark
    only."""
    if len({getattr(r, "mark", "") for r in held}) < 2:
        return held
    application = next((r.application for r in held if r.application), None)
    mark, confirmed = (
        (None, None)
        if application is None
        else present_mark(db, tenant_id, application)
    )
    newest: dict[int, Any] = {}
    for row in sorted(held, key=lambda r: aware(r.received_at)):
        if confirmed is None or not received_before(row, mark, confirmed):
            newest[row.number] = row
    return [newest[number] for number in sorted(newest)]


def _senders(db: Session, tenant_id: UUID) -> list[_Sender]:
    row = ControlFigureReceived
    by_sender: dict[str, list[Any]] = {}
    for held in db.scalars(
        select(row).where(row.tenant_id == tenant_id).order_by(row.sender, row.number)
    ):
        by_sender.setdefault(held.sender, []).append(held)
    by_sender = {
        sender: _present_figures(db, tenant_id, held)
        for sender, held in by_sender.items()
    }
    by_sender = {sender: held for sender, held in by_sender.items() if held}
    if not by_sender:
        return []
    latest = _late_before(db, tenant_id)
    found = []
    for sender, held in by_sender.items():
        rows, incomplete = _whole(held)
        listed = [
            (total, r.received_at < latest)
            for r in rows
            for total in r.content["totals"]
        ]
        found.append(
            _Sender(
                rows,
                _states(db, tenant_id, sender, listed),
                {r.number for r in held},
                held[-1].content["owner"],
                held[-1].number,
                aware(held[-1].received_at),
                tuple(incomplete),
                sender,
            )
        )
    return found


def _moving(sender: _Sender, row: _Row) -> list[_Total]:
    """The totals whose documents the row's movement counts: those made in its
    own run. One whose row failed then is named by a later row, not counted."""
    unmoved = {(c, n) for c, n in row.content.get("unmoved", ())}
    return [
        t
        for t in sender.of(row)
        if (t.said["currency"], t.said["number"]) not in unmoved
    ]


def _lines(totals: list[_Total], state: str) -> list[tuple[str, str, str, tuple, Any]]:
    """(owner, currency, name, keys, (debit, credit)) of the totals in a state."""
    found = []
    for total in totals:
        if total.state != state:
            continue
        said = total.said
        for name, debit, credit, _, keys in said["lines"]:
            keyed = tuple((k, v) for k, v in keys)
            sides = (Decimal(debit), Decimal(credit))
            found.append((said["owner"], said["currency"], name, keyed, sides))
    return found


def _by_role(totals: list[_Total], state: str) -> dict[tuple, list[Decimal]]:
    sums: dict[tuple, list[Decimal]] = {}
    for owner, currency, name, keys, (debit, credit) in _lines(totals, state):
        held = sums.setdefault((owner, currency, name, keys), [_ZERO, _ZERO])
        held[0] += debit
        held[1] += credit
    return sums


def _cause(totals: list[_Total], currency: str) -> str:
    named = [
        f"{t.name} {t.reason}"
        for t in totals
        if t.state != "booked" and t.said["currency"] == currency
    ]
    return "; ".join(named) or _UNEXPLAINED


def _movement(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """What a day's documents moved, against the lines of that row's totals. Not
    for the first row, whose totals reach back before it."""
    found = []
    for sender in _senders(db, tenant_id):
        for row in sender.rows[1:]:
            totals = _moving(sender, row)
            booked = _by_role(totals, "booked")
            waiting = _by_role(totals, "waiting")
            said = {
                (owner, currency, name, tuple((k, v) for k, v in keys)): (
                    documents,
                    Decimal(debit),
                    Decimal(credit),
                )
                for owner, currency, name, keys, documents, debit, credit in (
                    row.content["moved"]
                )
            }
            for at in sorted({*said, *booked, *waiting}):
                documents, debit, credit = said.get(at, (0, _ZERO, _ZERO))
                held = booked.get(at, (_ZERO, _ZERO))
                late = waiting.get(at, (_ZERO, _ZERO))
                by_debit = debit - held[0] - late[0]
                by_credit = credit - held[1] - late[1]
                if not by_debit and not by_credit:
                    continue
                owner, currency, name, keys = at
                keyed = " ".join(f"{k}={v}" for k, v in keys)
                found.append(
                    Keyed(
                        f"{row.content['day']} {owner} {currency} {name} {keyed}: "
                        f"{documents} documents {debit:f}/{credit:f}, in booked "
                        f"totals {held[0]:f}/{held[1]:f}; {_cause(totals, currency)}",
                        date.fromisoformat(row.content["day"]),
                        by_debit - by_credit or by_debit,
                        f"{row.content['day']} {owner} {currency} {name} {keyed} "
                        # both sides: the same net can be two other differences
                        f"{by_debit.normalize():f}/{by_credit.normalize():f}",
                    )
                )
    return tuple(found)


def _receivable(row: Any) -> dict[str, Decimal]:
    """What the sender says is owed and in a total, per currency."""
    return {
        currency: Decimal(owed) - Decimal(not_yet)
        for currency, owed, not_yet, _ in row.content["owed"]
    }


def _tax(row: Any) -> dict[tuple[str, str, str], Decimal]:
    return {
        (currency, key, value): Decimal(total) - Decimal(not_yet)
        for currency, key, value, total, not_yet in row.content["tax"]
    }


def _receivable_accounts(
    db: Session, tenant_id: UUID, content: dict[str, Any]
) -> list[str]:
    rules = resolve_strict(
        db, rules_spec(content["owner"]), scope=SettingScope.tenant(tenant_id)
    )
    return sorted(_ids_in(rules.get(content["receivable_role"])))


def _receivable_read(
    db: Session, tenant_id: UUID, content: dict[str, Any], journals: list[str]
) -> dict[str, Decimal]:
    """What these entries put on the receivable account, read from the books."""
    accounts = _receivable_accounts(db, tenant_id, content)
    return {
        row.currency: row.amount
        for row in db.execute(
            text(
                f"""
                SELECT l.currency_code AS currency,
                       sum(l.original_debit - l.original_credit) AS amount
                FROM {SCHEMA}.posted_ledger_lines l
                WHERE l.tenant_id = :tenant_id
                  AND l.account_id::text = ANY(:accounts)
                  AND l.journal_id::text = ANY(:journals)
                GROUP BY l.currency_code
                """  # noqa: S608 - own schema and literals; values are bound
            ),
            {"tenant_id": tenant_id, "accounts": accounts, "journals": journals},
        )
    }


def _books_receivable(
    db: Session, tenant_id: UUID, row: Any, totals: list[_Total], state: str
) -> dict[str, Decimal]:
    """Booked: from the accounts. Waiting: not in the books, so from the total."""
    owner = row.content["owner"]
    name = _ROLE + row.content["receivable_role"]
    sums: dict[str, Decimal] = {}
    if state == "booked":
        journals = sorted(
            str(t.journal_id)
            for t in totals
            if t.state == state and t.journal_id and t.said["owner"] == owner
        )
        if journals:
            sums = dict(_receivable_read(db, tenant_id, row.content, journals))
        return sums
    for by, currency, line, _, (debit, credit) in _lines(totals, state):
        if by == owner and line == name:
            sums[currency] = sums.get(currency, _ZERO) + debit - credit
    return sums


def _books_tax(
    db: Session, tenant_id: UUID, row: Any, totals: list[_Total], state: str
) -> dict[tuple[str, str, str], Decimal]:
    names = {_ROLE + role for role in row.content["tax_roles"]}
    codes = ("tax_code_id", "treatment_code", "unkeyed_reason")
    sums: dict[tuple[str, str, str], Decimal] = {}
    for owner, currency, line, keys, (debit, credit) in _lines(totals, state):
        if owner != row.content["owner"] or line not in names:
            continue
        key = next(((k, v) for k, v in keys if k in codes), ("", ""))
        at = (currency, *key)
        sums[at] = sums.get(at, _ZERO) + credit - debit
    return sums


def _named(at: Any) -> tuple[str, str]:
    """(currency, what) of a balance's place."""
    if isinstance(at, str):
        return at, "receivable"
    return at[0], f"tax {at[1]}={at[2]}"


#: The sender's figure, the books' and how the books' was come by.
_BALANCES: Final = (
    (_receivable, _books_receivable, "books"),
    (_tax, _books_tax, "in booked totals"),
)


def _change(
    db: Session,
    tenant_id: UUID,
    sender: _Sender,
    figure: Any,
    books: Any,
    how: str,
) -> list[MoneyRow]:
    """The change since the first row, the sender's against the books'."""
    if len(sender.rows) < 2:
        return []
    first, last = sender.rows[0], sender.rows[-1]
    totals = [t for row in sender.rows[1:] for t in sender.of(row)]
    before, now = figure(first), figure(last)
    booked = books(db, tenant_id, last, totals, "booked")
    waiting = books(db, tenant_id, last, totals, "waiting")
    found = []
    for at in sorted({*before, *now, *booked, *waiting}):
        said = now.get(at, _ZERO) - before.get(at, _ZERO)
        held = booked.get(at, _ZERO)
        difference = said - held - waiting.get(at, _ZERO)
        if not difference:
            continue
        currency, what = _named(at)
        found.append(
            Keyed(
                f"{what} {currency} since the first row: to {last.content['day']} "
                f"sender {said:f}, {how} {held:f}; {_cause(totals, currency)}",
                date.fromisoformat(last.content["day"]),
                difference,
                f"{sender.owner} {what} {currency}",
            )
        )
    return found


def _balance(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        found
        for sender in _senders(db, tenant_id)
        for found in _change(db, tenant_id, sender, *_BALANCES[0])
    )


def _tax_balance(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        found
        for sender in _senders(db, tenant_id)
        for found in _change(db, tenant_id, sender, *_BALANCES[1])
    )


def _start(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    found = []
    for sender in _senders(db, tenant_id):
        if not sender.rows:
            continue
        first = sender.rows[0]
        totals = sender.of(first)
        for figure, books, how in _BALANCES:
            said = figure(first)
            booked = books(db, tenant_id, first, totals, "booked")
            waiting = books(db, tenant_id, first, totals, "waiting")
            for at in sorted({*said, *booked, *waiting}):
                held = booked.get(at, _ZERO)
                difference = said.get(at, _ZERO) - held - waiting.get(at, _ZERO)
                if not difference:
                    continue
                currency, what = _named(at)
                found.append(
                    MoneyRow(
                        f"{what} {currency} at the first row: "
                        f"{first.content['day']} sender {said.get(at, _ZERO):f}, "
                        f"{how} {held:f}",
                        date.fromisoformat(first.content["day"]),
                        difference,
                    )
                )
    return tuple(found)


def _held_back(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """What the sender's last row holds back as not yet in a total, and since
    when: it is taken off the comparison for as long as it stays there."""
    found = []
    for sender in _senders(db, tenant_id):
        if not sender.rows:
            continue
        content = sender.rows[-1].content
        since = dict(content.get("held", ()))
        amounts = [(c, "receivable", n) for c, _, n, _ in content["owed"]]
        amounts += [(c, f"tax {k}={v}", n) for c, k, v, _, n in content["tax"]]
        for currency, what, amount in amounts:
            day = since.get(currency)
            if day is None or (what != "receivable" and not Decimal(amount)):
                continue
            found.append(
                MoneyRow(
                    f"{content['owner']} {what} {currency} held back as not yet in "
                    f"a total, oldest day {day}",
                    date.fromisoformat(day),
                    Decimal(amount),
                )
            )
    return tuple(found)


def _not_compared(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Totals named by a later row than their run's: their day's movement and
    document count were never compared. The balances still cover them."""
    found = []
    for sender in _senders(db, tenant_id):
        for row in sender.rows[1:]:
            unmoved = row.content.get("unmoved", ())
            if unmoved:
                named = ", ".join(f"{c} #{n}" for c, n in unmoved)
                found.append(
                    MoneyRow(
                        f"{sender.owner} movement and documents not compared for "
                        f"totals {named}: their run made no control figure",
                        date.fromisoformat(row.content["day"]),
                        None,
                    )
                )
    return tuple(found)


def _other_entries(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """What else stands on the receivable account: entries no named total made."""
    found = []
    for sender in _senders(db, tenant_id):
        if not sender.rows:
            continue
        content = sender.rows[-1].content
        accounts = _receivable_accounts(db, tenant_id, content)
        journals = sorted(
            str(t.journal_id) for t in sender.totals.values() if t.journal_id
        )
        for row in db.execute(
            text(
                f"""
                SELECT l.currency_code AS currency,
                       sum(l.original_debit - l.original_credit) AS amount
                FROM {SCHEMA}.posted_ledger_lines l
                JOIN {SCHEMA}.journal_entries e
                  ON e.tenant_id = l.tenant_id AND e.id = l.journal_id
                WHERE l.tenant_id = :tenant_id
                  AND l.account_id::text = ANY(:accounts)
                  AND NOT e.id::text = ANY(:journals)
                  AND (e.reverses_journal_id IS NULL
                       OR NOT e.reverses_journal_id::text = ANY(:journals))
                GROUP BY l.currency_code
                HAVING sum(l.original_debit - l.original_credit) <> 0
                ORDER BY l.currency_code
                """  # noqa: S608 - own schema and literals; values are bound
            ),
            {"tenant_id": tenant_id, "accounts": accounts, "journals": journals},
        ):
            found.append(
                MoneyRow(
                    f"other entries on the {content['owner']} receivable account "
                    f"{row.currency}",
                    None,
                    row.amount,
                )
            )
    return tuple(found)


def _waiting(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        MoneyRow(
            f"{total.name}: {total.reason}",
            date.fromisoformat(total.said["day"]),
            sum((Decimal(line[1]) for line in total.said["lines"]), _ZERO),
        )
        for sender in _senders(db, tenant_id)
        for total in sender.totals.values()
        if total.state == "waiting"
    )


def _same_amounts(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Totals marked as taken for another because the amounts were the same,
    their documents not (D-1801). Nothing is taken so any more (D-2057)."""
    row = ReceivedTotal
    return tuple(
        MoneyRow(
            f"total {total.currency} #{total.number} of {total.day}: the same "
            f"amounts, other documents, seen on {total.same_amounts_seen_on}",
            total.same_amounts_seen_on,
            _ZERO,
        )
        for total in db.scalars(
            select(row)
            .where(row.tenant_id == tenant_id, row.same_amounts_seen_on.is_not(None))
            .order_by(row.currency, row.number)
        )
    )


def _lost_without_content(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        MoneyRow(words_, day, amount)
        for lost in LOST
        for words_, day, amount in lost(db, tenant_id)
    )


def _words_against(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Until it ends, a person's word that a total counts though the sender does
    not say it, or does not though the sender does."""
    return tuple(
        MoneyRow(words_, day, amount)
        for against in WORDS
        for words_, day, amount in against(db, tenant_id)
    )


def _no_order(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """The sender's documents that are in no total because no booking was kept."""
    return tuple(
        MoneyRow(
            f"{documents} {sender.rows[-1].content['owner']} documents in {currency} "
            "have no kept booking",
            None,
            Decimal(amount),
        )
        for sender in _senders(db, tenant_id)
        if sender.rows
        for currency, documents, amount in sender.rows[-1].content["without_order"]
    )


#: The most a sentence of the close names.
_NAMED: Final = 3


def refused_here(
    db: Session, tenant_id: UUID, resource: str = refused_deliveries.TOTALS
) -> Mapping[tuple[str, str], str]:
    """(connection, name) to why. A refused total is not kept, so its number is
    missing; the connection keeps the delivery and tries it again. Of one told more
    than once, the last reason."""
    return {
        (str(one.connection_id), one.name): one.why
        for one in refused_records(db, tenant_id, resource)
    }


def because(
    db: Session, tenant_id: UUID, sender: str, resource: str, currency: str
) -> str:
    """What of this connection was refused, for a sentence that something hasn't
    come; "": nothing was."""
    said = [
        f"{name} was refused: {why}"
        for (connection, name), why in refused_here(db, tenant_id, resource).items()
        if connection == sender and (not currency or f" {currency} #" in name)
    ]
    if not said:
        return ""
    more = f"; and {len(said) - _NAMED} more" if len(said) > _NAMED else ""
    return f" ({'; '.join(said[:_NAMED])}{more})"


total_vat.REFUSED.append(because)


def _not_booked(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Totals a row names that are not in the books and are no longer waited
    for: never received or refused, received and not booked, taken back or
    changed."""
    open_ones = [
        (sender.sender_id, total)
        for sender in _senders(db, tenant_id)
        for total in sender.totals.values()
        if total.state == "not_counted"
    ]
    absent = any(total.reason == _NOT_RECEIVED for _, total in open_ones)
    whys = refused_here(db, tenant_id) if absent else {}
    found = []
    for sender_id, total in open_ones:
        said = f"{total.name}: {total.reason}"
        why = whys.get((sender_id, total.name))
        found.append(
            Keyed(
                f"{total.name}: refused: {why}"
                if why and total.reason == _NOT_RECEIVED
                else said,
                datetime.fromisoformat(total.said["day"]).replace(tzinfo=UTC),
                sum((Decimal(line[1]) for line in total.said["lines"]), _ZERO),
                said,
            )
        )
    return tuple(found)


def _documents(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """As many documents as the sender counted, in the totals as they arrived,
    whatever the amounts say. A total not received is shown by itself; the books
    hold one entry per total, so roles can't be counted."""
    found = []
    for sender in _senders(db, tenant_id):
        for row in sender.rows[1:]:
            said = {
                (owner, currency): number
                for owner, currency, number in row.content["documents"]
            }
            held: dict[tuple[str, str], int] = {}
            unknown = set()
            for total in _moving(sender, row):
                at = (total.said["owner"], total.said["currency"])
                if total.documents is None:
                    unknown.add(at)
                else:
                    held[at] = held.get(at, 0) + total.documents
            for at in sorted({*said, *held} - unknown):
                if said.get(at, 0) != held.get(at, 0):
                    owner, currency = at
                    found.append(
                        Keyed(
                            f"{row.content['day']} {owner} {currency} documents: "
                            f"sender {said.get(at, 0)}, in its totals "
                            f"{held.get(at, 0)}",
                            date.fromisoformat(row.content["day"]),
                            None,
                            f"{row.content['day']} {owner} {currency} documents "
                            f"{said.get(at, 0) - held.get(at, 0)}",
                        )
                    )
    return tuple(found)


#: Said by whoever connects the senders (``totals_flow``).
ENDED: Final = total_vat.ENDED


def not_booked_yet(db: Session, tenant_id: UUID, last: date) -> list[str]:
    """Each total dated up to ``last`` that has come and is in no entry: still
    queued, or kept as not booked. However recently it came: the comparison of
    figures waits for it, a closing month does not. After a restore of the sender
    also each that asks a person something, for a closed month keeps what it holds."""
    row = ReceivedTotal
    # it imports this module
    from dotmac_accounting.totals_flow import not_readable

    judged: dict[UUID, str] = {}
    for asked in AT_THE_CLOSE:
        judged |= asked(db, tenant_id, last)
    found = [said for said in judged.values() if said]
    # each receipt by itself: a restored sender uses a number twice, and the newer
    # total must not hide the older one
    by_sender: dict[str, list[dict[tuple[str, int], Any]]] = {}
    for receipt in db.scalars(
        select(row)
        .where(row.tenant_id == tenant_id, row.day <= last)
        .order_by(row.received_at)
    ):
        if (
            not receipt.message
            or receipt.replaced_by is not None
            or receipt.counts is False  # a person left it out
            or receipt.id in judged
        ):
            continue
        if why := not_readable(receipt.message):
            found.append(
                f"total {receipt.module} {receipt.currency} #{receipt.number} has come "
                f"and can't be read: {why}"
            )
            continue
        at = (receipt.currency, receipt.number)
        rounds = by_sender.setdefault(receipt.sender, [])
        free = next((held for held in rounds if at not in held), None)
        if free is None:
            rounds.append(free := {})
        free[at] = receipt
    for sender, rounds in sorted(by_sender.items()):
        for held in rounds:
            listed = [(receipt.message, False) for receipt in held.values()]
            for total in _states(db, tenant_id, sender, listed, held).values():
                if total.state != "waiting":
                    continue
                said = (
                    "is still being booked"
                    if total.reason == _NOT_BOOKED
                    else f"is not booked: {total.reason}"
                )
                found.append(f"{total.name} {said}")
    return found + _never_came(db, tenant_id, last)


def _came(
    db: Session, tenant_id: UUID
) -> tuple[set[tuple[str, str, int]], set[tuple[str, str, int]]]:
    """(connection, currency, number) of every total received, and of those of a
    restored sender only the ones told since, for it counts again: its old 57 is not
    the new one."""
    row = ReceivedTotal
    rows = db.execute(
        select(
            row.sender,
            row.currency,
            row.number,
            row.application,
            row.mark,
            row.received_at,
        ).where(row.tenant_id == tenant_id)
    ).all()
    of = {one.sender: one.application for one in rows if one.application}
    marks = {name: present_mark(db, tenant_id, name) for name in set(of.values())}
    since = {
        (one.sender, one.currency, one.number)
        for one in rows
        if not received_before(one, *marks.get(of.get(one.sender), (None, None)))
    }
    return {(one.sender, one.currency, one.number) for one in rows}, since


def _never_came(db: Session, tenant_id: UUID, last: date) -> list[str]:
    """Each total dated up to ``last`` that a control figure names and that was
    never received, or refused and why: a later number can reach the figure's
    highest."""
    figure = ControlFigureReceived
    ever, since = _came(db, tenant_id)
    by_sender: dict[str, list[Any]] = {}
    for held in db.scalars(select(figure).where(figure.tenant_id == tenant_id)):
        by_sender.setdefault(held.sender, []).append(held)
    found: list[str] = []
    gone = total_vat.replaced(db, tenant_id)
    whys = refused_here(db, tenant_id) if by_sender else {}
    for sender, figures in sorted(by_sender.items()):
        if sender in gone:  # its successor holds what it said
            continue
        # every piece that is here names its totals, whole row or not
        present = _present_figures(db, tenant_id, figures)
        application = next(
            (one.application for one in present if one.application), None
        )
        mark = present_mark(db, tenant_id, application) if application else (None, None)
        named = {
            (said["currency"], int(said["number"]), said["owner"])
            for one in present
            # a figure of before a restore, while no newer one is here, names the
            # totals told before it
            for held in (ever if received_before(one, *mark) else since,)
            for said in one.content["totals"]
            if date.fromisoformat(said["day"]) <= last
            and (sender, said["currency"], int(said["number"])) not in held
        }
        for currency, number, owner in sorted(named):
            name = refused_deliveries.total_named(owner, currency, number)
            why = whys.get((sender, name))
            found.append(
                f"{name} was refused: {why}"
                if why
                else f"{name} is named by its control figure and was never received"
            )
    return found


total_vat.STILL_BOOKING.append(not_booked_yet)
total_vat.NEVER_CAME.append(_never_came)


def _missing(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """Absence is a finding: a number left out, a row with a piece missing, no
    row for too long, or totals booked and never a row."""
    latest = _late_before(db, tenant_id)
    found = []
    senders = _senders(db, tenant_id)
    for sender in senders:
        owner = sender.owner
        for number in sorted(set(range(1, sender.last_number + 1)) - sender.numbers):
            found.append(
                MoneyRow(f"{owner} control figure #{number} is missing", None, None)
            )
        for first, here, said, arrived in sender.incomplete:
            if arrived < latest:
                found.append(
                    MoneyRow(
                        f"{owner} control figure #{first}: {here} of {said} pieces",
                        arrived,
                        None,
                    )
                )
        # one whose connection a person retired has stopped, not fallen silent
        if sender.last_at < latest and not total_vat._ended(
            db, tenant_id, sender.sender_id
        ):
            day = sender.rows[-1].content.get("day") if sender.rows else None
            covered = f", which goes up to {day}" if day else ""
            found.append(
                Keyed(
                    f"no {owner} control figure since #{sender.last_number}{covered}",
                    sender.last_at,
                    None,
                    f"{owner} silent",
                )
            )
    if not senders:
        since = db.scalar(
            select(JournalEntry.posted_at)
            .where(
                JournalEntry.tenant_id == tenant_id,
                JournalEntry.source_document_kind == "daily_total",
                JournalEntry.posted_at < latest,
            )
            .order_by(JournalEntry.posted_at)
            .limit(1)
        )
        if since is not None:
            found.append(
                MoneyRow("totals are booked and no control figure came", since, None)
            )
    return tuple(found)


#: What every figure check reads (``_senders``), and the ledger's lines.
_FIGURES: Final = tuple(
    f"{SCHEMA}.{name}"
    for name in (
        "control_figures",
        "journal_entries",
        "refused_bookings",
        "totals_booking_nothing",
        "received_totals",
    )
)
_WITH_LINES: Final = (*_FIGURES, f"{SCHEMA}.posted_ledger_lines")


def _check(
    code: str,
    number: int,
    rows: Any,
    *,
    informs: bool = False,
    tables: tuple[str, ...] = _FIGURES,
) -> MoneyCheck:
    return MoneyCheck(
        f"ledger.figure_{code}",
        number,
        "accounting",
        "accounting.journal.post",
        _SOLVE,
        rows=rows,
        informs=informs,
        tables=tables,
    )


CHECKS: Final = (
    _check("day_differs", 9, _movement),
    _check("receivable_differs", 9, _balance, tables=_WITH_LINES),
    _check("tax_differs", 9, _tax_balance, tables=_WITH_LINES),
    _check("start_difference", 9, _start, informs=True, tables=_WITH_LINES),
    _check("other_entries", 9, _other_entries, informs=True, tables=_WITH_LINES),
    _check("held_back", 9, _held_back, informs=True),
    _check("not_compared", 12, _not_compared, informs=True),
    _check("total_waiting", 12, _waiting, informs=True),
    _check("same_amounts", 12, _same_amounts, informs=True),
    _check("total_not_booked", 12, _not_booked),
    _check("documents_differ", 12, _documents),
    _check("document_without_order", 9, _no_order),
    _check("row_missing", 12, _missing),
    _check("lost_total", 12, _lost_without_content),
    _check("word_against_sender", 12, _words_against),
)
register_money_checks(*CHECKS)

__all__ = [
    "CHECKS",
    "CONTROL_FIGURES",
    "ENDED",
    "LATE_HOURS",
    "note_total",
    "receive",
    "total_fingerprint",
]
