"""Huawei dialect: F/S/P + ONT-ID addressing, command composition, table parsing.

Covers the OLT families that print ``display ont info <port> all`` tables
(MA56xx and MA58xx). Per-model differences (argument spelling, pager, quirks)
are DATA in the profile layers; only addressing and parsing are code.
"""

from __future__ import annotations

import re
from dataclasses import replace

from dotmac_device_cli.core.dialect import (
    DeviceProfileRow,
    NewOnt,
    OntDetail,
    OntRef,
    OntRow,
    OpticalLevels,
    ParsedTable,
    ParseFailure,
    RefError,
    ServicePort,
    register_dialect,
)
from dotmac_device_cli.core.profile import Profile, Template, placeholders, render

NAME = "huawei"

# "0/ 2/1" (padded slot) and "0/2/1:5" / "0/2/1 5" are all accepted on input.
_REF = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*/\s*(\d+)(?:\s*[ :]\s*(\d+))?\s*$")

_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-_])")
_PAGER = re.compile(r"-{2,}\s*More\s*(?:\([^)]*\)\s*)?-{2,}[ \t]*")
_SPACED_FSP = re.compile(r"(?<![\d/])(\d+)/\s*(\d+)/\s*(\d+)(?=\s+\d+\s+\S)")
_HEADER = re.compile(r"F/S/P\s+ONT\b", re.IGNORECASE)
_EMPTY = re.compile(r"No\s+ONT|the total of ONTs are:\s*0\b", re.IGNORECASE)
_TOTAL = re.compile(r"the total of ONTs are:\s*(\d+)", re.IGNORECASE)
_HINT = re.compile(
    r"^\s*\d+/\d+/\d+\s+\d+\s+[0-9A-Za-z-]{8,}\s+\S+\s+(?:online|offline)\b",
    re.IGNORECASE | re.MULTILINE,
)
_ROW = re.compile(
    r"^\s*(\d+)/(\d+)/(\d+)\s+(\d+)\s+([0-9A-Za-z-]{8,})\s+(\S+)\s+"
    r"(online|offline)\s+(\S+)\s+(\S+)(?:\s+\S+)?\s*$",
    re.IGNORECASE | re.MULTILINE,
)
# Descriptions are NOT inline: the device prints a SECOND table after the data
# rows ("F/S/P ONT-ID Description"). A description too long for the line wraps onto
# indented continuation lines that carry no F/S/P.
_DESC_HEADER = re.compile(
    r"^\s*F/S/P\s+ONT-ID\s+Description\s*$", re.IGNORECASE | re.MULTILINE
)
_DESC_ROW = re.compile(r"^\s*(\d+)/(\d+)/(\d+)\s+(\d+)(?:\s+(\S.*?))?\s*$")
_RULE = re.compile(r"^\s*-{5,}\s*$")
_TRAILER = re.compile(r"^\s*In port\b", re.IGNORECASE)

_TEMPLATE_FOR = {
    "version": "version",
    "list_onts": "ont_info_all",
    "ont_detail": "ont_detail",
    "ont_optical": "ont_optical",
    "service_ports": "service_ports",
    "line_profiles": "line_profiles",
    "service_profiles": "service_profiles",
    "list_new_onts": "new_onts",
    "config_export": "config_export",
}


def normalize(output: str) -> str:
    """Strip ANSI redraws and pager markers, compact ``0/ 2/1`` to ``0/2/1``.

    The pager erases its marker with cursor-back sequences, so the next row can
    follow the marker on the same line. Removing both lets the table parse as if
    paging were off.
    """
    text = _ANSI.sub("", output).replace("\r", "")
    text = _PAGER.sub("\n", text)
    return _SPACED_FSP.sub(lambda m: f"{m.group(1)}/{m.group(2)}/{m.group(3)}", text)


# ── the other reads ─────────────────────────────────────────────────────────
#
# Each one names what proves the reply is whole: a closing rule, or the device's
# own count. Without that proof the reply is a failure, never a shorter list.

_KV = re.compile(r"^\s*([^:]+?)\s*:\s?(.*?)\s*$")
_PORT_ROW = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+\S+\s+gpon\s+(\d+)\s*/\s*(\d+)\s*/\s*(\d+)\s+(\d+)\s+"
    r"(\d+)\s+\S+\s+\S+\s+\S+\s+\S+\s+(up|down)(?:\s+\S+)?\s*$",
    re.IGNORECASE,
)
_PORT_HINT = re.compile(r"^\s*\d+\s+\d+\s+\S+\s+gpon\b", re.IGNORECASE)
_PORT_HEADER = re.compile(r"^\s*Index\s+Vlan", re.IGNORECASE)
_PORT_TOTAL = re.compile(r"^\s*Total\s*:\s*(\d+)", re.IGNORECASE)
_PROFILE_HEADER = re.compile(r"^\s*Profile-ID\s+Profile-name\b", re.IGNORECASE)
_PROFILE_ROW = re.compile(r"^\s*(\d+)\s+(\S+)(?:\s+(\d+))?\s*$")
_FOUND_TOTAL = re.compile(
    r"(?:number of GPON autofind ONT is|ONTs that are found:)\s*(\d+)", re.IGNORECASE
)
_LAST_FIELD = re.compile(r"^\s*Last dying gasp time\s*:", re.IGNORECASE)
_HEX_SERIAL = re.compile(r"^([0-9A-Fa-f]{16})(?:\s*\(.*\))?$")


def _lines(text: str) -> list[str]:
    return [ln.rstrip() for ln in normalize(text).split("\n") if ln.strip()]


def _closed(lines: list[str]) -> bool:
    return bool(lines) and bool(_RULE.match(lines[-1]))


def _fields(lines: list[str]) -> dict[str, str]:
    """``Key : value`` pairs; the first occurrence of a key wins, because later
    sections of a detail reply reuse names."""
    out: dict[str, str] = {}
    for line in lines:
        m = _KV.match(line)
        if m:
            out.setdefault(" ".join(m.group(1).lower().split()), m.group(2))
    return out


def _number(value: str | None) -> float | None:
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", value or "")
    return float(m.group(1)) if m else None


def _given(value: str | None) -> str | None:
    text = (value or "").strip()
    return None if text in {"", "-"} else text


def _wrong_ont(fields: dict[str, str], ref: OntRef, *, required: bool) -> bool:
    fsp, ont = fields.get("f/s/p"), fields.get("ont-id")
    if fsp is None or ont is None:
        return required
    return fsp.replace(" ", "") != f"{ref.shelf}/{ref.slot}/{ref.port}" or ont != str(
        ref.ont_id
    )


def _detail(text: str, ref: OntRef) -> object:
    lines = _lines(text)
    fields = _fields(lines)
    needed = ("f/s/p", "ont-id", "control flag", "run state", "config state",
              "match state")  # fmt: skip
    # The whole reply ends at a rule, or (older firmware) at the last time field.
    whole = _closed(lines) or bool(lines and _LAST_FIELD.match(lines[-1]))
    if any(k not in fields for k in needed) or not whole:
        return ParseFailure(True, "the ONT detail is not complete")
    if _wrong_ont(fields, ref, required=True):
        return ParseFailure(False, "the reply is about another ONT")
    serial = _HEX_SERIAL.match(fields.get("sn", ""))
    if serial is None:
        return ParseFailure(False, "no serial number in the ONT detail")
    distance = _number(fields.get("ont distance(m)"))
    return OntDetail(
        ref=ref,
        serial=serial.group(1).upper(),
        control_flag=fields["control flag"].lower(),
        run_state=fields["run state"].lower(),
        config_state=fields["config state"].lower(),
        match_state=fields["match state"].lower(),
        description=fields.get("description", ""),
        last_down_cause=_given(fields.get("last down cause")),
        distance_m=None if distance is None else int(distance),
    )


def _optical(text: str, ref: OntRef) -> object:
    lines = _lines(text)
    fields = _fields(lines)
    rx_key, tx_key = "rx optical power(dbm)", "tx optical power(dbm)"
    if rx_key not in fields or tx_key not in fields or not _closed(lines):
        return ParseFailure(True, "the optical reading is not complete")
    if _wrong_ont(fields, ref, required=False):
        return ParseFailure(False, "the reply is about another ONT")
    rx, tx = _number(fields[rx_key]), _number(fields[tx_key])
    if rx is None and tx is None:
        return ParseFailure(False, "the reply holds no power value")
    return OpticalLevels(
        ref=ref,
        rx_dbm=rx,
        tx_dbm=tx,
        olt_rx_dbm=_number(fields.get("olt rx ont optical power(dbm)")),
        temperature_c=_number(fields.get("temperature(c)")),
    )


def _service_ports(text: str, ref: OntRef) -> object:
    lines = _lines(text)
    total: int | None = None
    rows: list[ServicePort] = []
    hints = 0
    for line in lines:
        if found := _PORT_TOTAL.match(line):
            total = int(found.group(1))
        if not _PORT_HINT.match(line):
            continue
        hints += 1
        if m := _PORT_ROW.match(line):
            shelf, slot, port, ont = (int(m.group(i)) for i in (3, 4, 5, 6))
            if (shelf, slot, port, ont) != (ref.shelf, ref.slot, ref.port, ref.ont_id):
                return ParseFailure(False, "a listed service port is another ONT's")
            rows.append(
                ServicePort(
                    index=int(m.group(1)),
                    vlan=int(m.group(2)),
                    ref=ref,
                    gem=int(m.group(7)),
                    state=m.group(8).lower(),
                )
            )
    if not any(_PORT_HEADER.match(ln) for ln in lines) or total is None:
        return ParseFailure(True, "no service port table with a total")
    if hints != len(rows):
        return ParseFailure(False, f"{hints} rows seen, {len(rows)} parsed")
    if total != len(rows):
        return ParseFailure(True, f"device declared {total}, {len(rows)} listed")
    return tuple(rows)


def _profiles(text: str) -> object:
    lines = _lines(text)
    start = next((i for i, ln in enumerate(lines) if _PROFILE_HEADER.match(ln)), None)
    if start is None or not _closed(lines):
        return ParseFailure(True, "no complete profile table")
    rows: list[DeviceProfileRow] = []
    rules = 0
    for line in lines[start + 1 :]:
        if _RULE.match(line):
            rules += 1
            continue
        m = _PROFILE_ROW.match(line)
        if m is None or rules != 1:
            return ParseFailure(False, "a profile table line was not understood")
        bindings = None if m.group(3) is None else int(m.group(3))
        rows.append(DeviceProfileRow(int(m.group(1)), m.group(2), bindings))
    if rules < 2 or not rows:
        return ParseFailure(True, "profile table has no rows between its rules")
    return tuple(rows)


def _new_onts(text: str) -> object:
    lines = _lines(text)
    total = _FOUND_TOTAL.search("\n".join(lines))
    blocks: list[list[str]] = []
    for line in lines:
        m = _KV.match(line)
        if m and m.group(1).strip().lower() == "number":
            blocks.append([])
        if blocks:
            blocks[-1].append(line)
    if total is None or not blocks:
        return ParseFailure(True, "no list of new ONTs with a count")
    if int(total.group(1)) != len(blocks):
        return ParseFailure(
            True, f"device declared {total.group(1)}, {len(blocks)} listed"
        )
    found: list[NewOnt] = []
    for block in blocks:
        fields = _fields(block)
        fsp = _REF.match(fields.get("f/s/p", ""))
        serial = _HEX_SERIAL.match(fields.get("ont sn", ""))
        # The autofind time is each record's last line.
        if fsp is None or serial is None or "ont autofind time" not in fields:
            return ParseFailure(True, "a new-ONT record is not complete")
        shelf, slot, port = (int(fsp.group(i)) for i in (1, 2, 3))
        found.append(
            NewOnt(
                port=OntRef(NAME, shelf, slot, port, None, f"{shelf}/{slot}/{port}"),
                serial=serial.group(1).upper(),
                vendor_id=fields.get("vendorid", ""),
                equipment_id=fields.get("ont equipmentid", ""),
                software_version=fields.get("ont softwareversion", ""),
            )
        )
    return tuple(found)


class HuaweiDialect:
    name = NAME

    def format_ref(self, ref: OntRef) -> str:
        base = f"{ref.shelf}/{ref.slot}/{ref.port}"
        return base if ref.ont_id is None else f"{base} {ref.ont_id}"

    def parse_ref(self, text: str) -> OntRef:
        match = _REF.match(text or "")
        if match is None:
            raise RefError(f"not a Huawei F/S/P[ ONT-ID] address: {text!r}")
        shelf, slot, port = (int(match.group(i)) for i in (1, 2, 3))
        ont = None if match.group(4) is None else int(match.group(4))
        ref = OntRef(NAME, shelf, slot, port, ont, "")
        return OntRef(NAME, shelf, slot, port, ont, self.format_ref(ref))

    def operations(self) -> frozenset[str]:
        return frozenset(_TEMPLATE_FOR)

    def compose(self, operation: str, profile: Profile, ref: OntRef | None) -> str:
        template = profile.read_templates[_TEMPLATE_FOR[operation]]
        wanted = placeholders(template.command)
        available: dict[str, object] = {}
        if ref is not None:
            available = {"frame": ref.shelf, "slot": ref.slot, "port": ref.port}
            if ref.ont_id is not None:
                available["ont_id"] = ref.ont_id
        return render(template, profile, **{k: available[k] for k in wanted})

    def compose_context(
        self, operation: str, profile: Profile, ref: OntRef | None
    ) -> str | None:
        template = profile.read_templates[_TEMPLATE_FOR[operation]]
        if template.enter is None:
            return None
        available: dict[str, object] = {}
        if ref is not None:
            available = {"frame": ref.shelf, "slot": ref.slot, "port": ref.port}
        line = Template(template.enter, template.max_seconds)
        wanted = placeholders(template.enter)
        return render(line, profile, **{k: available[k] for k in wanted})

    def parse_reply(self, operation: str, text: str, ref: OntRef | None) -> object:
        if operation == "list_new_onts":
            return _new_onts(text)
        if operation in {"line_profiles", "service_profiles"}:
            return _profiles(text)
        if ref is None:
            return ParseFailure(False, "operation needs an ONT")
        one = {
            "ont_detail": _detail,
            "ont_optical": _optical,
            "service_ports": _service_ports,
        }[operation]
        return one(text, ref)

    def parse_ont_table(self, text: str) -> ParsedTable:
        clean = normalize(text)
        split = _DESC_HEADER.search(clean)
        data_part = clean[: split.start()] if split else clean
        desc_part = clean[split.end() :] if split else ""
        rows: list[OntRow] = []
        for m in _ROW.finditer(data_part):
            shelf, slot, port, ont = (int(m.group(i)) for i in (1, 2, 3, 4))
            native = f"{shelf}/{slot}/{port} {ont}"
            rows.append(
                OntRow(
                    ref=OntRef(NAME, shelf, slot, port, ont, native),
                    serial=m.group(5),
                    admin_state=m.group(6).lower(),
                    run_state=m.group(7).lower(),
                    config_state=m.group(8).lower(),
                    match_state=m.group(9).lower(),
                    description="",
                )
            )
        descriptions, orphans = _join_descriptions(desc_part, rows)
        # A present-but-blank description row is a key with "" (legal); no key
        # at all means the device printed a description table that does not
        # account for this ONT, which must not read as an empty description.
        missing = (
            sum(1 for r in rows if r.ref.native not in descriptions)
            if split is not None
            else 0
        )
        rows = [
            replace(r, description=descriptions.get(r.ref.native, "")) for r in rows
        ]
        total = _TOTAL.search(clean)
        return ParsedTable(
            rows=tuple(rows),
            data_row_hints=len(_HINT.findall(data_part)),
            recognized=bool(_HEADER.search(clean) or total or _EMPTY.search(clean)),
            explicitly_empty=bool(_EMPTY.search(clean)),
            declared_total=int(total.group(1)) if total else None,
            orphan_descriptions=orphans,
            missing_descriptions=missing,
        )


def _join_descriptions(
    desc_part: str, rows: list[OntRow]
) -> tuple[dict[str, str], int]:
    """Description table -> {native ref: description}. Continuation lines append
    directly (a wrap can fall mid-token, so no separator is invented)."""
    known = {(r.ref.shelf, r.ref.slot, r.ref.port, r.ref.ont_id) for r in rows}
    out: dict[str, str] = {}
    current: str | None = None
    orphans = 0
    for line in desc_part.split("\n"):
        if not line.strip() or _RULE.match(line):
            continue
        if _TRAILER.match(line):
            break
        m = _DESC_ROW.match(line)
        if m:
            shelf, slot, port, ont = (int(m.group(i)) for i in (1, 2, 3, 4))
            if (shelf, slot, port, ont) not in known:
                orphans += 1
                current = None
                continue
            current = f"{shelf}/{slot}/{port} {ont}"
            out[current] = (m.group(5) or "").strip()
        elif current is not None:
            out[current] += line.strip()
    return out, orphans


register_dialect(HuaweiDialect())

__all__ = ["NAME", "HuaweiDialect", "normalize"]
