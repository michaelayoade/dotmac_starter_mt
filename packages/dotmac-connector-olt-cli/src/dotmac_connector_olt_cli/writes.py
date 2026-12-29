"""Registering a customer device on an OLT.

Nothing is written for a model unless a recording of its answers proves the
reads and writes used here. There is none yet: ``WRITERS`` is empty, and every
change is refused before any login.

The order, for one device: its serial is looked for on the whole OLT; the place
must be empty or already hold it; it is registered and read back; its service
port is added and read back. An answer that is lost is never sent again: the
place is read instead.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol

from dotmac_device_cli import CliSession, Ok, Profile, version

ADD: Final = "ont.add"
SAVE: Final = "config.save"


@dataclass(frozen=True, slots=True)
class Wanted:
    port: str
    ont_id: int
    serial: str
    line_profile: int
    service_profile: int
    vlan: int
    user_vlan: int
    traffic_profile: int

    @property
    def place(self) -> tuple[str, int]:
        return (self.port, self.ont_id)

    @property
    def service_port(self) -> tuple[int, int, int]:
        return (self.vlan, self.user_vlan, self.traffic_profile)


class Unread(Exception):
    """A reply that can't be read whole. Never taken as empty."""


class Writer(Protocol):
    """One dialect's proven reads and writes. Each read raises ``Unread``."""

    def find_serial(self, session: CliSession, serial: str) -> tuple[str, int] | None:
        """Where on the whole OLT the serial stands."""
        ...

    def serial_at(self, session: CliSession, port: str, ont_id: int) -> str | None: ...

    def service_ports(
        self, session: CliSession, port: str, ont_id: int
    ) -> tuple[tuple[int, int, int], ...]:
        """``(vlan, user_vlan, traffic_profile)`` of each."""
        ...

    def add_ont(self, session: CliSession, wanted: Wanted) -> None: ...

    def add_service_port(self, session: CliSession, wanted: Wanted) -> None: ...

    def unsaved_by_others(self, session: CliSession) -> bool | None:
        """Whether the OLT holds changes not made here; ``None``: can't tell."""
        ...

    def save(self, session: CliSession) -> bool:
        """Whether the OLT says it saved."""
        ...


#: (vendor, model, firmware), each exactly -> its writer. Added only with the
#: recordings of that model and version that prove it.
WRITERS: Final[dict[tuple[str, str, str], Writer]] = {}


def writer_for(profile: Profile, model: str, firmware: str) -> Writer | None:
    if profile.verification.status != "lab_verified":
        return None
    return WRITERS.get((profile.vendor, model.strip().lower(), firmware.strip()))


def same_version(
    session: CliSession, profile: Profile, model: str, firmware: str
) -> bool:
    """Whether the device itself says it is what the connection names. Anything
    it doesn't say is a no."""
    said = version(session)
    if not isinstance(said, Ok):
        return False
    text = str(said.value)
    found = (
        re.search(profile.detect.model, text),
        re.search(profile.detect.firmware, text),
    )
    return all(found) and (
        found[0].group(1).lower(),  # type: ignore[union-attr]
        found[1].group(1),  # type: ignore[union-attr]
    ) == (model.strip().lower(), firmware.strip())


@dataclass(frozen=True, slots=True)
class Said:
    """``done``, ``refused`` (nothing changed, or as far as ``code`` says) or
    ``unsure`` (something may have been written)."""

    outcome: str
    code: str = ""


DONE: Final = Said("done")


def wanted_of(step: Mapping[str, object]) -> Wanted | None:
    numbers = (
        "ont_id",
        "line_profile",
        "service_profile",
        "vlan",
        "user_vlan",
        "traffic_profile",
    )
    if not all(type(step.get(name)) is int and step[name] >= 0 for name in numbers):  # type: ignore[operator]
        return None
    port, serial = step.get("port"), step.get("serial")
    if not isinstance(port, str) or not isinstance(serial, str) or not serial:
        return None
    return Wanted(
        port=port,
        serial=serial.upper(),
        **{name: int(step[name]) for name in numbers},  # type: ignore[call-overload]
    )


def add(writer: Writer, session: CliSession, wanted: Wanted) -> Said:
    wrote = False
    try:
        found = writer.find_serial(session, wanted.serial)
        if found is not None and found != wanted.place:
            # the code carries the place: frame, slot, port and number
            place = "_".join((*found[0].split("/"), str(found[1])))
            return Said("refused", f"serial_elsewhere_{place}")
        held = writer.serial_at(session, *wanted.place)
        if held is not None and held.upper() != wanted.serial:
            return Said("refused", "place_taken")
        if held is None:
            wrote = True
            writer.add_ont(session, wanted)
            back = writer.serial_at(session, *wanted.place)
            if back is None or back.upper() != wanted.serial:
                return Said("unsure", "not_read_back")
        ports = writer.service_ports(session, *wanted.place)
        if wanted.service_port in ports:
            return DONE
        if ports:
            return Said("refused", "other_service_port")
        wrote = True
        writer.add_service_port(session, wanted)
        if wanted.service_port not in writer.service_ports(session, *wanted.place):
            # registered, without a connection: may be finished, not restarted
            return Said("refused", "registered_no_service")
        return DONE
    except (Unread, OSError, EOFError):
        return Said("unsure", "answer_lost") if wrote else Said("refused", "unreadable")


def save(writer: Writer, session: CliSession) -> Said:
    """Never over somebody else's changes, and never where that can't be told."""
    try:
        if writer.unsaved_by_others(session) is not False:
            return Said("refused", "others_unsaved")
    except (Unread, OSError, EOFError):
        return Said("refused", "unreadable")
    try:
        return DONE if writer.save(session) else Said("unsure", "not_read_back")
    except (Unread, OSError, EOFError):
        return Said("unsure", "answer_lost")


__all__ = [
    "ADD",
    "DONE",
    "SAVE",
    "WRITERS",
    "Said",
    "Unread",
    "Wanted",
    "Writer",
    "add",
    "same_version",
    "save",
    "wanted_of",
    "writer_for",
]
