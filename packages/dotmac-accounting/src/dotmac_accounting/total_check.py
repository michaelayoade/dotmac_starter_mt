"""Whether a daily total of another application is taken in: one question on what
it says, asked before any account is looked up and on every road that books one.

A connection names what a line is for, never an account of these books. What may
be named is the posting contract's: its roles, each with its keys. Loaded only
where daily totals are taken in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from uuid import UUID

from dotmac_posting_contracts import (
    CATALOGUES,
    DailyTotalSaid,
    SaidLine,
    unknown_words,
)
from sqlalchemy.orm import Session

from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleSpec
from dotmac_accounting.posting_contract import ConsequenceLine
from dotmac_accounting.roles import BY_CODE, DESTINATION, only_by_its_id

NOT_ROLES: Final = "a total names roles, not another app's accounts or dimensions"
#: The role a line that names none gets when its total is kept. No catalogue has it.
UNTAKEN: Final = "not_taken"


@dataclass(frozen=True, slots=True)
class NotTaken:
    why: str
    #: What a newer version of this application may know; "": the sender is wrong.
    unknown: str = ""


def names_a_role(line: SaidLine) -> bool:
    """Whether it can be written down as a line that names a role."""
    return (
        line.role is not None
        and line.role.replace(".", "_").isidentifier()
        and len(dict(line.keys)) == len(line.keys)
    )


def _role_of(line: SaidLine) -> str | None:
    """The role it names; None where it names an account of these books instead."""
    return None if line.role in (BY_CODE, UNTAKEN) else line.role


def _catalogue(owner: str) -> RoleCatalogue:
    return RoleCatalogue.from_data(CATALOGUES[owner]())


def _takes(spec: RoleSpec) -> str:
    one = f"exactly one of {', '.join(spec.mapping_keys)}" if spec.mapping_keys else ""
    needed = ", ".join(spec.required_keys)
    return " and ".join(part for part in (one, needed) if part) or "no key"


def unknown_word(message: object) -> NotTaken | None:
    """A word that the contract here lacks: whether it changes the booking can't be
    told, so nothing of the total is taken, its VAT neither. ``message``: as it came."""
    return _word(unknown_words(message))


def _word(words: tuple[str, ...]) -> NotTaken | None:
    if not words:
        return None
    return NotTaken(
        f"this application does not know the word '{words[0]}' that this total says. "
        "Update it, then press 'Book again'",
        f"the word '{words[0]}'",
    )


def unknown(said: DailyTotalSaid) -> NotTaken | None:
    """What this total says that a newer version of this application may know."""
    if kept := _word(said.unknown):
        return kept
    if not said.lines:
        return None  # only VAT: it names no role
    # a total says whose roles its lines name, and whose documents they pay off
    paid = [line.pays_off.owner for line in said.lines if line.pays_off is not None]
    for one in (said.owner, *paid):
        if one not in CATALOGUES:
            return NotTaken(
                f"this application has no posting definitions for what {one} books. "
                "Update it, then press 'Book again'",
                f"what {one} books",
            )
    known = _catalogue(said.owner).roles
    for line in said.lines:
        role = _role_of(line)
        if role is not None and role not in known:
            return NotTaken(
                f"this application does not know the role {role} of {said.owner}. "
                "Update it, then press 'Book again'",
                f"the role {role}",
            )
    return None


def not_taken(db: Session, tenant_id: UUID, said: DailyTotalSaid) -> NotTaken | None:
    """None: it may be booked."""
    if kept := unknown(said):
        return kept
    if not said.lines:
        return None
    named: list[tuple[str, SaidLine]] = []
    for line in said.lines:
        role = _role_of(line)
        if role is None:
            return NotTaken(NOT_ROLES)
        named.append((role, line))
    catalogue = _catalogue(said.owner)
    for role, line in named:
        if (
            not line.keys_are_words
            or not names_a_role(line)
            or catalogue.line_key_problems(ConsequenceLine(role, line.keys, 0))
        ):
            says = ", ".join(name for name, _ in line.keys) or "nothing"
            return NotTaken(
                f"its {role} line says {says}, and that role takes "
                f"{_takes(catalogue.roles[role])}"
            )
    for role, line in named:
        value = dict(line.keys).get(DESTINATION)
        if value and only_by_its_id(db, tenant_id, said.owner, role, value):
            return NotTaken(
                f"its {role} line names a ledger account by its id. Set the account "
                f"for {value} on its page, Use for, or let the sender say the bank "
                "account's code"
            )
    return None


__all__ = [
    "NOT_ROLES",
    "UNTAKEN",
    "NotTaken",
    "names_a_role",
    "not_taken",
    "unknown",
    "unknown_word",
]
