"""Suggestions for a statement line, matching by a person, and the exact job.

A suggestion never books by itself. The job is off until switched on and takes
only what has the same amount and the same reference, one and one.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import record_type, running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.dataset_query import record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.records import Entry
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_strict,
)
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
)
from dotmac_banking.paid_out import BATCH
from dotmac_banking.private_lines import (
    NO_LIST,
    PRIVATE_READ,
    private_right_of,
    private_rights,
    private_words,
    statement_filter,
)

_DOMAIN: Final = SettingDomain("banking")

EXACT_MATCHING: Final[SettingSpec[bool]] = SettingSpec(
    domain=_DOMAIN,
    key="exact_matching",
    value_type=SettingValueType.boolean,
    default=False,
    label="Match lines with the same amount and reference by itself",
)
WINDOW_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="match_window_days",
    value_type=SettingValueType.integer,
    default=7,
    label="Days around a bank line in which a match is looked for",
)
FILE_CHARGE_PERCENT: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="file_charge_percent",
    value_type=SettingValueType.integer,
    default=1,
    min_value=0,
    max_value=20,
    label="A bank line this many percent above a bank file may be that file",
    description="With the bank's charge inside: booking it then asks why.",
)
register_specs([EXACT_MATCHING, WINDOW_DAYS, FILE_CHARGE_PERCENT])

_SHORT: Final = 8
_LINES_SHOWN: Final = 100


@dataclass(frozen=True, slots=True)
class Candidate:
    id: UUID
    day: Any
    #: What is left of it.
    amount: Decimal
    reference_fits: bool
    same_amount: bool
    days_apart: int
    #: For a private note: its own few words, which name nobody.
    label: str = ""
    #: The source kind of a private note; empty for any other money.
    private: str = ""
    #: The bank file its money was in; empty for any other.
    batch: str = ""

    @property
    def code(self) -> str:
        return self.id.hex[:_SHORT]

    @property
    def why(self) -> str:
        said = []
        if self.same_amount:
            said.append("same amount")
        if self.reference_fits:
            said.append("same reference")
        said.append(f"{self.days_apart} days apart")
        return ", ".join(said)


def _left(db: Session, row: Any) -> Decimal:
    used = db.scalar(
        select(func.coalesce(func.sum(MatchAllocation.amount), 0))
        .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
        .where(
            MatchAllocation.tenant_id == row.tenant_id,
            MatchAllocation.observation_id == row.id,
            MatchDecision.status == "accepted",
        )
    )
    return row.amount - Decimal(used)


def _private_kind(source_ref: str) -> str:
    """``private:salary:...`` is a private note of the source ``salary``."""
    return source_ref.split(":")[1] if source_ref.startswith("private:") else ""


def unreadable(
    found: Sequence[Candidate], can: Callable[[str], bool]
) -> list[Candidate]:
    """The private notes this person may not read: counted and totalled, never
    shown one by one."""
    rights = private_rights()
    return [
        c
        for c in found
        if c.private
        and not (can(NO_LIST) or (c.private in rights and can(rights[c.private])))
    ]


def candidates(db: Session, tenant_id: UUID, line: Any) -> list[Candidate]:
    """Money of the line's account and direction near its day, best first."""
    account_id = db.scalar(
        select(BankStatement.account_id).where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.id == line.statement_id,
        )
    )
    window = timedelta(
        days=int(resolve_strict(db, WINDOW_DAYS, scope=SettingScope.tenant(tenant_id)))
    )
    rows = db.scalars(
        select(CashAccountObservation).where(
            CashAccountObservation.tenant_id == tenant_id,
            CashAccountObservation.account_id == account_id,
            CashAccountObservation.direction == line.direction,
            CashAccountObservation.status == "standing",
            CashAccountObservation.effective_on >= line.transaction_date - window,
            CashAccountObservation.effective_on <= line.transaction_date + window,
        )
    )
    said = f"{line.reference or ''} {line.description}".casefold()
    turned = set(line.turned_down or ())
    found = []
    for row in rows:
        if str(row.id) in turned:
            continue
        amount = _left(db, row)
        if amount <= 0 or amount > line.amount:
            continue
        reference = (row.reference or "").strip().casefold()
        found.append(
            Candidate(
                row.id,
                row.effective_on,
                amount,
                bool(reference) and reference in said,
                amount == line.amount,
                abs((row.effective_on - line.transaction_date).days),
                row.description if row.source_ref.startswith("private:") else "",
                _private_kind(row.source_ref),
                row.evidence_ref if row.evidence_ref.startswith(BATCH) else "",
            )
        )
    return sorted(
        found,
        key=lambda c: (not c.reference_fits, not c.same_amount, c.days_apart, c.code),
    )


def clear_suggestion(line: Any, found: Sequence[Candidate]) -> list[Candidate]:
    """The one answer, or none: one of the whole amount whose reference fits,
    or else all whose reference fits adding up to it, or else all of one bank
    file adding up to it, or else the only one of the whole amount."""
    fitting = [c for c in found if c.reference_fits]
    whole = [c for c in found if c.same_amount]
    both = [c for c in whole if c.reference_fits]
    if len(both) == 1:
        return both
    if both:
        return []
    if len(fitting) > 1 and sum(c.amount for c in fitting) == line.amount:
        return fitting
    files: dict[str, list[Candidate]] = {}
    for one in found:
        if one.batch:
            files.setdefault(one.batch, []).append(one)
    covering = [f for f in files.values() if sum(c.amount for c in f) == line.amount]
    if covering:
        # two answers are none: two files, or one payment of the whole amount too
        others = [c for c in whole if c not in covering[0]]
        return covering[0] if len(covering) == 1 and not others else []
    return whole if len(whole) == 1 else []


def _open_lines(db: Session, tenant_id: UUID, *wanted: Any) -> list[Any]:
    return list(
        db.scalars(
            select(BankStatementLine)
            .where(
                BankStatementLine.tenant_id == tenant_id,
                BankStatementLine.is_matched.is_(False),
                BankStatementLine.check_state.not_in(("doubtful", "double")),
                *wanted,
            )
            .order_by(BankStatementLine.transaction_date, BankStatementLine.line_number)
            .limit(_LINES_SHOWN)
        )
    )


def suggestions_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The statement's open lines with what they may be, and why. Lines the
    reader may not see are left out."""
    from dotmac_banking.commands import rules_for_line

    lines = _open_lines(
        ctx.db,
        ctx.tenant_id,
        BankStatementLine.statement_id == UUID(record_id),
        statement_filter(None),  # type: ignore[arg-type]
    )
    out = []
    #: Private notes the reader may not see, once each: one total for all.
    hidden: dict[UUID, Decimal] = {}
    for line in lines:
        found = candidates(ctx.db, ctx.tenant_id, line)
        unseen = unreadable(found, ctx.can)
        hidden.update((c.id, c.amount) for c in unseen)
        shown = [c for c in found if c not in unseen][:5]
        # a private note's amount is shown here though no list shows it
        record_shown(
            ctx.db,
            TenantScope(ctx.tenant_id),
            Viewer(UUID(str(ctx.actor_id)), ctx.can, ctx.audience),
            "cash_observation",
            [c.id for c in shown if c.private],
        )
        # read by the source's own right: banking writes that down itself
        noted = [str(c.id) for c in shown if c.private and not ctx.can(NO_LIST)]
        if noted:
            write_audit_event(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor_type="user",
                actor_id=ctx.actor_id,
                actor_party_id=UUID(str(ctx.actor_id)),
                action=PRIVATE_READ,
                entity_type=record_type(cast(Any, BankStatement.__table__)),
                entity_id=record_id,
                details={"notes": noted},
            )
        clear = clear_suggestion(line, found)
        said = "; ".join(
            f"[{c.code}] {c.label + ', ' if c.label else ''}{c.amount}, {c.why}"
            for c in shown
        )
        rules = rules_for_line(ctx.db, ctx.tenant_id, line.id)
        if rules:
            names = ", ".join(rule.name for rule in rules)
            said = "; ".join(x for x in (said, f"rule: {names}") if x)
        # "one clear answer" would give away the amount of a note not shown
        badge = "one clear answer" if clear and not set(clear) & set(unseen) else ""
        if not found and len(rules) == 1:
            badge = "a rule fits"
        nothing = "private lines" if unseen else "nothing found"
        if line.turned_down:
            said = "; ".join(
                x for x in (said, f"{len(line.turned_down)} turned down") if x
            )
        out.append(
            Entry(
                str(line.id),
                line.created_at,
                "",
                f"Line {line.line_number}, {line.amount}: {said or nothing}",
                badge=badge,
            )
        )
    if hidden:
        statement = ctx.db.get(BankStatement, UUID(record_id))
        said = private_words(
            len(hidden), sum(hidden.values(), Decimal(0)), statement.currency_code
        )
        out.append(Entry("private", statement.created_at, "", said))
    return out[offset : offset + limit]


def match_line(ctx: ListContext, line_id: UUID, codes: str = "") -> None:
    """A person's match: the one clear suggestion, or the codes they typed."""
    from dotmac_banking.commands import accept_match
    from dotmac_banking.contracts import MatchInput

    line = ctx.db.scalar(
        select(BankStatementLine).where(
            BankStatementLine.tenant_id == ctx.tenant_id,
            BankStatementLine.id == line_id,
        )
    )
    if line is None:
        raise ConflictError("The line is not there.", code="blocked")
    chosen = _chosen(ctx, line, codes, "matches")
    _accept(ctx, line, chosen, accept_match, MatchInput)


def _chosen(ctx: ListContext, line: Any, codes: str, does: str) -> list[Candidate]:
    """The suggestions the typed codes name, or the one clear answer."""
    if line.is_matched:
        raise ConflictError("This line is matched already.", code="blocked")
    found = candidates(ctx.db, ctx.tenant_id, line)
    wanted = [w.strip().casefold() for w in codes.replace(";", ",").split(",")]
    wanted = [w for w in wanted if w]
    if wanted:
        chosen = [c for c in found if c.code in wanted]
        if len(chosen) != len(set(wanted)):
            raise BadRequestError("One of these codes is not suggested for the line.")
    else:
        if not found:
            raise ConflictError("Nothing is suggested for this line.", code="blocked")
        chosen = clear_suggestion(line, found)
        if not chosen:
            raise ConflictError(
                "There is no single clear answer: type the codes.", code="blocked"
            )
    if unreadable(chosen, ctx.can):  # booking it would say what it is
        raise ConflictError(
            f"Somebody who may read private lines {does} this one.", code="blocked"
        )
    return chosen


def turn_down_line(ctx: ListContext, line_id: UUID, codes: str = "") -> None:
    """A person's "it is not that": not suggested for this line again."""
    from dotmac_banking.commands import turn_down_suggestions

    line = ctx.db.scalar(
        select(BankStatementLine).where(
            BankStatementLine.tenant_id == ctx.tenant_id,
            BankStatementLine.id == line_id,
        )
    )
    if line is None:
        raise ConflictError("The line is not there.", code="blocked")
    chosen = tuple(c.id for c in _chosen(ctx, line, codes, "turns down"))
    again = "+".join(sorted(str(one) for one in chosen))
    turn_down_suggestions(
        ctx,
        line_id,
        chosen,
        key=Key("form", f"{ctx.key or 'once'}:turn_down:{line_id}:{again}"[:200]),
    )


def _matched_before(ctx: ListContext, line: Any) -> int:
    """A line undone and matched again is a new act."""
    return ctx.db.scalar(
        select(func.count())
        .select_from(MatchDecision)
        .where(
            MatchDecision.tenant_id == ctx.tenant_id,
            MatchDecision.statement_line_id == line.id,
        )
    )


def _accept(
    ctx: ListContext,
    line: Any,
    chosen: Sequence[Candidate],
    accept_match: Any,
    MatchInput: Any,
) -> None:
    held_in = currency(
        ctx.db.execute(
            select(BankStatement.currency_code).where(
                BankStatement.tenant_id == ctx.tenant_id,
                BankStatement.id == line.statement_id,
            )
        ).scalar_one()
    )
    before = _matched_before(ctx, line)
    once = f"match:{line.id}:{before}"
    accept_match(
        ctx,
        MatchInput(line.id, tuple((c.id, Money(c.amount, held_in)) for c in chosen)),
        key=Key("job", once)
        if ctx.actor is None
        else Key("form", f"{ctx.key or 'once'}:{once}"),
    )


def match_exact(ctx: ListContext) -> tuple[int, int]:
    """(matched, refused). Same amount and same reference, exactly one."""
    from dotmac_banking.commands import accept_match
    from dotmac_banking.contracts import MatchInput

    matched = refused = 0
    for line in _open_lines(
        ctx.db,
        ctx.tenant_id,
        statement_filter(None),  # type: ignore[arg-type]
    ):
        if private_right_of(ctx, line.id):
            continue
        reference = (line.reference or "").strip().casefold()
        if not reference:
            continue
        exact = [
            c
            for c in candidates(ctx.db, ctx.tenant_id, line)
            if c.same_amount
            and reference
            == (ctx.db.get(CashAccountObservation, c.id).reference or "")
            .strip()
            .casefold()
        ]
        if len(exact) != 1:
            continue
        step = ctx.db.begin_nested()
        try:
            _accept(ctx, line, exact, accept_match, MatchInput)
        except (ConflictError, BadRequestError):
            step.rollback()
            refused += 1
        else:
            step.commit()
            matched += 1
    return matched, refused


def exact_matching_job(session: Session, scope: Any, run_context: Any) -> Any:
    """Matching only, where switched on: a job books nothing."""
    import sys

    matched = refused = 0
    tenant = SettingScope.tenant(scope.tenant_id)
    ctx = ListContext(
        session,
        scope.tenant_id,
        None,
        running_job() or "",
        datetime.now(UTC),
        audience=STAFF,
    )
    if resolve_strict(session, EXACT_MATCHING, scope=tenant):
        matched, refused = match_exact(ctx)
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(
        detail=f"matched {matched}",
        counters={"matched": matched, "refused": refused},
    )


__all__ = [
    "EXACT_MATCHING",
    "WINDOW_DAYS",
    "Candidate",
    "candidates",
    "clear_suggestion",
    "exact_matching_job",
    "match_exact",
    "match_line",
    "suggestions_section",
    "turn_down_line",
]
