"""What is done to duties and their periods, from their record pages and lists:
a new duty, its rhythm and person, when it is due, whether it is on; a period
done, not applicable or opened again. The calendar's own commands do it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind, role_rights
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, Role
from dotmac_kernel.record_kind import ActionField
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_compliance_reporting import calendar, duty_file, sent
from dotmac_compliance_reporting.models import (
    DutyPeriod,
    ReportingObligation,
    SentFile,
)
from dotmac_compliance_reporting.proofs import proofs
from dotmac_compliance_reporting.service import ComplianceRefused, create_obligation

DO: Final = "compliance_reporting.calendar.do"
MANAGE: Final = "compliance_reporting.calendar.manage"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"compliance_reporting.duty.{key}", default)


#: What a command refuses with, as the word a person reads.
_REFUSALS: Final = {
    said: _word(f"refused.{key}", said)
    for key, said in (
        ("no_duty", "no such duty"),
        ("event", "choose the event it is counted from"),
        (
            "rhythm",
            "a rhythm is monthly, quarterly or yearly, from the first of a month",
        ),
        ("monday", "a weekly duty starts on a Monday"),
        ("person_or_role", "a person or a role, not both"),
        ("proof", "no such proof"),
        ("periods", "periods exist; switch the duty off and set up a new one"),
        ("after_event", "0 to 366 days after the event"),
        ("day_months", "a day of 1 to 31, 0 to 12 months after"),
        ("day_off", "on a day off: unchanged, before or after"),
        ("percentage", "a percentage is not below zero"),
        ("same_day", "there is a rule from that day; choose a later one"),
        ("first", "set its rhythm and when it is due first"),
        ("no_period", "no such period"),
        ("open_only", "only an open period is closed"),
        ("proof_needed", "give the proof"),
        ("why_needed", "say why it does not apply"),
        ("reopen", "reopen a closed period, and say why"),
        ("all_three", "code, jurisdiction and title are required"),
        ("code_taken", "there is a duty with this code"),
        ("all_there", "the usual duties are there"),
    )
}
_NOT_DONE: Final = _word("refused.not_done", "Not done.")
_FILE_REFUSALS: Final = {
    said: _word(f"refused.{key}", said)
    for key, said in (
        ("no_maker", "nothing here makes files"),
        ("source", "choose a published layout you may take out in a file"),
        ("address", "give one e-mail address"),
        ("no_address", "to send by itself it needs a layout and an address"),
        ("no_days", "to send by itself say how many days after the period"),
        ("days", "0 to 366 days after the period"),
        ("no_connection", duty_file.NO_CONNECTION),
        ("proof_sends", "this duty needs proof of filing: a person sends it"),
    )
}
_PROOF_REFUSALS: Final = {
    key: _word(f"refused.proof_{key}", said)
    for key, said in (
        ("by_itself", "this duty sends its file by itself: switch that off first"),
        ("not_sent", "record the file as sent first"),
        ("no_file", "add the proof of filing to what was sent first"),
    )
}
_WORDS: Final = (
    *_REFUSALS.values(),
    *_FILE_REFUSALS.values(),
    *_PROOF_REFUSALS.values(),
    _NOT_DONE,
)


def _refusing(work: Callable[[], object]) -> None:
    try:
        work()
    except ComplianceRefused as refused:
        raise ActionRefused(_REFUSALS.get(str(refused), _NOT_DONE)) from None
    except ValueError:  # the company calendar it names is not there
        raise ActionRefused(_NOT_DONE) from None


def _said(values: Mapping[str, Any], name: str) -> str:
    return str(values.get(name) or "").strip()


def _day(values: Mapping[str, Any], name: str) -> date:
    return date.fromisoformat(_said(values, name))


def _number(values: Mapping[str, Any], name: str) -> int | None:
    said = _said(values, name)
    return int(said) if said else None


def _people(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        role_rights.current_staff(ctx.db, ctx.tenant_id)
        .order_by(Party.display_name)
        .limit(500)
    ).all()
    return [(str(row[0]), row[1]) for row in rows]


def _roles(ctx: ListContext) -> list[tuple[str, str]]:
    slugs = ctx.db.scalars(
        select(Role.slug).where(Role.tenant_id == ctx.tenant_id).order_by(Role.slug)
    )
    return [(slug, slug) for slug in slugs]


def _proofs(ctx: ListContext) -> list[tuple[str, str]]:
    return [(source.code, source.label) for source in proofs()]


def _set_calendar(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    person = _said(values, "person")
    _refusing(
        lambda: calendar.set_calendar(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            duty_id=record_id,
            rhythm=_said(values, "every"),
            starts_on=_day(values, "first_period"),
            responsible_party_id=UUID(person) if person else None,
            responsible_role=_said(values, "role") or None,
            event_word=_said(values, "event") or None,
            proof_code=_said(values, "proof") or None,
        )
    )


def _set_term(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    percent = _said(values, "percent")
    _refusing(
        lambda: calendar.set_term(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            duty_id=record_id,
            applies_from=_day(values, "applies_from"),
            due_day=_number(values, "due_day"),
            months_after=_number(values, "months_after"),
            event_days=_number(values, "event_days"),
            working_days=_said(values, "working_days") == "1",
            day_off=_said(values, "day_off") or "before",
            rate_basis_points=int(Decimal(percent) * 100) if percent else None,
            today=company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)),
        )
    )


def _switch(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refusing(
        lambda: calendar.switch(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            duty_id=record_id,
            on=_said(values, "on") == "yes",
        )
    )


def _set_file(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        duty_file.set_file(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            duty_id=record_id,
            source=_said(values, "source"),
            send_to=_said(values, "address"),
            days=_number(values, "made_after"),
            by_itself=_said(values, "by_itself") == "1",
            today=company_day(ctx.db, ctx.tenant_id, ctx.now),
        )
    except duty_file.FileRefused as refused:
        raise ActionRefused(_FILE_REFUSALS.get(str(refused), _NOT_DONE)) from None


def _sources(ctx: ListContext) -> list[tuple[str, str]]:
    return duty_file.choices(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))


def _choice(name: str, label: str, options: Any, required: bool = False) -> ActionField:
    return ActionField(
        name,
        _word(f"ask.{name}", label),
        kind="select",
        required=required,
        options=options,
    )


def _options(prefix: str, pairs: Mapping[str, str]) -> tuple[Any, ...]:
    return tuple(
        (value, _word(f"{prefix}.{value}", said)) for value, said in pairs.items()
    )


def _numbered(name: str, label: str, decimals: int = 0) -> ActionField:
    return ActionField(
        name,
        _word(f"ask.{name}", label),
        kind="number",
        value_type="decimal" if decimals else "integer",
        decimals=decimals or None,
    )


def _set_proof(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    needed = _said(values, "needed") == "yes"
    duty = ctx.db.scalar(
        select(ReportingObligation)
        .where(
            ReportingObligation.tenant_id == ctx.tenant_id,
            ReportingObligation.id == record_id,
        )
        .with_for_update()
    )
    if duty is None:
        raise ActionRefused(_NOT_DONE)
    if needed and duty.send_by_itself:
        raise ActionRefused(_PROOF_REFUSALS["by_itself"])
    duty.proof_needed = needed
    ctx.db.flush()


DUTY_ACTIONS: Final = (
    record_kind.action(
        "calendar",
        _word("calendar", "Rhythm and person"),
        MANAGE,
        _set_calendar,
        ask=(
            _choice(
                "every",
                "Rhythm",
                _options(
                    "rhythm",
                    {
                        "weekly": "Every week",
                        "monthly": "Every month",
                        "quarterly": "Every quarter",
                        "yearly": "Every year",
                        "event": "Counted from an event",
                    },
                ),
                required=True,
            ),
            ActionField(
                "first_period",
                _word("ask.first_period", "First period begins"),
                kind="date",
                required=True,
            ),
            _choice("event", "Event", _options("event", calendar.EVENT_WORDS)),
            _choice("person", "Responsible", _people),
            _choice("role", "Or a role", _roles),
            _choice("proof", "Ticked by", _proofs),
        ),
        refusals=_WORDS,
    ),
    record_kind.action(
        "term",
        _word("term", "When it is due"),
        MANAGE,
        _set_term,
        ask=(
            ActionField(
                "applies_from",
                _word("ask.applies_from", "For periods from"),
                kind="date",
                required=True,
            ),
            _numbered("due_day", "Day of the month"),
            _numbered("months_after", "Months after the period"),
            _numbered("event_days", "Days after the event or week"),
            ActionField(
                "working_days",
                _word("ask.working_days", "Count working days"),
                kind="checkbox",
            ),
            _choice(
                "day_off",
                "On a day off",
                _options(
                    "day_off",
                    {
                        "before": "Working day before",
                        "after": "Working day after",
                        "unchanged": "Unchanged",
                    },
                ),
                required=True,
            ),
            _numbered("percent", "Percentage, if any", decimals=2),
        ),
        refusals=_WORDS,
    ),
    record_kind.action(
        "file",
        _word("file", "Its file"),
        MANAGE,
        _set_file,
        ask=(
            _choice("source", "Layout (empty: a person adds the file)", _sources),
            ActionField("address", _word("ask.address", "Send to (e-mail)")),
            _numbered("made_after", "Made so many days after the period"),
            ActionField(
                "by_itself",
                _word(
                    "ask.by_itself",
                    "Send by itself, without a look: only a period that ends after "
                    "this is switched on, with no fault or open figure, and never "
                    "several waiting ones at once. A file whose data holds no money "
                    "doesn't wait for the accounting month",
                ),
                kind="checkbox",
            ),
        ),
        refusals=_WORDS,
    ),
    record_kind.action(
        "proof",
        _word("proof", "Proof of filing"),
        MANAGE,
        _set_proof,
        ask=(
            _choice(
                "needed",
                "Needed before a period is done",
                _options("on", {"yes": "On", "no": "Off"}),
                required=True,
            ),
        ),
        refusals=_WORDS,
    ),
    record_kind.action(
        "switch",
        _word("switch", "Switch on or off"),
        MANAGE,
        _switch,
        ask=(
            _choice(
                "on", "To", _options("on", {"yes": "On", "no": "Off"}), required=True
            ),
        ),
        refusals=_WORDS,
    ),
)


def _proof(ctx: ListContext, period_id: UUID, reference: str) -> str:
    """What closes a period: for a duty that needs proof of filing, the
    reference with the day it was recorded as sent, and the proof as a file."""
    found = ctx.db.execute(
        select(ReportingObligation.proof_needed)
        .join(DutyPeriod, DutyPeriod.obligation_id == ReportingObligation.id)
        .where(DutyPeriod.tenant_id == ctx.tenant_id, DutyPeriod.id == period_id)
    ).scalar()
    if not found:
        return reference
    row = ctx.db.scalar(
        select(SentFile)
        .where(
            SentFile.tenant_id == ctx.tenant_id,
            SentFile.period_id == period_id,
            SentFile.status == sent.SENT,
        )
        .order_by(SentFile.number.desc())
        .limit(1)
    )
    if row is None or row.sent_on is None:
        raise ActionRefused(_PROOF_REFUSALS["not_sent"])
    if not sent.proof_added(ctx.db, ctx.tenant_id, row.id):
        raise ActionRefused(_PROOF_REFUSALS["no_file"])
    sent_on = row.sent_on
    return f"sent {sent_on.isoformat()}, reference {reference}"[:500]


def _done(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    proof = _proof(ctx, record_id, _said(values, "evidence"))
    _refusing(
        lambda: calendar.mark_done(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            period_id=record_id,
            proof=proof,
            now=datetime.now(UTC),
        )
    )


def _skip(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refusing(
        lambda: calendar.mark_not_applicable(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            period_id=record_id,
            reason=_said(values, "why"),
            now=datetime.now(UTC),
        )
    )


def _reopen(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refusing(
        lambda: calendar.reopen(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=UUID(ctx.actor_id),
            period_id=record_id,
            reason=_said(values, "why"),
        )
    )


def _new_duty(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    code = _said(values, "short_code")
    if ctx.db.scalar(
        select(ReportingObligation.id).where(
            ReportingObligation.tenant_id == ctx.tenant_id,
            ReportingObligation.code == code,
        )
    ):
        raise ActionRefused(_REFUSALS["there is a duty with this code"])
    made: list[UUID] = []
    _refusing(
        lambda: made.append(
            create_obligation(
                ctx.db,
                tenant_id=ctx.tenant_id,
                code=code,
                title=_said(values, "duty_name"),
                jurisdiction=_said(values, "authority"),
            ).id
        )
    )
    return made[0]


def _suggest(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """The usual duties not there yet; the first of them is opened."""
    ids = select(ReportingObligation.id).where(
        ReportingObligation.tenant_id == ctx.tenant_id
    )
    before = set(ctx.db.scalars(ids))
    _refusing(lambda: calendar.suggest(ctx.db, tenant_id=ctx.tenant_id))
    made = ctx.db.scalars(
        ids.where(ReportingObligation.id.not_in(before)).order_by(
            ReportingObligation.code
        )
    ).first()
    if made is None:
        raise ActionRefused(_REFUSALS["the usual duties are there"])
    return made


def _words(name: str, label: str) -> ActionField:
    return ActionField(name, _word(f"ask.{name}", label), required=True)


def _is_open(record: Mapping[str, Any]) -> bool:
    return record.get("status") == "open"


def _is_closed(record: Mapping[str, Any]) -> bool:
    return not _is_open(record)


DUTY_LIST_ACTIONS: Final = (
    record_kind.action(
        "new",
        _word("new", "New duty"),
        MANAGE,
        _new_duty,
        ask=(
            _words("short_code", "Short code"),
            _words("duty_name", "Name"),
            _words("authority", "Authority"),
        ),
        refusals=_WORDS,
        on="list",
    ),
    record_kind.action(
        "suggest",
        _word("suggest", "Add the usual duties, switched off"),
        MANAGE,
        _suggest,
        refusals=_WORDS,
        on="list",
    ),
)


def _start_file(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    sent.start(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_id=UUID(ctx.actor_id),
        period_id=record_id,
    )


PERIOD_ACTIONS: Final = (
    record_kind.action(
        "send_file",
        _word("send_file", "Prepare what is sent"),
        DO,
        _start_file,
        confirm=_word("send_file.confirm", "Start a file for this period?"),
        refusals=_WORDS,
    ),
    record_kind.action(
        "done",
        _word("done", "Done"),
        DO,
        _done,
        ask=(_words("evidence", "Proof"),),
        applies_to=_is_open,
        refusals=_WORDS,
    ),
    record_kind.action(
        "skip",
        _word("skip", "Does not apply"),
        DO,
        _skip,
        ask=(_words("why", "Why"),),
        applies_to=_is_open,
        refusals=_WORDS,
    ),
    record_kind.action(
        "reopen",
        _word("reopen", "Reopen"),
        MANAGE,
        _reopen,
        ask=(_words("why", "Why"),),
        applies_to=_is_closed,
        refusals=_WORDS,
    ),
)

__all__ = [
    "DO",
    "DUTY_ACTIONS",
    "DUTY_LIST_ACTIONS",
    "MANAGE",
    "PERIOD_ACTIONS",
]
