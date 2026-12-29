"""A customer's own Wi-Fi and home network, from their portal (J26).

Two switches, both off. Nothing is kept that can't go to the device now
(D-1430): sealed values are wanted for as long as they are held, so one kept
while sending is off would go out whenever sending is switched on."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import OwnSecret
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import desired, kinds, sending, settings
from dotmac_network_control.models import (
    Custody,
    DeviceAccess,
    DeviceSecret,
)

NOT_NOW: Final = "Not possible now."
_STILL_SENDING: Final = "Your last change is still being sent. Try again later."
_TOO_MANY: Final = "You have made all the changes allowed for today."

#: ``(switch, where it goes, what it is called)``.
FIELDS: Final = {
    "wifi_name": ("wifi", settings.WIFI_NAME_PARAMETERS, "Wi-Fi name"),
    "wifi_key": ("wifi", settings.WIFI_KEY_PARAMETERS, "Wi-Fi password"),
    "lan_address": (
        "lan",
        settings.LAN_ADDRESS_PARAMETERS,
        "Home network address",
    ),
    "lan_mask": ("lan", settings.LAN_MASK_PARAMETERS, "Home network mask"),
    "lan_pool_start": (
        "lan",
        settings.LAN_POOL_START_PARAMETERS,
        "First address given out",
    ),
    "lan_pool_end": (
        "lan",
        settings.LAN_POOL_END_PARAMETERS,
        "Last address given out",
    ),
    "lan_dns": ("lan", settings.LAN_DNS_PARAMETERS, "Name servers given out"),
}
_SWITCH: Final = {
    "wifi": settings.CUSTOMER_WIFI,
    "lan": settings.CUSTOMER_LAN_CHANGE,
}
_CONFIRM: Final = {
    "wifi": LocalizedText(
        "network_control.confirm.own_wifi",
        "Everything on this Wi-Fi must be connected again.",
    ),
    "lan": LocalizedText(
        "network_control.confirm.own_lan",
        "A wrong value can cut off your internet.",
    ),
}

NOTICE: Final = "network_control.own_values_changed"
DECLARATION: Final = NoticeDeclaration(
    code=NOTICE,
    label="Your Wi-Fi or home network was changed",
    variables=("what", "when"),
    audiences=("customer",),
    outside=("customer",),
    sample={"what": "Wi-Fi name", "when": "1 January 2027"},
    about="network_control.device_access",
    # somebody else's change must be noticed
    may_opt_out=False,
)
TEXT: Final = MessageText(
    NOTICE,
    "Your {what} was changed",
    "Your {what} was changed on {when}. Not you? Tell us: reply to this "
    "message or contact us.",
)


def _access(db: Session, tenant_id: UUID, access_id: UUID) -> DeviceAccess | None:
    return db.scalar(
        select(DeviceAccess).where(
            DeviceAccess.tenant_id == tenant_id, DeviceAccess.id == access_id
        )
    )


def _home(access: DeviceAccess | None) -> bool:
    return (
        access is not None
        and access.custody is Custody.OK
        and kinds.of(access.device_type).home
    )


def _can_go(db: Session, access: DeviceAccess, field: str) -> bool:
    return bool(
        desired.paths_of(db, access.tenant_id, FIELDS[field][1])
        and sending.sends_values(db, access)
    )


def _rows(db: Session, tenant_id: UUID, access_id: UUID, field: str) -> list:
    paths = desired.paths_of(db, tenant_id, FIELDS[field][1])
    held = {s.path: s for s in desired.secrets_of(db, tenant_id, access_id)}
    return [held[path] for path in paths if path in held]


def _own_rows(db: Session, access: DeviceAccess, field: str) -> list:
    """What may be told to whoever holds the device: a value another account
    gave is not theirs to read, nor to be compared with."""
    return [
        row
        for row in _rows(db, access.tenant_id, access.id, field)
        if row.given_account is None or row.given_account == access.account_id
    ]


def offered(db: Session, tenant_id: UUID, access_id: UUID, field: str) -> bool:
    on = desired.setting(db, tenant_id, _SWITCH[FIELDS[field][0]])
    return on is True and _home(_access(db, tenant_id, access_id))


def closed(db: Session, tenant_id: UUID, access_id: UUID, field: str) -> str:
    """Why it can't be given now, or ""; never the reason behind it."""
    access = _access(db, tenant_id, access_id)
    if access is None or not _home(access) or not _can_go(db, access, field):
        return NOT_NOW
    return ""


def said(db: Session, tenant_id: UUID, access_id: UUID, field: str) -> Sequence[str]:
    """What is held, and what became of it. A password is never said."""
    access = _access(db, tenant_id, access_id)
    rows = [
        row
        for row in (_own_rows(db, access, field) if access else ())
        if row.value_secret_sealed is not None
    ]
    lines: list[str] = []
    if field != "wifi_key":
        lines.append(
            desired.opened(rows[0]) or "Not set here" if rows else "Not set here"
        )
    if not rows:
        return lines
    if any(row.held_why == desired.REFUSED for row in rows):
        lines.append("Your device didn't take it: the old one still works.")
    elif any(row.held_why for row in rows):
        lines.append("Not sent. Save it again to send it.")
    elif any(desired.mark_of(row) != row.sent for row in rows):
        lines.append("Being sent.")
    elif taken := max((r.taken_at for r in rows if r.taken_at), default=None):
        lines.append(f"On your device since {company_day(db, tenant_id, taken)}.")
    return lines


def save(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    field: str,
    value: str,
    now: datetime,
) -> bool:
    """One value the customer gave. False: it is what is held already. The
    caller has proven the device is theirs, under the lock."""
    switch, spec, label = FIELDS[field]
    access = desired.locked_access(db, tenant_id, access_id)
    if not offered(db, tenant_id, access_id, field) or closed(
        db, tenant_id, access_id, field
    ):
        raise desired.DeviceError(NOT_NOW)
    said_value = desired.checked_value(field, value)
    assert access is not None  # it was offered
    held = _own_rows(db, access, field)
    if len(held) == len(desired.paths_of(db, tenant_id, spec)) and all(
        row.held_why is None and desired.opened(row) == said_value for row in held
    ):
        return False
    if desired.open_change(db, tenant_id, access_id) is not None:
        raise desired.DeviceError(_STILL_SENDING)
    today = company_day(db, tenant_id, now)
    made = access.own_count if access.own_day == today else 0
    if made >= desired.setting(db, tenant_id, settings.OWN_CHANGES_A_DAY):
        raise desired.DeviceError(_TOO_MANY)
    if switch == "wifi":
        desired.customer_wifi(
            db,
            tenant_id=tenant_id,
            access_id=access_id,
            name=value if field == "wifi_name" else None,
            key=value if field == "wifi_key" else None,
            now=now,
        )
    else:
        desired.customer_lan(
            db,
            tenant_id=tenant_id,
            access_id=access_id,
            what=field.removeprefix("lan_"),
            value=value,
            now=now,
        )
    for row in _rows(db, tenant_id, access_id, field):
        row.given_account = access.account_id
    access.own_day, access.own_count = today, made + 1
    db.flush()
    if access.account_id is not None:
        raise_notice(
            db,
            tenant_id,
            NOTICE,
            key=f"{access_id}:{field}:{now.isoformat()}",
            values={"what": label, "when": str(today)},
            audiences={"customer": [access.account_id]},
            now=now,
        )
    return True


def own_secret(field: str) -> OwnSecret:
    """The box on the customer's own device record."""
    switch, _, label = FIELDS[field]

    def is_set(ctx: ListContext, record_id: UUID) -> bool:
        access = _access(ctx.db, ctx.tenant_id, record_id)
        rows = _own_rows(ctx.db, access, field) if access else []
        return any(row.value_secret_sealed is not None for row in rows)

    def put(ctx: ListContext, record_id: UUID, value: str) -> bool:
        try:
            with ctx.db.begin_nested():
                return save(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    access_id=record_id,
                    field=field,
                    value=value,
                    now=ctx.now,
                )
        except desired.DeviceError as exc:
            raise ConflictError(str(exc)) from None

    def why(ctx: ListContext, record_id: UUID) -> LocalizedText | None:
        said_why = closed(ctx.db, ctx.tenant_id, record_id, field)
        return (
            LocalizedText("network_control.own.not_now", said_why) if said_why else None
        )

    return OwnSecret(
        LocalizedText(
            f"network_control.{'wifi' if switch == 'wifi' else 'lan'}_"
            f"{field.split('_', 1)[1]}",
            label,
        ),
        is_set,
        put,
        offered=lambda ctx, rid: offered(ctx.db, ctx.tenant_id, rid, field),
        closed=why,
        said=lambda ctx, rid: said(ctx.db, ctx.tenant_id, rid, field),
        confirm=_CONFIRM[switch],
        twice=field == "wifi_key",
        plain=field != "wifi_key",
    )


def state_column(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    """For staff, on the list and the page: what a customer gave and what became
    of it. No value."""
    spec_paths = {
        field: desired.paths_of(db, scope.tenant_id, spec)
        for field, (_, spec, _) in FIELDS.items()
    }
    out: dict[UUID, list[str]] = {}
    for row in db.scalars(
        select(DeviceSecret).where(
            DeviceSecret.tenant_id == scope.tenant_id,
            DeviceSecret.access_id.in_(list(ids)),
        )
    ):
        field = next((f for f, p in spec_paths.items() if row.path in p), None)
        if field is None or (row.given_account is None and not row.held_why):
            continue
        if row.held_why == desired.REFUSED:
            state = "the device didn't take it"
        elif row.held_why:
            state = "not sent, waits for a new save"
        elif desired.mark_of(row) != row.sent:
            state = "being sent"
        else:
            state = "on the device"
        out.setdefault(row.access_id, []).append(f"{FIELDS[field][2]}: {state}")
    return {key: "; ".join(sorted(lines)) for key, lines in out.items()}


def held_ids(scope: Any, value: str) -> Any:
    """Devices holding a customer's value that nothing sends by itself."""
    return select(DeviceSecret.access_id).where(
        DeviceSecret.tenant_id == scope.tenant_id,
        DeviceSecret.held_why.is_not(None),
    )
