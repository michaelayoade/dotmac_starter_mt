"""The buttons for billing's papers.

Declared with the record; offered only where the application composes
``papers.module_with_papers``, which says here what each one does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET
from dotmac_kernel.record_kind import action
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_value
from dotmac_kernel.web_surfaces import LocalizedText

#: The files a record can be taken as, by its kind; empty without the papers.
COPIES: Final[dict[str, Callable[[ListContext, UUID], Any]]] = {}


#: The same, for the days somebody chooses: ``(ctx, record_id, first, last)``.
PERIODS: Final[dict[str, Callable[[ListContext, UUID, date, date], Any]]] = {}


def period_of(record: str) -> Callable[[ListContext, UUID, Mapping[str, Any]], Any]:
    def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> Any:
        if record not in PERIODS:
            raise ActionRefused(NO_FILES)
        try:
            first, last = (
                date.fromisoformat(str(values[name]))
                for name in ("first_day", "last_day")
            )
        except (KeyError, ValueError):
            raise ActionRefused(WRONG_DAYS) from None
        return PERIODS[record](ctx, record_id, first, last)

    return make


def copy_of(record: str) -> Callable[[ListContext, UUID], Any]:
    def make(ctx: ListContext, record_id: UUID) -> Any:
        if record not in COPIES:
            raise ActionRefused(NO_FILES)
        return COPIES[record](ctx, record_id)

    return make


#: A customer downloads their own statement of the last months.
PORTAL_STATEMENTS: SettingSpec[bool] = SettingSpec(
    domain=SettingDomain("billing"),
    key="portal_statements",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Customers download their own statement in the portal",
)
PORTAL_STATEMENT_MONTHS: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("billing"),
    key="portal_statement_months",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=1,
    max_value=60,
    label="Months in the statement a customer downloads",
)
PORTAL_STATEMENT_MOST: SettingSpec[int] = SettingSpec(
    domain=SettingDomain("billing"),
    key="portal_statement_most_months",
    value_type=SettingValueType("integer"),
    default=12,
    min_value=1,
    max_value=60,
    label="Most months in a statement for days a customer chooses",
)
register_specs([PORTAL_STATEMENTS, PORTAL_STATEMENT_MONTHS, PORTAL_STATEMENT_MOST])


def statements_open(ctx: ListContext) -> bool:
    """Switched on, and the papers are composed."""
    spec = PORTAL_STATEMENTS
    return (
        "statement" in COPIES
        and resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id)
        is True
    )


#: What a button comes to, shown before the press, by "record.button".
WORKS: Final[dict[str, Callable[[ListContext, UUID], Any]]] = {}

#: What a button locks before the record's own row.
FIRST: Final[dict[str, Callable[[ListContext, str], None]]] = {}

#: What each button does, by "record.button"; empty without the papers.
PAPERS: Final[dict[str, Callable[[ListContext, UUID, Mapping[str, Any]], None]]] = {}


#: ``(make, withdraw, can_pay)`` of an invoice's pay link, said by the module
#: that asks providers for money; without it the buttons are not offered.
PAY_LINK: Final[
    list[tuple[Callable[..., str], Callable[..., None], Callable[..., bool]]]
] = []
#: ``(db, tenant_id, invoice_id) -> (number, the customer's own addresses)``,
#: said by the papers.
INVOICE_FACTS: Final[list[Callable[..., tuple[str, frozenset[str]]]]] = []


def bind_pay_link(
    make: Callable[..., str],
    withdraw: Callable[..., None],
    can_pay: Callable[..., bool],
) -> None:
    """Who makes and withdraws the link an invoice is paid by, and
    ``can_pay(db, tenant_id)``: whether a payment could be made now, asked by
    reading only."""
    PAY_LINK[:] = [(make, withdraw, can_pay)]


def invoice_facts(
    db: Any, tenant_id: UUID, invoice_id: UUID
) -> tuple[str, frozenset[str]] | None:
    """An invoice's number and the addresses its customer is reached at; None
    where the papers aren't composed."""
    if not INVOICE_FACTS:
        return None
    return INVOICE_FACTS[0](db, tenant_id, invoice_id)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.papers.{code}", english)


NO_FILES: Final = _word("files", "Files are not set up for billing papers")
NO_PERSON: Final = _word(
    "recipient", "The customer names nobody to send to, or has no e-mail address"
)
NOT_MADE: Final = _word("not_made", "The PDF could not be made")
BOUNCED: Final = _word(
    "bounced",
    "Nothing of this payment is left: it did not come in, or was given back."
    " It has no receipt",
)
WRONG_DAYS: Final = _word("wrong_days", "The last day is before the first")
AFTER_TODAY: Final = _word("after_today", "The last day is after today")
TOO_MANY_MONTHS: Final = _word("too_many", "That is more months than one file holds")
NO_PAYING: Final = _word(
    "no_paying", "There is nothing to pay here, or no payment provider is connected"
)
NO_ADDRESS: Final = ADDRESS_NOT_SET
VOIDED: Final = _word("voided", "This invoice is void")
PART_OF_ANOTHERS: Final = _word(
    "part", "This was passed on by another account: the receipt is theirs"
)
#: Said without naming whose it was.
BEFORE_GIVEN: Final = _word(
    "before_given",
    "This payment is from before the account was given to this customer: no "
    "receipt is sent for it. 'Make receipt' names whoever held the account "
    "then, where a name was kept",
)
_NOT_NOW: Final = _word("not_now", "There is no paper for this record")


def button(
    code: str,
    paper: str,
    label: str,
    *,
    confirm: str,
    ask: Sequence[ActionField] = (),
    applies_to: Callable[[Mapping[str, Any]], bool] | None = None,
    shows_first: bool = False,
    first: bool = False,
    right: str = "billing.invoice.issue",
    when: Callable[[], bool] | None = None,
    bulk: bool = False,
) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        PAPERS[paper](ctx, record_id, values)

    def worked(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Any:
        return WORKS[paper](ctx, UUID(str(record_id)))

    def held(ctx: ListContext, record_id: str) -> None:
        if paper in FIRST:
            FIRST[paper](ctx, record_id)

    name = paper.replace(".", "_")
    return action(
        code,
        _word(name, label),
        right,
        run,
        ask=ask,
        applies_to=applies_to,
        unavailable=_NOT_NOW,
        refusals=(
            NO_FILES,
            NO_PERSON,
            NOT_MADE,
            WRONG_DAYS,
            AFTER_TODAY,
            TOO_MANY_MONTHS,
            NO_PAYING,
            NO_ADDRESS,
            VOIDED,
            PART_OF_ANOTHERS,
            BEFORE_GIVEN,
        ),
        confirm=_word(f"{name}.confirm", confirm),
        when=lambda _ctx: paper in PAPERS and (when is None or when()),
        works_out=worked if shows_first else None,
        bulk=bulk,
        first=held if first else None,
    )


__all__ = [
    "BEFORE_GIVEN",
    "COPIES",
    "FIRST",
    "INVOICE_FACTS",
    "NOT_MADE",
    "NO_ADDRESS",
    "NO_FILES",
    "NO_PAYING",
    "NO_PERSON",
    "PAPERS",
    "PART_OF_ANOTHERS",
    "PAY_LINK",
    "PERIODS",
    "VOIDED",
    "bind_pay_link",
    "invoice_facts",
    "WORKS",
    "WRONG_DAYS",
    "button",
    "copy_of",
    "period_of",
]
