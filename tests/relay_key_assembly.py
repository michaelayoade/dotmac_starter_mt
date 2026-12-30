"""The reference assembly with one handler, so the relay reaches its key check."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.messaging.handlers import EventHandler, EventHandlerRegistry

from app.assembly import assembly as reference


def _ignore(*args: object, **kwargs: object) -> None:
    return None


_registry = EventHandlerRegistry()
_registry.register("test.app_key_probe", EventHandler("app_key_probe", _ignore))

assembly = replace(
    reference,
    providers={**reference.providers, "outbox.event_handlers": _registry},
)
