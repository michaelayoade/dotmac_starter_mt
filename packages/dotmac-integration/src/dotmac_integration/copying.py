"""Copying records between two apps.

A relation is a declaration and settings. The receiving module declares a
``FlowSpec`` once; the connection names the other application. The publishing
module declares a ``Published`` resource; what leaves is chosen here, field by
field, from the fields its definition opens, and nothing until then. Each side
keeps its own ids (``mapping``). No code is written for a pair of applications.

``compare`` asks the other side for its count and fingerprint of ``(id,
version)`` over a period and sets ours beside it. ``read_again`` starts a list
from the beginning; records already taken in are recognised and not applied
twice.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import app_keys
from dotmac_kernel.app_keys import register_mark_hook
from dotmac_kernel.contributions import (
    ContributionError,
    ExtensionPoint,
    active_contributions,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    bind_feed_mark,
    digest_pairs,
    open_fields,
    publish_router,
)
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    SettingDomainsNotInstalledError,
    active_setting_domains,
    install_setting_domains,
)
from dotmac_kernel.setting_scopes import (
    KERNEL_SCOPE_KINDS,
    ScopeKindRegistry,
    SettingScope,
    active_scope_kinds,
    install_scope_kinds,
)
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingDomain,
    SettingSpec,
    SettingValueType,
    StrictSettingResolutionError,
    register_specs,
    resolve,
    resolve_strict,
    upsert_by_key,
    write_owned,
)
from sqlalchemy.orm import Session

from dotmac_integration import checks, connections
from dotmac_integration.execution import advance_checkpoint
from dotmac_integration.flows import flows_of
from dotmac_integration.handshake import SCOPE_KIND
from dotmac_integration.operations import record_operation
from dotmac_integration.planes import bindings, checkpoints, receipts

SUMMARY_CAPABILITY: Final = "app.feed.summary.v1"
#: The period compared: within the publisher's longest summary window.
_PERIOD: Final = timedelta(days=90)

#: resource -> the fields that leave this application.
OFFERS: Final[SettingSpec[Any]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="copy.offers",
    value_type=SettingValueType("json"),
    default={},
    label="Fields other applications may read",
    description="Which fields of each published list leave this application.",
    owned_by="integration.connections",
    change_in="the offered data page",
)
#: The restore mark a person last confirmed for this database.
RESTORE: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="copy.restore_identity",
    value_type=SettingValueType("string"),
    default="",
    label="Confirmed restore mark",
    description="Publishing stops while the mark beside the database differs.",
    owned_by="integration.connections",
    change_in="the offered data page",
)
COMPARE_NIGHTLY: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="copy.compare_nightly",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Compare copied records every night",
    description="Differences show on the connections page.",
)
COMPARE_HOUR: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="copy.compare_hour",
    value_type=SettingValueType("integer"),
    default=1,
    label="Hour of the nightly comparison (UTC)",
    description="The hour in which the comparison is asked for.",
    min_value=0,
    max_value=23,
)
register_specs([OFFERS, RESTORE, COMPARE_NIGHTLY, COMPARE_HOUR])


@dataclass(frozen=True, slots=True)
class Published:
    """A list a module here publishes: its declaration and its columns (the
    dataset's), from which the offerable fields come."""

    code: str
    declaration: ResourceDeclaration
    columns: tuple[Any, ...]

    def router(self) -> Any:
        """The addresses; the module puts them in its ``api_routers``."""

        def fields(db: Any, principal: Any) -> frozenset[str] | None:
            chosen = offered(db, principal.tenant_id, self)
            return chosen or None

        def mark(db: Any, principal: Any) -> tuple[str, bool]:
            return restore_state(db, principal.tenant_id)

        return publish_router(self.declaration, fields=fields, mark=mark)


POINT: Final = "integration.published"
EXTENSION_POINT: Final = ExtensionPoint(POINT, Published, key="code")


def declared() -> tuple[Published, ...]:
    try:
        entries = active_contributions(POINT)
    except ContributionError:
        return ()
    return tuple(entry for entry in entries if isinstance(entry, Published))


def _scope(tenant_id: UUID) -> SettingScope:
    return SettingScope(
        kind=SCOPE_KIND,
        tenant_id=tenant_id,
        scope_id=uuid.uuid5(tenant_id, "copy.offers"),
    )


def restore_state(db: Any, tenant_id: UUID) -> tuple[str, bool]:
    """``app_keys.feed_state``, and stopped also when the mark confirmed here
    no longer matches."""
    held = str(resolve(db, RESTORE, scope=_scope(tenant_id)) or "")
    found, stopped = app_keys.feed_state(db)
    return found, stopped or (bool(held) and found != held)


# every published list sends the mark, the hand-made ones too
bind_feed_mark(lambda db, principal: restore_state(db, principal.tenant_id))


def _record_mark(db: Any, tenant_id: UUID, found: str, **by: Any) -> None:
    upsert_by_key(
        db,
        RESTORE.domain,
        RESTORE.key,
        found,
        scope=_scope(tenant_id),
        changed_by=SettingChangeContext(**by),
    )


def confirm_marks(connection: Any) -> int:
    """`dotmac-app-key confirm-restore`, and nothing else, takes the mark now
    beside the database as each organisation's own: after a restore, who changes
    connections can't open the lists again. Returns how many organisations had
    confirmed another mark."""
    found = app_keys.file_mark()
    settings_table: Any = DomainSetting.__table__
    if not found or not sa.inspect(connection).has_table(settings_table.name):
        return 0
    _declarations()
    differed = 0
    with Session(bind=connection) as db:
        for tenant_id in db.scalars(sa.select(Tenant.id)).all():
            held = str(resolve(db, RESTORE, scope=_scope(tenant_id)) or "")
            if held == found:
                continue
            differed += bool(held)
            _record_mark(db, tenant_id, found, reason="confirmed on the server")
        db.flush()
    return differed


def _declarations() -> None:
    """The command builds no app: what a write of the setting needs."""
    from dotmac_integration.manifest import module

    try:
        active_setting_domains()
    except SettingDomainsNotInstalledError:
        install_setting_domains(SettingDomainRegistry.from_manifests((module,)))
    if not active_scope_kinds().is_declared(SCOPE_KIND):
        install_scope_kinds(
            ScopeKindRegistry.from_specs((*KERNEL_SCOPE_KINDS, *module.scope_kinds))
        )


register_mark_hook(confirm_marks)


def _offers(db: Any, tenant_id: UUID) -> dict[str, list[str]]:
    try:
        value = resolve_strict(db, OFFERS, scope=_scope(tenant_id))
    except StrictSettingResolutionError:
        return {}
    return dict(value or {})


def offered(db: Any, tenant_id: UUID, published: Published) -> frozenset[str]:
    """Chosen and still open: a field the definition closed no longer leaves."""
    chosen = _offers(db, tenant_id).get(published.code, ())
    return frozenset(chosen) & open_fields(published.columns)


def set_offered(
    db: Any,
    tenant_id: UUID,
    published: Published,
    *,
    chosen: list[str],
    actor_party_id: UUID,
) -> None:
    held = _offers(db, tenant_id)
    kept = sorted(set(chosen) & open_fields(published.columns))
    if kept:
        held[published.code] = kept
    else:
        held.pop(published.code, None)
    write_owned(
        db,
        OFFERS,
        held,
        command="integration.connections",
        scope=_scope(tenant_id),
        changed_by=SettingChangeContext(actor_party_id=actor_party_id),
        reason="changed on the offered data page",
    )
    if not resolve(db, RESTORE, scope=_scope(tenant_id)) and app_keys.file_mark():
        _record_mark(
            db,
            tenant_id,
            app_keys.file_mark(),
            actor_party_id=actor_party_id,
            reason="first mark, on the offered data page",
        )


def _list_of(db: Any, installation: Any, flow: Any) -> Any:
    """The connection's checkpoint row of this flow's list, or ``None``."""
    tenant_id = installation.tenant_id
    held, lists = bindings(tenant_id), checkpoints(tenant_id)
    return db.execute(
        sa.select(lists)
        .join(held, held.id == lists.capability_binding_id)
        .where(
            lists.tenant_id == tenant_id,
            held.installation_id == installation.id,
            held.capability_id == flow.capability_id,
            lists.job_key == flow.resource,
        )
    ).scalar_one_or_none()


def read_again(db: Any, installation: Any, flow: Any, *, actor: str) -> None:
    """Start the list from the beginning. A read in flight loses and is dropped."""
    found = _list_of(db, installation, flow)
    if found is not None:
        start_over(db, installation.tenant_id, found, actor=actor)


def start_over(db: Any, tenant_id: UUID, found: Any, *, actor: str) -> None:
    """:func:`read_again` for a list whose row is already in hand."""
    advance_checkpoint(
        db,
        checkpoint=found,
        cursor={"cursor": None},
        expected_version=found.version,
    )
    found.next_attempt_at = datetime.now(UTC)
    record_operation(
        db,
        action="flow.read_again",
        entity_type="polling_checkpoint",
        entity_id=str(found.id),
        details={"actor": actor},
        tenant_id=tenant_id,
    )


def compare(db: Any, installation: Any, flow: Any, *, actor_party_id: UUID) -> None:
    """Ask the other side for its summary of the last period."""
    now = datetime.now(UTC)
    checks.ask_list(
        db,
        tenant_id=installation.tenant_id,
        capability_id=SUMMARY_CAPABILITY,
        asked_by=actor_party_id,
        connection_id=installation.id,
        field=flow.resource,
        question={
            "resource": flow.resource,
            "window_from": (now - _PERIOD).isoformat(),
            "window_to": now.isoformat(),
        },
    )


def _last_asked(db: Any, installation: Any, flow: Any) -> Any:
    from dotmac_integration.checks import TenantValueCheck

    return db.execute(
        sa.select(TenantValueCheck)
        .where(
            TenantValueCheck.tenant_id == installation.tenant_id,
            TenantValueCheck.capability_id == SUMMARY_CAPABILITY,
            TenantValueCheck.record_id == str(installation.id),
            TenantValueCheck.field == flow.resource,
        )
        .order_by(TenantValueCheck.asked_at.desc())
        .limit(1)
    ).scalar_one_or_none()


def compare_due(db: Any, tenant_id: UUID) -> int:
    """The nightly comparison of every list being copied; how many were asked."""
    now = datetime.now(UTC)
    if not resolve(db, COMPARE_NIGHTLY, tenant_id=tenant_id) or now.hour != int(
        resolve(db, COMPARE_HOUR, tenant_id=tenant_id)
    ):
        return 0
    asked = 0
    for installation in connections.listed(db, tenant_id):
        if installation.state != "enabled":
            continue
        for flow in _flows(db, installation):
            last = _last_asked(db, installation, flow)
            # An hour's ticks and a restart ask once a night.
            if last is None or _aware(last.asked_at) < now - timedelta(hours=20):
                compare(db, installation, flow, actor_party_id=checks.SCHEDULE)
                asked += 1
    return asked


def _flows(db: Any, installation: Any) -> tuple[Any, ...]:
    revision = connections.current_revision(db, installation)
    config = {} if revision is None else dict(revision.config_json or {})
    return flows_of(installation.connector_key, config)


def differs(db: Any, installation: Any) -> bool:
    """Did the last comparison of any of its lists find a difference?"""
    for flow in _flows(db, installation):
        found = comparison(db, installation, flow)
        if found is not None and found["tone"] == "warning":
            return True
    return False


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _moment(value: object) -> datetime:
    found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return _aware(found)


def _held(
    db: Any, installation: Any, flow: Any, start: datetime, end: datetime
) -> list[tuple[str, int]]:
    """The latest version of each record taken in, changed in the period."""
    tenant_id = installation.tenant_id
    inbox = receipts(tenant_id)
    latest: dict[str, tuple[int, datetime]] = {}
    for payload in db.execute(
        sa.select(inbox.payload_json).where(
            inbox.tenant_id == tenant_id,
            inbox.installation_id == installation.id,
            inbox.job_key == flow.resource,
            inbox.state == "processed",
        )
    ).scalars():
        if not isinstance(payload, Mapping) or "version" not in payload:
            continue  # erased content no longer says
        record, version = str(payload["id"]), int(payload["version"])
        if record not in latest or version > latest[record][0]:
            latest[record] = (version, _moment(payload["updated_at"]))
    return [
        (record, version)
        for record, (version, moment) in latest.items()
        if start <= moment < end
    ]


def comparison(db: Any, installation: Any, flow: Any) -> dict[str, str] | None:
    """What the last comparison says now, or ``None`` if none was asked."""
    check = _last_asked(db, installation, flow)
    if check is None:
        return None
    if check.status == checks.WAITING:
        return {"label": "Comparing", "tone": "neutral"}
    answer = check.answer or {}
    if check.status != checks.ANSWERED or not answer.get("settled"):
        return {"label": "Not compared", "tone": "neutral"}
    # what the other side says it no longer sends us is not held against it
    gone = set(answer.get("left_out") or ())
    held = _held(db, installation, flow, _moment(answer["from"]), _moment(answer["to"]))
    ours = digest_pairs(pair for pair in held if pair[0] not in gone)
    if ours == (answer.get("count"), answer.get("digest")):
        return {"label": "Same", "tone": "positive"}
    return {
        "label": f"Differs: {answer.get('count')} there, {ours[0]} here",
        "tone": "warning",
    }


def agrees(db: Any, installation: Any, flow: Any) -> bool:
    """Whether the last comparison says Same and still speaks for what we hold:
    it was asked after the last change received."""
    found = comparison(db, installation, flow)
    if found is None or found["tone"] != "positive":
        return False
    inbox = receipts(installation.tenant_id)
    newest = db.execute(
        sa.select(sa.func.max(inbox.received_at)).where(
            inbox.tenant_id == installation.tenant_id,
            inbox.installation_id == installation.id,
            inbox.job_key == flow.resource,
        )
    ).scalar_one_or_none()
    asked_at = _aware(_last_asked(db, installation, flow).asked_at)
    return newest is None or _aware(newest) < asked_at


__all__ = [
    "COMPARE_HOUR",
    "COMPARE_NIGHTLY",
    "EXTENSION_POINT",
    "OFFERS",
    "POINT",
    "SUMMARY_CAPABILITY",
    "RESTORE",
    "Published",
    "agrees",
    "compare",
    "compare_due",
    "comparison",
    "confirm_marks",
    "declared",
    "differs",
    "offered",
    "read_again",
    "restore_state",
    "set_offered",
    "start_over",
]
