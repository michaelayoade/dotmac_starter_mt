"""The last signal reading of each customer device, for whatever reads OLTs.

Only the last one is kept: state on every reading, level when it was asked for.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_pon_access.contracts import RecordPonObservation
from dotmac_pon_access.models import Olt, Ont, PonObservation, PonPort
from dotmac_pon_access.service import record_pon_observation

STATE: Final = "link_state"
LEVEL: Final = "rx_dbm"
_NATIVE: Final = re.compile(r"\d+/\d+/\d+")


def _source(device_ref: str) -> str:
    return f"collector:{device_ref}"[:240]


def _olt(db: Session, tenant_id: UUID, device_ref: str) -> Any:
    return db.scalar(
        select(Olt).where(
            Olt.tenant_id == tenant_id,
            or_(Olt.management_ref == device_ref, Olt.code == device_ref),
        )
    )


class Signals:
    def ports(
        self, db: Session, tenant_id: UUID, device_ref: str
    ) -> list[tuple[str, list[str]]]:
        """Each port with devices on it, as the OLT names the port: its label
        where that is such a name, else shelf 0."""
        olt = _olt(db, tenant_id, device_ref)
        if olt is None:
            return []
        found: dict[str, list[str]] = {}
        for label, slot, port, serial in db.execute(
            select(PonPort.label, PonPort.slot, PonPort.port, Ont.serial_number)
            .join(Ont, Ont.pon_port_id == PonPort.id)
            .where(
                PonPort.tenant_id == tenant_id,
                PonPort.olt_id == olt.id,
                Ont.tenant_id == tenant_id,
                Ont.service_ended_at.is_(None),
            )
        ):
            name = label if _NATIVE.fullmatch(label) else f"0/{slot}/{port}"
            found.setdefault(name, []).append(serial)
        return sorted(found.items())

    def read_at(self, db: Session, tenant_id: UUID, device_ref: str) -> datetime | None:
        return db.scalar(
            select(func.max(PonObservation.observed_at)).where(
                PonObservation.tenant_id == tenant_id,
                PonObservation.source_ref == _source(device_ref),
            )
        )

    def longest_unasked(
        self, db: Session, tenant_id: UUID, serials: Sequence[str]
    ) -> list[str]:
        asked = dict(
            db.execute(
                select(
                    PonObservation.subject_ref,
                    func.max(PonObservation.observed_at),
                )
                .where(
                    PonObservation.tenant_id == tenant_id,
                    PonObservation.observation_kind == LEVEL,
                    PonObservation.subject_ref.in_(list(serials)),
                )
                .group_by(PonObservation.subject_ref)
            ).all()
        )
        never = [serial for serial in serials if serial not in asked]
        return never + sorted(asked, key=lambda serial: asked[serial])

    def keep(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        states: Mapping[str, str],
        levels: Mapping[str, float | None],
        now: datetime,
    ) -> None:
        source = _source(device_ref)
        for kind, unit, said in (
            (STATE, None, states),
            (LEVEL, "dBm", levels),
        ):
            for serial, value in said.items():
                record_pon_observation(
                    db,
                    tenant_id=tenant_id,
                    command=RecordPonObservation(
                        subject_ref=serial,
                        observation_kind=kind,
                        value="not_readable" if value in (None, "") else str(value),
                        unit=unit,
                        source_ref=source,
                        observed_at=now,
                        fingerprint=f"{serial}:{kind}:{now.isoformat()}"[:128],
                    ),
                )

    def latest(
        self, db: Session, tenant_id: UUID, since: datetime
    ) -> list[tuple[str, str, str, str, float | None]]:
        said: dict[str, dict[str, str]] = {}
        for serial, kind, value in db.execute(
            select(
                PonObservation.subject_ref,
                PonObservation.observation_kind,
                PonObservation.value,
            ).where(
                PonObservation.tenant_id == tenant_id,
                PonObservation.observation_kind.in_((STATE, LEVEL)),
                PonObservation.observed_at >= since,
            )
            # earlier readings stay, so the newest is read last and stands
            .order_by(PonObservation.observed_at)
        ):
            said.setdefault(serial, {})[kind] = value
        rows = db.execute(
            select(Olt.name, PonPort.label, Ont.serial_number)
            .join(PonPort, PonPort.olt_id == Olt.id)
            .join(Ont, Ont.pon_port_id == PonPort.id)
            .where(
                Olt.tenant_id == tenant_id,
                Ont.tenant_id == tenant_id,
                Ont.service_ended_at.is_(None),
                Ont.serial_number.in_(list(said)),
            )
        )
        found = []
        for olt, port, serial in rows:
            held = said[serial]
            if STATE not in held:
                continue
            try:
                level: float | None = float(held.get(LEVEL, ""))
            except ValueError:
                level = None
            found.append((olt, port, serial, held[STATE], level))
        return found


def behind(db: Session, tenant_id: UUID, ref: str) -> list[str]:
    """The devices behind an OLT, or behind one of its ports: ``CODE`` or
    ``CODE 0/1/2``, as an alarm names them. For an outage's affected item."""
    if on_end := list(
        db.scalars(
            select(Ont.serial_number)
            .join(PonPort, Ont.pon_port_id == PonPort.id)
            .where(
                PonPort.tenant_id == tenant_id,
                PonPort.fiber_endpoint_ref == ref.strip(),
                Ont.tenant_id == tenant_id,
                Ont.service_ended_at.is_(None),
            )
        )
    ):
        return on_end
    device, _, port = ref.strip().rpartition(" ")
    if not (device and _NATIVE.fullmatch(port)):
        device, port = ref.strip(), ""
    return [
        serial
        for name, serials in Signals().ports(db, tenant_id, device)
        if not port or name == port
        for serial in serials
    ]


class History:
    """Signal levels, and who was up, for whoever keeps readings."""

    def states(self, db: Session, tenant_id: UUID) -> list[tuple[str, bool, datetime]]:
        """What each customer device was at its last reading; one that could
        not be read then is left out, which is not down."""
        rows = db.execute(
            select(
                PonObservation.subject_ref,
                PonObservation.value,
                PonObservation.observed_at,
            )
            .where(
                PonObservation.tenant_id == tenant_id,
                PonObservation.observation_kind == STATE,
            )
            .order_by(PonObservation.observed_at)
        )
        last = {serial: (value, at) for serial, value, at in rows}
        return [
            (serial, value == "online", at)
            for serial, (value, at) in last.items()
            if value != "not_readable"
        ]

    def since(
        self, db: Session, tenant_id: UUID, after: datetime | None
    ) -> list[tuple[str, str, str, str, datetime]]:
        statement = select(
            PonObservation.subject_ref,
            PonObservation.value,
            PonObservation.observed_at,
        ).where(
            PonObservation.tenant_id == tenant_id,
            PonObservation.observation_kind == LEVEL,
        )
        if after is not None:
            statement = statement.where(PonObservation.observed_at > after)
        found = []
        for serial, value, at in db.execute(
            statement.order_by(PonObservation.observed_at).limit(5000)
        ):
            try:
                level = Decimal(value)
            except InvalidOperation:
                continue  # not readable
            found.append((serial, LEVEL, str(level), "dBm", at))
        return found
