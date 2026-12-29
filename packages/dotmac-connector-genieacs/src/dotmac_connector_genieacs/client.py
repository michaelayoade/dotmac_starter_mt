"""The GenieACS northbound interface (NBI), and nothing else of it than we use.

There is no method that takes a path, a query or a task written by a caller:
each request below is one fixed operation. Every destination is checked against
the installation's bound network targets before a socket exists (SPI 1.7), and
the address is a numeric literal, so no name is resolved.

The one distinction this module exists to keep is whether a request can have
reached the server. ``NotSent`` means it cannot have; ``Lost`` means it may
have. Nothing here retries. No exception carries an address, a device
identifier, a response body or a password.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import ssl
import time
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Final
from urllib.parse import quote

import httpx
from dotmac_integration.spi import (
    NetworkTargetError,
    bound_network_targets,
    require_network_target,
)

PASSWORD_BINDING: Final = "acs_password"
_NETWORK_KEY: Final = "_network_targets"

CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["address", "port", "tls"],
    "properties": {
        "address": {"type": "string", "minLength": 2, "maxLength": 45},
        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "tls": {"type": "boolean", "default": True},
        "server_name": {"type": "string", "minLength": 1, "maxLength": 253},
        "username": {"type": "string", "minLength": 1, "maxLength": 320},
        "connect_timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 60},
        "read_timeout_seconds": {"type": "number", "minimum": 0.1, "maximum": 300},
        "connection_request_timeout_seconds": {
            "type": "number",
            "minimum": 0.5,
            "maximum": 120,
        },
        "queued_change_seconds": {"type": "integer", "minimum": 60, "maximum": 604800},
        "operation_deadline_seconds": {
            "type": "number",
            "minimum": 1,
            "maximum": 250,
        },
        "max_response_bytes": {
            "type": "integer",
            "minimum": 1024,
            "maximum": 67108864,
        },
        "max_file_bytes": {
            "type": "integer",
            "minimum": 1024,
            "maximum": 536870912,
        },
        "file_server_port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "ca_certificate": {"type": "string", "minLength": 1},
        "automation_prefix": {"type": "string", "minLength": 2, "maxLength": 32},
        "server_retry_delay_seconds": {
            "type": "integer",
            "minimum": 2,
            "maximum": 86400,
        },
        "automation_device_limit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 100000,
        },
        "hidden_parameter_suffixes": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 128},
        },
    },
}


class AcsError(RuntimeError):
    """A value-free transport failure; ``code`` is a stable machine code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class NotSent(AcsError):
    """The request cannot have had an effect."""


class Lost(AcsError):
    """The request may have had an effect and the answer is not known."""


class Rejected(AcsError):
    """The server answered and refused the request."""


@dataclass(frozen=True, slots=True)
class AcsConfig:
    address: str
    port: int
    tls: bool
    server_name: str | None = None
    username: str | None = None
    connect_timeout_seconds: float = 5.0
    read_timeout_seconds: float = 30.0
    connection_request_timeout_seconds: float = 3.0
    queued_change_seconds: int = 1800
    #: One limit on a whole operation, below the engine's claim on a step.
    operation_deadline_seconds: float = 120.0
    max_response_bytes: int = 8 * 1024 * 1024
    max_file_bytes: int = 128 * 1024 * 1024
    file_server_port: int | None = None
    ca_certificate: str | None = None
    automation_prefix: str | None = None
    automation_device_limit: int = 1
    #: The server's own wait before it repeats a failed task (GenieACS
    #: ``cwmp.retryDelay``, default 300). Firmware orders are checked against it.
    server_retry_delay_seconds: int = 300
    #: Added to the built-in names; the setting can never shorten the list.
    hidden_parameter_suffixes: tuple[str, ...] = ()

    def hides(self, path: str) -> bool:
        lowered = path.lower()
        names = (*HIDDEN_NAMES, *self.hidden_parameter_suffixes)
        return "password" in lowered or lowered.endswith(
            tuple(name.lower() for name in names)
        )


HIDDEN_NAMES: Final = (
    "Password",
    "Passphrase",
    "PreSharedKey",
    "WEPKey",
    "SharedSecret",
    "Secret",
)


def _forbidden_address(text: str, *, tls: bool) -> bool:
    address = ipaddress.ip_address(text)
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or (address.version == 4 and address.is_reserved)
        # The IPv6 cloud metadata address sits inside unique-local space.
        or address == ipaddress.ip_address("fd00:ec2::254")
    ):
        return True
    # Plain HTTP would carry the login in the clear outside a private network.
    return not tls and not address.is_private


def parse_config(config: Mapping[str, object]) -> AcsConfig:
    """Validate a handler config, or raise ``NotSent('config_invalid')``."""
    properties = CONFIG_SCHEMA["properties"]
    assert isinstance(properties, dict)
    values = {k: v for k, v in config.items() if k != _NETWORK_KEY}
    if set(values) - set(properties):
        raise NotSent("config_invalid")
    address, port, tls = values.get("address"), values.get("port"), values.get("tls")
    if (
        not isinstance(address, str)
        or not isinstance(port, int)
        or isinstance(port, bool)
        or not 1 <= port <= 65535
        or not isinstance(tls, bool)
    ):
        raise NotSent("config_invalid")
    try:
        ipaddress.ip_address(address)
    except ValueError:
        raise NotSent("config_invalid") from None
    if _forbidden_address(address, tls=tls):
        raise NotSent("target_refused")
    for name in ("server_name", "username", "ca_certificate", "automation_prefix"):
        if name in values and not (isinstance(values[name], str) and values[name]):
            raise NotSent("config_invalid")
    for name in (
        "connect_timeout_seconds",
        "read_timeout_seconds",
        "connection_request_timeout_seconds",
        "queued_change_seconds",
        "operation_deadline_seconds",
        "max_response_bytes",
        "max_file_bytes",
        "file_server_port",
        "automation_device_limit",
        "server_retry_delay_seconds",
    ):
        if name not in values:
            continue
        value = values[name]
        bounds = properties[name]
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not bounds["minimum"] <= value <= bounds["maximum"]
        ):
            raise NotSent("config_invalid")
    suffixes = values.get("hidden_parameter_suffixes")
    if suffixes is not None:
        if not isinstance(suffixes, list | tuple) or not all(
            isinstance(item, str) and item for item in suffixes
        ):
            raise NotSent("config_invalid")
        values["hidden_parameter_suffixes"] = tuple(suffixes)
    return AcsConfig(**values)  # type: ignore[arg-type]


def require_target(
    config: Mapping[str, object], parsed: AcsConfig, port: int | None = None
) -> None:
    """Refuse, before any I/O, an endpoint outside the bound network targets."""
    # A read's request freezes its config, turning the engine's list of targets
    # into a tuple of read-only mappings, which the SPI reader refuses.
    targets = config.get(_NETWORK_KEY)
    if isinstance(targets, tuple):
        config = {_NETWORK_KEY: [dict(item) for item in targets]}
    try:
        require_network_target(
            bound_network_targets(config),
            address=parsed.address,
            port=parsed.port if port is None else port,
            protocol="tcp",
        )
    except NetworkTargetError:
        raise NotSent("target_refused") from None


class AcsClient:
    """One operation's connection to one server. Holds no state between calls."""

    def __init__(
        self,
        config: Mapping[str, object],
        secrets: Mapping[str, object],
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = parse_config(config)
        require_target(config, self.config)
        auth = None
        if self.config.username is not None:
            password = secrets.get(PASSWORD_BINDING)
            if not isinstance(password, str) or not password:
                raise NotSent("login_missing")
            auth = httpx.BasicAuth(self.config.username, password)
        host = self.config.address
        if ":" in host:
            host = f"[{host}]"
        scheme = "https" if self.config.tls else "http"
        self._raw_config = config
        #: The server's clock as last seen; expiry is judged by it.
        self.server_time: datetime | None = None
        self._base = f"{scheme}://{host}"
        self._ends = time.monotonic() + self.config.operation_deadline_seconds
        try:
            verify: ssl.SSLContext | bool = (
                True
                if self.config.ca_certificate is None
                else ssl.create_default_context(cadata=self.config.ca_certificate)
            )
        except (ssl.SSLError, ValueError):
            raise NotSent("config_invalid") from None
        self._http = httpx.Client(
            base_url=f"{self._base}:{self.config.port}",
            auth=auth,
            verify=verify,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                connect=self.config.connect_timeout_seconds,
                read=self.config.read_timeout_seconds,
                write=self.config.read_timeout_seconds,
                pool=self.config.connect_timeout_seconds,
            ),
        )

    def close(self) -> None:
        self._http.close()

    def _remaining(self) -> float:
        return self._ends - time.monotonic()

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        content: bytes | None = None,
        timeout: float | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        remaining = self._remaining()
        if remaining <= 0:
            raise NotSent("deadline_passed")  # checked before anything is sent
        request = self._http.build_request(
            method, path, params=params, content=content, headers=headers
        )
        if self.config.server_name is not None:
            request.extensions["sni_hostname"] = self.config.server_name
            request.headers["host"] = self.config.server_name
        limits = dict(request.extensions.get("timeout", {}))
        if timeout is not None:
            limits["read"] = timeout
        request.extensions["timeout"] = {
            key: remaining if value is None else min(value, remaining)
            for key, value in limits.items()
        }
        try:
            response = self._http.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise NotSent("acs_unreachable") from None
        except httpx.TimeoutException:
            raise Lost("acs_timeout") from None
        except httpx.HTTPError:
            raise Lost("acs_connection_lost") from None
        status = response.status_code
        with suppress(ValueError, TypeError):
            self.server_time = (
                parsedate_to_datetime(response.headers["date"])
                if ("date" in response.headers)
                else self.server_time
            )
        try:
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > self.config.max_response_bytes:
                    raise Lost("acs_response_too_large")
                if self._remaining() <= 0:
                    raise Lost("acs_timeout")
        except httpx.TimeoutException:
            raise Lost("acs_timeout") from None
        except httpx.HTTPError:
            raise Lost("acs_connection_lost") from None
        finally:
            response.close()
        if status in (401, 403):
            raise NotSent("login_refused")
        if status == 404:
            raise Rejected("not_found")
        if status >= 500:
            # A server error says nothing about whether the write landed.
            raise Lost("acs_server_error")
        if status >= 300:
            raise Rejected("acs_refused")
        return httpx.Response(status, headers=response.headers, content=bytes(body))

    def _rows(
        self, path: str, query: Mapping[str, object], projection: str | None = None
    ) -> list[dict[str, Any]]:
        params = {"query": json.dumps(query)}
        if projection is not None:
            params["projection"] = projection
        response = self._send("GET", path, params=params)
        try:
            rows = response.json()
        except ValueError:
            raise Lost("acs_malformed") from None
        # A cut-off or unexpected body is never read as "nothing there".
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise Lost("acs_malformed")
        return rows

    # -- reads -------------------------------------------------------------

    def device(
        self, device_id: str, projection: Iterable[str]
    ) -> dict[str, Any] | None:
        """Exactly the named device or nothing."""
        rows = self._rows("/devices", {"_id": device_id}, ",".join(projection))
        if len(rows) > 1 or any(row.get("_id") != device_id for row in rows):
            raise Rejected("device_ambiguous")
        return rows[0] if rows else None

    def devices_by_serial(
        self, serial_number: str, projection: Iterable[str]
    ) -> list[dict[str, Any]]:
        rows = self._rows(
            "/devices",
            {"_deviceId._SerialNumber": serial_number},
            ",".join(projection),
        )
        if len(rows) > 1 or any(
            (row.get("_deviceId") or {}).get("_SerialNumber") != serial_number
            for row in rows
        ):
            raise Rejected("device_ambiguous")
        return rows

    def registered_since(
        self, since: str, limit: int, projection: Iterable[str]
    ) -> list[dict[str, Any]]:
        """Devices first registered at or after ``since``, oldest first."""
        response = self._send(
            "GET",
            "/devices",
            params={
                "query": json.dumps({"_registered": {"$gte": since}}),
                "projection": ",".join(projection),
                "sort": json.dumps({"_registered": 1}),
                "limit": str(limit),
            },
        )
        try:
            rows = response.json()
        except ValueError:
            raise Lost("acs_malformed") from None
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise Lost("acs_malformed")
        return rows

    def matching_devices(self, query: Mapping[str, object]) -> list[dict[str, Any]]:
        return self._rows("/devices", query, "_id,_deviceId,_tags")

    def _of_device(self, path: str, device_id: str) -> list[dict[str, Any]]:
        rows = self._rows(path, {"device": device_id})
        if any(row.get("device") != device_id for row in rows):
            raise Rejected("device_ambiguous")
        return rows

    def tasks(self, device_id: str) -> list[dict[str, Any]]:
        return self._of_device("/tasks", device_id)

    def faults(self, device_id: str) -> list[dict[str, Any]]:
        return self._of_device("/faults", device_id)

    def presets(self, name: str) -> list[dict[str, Any]]:
        return self._rows("/presets", {"_id": name})

    def provisions(self, name: str) -> list[dict[str, Any]]:
        return self._rows("/provisions", {"_id": name})

    def file_record(self, name: str) -> dict[str, Any] | None:
        rows = self._rows("/files", {"_id": name})
        found = [row for row in rows if row.get("_id") == name]
        return found[0] if len(found) == 1 else None

    def file_sha256(self, name: str) -> str:
        """The stored file as the devices would receive it, from the file server."""
        port = self.config.file_server_port
        if port is None:
            raise NotSent("file_server_not_configured")
        require_target(self._raw_config, self.config, port)
        url = f"{self._base}:{port}/{quote(name, safe='')}"
        digest, size = hashlib.sha256(), 0
        try:
            # No login: the file server is what devices fetch from.
            request = self._http.build_request("GET", url)
            response = self._http.send(request, stream=True, auth=None)
            try:
                if response.status_code != 200:
                    raise NotSent("file_unreadable")
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > self.config.max_file_bytes or self._remaining() <= 0:
                        raise NotSent("file_unreadable")
                    digest.update(chunk)
            finally:
                response.close()
        except httpx.HTTPError:
            raise NotSent("file_unreadable") from None
        return digest.hexdigest()

    # -- changes -----------------------------------------------------------

    def create_task(
        self, device_id: str, task: Mapping[str, object], *, queued_seconds: int
    ) -> tuple[bool, str, str]:
        """``(done_now, task_id, ordered_at)``. ``done_now`` False means queued or
        faulted (202). ``ordered_at`` is the server's own time of the order."""
        wait = self.config.connection_request_timeout_seconds
        response = self._send(
            "POST",
            f"/devices/{quote(device_id, safe='')}/tasks",
            params={"connection_request": "", "timeout": str(int(wait * 1000))},
            content=json.dumps({**task, "expiry": queued_seconds}).encode(),
            timeout=wait + self.config.read_timeout_seconds,
        )
        try:
            answer = response.json()
            task_id, ordered_at = answer["_id"], answer["timestamp"]
        except (ValueError, KeyError, TypeError):
            raise Lost("acs_malformed") from None
        if (
            not isinstance(task_id, str)
            or not isinstance(ordered_at, str)
            or response.status_code not in (200, 202)
        ):
            raise Lost("acs_malformed")
        return response.status_code == 200, task_id, ordered_at

    def delete_task(self, task_id: str) -> None:
        self._send("DELETE", f"/tasks/{quote(task_id, safe='')}")

    def delete_fault(self, fault_id: str) -> None:
        self._send("DELETE", f"/faults/{quote(fault_id, safe='')}")

    def put_provision(self, name: str, script: str) -> None:
        self._send(
            "PUT", f"/provisions/{quote(name, safe='')}", content=script.encode()
        )

    def put_preset(self, name: str, preset: Mapping[str, object]) -> None:
        self._send(
            "PUT",
            f"/presets/{quote(name, safe='')}",
            content=json.dumps(preset).encode(),
        )

    def delete_provision(self, name: str) -> None:
        self._send("DELETE", f"/provisions/{quote(name, safe='')}")

    def delete_preset(self, name: str) -> None:
        self._send("DELETE", f"/presets/{quote(name, safe='')}")


__all__ = [
    "CONFIG_SCHEMA",
    "PASSWORD_BINDING",
    "AcsClient",
    "AcsConfig",
    "AcsError",
    "Lost",
    "NotSent",
    "Rejected",
    "parse_config",
    "require_target",
]
