"""Addresses of a customer. The area is picked from Place, never typed."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.places import Level, Place
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy.orm import Session, aliased

from dotmac_customers import points, service
from dotmac_customers.contracts import Conflict, NotFound
from dotmac_customers.models import CustomerAddress

AUDIT_ADDRESS = "customers.address.add"
AUDIT_ADDRESS_CHANGE = "customers.address.change"
#: A new address says at least its local government.
_AREAS = (Level.LOCAL_GOVERNMENT, Level.AREA)


@dataclass(frozen=True, slots=True)
class AddressValues:
    """What Change writes. Moving house is a new address."""

    area_id: UUID
    street: str
    label: str | None = None
    house_number: str | None = None
    directions: str | None = None
    postcode: str | None = None


def _area(db: Session, tenant_id: UUID, area_id: UUID) -> None:
    place = db.get(Place, area_id)
    if (
        place is None
        or place.tenant_id != tenant_id
        or not place.active
        or place.level not in _AREAS
    ):
        raise Conflict("pick the area or at least the local government")


def area_path(db: Session, *, scope: TenantScope, area_id: UUID) -> tuple[str, ...]:
    """Area, local government, state, country, as far as they are known. A
    replaced place shows under the one that replaced it."""
    names: list[str] = []
    place = db.get(Place, area_id)
    if place is not None and place.replaced_by is not None:
        place = db.get(Place, place.replaced_by)
    while place is not None and place.tenant_id == scope.tenant_id:
        names.append(place.name)
        place = db.get(Place, place.parent) if place.parent else None
    return tuple(names)


def areas_named(db: Session, tenant_id: UUID, name: str) -> list[UUID]:
    """The active areas and local governments of this name, as a file says one:
    at most two, which is enough to know that the name does not say which."""
    wanted = " ".join(name.split()).lower()
    return list(
        db.scalars(
            sa.select(Place.id)
            .where(
                Place.tenant_id == tenant_id,
                Place.active.is_(True),
                Place.level.in_(_AREAS),
                sa.func.lower(Place.name) == wanted,
            )
            .limit(2)
        )
    )


def main_addresses(
    db: Session, tenant_id: UUID, account_ids: list[UUID]
) -> dict[UUID, tuple[str, str, str, str]]:
    """``(use, area name, street, house number)`` of each account's main address
    in use, else its first. A replaced area is named by the one that replaced
    it, the only one of the two an address can be entered in."""
    later = aliased(Place)
    rows = db.execute(
        sa.select(
            CustomerAddress.account_id,
            CustomerAddress.use_code,
            sa.func.coalesce(later.name, Place.name),
            CustomerAddress.street,
            CustomerAddress.house_number,
        )
        .join(
            Place,
            (Place.id == CustomerAddress.area_id)
            & (Place.tenant_id == CustomerAddress.tenant_id),
        )
        .outerjoin(
            later,
            (later.id == Place.replaced_by) & (later.tenant_id == Place.tenant_id),
        )
        .where(
            CustomerAddress.tenant_id == tenant_id,
            CustomerAddress.account_id.in_(account_ids),
            CustomerAddress.in_use.is_(True),
        )
        .order_by(CustomerAddress.main.desc(), CustomerAddress.created_at)
    )
    out: dict[UUID, tuple[str, str, str, str]] = {}
    for account_id, use, area, street, house in rows:
        out.setdefault(account_id, (use, area, street, house or ""))
    return out


def _address(db: Session, tenant_id: UUID, address_id: UUID) -> CustomerAddress:
    found = db.scalar(
        sa.select(CustomerAddress)
        .where(
            CustomerAddress.tenant_id == tenant_id,
            CustomerAddress.id == address_id,
        )
        .with_for_update()
    )
    if found is None:
        raise NotFound("this address was not found")
    return found


def _clean(values: AddressValues) -> dict[str, object]:
    out: dict[str, object] = {
        k: (v.strip() or None) if isinstance(v, str) else v
        for k, v in asdict(values).items()
    }
    if not out["street"]:
        raise Conflict("an address has a street")
    return out


def _audit(db, scope, actor, action, row: CustomerAddress, **more: object) -> None:
    from dotmac_customers.commands import audit

    audit(
        db,
        scope,
        actor,
        action,
        row.account_id,
        {"address": str(row.id), **more},
    )


def add_address(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    account_id: UUID,
    use_code: str,
    values: AddressValues,
) -> CustomerAddress:
    """``use_code`` is one a loaded module offers. The first of its use is the
    main one."""
    tenant_id = scope.tenant_id
    if use_code not in points.by_code(points.ADDRESS_USES_POINT):
        raise Conflict("this use of an address is not offered")
    service.get_account(db, scope=scope, account_id=account_id)
    _area(db, tenant_id, values.area_id)
    clean = _clean(values)
    with conflict_savepoint(db):
        # one save at a time per customer, so there is one main address
        service._locked_account(db, scope=scope, account_id=account_id)
        first = not db.scalar(
            sa.select(CustomerAddress.id)
            .where(
                CustomerAddress.tenant_id == tenant_id,
                CustomerAddress.account_id == account_id,
                CustomerAddress.use_code == use_code,
                CustomerAddress.main.is_(True),
                CustomerAddress.in_use.is_(True),
            )
            .limit(1)
        )
        row = CustomerAddress(
            tenant_id=tenant_id,
            account_id=account_id,
            use_code=use_code,
            main=first,
            in_use=True,
            area_checked_at=datetime.now(UTC),
            area_checked_by=actor,
            **clean,
        )
        db.add(row)
        db.flush()
        _audit(db, scope, actor, AUDIT_ADDRESS, row, use=use_code)
    return row


def add_unchecked(
    db: Session,
    tenant_id: UUID,
    customer_id: UUID,
    *,
    area_id: UUID,
    street: str,
    actor: UUID,
) -> tuple[UUID, str]:
    """``service_changes.addresses``: the address a customer typed for a move,
    its area picked from the list. Nobody has checked it yet."""
    scope = TenantScope(tenant_id)
    offered = points.by_code(points.ADDRESS_USES_POINT)
    row = add_address(
        db,
        scope=scope,
        actor=actor,
        account_id=customer_id,
        use_code="service" if "service" in offered else next(iter(offered)),
        values=AddressValues(area_id=area_id, street=street),
    )
    row.area_checked_at = row.area_checked_by = None
    db.flush()
    return row.id, ", ".join([street, *area_path(db, scope=scope, area_id=area_id)])


def change_address(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    address_id: UUID,
    values: AddressValues,
) -> None:
    """For corrections."""
    tenant_id = scope.tenant_id
    clean = _clean(values)
    with conflict_savepoint(db):
        row = _address(db, tenant_id, address_id)
        if clean["area_id"] != row.area_id:
            _area(db, tenant_id, values.area_id)
            row.area_checked_at, row.area_checked_by = datetime.now(UTC), actor
        changed = [k for k, v in clean.items() if getattr(row, k) != v]
        for name in changed:
            setattr(row, name, clean[name])
        if not changed:
            return
        db.flush()
        _audit(db, scope, actor, AUDIT_ADDRESS_CHANGE, row, fields=changed)


def check_pin(latitude: Decimal | None, longitude: Decimal | None) -> None:
    """Both figures or neither, on the globe, and not the empty 0, 0."""
    if (latitude is None) != (longitude is None):
        raise Conflict("a map pin has both figures")
    if latitude is None or longitude is None:
        return
    if not (latitude.is_finite() and longitude.is_finite()):
        raise Conflict("that is not a point on the map")
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise Conflict("that is not a point on the map")
    if latitude == 0 and longitude == 0:
        raise Conflict("that is not a point on the map")


def set_pin(
    db: Session,
    *,
    scope: TenantScope,
    actor: UUID,
    address_id: UUID,
    latitude: Decimal | None,
    longitude: Decimal | None,
) -> None:
    check_pin(latitude, longitude)
    with conflict_savepoint(db):
        row = _address(db, scope.tenant_id, address_id)
        row.latitude, row.longitude = latitude, longitude
        db.flush()
        # the position itself stays out of the history
        _audit(db, scope, actor, AUDIT_ADDRESS_CHANGE, row, fields=["pin"])


def make_main(
    db: Session, *, scope: TenantScope, actor: UUID, address_id: UUID
) -> None:
    tenant_id = scope.tenant_id
    with conflict_savepoint(db):
        row = _address(db, tenant_id, address_id)
        if not row.in_use:
            raise Conflict("a closed address is not the main one")
        service._locked_account(db, scope=scope, account_id=row.account_id)
        db.execute(
            sa.update(CustomerAddress)
            .where(
                CustomerAddress.tenant_id == tenant_id,
                CustomerAddress.account_id == row.account_id,
                CustomerAddress.use_code == row.use_code,
                CustomerAddress.id != row.id,
            )
            .values(main=False)
        )
        row.main = True
        db.flush()
        _audit(db, scope, actor, AUDIT_ADDRESS_CHANGE, row, fields=["main"])


def set_in_use(
    db: Session, *, scope: TenantScope, actor: UUID, address_id: UUID, in_use: bool
) -> None:
    """Close or bring back. A loaded module may refuse closing."""
    tenant_id = scope.tenant_id
    with conflict_savepoint(db):
        row = _address(db, tenant_id, address_id)
        if row.in_use is in_use:
            return
        if not in_use:
            for condition in points.by_code(points.ADDRESS_CONDITIONS_POINT).values():
                said = condition.check(db, tenant_id, row.id)  # type: ignore[attr-defined]
                if said:
                    raise Conflict(said)
        row.in_use, row.main = in_use, False
        db.flush()
        _audit(db, scope, actor, AUDIT_ADDRESS_CHANGE, row, in_use=in_use)
