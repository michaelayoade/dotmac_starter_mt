"""WireGuard peers.

A peer goes to its router only as a wished setting (``router_row``), so it is
planned, approved and sent, or not, as every other change is. Nothing here
talks to equipment."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.record_secrets import open_secret_of, put_secret
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import desired, reasons
from dotmac_network_control.models import (
    OPEN_STATES,
    ChangeStatus,
    DeviceAccess,
    DeviceChange,
    DeviceSecret,
    DeviceSection,
    WireguardPeer,
)
from dotmac_network_control.sections import SectionError

_NAME: Final = re.compile(r"[A-Za-z0-9_.-]{1,60}")


def checked(values: Mapping[str, Any]) -> dict[str, Any]:
    """The given fields, written one way, or why not."""
    said = dict(values)
    for field in ("name", "interface"):
        if field in said and not _NAME.fullmatch(str(said[field])):
            raise desired.DeviceError(f"{field}: letters, digits, dot, dash only")
    if "public_key" in said:
        try:
            raw = base64.b64decode(str(said["public_key"]), validate=True)
        except (binascii.Error, ValueError):
            raw = b""
        if len(raw) != 32:
            raise desired.DeviceError("a public key is 32 bytes, in base64")
    if "allowed_address" in said:
        try:
            blocks = [
                str(ipaddress.ip_network(part.strip()))
                for part in str(said["allowed_address"]).split(",")
                if part.strip()
            ]
        except ValueError:
            raise desired.DeviceError("allowed addresses are blocks") from None
        if not blocks:
            raise desired.DeviceError("name at least one allowed block")
        said["allowed_address"] = ",".join(blocks)
    port = said.get("endpoint_port")
    if port is not None and not 1 <= int(port) <= 65535:
        raise desired.DeviceError("a port is 1 to 65535")
    keepalive = said.get("keepalive_seconds")
    if keepalive is not None and not 0 <= int(keepalive) <= 65535:
        raise desired.DeviceError("keepalive is 0 to 65535 seconds")
    return said


def values_of(peer: WireguardPeer) -> dict[str, str]:
    """The router's own words for the row. The shared key is never among them."""
    said = {
        "interface": peer.interface,
        "public-key": peer.public_key,
        "allowed-address": peer.allowed_address,
    }
    if peer.endpoint_address:
        said["endpoint-address"] = peer.endpoint_address
    if peer.endpoint_port:
        said["endpoint-port"] = str(peer.endpoint_port)
    if peer.keepalive_seconds is not None:
        said["persistent-keepalive"] = f"{peer.keepalive_seconds}s"
    return said


def peer_of(db: Session, tenant_id: UUID, peer_id: UUID) -> WireguardPeer:
    row = db.scalar(
        select(WireguardPeer)
        .where(WireguardPeer.tenant_id == tenant_id, WireguardPeer.id == peer_id)
        .with_for_update()
    )
    if row is None:
        raise desired.DeviceError("record not found")
    return row


def _keep_key(db: Session, peer: WireguardPeer, on: bool, now: datetime) -> None:
    """The shared key, sealed beside the device's other values for sending:
    there only while the peer is on its router and has one."""
    key = open_secret_of(peer, "preshared_key_secret_sealed") if on else None
    path = f"router_row:wireguard_peer:{peer.name}:preshared-key"
    held = db.scalar(
        select(DeviceSecret).where(
            DeviceSecret.tenant_id == peer.tenant_id,
            DeviceSecret.access_id == peer.access_id,
            DeviceSecret.path == path,
        )
    )
    if key is None:
        if held is not None:
            db.delete(held)
        return
    if held is None:
        made = desired.add_secret(
            db, tenant_id=peer.tenant_id, access_id=peer.access_id, path=path
        )
        held = db.get(DeviceSecret, made)
    elif open_secret_of(held, "value_secret_sealed") == key:
        return
    put_secret(held, "value_secret_sealed", key)
    held.changed_at = now


_ABSENT: Final = json.dumps({"absent": True}, sort_keys=True)


def _section_of(db: Session, peer: WireguardPeer) -> DeviceSection | None:
    return db.scalar(
        select(DeviceSection).where(
            DeviceSection.tenant_id == peer.tenant_id,
            DeviceSection.access_id == peer.access_id,
            DeviceSection.section == f"router_row:wireguard_peer:{peer.name}",
        )
    )


def _open(db: Session, part: DeviceSection) -> list[DeviceChange]:
    """The unfinished changes of the peer's row, the first of a pair first."""
    found = db.scalars(
        select(DeviceChange).where(
            DeviceChange.tenant_id == part.tenant_id,
            DeviceChange.section_id == part.id,
            DeviceChange.state.in_(OPEN_STATES),
        )
    ).all()
    return sorted(found, key=lambda change: change.after_change_id is not None)


def removed(db: Session, peer: WireguardPeer) -> bool:
    """Whether the router is known not to hold it: never wished, or wished away
    and read since as gone, with nothing still on its way."""
    part = _section_of(db, peer)
    if part is None:
        return True
    if part.wanted != _ABSENT or part.seen is None or part.difference != "":
        return False
    return not _open(db, part)


def _sent_off(db: Session, part: DeviceSection) -> bool:
    """Whether a removal is on its way, so the line may be down already."""
    return any(
        change.state in (ChangeStatus.WAITING, ChangeStatus.UNKNOWN)
        and json.loads(change.steps).get("operation") == "row.remove"
        for change in _open(db, part)
    )


_WAITS: Final = {
    ChangeStatus.APPROVAL: "waits for approval",
    ChangeStatus.APPROVED: "waits to be sent",
    ChangeStatus.WAITING: "waits for the router",
    ChangeStatus.UNKNOWN: "no answer from the router yet",
}


def _waits_for(db: Session, peer: WireguardPeer, part: DeviceSection) -> str:
    changes = _open(db, part)
    if changes:
        for state, words in _WAITS.items():
            if any(change.state is state for change in changes):
                return words
    if _stopped(db, part, peer.state):
        return "nothing more by itself: press Put on the router"
    return "waits for a look at the router"


def still_there(db: Session, scope: Any, ids: Any, viewer: object) -> dict[UUID, str]:
    """For the list and the page: what is not yet as wished, and when the line
    behind a peer is down."""
    rows = db.scalars(
        select(WireguardPeer).where(
            WireguardPeer.tenant_id == scope.tenant_id,
            WireguardPeer.id.in_(list(ids)),
            WireguardPeer.state.in_(("off", "rekey", "back")),
        )
    )
    said: dict[UUID, str] = {}
    for row in rows:
        part = _section_of(db, row)
        if row.state == "off":
            if not removed(db, row):
                said[row.id] = "still on the router"
            continue
        if part is None:
            continue
        waits = _waits_for(db, row, part)
        if row.state == "back":
            said[row.id] = f"line down: off the router, coming back; {waits}"
        elif _sent_off(db, part):
            said[row.id] = f"line down: being taken off and put back; {waits}"
        else:
            said[row.id] = (
                "still on the router as it was, old key included; the line drops "
                f"while it is replaced; {waits}"
            )
    return said


def _set(
    db: Session,
    peer: WireguardPeer,
    wanted: Mapping[str, Any],
    actor_ref: str,
    now: datetime,
) -> None:
    desired.set_wanted(
        db,
        tenant_id=peer.tenant_id,
        access_id=peer.access_id,
        section=f"router_row:wireguard_peer:{peer.name}",
        wanted=wanted,
        writer="network_control",
        actor_ref=actor_ref,
        now=now,
    )


def _anew(db: Session, peer: WireguardPeer, actor_ref: str, now: datetime) -> None:
    """The same wish, asked again: what was planned and not sent is dropped,
    what was refused no longer stands in the way, and the router is looked at."""
    part = _section_of(db, peer)
    if part is None:
        return
    for change in _open(db, part):
        if change.state in (ChangeStatus.APPROVAL, ChangeStatus.APPROVED):
            desired.move_change(
                change, ChangeStatus.CANCELLED, reasons.said("wish_changed")
            )
    part.wanted_by = actor_ref
    part.wanted_at = now
    part.seen = part.seen_at = part.difference = None
    part.look_asked = True


def rekey(
    db: Session, *, tenant_id: UUID, peer_id: UUID, actor_ref: str, now: datetime
) -> None:
    """A shared key can't be taken out of a row in place: the job takes the row
    off and puts it back, two changes planned together. The wish stays on the
    values; until the old row is seen gone it is not written over."""
    peer = peer_of(db, tenant_id, peer_id)
    _set(db, peer, {"values": values_of(peer)}, actor_ref, now)
    _anew(db, peer, actor_ref, now)
    _keep_key(db, peer, True, now)
    if peer.state != "back":
        peer.state = "rekey"
    peer.unsettled_since = peer.unsettled_since or now
    db.flush()


def changed(
    db: Session, *, tenant_id: UUID, peer_id: UUID, actor_ref: str, now: datetime
) -> None:
    """A peer on its router, or coming back, is wished anew from what it says
    now, in the name of whoever changed it."""
    peer = peer_of(db, tenant_id, peer_id)
    if peer.state == "on":
        wish(
            db,
            tenant_id=tenant_id,
            peer_id=peer_id,
            on=True,
            actor_ref=actor_ref,
            now=now,
        )
        return
    _set(db, peer, {"values": values_of(peer)}, actor_ref, now)
    if (part := _section_of(db, peer)) is not None:
        part.wanted_by = actor_ref
    db.flush()


def key_set(
    db: Session, *, tenant_id: UUID, peer_id: UUID, actor_ref: str, now: datetime
) -> None:
    """A shared key set is written in place over whatever the row holds. While
    the row is off, or on its way off, the key goes back with it."""
    peer = peer_of(db, tenant_id, peer_id)
    if peer.state != "on" and (part := _section_of(db, peer)) is not None:
        in_place = peer.state == "rekey" and not _sent_off(db, part)
        # what was planned without this key is never sent
        _anew(db, peer, actor_ref, now)
        if in_place:
            # not taken off yet, and no longer any need to
            peer.state = "on"
    if peer.state == "on":
        changed(
            db,
            tenant_id=tenant_id,
            peer_id=peer_id,
            actor_ref=actor_ref,
            now=now,
        )
    _keep_key(db, peer, True, now)
    db.flush()


def _newest_try(db: Session, part: DeviceSection, state: str) -> DeviceChange | None:
    """The newest change of this wish that says something of its own: a half
    dropped with its pair, or for an older wish, says nothing."""
    silent = (reasons.said("with_its_pair"), reasons.said("wish_changed"))
    for change in db.scalars(
        select(DeviceChange)
        .where(
            DeviceChange.tenant_id == part.tenant_id,
            DeviceChange.section_id == part.id,
            DeviceChange.before_at >= part.wanted_at,
        )
        .order_by(DeviceChange.before_at.desc())
    ):
        if change.reason in silent:
            continue
        # a removal refused earlier never keeps a row that is off from coming back
        operation = json.loads(change.steps).get("operation")
        if state == "back" and operation == "row.remove":
            continue
        return change
    return None


def _stopped(db: Session, part: DeviceSection, state: str) -> bool:
    """Whether this wish was refused or cancelled: nothing more by itself."""
    last = _newest_try(db, part, state)
    return last is not None and last.state in (
        ChangeStatus.REFUSED,
        ChangeStatus.CANCELLED,
    )


def _not_sent_lately(
    db: Session, part: DeviceSection, state: str, now: datetime
) -> bool:
    """A change that was not sent is tried again after a longer wait each time."""
    last = _newest_try(db, part, state)
    if last is None or last.state is not ChangeStatus.NOT_SENT:
        return False
    wait = desired.retry_wait(db, part.tenant_id, part.id, part.wanted_at)
    return now - _aware(last.before_at) < wait


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _bring_back(
    db: Session,
    tenant_id: UUID,
    peer: WireguardPeer,
    part: DeviceSection,
    now: datetime,
) -> bool:
    """One step of a peer that is taken off and put back; whether something was
    planned."""
    seen = None if part.seen is None else json.loads(part.seen)
    if peer.state == "rekey" and seen is not None and "absent" in seen:
        peer.state = "back"
    changes = _open(db, part)
    if changes:
        return False
    if peer.state == "back" and seen is not None and part.difference == "":
        peer.state = "on"
        peer.unsettled_since = None
        return False
    if _stopped(db, part, peer.state):
        return False  # a person's to decide; the page and the alarm say it
    if _not_sent_lately(db, part, peer.state, now):
        return False
    valid = timedelta(minutes=desired.look_minutes(db, tenant_id))
    if part.seen_at is None or now - _aware(part.seen_at) > valid:
        part.look_asked = True
        return False
    ask: dict[str, Any] = {
        "tenant_id": tenant_id,
        "section_id": part.id,
        "requested_by": str(part.wanted_by),
        "now": now,
    }
    try:
        # both halves or neither
        with db.begin_nested():
            if peer.state == "back":
                desired.plan_change(db, **ask)
            else:
                first = desired.plan_change(db, **ask, taking_off=True)
                desired.plan_change(db, **ask, after=first)
    except (desired.DeviceError, SectionError):
        return False
    return True


def wish_due(db: Session, tenant_id: UUID, now: datetime) -> int:
    """The job's look at every peer: one that is taken off and put back goes its
    next step, also where devices are not put back by themselves; a read that
    never came back is asked for again; and since when a peer is not confirmed
    is kept for the alarm."""
    desired.end_broken_pairs(db, tenant_id)
    planned = 0
    for peer in db.scalars(
        select(WireguardPeer)
        .where(WireguardPeer.tenant_id == tenant_id, WireguardPeer.state != "draft")
        .with_for_update()
    ).all():
        part = _section_of(db, peer)
        if peer.state == "off":
            confirmed = removed(db, peer)
        else:
            confirmed = (
                peer.state == "on"
                and part is not None
                and part.difference == ""
                and not _open(db, part)
            )
        if confirmed:
            peer.unsettled_since = None
            continue
        peer.unsettled_since = peer.unsettled_since or now
        if part is None:
            continue
        if part.seen is None:
            part.look_asked = True
        if peer.state in ("rekey", "back"):
            planned += _bring_back(db, tenant_id, peer, part, now)
    db.flush()
    return planned


def unconfirmed(db: Session, tenant_id: UUID, before: datetime) -> list[str]:
    """One line a peer not confirmed since before that moment."""
    found = []
    for peer, router in db.execute(
        select(WireguardPeer, DeviceAccess.device_ref)
        .join(DeviceAccess, DeviceAccess.id == WireguardPeer.access_id)
        .where(
            WireguardPeer.tenant_id == tenant_id,
            WireguardPeer.unsettled_since < before,
        )
    ):
        part = _section_of(db, peer)
        if peer.state == "back" or (
            peer.state == "rekey" and part is not None and _sent_off(db, part)
        ):
            what = "Line down, WireGuard peer off its router"
        elif peer.state == "rekey":
            what = "WireGuard peer still on its router as it was, to be replaced"
        elif peer.state == "off":
            what = "WireGuard peer still on its router"
        else:
            what = "WireGuard peer not confirmed on its router"
        found.append(f"{what}: {router} {peer.name}")
    return sorted(found)


def wish(
    db: Session,
    *,
    tenant_id: UUID,
    peer_id: UUID,
    on: bool,
    actor_ref: str,
    now: datetime,
) -> None:
    peer = peer_of(db, tenant_id, peer_id)
    # one whose removal is not confirmed is not put on over its old row
    if on and (
        peer.state in ("rekey", "back")
        or (peer.state == "off" and not removed(db, peer))
    ):
        rekey(db, tenant_id=tenant_id, peer_id=peer_id, actor_ref=actor_ref, now=now)
        return
    wanted = {"values": values_of(peer)} if on else {"absent": True}
    _set(db, peer, wanted, actor_ref, now)
    _keep_key(db, peer, on, now)
    peer.state = "on" if on else "off"
    peer.unsettled_since = peer.unsettled_since or now
    db.flush()


__all__ = [
    "changed",
    "checked",
    "key_set",
    "peer_of",
    "rekey",
    "removed",
    "still_there",
    "unconfirmed",
    "values_of",
    "wish",
    "wish_due",
]
