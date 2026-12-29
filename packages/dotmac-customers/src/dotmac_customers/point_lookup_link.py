"""The point of a written address, asked through the integrator. Runs exactly
when customers and the integrator both run. Off until switched on, and nothing
is sent without a connection chosen for it."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_integration.live import NotConnected, live_client
from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import Contribution, Partner, link_on
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import ModuleManifest, ModulePlane
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_customers.lookup_words import address_words
from dotmac_customers.models import CustomerAddress
from dotmac_customers.place_changes import (
    ROUGH_WORDS,
    CustomerPlaceChange,
    PlaceState,
)
from dotmac_customers.points import LOOKUP, POINT_FINDER, TooManyLookups

CODE: Final = "customers_point_lookup"
GEOCODE: Final = "map.geocode.v1"
ON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("customers_point_lookup"),
    key="find_points",
    value_type=SettingValueType.boolean,
    default=False,
    label="Staff may look an address up on the map",
    description=(
        "Sends the street, area and postcode of one address, when asked, to "
        "the company chosen on the map connection: MapTiler or Mapbox. A person "
        "accepts the point found."
    ),
)


def _limit(key: str, label: str, default: int, most: int) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain("customers_point_lookup"),
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        label=label,
        min_value=1,
        max_value=most,
    )


PER_HOUR: Final = _limit(
    "find_points_per_person_per_hour", "Lookups by one person in an hour", 20, 500
)
PER_DAY: Final = _limit(
    "find_points_per_day", "Lookups a day, for the whole company", 200, 10_000
)
register_specs([ON, PER_HOUR, PER_DAY])


def _within_limit(db: Session, tenant_id: UUID, actor: UUID) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(  # counted one at a time
            sa.select(
                sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(f"point_lookup:{tenant_id}", 0)
                )
            )
        )
    now = datetime.now(UTC)
    made = sa.select(sa.func.count()).where(
        CustomerPlaceChange.tenant_id == tenant_id,
        CustomerPlaceChange.reference == LOOKUP,
    )
    for spec, since, whose, which in (
        (
            PER_HOUR,
            timedelta(hours=1),
            [CustomerPlaceChange.proposed_by == actor],
            "person",
        ),
        (PER_DAY, timedelta(days=1), [], "company"),
    ):
        counted = made.where(CustomerPlaceChange.created_at > now - since, *whose)
        if (db.scalar(counted) or 0) >= resolve(db, spec, tenant_id=tenant_id):
            raise TooManyLookups(which)


class _Finder:
    def ready(self, db: Session, tenant_id: UUID) -> bool:
        """Switched on and connected."""
        if not link_on(db, tenant_id, CODE):
            return False
        try:
            live_client(db, tenant_id, GEOCODE)
        except NotConnected:
            return False
        return True

    def admit(self, db: Session, tenant_id: UUID, actor: UUID) -> None:
        _within_limit(db, tenant_id, actor)


#: On a question while it is out. One that stays so was cut off: it is not sent
#: again, and a person drops it.
_SENT: Final = "Sent to the map supplier; no answer yet"


def _look(sessions: Any, tenant_id: UUID, record_id: UUID) -> None:
    """One question: claimed in one save, asked outside any, answered in one."""
    from dotmac_customers.manifest import module

    with sessions.transaction() as db:
        row = db.get(CustomerPlaceChange, record_id, with_for_update=True)
        if row is None or row.status != PlaceState.ASKED or row.note:
            return
        row.note = _SENT
        address = db.get(CustomerAddress, row.address_id)
        if address is None or not address.in_use:
            with acting(db, module, CustomerPlaceChange, "drop", cause="nothing_found"):
                row.status, row.note = PlaceState.CLOSED, "Closed address; nothing sent"
            return
        try:
            client = live_client(db, tenant_id, GEOCODE).client
        except NotConnected:
            with acting(db, module, CustomerPlaceChange, "drop", cause="nothing_found"):
                row.status, row.note = PlaceState.CLOSED, "Not connected; nothing sent"
            return
        words = address_words(db, address)
    found, answer = None, "The map supplier found nothing"
    try:
        found = client.find(words)
    except ConnectionError:
        answer = "The map supplier did not answer"
    with sessions.transaction() as db:
        row = db.get(CustomerPlaceChange, record_id, with_for_update=True)
        if row is None or row.status != PlaceState.ASKED:
            return  # dropped meanwhile
        address = db.get(CustomerAddress, row.address_id)
        if found is not None and address is not None:
            if (address.latitude, address.longitude) != (
                found.latitude,
                found.longitude,
            ):
                with acting(
                    db, module, CustomerPlaceChange, "propose", cause="map_answered"
                ):
                    row.status = PlaceState.PROPOSED
                    row.latitude, row.longitude = found.latitude, found.longitude
                    row.rough = not found.exact
                    said = ROUGH_WORDS if row.rough else "Found by the map supplier"
                    row.note = f"{said}: {found.label}"[:400]
                return
            answer = "The map supplier gave the pin that is already there"
        with acting(db, module, CustomerPlaceChange, "drop", cause="nothing_found"):
            row.status, row.note = PlaceState.CLOSED, answer


def look_job(sessions: Any, scope: Any, context: Any) -> Any:
    tenant_id = context.tenant_id
    change = CustomerPlaceChange
    with sessions.transaction() as db:
        ids = []
        if _Finder().ready(db, tenant_id):
            ids = list(
                db.scalars(
                    sa.select(change.id)
                    .where(
                        change.tenant_id == tenant_id,
                        change.status == PlaceState.ASKED,
                        change.reference == LOOKUP,
                        change.visit_id.is_(None),
                        change.note.is_(None),
                    )
                    .order_by(change.created_at)
                    .limit(20)
                )
            )
    for record_id in ids:
        _look(sessions, tenant_id, record_id)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(context).__module__]
    return runner.JobOutcome(detail="read", counters={"asked": len(ids)})


_TITLE: Final = T("customers.point_lookup", "Looking addresses up on the map")

module = ModuleManifest(
    code=CODE,
    version="0.1.0a1",
    core=False,
    joins=("customers", "integration"),
    effects=("sends_outside",),
    switch=ON,
    job_package="dotmac_customers",
    jobs=(
        JobSpec(
            code="look_up_points",
            handler="dotmac_customers.point_lookup_link:look_job",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            min_interval_seconds=60,
            max_interval_seconds=3600,
            hard_limit_seconds=300,
            held_because="off, nothing is sent; a question waits or is dropped",
            description="Send the addresses asked about to the map supplier.",
        ),
    ),
    setting_domains=("customers_point_lookup",),
    contributions=(Contribution(POINT_FINDER, Partner(CODE, _Finder())),),
    words=(_TITLE,),
    settings_pages=(
        SettingsPageSpec(
            code="customers.point_lookup",
            title=_TITLE,
            group="customers",
            fields=(
                SettingsField(
                    "customers_point_lookup", ON.key, "switch", section="lookup"
                ),
                SettingsField(
                    "customers_point_lookup", PER_HOUR.key, "number", section="lookup"
                ),
                SettingsField(
                    "customers_point_lookup", PER_DAY.key, "number", section="lookup"
                ),
            ),
            sections=(SettingsSection("lookup", _TITLE),),
            search=("map", "address", "pin"),
            read="customers.settings.read",
            manage="customers.settings.manage",
        ),
    ),
)

__all__ = ["CODE", "GEOCODE", "ON", "module"]
