"""The pages, forms and actions of services. Installing, moving and ending are
actions; nothing is edited by hand."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.dataset_query import computed, one_of
from dotmac_kernel.datasets import Use, accounts_of
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.doctype_resource import LinkedActions, resource
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldError,
    FieldErrors,
    FilterSpec,
    ListContext,
    TabSpec,
    Worked,
)
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import CUSTOMER, STAFF, LocalizedText
from sqlalchemy import select

from dotmac_services import acceptance, ports
from dotmac_services.connection import lines, said
from dotmac_services.contracts import (
    Acceptance,
    CauseKind,
    CauseSource,
    Conflict,
    ServiceStatus,
    SubscriptionFacts,
)
from dotmac_services.definitions import ACCEPT, CONTROL, OVERRIDE, WRITE
from dotmac_services.jobs import not_recorded
from dotmac_services.models import (
    ServiceCause,
    ServiceInstance,
    ServiceLifecycleEvent,
    ServiceOutage,
)
from dotmac_services.rules import status_of, subscription_causes
from dotmac_services.running import (
    create_from_subscription,
    end_override,
    follow_subscription,
    get_service,
    installed,
    kept_on,
    lacks_login,
    lift_cause,
    make_login,
    moved,
    not_put_back_yet,
    not_stopped_yet,
    open_causes,
    override,
    put_back_by_hand,
    raise_cause,
    replan,
    send_listed_stop,
    stopped_by_hand,
)
from dotmac_services.settings import DEVICE_CHOICES, END_DEVICE, PAUSE_BUTTON

_ADDRESS_RIGHT = "ipam.ip_address.change"
_SUBSCRIPTION_READ = "subscriptions.subscription.read"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"services.{key}", default)


_REFUSED = _word("refused", "This is not possible now")
_RUNS_ALREADY = _word("runs_already", "It runs already: its record is made by itself")
_SUBSCRIPTION_FIRST = _word(
    "end.subscription_first", "Its subscription must end first: tick to end it too"
)


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(name, _word(f"ask.{name}", label), kind, **more)


def _end_of(ctx: ListContext, value: object) -> datetime | None:
    """The end of that day in the company's time zone."""
    if not isinstance(value, date):
        return None
    zone = settings_display(ctx.db, ctx.tenant_id).timezone
    return datetime.combine(value, time(23, 59, 59), tzinfo=zone).astimezone(UTC)


def _now() -> datetime:
    return datetime.now(UTC)


def _do(work: Any) -> None:
    try:
        work()
    except Conflict:
        raise ActionRefused(_REFUSED) from None


def _their_address(ctx: ListContext, customer_id: UUID, chosen: str) -> UUID | None:
    """One of this customer's own addresses, or none."""
    if not chosen:
        return None
    port = ports.places()
    if port is None or not port.of_customer(ctx.db, ctx.tenant_id, customer_id, chosen):
        raise FieldErrors({"address": _REFUSED})
    return UUID(chosen)


class _AnyPlace:
    """Every customer's addresses, searched; the choice is checked on saving."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return self.find(ctx, "")

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        port = ports.places()
        if port is None or not ctx.can("customers.read"):
            return []
        return list(port.search(ctx.db, ctx.tenant_id, words))

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        port = ports.places()
        if port is None or not ctx.can("customers.read"):
            return []
        found = [(v, port.label(ctx.db, ctx.tenant_id, v)) for v in values]
        return [(value, label) for value, label in found if label]

    def more(self, ctx: ListContext) -> bool:
        return len(self.find(ctx, "")) >= 50


class _Subscriptions:
    """Subscriptions searched by number or description. A stop on the account is
    said beside one before its service is made. Any subscription's id is taken,
    also from somebody who may not read them, who is shown no words for it."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return self.find(ctx, "")

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        if not ctx.can(_SUBSCRIPTION_READ):
            return []
        found = ports.subscriptions().find(ctx.db, ctx.tenant_id, words)
        return self.named(ctx, [str(value) for value in found])

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        said = []
        for value in values:
            try:
                wanted = UUID(value)
            except ValueError:
                continue
            facts = ports.subscriptions().facts(ctx.db, ctx.tenant_id, wanted)
            if facts is not None:
                said.append((value, self._words(ctx, value, facts)))
        return said

    def more(self, ctx: ListContext) -> bool:
        return len(self.find(ctx, "")) >= 50

    def _words(self, ctx: ListContext, value: str, facts: SubscriptionFacts) -> str:
        if not ctx.can(_SUBSCRIPTION_READ):
            return value
        words = f"{facts.number or value[:8]} {facts.label}"
        stop = ports.account_stop()
        account = facts.billing_account_id
        if stop is None or account is None or facts.keeps_on:
            return words
        if stop.standing(ctx.db, ctx.tenant_id, account) is None:
            return words
        return f"{words} - this account is stopped: the service will be off"


def _new_service(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        facts = ports.subscriptions().facts(
            ctx.db, ctx.tenant_id, UUID(str(values["subscription"]))
        )
        if facts is None:
            raise FieldErrors({"subscription": _REFUSED})
        waiting = not_recorded(ctx.db, ctx.tenant_id)
        if facts.subscription_id in {found for found, _since in waiting}:
            raise FieldErrors({"subscription": _RUNS_ALREADY})
        row = create_from_subscription(
            ctx.db,
            tenant_id=ctx.tenant_id,
            facts=facts,
            address_id=_their_address(
                ctx, facts.customer_id, str(values.get("address") or "")
            ),
        )
    except (Conflict, ValueError):
        raise ActionRefused(_REFUSED) from None
    return row.id


_STILL_EXPECTED = _word(
    "installed.expected",
    "Still expected: {what}. Finish, check or cancel it, then the installation is "
    "finished by it",
)


def _nothing_expected(ctx: ListContext, row: ServiceInstance) -> None:
    """Paid time must not start before the installer has been."""
    refs = [str(ref) for ref in (row.id, row.subscription_id) if ref is not None]
    if found := ports.expected_work(ctx.db, ctx.tenant_id, refs):
        raise FieldErrors(
            {"why": FieldError(_STILL_EXPECTED, {"what": "; ".join(found[:5])})}
        )


def _installation_follows(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    row = get_service(ctx.db, ctx.tenant_id, UUID(str(record_id)), lock=False)
    _nothing_expected(ctx, row)
    now = _now()
    said: list[str] = []
    if row.installed_at is not None:
        day = company_day(ctx.db, ctx.tenant_id, row.installed_at)
        said.append(f"Installation is already recorded on {day:%d %b %Y}; it stands.")
    elif row.subscription_id is not None:
        said.append("Recorded as installed today.")
        said.extend(ports.start_says(ctx.db, ctx.tenant_id, row.subscription_id, now))
    else:
        said.append("Recorded as installed today.")
    said.append("This cannot be taken back.")
    return Worked(columns=("What follows",), rows=tuple((one,) for one in said))


def _installed(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    why = str(values.get("why") or "").strip()
    if not why:
        raise FieldErrors({"why": _REFUSED})
    _as_shown(ctx, service_id)

    def work() -> None:
        row = get_service(ctx.db, ctx.tenant_id, service_id)
        _nothing_expected(ctx, row)
        now = _now()
        ctx.db.add(
            ServiceLifecycleEvent(
                tenant_id=ctx.tenant_id,
                service_id=row.id,
                from_status=row.status,
                to_status=row.status,
                occurred_at=now,
                reason=f"installed by hand: {why}"[:500],
            )
        )
        row.device_ref = (
            normalize_serial(str(values.get("device") or "")) or row.device_ref
        )
        row.vlan = (
            int(values["service_vlan"]) if values.get("service_vlan") else row.vlan
        )
        installed(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            actor_ref=ctx.actor_id,
            now=now,
        )

    _do(work)


class _Places:
    """The addresses of the customer whose service this is."""

    def __init__(self, record_id: str = "") -> None:
        self.record_id = record_id

    def for_record(self, ctx: ListContext, record_id: str) -> _Places:
        return _Places(record_id)

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        port = ports.places()
        if port is None or not self.record_id:
            return []
        return list(port.of_service(ctx.db, ctx.tenant_id, UUID(self.record_id)))

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        return [said for said in self(ctx) if said[0] in values]

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        return [said for said in self(ctx) if words.lower() in said[1].lower()]

    def more(self, ctx: ListContext) -> bool:
        return False


def _move(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    """A new address: the service waits for no new start, but the move and what
    it changes are recorded and the network is told again."""

    address = str(values["new_address"])
    site = str(values.get("served_site") or "")
    road = ports.move_road()
    if road is not None:
        road(ctx, service_id, address, site)
        return

    def work() -> None:
        row = get_service(ctx.db, ctx.tenant_id, service_id)
        port = ports.places()
        if port is None or port.words(ctx.db, ctx.tenant_id, row.id, address) is None:
            raise FieldErrors({"new_address": _REFUSED})
        fixed = ports.addresses()
        moved(
            ctx.db,
            ctx.tenant_id,
            service_id,
            address_id=UUID(address),
            was_device=row.device_ref,
            was_vlan=row.vlan,
            served_from=None
            if fixed is None or not site
            else fixed.site_name(ctx.db, ctx.tenant_id, UUID(site)),
            actor_ref=ctx.actor_id,
            now=_now(),
        )

    _do(work)


class _Sites:
    """Where customer address ranges are served."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        fixed = ports.addresses()
        return [] if fixed is None else list(fixed.sites(ctx.db, ctx.tenant_id))


def _as_shown(ctx: ListContext, service_id: UUID) -> None:
    """The service locked, and what was shown of it still so."""
    ctx.db.get(ServiceInstance, service_id, with_for_update=True)
    confirm_worked()


def _staff_held(ctx: ListContext, service_id: UUID, refs: tuple[str, ...]) -> Any:
    return [
        cause
        for cause in open_causes(ctx.db, ctx.tenant_id, service_id)
        if cause.source == CauseSource.STAFF and cause.source_ref in refs
    ]


def _staff_cause(kind: CauseKind, ref: str) -> Any:
    def command(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
        _as_shown(ctx, service_id)
        if kind == CauseKind.HOLD:
            held = _staff_held(ctx, service_id, (ref,))
            # held with the same end already: nothing would change
            if held and held[0].planned_end == _end_of(ctx, values.get("until")):
                raise ActionRefused(_REFUSED)
        _do(
            lambda: raise_cause(
                ctx.db,
                tenant_id=ctx.tenant_id,
                service_id=service_id,
                kind=kind,
                source=CauseSource.STAFF,
                source_ref=ref,
                actor_ref=ctx.actor_id,
                now=_now(),
                planned_end=_end_of(ctx, values.get("until")),
                note=str(values["why"]),
            )
        )

    return command


def _lift(*refs: str) -> Any:
    def command(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
        _as_shown(ctx, service_id)
        if not _staff_held(ctx, service_id, refs):
            raise ActionRefused(_REFUSED)

        def work() -> None:
            for ref in refs:
                lift_cause(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    service_id=service_id,
                    source=CauseSource.STAFF,
                    source_ref=ref,
                    actor_ref=ctx.actor_id,
                    now=_now(),
                )

        _do(work)

    return command


def _override(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    until = _end_of(ctx, values.get("until"))
    if until is None:
        raise FieldErrors({"until": _REFUSED})
    _do(
        lambda: override(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            until=until,
            reason=str(values["why"]),
            actor_ref=ctx.actor_id,
            now=_now(),
        )
    )


def _end_override(
    ctx: ListContext, service_id: UUID, values: Mapping[str, Any]
) -> None:
    _do(
        lambda: end_override(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            actor_ref=ctx.actor_id,
            now=_now(),
        )
    )


def _ranges(ctx: ListContext) -> list[tuple[str, str]]:
    port = ports.addresses()
    return [] if port is None else port.ranges(ctx.db, ctx.tenant_id)


def _address_port(ctx: ListContext) -> ports.Addresses:
    """The service's right and the address right, both."""
    port = ports.addresses()
    if port is None or not ctx.can(_ADDRESS_RIGHT):
        raise ActionRefused(_REFUSED)
    return port


def _give_address(
    ctx: ListContext, service_id: UUID, values: Mapping[str, Any]
) -> None:
    port = _address_port(ctx)
    row = get_service(ctx.db, ctx.tenant_id, service_id)
    try:
        row.fixed_address = port.give(
            ctx.db, ctx.tenant_id, row.id, row.customer_id, UUID(str(values["range"]))
        )
    except (ports.AddressRefused, ValueError):
        raise ActionRefused(_REFUSED) from None
    replan(ctx.db, ctx.tenant_id, row.id, actor_ref=ctx.actor_id, now=_now())


def _prefix_ranges(ctx: ListContext) -> list[tuple[str, str]]:
    port = ports.addresses()
    return [] if port is None else port.prefix_ranges(ctx.db, ctx.tenant_id)


def _give_prefix(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    port = _address_port(ctx)
    row = get_service(ctx.db, ctx.tenant_id, service_id)
    try:
        row.delegated_range = port.give_prefix(
            ctx.db, ctx.tenant_id, row.id, row.customer_id, UUID(str(values["range"]))
        )
    except (ports.AddressRefused, ValueError):
        raise ActionRefused(_REFUSED) from None
    replan(ctx.db, ctx.tenant_id, row.id, actor_ref=ctx.actor_id, now=_now())


def _take_address(
    ctx: ListContext, service_id: UUID, values: Mapping[str, Any]
) -> None:
    port = _address_port(ctx)
    row = get_service(ctx.db, ctx.tenant_id, service_id)
    try:
        port.release(ctx.db, ctx.tenant_id, row.id, str(values["why"]), keep_left=True)
    except ports.AddressRefused:
        raise ActionRefused(_REFUSED) from None
    row.fixed_address = row.delegated_range = None
    replan(ctx.db, ctx.tenant_id, row.id, actor_ref=ctx.actor_id, now=_now())


class _Fetch:
    """The setting's choice comes first, so it is what an empty answer means."""

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        first = str(
            resolve_value(
                ctx.db, END_DEVICE.domain, END_DEVICE.key, tenant_id=ctx.tenant_id
            )
        ).strip()
        said = (
            ("visit", "A visit fetches it"),
            ("brings", "The customer brings it"),
            ("keep", "They keep it"),
        )
        return sorted(said, key=lambda one: one[0] != first)


def _runs_on(ctx: ListContext, row: ServiceInstance) -> Any:
    """Who keeps its subscription, while that has not ended."""
    keeper = ports.subscriptions()
    facts = keeper.facts(ctx.db, ctx.tenant_id, row.subscription_id)
    if facts is None or subscription_causes(facts.status, facts.causes).get("ended"):
        return None
    return keeper


def _contract_day(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What staff read before they end a service a contract still holds. It
    warns and never refuses: the reason they give stands in the history."""
    row = get_service(ctx.db, ctx.tenant_id, UUID(record_id))
    # said of each service also when many are ended at once
    plain = Worked(
        columns=("Now", "After"),
        rows=((row.status.value.capitalize(), "Terminated"),),
    )
    if row.subscription_id is None:
        return plain
    if not values.get("end_subscription") and _runs_on(ctx, row) is not None:
        return Worked(
            columns=("Now", "After"),
            rows=((row.status.value.capitalize(), "Not ended: subscription runs"),),
        )
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    held = ports.contract_day(ctx.db, ctx.tenant_id, row.subscription_id, today)
    if held is None or today >= held:
        return plain
    return Worked(
        columns=("Before the contract's day", "Contract's last day"),
        rows=((f"Ends {today:%d %B %Y}", f"{held:%d %B %Y}"),),
    )


def _end(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    """A service whose subscription runs is ended by ending that, so it is not
    charged on. Asked for together, the subscription's own command does it under
    the asker's own right, and the service follows."""
    _as_shown(ctx, service_id)
    row = get_service(ctx.db, ctx.tenant_id, service_id)
    why = str(values["why"])
    fetch = str(values.get("fetch") or "")
    if fetch in DEVICE_CHOICES:
        row.device_return = fetch
    if row.subscription_id is not None:
        keeper = _runs_on(ctx, row)
        if keeper is not None:
            if not values.get("end_subscription"):
                raise ActionRefused(_SUBSCRIPTION_FIRST)
            keeper.end(ctx, row.subscription_id, why)
            follow_subscription(
                ctx.db,
                tenant_id=ctx.tenant_id,
                subscription_id=row.subscription_id,
                actor_ref=ctx.actor_id,
                now=_now(),
            )
            return
    _do(
        lambda: raise_cause(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            kind=CauseKind.END,
            source=CauseSource.STAFF,
            source_ref="ended",
            actor_ref=ctx.actor_id,
            now=_now(),
            note=why,
        )
    )


def _status(record: Mapping[str, Any]) -> str:
    held = record.get("status")
    return str(getattr(held, "value", held))


def _not_ended(record: Mapping[str, Any]) -> bool:
    return _status(record) != ServiceStatus.TERMINATED.value


def _ordered(record: Mapping[str, Any]) -> bool:
    return _status(record) == ServiceStatus.ORDERED.value


def _to_put_back(record: Mapping[str, Any]) -> bool:
    return bool(record.get("put_back_due"))


def _put_back(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: put_back_by_hand(
            ctx.db, tenant_id=ctx.tenant_id, service_id=service_id, now=_now()
        )
    )


def _to_stop(record: Mapping[str, Any]) -> bool:
    return bool(record.get("stop_due"))


def _noted_put_back(record: Mapping[str, Any]) -> bool:
    return bool(record.get("put_back_done_at"))


def _noted_stopped(record: Mapping[str, Any]) -> bool:
    return bool(record.get("stopped_by_hand_at")) and (
        _status(record) != ServiceStatus.ACTIVE.value
    )


def _name_of(ctx: ListContext) -> str:
    """Kept as the person's name: the page shows it."""
    person = ctx.db.get(Party, UUID(str(ctx.actor_id)))
    return str(person.display_name) if person else str(ctx.actor_id)


def _stopped(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: stopped_by_hand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            actor_ref=_name_of(ctx),
            now=_now(),
        )
    )


def _send_stop(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    _as_shown(ctx, service_id)
    _do(
        lambda: send_listed_stop(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service_id,
            actor_ref=str(ctx.actor_id),
            now=_now(),
        )
    )


def _stop_after(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    row = get_service(ctx.db, ctx.tenant_id, UUID(str(record_id)))
    if not row.stop_due or row.status != ServiceStatus.TERMINATED:
        raise ActionRefused(_REFUSED)
    return Worked(columns=("Service", "After"), rows=((row.label, "Stop sent"),))


def _to_send(record: Mapping[str, Any]) -> bool:
    return _to_stop(record) and _status(record) == ServiceStatus.TERMINATED.value


def _not_stopped(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    _do(lambda: not_stopped_yet(ctx.db, tenant_id=ctx.tenant_id, service_id=service_id))


def _not_put_back(
    ctx: ListContext, service_id: UUID, values: Mapping[str, Any]
) -> None:
    _do(
        lambda: not_put_back_yet(ctx.db, tenant_id=ctx.tenant_id, service_id=service_id)
    )


_WHY = _ask("why", "Reason", "textarea", required=True)
_UNTIL = _ask("until", "Until", "date", value_type="date")
_PLACE = (
    _ask("device", "Device"),
    _ask("service_vlan", "VLAN", "number", value_type="integer"),
)


def _served_now(ctx: ListContext, service_id: str) -> Mapping[str, str]:
    """Where the service is served from, covered by the version of the move
    form, which refuses a second save of a stale one. It is no question: the new
    address and its place are chosen."""
    row = get_service(ctx.db, ctx.tenant_id, UUID(str(service_id)), lock=False)
    return {"served_from": row.served_from_ref or ""}


def _do_action(
    code: str,
    label: str,
    right: str,
    command: Any,
    *ask: ActionField,
    when: Any = _not_ended,
    covers: Any = None,
    works_out: Any = None,
    bulk: Literal[False, "each"] = False,
    refusals: tuple[LocalizedText, ...] = (),
) -> Any:
    """``bulk``: also over many chosen services, each previewed, then done and
    recorded by itself under the same right."""
    return action(
        code,
        _word(code, label),
        right,
        command,
        ask=ask,
        covers=covers,
        works_out=works_out,
        confirm=None if ask and not bulk else _word(f"{code}.confirm", f"{label}?"),
        bulk=bulk,
        applies_to=when,
        unavailable=_REFUSED,
        refusals=(_REFUSED, _SUBSCRIPTION_FIRST, *refusals),
    )


def _without_login(ctx: ListContext) -> list[ServiceInstance]:
    rows = ctx.db.scalars(
        select(ServiceInstance)
        .where(
            ServiceInstance.tenant_id == ctx.tenant_id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
        .order_by(ServiceInstance.id)
    )
    return [row for row in rows if lacks_login(ctx.db, row)]


def _logins_to_make(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """The number first, and the first of the services by name."""
    found = _without_login(ctx)
    if not found:
        raise ActionRefused(_REFUSED)
    return Worked(
        columns=("Service",),
        rows=tuple((row.label or str(row.id)[:8],) for row in found[:200]),
        totals=(("Logins to make", Decimal(len(found))),),
    )


def _make_logins(ctx: ListContext, values: Mapping[str, Any]) -> None:
    confirm_worked()
    for row in _without_login(ctx):
        make_login(ctx.db, row)


def _held_after(*, hold: bool) -> Any:
    """What staff's hold, or its release, would leave one service in."""

    def works_out(
        ctx: ListContext, record_id: str, values: Mapping[str, Any]
    ) -> Worked:
        row = get_service(ctx.db, ctx.tenant_id, UUID(str(record_id)))
        if not hold and not _staff_held(ctx, row.id, ("hold",)):
            raise ActionRefused(_REFUSED)
        causes = [
            c.kind
            for c in open_causes(ctx.db, ctx.tenant_id, row.id)
            if hold or not (c.source == CauseSource.STAFF and c.source_ref == "hold")
        ]
        if hold:
            causes.append(CauseKind.HOLD)
        after = status_of(
            started=row.activated_at is not None,
            ended=row.terminated_at is not None,
            open_causes=causes,
            overridden=False,
            keeps_on=kept_on(ctx.db, row),
        )
        return Worked(
            columns=("Now", "After"),
            rows=((row.status.value.capitalize(), after.value.capitalize()),),
        )

    return works_out


def _connection_now(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What is on record now, read and shown; the press itself changes nothing."""
    row = get_service(ctx.db, ctx.tenant_id, UUID(str(record_id)))
    found = lines(ctx.db, ctx.tenant_id, row, staff=True, holds=ctx.can)
    return Worked(columns=("On record", "Says"), rows=tuple(found))


def _checked(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
    """Nothing is sent and nothing is changed."""
    _as_shown(ctx, service_id)


def _pause_drawn(ctx: ListContext) -> bool:
    return bool(
        resolve_value(
            ctx.db, PAUSE_BUTTON.domain, PAUSE_BUTTON.key, tenant_id=ctx.tenant_id
        )
    )


def _visit_said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """ "We're planning your visit", then the offered or agreed time, from
    whoever does visits."""
    rows = db.execute(
        select(ServiceInstance.id, ServiceInstance.subscription_id).where(
            ServiceInstance.tenant_id == scope.tenant_id,
            ServiceInstance.id.in_(ids),
        )
    ).all()
    return ports.expected(
        db,
        scope.tenant_id,
        {
            key: [str(ref) for ref in (key, subscription) if ref is not None]
            for key, subscription in rows
        },
    )


def _renewal_said(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(
            ServiceInstance.id,
            ServiceInstance.subscription_id,
            ServiceInstance.customer_id,
        ).where(
            ServiceInstance.tenant_id == scope.tenant_id,
            ServiceInstance.id.in_(ids),
            ServiceInstance.subscription_id.is_not(None),
        )
    )
    rows = rows.all()
    # amounts: the customer's need "money", or the staff's right to billing
    paying: set[Any] = set()
    if viewer.audience == CUSTOMER:
        theirs = accounts_of(CUSTOMER, viewer.person_id, "money")
        if theirs is not None:
            paying = set(db.scalars(theirs))
    staff = viewer.audience == STAFF and viewer.holds("billing.account.read")
    return {
        service: said
        for service, subscription, account in rows
        if (
            said := ports.renewal_said(
                db,
                scope.tenant_id,
                subscription,
                amounts=staff or account in paying,
            )
        )
    }


_NOT_WAITING = _word("accept.not_waiting", "It isn't waiting for that any more")
_NOTE = _ask("note", "Note", "textarea")


def _care(was: Acceptance, now_is: Acceptance, *, needs_words: bool) -> Any:
    def command(ctx: ListContext, service_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            acceptance.say(
                get_service(ctx.db, ctx.tenant_id, service_id),
                was=was,
                now_is=now_is,
                by=_name_of(ctx),
                words=str(values.get("why" if needs_words else "note") or ""),
                now=_now(),
                needs_words=needs_words,
            )
        except Conflict:
            raise ActionRefused(_NOT_WAITING) from None

    return command


def _stands(state: Acceptance) -> Any:
    def stands(record: Mapping[str, Any]) -> bool:
        held = record.get("acceptance")
        return str(getattr(held, "value", held)) == state.value

    return stands


def _before_acceptance(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What is so now; a missing one is said and refuses nothing."""
    row = get_service(ctx.db, ctx.tenant_id, UUID(str(record_id)), lock=False)
    return Worked(
        columns=("Before accepting", "Now"),
        rows=tuple(acceptance.so_now(ctx.db, row)),
    )


SERVICE = resource(
    ServiceInstance,
    asks_rights=rights_where_installed(
        "billing.account.read",
        "ipam.ip_address.change",
        # the outages the connection's lines name
        "services.service_outage.read",
    ),
    # the subscription's own press: its rights and limits decide
    own_linked=(
        LinkedActions("subscription_id", ("pause",), offered=_pause_drawn),
        # the way back always stands on the paused service itself
        LinkedActions("subscription_id", ("resume",)),
    ),
    create=_new_service,
    changes=False,
    ask=(
        _ask(
            "subscription",
            "Subscription",
            "select",
            required=True,
            options=_Subscriptions(),
        ),
        ActionField(
            "address",
            _word("ask.address", "Installation address"),
            "select",
            options=_AnyPlace(),
        ),
    ),
    refusals=(_REFUSED, _SUBSCRIPTION_FIRST),
    computed=(
        computed("visit_said", "Visit", _visit_said),
        computed("renewal_said", "Renewal", _renewal_said),
        computed(
            "before_acceptance",
            "Before acceptance",
            acceptance.said,
            # whether the customer paid is for who accepts, not who reads services
            permission=ACCEPT,
            uses=Use.PAGE,
        ),
        computed("connection_said", "Check my connection", said, uses=Use.PAGE),
    ),
    tabs=(
        TabSpec("all", _word("tab.all", "All")),
        TabSpec(
            "care",
            _word("tab.care", "Waiting for customer care"),
            {"acceptance": "waiting"},
            always=False,
        ),
        TabSpec(
            "put_back",
            _word("tab.put_back", "To put back by hand"),
            {"put_back_due": "true"},
            always=False,
        ),
        TabSpec(
            "stop",
            _word("tab.stop", "To stop by hand"),
            {"stop_due": "true", "stop_old": "false"},
            always=False,
        ),
        TabSpec(
            "stop_old",
            _word("tab.stop_old", "To stop, ended long ago"),
            {"stop_old": "true"},
            always=False,
        ),
    ),
    actions=(
        action(
            "make_logins",
            _word("make_logins", "Make the missing logins"),
            CONTROL,
            _make_logins,
            on="list",
            works_out=_logins_to_make,
            confirm=_word(
                "make_logins.confirm",
                "Make a login for each of these? A login made here stands in the "
                "way of bringing in the real one.",
            ),
            when=lambda ctx: ports.logins() is not None,
            refusals=(_REFUSED,),
        ),
        _do_action(
            "check_connection",
            "Check my connection",
            WRITE,
            _checked,
            works_out=_connection_now,
        ),
        _do_action(
            "installed",
            "Installation finished",
            WRITE,
            _installed,
            *_PLACE,
            _WHY,
            when=_ordered,
            works_out=_installation_follows,
            refusals=(_STILL_EXPECTED,),
        ),
        _do_action(
            "accept",
            "Accept",
            ACCEPT,
            _care(Acceptance.WAITING, Acceptance.ACCEPTED, needs_words=False),
            _NOTE,
            when=_stands(Acceptance.WAITING),
            works_out=_before_acceptance,
            refusals=(_NOT_WAITING,),
        ),
        _do_action(
            "needs_attention",
            "Needs attention",
            ACCEPT,
            _care(Acceptance.WAITING, Acceptance.NEEDS_ATTENTION, needs_words=True),
            _WHY,
            when=_stands(Acceptance.WAITING),
            refusals=(_NOT_WAITING,),
        ),
        _do_action(
            "solved",
            "Solved",
            ACCEPT,
            _care(Acceptance.NEEDS_ATTENTION, Acceptance.WAITING, needs_words=True),
            _WHY,
            when=_stands(Acceptance.NEEDS_ATTENTION),
            refusals=(_NOT_WAITING,),
        ),
        _do_action(
            "move",
            "Move",
            WRITE,
            _move,
            ActionField(
                "new_address",
                _word("ask.new_address", "New address"),
                "select",
                required=True,
                options=_Places(),
            ),
            ActionField(
                "served_site",
                _word("ask.served_site", "New place served from"),
                "select",
                options=_Sites(),
            ),
            covers=_served_now,
        ),
        _do_action(
            "pause",
            "Pause on request",
            CONTROL,
            _staff_cause(CauseKind.ASKED, "asked"),
            _WHY,
            _UNTIL,
        ),
        _do_action("resume", "Resume", CONTROL, _lift("asked")),
        _do_action(
            "fault",
            "Off for a fault",
            CONTROL,
            _staff_cause(CauseKind.FAULT, "fault"),
            _WHY,
            _UNTIL,
        ),
        _do_action("fault_over", "Fault over", CONTROL, _lift("fault")),
        _do_action(
            "breach",
            "Off for a breach",
            CONTROL,
            _staff_cause(CauseKind.BREACH, "breach"),
            _WHY,
            _UNTIL,
        ),
        _do_action("breach_over", "Lift the breach", CONTROL, _lift("breach")),
        _do_action(
            "hold",
            "Hold by staff",
            CONTROL,
            _staff_cause(CauseKind.HOLD, "hold"),
            _WHY,
            _UNTIL,
            works_out=_held_after(hold=True),
            bulk="each",
        ),
        _do_action(
            "release_hold",
            "Release the hold",
            CONTROL,
            _lift("hold"),
            works_out=_held_after(hold=False),
            bulk="each",
        ),
        _do_action(
            "override",
            "Keep on",
            OVERRIDE,
            _override,
            _WHY,
            _ask("until", "Until", "date", required=True, value_type="date"),
        ),
        _do_action("end_override", "Stop keeping on", OVERRIDE, _end_override),
        _do_action(
            "give_address",
            "Give a fixed address",
            CONTROL,
            _give_address,
            ActionField(
                "range",
                _word("ask.range", "From range"),
                "select",
                required=True,
                options=_ranges,
            ),
        ),
        _do_action(
            "give_prefix",
            "Give an IPv6 range",
            CONTROL,
            _give_prefix,
            ActionField(
                "range",
                _word("ask.range", "From range"),
                "select",
                required=True,
                options=_prefix_ranges,
            ),
        ),
        _do_action(
            "take_address", "Take the addresses back", CONTROL, _take_address, _WHY
        ),
        _do_action(
            "put_back", "Put back by hand", CONTROL, _put_back, when=_to_put_back
        ),
        _do_action(
            "not_put_back",
            "Not put back yet",
            CONTROL,
            _not_put_back,
            when=_noted_put_back,
        ),
        _do_action(
            "send_stop",
            "Send the stop to the network",
            CONTROL,
            _send_stop,
            when=_to_send,
            works_out=_stop_after,
            bulk="each",
        ),
        _do_action(
            "stopped_by_hand", "Checked, it is off", CONTROL, _stopped, when=_to_stop
        ),
        _do_action(
            "not_stopped",
            "It is not off after all",
            CONTROL,
            _not_stopped,
            when=_noted_stopped,
        ),
        _do_action(
            "end",
            "End service",
            CONTROL,
            _end,
            ActionField(
                "end_subscription",
                _word("ask.end_subscription", "End its subscription too"),
                "checkbox",
            ),
            ActionField(
                "fetch",
                _word("ask.fetch", "Fetch the device"),
                "select",
                options=_Fetch(),
            ),
            _WHY,
            works_out=_contract_day,
            bulk="each",
        ),
    ),
)
CAUSE = resource(ServiceCause)
OUTAGE = resource(
    ServiceOutage,
    saved_filters=(
        one_of(
            "state",
            now=ServiceOutage.ended_at.is_(None),
            over=ServiceOutage.ended_at.is_not(None),
        ),
    ),
    # a record filter, so whoever keeps outages can list them on an outage
    filter_words=(
        FilterSpec(
            "state",
            LocalizedText("services.filter.outage_state", "Now or over"),
            options=(
                ("now", LocalizedText("services.outage.now", "Now")),
                ("over", LocalizedText("services.outage.over", "Over")),
            ),
        ),
        FilterSpec(
            "service_id",
            LocalizedText("services.filter.outage_service", "Service"),
            record="service",
        ),
        FilterSpec(
            "customer_id",
            LocalizedText("services.filter.outage_customer", "Customer"),
            record="customer",
        ),
        FilterSpec(
            "incident_id",
            LocalizedText("services.filter.outage", "Outage record"),
            record="incident",
        ),
    ),
)
RESOURCES = (SERVICE, CAUSE, OUTAGE)

__all__ = ["CAUSE", "OUTAGE", "RESOURCES", "SERVICE"]
