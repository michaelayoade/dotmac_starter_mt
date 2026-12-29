"""The identity provider, through a connection: a stand-in for Mono under the
real identity connector. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import httpx
from dotmac_connector_mono.identity import (
    API_SECRET_KEY,
    IDENTITY_CHECK,
    MonoIdentityConnector,
)
from dotmac_integration import (
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    checks,
    connector_source,
    create_draft,
    enable,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_integration.task_args import CheckArgs
from dotmac_kernel.testing.commands import planted, tenant_session
from sqlalchemy import select

from tests.scenarios.people import Cast


@contextmanager
def identity_provider(
    cast: Cast, known: Mapping[str, Mapping[str, str]]
) -> Iterator[Callable[[], None]]:
    """A connection that answers for each number of ``known`` what the provider
    holds (``firstname``, ``surname``). Yields the worker's turn."""

    def answer(request: httpx.Request) -> httpx.Response:
        import json

        number = json.loads(request.content)["nin"]
        return httpx.Response(200, json={"data": dict(known[number])})

    registry = ConnectorRegistry(
        (MonoIdentityConnector(transport=httpx.MockTransport(answer)),)
    )

    def installed() -> ConnectorRegistry:
        return registry

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="mono_identity",
            name="Made-up identity check",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "identity-key", "made-up-secret", network_targets=targets
        )
        binding = add_binding(
            db, connection, registry=registry, capability_id=IDENTITY_CHECK
        )
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={},
            secret_refs={API_SECRET_KEY: "identity-key"},
            network_targets=targets,
        )
        secrets = {API_SECRET_KEY: "made-up-secret"}
        enable(db, connection, registry=registry, secrets=secrets)
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checks.set_answers(
            db,
            connection,
            offered=[IDENTITY_CHECK],
            chosen=[IDENTITY_CHECK],
            actor_party_id=cast.person("first administrator"),
        )

    def turn() -> None:
        sessions = SimpleNamespace(transaction=session)
        context = SimpleNamespace(tenant_id=cast.organisation)
        with session() as db:
            waiting: list[UUID] = list(
                db.scalars(
                    select(checks.TenantValueCheck.id).where(
                        checks.TenantValueCheck.tenant_id == cast.organisation,
                        checks.TenantValueCheck.status == checks.WAITING,
                    )
                )
            )
        assert waiting, "nothing was asked"
        for check_id in waiting:
            said = tasks.value_check(sessions, CheckArgs(check_id=check_id), context)
            assert said["outcome"] != "not_checked", said

    connector_source.install_connector_source(installed)
    try:
        # the worker reads the installed connectors itself, past the source
        with (
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
        ):
            yield turn
    finally:
        connector_source.install_connector_source(None)
