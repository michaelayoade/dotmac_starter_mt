"""What a service tells the network: the wanted state of its login and device,
and whose a service is for the login server. Runs exactly when services, network
access and network control all run; without them services says nothing."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner, link_on
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.module_choice import owing
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    register_specs,
    resolve_value,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_network_access import AccessState, ProjectAccessPolicy
from dotmac_network_access.logins import (
    LoginState,
    password_for_connector,
    password_version,
)
from dotmac_network_access.models import AccessLogin, AccessProjectionRow
from dotmac_network_access.service import project_access_policy
from dotmac_network_control import desired, kinds, sending
from dotmac_network_control.models import (
    ChangeStatus,
    DeviceAccess,
    DeviceChange,
    DeviceSection,
)
from dotmac_network_control.sections import compose_configuration
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_services import ports
from dotmac_services.contracts import CauseKind, ServiceStatus
from dotmac_services.manifest import _SETTINGS
from dotmac_services.models import ServiceInstance, ServiceLifecycleEvent
from dotmac_services.running import is_on, replan, standing_causes
from dotmac_services.settings import (
    LOGIN_PENDING_TEXT,
    NETWORK_SWITCH,
    VLAN_PATHS,
)

_SECTION = "configuration"
_CODE = "services_network"
_LOG = logging.getLogger(__name__)
_NOT_TOLD = "the network isn't told: stops and starts are done by hand"

#: Holds what this link does that gives or takes access. The network is told
#: nothing until this is switched on.
TELL_NETWORK: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain(_CODE),
    key="tell_network",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Tell the network who is on and off",
    description=(
        "While off nothing is told: a switch-off is not sent, and a customer who "
        "has paid is not put back on."
    ),
)
register_specs([TELL_NETWORK])


def _standing(db: Session, tenant_id: UUID) -> tuple[LocalizedText, dict] | None:
    """Beside the switch: before it is turned off, and while it is off. Counted
    from what the run wrote on the services, never service by service."""

    def count(*where: Any) -> int:
        return (
            db.scalar(
                select(func.count())
                .select_from(ServiceInstance)
                .where(ServiceInstance.tenant_id == tenant_id, *where)
            )
            or 0
        )

    if not link_on(db, tenant_id, _CODE):
        return (
            LocalizedText(
                "services.network.off",
                "The network isn't told: stops and starts are done by hand. At the "
                "last run, to put back by hand: {back}; to stop by hand: {stop}. "
                "Both are lists under Services. Switched on, no stop is sent to "
                "an ended service on the second list until a person sends it "
                "from there.",
            ),
            {
                "back": count(ServiceInstance.put_back_due.is_(True)),
                "stop": count(ServiceInstance.stop_due.is_(True)),
            },
        )
    stopped = count(
        ServiceInstance.network_on.is_(False),
        ServiceInstance.status != ServiceStatus.TERMINATED,
    )
    if not stopped:
        return None
    return (
        LocalizedText(
            "services.network.before_off",
            "Services stopped by us now: {stopped}. Switched off, none is put back "
            "by itself: each that should be on again is listed under Services, To "
            "put back by hand.",
        ),
        {"stopped": stopped},
    )


def _setting(db: Session, tenant_id: UUID, spec: object) -> str:
    domain, key = spec.domain, spec.key  # type: ignore[attr-defined]
    return str(resolve_value(db, domain, key, tenant_id=tenant_id) or "")


#: Shown on a service whose device somebody else is recorded with.
_ALSO_ANOTHERS = "this device is also recorded with another service"


def _note_waiting(db: Session, tenant_id: UUID, service_id: UUID) -> None:
    """While nothing is told, a login whose name or password changed since it was
    last wished says so to its customer. Stops and starts are not said: the
    customer asked nothing."""
    login = db.scalar(
        select(AccessLogin).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == str(service_id),
        )
    )
    if login is None:
        return
    held = db.scalar(
        select(DeviceSection.wanted)
        .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceAccess.device_ref == f"login:{login.id}",
            DeviceSection.section == desired.LOGIN,
        )
    )
    if not held:
        return
    wished = json.loads(held)
    waits = (wished.get("username"), wished.get("secret_version")) != (
        login.username,
        password_version(login),
    )
    login.pending_note = _setting(db, tenant_id, LOGIN_PENDING_TEXT) if waits else None


def _still_wanted(
    db: Session,
    tenant_id: UUID,
    device_ref: str,
    section: str,
    harm: str,
    values: Mapping[str, Any],
) -> str:
    """Asked as something waiting is about to be planned or sent. No stop or
    start goes while the switch is off, and nothing that is no longer so. A
    router's other changes go their own way."""
    login = None
    if device_ref.startswith("login:"):
        login = db.get(AccessLogin, UUID(device_ref.removeprefix("login:")))
        service = None
        if login is not None and login.tenant_id == tenant_id:
            try:
                service = db.get(ServiceInstance, UUID(login.service_ref))
            except ValueError:
                service = None
    else:
        # capitals make no other device (D-568): a live one first, then the
        # exact spelling
        service = db.scalar(
            select(ServiceInstance)
            .where(
                ServiceInstance.tenant_id == tenant_id,
                func.upper(func.trim(ServiceInstance.device_ref))
                == normalize_serial(device_ref),
            )
            .order_by(
                ServiceInstance.status == ServiceStatus.TERMINATED,
                ServiceInstance.device_ref != device_ref,
            )
            .limit(1)
        )
    if service is None or section == "remote_access":
        return ""  # no service's wish
    if not device_ref.startswith("login:"):
        if not _switches(db, tenant_id, values):
            return ""  # nothing that stops or starts it
        if _device_is_anothers(db, tenant_id, service):
            # whose it is decides a person, never whichever spelling was found
            return f"not sent: {_ALSO_ANOTHERS}"
    if not link_on(db, tenant_id, _CODE):
        return f"not sent: {_NOT_TOLD}"
    on = is_on(service.status)
    if login is not None:
        on = on and login.state == LoginState.active
        takes, gives = harm == "off", harm == sending.RESTORE
    else:
        takes, gives = _device_says(db, tenant_id, values)
    if takes and on:
        return "not sent: the service is on"
    if gives and not on:
        return "not sent: the service is off"
    return ""


def _switches(db: Session, tenant_id: UUID, values: Mapping[str, Any]) -> bool:
    """Whether these device values touch what stops and starts it."""
    held = values.get("parameters", values)
    try:
        switch = json.loads(_setting(db, tenant_id, NETWORK_SWITCH))
        return any(path in held for path in switch)
    except (ValueError, TypeError):
        return False


def _device_says(
    db: Session, tenant_id: UUID, values: Mapping[str, Any]
) -> tuple[bool, bool]:
    """Whether these device values switch the service off, or on."""
    held = values.get("parameters", values)
    try:
        switch = json.loads(_setting(db, tenant_id, NETWORK_SWITCH))
        said = [(held[path], spec) for path, spec in switch.items() if path in held]
        found = [
            (value["value"] if isinstance(value, Mapping) else value, spec)
            for value, spec in said
        ]
        takes = bool(found) and all(v == spec["off"] for v, spec in found)
        gives = bool(found) and all(v == spec["on"] for v, spec in found)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False, False
    return takes, gives


def _login_waits(db: Session, tenant_id: UUID, login_id: UUID) -> str:
    """Why the sign-in server does not hold what is wished for this login, or "".
    A login nothing is wished for has nothing to wait for."""
    section = db.scalar(
        select(DeviceSection.id)
        .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
        .where(
            DeviceSection.tenant_id == tenant_id,
            DeviceAccess.device_ref == f"login:{login_id}",
            DeviceSection.section == desired.LOGIN,
        )
    )
    if section is None:
        return ""
    waits = desired.login_waits(db, tenant_id=tenant_id, login_id=login_id)
    if not waits:
        return ""
    last = db.scalar(
        select(DeviceChange.state)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceChange.section_id == section,
        )
        .order_by(DeviceChange.before_at.desc())
        .limit(1)
    )
    if last == ChangeStatus.REFUSED:
        return "the sign-in server refused it"
    return waits


def _as_recorded(db: Session, tenant_id: UUID, device_ref: str) -> str:
    """The name as the device's record spells it (D-568); as given where there
    is no record, or several that differ only in capitals and none is exact."""
    try:
        access = desired.access_of(db, tenant_id, device_ref)
    except desired.DeviceError:
        return device_ref
    return device_ref if access is None else access.device_ref


def _device_is_anothers(db: Session, tenant_id: UUID, service: ServiceInstance) -> bool:
    """Another service not ended names the device, or its record has another
    customer's account. Then nothing is sent for it, by any service: a person
    decides whose it is."""
    ref = normalize_serial(str(service.device_ref))
    named = db.scalar(
        select(ServiceInstance.id)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.id != service.id,
            ServiceInstance.status != ServiceStatus.TERMINATED,
            func.upper(func.trim(ServiceInstance.device_ref)) == ref,
        )
        .limit(1)
    )
    if named is not None:
        return True
    accounts = db.scalars(
        select(DeviceAccess.account_id).where(
            DeviceAccess.tenant_id == tenant_id,
            func.upper(func.trim(DeviceAccess.device_ref)) == ref,
        )
    )
    return any(a is not None and a != service.customer_id for a in accounts)


def _held_for_another(
    db: Session, tenant_id: UUID, service: ServiceInstance
) -> DeviceChange | None:
    """The newest change of this service's device, where it was not sent
    because another service named the device."""
    ref = normalize_serial(str(service.device_ref))
    found = db.execute(
        select(DeviceChange, DeviceSection.wanted)
        .join(DeviceSection, DeviceSection.id == DeviceChange.section_id)
        .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
        .where(
            DeviceChange.tenant_id == tenant_id,
            DeviceSection.tenant_id == tenant_id,
            DeviceSection.section == _SECTION,
            func.upper(func.trim(DeviceAccess.device_ref)) == ref,
        )
        .order_by(DeviceChange.before_at.desc())
        .limit(1)
    ).first()
    if found is None:
        return None
    change, wanted = found
    if change.state != ChangeStatus.NOT_SENT or _ALSO_ANOTHERS not in (
        change.reason or ""
    ):
        return None
    # an ended service claims only a stop: a start held for the service that
    # has the device now is that one's
    if service.status == ServiceStatus.TERMINATED and not (
        wanted and _device_says(db, tenant_id, json.loads(wanted))[0]
    ):
        return None
    return change


class _Network:
    """The wanted state is kept by network access, the device change is planned
    and carried by network control. A device that isn't reached by a connection,
    or a switch that isn't set up, is said and shown; nothing is guessed."""

    def want(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        *,
        on: bool,
        actor_ref: str,
        now: datetime,
    ) -> str:
        if not link_on(db, tenant_id, _CODE):
            return _NOT_TOLD
        login = db.scalar(
            select(AccessLogin).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == str(service_id),
            )
        )
        changes = db.scalar(
            select(func.count()).where(
                ServiceLifecycleEvent.tenant_id == tenant_id,
                ServiceLifecycleEvent.service_id == service_id,
            )
        )
        secret = 0 if login is None else password_version(login)
        service = db.get(ServiceInstance, service_id)
        speed = None if service is None else _speed_of(db, service)
        if service is not None:
            service.speed_said = (
                None
                if speed is None
                else f"{speed[0] / 1000:g} Mbit/s down, {speed[1] / 1000:g} up"
            )
        attributes = _login_attributes(
            service,
            speed,
            _committed_of(db, service),
            _routes_of(db, service),
        )
        decision = f"service:{service_id}:{'on' if on else 'off'}:{changes}:{secret}"
        if attributes:
            decision += f":{sha256(repr(attributes).encode()).hexdigest()[:12]}"
        # Also with network access switched off: the wish of a service that
        # exists and its event are still written, so that the service can be
        # ended, handed over or put back on.
        with owing("network_access"):
            project_access_policy(
                db,
                tenant_id=tenant_id,
                command=ProjectAccessPolicy(
                    subject_ref=str(service_id),
                    desired_state=AccessState.ENABLED if on else AccessState.SUSPENDED,
                    policy_code="service",
                    policy_version="1",
                    attributes=attributes,
                    decision_ref=decision,
                ),
            )
        waits = None
        if login is not None:
            waits = desired.want_login(
                db,
                tenant_id=tenant_id,
                login_id=login.id,
                username=login.username,
                secret_version=password_version(login),
                on=on and login.state == LoginState.active,
                service_kind=login.kind.value,
                decision_ref=decision,
                actor_ref=actor_ref,
                now=now,
                attributes={
                    **{k: v for k, v in attributes if k != "framed_route"},
                    "framed_route": [v for k, v in attributes if k == "framed_route"],
                },
                # only where a missing payment is all that keeps it off: a login
                # staff switched off is refused, whatever is owed
                unpaid=service is not None
                and login.state == LoginState.active
                and {cause.kind for cause in standing_causes(db, service)}
                == {CauseKind.NOT_PAID},
            )
            # the customer reads this: the company's words, not our reason
            login.pending_note = (
                _setting(db, tenant_id, LOGIN_PENDING_TEXT) if waits else None
            )
        if service is None or not service.device_ref:
            if waits is not None:
                return waits
            # nothing on the network: there is nothing to switch off
            return "no device or login is recorded" if on else ""
        if _device_is_anothers(db, tenant_id, service):
            ended = service.status == ServiceStatus.TERMINATED
            return waits or ("" if ended else _ALSO_ANOTHERS)
        try:
            clear = desired.hand_to(
                db,
                tenant_id=tenant_id,
                device_ref=service.device_ref,
                holder=str(service_id),
                now=now,
            )
        except desired.DeviceError as error:
            # said on the service: the payment or end that asked is still saved
            return str(error)
        if not clear:
            return "the device is not clear to be given to this service"
        return (
            self._device(db, tenant_id, service, on=on, actor_ref=actor_ref, now=now)
            or waits
            or ""
        )

    def _device(
        self,
        db: Session,
        tenant_id: UUID,
        service: ServiceInstance,
        *,
        on: bool,
        actor_ref: str,
        now: datetime,
    ) -> str:
        try:
            access = desired.access_of(db, tenant_id, service.device_ref or "")
        except desired.DeviceError as error:
            return str(error)
        if access is None or not kinds.of(access.device_type).home:
            return "this device can't be switched from here yet"
        switch = _setting(db, tenant_id, NETWORK_SWITCH)
        try:
            said = {
                path: {"value": spec["on" if on else "off"], "type": spec["type"]}
                for path, spec in json.loads(switch).items()
            }
        except (ValueError, KeyError, TypeError, AttributeError):
            return "the switch values are not set up"
        if not said:
            return "the switch values are not set up"
        held = db.scalar(
            select(DeviceSection.wanted).where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.access_id == access.id,
                DeviceSection.section == _SECTION,
            )
        )
        try:
            desired.set_wanted(
                db,
                tenant_id=tenant_id,
                access_id=access.id,
                section=_SECTION,
                # the VLAN is composed in, never left out (D-179)
                wanted=compose_configuration(
                    service=said,
                    profile={},
                    pack={} if held is None else json.loads(held)["parameters"],
                    vlan=service.vlan,
                    vlan_paths=_setting(db, tenant_id, VLAN_PATHS),
                ),
                writer="pon_access",
                actor_ref=actor_ref,
                now=now,
            )
        except ValueError as error:
            return str(error)
        return ""

    def hold(self, db: Session, tenant_id: UUID, service_id: UUID, *, on: bool) -> str:
        if link_on(db, tenant_id, _CODE):
            return ""
        _note_waiting(db, tenant_id, service_id)
        return _NOT_TOLD

    def session_by_hand(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        login_id = db.scalar(
            select(AccessLogin.id).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == str(service_id),
            )
        )
        return (
            login_id is not None
            and desired.session_unclosable(db, tenant_id=tenant_id, login_id=login_id)
            # only once the server has taken the stop: a stop that is held or
            # not sent yet puts nobody on the list of those to cut off
            and self.stopped(db, tenant_id, service_id)
        )

    def stopped(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        login_id = db.scalar(
            select(AccessLogin.id).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == str(service_id),
            )
        )
        service = db.get(ServiceInstance, service_id)
        refs = [] if login_id is None else [(f"login:{login_id}", desired.LOGIN)]
        if service is not None and service.device_ref:
            refs.append((service.device_ref, _SECTION))
        for ref, section in refs:
            router = section == _SECTION
            if router and _device_is_anothers(db, tenant_id, service):
                continue
            # a sign-in server says what it applied; a router only what the last
            # look found
            if router:
                ref = _as_recorded(db, tenant_id, ref)
            found = db.execute(
                select(DeviceSection.applied, DeviceSection.seen)
                .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
                .where(
                    DeviceSection.tenant_id == tenant_id,
                    DeviceAccess.device_ref == ref,
                    DeviceSection.section == section,
                )
            ).first()
            if found is None:
                continue
            held = found.seen if router else found.applied
            if router and held is None:
                # a new look is awaited: it stays as it was listed
                if service.put_back_due or service.put_back_done_at is not None:
                    return True
                continue
            if not held:
                continue
            if router:
                if _device_says(db, tenant_id, json.loads(held))[0]:
                    return True
            elif not json.loads(held).get("on"):
                return True
        return False

    def seen_off_since(
        self, db: Session, tenant_id: UUID, service_id: UUID, moment: datetime
    ) -> bool:
        service = db.get(ServiceInstance, service_id)
        if service is None or not service.device_ref:
            return False
        if _device_is_anothers(db, tenant_id, service):
            return False
        seen = db.scalar(
            select(DeviceSection.seen)
            .join(DeviceAccess, DeviceAccess.id == DeviceSection.access_id)
            .where(
                DeviceSection.tenant_id == tenant_id,
                DeviceAccess.device_ref
                == _as_recorded(db, tenant_id, service.device_ref),
                DeviceSection.section == _SECTION,
                DeviceSection.seen_at > moment,
            )
        )
        return bool(seen) and _device_says(db, tenant_id, json.loads(seen))[0]

    def follow(self, db: Session, tenant_id: UUID, service_id: UUID) -> str:
        if not link_on(db, tenant_id, _CODE):
            # what was said when it was told stays
            held = db.get(ServiceInstance, service_id)
            return (held.network_problem if held else "") or ""
        login = db.scalar(
            select(AccessLogin).where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == str(service_id),
            )
        )
        waits = "" if login is None else _login_waits(db, tenant_id, login.id)
        if login is not None and not waits:
            login.pending_note = None
        service = db.get(ServiceInstance, service_id)
        if service is None or not service.device_ref:
            return waits
        if _device_is_anothers(db, tenant_id, service):
            ended = service.status == ServiceStatus.TERMINATED
            if _held_for_another(db, tenant_id, service) is not None:
                # not sent: nothing is confirmed, so the run goes on looking and
                # plans it again once the names are right. An ended one's held
                # stop harms nobody and is only shown.
                service.network_on = None
                return waits or _ALSO_ANOTHERS
            return waits or ("" if ended else _ALSO_ANOTHERS)
        try:
            access = desired.access_of(db, tenant_id, service.device_ref)
        except desired.DeviceError as error:
            return str(error)
        section = access and db.scalar(
            select(DeviceSection).where(
                DeviceSection.tenant_id == tenant_id,
                DeviceSection.access_id == access.id,
                DeviceSection.section == _SECTION,
            )
        )
        if section is None or not section.difference:
            return waits
        last = db.scalar(
            select(DeviceChange)
            .where(
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.section_id == section.id,
            )
            .order_by(DeviceChange.before_at.desc())
            .limit(1)
        )
        # Planned once for a wish: a change that ended without the wished state
        # stays shown as a difference for a person.
        held = last is not None and last.state == ChangeStatus.NOT_SENT
        anothers = held and _ALSO_ANOTHERS in (last.reason or "")
        if last is None or (
            last.state == ChangeStatus.CANCELLED
            or (held and _NOT_TOLD in (last.reason or ""))
            # the names are right again, or this wouldn't be reached
            or anothers
            or _newer(section, last)
        ):
            try:
                desired.plan_change(
                    db,
                    tenant_id=tenant_id,
                    section_id=section.id,
                    requested_by="services",
                    now=datetime.now(UTC),
                )
            except ValueError:
                # not looked at yet, or another change is open
                if anothers:
                    service.network_on = None
        return f"the device differs in {section.difference}"


def _newer(section: DeviceSection, change: DeviceChange) -> bool:
    wished, planned = section.wanted_at, change.before_at
    if wished is None or planned is None:
        return False
    return wished.replace(tzinfo=None) > planned.replace(tzinfo=None)


def _speed_of(db: Session, service: ServiceInstance) -> tuple[int, int] | None:
    """(down, up) in kbit/s: what a policy says instead, else the plan's."""
    instead = ports.speed_instead(db, service.tenant_id, service.id)
    if instead is not None:
        return instead
    if service.subscription_id is None:
        return None
    return ports.plan_speeds(db, service.tenant_id, service.subscription_id)


def _committed_of(db: Session, service: ServiceInstance) -> tuple[int, int] | None:
    """(down, up) a dedicated line is promised at least."""
    if service.subscription_id is None:
        return None
    return ports.committed_speeds(db, service.tenant_id, service.subscription_id)


def _routes_of(db: Session, service: ServiceInstance) -> tuple[tuple[str, int], ...]:
    keeper = ports.addresses()
    return () if keeper is None else keeper.routes_of(db, service)


def _rate(
    speed: tuple[int, int] | None, committed: tuple[int, int] | None
) -> str | None:
    """The login server's words for a speed; upload first, as the router reads
    it from its own side."""
    if speed is None:
        return None
    rate = f"{speed[1]}k/{speed[0]}k"
    if committed:
        floor = f"{min(committed[1], speed[1])}k/{min(committed[0], speed[0])}k"
        rate = f"{rate} 0/0 0/0 0/0 8 {floor}"
    return rate


def follow_speeds(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """A speed can change with nothing saved here: an extra is paid or taken
    back, or agreed terms begin. Where what the network was told is no longer
    what the service should have, it is told again."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        ids = list(
            db.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.status != ServiceStatus.TERMINATED,
                    ServiceInstance.subscription_id.is_not(None),
                    ServiceInstance.activated_at.is_not(None),
                    # not confirmed yet: the services run tells it anyway
                    ServiceInstance.network_on.is_not(None),
                )
            )
        )
    told, failed = 0, 0
    for service_id in ids:
        try:
            with sessions.transaction() as db:
                if _speed_differs(db, tenant_id, service_id):
                    replan(
                        db,
                        tenant_id,
                        service_id,
                        actor_ref="speed",
                        now=datetime.now(UTC),
                    )
                    told += 1
        except Exception:  # the others are done; this one is tried again
            _LOG.exception("a service's speed was not followed")
            failed += 1
    if failed:
        raise RuntimeError(f"{failed} services' speeds could not be followed")
    return JobOutcome(counters={"looked_at": len(ids), "told": told})


def _speed_differs(db: Session, tenant_id: UUID, service_id: UUID) -> bool:
    service = db.get(ServiceInstance, service_id)
    wished = db.scalar(
        select(AccessProjectionRow.attributes).where(
            AccessProjectionRow.tenant_id == tenant_id,
            AccessProjectionRow.subject_ref == str(service_id),
        )
    )
    if service is None or wished is None:  # nothing was ever said for it
        return False
    said = {str(key): str(value) for key, value in wished}.get("rate_limit")
    return said != _rate(_speed_of(db, service), _committed_of(db, service))


def _login_attributes(
    service: ServiceInstance | None,
    speed: tuple[int, int] | None,
    committed: tuple[int, int] | None = None,
    routes: tuple[tuple[str, int], ...] = (),
) -> tuple[tuple[str, str], ...]:
    """What the login server is to hand the login, by the .v2 contract's keys."""
    if service is None:
        return ()
    rate = _rate(speed, committed)
    held = (
        ("framed_ipv4_address", service.fixed_address),
        ("delegated_ipv6_prefix", service.delegated_range),
        ("rate_limit", rate),
        *(("framed_route", f"{block} {metric}") for block, metric in routes),
    )
    return tuple((key, value) for key, value in held if value)


def _service_account(db: Session, tenant_id: UUID, service_ref: str) -> UUID | None:
    """Whose account a service is, as the portal signs that customer in."""
    try:
        service = db.get(ServiceInstance, UUID(service_ref))
    except ValueError:
        return None
    if service is None or service.tenant_id != tenant_id:
        return None
    return service.customer_id


def _login_secret(
    db: Session,
    tenant_id: UUID,
    login_id: UUID,
    secret_version: int,
    projection_request_ref: str,
) -> str:
    return password_for_connector(
        db,
        tenant_id=tenant_id,
        login_id=login_id,
        secret_version=secret_version,
        projection_request_ref=projection_request_ref,
    )


def _decide_again(db: Session, tenant_id: UUID, login_ids: tuple[UUID, ...]) -> None:
    """The services of these logins say again what the network is to hold."""
    for service_ref in db.scalars(
        select(AccessLogin.service_ref).where(
            AccessLogin.tenant_id == tenant_id, AccessLogin.id.in_(login_ids)
        )
    ).all():
        replan(
            db,
            tenant_id,
            UUID(service_ref),
            actor_ref="network_control",
            now=datetime.now(UTC),
        )


module = ModuleManifest(
    code="services_network",
    version="0.1.0",
    joins=("services", "network_access", "network_control"),
    setting_domains=(_CODE,),
    effects=("gives_access",),
    switch=TELL_NETWORK,
    job_package="dotmac_services",
    jobs=(
        JobSpec(
            code="follow_speeds",
            handler="dotmac_services.network_link:follow_speeds",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            description="Tell the network a service's speed where it has changed.",
            # what began while it was held is said by the first run after
            held_because="Nothing is told while the network is not; the next "
            "run says the speed then due.",
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="services.network",
            title=LocalizedText("services.network.title", "Network"),
            group="services",
            fields=(
                SettingsField(_CODE, TELL_NETWORK.key, "switch", section="telling"),
            ),
            sections=(
                SettingsSection(
                    "telling",
                    LocalizedText("services.network.section", "Telling the network"),
                ),
            ),
            read=_SETTINGS,
            standing=_standing,
            manage=_SETTINGS,
        ),
    ),
    contributions=(
        Contribution(ports.NETWORK_POINT, Partner("services_network", _Network())),
        Contribution(
            desired.SERVICE_ACCOUNT, Partner("services_network", _service_account)
        ),
        Contribution(desired.LOGIN_SECRET, Partner("services_network", _login_secret)),
        Contribution(sending.DECIDE_AGAIN, Partner("services_network", _decide_again)),
        Contribution(sending.STILL_WANTED, Partner("services_network", _still_wanted)),
    ),
)

__all__ = ["module"]
