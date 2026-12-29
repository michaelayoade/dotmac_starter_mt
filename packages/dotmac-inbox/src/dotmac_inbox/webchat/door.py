"""The visitor door's side of web chat, and the capability it is served under.

This is web chat's whole tie to the integrator's door. An app that has both
composes ``with_web_chat(module)``; the inbox's own module names no door.
"""

from __future__ import annotations

from dataclasses import replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_integration.visitors import (
    VISITOR_POINT,
    VisitorAnswer,
    VisitorDoorSpec,
    VisitorRefused,
    any_open,
    decoded,
    origin_of,
)
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_inbox.webchat import ports
from dotmac_inbox.webchat.chats import serve

CAPABILITY_ID: Final = "messaging.visitor.v1"
_SCRIPT = Path(__file__).with_name("widget.js")
#: What the connection's test asks and hears.
_COMMAND: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {},
}
_ANSWER: Final[dict[str, Any]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["websites"],
    "properties": {"websites": {"type": "integer", "minimum": 0}},
}


@cache
def script() -> str:
    return _SCRIPT.read_text(encoding="utf-8")


def visitor_contract(application: str) -> CapabilityContract:
    """What an app with web chat declares among its capability contracts."""
    return CapabilityContract(
        capability_id=CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="inbox"),
        summary="A chat window on the organisation's own website",
        command_schema=_COMMAND,
        observation_schema=_ANSWER,
    )


DOOR: Final = VisitorDoorSpec(
    code="web_chat",
    capability_id=CAPABILITY_ID,
    serve=serve,
    script=script,
    max_file_bytes=20 * 1024 * 1024,
)


def _reachable(db: Session, tenant_id: UUID) -> bool:
    return any_open(db, tenant_id, CAPABILITY_ID)


def _visitor(application: str) -> list[Any]:
    return [visitor_contract(application)]


def with_web_chat(module: ModuleManifest) -> ModuleManifest:
    """The inbox's module, answering visitors at the integrator's door."""
    ports.install_reachable(_reachable)
    ports.install_door(
        SimpleNamespace(
            VisitorAnswer=VisitorAnswer,
            VisitorRefused=VisitorRefused,
            decoded=decoded,
            origin_of=origin_of,
        )
    )
    door = Contribution(VISITOR_POINT, DOOR)
    return replace(
        module,
        # its chats take and bin files
        dependencies=tuple(
            dict.fromkeys((*module.dependencies, "files", "integration"))
        ),
        contributions=(
            *module.contributions,
            door,
            Contribution(
                "integration.capability_contracts", Partner("inbox.web_chat", _visitor)
            ),
        ),
    )
