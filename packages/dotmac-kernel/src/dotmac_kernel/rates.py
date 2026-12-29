"""The company's exchange rate of a day, for a road that books in another
currency.

A road asks `document_rate` with the document's day and keeps what it gets on
the document; a rate is never looked up again for a document that has one.
Whoever holds the rate book's right may give another, with a reason. The kernel
holds no rates: the module that does binds a `RateBook`, once per process.
Without one a person gives the rate, as before."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import is_absent
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import DEFAULT_ROUNDING

#: As the ledger keeps a rate.
_STEP: Final = Decimal("0.0000000001")


@dataclass(frozen=True, slots=True)
class DayRate:
    #: Units of the company's currency for one of the other.
    rate: Decimal
    #: The day the rate is of, which may be before the day asked for.
    day: date
    source: str


@dataclass(frozen=True, slots=True)
class RateBook:
    #: ``(db, tenant_id, currency, to, day)``; refuses with `ConflictError`, in
    #: words for the person, where no rate may be used.
    ask: Callable[[Session, UUID, str, str, date], DayRate]
    #: The permission to give another rate than the company's.
    right: str
    #: The module that holds the rates. While it is switched off a foreign
    #: amount is refused, so that nobody gives a rate without ``right``.
    module: str = ""


_BOOK: list[RateBook] = []


def bind_rate_book(book: RateBook | None) -> None:
    _BOOK[:] = [] if book is None else [book]


def _refuse_switched_off() -> None:
    if is_absent(_BOOK[0].module):
        said = "Exchange rates are switched off."
        raise ConflictError(said, code="switched_off", refusal=said)


def day_rate(
    db: Session, tenant_id: UUID, currency: str, day: date, *, to: str = ""
) -> DayRate | None:
    """None for the company's own currency, and where no rate book is bound.
    Refuses where there is a book and it has no rate that may be used."""
    if not _BOOK:
        return None
    to = to or company_currency(db, tenant_id)
    if currency == to:
        return None
    _refuse_switched_off()
    found = _BOOK[0].ask(db, tenant_id, currency, to, day)
    return DayRate(
        found.rate.quantize(_STEP, rounding=DEFAULT_ROUNDING), found.day, found.source
    )


def _may(db: Session, tenant_id: UUID, actor_id: str, right: str) -> bool:
    from dotmac_kernel.audit_record import signed_in_person
    from dotmac_kernel.deps import authorize_party
    from dotmac_kernel.models import Party, Tenant

    person = signed_in_person(db)
    if person is None or str(person.id) != actor_id:
        try:
            person = db.get(Party, UUID(actor_id))
        except ValueError:
            return False
    tenant = db.get(Tenant, tenant_id)
    if person is None or tenant is None:
        return False
    return authorize_party(db, tenant=tenant, party=person, code=right)


def document_rate(
    db: Session,
    tenant_id: UUID,
    currency: str,
    day: date,
    *,
    actor_id: str,
    document: tuple[str, UUID],
    given: Decimal | None = None,
    reason: str = "",
    to: str = "",
) -> Decimal | None:
    """The rate a document of ``day`` is kept at: ``given``, or the company's
    of that day when nothing is given. None for the company's own currency.
    What was used, and why it differs, is written to the document's history.
    ``document`` is (record kind, id)."""
    if not _BOOK:
        return given  # no rate module here: as the person said
    to = to or company_currency(db, tenant_id)
    if currency == to:
        if given is not None and given != 1:
            raise ConflictError(f"{currency} takes no rate.", code="blocked")
        return None
    # Before anything that would take a given rate.
    _refuse_switched_off()
    found: DayRate | None = None
    refused: ConflictError | None = None
    try:
        found = day_rate(db, tenant_id, currency, day, to=to)
    except ConflictError as exc:
        refused = exc
    if given is None:
        if found is None:
            assert refused is not None
            raise refused
        rate = found.rate
    else:
        rate = given
        if found is None or rate != found.rate:
            if not _may(db, tenant_id, actor_id, _BOOK[0].right):
                raise ConflictError(
                    "You may not give another rate than the company's. An "
                    "administrator can, or whoever is given the right to enter "
                    "exchange rates.",
                    code="blocked",
                )
            if not reason.strip():
                raise ConflictError("Say why you give another rate.", code="blocked")
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action="rate.used",
        entity_type=document[0],
        entity_id=str(document[1]),
        details={
            "currency": currency,
            "to": to,
            "day": day.isoformat(),
            "rate": str(rate),
            "company_rate": None if found is None else str(found.rate),
            "company_rate_day": None if found is None else found.day.isoformat(),
            "reason": reason.strip(),
        },
    )
    return rate


__all__ = ["DayRate", "RateBook", "bind_rate_book", "day_rate", "document_rate"]
