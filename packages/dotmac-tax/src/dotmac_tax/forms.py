"""What the tax pages make and change, each by the service's own function."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency

from dotmac_tax import service
from dotmac_tax.contracts import (
    TaxAuthorityInput,
    TaxJurisdictionInput,
    TaxRuleInput,
)
from dotmac_tax.models import TaxAuthority, TaxCode, TaxJurisdiction


def refused(work: Callable[[], Any]) -> Any:
    """The service's refusal in the words a page shows. A bare tax class is a
    fault and goes to the log; a program error's text is not said."""
    try:
        return work()
    except (service.Refused, service.RefusedConflict) as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    except (service.TaxConflict, service.TaxRuleViolation):
        raise
    except ValueError as exc:
        raise ConflictError("Check what was entered.", code="blocked") from exc


def _fixed(row: Any, values: Mapping[str, Any], editable: tuple[str, ...]) -> None:
    for name, value in values.items():
        if name not in editable and getattr(row, name) != value:
            raise ConflictError("This can't be changed once made.", code="blocked")


def create_category_code(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    return refused(
        lambda: service.add_category_code(
            ctx.db,
            tenant_id=ctx.tenant_id,
            record_id=record_id,
            category=values["category"],
            starts_on=values["starts_on"],
            tax_code_id=values["tax_code_id"],
        )
    ).id


def create_authority(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    command = TaxAuthorityInput(
        values["code"], values["name"], values.get("authority_level_code")
    )
    return refused(
        lambda: service.create_tax_authority(
            ctx.db, tenant_id=ctx.tenant_id, command=command
        )
    ).id


def change_authority(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(TaxAuthority, record_id)
    _fixed(row, values, ("name", "authority_level_code"))
    refused(
        lambda: service.update_tax_authority(
            ctx.db,
            tenant_id=ctx.tenant_id,
            authority_id=record_id,
            name=values.get("name", row.name),
            authority_level_code=values.get(
                "authority_level_code", row.authority_level_code
            ),
        )
    )


def create_jurisdiction(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    def make() -> Any:
        command = TaxJurisdictionInput(
            authority_id=values["authority_id"],
            code=values["code"],
            name=values["name"],
            country_code=values["country_code"],
            currency=currency(values["currency_code"]),
            subdivision_code=values.get("subdivision_code"),
        )
        return service.create_tax_jurisdiction(
            ctx.db, tenant_id=ctx.tenant_id, command=command
        )

    return refused(make).id


def change_jurisdiction(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(TaxJurisdiction, record_id)
    _fixed(row, values, ("name", "subdivision_code"))
    refused(
        lambda: service.update_tax_jurisdiction(
            ctx.db,
            tenant_id=ctx.tenant_id,
            jurisdiction_id=record_id,
            name=values.get("name", row.name),
            subdivision_code=values.get("subdivision_code", row.subdivision_code),
        )
    )


def create_code(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    def make() -> Any:
        row = service.create_tax_code(
            ctx.db,
            tenant_id=ctx.tenant_id,
            jurisdiction_id=values["jurisdiction_id"],
            code=values["code"],
            name=values["name"],
            tax_kind_code=values["tax_kind_code"],
            description=values.get("description"),
        )
        if values.get("ends_on"):
            service.end_tax_code(
                ctx.db,
                tenant_id=ctx.tenant_id,
                tax_code_id=row.id,
                ends_on=values["ends_on"],
            )
        return row

    return refused(make).id


def change_code(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(TaxCode, record_id)
    _fixed(row, values, ("name", "description", "ends_on"))

    def change() -> None:
        service.update_tax_code(
            ctx.db,
            tenant_id=ctx.tenant_id,
            tax_code_id=record_id,
            name=values.get("name", row.name),
            description=values.get("description", row.description),
        )
        if "ends_on" in values and values["ends_on"] != row.ends_on:
            service.end_tax_code(
                ctx.db,
                tenant_id=ctx.tenant_id,
                tax_code_id=record_id,
                ends_on=values["ends_on"],
            )

    refused(change)


def switch_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A last day: documents up to it keep the tax, later ones don't take it."""
    row = ctx.db.get(TaxCode, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ConflictError("Choose a tax.", code="blocked")
    refused(
        lambda: service.end_tax_code(
            ctx.db,
            tenant_id=ctx.tenant_id,
            tax_code_id=record_id,
            ends_on=values["last_day"],
        )
    )


def publish_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A rate or a fixed amount. Progressive bands and rates that stand on other
    taxes are published by the service only."""

    def make() -> Any:
        code = ctx.db.get(TaxCode, values["tax_code_id"])
        if code is None or code.tenant_id != ctx.tenant_id:
            raise ConflictError("Choose a tax.", code="blocked")
        place = ctx.db.get(TaxJurisdiction, code.jurisdiction_id)
        assert place is not None
        fixed = values.get("fixed_amount")
        command = TaxRuleInput(
            tax_code_id=code.id,
            version=values["version"],
            effective_from=values["effective_from"],
            effective_to=values.get("effective_to"),
            priority=values["priority"],
            fact_kind=values["fact_kind"],
            recognition_basis_code=values["recognition_basis_code"],
            transaction_side=values["transaction_side"],
            calculation_method=values["calculation_method"],
            rate=values.get("rate"),
            fixed_amount=None
            if fixed is None
            else Money.of(fixed, currency(place.currency_code)),
            inclusive=bool(values.get("inclusive")),
            recoverable_rate=values["recoverable_rate"],
            party_category=values.get("party_category"),
            supply_category=values.get("supply_category"),
            place_code=values.get("place_code"),
            treatment_code=values.get("treatment_code") or "standard_rated",
            calculation_sequence=values.get("calculation_sequence") or 100,
            calculation_base_code=values.get("calculation_base_code")
            or "source_amount",
        )
        return service.publish_tax_rule(
            ctx.db, tenant_id=ctx.tenant_id, command=command, published_at=ctx.now
        )

    return refused(make).id


__all__ = [
    "change_authority",
    "change_code",
    "change_jurisdiction",
    "create_authority",
    "create_code",
    "create_jurisdiction",
    "publish_rule",
    "refused",
]
