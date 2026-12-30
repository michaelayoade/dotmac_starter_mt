"""The kinds of equipment, and what each can do. Code asks for an ability, never
for a kind by its name.

Only this module's own kinds exist, and only it may say a kind holds sign-ins.
A protection a kind does not mention applies to it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Kind:
    code: str
    #: Nothing is attached yet: a connection may be given to such a record.
    vacant: bool = False
    #: A person attaches such a device.
    attached: bool = False
    #: It is reached by the id it has at another system.
    needs_remote_ref: bool = False
    #: It holds customers' logins: harm limits, taking over, the message page.
    sign_in: bool = False
    #: A customer's device behind the ACS: its Wi-Fi, restarts, firmware.
    home: bool = False
    #: A router of ours: default route, its message page, its configuration.
    router: bool = False
    #: An OLT: written one change at a time, saved and proven, signals read.
    olt: bool = False
    #: It is read for the monitoring.
    read: bool = False
    #: A password or key may be kept sealed for it.
    sealed_values: bool = False
    #: The capability that copies its configuration, or "".
    config_capability: str = ""
    #: The capability that writes it, or "".
    change_capability: str = ""
    # the protections: unsaid, they apply
    opened_one_by_one: bool = True
    hourly_limit: bool = True
    config_first: bool = True


def _unguarded(code: str, **abilities: object) -> Kind:
    """A kind the three protections of written equipment are not about."""
    return Kind(
        code,
        opened_one_by_one=False,
        hourly_limit=False,
        config_first=False,
        **abilities,  # type: ignore[arg-type]
    )


#: The kind of a record that nothing reaches.
VACANT: Final = "none"

KINDS: Final = (
    _unguarded("radius", sign_in=True),
    _unguarded(
        "acs",
        attached=True,
        needs_remote_ref=True,
        home=True,
        read=True,
        sealed_values=True,
    ),
    _unguarded(
        "routeros",
        attached=True,
        router=True,
        read=True,
        sealed_values=True,
        config_capability="router.config.export.v1",
    ),
    Kind(
        "olt",
        attached=True,
        olt=True,
        read=True,
        config_capability="olt.config.export.v1",
        change_capability="olt.ont.change.v1",
    ),
    _unguarded("snmp", attached=True, read=True),
    _unguarded(VACANT, vacant=True),
)

_BY_CODE: Final = {kind.code: kind for kind in KINDS}
if len(_BY_CODE) != len(KINDS):
    raise RuntimeError("two kinds of equipment with one code")


def of(code: str) -> Kind:
    """An unknown code can do nothing and is under every protection."""
    return _BY_CODE.get(code) or Kind(code)


def codes(ability: str) -> tuple[str, ...]:
    return tuple(kind.code for kind in KINDS if getattr(kind, ability))


def written(protection: str) -> frozenset[str]:
    """The writing capabilities a protection applies to."""
    return frozenset(
        kind.change_capability
        for kind in KINDS
        if kind.change_capability and getattr(kind, protection)
    )


__all__ = ["KINDS", "Kind", "codes", "of", "written"]
