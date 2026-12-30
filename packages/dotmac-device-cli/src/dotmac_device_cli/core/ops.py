"""Vendor-neutral typed operations.

Every operation takes a session and (where relevant) a neutral ``OntRef`` and
returns ``Ok | Unreadable | Unsupported``. They depend only on the dialect
interface: no vendor name, address format or command text appears here.

Fail closed: an operation the resolved profile does not DECLARE, or that the
dialect cannot compose and parse, is ``Unsupported``. There is no fallback to a
neighbouring model's, family's or vendor's syntax.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from dotmac_device_cli.core.classifier import (
    ANSI,
    Classified,
    Kind,
    OntInventory,
    classify_response,
    classify_table,
)
from dotmac_device_cli.core.dialect import (
    Dialect,
    OntAbsent,
    OntRef,
    ParseFailure,
    dialect_for,
)
from dotmac_device_cli.core.profile import CommandRejected, Profile
from dotmac_device_cli.core.results import Ok, Reason, Unreadable, Unsupported
from dotmac_device_cli.core.session import CliSession

Outcome = Ok[object] | Unreadable | Unsupported


def _gate(
    session: CliSession, operation: str, ref: OntRef | None, *, needs: str
) -> tuple[Dialect, str] | Unsupported:
    profile = session.profile
    if not profile.claims(operation):
        return Unsupported(
            operation, profile.id, "operation not declared by the profile"
        )
    dialect = dialect_for(profile.dialect)
    if dialect is None:
        return Unsupported(operation, profile.id, f"no dialect {profile.dialect!r}")
    if operation not in dialect.operations():
        return Unsupported(operation, profile.id, "dialect cannot compose and parse it")
    if needs != "none":
        if ref is None or ref.dialect != dialect.name:
            return Unsupported(
                operation, profile.id, "reference belongs to another dialect"
            )
        if (needs == "port") != ref.is_port:
            return Unsupported(
                operation, profile.id, f"operation needs a {needs} reference"
            )
    try:
        command = dialect.compose(operation, profile, ref)
    except KeyError:
        return Unsupported(operation, profile.id, "profile has no template for it")
    except CommandRejected as exc:
        return Unsupported(operation, profile.id, f"command rejected: {exc}")
    return dialect, command


def _read(
    session: CliSession, operation: str, command: str
) -> Ok[Classified] | Unreadable:
    raw = session.run_read(operation, command)
    if isinstance(raw, Unreadable):
        return raw
    return classify_response(session.profile, command, raw.value, raw.evidence)


def version(session: CliSession) -> Outcome:
    gate = _gate(session, "version", None, needs="none")
    if isinstance(gate, Unsupported):
        return gate
    _, command = gate
    result = _read(session, "version", command)
    if isinstance(result, Unreadable):
        return result
    if result.value.kind is Kind.ABSENT:
        return Unreadable(
            Reason.UNRECOGNIZED_RESPONSE, "unexpected absence", result.evidence
        )
    return Ok(result.value.body, result.evidence)


def list_onts(session: CliSession, port: OntRef) -> Outcome:
    """ONTs registered on a port. Absence is a value, never an empty list."""
    gate = _gate(session, "list_onts", port, needs="port")
    if isinstance(gate, Unsupported):
        return gate
    dialect, command = gate
    result = _read(session, "list_onts", command)
    if isinstance(result, Unreadable):
        return result
    if result.value.kind is Kind.ABSENT:
        return Unreadable(
            Reason.UNRECOGNIZED_RESPONSE, "unexpected absence", result.evidence
        )
    inventory: Ok[OntInventory] | Unreadable = classify_table(
        dialect.parse_ont_table(result.value.body), result.evidence
    )
    return inventory


def _single_read(
    session: CliSession,
    operation: str,
    ref: OntRef | None,
    *,
    needs: str,
    may_be_empty: bool = False,
) -> Outcome:
    """One read whose parser proves the reply whole.

    ``may_be_empty``: the device's own "there is nothing" is a result here.
    An ONT the device does not have is a value on every single-ONT read, and
    is never an empty list.
    """
    gate = _gate(session, operation, ref, needs=needs)
    if isinstance(gate, Unsupported):
        return gate
    dialect, command = gate
    try:
        context = dialect.compose_context(operation, session.profile, ref)
    except (KeyError, CommandRejected):
        return Unsupported(operation, session.profile.id, "context cannot be composed")
    raw = session.run_read(operation, command, context=context)
    if isinstance(raw, Unreadable):
        return raw
    result = classify_response(session.profile, command, raw.value, raw.evidence)
    if isinstance(result, Unreadable):
        return result
    kind = result.value.kind
    if kind is Kind.ABSENT and ref is not None:
        return Ok(OntAbsent(ref), result.evidence)
    if kind is Kind.EMPTY and may_be_empty:
        return Ok((), result.evidence)
    if kind is not Kind.DATA:
        return Unreadable(
            Reason.UNRECOGNIZED_RESPONSE, "unexpected absence", result.evidence
        )
    parsed = dialect.parse_reply(operation, result.value.body, ref)
    if isinstance(parsed, ParseFailure):
        reason = Reason.TRUNCATED if parsed.truncated else Reason.ROWS_UNPARSED
        return Unreadable(reason, parsed.detail, result.evidence)
    return Ok(parsed, result.evidence)


@dataclass(frozen=True, slots=True, repr=False)
class ConfigExport:
    """A whole configuration. It holds secrets: never log it, never show it in
    an error; store it sealed."""

    text: str

    def __repr__(self) -> str:
        return "ConfigExport(<withheld>)"


def _export_body(profile: Profile, command: str, raw: str) -> list[str]:
    """The device's lines without its pager, its echo and its closing prompt."""
    erase = rf"(?:{profile.prompts.pager})(?:[ \t]*\x1b\[\d+D *\x1b\[\d+D)?"
    lines = ANSI.sub("", re.sub(erase, "", raw)).replace("\r", "").split("\n")
    wanted = command.replace(" ", "")
    echoed = [
        i for i, ln in enumerate(lines[:6]) if ln.replace(" ", "").strip() == wanted
    ]
    lines = lines[echoed[-1] + 1 :] if echoed else []
    while lines and not lines[-1].strip():
        lines.pop()
    if lines:
        lines.pop()  # the prompt the session stopped at
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def export_config(session: CliSession) -> Outcome:
    """The running configuration, whole or not at all.

    Whole means the device's own last word, ``return``, is the last line. No
    part of the reply ever reaches a result detail.
    """
    gate = _gate(session, "config_export", None, needs="none")
    if isinstance(gate, Unsupported):
        return gate
    _, command = gate
    raw = session.run_read("config_export", command)
    if isinstance(raw, Unreadable):
        return raw
    lines = _export_body(session.profile, command, raw.value)
    if not lines or lines[-1].strip() != "return":
        return Unreadable(
            Reason.TRUNCATED, "the export does not end at its last line", raw.evidence
        )
    return Ok(ConfigExport("\n".join(lines) + "\n"), raw.evidence)


def ont_detail(session: CliSession, ont: OntRef) -> Outcome:
    return _single_read(session, "ont_detail", ont, needs="ont")


def ont_optical(session: CliSession, ont: OntRef) -> Outcome:
    return _single_read(session, "ont_optical", ont, needs="ont")


def service_ports(session: CliSession, ont: OntRef) -> Outcome:
    return _single_read(session, "service_ports", ont, needs="ont", may_be_empty=True)


def line_profiles(session: CliSession) -> Outcome:
    return _single_read(session, "line_profiles", None, needs="none")


def service_profiles(session: CliSession) -> Outcome:
    return _single_read(session, "service_profiles", None, needs="none")


def list_new_onts(session: CliSession) -> Outcome:
    """ONTs the device found and has not registered."""
    return _single_read(session, "list_new_onts", None, needs="none", may_be_empty=True)


__all__ = [
    "ConfigExport",
    "Outcome",
    "export_config",
    "line_profiles",
    "list_new_onts",
    "list_onts",
    "ont_detail",
    "ont_optical",
    "service_ports",
    "service_profiles",
    "version",
]
