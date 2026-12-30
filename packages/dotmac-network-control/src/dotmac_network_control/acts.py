"""What a person asks of a device from its page: restart, factory reset, look
now and a Wi-Fi name. A factory reset shows whose device it is, and that answer
is checked again when it is run."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_network_control import checks, desired, firmware, kinds, presets
from dotmac_network_control.models import DeviceAccess

#: Its entry's target is ``(db, tenant_id, account_id) -> str``, the name of
#: the customer account.
HOLDER_NAME: Final = "network_control.holder_name"
#: The right of a device change; restarts and looking ask the same.
ACT: Final = "network_control.device_change.change"
WIFI: Final = "network_control.device_access.wifi"
_NOBODY: Final = "none"


def word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_control.{code}", said)


CANNOT: Final = word("refused.cannot_act", "That can't be done for this device now.")
NO_CHECK: Final = word(
    "refused.check",
    "Not now: checks are off, one is unfinished, too many this hour, or not an address",
)
ANOTHER: Final = word("refused.another_holder", "This device is now with someone else.")

FindAccess = Callable[[ListContext, UUID], "DeviceAccess | None"]


#: Seeing who is in a customer's home. Held by nobody at the start.
HOMES: Final = "network_control.device_home.read"


def access_of(ctx: ListContext, access_id: UUID | None) -> DeviceAccess | None:
    row = None if access_id is None else ctx.db.get(DeviceAccess, access_id)
    return None if row is None or row.tenant_id != ctx.tenant_id else row


def customer_name(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    """The customer's name; empty where nothing composed can say it."""
    named = partner(HOLDER_NAME)
    return str(named(db, tenant_id, account_id)) if named else ""


#: A customer's name is shown to who holds it; that there is one, to everybody.
NAMES: Final = "customers.read"


def customer_said(
    db: Session, tenant_id: UUID, account_id: UUID | None, *, may: bool
) -> str:
    """The words for whose a device is. ``may``: the person sees customers."""
    if account_id is None:
        return "No customer recorded"
    if not may:
        return "A customer you may not see"
    name = customer_name(db, tenant_id, account_id)
    return name or "A customer whose name can't be shown here"


def holder(ctx: ListContext, access: DeviceAccess | None) -> tuple[str, str]:
    """``(value, words)`` of the customer a reset would hit."""
    account = None if access is None else access.account_id
    said = customer_said(ctx.db, ctx.tenant_id, account, may=ctx.can(NAMES))
    return _NOBODY if account is None else str(account), said


class Holders:
    """The one choice of the customer box: whose device this record is."""

    def __init__(self, find_access: FindAccess, record_id: str = "") -> None:
        self.find_access = find_access
        self.record_id = record_id

    def for_record(self, ctx: ListContext, record_id: str) -> Holders:
        return Holders(self.find_access, record_id)

    def __call__(self, ctx: ListContext) -> Sequence[tuple[str, str]]:
        if not self.record_id:
            return ()
        return (holder(ctx, self.find_access(ctx, UUID(self.record_id))),)

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> Sequence[tuple[str, str]]:
        return tuple(said for said in self(ctx) if said[0] in values)

    def find(self, ctx: ListContext, words: str) -> Sequence[tuple[str, str]]:
        return self(ctx)

    def more(self, ctx: ListContext) -> bool:
        return False


def customer_question(find_access: FindAccess) -> ActionField:
    return ActionField(
        "customer",
        word("ask.customer", "It is with"),
        "select",
        required=True,
        options=Holders(find_access),
    )


def restart(
    ctx: ListContext, access_id: UUID | None, what: str, values: Mapping[str, Any]
) -> None:
    access = access_of(ctx, access_id)
    if access is None or not ctx.can(ACT):
        raise ActionRefused(CANNOT)
    if "customer" in values and values["customer"] != holder(ctx, access)[0]:
        raise ActionRefused(ANOTHER)
    try:
        desired.ask_restart(
            ctx.db,
            tenant_id=ctx.tenant_id,
            access_id=access.id,
            what=what,
            why=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except desired.DeviceError:
        raise ActionRefused(CANNOT) from None


def look(ctx: ListContext, access_id: UUID | None) -> None:
    access = access_of(ctx, access_id)
    if access is None or not ctx.can(ACT):
        raise ActionRefused(CANNOT)
    try:
        desired.look_now(ctx.db, tenant_id=ctx.tenant_id, access_id=access.id)
    except desired.DeviceError:
        raise ActionRefused(CANNOT) from None


#: Who may load firmware.
FIRMWARE: Final = "network_control.device_firmware.send"
NO_FIRMWARE: Final = word("refused.firmware", "That can't be loaded now.")
PRESET_SEND: Final = "network_control.device_preset.send"
NO_PRESET: Final = word("refused.preset", "That can't be done with it now.")
NO_PROFILE: Final = word("refused.profile", "That can't be wished there.")


def load_firmware(ctx: ListContext, access_id: UUID, values: Mapping[str, Any]) -> None:
    access = access_of(ctx, access_id)
    if access is None or not ctx.can(FIRMWARE):
        raise ActionRefused(CANNOT)
    try:
        firmware.ask(
            ctx.db,
            tenant_id=ctx.tenant_id,
            access_id=access.id,
            firmware_id=UUID(str(values["firmware"])),
            why=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except firmware.FirmwareError:
        raise ActionRefused(NO_FIRMWARE) from None


def check(
    ctx: ListContext, access_id: UUID, what: str, target: str, why: str = ""
) -> None:
    access = access_of(ctx, access_id)
    if access is None or not ctx.can(ACT):
        raise ActionRefused(CANNOT)
    try:
        checks.ask(
            ctx.db,
            tenant_id=ctx.tenant_id,
            access_id=access.id,
            what=what,
            target=target,
            actor_ref=ctx.actor_id,
            now=ctx.now,
            why=why,
        )
    except checks.CheckError:
        raise ActionRefused(NO_CHECK) from None


def wifi_name(ctx: ListContext, access_id: UUID, name: str) -> None:
    """A colleague's change of the name: theirs, not the customer's."""
    access = access_of(ctx, access_id)
    if access is None or not kinds.of(access.device_type).home:
        raise ActionRefused(CANNOT)
    try:
        desired.customer_wifi(
            ctx.db,
            tenant_id=ctx.tenant_id,
            access_id=access_id,
            name=name,
            key=None,
            now=ctx.now,
            own=False,
        )
    except desired.DeviceError:
        raise ActionRefused(CANNOT) from None


def _preset(step: Any, ctx: ListContext, record_id: UUID, **said: Any) -> None:
    try:
        step(ctx.db, tenant_id=ctx.tenant_id, preset_id=record_id, **said)
    except ValueError:
        raise ActionRefused(NO_PRESET) from None


def find_preset(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _preset(presets.find, ctx, record_id)


def apply_preset(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if not ctx.can(PRESET_SEND):
        raise ActionRefused(NO_PRESET)
    _preset(presets.apply, ctx, record_id, actor_ref=str(ctx.actor_id), now=ctx.now)


def stop_preset(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _preset(presets.stop, ctx, record_id)
