"""What another system charged, said from a file: the link of subscriptions and
imports. It runs only while handing over is on. Rows with one reference are one
service's handover; a row that names a line says that line apart. The whole file
is saved or nothing of it. It says who charges services there are, and never
makes one.

A second kind, for a company that moves in, makes the running services
themselves (`running`): same switch, only while charging was never switched
on."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_imports.contracts import FieldSet, FieldSpec, ImportIssue, RowRejected
from dotmac_imports.kinds import KINDS_POINT, ImportKind, ImportRecord, KindContext
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select

from dotmac_subscriptions import running
from dotmac_subscriptions.definitions import (
    ACTIVATE,
    OPENING_RIGHT,
    PLAN_PRICE,
    SAY_CHARGED_RIGHT,
    WRITE,
)
from dotmac_subscriptions.handover import (
    Day,
    Said,
    by_reference,
    digest,
    plan,
    said_from,
    say,
    take_turn,
)
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.settings import HANDOVER_ALLOWED

#: Sorts before every id.
_TURN = "!turn"


def _given(row: Any, name: str) -> str:
    return str(row.get(name, "") or "").strip()


def _contract(context: KindContext, record: ImportRecord) -> Any:
    """By its service number, else by its record id."""
    named = _given(record.first, "service")
    query = select(SubscriptionContract).where(
        SubscriptionContract.tenant_id == context.tenant_id
    )
    found = context.db.scalars(
        query.where(SubscriptionContract.service_number == named)
    ).one_or_none()
    if found is None:
        try:
            wanted = UUID(named)
        except ValueError:
            return None
        found = context.db.scalars(
            query.where(SubscriptionContract.id == wanted)
        ).one_or_none()
    return found


def _said(record: ImportRecord) -> Said:
    """The row without a line says every line; a row with one says that line."""
    plain = [row for row in record.rows if not _given(row, "line")]
    head = plain[0] if plain else record.first
    said = said_from({name: _given(head, name) for name in head} | {"line": ""})
    if not plain:
        said = replace(said, day=None)
    lines: dict[UUID, Day] = {}
    for row in record.rows:
        if not _given(row, "line"):
            continue
        apart = said_from({name: _given(row, name) for name in row})
        lines.update(apart.lines)
    return replace(said, lines=lines)


def _context(context: KindContext) -> ListContext:
    party = context.db.get(Party, context.actor_id)
    if party is None:
        raise RowRejected("not_available", "Not available")
    return ListContext(
        context.db,
        context.tenant_id,
        party,
        str(party.id),
        datetime.now(UTC),
        audience=STAFF,
    )


def _check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    contract = _contract(context, record)
    if contract is None:
        return [ImportIssue("service", "No such subscription")]
    said = _said(record)
    if sum(not _given(row, "line") for row in record.rows) > 1:
        return [ImportIssue("reference", "One reference, two services or days")]
    if any(
        _given(row, "service") != _given(record.first, "service") for row in record.rows
    ):
        return [ImportIssue("service", "One reference says one service")]
    # neither is read otherwise: the other rows' day would stand for that line
    named = [_given(row, "line") for row in record.rows if _given(row, "line")]
    if any(_given(row, "line") and not _given(row, "last_day") for row in record.rows):
        return [ImportIssue("last_day", "A row that names a line says its last day")]
    if len(named) != len(set(named)):
        return [ImportIssue("line", "One reference names a line twice")]
    used = by_reference(context.db, context.tenant_id, said.reference)
    if used is not None:
        if used.digest == digest(contract.id, said):
            return []
        return [ImportIssue("reference", "This reference said something else")]
    found = plan(_context(context), contract, said)
    words = [word.default for word in found.problems] + found.waiting
    return [ImportIssue("service", word) for word in words]


def _identity(record: ImportRecord) -> str | None:
    reference = _given(record.first, "reference")
    return f"handover:{reference}" if reference else None


def _exists(context: KindContext, record: ImportRecord) -> bool:
    """The same reference saying the same: nothing is done twice."""
    contract = _contract(context, record)
    used = by_reference(
        context.db, context.tenant_id, _given(record.first, "reference")
    )
    return (
        contract is not None
        and used is not None
        and used.digest == digest(contract.id, _said(record))
    )


def _locks(context: KindContext, records: Sequence[ImportRecord]) -> Sequence[str]:
    found = (_contract(context, record) for record in records)
    # the organisation's turn first: the engine takes the names in order
    return [_TURN, *sorted({str(one.id) for one in found if one is not None})]


def _acquire(context: KindContext, name: str) -> None:
    if name == _TURN:
        take_turn(context.db, context.tenant_id)
        return
    context.db.execute(
        select(SubscriptionContract.id)
        .where(
            SubscriptionContract.tenant_id == context.tenant_id,
            SubscriptionContract.id == UUID(name),
        )
        .with_for_update()
    )


def _write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    contract = _contract(context, record)
    if contract is None:
        raise RowRejected("not_available", "Not available")
    said = _said(record)
    try:
        say(_context(context), contract.id, said)
    except ActionRefused as refused:
        said_word = refused.word.default if refused.word else refused.reason
        raise RowRejected("refused", said_word) from None
    return {"reference": said.reference}


def _field(name: str, label: str, **more: Any) -> FieldSpec:
    return FieldSpec(name, label=label, **more)


def _choice(name: str, label: str, *choices: str) -> FieldSpec:
    return FieldSpec(
        name, label=label, value_type="choice", choices=choices, state=False
    )


HANDOVER_KIND: Final = ImportKind(
    code="subscriptions.handovers",
    name="What another system charged",
    makes=("subscription",),
    permission=SAY_CHARGED_RIGHT,
    money=True,
    fields=FieldSet(
        (
            _field("reference", "Their reference", required=True, keeps_text=True),
            _field("service", "Service number", required=True, keeps_text=True),
            _choice("answer", "Who charged it", "last_day", "nothing", "elsewhere"),
            _field("last_day", "Last day charged elsewhere", value_type="date"),
            _field(
                "periods_used",
                "Discount periods charged elsewhere",
                value_type="integer",
            ),
            _field("line", "Line, when said apart", keeps_text=True),
            _choice("one_time", "One-time price", "elsewhere", "here"),
            _field("usage_day", "Last day of extra use charged", value_type="date"),
            _choice("pause_included", "Running pause in that day", "yes", "no"),
            _choice("gap", "Days nobody charged", "ask"),
            _choice("use_gap", "Extra use nobody charges", "nobody"),
            _field("why", "Why, and how it was seen", required=True),
        )
    ),
    check=_check,
    write=_write,
    identity=_identity,
    exists=_exists,
    record_key=("reference",),
    locks=_locks,
    acquire=_acquire,
)


def _moved(record: ImportRecord) -> running.Service:
    values = {name: _given(record.first, name) for name in record.first}
    return running.read(values)


def _moved_check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    if len(record.rows) > 1:
        return [ImportIssue("reference", "This number is in the file more than once")]
    ctx = _context(context)
    try:
        said = _moved(record)
        found = running.existing(ctx, said.reference)
        if found is not None:
            if running.differs(ctx, found, said):
                return [ImportIssue("reference", "Loaded before, saying otherwise")]
            return []
        running.tried(ctx, said)
    except running.Refused as refused:
        return [ImportIssue("reference", str(refused)[:400])]
    return []


def _moved_tells(context: KindContext, record: ImportRecord) -> str:
    ctx = _context(context)
    try:
        return running.tried(ctx, _moved(record))
    except running.Refused as refused:
        return str(refused)[:400]


def _moved_identity(record: ImportRecord) -> str | None:
    reference = _given(record.first, "reference")
    return f"moved:{reference}" if reference else None


def _moved_exists(context: KindContext, record: ImportRecord) -> bool:
    ctx = _context(context)
    reference = _given(record.first, "reference")
    return running.existing(ctx, reference) is not None


def _moved_write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    ctx = _context(context)
    try:
        record_id, _, _ = running.bring_in(ctx, _moved(record))
    except running.Refused as refused:
        raise RowRejected("refused", str(refused)[:400]) from None
    return {"id": str(record_id)}


def _turn(context: KindContext, records: Sequence[ImportRecord]) -> Sequence[str]:
    return [_TURN]


RUNNING_KIND: Final = ImportKind(
    code="subscriptions.running",
    name="Running services (moving in)",
    # loading asks the opening right, the right to start a service, and the
    # right to set the price it keeps
    permission=OPENING_RIGHT,
    also=(ACTIVATE, PLAN_PRICE, WRITE),
    money=True,
    # none said: starting a service also makes the customer's service, so every
    # scheduled rule is named; one on subscriptions is refused in `running`
    fields=FieldSet(
        (
            _field("reference", "Their reference", required=True, keeps_text=True),
            _field("account_number", "Customer number", required=True, keeps_text=True),
            _field("plan", "Plan code", required=True, keeps_text=True),
            _field(
                "price",
                "Price",
                value_type="decimal",
                currency_field="currency",
                required=True,
            ),
            # empty means yes: an agreed price never moves with the plan's
            _field(
                "price_agreed",
                "Price was agreed",
                value_type="boolean",
                state=False,
            ),
            _field("currency", "Currency", required=True),
            _field("tax_category", "VAT category", required=True, keeps_text=True),
            _field(
                "includes_tax",
                "Price includes VAT",
                value_type="boolean",
                state=False,
                required=True,
            ),
            _field("invoice_every", "Invoice every", keeps_text=True),
            _choice("billed", "Billed", "advance", "arrears"),
            _field("running_since", "Running since", value_type="date", required=True),
            _field(
                "billed_until",
                "First day not billed",
                value_type="date",
                required=True,
            ),
            _field(
                "paid_until", "First day not paid", value_type="date", required=True
            ),
            FieldSpec(
                "state",
                label="On or paused",
                value_type="choice",
                choices=(running.ON, running.PAUSED),
                state=True,
                starts=(running.ON, running.PAUSED),
                required=True,
            ),
            _field("description", "Description"),
        )
    ),
    check=_moved_check,
    write=_moved_write,
    tells=_moved_tells,
    identity=_moved_identity,
    exists=_moved_exists,
    record_key=("reference",),
    locks=_turn,
    acquire=_acquire,
)

module = ModuleManifest(
    code="subscriptions_handover_file",
    version="0.1.0",
    joins=("imports", "subscriptions"),
    effects=("moves_money",),
    # off until a person turns handing over on
    switch=HANDOVER_ALLOWED,
    contributions=(
        Contribution(KINDS_POINT, HANDOVER_KIND),
        Contribution(KINDS_POINT, RUNNING_KIND),
    ),
)

__all__ = ["HANDOVER_KIND", "RUNNING_KIND", "module"]
