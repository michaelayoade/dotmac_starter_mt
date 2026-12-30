"""Who is sent to the message page instead of being refused, and whether their
router is ready for it. The one place this is decided.

The company's answer is the setting ``nonpayment_form``. A rule says otherwise
for a plan or group, a place or one service; the narrowest wins and on one level
a refusal wins. A customer is sent there only where the router's own rules,
as it reports them, hold the blocked list back; otherwise they are refused.

Every router has to be ready unless a person said it takes no sign-ins, and it
is asked again as routers are read. ``network_control.sign_in_servers``
(``(db, tenant_id, since) -> {"seen": [...], "known": [...]}``) says where
sessions were seen and which servers are recorded; the sign-in server's own
client table is read too. An address that is no router of ours, or a session on
a router said to take none, keeps everybody refused and is named. Whatever
isn't known for sure is refused.

A partner at ``network_control.login_scopes`` says what a login belongs to:
``(db, tenant_id, login_id) -> {"place", "plan", "group"}`` ("" for none, a
missing key for not known), ``answers`` (which of them it can say) and
``targets(db, tenant_id) -> [(scope, ref, label)]`` for a rule's choice.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import kinds, sending
from dotmac_network_control.models import (
    Custody,
    DeviceAccess,
    MessagePageRule,
    SendPolicy,
    SignIns,
)

LOGIN_SCOPES: Final = "network_control.login_scopes"
SIGN_IN_SERVERS: Final = "network_control.sign_in_servers"
PAGE: Final = "message_page"
REFUSE: Final = "refuse"
_LEVELS: Final = (("service",), ("place",), ("plan", "group"))
_BLOCKS: Final = frozenset(("drop", "reject"))
_LOG = logging.getLogger(__name__)

#: All a rule may hold and still be taken to stop everything it matches.
_HARMLESS: Final = frozenset(
    (
        ".id",
        "chain",
        "action",
        "disabled",
        "log",
        "log-prefix",
        "reject-with",
        "src-address-list",
        "dst-address-list",
        "jump-target",
    )
)
#: Actions that let traffic past what stands below them.
_PASSES: Final = frozenset(("accept", "fasttrack-connection", "jump", "return"))


def _partner() -> Any:
    try:
        entries = active_contributions(LOGIN_SCOPES)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _address(said: object) -> str:
    text = str(said or "").strip().split("/")[0]
    try:
        return str(ip_address(text))
    except ValueError:
        return text.lower()


def seen_servers(
    db: Session, tenant_id: UUID, since: datetime
) -> tuple[set[str], set[str]] | None:
    """Where sessions were seen and which servers are recorded; None where
    nobody can say."""
    try:
        entries = active_contributions(SIGN_IN_SERVERS)
        if not entries:
            return None
        with db.begin_nested():
            said = entries[0].target(db, tenant_id, since)  # type: ignore[attr-defined]
    except Exception:
        _LOG.exception("where customers sign in could not be read")
        return None
    seen = {_address(found) for found in said["seen"]}
    return seen, {_address(found) for found in said["known"]}


def _routers(db: Session, tenant_id: UUID) -> list[DeviceAccess]:
    return list(
        db.scalars(
            select(DeviceAccess)
            .where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceAccess.device_type.in_(kinds.codes("router")),
                DeviceAccess.custody != Custody.OFF_SERVICE,
            )
            .order_by(DeviceAccess.device_ref)
        )
    )


def _of(router: DeviceAccess) -> str:
    return _address(router.sign_in_address or router.address)


def note_seen(db: Session, tenant_id: UUID, since: datetime, now: datetime) -> None:
    """Writes on each router that sessions were seen from it."""
    said = seen_servers(db, tenant_id, since)
    if said is None:
        return
    for router in _routers(db, tenant_id):
        if _of(router) in said[0]:
            router.sign_ins_seen_at = now


def answered() -> frozenset[str]:
    """The scopes a rule may name: a login's own service, and what a partner
    says it can tell."""
    partner = _partner()
    said = getattr(partner, "answers", ()) if partner is not None else ()
    return frozenset(("service", *said))


def targets(db: Session, tenant_id: UUID) -> list[tuple[str, str, str]]:
    partner = _partner()
    listed = getattr(partner, "targets", None)
    return [] if listed is None else list(listed(db, tenant_id))


def _facts(db: Session, tenant_id: UUID, login_id: str) -> dict[str, str]:
    """What the login belongs to. A service is the login itself; a key a
    partner leaves out is not known. ``LookupError`` where it can't say."""
    partner = _partner()
    said: Mapping[str, object] = {}
    if partner is not None:
        try:
            with db.begin_nested():
                said = partner(db, tenant_id, login_id)
        except Exception as failed:
            raise LookupError("unreadable") from failed
    found = {k: str(v) for k, v in said.items() if k in ("place", "plan", "group")}
    return {**found, "service": login_id}


def _ruled(db: Session, tenant_id: UUID, login_id: str) -> tuple[str, str] | None:
    """What the narrowest rule that applies says, and why; None without one."""
    rules = db.scalars(
        select(MessagePageRule)
        .where(
            MessagePageRule.tenant_id == tenant_id,
            MessagePageRule.is_active.is_(True),
        )
        .order_by(MessagePageRule.scope, MessagePageRule.target_ref)
    ).all()
    if not rules:
        return None
    try:
        facts = _facts(db, tenant_id, login_id)
    except LookupError:
        return REFUSE, "what this login belongs to could not be read"
    for level in _LEVELS:
        here = [r for r in rules if r.scope in level]
        hits = [r for r in here if facts.get(r.scope) == r.target_ref]
        if hits:
            refused = [r for r in hits if not r.allow]
            rule = (refused or hits)[0]
            return PAGE if rule.allow else REFUSE, f"{rule.scope} rule: {rule.grounds}"
        # a refusal that can't be checked is not passed over
        if any(not r.allow and r.scope not in facts for r in here):
            return REFUSE, f"a refusal rule by {level[0]} could not be checked"
    return None


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo:
        return value
    return value.replace(tzinfo=UTC)


def _clients(
    db: Session, tenant_id: UUID, connections: set[str], oldest: datetime
) -> set[str] | None:
    """What every sign-in server in use accepts; None where one isn't known."""
    found: set[str] = set()
    for connection in sorted(connections):
        policy = db.scalar(
            select(SendPolicy).where(
                SendPolicy.tenant_id == tenant_id,
                SendPolicy.connection == connection,
            )
        )
        read = None if policy is None else _aware(policy.clients_read_at)
        listed = [] if read is None else json.loads(policy.clients or "[]")
        if read is None or read < oldest or not listed:
            return None
        found.update(_address(one) for one in listed)
    return found if connections else None


def missing_routers(
    db: Session, tenant_id: UUID, old: str, new: str, oldest: datetime
) -> str:
    """Why routers asking ``old`` can't be relied on to ask ``new``, or ""."""
    before = _clients(db, tenant_id, {old}, oldest)
    after = _clients(db, tenant_id, {new}, oldest)
    if before is None or after is None:
        return "which routers the two servers accept is not known"
    missing = sorted(before - after)
    if missing:
        return f"the new server does not list {missing[0]}"[:200]
    return ""


def router_why(
    db: Session,
    tenant_id: UUID,
    *,
    listed: str,
    connections: set[str],
    valid: timedelta,
    since: datetime,
    now: datetime,
) -> str:
    """Why the routers can't be relied on, or ""."""
    said = seen_servers(db, tenant_id, since)
    if said is None:
        return "where customers sign in is not known"
    seen, recorded = said
    accepted = _clients(db, tenant_id, connections, now - valid)
    if accepted is None:
        return "what the sign-in server accepts is not known"
    routers = _routers(db, tenant_id)
    counted = [r for r in routers if r.takes_sign_ins != SignIns.NO]
    if not counted:
        return "no router takes sign-ins"
    ours = {_of(router): router for router in routers if _of(router)}
    taking = {_of(router) for router in counted}
    for address in sorted(seen - taking):
        if address in ours:
            ref = ours[address].device_ref
            return f"{ref} is said to take no sign-ins but sessions were seen"[:200]
        return f"sign-ins seen at {address or 'no address'}: no router of ours"[:200]
    for address in sorted((recorded | accepted) - set(ours)):
        return f"the sign-in server knows {address}: no router of ours"[:200]
    for router in counted:
        read = _aware(router.message_page_checked_at)
        if read is None or now - read > valid or router.message_page_list != listed:
            return f"{router.device_ref} has not been read lately"[:200]
        if not router.gives_no_ipv6:
            return f"{router.device_ref}: nobody has said it gives no IPv6"[:200]
        if router.message_page_missing:
            return f"{router.device_ref}: {router.message_page_missing}"[:200]
    return ""


def decide(
    db: Session,
    *,
    tenant_id: UUID,
    login_id: str,
    company: str,
    routers: Callable[[], str],
) -> tuple[str, str]:
    """``(form, why)`` for a switch-off for non-payment. ``company`` is the
    setting; anything unknown in it refuses. "remove" is not ruled on."""
    if company == "remove":
        return "remove", "the company setting"
    form = PAGE if company == PAGE else REFUSE
    form, why = _ruled(db, tenant_id, login_id) or (form, "the company setting")
    if form == PAGE and (unready := routers()):
        return REFUSE, unready
    return form, why


def judge(
    nat: Sequence[Mapping[str, Any]],
    filters: Sequence[Mapping[str, Any]],
    listed: str,
) -> str:
    """What the router's reported rows lack for the blocked list, or "". The
    rows are in the router's order. A condition not known to be harmless, or
    one the reading left out, means not ready."""

    def on(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
        out = []
        for row in rows:
            fields = dict(row.get("fields") or {})
            if fields.get("disabled") != "true":
                fields["left_out"] = tuple(row.get("left_out") or ())
                out.append(fields)
        return out

    def plain(rule: Mapping[str, Any]) -> bool:
        extra = {k for k, v in rule.items() if v} - _HARMLESS - {"left_out"}
        if rule.get("connection-nat-state") == "!dstnat":
            extra.discard("connection-nat-state")
        return not extra and not rule["left_out"]

    def past(rule: Mapping[str, Any]) -> bool:
        """Whether it may let the blocked list through."""
        source = str(rule.get("src-address-list", ""))
        # running connections too: the block stands above every way past
        if rule.get("action") not in _PASSES:
            return False
        if source.startswith("!"):
            return source[1:] != listed
        return source in ("", listed)

    def small(said: str) -> bool:
        """One address or a small range."""
        try:
            return ip_network(said, strict=False).num_addresses <= 256
        except ValueError:
            return False

    def stops(rule: Mapping[str, Any]) -> bool:
        return rule.get("action") in _BLOCKS and plain(rule)

    def held_in(chain: list[Mapping[str, Any]]) -> bool:
        for rule in chain:
            if stops(rule) and not rule.get("dst-address-list"):
                return rule.get("src-address-list", listed) == listed
            if rule.get("action") == "accept":
                only = str(rule.get("dst-address-list", ""))
                if not (
                    (only and not only.startswith("!"))
                    or small(str(rule.get("dst-address", "")))
                    or rule.get("dst-port") == "53"
                ):
                    return False
            elif rule.get("action") in _PASSES:
                return False
        return False

    if not any(
        r.get("chain") == "dstnat"
        and r.get("action") in ("dst-nat", "redirect")
        and r.get("src-address-list") == listed
        and "invalid" not in r["left_out"]
        for r in on(nat)
    ):
        return "no redirect to the message page"
    rows = on(filters)
    for rule in (r for r in rows if r.get("chain") == "forward"):
        mine = rule.get("src-address-list") == listed and str(
            rule.get("dst-address-list") or "!"
        ).startswith("!")
        if mine and stops(rule):
            return ""
        if (
            mine
            and rule.get("action") == "jump"
            and plain(rule)
            and held_in([r for r in rows if r.get("chain") == rule.get("jump-target")])
        ):
            return ""
        if past(rule):
            return "a rule above lets the blocked list past"
    return "nothing stops the blocked list going elsewhere"


def in_use(db: Session, tenant_id: UUID, company: str) -> bool:
    if company == PAGE:
        return True
    return (
        db.scalar(
            select(MessagePageRule.id)
            .where(
                MessagePageRule.tenant_id == tenant_id,
                MessagePageRule.is_active.is_(True),
                MessagePageRule.allow.is_(True),
            )
            .limit(1)
        )
        is not None
    )


def _router(db: Session, tenant_id: UUID, access_id: UUID) -> DeviceAccess:
    return db.scalar(
        select(DeviceAccess).where(
            DeviceAccess.tenant_id == tenant_id, DeviceAccess.id == access_id
        )
    )


def check_routers(
    open_session: Any,
    carrier: Any,
    tenant_id: UUID,
    *,
    company: str,
    listed: str,
    valid: timedelta,
    now: datetime,
    most: int,
) -> int:
    """Reads the routers not read lately. Reads only; a router that doesn't
    answer keeps its last reading until that is too old."""
    session: AbstractContextManager[Session] = open_session()
    with session as db:
        if not in_use(db, tenant_id, company):
            return 0
        due = [
            (row.id, row.connection, row.address)
            for row in db.scalars(
                select(DeviceAccess)
                .where(
                    DeviceAccess.tenant_id == tenant_id,
                    DeviceAccess.device_type.in_(kinds.codes("router")),
                    DeviceAccess.takes_sign_ins.is_(None)
                    | (DeviceAccess.takes_sign_ins != SignIns.NO),
                    DeviceAccess.custody != Custody.OFF_SERVICE,
                    DeviceAccess.message_page_checked_at.is_(None)
                    | (DeviceAccess.message_page_checked_at < now - valid / 2)
                    | DeviceAccess.message_page_list.is_distinct_from(listed),
                )
                # the one tried longest ago first, so none waits for ever
                .order_by(
                    DeviceAccess.message_page_tried_at.asc().nulls_first(),
                    DeviceAccess.id,
                )
                .limit(most)
            )
        ]
    read = 0
    for access_id, connection, address in due:
        base = {"device_address": address} if address else {}
        with open_session() as db:
            _router(db, tenant_id, access_id).message_page_tried_at = now
        try:
            rows = [
                carrier.read(
                    open_session,
                    tenant_id,
                    connection,
                    "router.row.read.v1",
                    {**base, "resource": resource},
                ).get("rows")
                or ()
                for resource in ("firewall_nat", "firewall_filter")
            ]
        except LookupError:
            continue
        with open_session() as db:
            router = _router(db, tenant_id, access_id)
            router.message_page_checked_at = now
            router.message_page_missing = judge(rows[0], rows[1], listed) or None
            router.message_page_list = listed
        read += 1
    return read


def read_clients(
    open_session: Any,
    carrier: Any,
    tenant_id: UUID,
    *,
    company: str,
    connections: set[str],
    valid: timedelta,
    now: datetime,
    always: bool = False,
) -> None:
    """What each sign-in server accepts, read when the last reading is half
    old. A server that doesn't answer keeps it until it is too old."""
    session: AbstractContextManager[Session] = open_session()
    with session as db:
        if not (always or in_use(db, tenant_id, company)):
            return
        due = []
        for connection in sorted(connections):
            read = _aware(
                sending.policy_made(db, tenant_id, connection).clients_read_at
            )
            if read is None or read < now - valid / 2:
                due.append(connection)
    for connection in due:
        try:
            said = carrier.read(
                open_session,
                tenant_id,
                connection,
                "network.sign_in_clients.read.v1",
                {},
            )
        except LookupError:
            continue
        with open_session() as db:
            policy = sending.policy_made(db, tenant_id, connection)
            policy.clients = json.dumps(list(said.get("clients") or ()))
            policy.clients_read_at = now


__all__ = [
    "LOGIN_SCOPES",
    "SIGN_IN_SERVERS",
    "note_seen",
    "seen_servers",
    "answered",
    "check_routers",
    "decide",
    "in_use",
    "judge",
    "read_clients",
    "router_why",
    "targets",
]
