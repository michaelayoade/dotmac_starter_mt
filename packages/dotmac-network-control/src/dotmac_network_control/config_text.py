"""A kept configuration as it may be shown.

A line is shown only when it is plainly not secret: a part of the device known
to hold none, keys known to hold none, plain values. When we can't tell, it is
secret.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from difflib import SequenceMatcher
from typing import Final

from dotmac_network_control import kinds

SHOWN_LENGTH: Final = 2000

_VALUE: Final = r"[A-Za-z0-9_.:/,!-]{0,80}"
_PAIR: Final = re.compile(rf'([a-z0-9.-]+)=(?:"({_VALUE})"|({_VALUE}))(?=\s|$)')
_SELECTOR: Final = re.compile(
    rf'\[\s*find\s+(?:default-name|name|default)=(?:"{_VALUE}"|{_VALUE})\s*\]'
)
# RouterOS parts that hold no password, key or community, and their keys
_KEYS: Final = frozenset(
    """action address arp chain comment-never disabled disable-running-check
    distance dst-address dst-port dynamic-never gateway interface list
    max-limit mtu l2mtu name network protocol pvid bridge ranges rank
    src-address src-port target parent priority queue limit-at burst-limit
    out-interface in-interface to-addresses to-ports connection-state
    allow-remote-requests servers port vlan-id default-name speed
    auto-negotiation frame-types tagged untagged""".split()
) - {"comment-never", "dynamic-never"}
_PARTS: Final = (
    "/interface ethernet",
    "/interface bridge",
    "/interface bridge port",
    "/interface bridge vlan",
    "/interface vlan",
    "/interface list",
    "/interface list member",
    "/ip address",
    "/ip pool",
    "/ip route",
    "/ip dns",
    "/ip service",
    "/ip firewall filter",
    "/ip firewall nat",
    "/ip firewall mangle",
    "/ip firewall address-list",
    "/queue simple",
    "/queue tree",
    "/system identity",
)
#: Headings of parts that do hold secrets: the heading itself holds none.
_HEADINGS: Final = frozenset(
    (
        *_PARTS,
        "/ppp secret",
        "/ppp profile",
        "/radius",
        "/snmp",
        "/snmp community",
        "/user",
        "/user group",
        "/system script",
        "/system scheduler",
        "/ip ipsec identity",
        "/ip ipsec peer",
        "/interface wireless security-profiles",
        "/certificate",
    )
)
# OLT words that introduce no secret; anything else in a line hides it
_WORDS: Final = frozenset(
    """interface gpon epon vlan smart mux standard port board add quit return
    service-port multi-service user-vlan ont gemport tag-transform translate
    transparent enable disable undo shutdown ip address inbound outbound
    traffic-table index native-vlan eth""".split()
)
_NUMBER: Final = re.compile(
    r"\d{1,4}|\d{1,2}/\d{1,2}(?:/\d{1,2})?|(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?"
)
_BLOCK: Final = re.compile(r"[\[<][a-z-]{1,40}[\]>]")


def lines_of(text: str) -> list[str]:
    """Whole commands: continued lines joined, comment lines left out (an export
    begins with the time it was made)."""
    found: list[str] = []
    held = ""
    for raw in text.replace("\r\n", "\n").split("\n"):
        part = raw.strip() if held else raw.rstrip()
        if part.endswith("\\"):
            held += part[:-1]
            continue
        line, held = held + part, ""
        if line.strip() and not line.lstrip().startswith("#"):
            found.append(line)
    if held:
        found.append(held)
    return found


def fingerprint(text: str) -> str:
    return hashlib.sha256("\n".join(lines_of(text)).encode()).hexdigest()


def _routeros(line: str, part: str) -> bool:
    if part not in _PARTS:
        return False
    verb, _, rest = line.strip().partition(" ")
    if verb not in ("add", "set"):
        return False
    rest = _SELECTOR.sub(" ", rest).strip()
    for pair in _PAIR.finditer(rest):
        if pair.group(1) not in _KEYS:
            return False
    return not _PAIR.sub(" ", rest).strip()


def _olt(line: str) -> bool:
    said = line.strip()
    if _BLOCK.fullmatch(said):
        return True
    return all(w in _WORDS or _NUMBER.fullmatch(w) for w in said.split())


def shown(device_type: str, lines: Sequence[str]) -> list[str | None]:
    """Each line as it may be shown, or ``None`` when it is hidden."""
    found: list[str | None] = []
    part = ""
    for line in lines:
        if kinds.of(device_type).router:
            if line.startswith("/"):
                part = line.strip()
                clear = part in _HEADINGS
                if not clear:  # a command written after its path
                    part = ""
            else:
                clear = _routeros(line, part)
        else:
            clear = _olt(line)
        found.append(line if clear and len(line) <= SHOWN_LENGTH else None)
    return found


#: What stands where something was hidden.
BLANK: Final = "(hidden)"


# a whole pair, a whole quoted text or a whole word, so that nothing inside a
# quoted text is taken for a pair of its own
_TOKEN: Final = re.compile(r'[a-z0-9.-]+="(?:\\.|[^"\\])*"|"(?:\\.|[^"\\])*"|\S+')


def _safe_pairs(line: str) -> list[str]:
    tokens = _TOKEN.findall(line)
    if any(token.count('"') % 2 for token in tokens):
        return []  # a quote left open: nothing can be told
    found = []
    for token in tokens:
        pair = _PAIR.fullmatch(token)
        if pair and pair.group(1) in _KEYS:
            found.append(token)
    return found


def blanked(device_type: str, text: str) -> str:
    """The configuration to take away, its passwords and keys blanked. As with
    ``shown``, what can't be told is secret: a value is kept only where its key
    is known to hold none, and any other line keeps its first word where that is
    a known command word."""
    lines = lines_of(text)
    safe = shown(device_type, lines)
    found: list[str] = []
    part = ""
    for line, clear in zip(lines, safe, strict=True):
        if kinds.of(device_type).router and line.startswith("/"):
            part = line.strip()
        if clear is not None:
            found.append(clear)
            continue
        said = line.split()
        if not kinds.of(device_type).router or said[0] not in ("add", "set"):
            # a word alone on a line may be a password
            found.append(f"{said[0]} {BLANK}" if said[0] in _WORDS else BLANK)
            continue
        kept = _safe_pairs(line) if part in _PARTS else []
        found.append(" ".join([said[0], *kept, BLANK]))
    return "\n".join(found) + "\n"


def compared(device_type: str, older: str, newer: str) -> list[tuple[str, str]]:
    """``(mark, line)``: ``same``, ``added``, ``removed`` or ``changed``; a
    secret line says only whether it is the same."""
    a, b = lines_of(older), lines_of(newer)
    safe_a, safe_b = shown(device_type, a), shown(device_type, b)
    found: list[tuple[str, str]] = []

    def add(mark: str, line: str | None) -> None:
        if line is not None:
            found.append((mark, line))
        else:
            found.append(
                ("same", "hidden, same")
                if mark == "same"
                else ("changed", "hidden, changed")
            )

    for tag, i1, i2, j1, j2 in SequenceMatcher(None, a, b, False).get_opcodes():
        if tag == "equal":
            for line in safe_b[j1:j2]:
                add("same", line)
            continue
        for line in safe_a[i1:i2]:
            add("removed", line)
        for line in safe_b[j1:j2]:
            add("added", line)
    return found


__all__ = ["SHOWN_LENGTH", "blanked", "compared", "fingerprint", "lines_of", "shown"]
