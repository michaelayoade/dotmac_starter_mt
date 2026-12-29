"""The bank says whose account a number is, through a connection: a stand-in
for the provider under the real Paystack lookup connector. Shared by the walks
that pay by bank file. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from dotmac_connector_paystack.lookup import (
    ACCOUNT_CHECK,
    API_SECRET_KEY,
    PaystackLookupConnector,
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
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.testing.commands import planted, tenant_session
from sqlalchemy import select

from tests.scenarios.people import Cast
from tests.test_integration_organisation_pg import _activate, _key


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secret is sealed with, made for this run."""
    key = _key("ak-walk-names")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@contextmanager
def name_check(cast: Cast, holders: Mapping[str, str]) -> Iterator[Callable[[], None]]:
    """A connection that answers who holds each number of ``holders``. Yields
    the worker's turn: every question waiting is asked and answered."""

    def answer(request: httpx.Request) -> httpx.Response:
        name = holders[request.url.params["account_number"]]
        return httpx.Response(
            200, json={"status": True, "data": {"account_name": name}}
        )

    registry = ConnectorRegistry(
        (PaystackLookupConnector(transport=httpx.MockTransport(answer)),)
    )

    def installed() -> ConnectorRegistry:
        return registry

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="paystack_lookup",
            name="Made-up name check",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "names-key", "made-up-secret", network_targets=targets
        )
        binding = add_binding(
            db, connection, registry=registry, capability_id=ACCOUNT_CHECK
        )
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={"currency": "NGN"},
            secret_refs={API_SECRET_KEY: "names-key"},
            network_targets=targets,
        )
        secrets = {API_SECRET_KEY: "made-up-secret"}
        enable(db, connection, registry=registry, secrets=secrets)
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checks.set_answers(
            db,
            connection,
            offered=[ACCOUNT_CHECK],
            chosen=[ACCOUNT_CHECK],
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
        assert waiting, "no name was asked about"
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
