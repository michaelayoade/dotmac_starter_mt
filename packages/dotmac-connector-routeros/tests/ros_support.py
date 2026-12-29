"""Request builders and an invented router configuration shared by the tests."""

from __future__ import annotations

from uuid import uuid4

from dotmac_integration.spi import (
    ProvisionApplyRequest,
    ProvisionObserveRequest,
    ProvisionStep,
    QueryRequest,
)

ADDRESS = "192.0.2.30"
MARK = "owned"
PASSWORD = "invented-test-pass"  # noqa: S105
SECRETS = {"router_password": PASSWORD}


def config(transport: str = "api", **change: object) -> dict[str, object]:
    tls = change.get("tls", True)
    port = {"api": 8729 if tls else 8728, "rest": 443 if tls else 80}[transport]
    return {
        "address": ADDRESS,
        "transport": transport,
        "username": "admin",
        "owner_mark": MARK,
        "_network_targets": [
            {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": p, "last_port": p}
            for p in (22, port)
        ],
        **change,
    }


def read(plugin, capability: str, payload: dict, settings=None, secrets=None):
    request = QueryRequest(
        installation_id=uuid4(),
        capability_id=capability,
        payload=payload,
        config=config() if settings is None else settings,
        secrets=SECRETS if secrets is None else secrets,
    )
    return plugin.request_handler_for(capability).query(request)


def _apply_request(operation, body, settings, secrets) -> ProvisionApplyRequest:
    capability = (
        "router.session.end.v1"
        if operation == "session.end"
        else "router.block.change.v1"
        if operation.startswith("block.")
        else "router.row.change.v1"
    )
    return ProvisionApplyRequest(
        capability_id=capability,
        command_id="command-1",
        operation_ref="operation-1",
        plan_hash="0" * 64,
        step=ProvisionStep(
            step_key="step-1",
            endpoint_code=operation,
            input={"operation": operation, **body},
        ),
        config=config() if settings is None else settings,
        secrets=SECRETS if secrets is None else secrets,
        idempotency_key="key-1",
    )


def apply(plugin, operation: str, body: dict, settings=None, secrets=None):
    request = _apply_request(operation, body, settings, secrets)
    handler = plugin.provisioning_handler_for(request.capability_id)
    return handler.apply(request)


def observe(plugin, operation: str, body: dict, settings=None, secrets=None):
    sent = _apply_request(operation, body, settings, secrets)
    request = ProvisionObserveRequest(
        capability_id=sent.capability_id,
        command_id=sent.command_id,
        operation_ref=sent.operation_ref,
        plan_hash=sent.plan_hash,
        step_key=sent.step.step_key,
        provider_operation_ref="",
        target=dict(sent.step.input),
        config=sent.config,
        secrets=sent.secrets,
    )
    return plugin.provisioning_handler_for(sent.capability_id).observe(request)
