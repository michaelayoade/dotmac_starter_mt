"""Router logins and their sessions, between the network modules and the
connector: the password a change needs, what the sign-in server saw, and where a
login is signed in now.

A password is asked for only by a change that is on its way, and nothing is on
its way until a person turns sending on for the server."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_integration import flows
from dotmac_integration.owner_secrets import bind_owner_secret
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_network_access.contracts import (
    AuthenticationOutcome,
    RecordAccounting,
    RecordAuthentication,
    SessionState,
)
from dotmac_network_access.models import AccessSession, NasAttachment
from dotmac_network_access.service import (
    kept_sign_in,
    record_accounting,
    record_authentication,
)
from dotmac_network_control import desired, message_page
from sqlalchemy import select
from sqlalchemy.orm import Session


def _login_password(
    *, credential_id: str, secret_version: int, request_ref: str
) -> str:
    tenant_id = UUID(credential_id.partition(":")[0])
    with resolve_database_runtime().tenant_session(tenant_id) as db:
        return desired.login_secret(
            db,
            tenant_id=tenant_id,
            credential_id=credential_id,
            secret_version=secret_version,
            projection_request_ref=request_ref,
        )


def _kept(
    db: Session, tenant_id: UUID, said: Mapping[str, object]
) -> flows.Kept | None:
    """Of a sign-in not accepted, what somebody typed as the name is stored only
    where it is a login here (D-1547). The same two fields are left aside for a
    login's name too, so a record read again is the same one whether the login
    was there the first time or not."""
    if said["kind"] != "authentication":
        return None
    outcome = AuthenticationOutcome(str(said["outcome"]))
    if outcome is AuthenticationOutcome.ACCEPTED:
        return None
    name, fingerprint = kept_sign_in(
        db,
        tenant_id=tenant_id,
        name=str(said["subject_ref"]),
        outcome=outcome,
        source_ref=str(said["source_ref"]),
        observed_at=datetime.fromisoformat(str(said["observed_at"])),
        nas_ref=str(said["nas_ref"]),
        fingerprint=str(said["fingerprint"]),
    )
    return flows.Kept(
        {**said, "subject_ref": name, "fingerprint": fingerprint},
        ("subject_ref", "fingerprint"),
    )


def _seen(db: Session, record: Any) -> None:
    said = record.payload
    shared = {
        "subject_ref": said["subject_ref"],
        "nas_ref": said["nas_ref"],
        "source_ref": said["source_ref"],
        "observed_at": datetime.fromisoformat(said["observed_at"]),
        "fingerprint": said["fingerprint"],
    }
    if said["kind"] == "authentication":
        record_authentication(
            db,
            tenant_id=record.tenant_id,
            command=RecordAuthentication(
                session_ref=said.get("session_ref"),
                outcome=AuthenticationOutcome(said["outcome"]),
                reason_code=said.get("reason_code"),
                **shared,
            ),
        )
        return
    record_accounting(
        db,
        tenant_id=record.tenant_id,
        command=RecordAccounting(
            connection_ref=str(record.installation_id),
            unique_ref=said.get("unique_ref"),
            reason_code=said.get("reason_code"),
            clock_off=bool(said.get("clock_off")),
            session_ref=said["session_ref"],
            event_kind=said["event_kind"],
            input_octets=said["input_octets"],
            output_octets=said["output_octets"],
            session_seconds=said["session_seconds"],
            **{
                name: datetime.fromisoformat(said[name]) if said.get(name) else None
                for name in ("started_at", "updated_at", "stopped_at")
            },
            **shared,
        ),
    )


def _running(
    db: Session, tenant_id: UUID, username: str, begun_before: datetime | None = None
) -> list[tuple[str, str]]:
    begun = () if begun_before is None else (AccessSession.started_at <= begun_before,)
    return [
        (nas, session)
        for nas, session in db.execute(
            select(AccessSession.nas_ref, AccessSession.session_ref)
            .where(
                AccessSession.tenant_id == tenant_id,
                AccessSession.subject_ref == username,
                AccessSession.state == SessionState.ACTIVE.value,
                *begun,
            )
            # over any connection, each once
            .distinct()
        )
    ]


def _sign_in_servers(
    db: Session, tenant_id: UUID, since: datetime
) -> dict[str, list[str]]:
    """Where sessions were seen lately, and the servers that are recorded."""
    seen = select(AccessSession.nas_ref).where(
        AccessSession.tenant_id == tenant_id, AccessSession.last_seen_at >= since
    )
    known = select(NasAttachment.nas_ref).where(
        NasAttachment.tenant_id == tenant_id, NasAttachment.retired_on.is_(None)
    )
    return {
        "seen": list(db.scalars(seen.distinct())),
        "known": list(db.scalars(known.distinct())),
    }


module = ModuleManifest(
    code="example_radius",
    version="0.1.0a1",
    core=False,
    dependencies=("integration", "network_access"),
    works_with=("network_control",),
    contributions=(
        Contribution(
            flows.FLOW_POINT,
            flows.FlowSpec(
                code="radius_sessions",
                label=LocalizedText("example.flow.radius_sessions", "Router sessions"),
                connector_key="freeradius",
                capability_id="network.access_observation.v2",
                resource="radius_sessions",
                source_application="",
                apply=_seen,
                kept=_kept,
                record_kinds=(),
            ),
        ),
        Contribution(desired.RUNNING_SESSIONS, Partner("example_radius", _running)),
        Contribution(
            message_page.SIGN_IN_SERVERS, Partner("example_radius", _sign_in_servers)
        ),
    ),
)


def install() -> None:
    bind_owner_secret("network.access_projection.v2", _login_password)
