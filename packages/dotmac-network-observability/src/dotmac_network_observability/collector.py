"""Readings of watched devices, one alert per device and rule, and the hourly
lines older readings become.

The module reaches no device itself: whoever does answers at
``network_observability.reader``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, aliased

from dotmac_network_observability import reading_removal, service, settings
from dotmac_network_observability.behind import PATHS, hang
from dotmac_network_observability.contracts import (
    AlertState,
    AvailabilityState,
    OpenAlertEvidence,
    RecordAvailability,
    RecordMeasurement,
    ResolveAlertEvidence,
)
from dotmac_network_observability.models import (
    AlarmRule,
    Alert,
    AvailabilityPeriod,
    Measurement,
    MeasurementHour,
    WatchedDevice,
)

#: Readings others already have, kept here for their history. Each entry's
#: target is ``since(db, tenant_id, after) -> [(subject, metric, value, unit,
#: observed_at)]``, oldest first.
SERIES: Final = "network_observability.series"
#: Its entry's target is a :class:`Reader`.
READER: Final = "network_observability.reader"
REACHABLE: Final = "reachable"
#: The unit of a count since the device started, in octets.
COUNTED: Final = "octets_total"


class Reader(Protocol):
    def read(
        self,
        open_session: Any,
        tenant_id: UUID,
        device_ref: str,
        interfaces: Sequence[str],
    ) -> Mapping[str, tuple[int, str]] | None:
        """``{metric: (value, unit)}``; ``None`` when nothing here reaches the
        device. ``reachable`` is 1 or 0 and is always there."""
        ...


def _setting(db: Session, tenant_id: UUID, spec: Any) -> int:
    return int(resolve_value(db, settings.DOMAIN, spec.key, tenant_id=tenant_id))


def _breaches(rule: AlarmRule, value: Decimal) -> bool:
    if rule.compare == "below":
        return value < rule.threshold
    return value > rule.threshold


def judge(db: Session, *, tenant_id: UUID, device_ref: str, now: datetime) -> None:
    """One open alert per device and rule: that is the fault, however many
    customers are behind it."""
    for rule in db.scalars(
        select(AlarmRule).where(AlarmRule.tenant_id == tenant_id)
    ).all():
        last = list(
            db.scalars(
                select(Measurement.value)
                .where(
                    Measurement.tenant_id == tenant_id,
                    Measurement.subject_ref == device_ref,
                    Measurement.metric_code == rule.metric_code,
                )
                .order_by(Measurement.observed_at.desc())
                .limit(rule.for_readings)
            )
        )
        open_alert = db.scalar(
            select(Alert).where(
                Alert.tenant_id == tenant_id,
                Alert.subject_ref == device_ref,
                Alert.rule_ref == f"rule:{rule.id}",
                Alert.state == AlertState.OPEN.value,
            )
        )
        bad = (
            rule.is_active
            and len(last) == rule.for_readings
            and all(_breaches(rule, value) for value in last)
        )
        evidence = f"reading:{now.isoformat()}"
        if bad and open_alert is None:
            service.open_alert_evidence(
                db,
                tenant_id=tenant_id,
                command=OpenAlertEvidence(
                    device_ref, f"rule:{rule.id}", rule.severity, evidence, now
                ),
            )
        elif open_alert is not None and (
            not rule.is_active or (last and not _breaches(rule, last[0]))
        ):
            service.resolve_alert_evidence(
                db,
                tenant_id=tenant_id,
                command=ResolveAlertEvidence(
                    open_alert.id, AlertState.OPEN, evidence, now
                ),
            )


def _rates(
    db: Session,
    *,
    tenant_id: UUID,
    subject: str,
    source: str,
    readings: Mapping[str, tuple[int, str]],
    now: datetime,
) -> dict[str, tuple[int, str]]:
    """A device that answers counts, not speeds: the speed is what was counted
    since the last round. None after a gap, a restart or on the first round."""
    found: dict[str, tuple[int, str]] = {}
    gap = timedelta(seconds=3 * _setting(db, tenant_id, settings.READ_EVERY))
    for metric, (value, unit) in readings.items():
        if unit != COUNTED:
            continue
        last = db.execute(
            select(Measurement.value, Measurement.observed_at)
            .where(
                Measurement.tenant_id == tenant_id,
                Measurement.subject_ref == subject,
                Measurement.source_ref == source,
                Measurement.metric_code == metric,
            )
            .order_by(Measurement.observed_at.desc())
            .limit(1)
        ).first()
        if last is None:
            continue
        passed = now - _aware(last.observed_at)
        grown = value - int(last.value)
        seconds = passed.total_seconds()
        if grown < 0 or not seconds >= 1 or passed > gap:
            continue
        name = metric.replace("_octets", "_bps", 1)
        found[name] = (int(grown * 8 / seconds), "bits_per_second")
    return found


NEVER_ANSWERED: Final = "Has never answered: check address and password"


def keep(
    db: Session,
    *,
    tenant_id: UUID,
    device: WatchedDevice,
    readings: Mapping[str, tuple[int, str]],
    now: datetime,
) -> None:
    if readings.get(REACHABLE, (0, ""))[0]:
        device.trouble = device.never_since = None
    elif device.reachable is None:
        # it never answered: that is how it is set up, not an outage, so no
        # reading, no period and no alarm is made of it
        device.trouble = NEVER_ANSWERED
        device.never_since = device.never_since or now
        return
    source = f"collector:{device.id}"
    rates = _rates(
        db,
        tenant_id=tenant_id,
        subject=device.device_ref,
        source=source,
        readings=readings,
        now=now,
    )
    for metric, (value, unit) in {**readings, **rates}.items():
        service.record_measurement(
            db,
            tenant_id=tenant_id,
            command=RecordMeasurement(
                subject_ref=device.device_ref,
                metric_code=metric,
                value=Decimal(value),
                unit=unit,
                source_ref=source,
                observed_at=now,
                fingerprint=f"{metric}:{now.isoformat()}",
            ),
        )
    up = bool(readings.get(REACHABLE, (0, ""))[0])
    said = "up" if up else "down"
    if device.reachable != said:
        # only a change is a record
        service.record_availability(
            db,
            tenant_id=tenant_id,
            command=RecordAvailability(
                subject_ref=device.device_ref,
                state=AvailabilityState(said),
                source_ref=source,
                observed_at=now,
            ),
        )
        device.reachable = said
    measured(db, tenant_id=tenant_id, subject=device.device_ref, said=said, now=now)
    judge(db, tenant_id=tenant_id, device_ref=device.device_ref, now=now)


def measured(
    db: Session,
    *,
    tenant_id: UUID,
    subject: str,
    said: str,
    now: datetime,
    gap: timedelta | None = None,
) -> None:
    """Lengthen the running period, or start one. A reading missed for longer
    than three turns leaves a gap: that time was not measured."""
    if gap is None:
        gap = timedelta(seconds=3 * _setting(db, tenant_id, settings.READ_EVERY))
    last = db.scalar(
        select(AvailabilityPeriod)
        .where(
            AvailabilityPeriod.tenant_id == tenant_id,
            AvailabilityPeriod.subject_ref == subject,
        )
        .order_by(AvailabilityPeriod.until_at.desc())
        .limit(1)
    )
    if last is not None and last.state == said and now - _aware(last.until_at) <= gap:
        last.until_at = now
        return
    db.add(
        AvailabilityPeriod(
            tenant_id=tenant_id,
            subject_ref=subject,
            state=said,
            from_at=now,
            until_at=now,
        )
    )
    db.flush()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def keep_states(db: Session, *, tenant_id: UUID) -> int:
    """Up and down of devices others read: the same history as watched ones."""
    try:
        entries = active_contributions(SERIES)
    except ContributionError:
        return 0
    gap = None
    kept = 0
    for entry in entries:
        states = getattr(entry.target, "states", None)  # type: ignore[attr-defined]
        if states is None:
            continue
        if gap is None:
            minutes = _setting(db, tenant_id, settings.STATE_GAP_MINUTES)
            gap = timedelta(minutes=minutes)
            # asked once, so that a reading already kept costs nothing
            watched = set(
                db.scalars(
                    select(WatchedDevice.device_ref).where(
                        WatchedDevice.tenant_id == tenant_id,
                        WatchedDevice.watched.is_(True),
                    )
                )
            )
            held = {
                subject: _aware(until)
                for subject, until in db.execute(
                    select(
                        AvailabilityPeriod.subject_ref,
                        func.max(AvailabilityPeriod.until_at),
                    )
                    .where(AvailabilityPeriod.tenant_id == tenant_id)
                    .group_by(AvailabilityPeriod.subject_ref)
                )
            }
        for subject, up, at in states(db, tenant_id):
            # one history, one reader: what is watched is read for itself
            if subject in watched or subject in held and _aware(at) <= held[subject]:
                continue
            measured(
                db,
                tenant_id=tenant_id,
                subject=subject,
                said="up" if up else "down",
                now=_aware(at),
                gap=gap,
            )
            kept += 1
    return kept


def keep_series(db: Session, *, tenant_id: UUID) -> int:
    """What others have read since the last time, once each."""
    try:
        entries = active_contributions(SERIES)
    except ContributionError:
        return 0
    kept = 0
    for entry in entries:
        source = f"series:{entry.code}"  # type: ignore[attr-defined]
        after = db.scalar(
            select(func.max(Measurement.observed_at)).where(
                Measurement.tenant_id == tenant_id, Measurement.source_ref == source
            )
        )
        for subject, metric, value, unit, at in entry.target.since(  # type: ignore[attr-defined]
            db, tenant_id, after
        ):
            service.record_measurement(
                db,
                tenant_id=tenant_id,
                command=RecordMeasurement(
                    subject_ref=subject,
                    metric_code=metric,
                    value=Decimal(value),
                    unit=unit,
                    source_ref=source,
                    observed_at=at,
                    fingerprint=f"{subject}:{metric}:{at.isoformat()}"[:240],
                ),
            )
            kept += 1
    return kept


def collect(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    try:
        readers = [entry.target for entry in active_contributions(READER)]
    except ContributionError:
        readers = []
    with sessions.transaction() as db:
        series = keep_series(db, tenant_id=tenant_id)
        keep_states(db, tenant_id=tenant_id)
    if not readers:
        return JobOutcome(
            detail="no way to the devices is installed", counters={"series": series}
        )
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        due = now - timedelta(seconds=_setting(db, tenant_id, settings.READ_EVERY))
        devices = [
            (row.id, row.device_ref, row.interfaces)
            for row in db.scalars(
                select(WatchedDevice)
                .where(
                    WatchedDevice.tenant_id == tenant_id,
                    WatchedDevice.watched.is_(True),
                    WatchedDevice.read_at.is_(None) | (WatchedDevice.read_at <= due),
                )
                .order_by(WatchedDevice.read_at.asc().nulls_first())
                .limit(_setting(db, tenant_id, settings.PER_RUN))
            )
        ]
    read = 0
    for device_id, device_ref, interfaces in devices:
        names = [part.strip() for part in interfaces.split(",") if part.strip()]
        readings = None
        for reader in readers:
            readings = reader.read(  # type: ignore[attr-defined]
                sessions.transaction, tenant_id, device_ref, names
            )
            if readings is not None:
                break
        with sessions.transaction() as db:
            device = db.get(WatchedDevice, device_id)
            if device is None or not device.watched:
                continue
            # tried: not again before its turn, answered or not
            device.read_at = now
            if readings is not None:
                keep(
                    db,
                    tenant_id=tenant_id,
                    device=device,
                    readings=readings,
                    # when it answered: a rate is worked out over that time
                    now=datetime.now(UTC),
                )
                read += 1
    try:
        paths = [entry.target for entry in active_contributions(PATHS)]
    except ContributionError:
        paths = []
    hanging = 0
    if paths:
        with sessions.transaction() as db:
            hanging = hang(db, tenant_id=tenant_id, paths=paths[0])
    return JobOutcome(
        detail=f"read {read}, hanging {hanging}",
        counters={"read": read, "hanging": hanging},
    )


def roll_up(db: Session, *, tenant_id: UUID, now: datetime) -> int:
    """Readings past their days become one line an hour; hourly lines past
    theirs are removed. The readings themselves are evidence the database lets
    nobody change or remove, so they stay: only whole hours after the newest
    line are taken, and none is counted twice. Down times keep their own,
    longer time."""
    cut = (now - timedelta(days=_setting(db, tenant_id, settings.KEEP_DAYS))).replace(
        minute=0, second=0, microsecond=0
    )
    end = now - timedelta(days=_setting(db, tenant_id, settings.KEEP_HOURS_DAYS))
    rolled = db.scalar(
        select(func.max(MeasurementHour.hour)).where(
            MeasurementHour.tenant_id == tenant_id
        )
    )
    # nothing older than the hourly lines kept: a removed line is not made again
    start = end if rolled is None else rolled + timedelta(hours=1)
    old = db.scalars(
        select(Measurement).where(
            Measurement.tenant_id == tenant_id,
            Measurement.observed_at >= start,
            Measurement.observed_at < cut,
        )
    ).all()
    hours: dict[tuple[str, str, datetime], list[Decimal]] = {}
    for row in old:
        hour = row.observed_at.replace(minute=0, second=0, microsecond=0)
        hours.setdefault((row.subject_ref, row.metric_code, hour), []).append(row.value)
    for (subject, metric, hour), values in hours.items():
        db.add(
            MeasurementHour(
                id=uuid4(),
                tenant_id=tenant_id,
                subject_ref=subject,
                metric_code=metric,
                hour=hour,
                lowest=min(values),
                highest=max(values),
                average=sum(values) / len(values),
                readings=len(values),
            )
        )
    if not removal_held(db, tenant_id):  # a legal hold keeps both
        db.execute(
            delete(MeasurementHour).where(
                MeasurementHour.tenant_id == tenant_id, MeasurementHour.hour < end
            )
        )
        _clear_up_down(db, tenant_id=tenant_id, now=now)
    db.flush()
    return len(old)


def _clear_up_down(db: Session, *, tenant_id: UUID, now: datetime) -> None:
    """Down times past their days are removed, the newest one of a device
    stays. The up and down records themselves are evidence and stay."""
    cut = now - timedelta(days=_setting(db, tenant_id, settings.KEEP_UP_DOWN_DAYS))
    later = aliased(AvailabilityPeriod)
    db.execute(
        delete(AvailabilityPeriod).where(
            AvailabilityPeriod.tenant_id == tenant_id,
            AvailabilityPeriod.until_at < cut,
            exists().where(
                later.tenant_id == AvailabilityPeriod.tenant_id,
                later.subject_ref == AvailabilityPeriod.subject_ref,
                later.until_at > AvailabilityPeriod.until_at,
            ),
        )
    )


def roll_up_readings(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        rolled = roll_up(db, tenant_id=tenant_id, now=datetime.now(UTC))
    # after the sums are saved: only a summed reading may go
    with sessions.transaction() as db:
        removed = reading_removal.remove_old(db, tenant_id)
    return JobOutcome(
        detail=f"rolled up {rolled}, removed {removed}",
        counters={"rolled": rolled, "removed": removed},
    )


__all__ = [
    "READER",
    "SERIES",
    "Reader",
    "collect",
    "judge",
    "keep",
    "keep_series",
    "roll_up",
]
