"""The configured router: what may be connected to, and how it proves itself."""

from __future__ import annotations

import ipaddress
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Final

from dotmac_integration.spi import bound_network_targets, require_network_target

from dotmac_connector_routeros.errors import NotSent, RouterError
from dotmac_connector_routeros.tls import Trust, normalise_fingerprint, open_socket
from dotmac_connector_routeros.wire import ApiWire, RestWire, Wire

PASSWORD_BINDING: Final = "router_password"
_NETWORK_KEY: Final = "_network_targets"
_MARK: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_DEFAULT_PORT: Final = {
    ("api", True): 8729,
    ("api", False): 8728,
    ("rest", True): 443,
    ("rest", False): 80,
}

_TEXT: Final = {"type": "string", "minLength": 1}
_PORT: Final = {"type": "integer", "minimum": 1, "maximum": 65535}
_SECONDS: Final = {"type": "integer", "minimum": 1, "maximum": 600}
CONFIG_SCHEMA: Final = {
    "type": "object",
    "additionalProperties": False,
    "required": ["transport", "username", "owner_mark"],
    "properties": {
        "address": _TEXT,
        "port": _PORT,
        "transport": {"type": "string", "enum": ["api", "rest"]},
        "tls": {"type": "boolean", "default": True},
        "serial_number": _TEXT,
        "block_lists": {"type": "array", "items": _TEXT},
        "max_block_addresses": {"type": "integer", "minimum": 1, "maximum": 65536},
        "change_wait_seconds": _SECONDS,
        "session_start_tolerance_seconds": _SECONDS,
        "certificate_fingerprint": _TEXT,
        "ca_certificate": _TEXT,
        "server_name": _TEXT,
        "username": _TEXT,
        "owner_mark": _TEXT,
        "connect_timeout_seconds": _SECONDS,
        "read_timeout_seconds": _SECONDS,
        "operation_deadline_seconds": {"type": "integer", "minimum": 1, "maximum": 250},
        "ssh_port": _PORT,
        "ssh_username": _TEXT,
        "ssh_host_key": _TEXT,
        "export_show_sensitive": {"type": "boolean", "default": False},
    },
}


@dataclass(frozen=True, slots=True, repr=False)
class Router:
    address: str
    port: int
    transport: str
    trust: Trust
    username: str
    password: str
    owner_mark: str
    connect_timeout: int
    read_timeout: int
    deadline: int = 120
    serial_number: str | None = None
    #: Address lists that belong to the caller and may be blocked on.
    block_lists: tuple[str, ...] = ()
    max_block_addresses: int = 1
    change_wait: int = 30
    session_tolerance: int = 30

    def mark(self, key: str) -> str:
        return f"{self.owner_mark}:{key}"


Connect = Callable[[Router], Wire]


def _text(config: Mapping[str, object], name: str) -> str:
    value = config.get(name)
    if not isinstance(value, str) or not value.strip():
        raise NotSent("config_invalid")
    return value.strip()


def _optional(config: Mapping[str, object], name: str) -> str | None:
    return None if config.get(name) is None else _text(config, name)


def integer(config: Mapping[str, object], name: str, default: int, high: int) -> int:
    value = config.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
        raise NotSent("config_invalid")
    return value


def with_device(
    config: Mapping[str, object], body: Mapping[str, object]
) -> tuple[Mapping[str, object], dict[str, object]]:
    """The device a call names, on a connection shared by a group. A connection
    with an address of its own never takes another."""
    rest = dict(body)
    if "device_address" not in rest:
        return config, rest
    if config.get("address") is not None:
        raise NotSent("target_refused")
    return {**config, "address": rest.pop("device_address")}, rest


def require_target(
    config: Mapping[str, object], address: str, port: int, *, validating: bool = False
) -> None:
    """Refuse, before any I/O, an endpoint outside the bound network targets."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        raise NotSent("target_refused") from None
    parsed = getattr(parsed, "ipv4_mapped", None) or parsed
    if (
        parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_unspecified
        or parsed.is_multicast
        or parsed.is_reserved
    ):
        raise NotSent("target_refused")
    # The engine validates a revision without its targets; nothing connects then.
    if validating and _NETWORK_KEY not in config:
        return
    # A read's request freezes its config, turning the engine's list of targets
    # into a tuple of read-only mappings, which the SPI reader refuses.
    targets = config.get(_NETWORK_KEY)
    if isinstance(targets, tuple):
        config = {_NETWORK_KEY: [dict(item) for item in targets]}
    try:
        require_network_target(
            bound_network_targets(config), address=address, port=port, protocol="tcp"
        )
    except Exception:
        raise NotSent("target_refused") from None


def parse_router(
    config: Mapping[str, object],
    secrets: Mapping[str, object],
    *,
    validating: bool = False,
) -> Router:
    # A connection shared by a group has no address of its own: saved without
    # one, and no call is made until a device is named.
    unnamed = validating and config.get("address") is None
    address = "" if unnamed else _text(config, "address")
    transport = config.get("transport")
    tls = config.get("tls", True)
    if transport not in ("api", "rest") or not isinstance(tls, bool):
        raise NotSent("config_invalid")
    port = integer(config, "port", _DEFAULT_PORT[(str(transport), tls)], 65535)
    if not unnamed:
        require_target(config, address, port, validating=validating)
    fingerprint = _optional(config, "certificate_fingerprint")
    if fingerprint is not None:
        try:
            fingerprint = normalise_fingerprint(fingerprint)
        except ValueError:
            raise NotSent("config_invalid") from None
    if not tls and not unnamed and not ipaddress.ip_address(address).is_private:
        raise NotSent("target_refused")  # a password in the clear stays inside
    mark = _text(config, "owner_mark")
    if _MARK.fullmatch(mark) is None:
        raise NotSent("config_invalid")
    serial = _optional(config, "serial_number")
    if not tls and serial is None:
        raise NotSent("serial_required")
    lists = config.get("block_lists", ())
    if not isinstance(lists, list | tuple) or not all(
        isinstance(item, str) and item for item in lists
    ):
        raise NotSent("config_invalid")
    password = secrets.get(PASSWORD_BINDING)
    if not isinstance(password, str) or not password:
        raise NotSent("login_missing")
    return Router(
        address=address,
        port=port,
        transport=str(transport),
        trust=Trust(
            tls=tls,
            fingerprint=fingerprint,
            ca_pem=_optional(config, "ca_certificate"),
            server_name=_optional(config, "server_name"),
        ),
        username=_text(config, "username"),
        password=password,
        owner_mark=mark,
        connect_timeout=integer(config, "connect_timeout_seconds", 10, 600),
        read_timeout=integer(config, "read_timeout_seconds", 30, 600),
        deadline=integer(config, "operation_deadline_seconds", 120, 250),
        serial_number=serial,
        block_lists=tuple(lists),
        max_block_addresses=integer(config, "max_block_addresses", 1, 65536),
        change_wait=integer(config, "change_wait_seconds", 30, 600),
        session_tolerance=integer(config, "session_start_tolerance_seconds", 30, 600),
    )


def connect(router: Router) -> Wire:
    """A logged-in transport to a router that has proven who it is."""
    opener = partial(
        open_socket,
        router.address,
        router.port,
        router.trust,
        connect_timeout=router.connect_timeout,
        read_timeout=router.read_timeout,
    )
    ends = time.monotonic() + router.deadline
    wire: Wire
    if router.transport == "api":
        wire = ApiWire(opener, router.username, router.password, ends)
    else:
        wire = RestWire(opener, router.username, router.password, ends)
    identify(wire, router)
    return wire


def identify(wire: Wire, router: Router) -> None:
    """Refuse another router than the one configured. Over plain TCP this is a
    guard against a wrong address, not proof: the answer can be imitated."""
    if router.serial_number is None:
        return
    try:
        rows = wire.rows("/system/routerboard")
        serial = rows[0].get("serial-number") if rows else None
        if serial is None:  # a virtual router has a system id instead
            rows = wire.rows("/system/license")
            serial = rows[0].get("system-id") if rows else None
    except RouterError:
        wire.close()
        raise NotSent("router_identity_not_read") from None
    if serial != router.serial_number:
        wire.close()
        raise NotSent("router_identity_mismatch")


__all__ = [
    "CONFIG_SCHEMA",
    "Connect",
    "PASSWORD_BINDING",
    "Router",
    "connect",
    "identify",
    "integer",
    "parse_router",
    "require_target",
]
