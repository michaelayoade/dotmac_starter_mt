"""Alerts, said beside their table: opened by what measures, closed by it or by
a person."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import among
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    existing,
    flag,
    kept,
    kind,
    link,
    moment,
    none,
    quantity,
    reference,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldErrors,
    FilterSpec,
    ListContext,
)
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_network_observability import service
from dotmac_network_observability.contracts import AlertState, ResolveAlertEvidence
from dotmac_network_observability.models import (
    AlarmRule,
    Alert,
    AvailabilityFact,
    AvailabilityPeriod,
    Measurement,
    MeasurementHour,
    WatchedDevice,
)

#: What the telling link gives: who can be told, and settling what was raised.
TELLING = "network_observability.telling"
#: What whoever keeps outages offers on an alert: ``may(ctx)``, ``name(ctx,
#: device_ref)``, ``shows(ctx, device_ref)`` and ``declare(ctx, ...)``, which
#: answers "", "unnamed" or "covered".
OUTAGE_FROM = "network_observability.outage_from"
READ = "network_observability.alert.read"
CHANGE = "network_observability.alert.change"
_SHOWN = Use.LIST | Use.PAGE
_PICKED = _SHOWN | Use.FILTER
_EDIT = Use.CREATE | Use.CHANGE

# Its evidence table is its history.
audited(record=False)(Alert)
existing(
    Alert,
    kind(
        "alert",
        "Alert",
        read=READ,
        change=CHANGE,
        lifecycle=none("opened and closed by evidence"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
        ends=kept("The record of a fault and its times."),
    ),
    subject_ref=text("On", 200, uses=_SHOWN | Use.SEARCH),
    rule_ref=text("Rule", 200, uses=_PICKED),
    severity=text("How bad", 40, uses=_PICKED),
    state=choice("Status", AlertState, uses=_PICKED),
    opened_at=moment("Since", uses=_PICKED | Use.SORT),
    resolved_at=moment("Ended", uses=_PICKED),
    under_id=link("alert", "Hangs under", uses=_PICKED),
    told_at=moment("Told", uses=Use.PAGE),
    over_told_at=moment("Told it is over", uses=Use.PAGE),
    taken_by=reference("Taken by", why="a person of the application"),
    taken_at=moment("Taken", uses=_SHOWN),
)


def _word(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"network_observability.{code}", said)


_ABOVE_OR_BELOW = _word("refused.rule", "Say above or below, and at least one reading.")
_NOT_OPEN = _word("refused.not_open", "This alert is already closed.")


def _close(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.resolve_alert_evidence(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=ResolveAlertEvidence(
                alert_id=record_id,
                expected=AlertState.OPEN,
                evidence_ref=f"closed:{ctx.actor_id}"[:240],
                observed_at=ctx.now,
            ),
        )
    except ValueError:
        raise ActionRefused(_NOT_OPEN) from None


def _telling() -> Any:
    """``None`` where nobody can be told: the link doesn't run."""
    try:
        entries = active_contributions(TELLING)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _outages() -> Any:
    try:
        entries = active_contributions(OUTAGE_FROM)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _declare_outage(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    # two people at once make one outage
    alert = ctx.db.scalar(select(Alert).where(Alert.id == record_id).with_for_update())
    found = _outages()
    if (
        alert is None
        or alert.tenant_id != ctx.tenant_id
        or alert.state != AlertState.OPEN.value
        or found is None
        or not found.may(ctx)
    ):
        raise ActionRefused(_NOT_OPEN)
    if alert.under_id is not None:
        raise ActionRefused(_HANGS)
    if alert.rule_ref.startswith("troubles:"):
        raise ActionRefused(_NO_DEVICE)
    why = found.declare(
        ctx,
        alert_id=alert.id,
        device_ref=alert.subject_ref,
        severity=alert.severity,
        words=values.get("what") or "",
        since=alert.opened_at,
    )
    if why:
        raise ActionRefused(_UNNAMED if why == "unnamed" else _COVERED)


def _outage_name(ctx: ListContext, record_id: UUID) -> Mapping[str, str]:
    alert, found = ctx.db.get(Alert, record_id), _outages()
    if alert is None or alert.tenant_id != ctx.tenant_id or found is None:
        return {"what": ""}
    return {"what": found.name(ctx, alert.subject_ref)}


def _outage_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    alert, found = ctx.db.get(Alert, UUID(str(record_id))), _outages()
    if alert is None or alert.tenant_id != ctx.tenant_id or found is None:
        return []
    return found.shows(ctx, alert.subject_ref)


_HANGS = _word(
    "refused.hangs", "It hangs under another alarm: declare the outage on that one."
)
_NO_DEVICE = _word(
    "refused.no_device", "No device hangs on this alarm: declare on the outage page."
)
_UNNAMED = _word(
    "refused.unnamed",
    "Say what happened in words customers read: no device reference.",
)
_COVERED = _word("refused.covered", "An outage already covers this device.")


def _take(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    alert = ctx.db.get(Alert, record_id)
    if (
        alert is None
        or alert.state != AlertState.OPEN.value
        or alert.taken_at is not None
    ):
        raise ActionRefused(_NOT_TO_TAKE)
    found = _telling()
    if found is None:
        alert.taken_by, alert.taken_at = ctx.actor_id, ctx.now
        ctx.db.flush()
        return
    found.take(
        ctx.db, tenant_id=ctx.tenant_id, alert=alert, actor=ctx.actor_id, now=ctx.now
    )


_NOT_TO_TAKE = _word("refused.taken", "This alert is closed or already taken.")


def _behind(scope: Any, value: str) -> Any:
    return select(Alert.id).where(
        Alert.tenant_id == scope.tenant_id, Alert.under_id == UUID(value)
    )


ALERT = resource(
    Alert,
    asks_rights=rights_where_installed("network_assurance.incident.change"),
    saved_filters=(among("of_alert", _behind),),
    filter_words=(
        FilterSpec(
            "of_alert",
            _word("filter.of_alert", "Hangs under"),
            common=False,
            record="alert",
        ),
    ),
    changes=False,
    actions=(
        record_kind.action(
            "take",
            _word("action.take", "I have it"),
            CHANGE,
            _take,
            refusals=(_NOT_TO_TAKE,),
            confirm=_word("confirm.take", "Take this alert?"),
        ),
        record_kind.action(
            "declare_outage",
            _word("action.declare_outage", "Declare an outage"),
            CHANGE,
            _declare_outage,
            ask=(
                ActionField(
                    "what",
                    _word("ask.words", "What happened, as customers read it"),
                    required=True,
                    max_length=240,
                ),
            ),
            now=_outage_name,
            shows=_outage_shows,
            refusals=(_NOT_OPEN, _HANGS, _NO_DEVICE, _UNNAMED, _COVERED),
            confirm=_word(
                "confirm.declare_outage", "An outage? Its customers are told."
            ),
            when=lambda ctx: _outages() is not None and _outages().may(ctx),
        ),
        record_kind.action(
            "close",
            _word("action.close", "Close"),
            CHANGE,
            _close,
            refusals=(_NOT_OPEN,),
            confirm=_word("confirm.close", "Close this alert?"),
            bulk=True,
        ),
    ),
)
for _model in (
    Measurement,
    AvailabilityFact,
    AvailabilityPeriod,
    WatchedDevice,
    MeasurementHour,
    AlarmRule,
):
    audited(record=False)(_model)

existing(
    Measurement,
    kind(
        "reading",
        "Reading",
        read="network_observability.reading.read",
        change="network_observability.reading.change",
        ends=removed_only("past the days kept, as an hourly figure"),
        lifecycle=none("made by the jobs"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
    ),
    subject_ref=text("Device", 200, uses=_SHOWN | Use.SEARCH),
    metric_code=text("Reading", 120, uses=_PICKED),
    observed_at=moment("Read", uses=_PICKED | Use.SORT),
    value=quantity("Value", uses=_SHOWN),
    unit=text("Unit", 40, uses=_SHOWN),
)

existing(
    AvailabilityPeriod,
    kind(
        "measured_period",
        "Measured time",
        read="network_observability.measured_period.read",
        change="network_observability.measured_period.change",
        ends=removed_only("past the days kept; a device's newest stays"),
        lifecycle=none("made by the jobs"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
        plural="Measured times",
    ),
    subject_ref=text("Device", 200, uses=_SHOWN | Use.SEARCH),
    state=text("Answered", 24, uses=_PICKED),
    from_at=moment("From", uses=_PICKED | Use.SORT),
    until_at=moment("Until", uses=_PICKED),
)

existing(
    WatchedDevice,
    kind(
        "watched_device",
        "Watched device",
        read="network_observability.watched_device.read",
        change="network_observability.watched_device.change",
        lifecycle=none("watched or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="device_ref",
        ends="watched",
        never_from_file="It starts watching a device, with its alarms.",
    ),
    forms=True,
    device_ref=text("Device", 120, uses=_SHOWN | Use.SEARCH | Use.CREATE),
    interfaces=text("Interfaces to read", 400, uses=Use.PAGE | _EDIT),
    watched=flag("Watched", False, uses=_PICKED),
    reachable=text("Answers", 8, uses=_PICKED),
    # the list "never answered": filtered by the trouble, oldest first
    trouble=text("Trouble", 80, uses=_PICKED),
    never_since=moment("Never answered since", uses=_PICKED | Use.SORT),
    read_at=moment("Read", uses=_SHOWN | Use.SORT),
)

existing(
    MeasurementHour,
    kind(
        "measurement_hour",
        "Hourly reading",
        read="network_observability.measurement_hour.read",
        change="network_observability.measurement_hour.change",
        ends=removed_only("past the days kept"),
        lifecycle=none("made from single readings"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_ref",
    ),
    subject_ref=text("Device", 200, uses=_SHOWN | Use.SEARCH | Use.FILE),
    metric_code=text("Reading", 120, uses=_PICKED | Use.FILE),
    hour=moment("Hour", uses=_PICKED | Use.SORT | Use.FILE),
    lowest=quantity("Lowest", uses=_SHOWN | Use.FILE),
    highest=quantity("Highest", uses=_SHOWN | Use.FILE),
    average=quantity("Average", uses=_SHOWN),
    readings=whole("Readings", uses=Use.PAGE | Use.FILE),
)

existing(
    AlarmRule,
    kind(
        "alarm_rule",
        "Alarm rule",
        read="network_observability.alarm_rule.read",
        change="network_observability.alarm_rule.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="is_active",
        never_from_file="It decides who is told when something is wrong.",
    ),
    forms=True,
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH | _EDIT),
    metric_code=text("Reading", 120, uses=_PICKED | _EDIT),
    compare=text("Above or below", 8, uses=_SHOWN | _EDIT),
    threshold=whole("Limit", uses=_SHOWN | _EDIT),
    for_readings=whole("Readings in a row", uses=_SHOWN | _EDIT),
    severity=text("How bad", 40, uses=_PICKED | _EDIT),
    is_active=flag("Active", True, uses=_PICKED | Use.CHANGE),
    tell=flag("Tells people", False, uses=_PICKED),
    told_role=text("Role told", 80, uses=Use.PAGE),
    told_group=text("Team told", 200, uses=Use.PAGE),
)


def _watch(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    ctx.db.add(
        WatchedDevice(
            id=record_id,
            tenant_id=ctx.tenant_id,
            device_ref=values["device_ref"].strip(),
            interfaces=(values.get("interfaces") or "").strip(),
            watched=False,
        )
    )
    ctx.db.flush()
    return record_id


def _rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    held = ctx.db.get(AlarmRule, record_id)
    row = held or AlarmRule(id=record_id, tenant_id=ctx.tenant_id, is_active=True)
    for name, value in values.items():
        setattr(row, name, value)
    if row.compare not in ("above", "below") or (row.for_readings or 0) < 1:
        raise FieldErrors({"compare": _ABOVE_OR_BELOW})
    ctx.db.add(row)
    ctx.db.flush()


def _new_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    _rule(ctx, record_id, values)
    return record_id


def _interfaces(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    ctx.db.get(WatchedDevice, record_id).interfaces = str(
        values.get("interfaces") or ""
    ).strip()


def _switch(on: bool) -> Callable[..., None]:
    def switch(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        ctx.db.get(WatchedDevice, record_id).watched = on

    return switch


def _switching(code: str, label: str, on: bool) -> Any:
    return record_kind.action(
        code,
        _word(f"action.{code}", label),
        "network_observability.watched_device.change",
        _switch(on),
        confirm=_word(f"confirm.{code}", f"{label}?"),
        bulk=True,
    )


WATCHED = resource(
    WatchedDevice,
    create=_watch,
    change=_interfaces,
    actions=(
        _switching("start", "Start watching", True),
        _switching("stop", "Stop watching", False),
    ),
)


def _roles(ctx: ListContext) -> list[tuple[str, str]]:
    found = _telling()
    roles = [] if found is None else found.roles(ctx.db, ctx.tenant_id)
    return [(role, role) for role in roles]


def _groups(ctx: ListContext) -> list[tuple[str, str]]:
    found = _telling()
    return [] if found is None else found.groups(ctx.db, ctx.tenant_id)


def _who(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    rule = ctx.db.get(AlarmRule, record_id)
    rule.tell = bool(values.get("on"))
    rule.told_role = values.get("role") or None
    rule.told_group = values.get("group") or None


def _of_device(model: Any) -> Any:
    def of_device(scope: Any, value: str) -> Any:
        return select(model.id).where(
            model.tenant_id == scope.tenant_id,
            model.subject_ref
            == select(WatchedDevice.device_ref)
            .where(
                WatchedDevice.tenant_id == scope.tenant_id,
                WatchedDevice.id == UUID(value),
            )
            .scalar_subquery(),
        )

    return of_device


def _on_the_device(model: Any) -> dict[str, Any]:
    """The filter a watched device's page reads its history by."""
    return {
        "saved_filters": (among("of_device", _of_device(model)),),
        "filter_words": (
            FilterSpec(
                "of_device",
                _word("filter.of_device", "Device"),
                common=False,
                record="watched_device",
            ),
        ),
    }


HOUR = resource(MeasurementHour, changes=False, **_on_the_device(MeasurementHour))
RULE = resource(
    AlarmRule,
    create=_new_rule,
    change=_rule,
    actions=(
        record_kind.action(
            "who",
            _word("action.who", "Who is told"),
            "network_observability.alarm_rule.change",
            _who,
            when=lambda ctx: _telling() is not None,
            ask=(
                ActionField("on", _word("ask.tell", "Tell people"), "checkbox"),
                ActionField(
                    "role", _word("ask.role", "Role"), "select", options=_roles
                ),
                ActionField(
                    "group", _word("ask.group", "Team"), "select", options=_groups
                ),
            ),
        ),
    ),
)
READING = resource(Measurement, **_on_the_device(Measurement))
PERIOD = resource(
    AvailabilityPeriod, changes=False, **_on_the_device(AvailabilityPeriod)
)
RESOURCES = (ALERT, WATCHED, HOUR, RULE, READING, PERIOD)

RELATIONS = (
    RelationSpec(
        key="behind",
        label=_word("relation.behind", "Behind this one"),
        of="alert",
        list_code=ALERT.data.code,
        filter="of_alert",
        columns=("subject_ref", "opened_at"),
    ),
    *(
        RelationSpec(
            key=key,
            label=_word(f"relation.{key}", label),
            of="watched_device",
            list_code=shown.data.code,
            filter="of_device",
            columns=columns,
            position=position,
        )
        for position, (key, label, shown, columns) in enumerate(
            (
                ("up_down", "Up and down", PERIOD, ("state", "from_at", "until_at")),
                ("readings", "Readings", READING, ("metric_code", "value", "unit")),
                (
                    "trend",
                    "Hour by hour",
                    HOUR,
                    ("metric_code", "hour", "lowest", "average", "highest"),
                ),
            )
        )
    ),
)

__all__ = ["RESOURCES"]
