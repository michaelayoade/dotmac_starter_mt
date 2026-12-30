"""Manifest-owned status vocabularies: stored code -> label and tone.

A stored status value (``dead_letter``, ``skipped_paused``) is an engineering
word, never display copy. The module that owns the lifecycle declares, on its
manifest, one ``StatusVocabularySpec`` naming every state, its human label and
one of five tones. A template then asks ``status_of(vocabulary, value)`` and
hands the answer to the ``dotmac-ui`` ``status_badge`` component. The kernel
carries the declarations; it does not enumerate any module's states (AGENTS.md
rule 12, ADR-0008).

The five tones are a CLOSED set backed by the published ``--dmui-status-*``
tokens. They are not a rule-12 vocabulary: no module owns a tone, and a tone
the design system cannot paint would be an unstyled badge.

Two refusals are deliberate. A stored value no state declares raises
``UndeclaredStatusError`` rather than rendering a guess, and a value that is not
a ``str`` (a plain ``Enum`` member) raises ``TypeError`` so ``str(Enum)`` never
leaks into the page. Two values have a defined answer. ``None`` maps to the
vocabulary's ``absent`` state when it declares one, otherwise to the
kernel-owned neutral ``unknown`` state. The stored string ``"unknown"`` (real
data, for example a consent status defaulting to it) always maps to that same
kernel ``unknown`` state, even when the vocabulary declares ``absent``.

Pure configuration: no ORM, no templating, no design-system import.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Final

from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from dotmac_kernel.modules import AnyManifest

_VOCABULARY_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")
_STATE_CODE = re.compile(r"^[a-z][a-z0-9_]*$")

#: The closed tone set, one per published ``--dmui-status-{tone}-*`` token group.
STATUS_TONES: Final[frozenset[str]] = frozenset(
    {"positive", "info", "warning", "negative", "neutral"}
)

#: Reserved: the kernel's own state for "no value / cannot say".
UNKNOWN_CODE: Final[str] = "unknown"


class StatusVocabularyError(ValueError):
    """A status vocabulary declaration is incoherent."""


class DuplicateStatusVocabularyError(StatusVocabularyError):
    """Two modules declared one vocabulary code, so it has no single owner."""


class UndeclaredStatusVocabularyError(KeyError):
    """A template asked for a vocabulary no installed module declares."""


class UndeclaredStatusError(KeyError):
    """A stored value is not a declared state of its vocabulary."""


class StatusVocabulariesNotInstalledError(RuntimeError):
    """The application never built its manifest-derived status registry."""


@dataclass(frozen=True, slots=True)
class StatusState:
    code: str
    label: LocalizedText
    tone: str
    #: What the state MEANS to code (for tickets: open, waiting, resolved,
    #: closed, cancelled). A tenant may rename and recolour a state; it can
    #: never change this, so a rename never changes a move, count or filter.
    meaning: str | None = None
    #: A tenant may switch an optional state off. Off means not offered to
    #: people; old records still show it and automatic moves still set it.
    optional: bool = False

    def __post_init__(self) -> None:
        if self.meaning is not None and not _STATE_CODE.fullmatch(self.meaning):
            raise StatusVocabularyError(
                f"status state {self.code!r} meaning must be a stable code, "
                f"got {self.meaning!r}"
            )
        if not _STATE_CODE.fullmatch(self.code):
            raise StatusVocabularyError(
                f"status state code must be a stable lower-case code, got {self.code!r}"
            )
        if self.code == UNKNOWN_CODE:
            raise StatusVocabularyError(
                f"status state code {UNKNOWN_CODE!r} is reserved for the kernel"
            )
        if self.tone not in STATUS_TONES:
            raise StatusVocabularyError(
                f"status state {self.code!r} tone {self.tone!r} is not one of "
                f"{sorted(STATUS_TONES)}"
            )


@dataclass(frozen=True, slots=True)
class StatusVocabularySpec:
    """One lifecycle's states. ``absent`` names the state ``None`` maps to."""

    code: str
    states: Sequence[StatusState]
    absent: str | None = None
    #: The state new records start in. It cannot be switched off.
    default: str | None = None
    #: A tenant may add values of its own to this list (for example segments).
    #: Only a list nothing in code depends on may say so.
    tenant_may_add: bool = False

    def __post_init__(self) -> None:
        if not _VOCABULARY_CODE.fullmatch(self.code):
            raise StatusVocabularyError(
                f"status vocabulary code must be a stable lower-case code, got "
                f"{self.code!r}"
            )
        states = tuple(self.states)
        if not states:
            raise StatusVocabularyError(f"status vocabulary {self.code!r} is empty")
        codes = [state.code for state in states]
        if len(set(codes)) != len(codes):
            raise StatusVocabularyError(
                f"status vocabulary {self.code!r} repeats a state"
            )
        labels = [state.label.default.casefold() for state in states]
        if len(set(labels)) != len(labels):
            raise StatusVocabularyError(
                f"status vocabulary {self.code!r} gives two states one label; "
                "a reader could not tell them apart"
            )
        if self.absent is not None and self.absent not in codes:
            raise StatusVocabularyError(
                f"status vocabulary {self.code!r} absent state {self.absent!r} "
                "is not a declared state"
            )
        if self.default is not None:
            if self.default not in codes:
                raise StatusVocabularyError(
                    f"status vocabulary {self.code!r} default {self.default!r} "
                    "is not a declared state"
                )
            if states[codes.index(self.default)].optional:
                raise StatusVocabularyError(
                    f"status vocabulary {self.code!r} default {self.default!r} "
                    "cannot be optional: it could be switched off"
                )
        if self.tenant_may_add and any(state.meaning for state in states):
            raise StatusVocabularyError(
                f"status vocabulary {self.code!r} gives states a meaning, so code "
                "depends on them and a tenant may not add values"
            )
        object.__setattr__(self, "states", states)


#: Kernel-owned and neutral by construction: a summary must never look better
#: than its inputs, so no module may redeclare it or give it another tone.
UNKNOWN: Final[StatusState] = StatusState.__new__(StatusState)
object.__setattr__(UNKNOWN, "code", UNKNOWN_CODE)
object.__setattr__(UNKNOWN, "label", LocalizedText("status.unknown", "Unknown"))
object.__setattr__(UNKNOWN, "tone", "neutral")


@dataclass(frozen=True, slots=True)
class StatusPresentation:
    vocabulary: str
    code: str
    label: str
    tone: str


@dataclass(frozen=True, slots=True)
class _Vocabulary:
    owner: str
    spec: StatusVocabularySpec
    by_code: Mapping[str, StatusState] = field(default_factory=dict)


class StatusVocabularyRegistry:
    """Immutable owner map of status vocabularies declared by manifests."""

    __slots__ = ("_vocabularies",)

    def __init__(self, declarations: Iterable[tuple[str, StatusVocabularySpec]]):
        vocabularies: dict[str, _Vocabulary] = {}
        for owner, spec in declarations:
            existing = vocabularies.get(spec.code)
            if existing is not None:
                raise DuplicateStatusVocabularyError(
                    f"status vocabulary {spec.code!r} declared by both "
                    f"{existing.owner!r} and {owner!r} — a vocabulary has one owner"
                )
            vocabularies[spec.code] = _Vocabulary(
                owner=owner,
                spec=spec,
                by_code={state.code: state for state in spec.states},
            )
        self._vocabularies = vocabularies

    @classmethod
    def from_manifests(
        cls, manifests: Iterable[AnyManifest]
    ) -> StatusVocabularyRegistry:
        return cls(
            (manifest.name, spec)
            for manifest in manifests
            for spec in getattr(manifest, "status_vocabularies", ())
        )

    def owner(self, vocabulary: str) -> str | None:
        found = self._vocabularies.get(vocabulary)
        return found.owner if found is not None else None

    def spec_of(self, vocabulary: str) -> StatusVocabularySpec:
        found = self._vocabularies.get(vocabulary)
        if found is None:
            raise UndeclaredStatusVocabularyError(
                f"status vocabulary {vocabulary!r} is not declared by any "
                "installed module"
            )
        return found.spec

    def vocabularies(self) -> frozenset[str]:
        return frozenset(self._vocabularies)

    def present(self, vocabulary: str, value: object) -> StatusPresentation:
        found = self._vocabularies.get(vocabulary)
        if found is None:
            raise UndeclaredStatusVocabularyError(
                f"status vocabulary {vocabulary!r} is not declared by any "
                "installed module — declare it on the owning module's manifest "
                "(`status_vocabularies=(...)`)"
            )
        if value is None:
            state = (
                found.by_code[found.spec.absent]
                if found.spec.absent is not None
                else UNKNOWN
            )
        else:
            if not isinstance(value, str):
                raise TypeError(
                    f"status value for {vocabulary!r} must be a str or StrEnum, "
                    f"got {type(value).__name__}"
                )
            code = str(value.value) if isinstance(value, Enum) else value
            # A stored "unknown" is real data (e.g. a consent status defaulting
            # to it) and reads as the kernel's neutral state, as None does.
            # Modules still cannot declare it (StatusState refuses the code).
            state_or_none = UNKNOWN if code == UNKNOWN_CODE else found.by_code.get(code)
            if state_or_none is None:
                raise UndeclaredStatusError(
                    f"status {code!r} is not a declared state of {vocabulary!r}; "
                    f"declared: {sorted(found.by_code)}"
                )
            state = state_or_none
        return StatusPresentation(
            vocabulary=vocabulary,
            code=state.code,
            label=state.label.default,
            tone=state.tone,
        )


__all__ = [
    "STATUS_TONES",
    "UNKNOWN",
    "UNKNOWN_CODE",
    "DuplicateStatusVocabularyError",
    "StatusPresentation",
    "StatusState",
    "StatusVocabulariesNotInstalledError",
    "StatusVocabularyError",
    "StatusVocabularyRegistry",
    "StatusVocabularySpec",
    "UndeclaredStatusError",
    "UndeclaredStatusVocabularyError",
]
