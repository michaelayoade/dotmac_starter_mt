"""Subscribers for a period, by place and plan: whose service is running, paused
or suspended on its last day, and who was gained, lost or returned in it.

Which of the three count as subscribers is a setting. A past period is read as
it stood at its end: each subscription's days and holder and each customer's
main address from the audit (``record_as_it_stood``), the plan from the version
recorded by then, gained and lost from their movement lines. Before anything was
kept it says so. Running, paused and suspended are the service's own state on
that day where a module keeps services (``STATES_POINT``), since an unpaid
service is stopped there and not on the subscription; a service entered only
after that day, or whose state isn't known, is shown apart and not counted. The
regulator's file is a layout made on the page over the second data object, and
only for a period that is over.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_customers import main_areas_on
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import partner
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.measures import Measure
from dotmac_kernel.places import Place
from dotmac_kernel.record_as_it_stood import NotKept, as_it_stood
from dotmac_kernel.report_declarations import (
    LayoutExample,
    ReportDefinition,
    ReportShape,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_subscriptions import movements
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    PlanFamily,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.movements import SubscriptionMovement
from dotmac_subscriptions.statuses import ENDED

__all__ = [
    "COUNTED",
    "DATASETS",
    "LAYOUTS",
    "MEASURES",
    "REPORTS",
    "STATES_POINT",
]

_ONE: Final = "subscriptions.subscribers"
_BY_PLACE: Final = "subscriptions.subscribers_by_place"
#: In the order a customer with several services is filed.
_ON: Final = (
    "running",
    "suspended",
    "paused",
    "recorded_later",
    "unknown",
    "no_service",
    "ordered",
    "ended",
)
_STATES: Final = (*_ON, "gained", "lost", "returned")
_LABELS: Final = {
    "recorded_later": "Entered after the day",
    "unknown": "State not known",
    "no_service": "No service yet",
    "ordered": "Ordered, not yet started",
    "ended": "Service ended, subscription still open",
}
#: ``states_on(db, tenant_id, day, subscription_ids=...)`` of whoever keeps the
#: services: rows with ``subscription_id``, ``state`` and ``unknown``.
STATES_POINT: Final = "subscriptions.service_states"
_PART: Final = 5000
_HELD: Final = "subscriptions.subscriber_rows"
_OLDER: Final = "earlier figures come from the reports of the system used before"
_SUSPENDED: Final = ("blocked", "suspended", "stopped", "disabled")


def _counts(state: str, default: bool, said: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=SettingDomain("subscriptions"),
        key=f"subscribers.count_{state}",
        value_type=SettingValueType("boolean"),
        default=default,
        label=f"A customer whose service is {said} counts as a subscriber",
        description=(
            "Read as it is set now: changing it changes the figures of past "
            "periods too. A return already sent stays as the file that was sent."
        ),
    )


COUNTED: Final = {
    "running": _counts("running", True, "running"),
    "paused": _counts("paused", False, "paused"),
    "suspended": _counts("suspended", True, "suspended"),
}
register_specs(list(COUNTED.values()))


def _state(status: str) -> str:
    if status == "paused":
        return "paused"
    return "suspended" if status in _SUSPENDED else "running"


Rows = list[dict[str, Any]]


def _served(services: Iterable[Any]) -> str:
    """One subscription's state by its services."""
    found = {(str(s.state) if s.state else "", str(s.unknown)) for s in services}
    states = {state for state, _why in found}
    for state in ("running", "suspended", "paused"):
        if state in states:
            return state
    if ("", "recorded_later") in found:
        return "recorded_later"
    if "" in states:
        return "unknown"
    return "ended" if "ended" in states else "ordered"


def _services_on(
    db: Session, tenant_id: UUID, day: date, contracts: list[str]
) -> dict[str, str] | None:
    """By contract, for those that have a service; ``None`` where nobody keeps
    services (never switched on is nobody), and the subscription's own state
    then stands."""
    states_on = partner(STATES_POINT)
    if states_on is None:
        return None
    found: dict[str, list[Any]] = {}
    for start in range(0, len(contracts), _PART):
        part = [UUID(one) for one in contracts[start : start + _PART]]
        for row in states_on(db, tenant_id, day, subscription_ids=part):
            found.setdefault(str(row.subscription_id), []).append(row)
    return {contract: _served(rows) for contract, rows in found.items()}


def _entered_later(
    db: Session, tenant_id: UUID, day: date, stood: Mapping[str, Any]
) -> list[tuple[str, str]]:
    """``(contract, customer)`` of those begun by ``day`` and not yet ended
    then, that were recorded only afterwards."""
    row = SubscriptionContract
    found = db.execute(
        select(row.id, row.customer_id).where(
            row.tenant_id == tenant_id,
            row.customer_id.is_not(None),
            row.started_on <= day,
            row.ended_on.is_(None) | (row.ended_on > day),
        )
    )
    return [(str(c), str(who)) for c, who in found.tuples() if str(c) not in stood]


def _complete(db: Session, tenant_id: UUID, start: date | None) -> str:
    """Empty where gained and lost are complete for a period from ``start``."""
    since = db.scalar(
        select(func.min(SubscriptionMovement.history_from)).where(
            SubscriptionMovement.tenant_id == tenant_id
        )
    )
    if since is None:
        return "nothing recorded yet"
    return "" if start and start >= since else f"only from {since:%d %B %Y}"


def _gives_service(db: Session, tenant_id: UUID) -> set[UUID]:
    """The plans whose family says what service they give."""
    found = db.scalars(
        select(Offer.id)
        .join(
            PlanFamily,
            (PlanFamily.tenant_id == Offer.tenant_id)
            & (PlanFamily.id == Offer.family_id),
        )
        .where(Offer.tenant_id == tenant_id, PlanFamily.service_kind != "")
    )
    return set(found)


def _state_of(
    served: Mapping[str, str] | None,
    contract: str,
    status: str,
    needs_service: bool,
) -> str:
    """A plan that gives a service and has none is not running."""
    if served is None:
        return _state(status)
    if contract in served:
        return served[contract]
    return "no_service" if needs_service else _state(status)


def _names(db: Session, model: Any, tenant_id: UUID) -> dict[UUID, str]:
    found = db.execute(select(model.id, model.name).where(model.tenant_id == tenant_id))
    return dict(found.tuples().all())


def _plans_on(db: Session, tenant_id: UUID, moment: datetime) -> dict[str, UUID]:
    """Each service's plan by the last version recorded and in force by then."""
    version, line = SubscriptionContractVersion, SubscriptionContractLine
    rows = db.execute(
        select(version.contract_id, OfferVersion.offer_id)
        .join(
            line,
            (line.tenant_id == version.tenant_id)
            & (line.contract_version_id == version.id),
        )
        .join(OfferVersion, OfferVersion.id == line.offer_version_id)
        .where(
            version.tenant_id == tenant_id,
            version.recorded_at < moment,
            version.starts_at < moment,
        )
        # the newest version is read last and stands
        .order_by(version.version)
    )
    return {str(contract): plan for contract, plan in rows.tuples()}


def _subscribers(db: Session, tenant_id: UUID, query: DatasetQuery) -> Rows:
    """One row for each customer and what is true of them in the period."""
    today: date = query.moment.astimezone(query.zone).date()
    last = min(query.period_end or today, today)
    plans = _names(db, Offer, tenant_id)
    places = _names(db, Place, tenant_id)
    rows: Rows = []

    def add(state: str, key: str, at: date, kind: str, record: UUID,
            place: UUID | None, plan: UUID | None,
            counted: bool = False) -> None:  # fmt: skip
        rows.append(
            {
                "id": key,
                "at": at,
                "record_kind": kind,
                "record": str(record),
                "state": state,
                "counted": counted,
                "place_id": str(place or ""),
                "plan_id": str(plan or ""),
                "place": places.get(place, "") if place else "",
                "plan": plans.get(plan, "") if plan else "",
            }
        )

    counted = {
        state
        for state, spec in COUNTED.items()
        if resolve(db, spec, tenant_id=tenant_id)
    }
    moment = datetime.combine(last + timedelta(1), time(), tzinfo=query.zone)
    try:
        stood = as_it_stood(
            db,
            tenant_id,
            SubscriptionContract.__table__,  # type: ignore[arg-type]
            ("customer_id", "status", "started_on", "ended_on"),
            moment,
            zone=query.zone,
            now=query.moment,
        )
        areas = main_areas_on(db, tenant_id, moment, zone=query.zone, now=query.moment)
    except NotKept as refused:
        raise NotKept(f"{refused}; {_OLDER}") from refused
    #: customer -> state -> (started, contract) of each service then running
    held: dict[str, dict[str, list[tuple[str, str]]]] = {}
    until = last.isoformat()
    open_then: dict[str, dict[str, Any]] = {}
    for contract, row in stood.items():
        started, ended = row["started_on"], row["ended_on"]
        if row["customer_id"] is None or started is None or started > until:
            continue
        if ended <= until if ended else row["status"] in ENDED:
            continue
        open_then[contract] = row
    served = _services_on(db, tenant_id, last, sorted(open_then))
    plan_of = _plans_on(db, tenant_id, moment)
    serving = _gives_service(db, tenant_id)
    for contract, row in open_then.items():
        needs = plan_of.get(contract) in serving
        now_in = _state_of(served, contract, row["status"], needs)
        states = held.setdefault(row["customer_id"], {})
        states.setdefault(now_in, []).append((row["started_on"], contract))
    # entered only after the day, with a first day before it: shown apart
    if moment <= query.moment:
        for contract, customer in _entered_later(db, tenant_id, last, stood):
            states = held.setdefault(customer, {})
            states.setdefault("recorded_later", []).append((until, contract))
    for customer, states in held.items():
        # one customer is one line: in a state that counts where they have one,
        # under the plan started last
        state = min(states, key=lambda x: (x not in counted, _ON.index(x)))
        _started, contract = max(states[state])
        place = areas.get(customer)
        add(state, f"now:{customer}", last, "customer", UUID(customer),
            UUID(place) if place else None, plan_of.get(contract),
            state in counted)  # fmt: skip
    moved = select(SubscriptionMovement).where(
        SubscriptionMovement.tenant_id == tenant_id,
        SubscriptionMovement.handed_over.is_(False),
        SubscriptionMovement.counted_on <= last,
    )
    if query.period_start:
        moved = moved.where(SubscriptionMovement.counted_on >= query.period_start)
    for row in db.scalars(moved):
        key = f"moved:{row.id}"
        add(str(row.happened), key, row.counted_on, "subscriptions.movement",
            row.id, row.area_id, row.plan_id)  # fmt: skip
    return rows


def _rows(db: Session, tenant_id: UUID, query: DatasetQuery) -> Rows:
    """`_subscribers`, worked out once for one question's count and pages."""
    asked = (
        tenant_id,
        query.period_start,
        query.period_end,
        query.zone,
        query.moment,
    )
    held = db.info.get(_HELD)
    if held is None or held[0] != asked:
        held = db.info[_HELD] = (asked, _subscribers(db, tenant_id, query))
    return held[1]


def _by_place(db: Session, tenant_id: UUID, query: DatasetQuery) -> Rows:
    today: date = query.moment.astimezone(query.zone).date()
    if query.period_end is None or query.period_end >= today:
        raise NotKept("the return is for a period that is over: choose one")
    complete = _complete(db, tenant_id, query.period_start)
    counted: dict[str, dict[str, Any]] = {}
    for row in _rows(db, tenant_id, query):
        key = f"{row['place_id']}:{row['plan_id']}"
        line = counted.setdefault(
            key,
            {
                "id": key,
                "place": row["place"],
                "plan": row["plan"],
                "complete": complete,
            }
            | dict.fromkeys((*_STATES, "subscribers"), 0),
        )
        line[row["state"]] += 1
        line["subscribers"] += row["counted"]
    return list(counted.values())


class _Reader:
    def __init__(self, rows: Callable[[Session, UUID, DatasetQuery], Rows]) -> None:
        self.rows = rows

    def _asked(self, db: Session, scope: TenantScope, query: DatasetQuery) -> Rows:
        found = self.rows(db, scope.tenant_id, query)
        state = query.filters.get("state")
        if state:
            found = [row for row in found if row["state"] == state]
        counted = query.filters.get("counted")
        if counted:
            found = [row for row in found if row["counted"] == (counted == "true")]
        if query.ids:
            found = [row for row in found if row["id"] in set(query.ids)]
        return sorted(found, key=lambda row: row["id"])

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        return len(self._asked(db, scope, query))

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        found = self._asked(db, scope, query)
        if query.after is not None:
            found = [row for row in found if row["id"] > query.after]
        rows = found[: query.limit]
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


DATASETS: Final = (
    Dataset(
        code=_ONE,
        label="Subscribers: running, gained and lost",
        permission=movements.SEE,
        export_permission="customers.export",
        reader=_Reader(_rows),
        key="id",
        order=("id",),
        dated=True,
        columns=(
            _column("id", "Id"),
            _column("at", "As of", ColumnType.DATE),
            _column("record_kind", "Kind"),
            _column("record", "Record"),
            _column("state", "What"),
            _column("counted", "Counts as a subscriber", ColumnType.BOOLEAN),
            _column("place", "Place"),
            _column("plan", "Plan"),
        ),
        filters=(
            SourceFilter("state", values=_STATES, reads=("state",)),
            SourceFilter("counted", values=("true", "false"), reads=()),
        ),
        holds_no_money=True,
    ),
    Dataset(
        code=_BY_PLACE,
        label="Subscribers by place and plan",
        permission=movements.SEE,
        export_permission="customers.export",
        reader=_Reader(_by_place),
        key="id",
        order=("id",),
        dated=True,
        columns=(
            _column("id", "Id"),
            _column("place", "Place"),
            _column("plan", "Plan"),
            *(
                _column(name, _LABELS.get(name, name.capitalize()), ColumnType.INTEGER)
                for name in ("subscribers", *_STATES)
            ),
            _column("complete", "Gained and lost are complete"),
        ),
        holds_no_money=True,
    ),
)


def _left_out(code: str, label: str, meaning: str, state: str, **more: str) -> Measure:
    """A part of the customers the figure of subscribers leaves out."""
    return Measure(
        f"subscriptions.customers_{code}",
        label,
        meaning,
        _ONE,
        "count",
        "count",
        None,
        person="",
        team="",
        where={"state": state, **more},
        split_by=("place", "plan"),
    )


# gained and lost are figures already (``figures``)
MEASURES: Final = (
    Measure(
        "subscriptions.customers_active",
        "Subscribers",
        "Customers with a service that had started and not ended on the last day "
        "of the period, in a state the settings count: the state of the service "
        "where services are kept, of the subscription otherwise, as recorded at "
        "the end of the period. Services only ordered, not yet made or ended are "
        "not counted. Days before the records began here come from the reports "
        "of the system used before.",
        _ONE,
        "count",
        "count",
        True,
        person="",
        team="",
        where={"counted": "true"},
        split_by=("place", "plan"),
    ),
    # what the figure beside it leaves out
    Measure(
        "subscriptions.customers_entered_later",
        "Subscribers entered after the period",
        "Customers whose service began before the period ended and was entered "
        "only afterwards: not in the figure of subscribers.",
        _ONE,
        "count",
        "count",
        True,
        person="",
        team="",
        where={"state": "recorded_later"},
        split_by=("place", "plan"),
    ),
    Measure(
        "subscriptions.customers_no_service",
        "Subscribers with no service yet",
        "Customers whose plan gives a service and none has been made: not in "
        "the figure of subscribers.",
        _ONE,
        "count",
        "count",
        False,
        person="",
        team="",
        where={"state": "no_service"},
        split_by=("place", "plan"),
    ),
    Measure(
        "subscriptions.customers_state_unknown",
        "Subscribers whose state is not known",
        "Customers whose service's state on the last day cannot be told: not in "
        "the figure of subscribers.",
        _ONE,
        "count",
        "count",
        False,
        person="",
        team="",
        where={"state": "unknown"},
        split_by=("place", "plan"),
    ),
    _left_out(
        "paused_apart",
        "Paused customers not counted",
        "Customers whose service was paused on the last day, where the settings "
        "do not count them: not in the figure of subscribers.",
        "paused",
        counted="false",
    ),
    _left_out(
        "suspended_apart",
        "Suspended customers not counted",
        "Customers whose service was suspended on the last day, where the "
        "settings do not count them: not in the figure of subscribers.",
        "suspended",
        counted="false",
    ),
    _left_out(
        "ordered",
        "Customers with a service only ordered",
        "Customers whose service was ordered and had not started on the last "
        "day: not in the figure of subscribers.",
        "ordered",
    ),
    _left_out(
        "ended",
        "Service ended, subscription still open",
        "Customers whose service had ended on the last day while the "
        "subscription was still open: not in the figure of subscribers.",
        "ended",
    ),
)

REPORTS: Final = (
    ReportDefinition(
        _ONE,
        "Subscribers by place and plan",
        ReportShape(_ONE, group_by=("place", "plan", "state")),
    ),
)

#: A start for the regulator's file: copy it and change it on the page.
LAYOUTS: Final = (
    LayoutExample(
        "subscriptions.subscriber_return",
        "Subscriber return",
        _BY_PLACE,
        tuple(
            {"heading": heading, "sources": [{"field": name}]}
            for name, heading in (
                ("place", "Place"),
                ("plan", "Plan"),
                ("subscribers", "Subscribers"),
                ("running", "Running"),
                ("paused", "Paused"),
                ("suspended", "Suspended"),
                ("recorded_later", _LABELS["recorded_later"]),
                ("unknown", _LABELS["unknown"]),
                ("gained", "New"),
                ("lost", "Lost"),
                ("returned", "Returned"),
                ("no_service", _LABELS["no_service"]),
                ("ordered", _LABELS["ordered"]),
                ("ended", _LABELS["ended"]),
                ("complete", "Gained and lost are complete"),
            )
        ),
    ),
)
