"""What the application supplies to the assignment rules.

Two kinds of thing, both data and never ticket or project code:

* **Subject kinds** (`SubjectKind`): the kinds of work the rules serve, their
  declared facts and their one-holder roles. Declared once when the application
  is composed, like the kernel's reason registry; a rule may only name what is
  declared here.
* **Ports** (`AssignmentPorts`): who can take work (`CandidatePort`) and how much
  open work they hold (`LoadPort`). The bundle is handed to every decision, in
  the style of `ObligationPorts`. A port reads; it never commits, rolls back or
  opens a savepoint or a connection. The module emits no events.

`WorkforceCandidates` is a ready `CandidatePort` over this module's own
memberships, for applications whose teams live here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_workforce.conditions import FactDeclarationError, check_declarations
from dotmac_workforce.contracts import (
    Candidate,
    InvalidRule,
    SubjectKind,
    UnknownSubject,
)

#: Who else names a team and would be left pointing at one switched off.
TEAM_NAMED_POINT: Final = "workforce.team_named"


@dataclass(frozen=True, slots=True)
class TeamNamed:
    code: str
    #: ``(db, tenant_id, team_id)`` -> what names the team, in words.
    by: Callable[[Session, UUID, UUID], Sequence[str]]


@runtime_checkable
class CandidatePort(Protocol):
    def members(
        self, db: Session, scope: TenantScope, team_id: UUID
    ) -> Sequence[Candidate]: ...


@runtime_checkable
class LoadPort(Protocol):
    def open_counts(
        self,
        db: Session,
        scope: TenantScope,
        subject_type: str,
        person_ids: Sequence[UUID],
    ) -> Mapping[UUID, int]: ...


@dataclass(frozen=True, slots=True)
class AssignmentPorts:
    candidates: CandidatePort
    loads: LoadPort

    def __post_init__(self) -> None:
        if not isinstance(self.candidates, CandidatePort):
            raise TypeError("AssignmentPorts.candidates must implement CandidatePort")
        if not isinstance(self.loads, LoadPort):
            raise TypeError("AssignmentPorts.loads must implement LoadPort")


_SUBJECTS: dict[str, SubjectKind] = {}


def register_subject_kinds(*kinds: SubjectKind) -> None:
    """Declare subject kinds. Repeating an identical declaration is allowed;
    changing one is refused (declare it once, correctly)."""
    for kind in kinds:
        if not isinstance(kind, SubjectKind) or not kind.code.strip():
            raise InvalidRule("a subject kind needs a code")
        known = _SUBJECTS.get(kind.code)
        if known is not None and known != kind:
            raise InvalidRule(f"subject kind {kind.code!r} is already declared")
        declared = {code: k.facts for code, k in _SUBJECTS.items() if code != kind.code}
        declared[kind.code] = kind.facts
        try:
            check_declarations(declared)
        except FactDeclarationError as exc:
            raise InvalidRule(str(exc), code="fact_declaration_invalid") from exc
        _SUBJECTS[kind.code] = kind


def clear_subject_kinds() -> None:
    """For tests and re-composition only."""
    _SUBJECTS.clear()


def subject_kind(code: str) -> SubjectKind:
    kind = _SUBJECTS.get(code)
    if kind is None:
        raise UnknownSubject(f"subject kind {code!r} is not declared")
    return kind


def subject_kinds() -> tuple[SubjectKind, ...]:
    return tuple(_SUBJECTS[code] for code in sorted(_SUBJECTS))


__all__ = [
    "AssignmentPorts",
    "CandidatePort",
    "LoadPort",
    "clear_subject_kinds",
    "register_subject_kinds",
    "subject_kind",
    "subject_kinds",
]
