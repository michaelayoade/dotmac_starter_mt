"""The provider's service types, kept per connection and chosen from a list.

A wrong number sends money to another agency, and the provider names no
receiver for one. So a number counts only once somebody who may manage the list
has said what they compared it with, and only while what they confirmed
(connection, live or demo, biller and number) is what would be sent now.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import partial
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from sqlalchemy import select

from dotmac_payments.models import PaymentServiceType
from dotmac_payments.references_provider import (
    NO_CONNECTION,
    provider,
    provider_or_none,
)

_MONEY = {True: "live", False: "demo"}
_FIELDS = ("biller", "name", "number", "pays")


def _connection(ctx: ListContext) -> tuple[UUID, bool]:
    found = provider().connection(ctx.db, ctx.tenant_id)
    if found is None:
        raise ConflictError(NO_CONNECTION, code="blocked")
    connection_id, live = found
    if live is None:  # never guessed: a demo number sends nothing, or elsewhere
        raise ConflictError(
            "The connection doesn't say whether it is live or a demo. Say so on "
            "the connection first.",
            code="blocked",
        )
    return connection_id, live


def _as_sent(row: PaymentServiceType, connection: tuple[UUID, bool]) -> str:
    """What would be sent now, to compare with what was confirmed."""
    connection_id, live = connection
    return json.dumps([str(connection_id), _MONEY[live], row.biller, row.number])


def _complete(said: Mapping[str, str]) -> None:
    if not (said["biller"] and said["name"] and said["number"]):
        raise BadRequestError("Say the biller, the name and the service type id.")


def _listed(ctx: ListContext, connection_id: UUID, number: str) -> bool:
    return (
        ctx.db.scalar(
            select(PaymentServiceType.id).where(
                PaymentServiceType.tenant_id == ctx.tenant_id,
                PaymentServiceType.connection_id == connection_id,
                PaymentServiceType.number == number,
                PaymentServiceType.status == "active",
            )
        )
        is not None
    )


def _locked(ctx: ListContext, record_id: Any) -> PaymentServiceType:
    row = ctx.db.scalar(
        select(PaymentServiceType)
        .where(
            PaymentServiceType.tenant_id == ctx.tenant_id,
            PaymentServiceType.id == UUID(str(record_id)),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFoundError("There is no such service type.")
    return row


def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = ctx.db.get(PaymentServiceType, record_id)
    if held is not None and held.tenant_id == ctx.tenant_id:
        return record_id  # the same press again
    connection_id, live = _connection(ctx)
    said = {name: str(values.get(name) or "").strip() for name in _FIELDS}
    _complete(said)
    if _listed(ctx, connection_id, said["number"]):
        raise ConflictError("That service type is already listed.", code="blocked")
    ctx.db.add(
        PaymentServiceType(
            id=record_id,
            tenant_id=ctx.tenant_id,
            connection_id=connection_id,
            money=_MONEY[live],
            biller=said["biller"],
            name=said["name"],
            number=said["number"],
            pays=said["pays"] or None,
            status="active",
        )
    )
    ctx.db.flush()
    return record_id


def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _locked(ctx, record_id)
    if row.status != "active":
        raise ConflictError("It is stopped.", code="blocked")
    said = {
        name: str(values.get(name, getattr(row, name)) or "").strip()
        for name in _FIELDS
    }
    _complete(said)
    if said["number"] != row.number and _listed(ctx, row.connection_id, said["number"]):
        raise ConflictError("That service type is already listed.", code="blocked")
    if (said["biller"], said["number"]) != (row.biller, row.number):
        row.confirmed_at = row.confirmed_by_id = None
        row.confirmed_by = row.compared_with = row.confirmed_for = None
    row.biller, row.name, row.number = said["biller"], said["name"], said["number"]
    row.pays = said["pays"] or None
    ctx.db.flush()


def confirm(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    with_what = str(values.get("against") or "").strip()
    if not with_what:
        raise BadRequestError("Say what you compared it with.")
    row = _locked(ctx, record_id)
    connection = _connection(ctx)
    if row.status != "active" or row.connection_id != connection[0]:
        raise ConflictError(
            "Only a listed service type of the chosen connection is confirmed.",
            code="blocked",
        )
    if row.confirmed_for == _as_sent(row, connection):
        raise ConflictError("Nothing here waits to be confirmed.", code="blocked")
    person = ctx.db.get(Party, UUID(str(ctx.actor_id)))
    if person is None or person.tenant_id != ctx.tenant_id:
        raise BadRequestError("Only a person confirms a service type.")
    row.confirmed_at, row.confirmed_by_id = ctx.now, person.id
    row.confirmed_by = person.display_name
    row.compared_with = with_what[:200]
    row.money = _MONEY[connection[1]]
    row.confirmed_for = _as_sent(row, connection)
    ctx.db.flush()


def stop(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    _locked(ctx, record_id).status = "stopped"
    ctx.db.flush()


def choices(ctx: ListContext) -> list[tuple[str, str]]:
    """The service types confirmed for what would be sent now, each said to be
    from our list, with who confirmed it: the provider names no agency."""
    asked = provider_or_none()
    found = None if asked is None else asked.connection(ctx.db, ctx.tenant_id)
    if found is None or found[1] is None:
        return []
    said = (found[0], found[1])
    day = partial(company_day, ctx.db, ctx.tenant_id)
    rows = ctx.db.scalars(
        select(PaymentServiceType)
        .where(
            PaymentServiceType.tenant_id == ctx.tenant_id,
            PaymentServiceType.connection_id == found[0],
            PaymentServiceType.status == "active",
        )
        .order_by(PaymentServiceType.biller, PaymentServiceType.name)
    )
    return [
        (
            str(row.id),
            "From our list: "
            + " · ".join(
                part for part in (row.biller, row.name, row.pays, row.number) if part
            )
            + f" (confirmed by {row.confirmed_by} on "
            f"{day(row.confirmed_at):%Y-%m-%d} "
            f"against {row.compared_with})",
        )
        for row in rows
        if row.confirmed_at is not None and row.confirmed_for == _as_sent(row, said)
    ]


def number_of(ctx: ListContext, chosen: str) -> str:
    """The provider's number of a chosen row, confirmed for what is sent now."""
    connection = _connection(ctx)
    try:
        wanted = UUID(chosen)
    except ValueError:
        raise BadRequestError("Choose the service type.") from None
    row = ctx.db.get(PaymentServiceType, wanted)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.connection_id != connection[0]
        or row.status != "active"
    ):
        raise ConflictError(
            "That service type is not one of this connection.", code="blocked"
        )
    if row.confirmed_for != _as_sent(row, connection):
        raise ConflictError(
            "That service type is not confirmed: confirm it in the list.",
            code="blocked",
        )
    return row.number


__all__ = ["change", "choices", "confirm", "create", "number_of", "stop"]
