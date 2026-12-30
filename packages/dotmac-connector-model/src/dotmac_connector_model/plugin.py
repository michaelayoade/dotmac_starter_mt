"""A language model behind the widely used chat interface
(``/v1/chat/completions``): a server of your own (Ollama and others) or a
provider. Address, model, key and the monthly limit are entered on the
connections page; the test lists the models and costs nothing.

One turn is one request. A request that fails is reported as a problem and is
never sent a second time: the provider may already have worked on it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final
from urllib.parse import urlsplit

import httpx
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)
from dotmac_integration.typed_connection import (
    REFUSED,
    AddressRefused,
    http_transport,
    was_refused,
)

CONNECTOR_KEY: Final = "model"
MODEL: Final = "ai.model.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
MODEL_CONTRACT: Final = (
    "3790aa04ca1d2b424c17d00db4b2a5458ca1f93a1a6875fd8e53998686fd6485"
)
KEY: Final = "key"
_OWN_MACHINE: Final = frozenset({"localhost", "127.0.0.1", "::1"})
_TIMEOUT: Final = 90

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=MODEL,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["address", "model", "monthly_usage_limit"],
                "properties": {
                    # Up to and including the version, e.g. https://host/v1
                    "address": {
                        "type": "string",
                        "pattern": r"^https?://[^\s?#@]{1,300}$",
                    },
                    # A name ending in "cloud" would leave your own server.
                    "model": {
                        "type": "string",
                        "pattern": r"^[A-Za-z0-9._:/-]{1,120}$",
                    },
                    # In tokens. Not named "token": settings named so are refused
                    # as secret material.
                    "monthly_usage_limit": {"type": "integer", "minimum": 1},
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=MODEL_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=KEY,
            description="API key. A server of your own may ignore it: enter any.",
        ),
    ),
    egress=EgressDeclaration(hosts=(), typed_address=True),
)
#: As connections made before it said so are pinned.
_BEFORE: Final = replace(MANIFEST, egress=EgressDeclaration(hosts=()))


def _refused(config: Mapping[str, object]) -> str:
    """Why nothing may be sent to this connection, or ""."""
    parts = urlsplit(str(config.get("address") or ""))
    local = parts.hostname in _OWN_MACHINE
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        return "address_not_secure"
    model = str(config.get("model") or "")
    if local and model.endswith("cloud"):
        return "model_leaves_the_server"
    return ""


def wire_messages(messages: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in messages:
        sent: dict[str, Any] = {
            "role": message["role"],
            "content": message.get("content") or "",
        }
        if message.get("call_id"):
            sent["tool_call_id"] = message["call_id"]
        if message.get("calls"):
            sent["tool_calls"] = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call.get("arguments") or {}),
                    },
                }
                for call in message["calls"]
            ]
        out.append(sent)
    return out


def read_answer(body: Any) -> dict[str, Any]:
    message = body["choices"][0]["message"]
    calls = []
    for call in message.get("tool_calls") or []:
        try:
            arguments = json.loads(call["function"].get("arguments") or "{}")
        except ValueError:
            arguments = {}
        calls.append(
            {
                "id": str(call.get("id") or len(calls)),
                "name": str(call["function"]["name"]),
                "arguments": arguments if isinstance(arguments, dict) else {},
            }
        )
    usage = body.get("usage") or {}
    return {
        "text": str(message.get("content") or ""),
        "calls": calls,
        "input_tokens": int(usage.get("prompt_tokens") or 0),
        "output_tokens": int(usage.get("completion_tokens") or 0),
        "model": str(body.get("model") or ""),
    }


def _problem(code: str) -> QueryResult:
    return QueryResult(QueryStatus.SUCCEEDED, {"problem": code})


@dataclass(frozen=True, slots=True)
class _Turn:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        config, payload = request.config, request.payload
        check = bool(payload.get("check"))
        if refused := _refused(config):
            return (
                QueryResult(QueryStatus.INVALID_QUERY) if check else _problem(refused)
            )
        address = str(config["address"]).rstrip("/")
        headers = {"Authorization": f"Bearer {request.secrets[KEY]}"}
        limit = int(str(config.get("monthly_usage_limit") or 0))
        if not check and int(payload.get("used_tokens_this_month") or 0) >= limit:
            return _problem("monthly_token_limit")
        try:
            # plain HTTP got past ``_refused`` for a developer's own machine only
            transport = self.transport or http_transport(
                this_computer=urlsplit(address).scheme == "http"
            )
            with httpx.Client(
                timeout=_TIMEOUT, transport=transport, follow_redirects=False
            ) as client:
                if check:
                    response = client.get(f"{address}/models", headers=headers)
                    if response.status_code != 200:
                        return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
                    return QueryResult(QueryStatus.SUCCEEDED, {})
                body: dict[str, Any] = {
                    "model": config["model"],
                    "messages": wire_messages(list(payload["messages"])),
                    "stream": False,
                }
                if payload.get("tools"):
                    body["tools"] = [
                        {"type": "function", "function": dict(t)}
                        for t in payload["tools"]
                    ]
                response = client.post(
                    f"{address}/chat/completions", headers=headers, json=body
                )
        except httpx.TimeoutException:
            if check:
                return QueryResult(QueryStatus.TIMEOUT)
            return _problem("timed_out")
        except httpx.HTTPError as error:
            refused_address = was_refused(error)
            if check:
                if refused_address:
                    raise AddressRefused from None
                return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
            return _problem(REFUSED if refused_address else "not_reached")
        if response.status_code != 200:
            return _problem(f"refused_{response.status_code}")
        try:
            answer = read_answer(response.json())
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            return _problem("answer_not_understood")
        return QueryResult(QueryStatus.SUCCEEDED, answer)


@dataclass(frozen=True, slots=True)
class Target:
    address: str
    model: str
    key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ModelConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (_BEFORE,)
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (MODEL,)
    live_secrets: tuple[str, ...] = (KEY,)
    test_question: tuple[str, Mapping[str, object]] = (
        MODEL,
        {"messages": [], "tools": [], "check": True},
    )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Turn(self.transport)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> Target:
        self.manifest.require_declares(capability_id)
        return Target(str(config["address"]), str(config["model"]), secrets[KEY])

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        if refused := _refused(config):
            return (Diagnostic(ok=False, code=refused),)
        return ()


PLUGIN: Final = ModelConnector()
