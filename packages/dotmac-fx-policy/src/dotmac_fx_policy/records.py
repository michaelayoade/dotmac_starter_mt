"""What a person sees and enters: rates by hand and by import, and where each
came from. A rate is never changed or removed: a correction is a new rate for
the same day, and the later one is used. What was already booked keeps the rate
it was booked with."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.datasets import Use
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    currency,
    existing,
    kept,
    kind,
    link,
    moment,
    none,
    quantity,
    reference,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_fx_policy import rates
from dotmac_fx_policy.contracts import Conflict
from dotmac_fx_policy.models import FXRateObservation, FXRateSource

READ: Final = "fx_policy.rate.read"
CHANGE: Final = "fx_policy.rate.change"
SOURCE_READ: Final = "fx_policy.source.read"
SOURCE_CHANGE: Final = "fx_policy.source.change"

_SHOWN = Use.LIST | Use.FILE

existing(
    FXRateSource,
    kind(
        "rate_source",
        "Rate source",
        read=SOURCE_READ,
        change=SOURCE_CHANGE,
        lifecycle=none("registered once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="active",
    ),
    name=text("Source", 100, uses=_SHOWN),
)

existing(
    FXRateObservation,
    kind(
        "exchange_rate",
        "Exchange rate",
        read=READ,
        change=CHANGE,
        lifecycle=none("recorded and never changed"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="base_currency",
        ends=kept("A rate that was observed and may have been used."),
    ),
    forms=True,
    base_currency=currency("From", uses=_SHOWN | Use.FORM | Use.FILTER),
    quote_currency=currency("To", uses=_SHOWN | Use.FORM | Use.FILTER),
    rate=quantity("Rate", uses=_SHOWN | Use.FORM),
    effective_at=moment("Rate of", uses=_SHOWN | Use.FILTER),
    observed_at=moment("Recorded", uses=_SHOWN),
    source_id=link("rate_source", "Source", uses=_SHOWN | Use.FILTER),
    # optional: a rate stands without party, which offers the person's name
    recorded_by_id=reference(
        "Recorded by",
        why="who entered it; a fetched rate has nobody",
        of="party.party",
        uses=_SHOWN,
    ),
)

_DAY = ActionField(
    "rate_day", T("fx_policy.field.rate_day", "Day"), "date", required=True
)


def _record(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        day = date.fromisoformat(str(values["rate_day"]))
    except ValueError:
        raise ConflictError("Say the day.", code="blocked") from None
    if day > company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)):
        raise ConflictError("A rate is not entered ahead of its day.", code="blocked")
    try:
        row = rates.keep(
            ctx.db,
            tenant_id=ctx.tenant_id,
            base=str(values["base_currency"]),
            quote=str(values["quote_currency"]),
            rate=values["rate"],
            day=day,
            source_code=rates.MANUAL,
            reference=f"manual:{record_id}",
            recorded_by=UUID(ctx.actor_id),
        )
    except Conflict as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    except (ValueError, ArithmeticError) as exc:
        raise ConflictError("Check what was entered.", code="blocked") from exc
    return row.id


RATE_SOURCE: Final = resource(FXRateSource, changes=False)
RATE: Final = resource(FXRateObservation, create=_record, changes=False, ask=(_DAY,))
