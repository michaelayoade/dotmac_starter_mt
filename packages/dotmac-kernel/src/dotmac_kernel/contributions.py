"""What one module hands to another when an application is composed.

A module that others extend declares an :class:`ExtensionPoint` on its manifest:
a name under its own code, the type it accepts and the attribute that
identifies an entry. A module that depends on it declares
:class:`Contribution` rows naming the point. Composition refuses an unknown
point, a contributor that does not depend on the owner, a wrong type and a key
given twice, so the owner never registers anything for itself at import.

:class:`EventHandlerSpec` is the same idea for events: a module declares which
of its functions consume an event type of its own or of a module it depends on.
The kernel event-handler relay merges them with the application's own.

A point declared ``single`` takes one giver, and its owner asks it with
:func:`partner` at the moment it needs it. The point itself says what a missing
giver (not installed or switched off) means: :class:`Absence`.

Import-safe: pure data; no engine, no I/O, no FastAPI.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from dotmac_kernel.declared_names import (
    EVENT,
    RECORD,
    RIGHT,
    SIGNAL,
    Names,
    install_names,
    is_kind,
)

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from dotmac_kernel.dataset_query import AddedFields
    from dotmac_kernel.datasets import Dataset, FileFeed, FileKind
    from dotmac_kernel.modules import ModuleManifest

_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_HANDLER_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9_.:-]{0,99}$")


class ContributionError(ValueError):
    """An extension point or contribution is malformed or not allowed."""


class NothingInstalled(RuntimeError):
    """:func:`partner` was asked in a process that installed no contributions.
    Not a `ContributionError`: a caller that treats that as "nothing there"
    must not swallow this."""


class Absence(StrEnum):
    """What a single point means when no running module gives to it."""

    #: It decides money, access or sending outside: the call is refused.
    REFUSED = "refused"
    #: It guards something: silence would mean "allowed", so its givers are
    #: asked also while their module is switched off. A guard only reads.
    STILL_ASKED = "still_asked"
    #: It was information: left out, never shown as zero or "no".
    LEFT_OUT = "left_out"


@dataclass(frozen=True)
class Check:
    """One module's say on another's action, where neither may import the other:
    ``ask(...)`` answers "" for yes and otherwise why not. The owner of the
    point says what is passed, and treats a check that raises as a no."""

    code: str
    ask: Callable[..., str]


@dataclass(frozen=True)
class Partner:
    """An object one module hands to another that may not import it. The owner
    of the point says what it must be able to do."""

    code: str
    target: object
    #: What a page or report lacks while the giver's module is switched off,
    #: in words that fit "Without ...: that part is switched off."
    part: str = ""


_NOT_GIVEN: Final = object()
#: An ``instead`` that reads as an answer: not for a save, where no page says
#: that something is missing.
_READS_AS_AN_ANSWER: Final = (0, False, "", [], (), {}, frozenset(), set())


def shown_words(shown: str) -> tuple[str, ...]:
    """The words of one "who sees": ``"asker:...;outsider:..."`` says two."""
    return tuple(shown.split(";")) if shown else ()


def _shown_refusal(shown: str) -> str:
    """Who sees what a point's entries give. It grants nothing; the register
    reads it.

    * ``"asker:<name>"``: under the right of that list, data object or record
      kind, and nothing of another module's records that the viewer couldn't
      open there. ``"asker:<name>,<name>"``: several of them, each under its own
      right. Several must exist at start; no "all" and no wildcard.
    * ``"outsider:<kind>,..."``: a person who isn't staff, on the page or link
      of that record, only for the record that is theirs. Alone, or after the
      askers where staff see it too (``"asker:...;outsider:<kind>"``). Each
      kind has a page for somebody who is not staff or a declared link purpose,
      or the start refuses.
    * ``"own_right"``: the entry applies its own read right for the viewer.
    * ``"entry_right"``: the entry names its right and the asker applies it for
      the viewer. Only where ``names`` says an attribute of an entry is a right.
    * ``"nothing"``: none of it is shown.

    "" is not said."""
    if shown in ("", "own_right", "nothing", "entry_right"):
        return ""
    words = shown_words(shown)
    kinds = tuple(word.partition(":")[0] for word in words)
    if kinds in (("asker",), ("outsider",), ("asker", "outsider")):
        askers, outsiders = (
            next((w.partition(":")[2] for w in words if w.startswith(head)), None)
            for head in ("asker:", "outsider:")
        )
        lists = [w.split(",") for w in (askers, outsiders) if w is not None]
        if all(
            all(map(_NAME_RE.fullmatch, names)) and len(set(names)) == len(names)
            for names in lists
        ):
            return ""
    return (
        'shown is "asker:<name>,...", "outsider:<kind>,...", "own_right", '
        '"entry_right" or "nothing"'
    )


@dataclass(frozen=True)
class Ask:
    """What the owner of a point says of one call it makes into an entry
    (`point_calls` keeps it around the call).

    ``when``: in the asker's save, while a page is read, or by a job.
    ``writes``: ``False`` nothing, ``"locks"`` rows are locked and nothing is
    written, ``True`` what it writes is in the asker's save. ``fails``:
    ``"refuse"`` an unexpected fault stops the save; ``"leave_out"`` that entry
    is left out, ``instead`` is returned and a person sees that it was."""

    attr: str
    when: str
    writes: bool | str = False
    fails: str = "refuse"
    instead: object = _NOT_GIVEN
    #: Beside the kernel's refusals, what the entry raises to say no.
    refusals: tuple[type[BaseException], ...] = ()
    #: Who sees what the call gives, for the register (`_shown_refusal`).
    shown: str = ""

    def refusal(self) -> str:
        """Why this can't be said; ""."""
        if not self.attr.isidentifier() or self.attr.startswith("_"):
            return "names a call of the entry"
        if self.when not in ("save", "page", "job"):
            return 'when is "save", "page" or "job"'
        if self.writes not in (False, True, "locks"):
            return 'writes is False, True or "locks"'
        if self.when == "page" and self.writes is True:
            return "a page read writes nothing"
        if self.fails not in ("refuse", "leave_out"):
            return 'fails is "refuse" or "leave_out"'
        if why := _shown_refusal(self.shown):
            return why
        if self.shown == "nothing" and self.when == "page":
            return "a call by a page shows something"
        if self.fails == "refuse":
            return ""
        if self.instead is _NOT_GIVEN:
            return "leave_out says what is returned instead"
        if self.when == "job":
            return "leave_out of a job is not counted yet: refuse"
        if self.when == "save" and self.instead in _READS_AS_AN_ANSWER:
            return "instead reads as an answer"
        return ""


@dataclass(frozen=True)
class ExtensionPoint:
    """A named list another module may add to."""

    name: str
    entry_type: type
    #: The attribute of an entry that must be unique within the point.
    key: str = "code"
    #: Called by `install_contributions` with every entry in force, for an owner
    #: that must derive something at start (settings for each entry, say).
    on_install: Callable[[tuple[object, ...]], None] | None = None
    #: `on_install` is given the entries of switched-off modules too: what it
    #: declares (their settings) is there whether they run or not, as a module's
    #: own settings are. Their pages name it.
    installed_too: bool = False
    #: Asked when the modules are composed, with every point's entries: a rule
    #: over more than one point. Raises `ContributionError`.
    across: Callable[[Mapping[str, tuple[object, ...]]], None] | None = None
    #: One giver at most: two refuse the start. Asked with `partner`.
    single: bool = False
    #: What no giver means; a single point says it.
    absent: Absence | None = None
    #: The owner does not run without a running giver: asked at the start and
    #: before a module is switched off.
    required: bool = False
    #: One `Ask` per call the owner makes into an entry; ``()``: entries are
    #: only data, or code read at start. ``None``: not said.
    asks: tuple[Ask, ...] | None = None
    #: The data object through which what the entries give is shown. It says
    #: something of that data only: not of commands, portal, files or own pages.
    shown_by: str = ""
    #: Who sees the entry's own fields; what a call gives is said on its `Ask`.
    shown: str = ""
    #: Which attributes of an entry name something declared elsewhere, and of
    #: what (`declared_names`): a wrong one stops the start.
    names: Mapping[str, str] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        if bad := sorted(k for k in self.names.values() if not is_kind(k)):
            raise ContributionError(f"{self.name}: a name of what? {', '.join(bad)}")
        if why := _shown_refusal(self.shown):
            raise ContributionError(f"point {self.name!r}: {why}")
        said = (self.shown, *(a.shown for a in self.asks or ()))
        if "entry_right" in said and RIGHT not in self.names.values():
            raise ContributionError(
                f"point {self.name!r}: entry_right, but `names` says no right "
                "of an entry"
            )
        if self.shown and self.asks is None:
            raise ContributionError(f"point {self.name!r}: say its asks too")
        guard = self.entry_type is Check or self.absent in (
            Absence.REFUSED,
            Absence.STILL_ASKED,
        )
        for ask in self.asks or ():
            why = ask.refusal()
            if not why and guard and ask.fails == "leave_out":
                why = "a guard is never left out"
            if why:
                raise ContributionError(f"{self.name}: {ask.attr}: {why}")
        if len({a.attr for a in self.asks or ()}) != len(self.asks or ()):
            raise ContributionError(f"{self.name}: a call is said once")
        if self.absent is not None and not isinstance(self.absent, Absence):
            raise ContributionError(f"{self.name}: absent is an Absence")
        if self.entry_type is Check and self.absent is None:
            raise ContributionError(f"{self.name}: a guard says what absent is")
        if self.single and self.absent is None:
            raise ContributionError(f"{self.name}: a single point says what absent is")
        if not isinstance(self.name, str) or not _NAME_RE.fullmatch(self.name):
            raise ContributionError(
                f"extension point {self.name!r} must be lowercase 'module.name'"
            )
        if not isinstance(self.entry_type, type):
            raise ContributionError(f"{self.name}: entry_type must be a class")


@dataclass(frozen=True)
class LetsSee:
    """What a giver lets the owner of a point show of the giver's own records,
    under the owner's right and on purpose: ``fields`` as
    ``module.record.field``, and ``why``. ``kept``: a copy stays with the owner.
    A link may also name fields of the modules it joins.

    It grants nothing and filters nothing: it says what the code already shows,
    and `check_lets_see` refuses at start what may never be let out. A sum, a
    count or a sentence is no field and is not said here."""

    fields: tuple[str, ...]
    why: str
    kept: bool = False

    def __post_init__(self) -> None:
        if not self.fields or not isinstance(self.fields, tuple):
            raise ContributionError("lets_see names its fields")
        for name in self.fields:
            if not isinstance(name, str) or len(name.split(".")) != 3:
                raise ContributionError(
                    f"lets_see: {name!r} is not module.record.field"
                )
        if len(set(self.fields)) != len(self.fields):
            raise ContributionError("lets_see: a field is named once")
        if not isinstance(self.why, str) or not self.why.strip():
            raise ContributionError("lets_see says why")


@dataclass(frozen=True)
class Contribution:
    point: str
    entry: object
    #: What the giver lets the point's owner show of its records (`LetsSee`).
    lets_see: LetsSee | None = None


#: The session events a `Follower` may follow; its call takes what SQLAlchemy
#: hands a listener of that name.
SESSION_EVENTS: Final = ("after_flush", "before_commit", "after_rollback")


@dataclass(frozen=True)
class Follower:
    """One function of the declaring module that is called after something
    else happened, only while its module runs. ``on`` is ``"action"``
    (`record_actions.after_action`'s arguments), one of `SESSION_EVENTS`, or a
    ``"module.signal"`` that the owning module calls with `followers`."""

    on: str
    call: Callable[..., None]
    #: It takes back, ends, or records what has happened already: no switch holds
    #: it back, neither a link's nor its module's.
    even_off: bool = False
    #: Why it may be held back: nothing it began is left without an end.
    held_because: str = ""

    def __post_init__(self) -> None:
        if not callable(self.call):
            raise ContributionError(f"a follower of {self.on!r} is a function")
        if self.on not in ("action", *SESSION_EVENTS) and not _NAME_RE.fullmatch(
            self.on
        ):
            raise ContributionError(f"nothing to follow is named {self.on!r}")


@dataclass(frozen=True)
class EventHandlerSpec:
    """One function of the declaring module that consumes one event type. The
    name is a persisted key: renaming it re-runs events still being retried."""

    event_type: str
    name: str
    #: A function run by the relay. Or ``task``: never both.
    handler: str = ""
    dead_letter: str | None = None
    manages_transaction: bool = False
    #: ``"module:task"`` of the declaring module: the relay only queues it, so no
    #: module code runs in the relay. Its arguments are the event's payload.
    task: str = ""
    #: A job code of the declaring module that catches up what was missed while
    #: the module was off, ``"nothing"`` or ``"nothing: <reason>"``.
    after_absence: str = ""
    #: It takes back, ends, or records what has happened already: no switch holds
    #: it back, neither a link's nor its module's.
    even_off: bool = False
    #: Why it may be held back: nothing it began is left without an end.
    held_because: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.event_type, str) or not self.event_type.strip():
            raise ContributionError("an event handler names an event type")
        if not isinstance(self.name, str) or not _HANDLER_NAME_RE.fullmatch(self.name):
            raise ContributionError(f"event handler name {self.name!r} is not valid")
        if bool(self.handler) == bool(self.task):
            raise ContributionError(f"{self.name}: a handler or a task, one of them")
        if self.task and (self.dead_letter or self.manages_transaction):
            raise ContributionError(f"{self.name}: a task has its own run and retries")


@dataclass(frozen=True, slots=True)
class LoadedModules:
    """The one set of modules that run in a process: installed, enabled by
    default and not switched off. The app, its jobs and its checks ask this
    rather than working the set out again. A table of a module that is not
    loaded is not there for anybody; the host's own tables always are."""

    codes: frozenset[str]
    #: Installed but not running. What they stored stays stored.
    absent: frozenset[str]
    schemas: frozenset[str]
    #: Rights only an absent module declares. They are not offered on the roles
    #: page or granted; grants already stored stay, open nothing, and count
    #: again when the module is back.
    hidden_rights: frozenset[str] = frozenset()

    @classmethod
    def of(
        cls, manifests: Sequence[ModuleManifest], disabled: Set[str] = frozenset()
    ) -> LoadedModules:
        running = [
            m for m in manifests if m.enabled_by_default and m.code not in disabled
        ]
        # A link runs exactly while every module it joins runs.
        on = {m.code for m in running}
        running = [m for m in running if set(getattr(m, "joins", ())) <= on]
        codes = frozenset(m.code for m in running)
        offered = {p.code for m in running for p in m.permissions}
        return cls(
            codes,
            frozenset(m.code for m in manifests) - codes,
            frozenset(m.db_schema for m in running if m.db_schema is not None),
            frozenset(p.code for m in manifests for p in m.permissions) - offered,
        )

    def has(self, code: str) -> bool:
        return code in self.codes

    def holds(self, schema: str | None) -> bool:
        """Whether a table in ``schema`` (``Table.schema``) is there."""
        return schema in (None, "public") or schema in self.schemas


def _refuse_unsayable(
    manifests: Sequence[ModuleManifest],
    data: set[str],
    says: Iterable[tuple[str, Any]],
) -> None:
    """A sentence about a chosen record with a right nobody declares, or about
    a kind nothing has, would say nothing for good. What a module that isn't
    installed would declare is let be, where the sayer is used without it."""
    from dotmac_kernel.doctype import kind_permissions, kinds_by_table

    installed = {m.code: m for m in manifests}
    rights = {p.code for m in manifests for p in m.permissions}
    rights |= {p.code for p in kind_permissions()}
    kinds = set(data) | {record.kind for m in manifests for record in m.records}
    kinds |= {found.code for found, _ in kinds_by_table().values()}
    for module, said in says:
        sayer = installed[module]
        may_be_absent = {
            *sayer.works_with,
            *sayer.tenant_dependencies,
        } - installed.keys()
        for what, name, known in (
            ("right", said.right, rights),
            ("kind", said.kind, kinds),
        ):
            if name not in known and name.partition(".")[0] not in may_be_absent:
                raise ContributionError(
                    f"module {module!r}: {said.code!r} names the {what} {name!r}, "
                    "which nothing declares"
                )


class ContributionRegistry:
    """The validated contributions of one application's installed modules."""

    def __init__(self, manifests: Sequence[ModuleManifest]) -> None:
        points: dict[str, tuple[str, ExtensionPoint]] = {}
        for manifest in manifests:
            for point in manifest.extension_points:
                if not point.name.startswith(f"{manifest.code}."):
                    raise ContributionError(
                        f"module {manifest.code!r} may declare only extension points "
                        f"under its own code, got {point.name!r}"
                    )
                if point.name in points:
                    raise ContributionError(
                        f"extension point {point.name!r} is declared twice"
                    )
                points[point.name] = (manifest.code, point)
        entries: dict[str, dict[str, tuple[str, object]]] = {n: {} for n in points}
        for manifest in manifests:
            for contribution in manifest.contributions:
                name = contribution.point
                if name not in points:
                    wanted = name.partition(".")[0]
                    # for a module used when it is there
                    if wanted in manifest.works_with:
                        continue
                    if wanted in manifest.tenant_dependencies and not any(
                        m.code == wanted for m in manifests
                    ):
                        continue  # a platform-only installation
                    raise ContributionError(
                        f"module {manifest.code!r} contributes to {name!r}, which no "
                        "installed module declares"
                    )
                owner, point = points[name]
                needed = (
                    *manifest.dependencies,
                    *manifest.tenant_dependencies,
                    *manifest.works_with,
                    *manifest.joins,
                )
                if owner != manifest.code and owner not in needed:
                    raise ContributionError(
                        f"module {manifest.code!r} contributes to {name!r} but does "
                        f"not depend on {owner!r}"
                    )
                entry = contribution.entry
                if not isinstance(entry, point.entry_type):
                    raise ContributionError(
                        f"module {manifest.code!r}: {name!r} takes "
                        f"{point.entry_type.__name__}, got {type(entry).__name__}"
                    )
                key = getattr(entry, point.key, None)
                if not isinstance(key, str) or not key:
                    raise ContributionError(
                        f"module {manifest.code!r}: an entry of {name!r} has no "
                        f"{point.key!r}"
                    )
                if key in entries[name]:
                    raise ContributionError(
                        f"{name!r} entry {key!r} is contributed by both "
                        f"{entries[name][key][0]!r} and {manifest.code!r}"
                    )
                entries[name][key] = (manifest.code, entry)
        for name, (_, point) in points.items():
            if point.single and len(entries[name]) > 1:
                givers = ", ".join(sorted({m for m, _ in entries[name].values()}))
                raise ContributionError(f"{name!r} takes one giver, got {givers}")
        given = {
            name: tuple(entry for _, entry in found.values())
            for name, found in entries.items()
        }
        for _, point in points.values():
            if point.across is not None:
                point.across(given)
        from dotmac_kernel.datasets import (
            refuse_reach_past_person_limits,
            refuse_reserved_names,
        )

        datasets: dict[str, tuple[str, Dataset]] = {}
        for manifest in manifests:
            for dataset in manifest.datasets:
                if not dataset.code.startswith(f"{manifest.code}."):
                    raise ContributionError(
                        f"module {manifest.code!r} may declare only datasets under "
                        f"its own code, got {dataset.code!r}"
                    )
                if dataset.code in datasets:
                    raise ContributionError(
                        f"dataset {dataset.code!r} is declared twice"
                    )
                try:
                    refuse_reserved_names(
                        f"data {dataset.code!r}",
                        [
                            *(column.name for column in dataset.columns),
                            *(item.name for item in dataset.filters),
                        ],
                    )
                except ValueError as refused:
                    raise ContributionError(str(refused)) from refused
                datasets[dataset.code] = (manifest.code, dataset)
        for _, dataset in datasets.values():
            if dataset.lines_of is None:
                continue
            owner = datasets.get(dataset.lines_of.dataset)
            if owner is None or owner[1].key is None:
                raise ContributionError(
                    f"dataset {dataset.code!r}: lines of an unknown dataset, or "
                    "of one without a key"
                )
        for name, (_, point) in points.items():
            if point.shown_by and point.shown_by not in datasets:
                from dotmac_kernel.doctype import kinds_by_table

                if point.shown_by not in {k.code for k, _ in kinds_by_table().values()}:
                    raise ContributionError(
                        f"{name}: shown_by names no declared data object"
                    )
        try:
            refuse_reach_past_person_limits(d for _, d in datasets.values())
        except ValueError as refused:
            raise ContributionError(str(refused)) from refused
        added: dict[str, list[tuple[str, AddedFields]]] = {}
        for manifest in manifests:
            for item in manifest.added_fields:
                owner = datasets.get(item.dataset)
                if owner is None:
                    raise ContributionError(
                        f"module {manifest.code!r} adds fields to {item.dataset!r}, "
                        "which is no installed data"
                    )
                if owner[0] != manifest.code and owner[0] not in (
                    *manifest.dependencies,
                    *manifest.joins,
                ):
                    raise ContributionError(
                        f"module {manifest.code!r} adds fields to {item.dataset!r} "
                        f"but does not depend on {owner[0]!r}"
                    )
                added.setdefault(item.dataset, []).append((manifest.code, item))
        if added:
            from dotmac_kernel.dataset_query import add_fields

            # All together, so that two modules cannot claim one name.
            for code, items in added.items():
                try:
                    add_fields(datasets[code][1], [item for _, item in items])
                except ValueError as refused:
                    raise ContributionError(str(refused)) from refused
        self._added = added
        kinds: dict[str, tuple[str, FileKind]] = {}
        for manifest in manifests:
            for kind in manifest.file_kinds:
                if kind.code in kinds:
                    raise ContributionError(
                        f"file kind {kind.code!r} is declared twice"
                    )
                kinds[kind.code] = (manifest.code, kind)
        feeds: dict[tuple[str, str], tuple[str, FileFeed]] = {}
        for manifest in manifests:
            for feed in manifest.file_feeds:
                where = f"the feed of {feed.kind!r} from {feed.dataset!r}"
                if feed.kind not in kinds or feed.dataset not in datasets:
                    raise ContributionError(f"{where} names an unknown kind or data")
                if (feed.kind, feed.dataset) in feeds:
                    raise ContributionError(f"{where} is declared twice")
                why = feed.refusal(kinds[feed.kind][1], datasets[feed.dataset][1])
                if why:
                    raise ContributionError(f"{where}: {why}")
                feeds[feed.kind, feed.dataset] = (manifest.code, feed)
        says: dict[str, tuple[str, Any]] = {}
        for manifest in manifests:
            for said in getattr(manifest, "choice_says", ()):
                if said.code in says:
                    raise ContributionError(f"{said.code!r} is said twice")
                says[said.code] = (manifest.code, said)
        self._says = says
        if says:
            _refuse_unsayable(manifests, set(datasets), says.values())
        choices: dict[str, tuple[str, Any]] = {}
        for manifest in manifests:
            for offered in getattr(manifest, "own_choices", ()):
                if not offered.code.startswith(f"{manifest.code}."):
                    raise ContributionError(
                        f"module {manifest.code!r} may offer only its own records, "
                        f"not {offered.code!r}"
                    )
                if offered.code in choices:
                    raise ContributionError(f"{offered.code!r} is offered twice")
                choices[offered.code] = (manifest.code, offered.target)
        self._choices = choices
        grounds: dict[str, tuple[str, CommandGround]] = {}
        for manifest in manifests:
            for ground in getattr(manifest, "command_grounds", ()):
                if not ground.name.startswith(f"{manifest.code}."):
                    raise ContributionError(
                        f"module {manifest.code!r} declares grounds under its own "
                        f"code only, not {ground.name!r}"
                    )
                if ground.name in grounds:
                    raise ContributionError(f"ground {ground.name!r} is declared twice")
                grounds[ground.name] = (manifest.code, ground)
        self._grounds = grounds
        self._check_measures(entries, datasets)
        self._manifests = tuple(manifests)
        self._kinds = kinds
        self._feeds = feeds
        self._datasets = datasets
        self._points = points
        self._entries = entries

    @staticmethod
    def _check_measures(
        entries: Mapping[str, Mapping[str, tuple[str, object]]],
        datasets: Mapping[str, tuple[str, Dataset]],
    ) -> None:
        """A declared measure fits its owner's data, or the app does not start."""
        # here: measures reads what this module installs
        from dotmac_kernel.measures import MEASURES_POINT, check_measure

        for module, entry in entries.get(MEASURES_POINT, {}).values():
            code: str = entry.code  # type: ignore[attr-defined]
            found = datasets.get(entry.dataset)  # type: ignore[attr-defined]
            if not code.startswith(f"{module}."):
                why = f"a measure of {module!r} starts with its code"
            elif found is None or found[0] != module:
                why = "a measure reads its own module's data"
            else:
                why = check_measure(entry, found[1])  # type: ignore[arg-type]
            if why:
                raise ContributionError(f"measure {code!r}: {why}")

    def names(self) -> Names:
        return Names(
            self._manifests,
            [*self._datasets, *self._kinds],
            self._entries,
        )

    def wrong_names(self, names: Names) -> list[str]:
        """Every name that names nothing, of every installed module, in words."""
        by = {m.code: m for m in self._manifests}
        wrong = []
        for point_name, (owner, point) in sorted(self._points.items()):
            said = (point.shown, *(a.shown for a in point.asks or ()))
            wrong += [
                f"point {point_name!r}: {why}"
                for shown in dict.fromkeys(said)
                for why in self._unseen(shown, names, by[owner])
            ]
            if not point.names:
                continue
            for key, (module_code, entry) in sorted(self._entries[point_name].items()):
                given = entry.target if isinstance(entry, Partner) else entry
                wrong += [
                    f"module {module_code!r}: {point_name} entry {key!r}, {attr}: {why}"
                    for attr, why in names.of_entry(point.names, given, by[module_code])
                ]
        for manifest in self._manifests:
            wrong += [
                f"module {manifest.code!r}: a follower: {why}"
                for one in manifest.followers
                if one.on != "action" and one.on not in SESSION_EVENTS
                if (why := names.why(SIGNAL, one.on, manifest))
            ]
            wrong += [
                f"module {manifest.code!r}: event handler {one.name!r}: {why}"
                for one in manifest.event_handlers
                if (why := names.why(EVENT, one.event_type, manifest))
            ]
        return wrong

    def _unseen(self, shown: str, names: Names, by: ModuleManifest) -> list[str]:
        """Why several askers or an outsider can't see, for `wrong_names`. One
        asker is not asked here. A name of a module that is not installed is let
        be only where the point's owner says it works with it (`Names.why`)."""
        askers: list[str] = []
        outsiders: list[str] = []
        for word in shown_words(shown):
            head, _, name = word.partition(":")
            if head == "asker" and "," in name:
                askers = name.split(",")
            elif head == "outsider":
                outsiders = name.split(",")
        if not askers and not outsiders:
            return []
        wrong = []
        if askers:
            known = {
                *self._datasets,
                *(spec.code for m in self._manifests for spec in m.lists),
                *(record.kind for m in self._manifests for record in m.records),
            }
            wrong += [
                f"asker {name!r} is no list, data object or record kind"
                for name in askers
                if name not in known and names.why(RECORD, name, by)
            ]
        reached = self._outsider_kinds() if outsiders else set()
        wrong += [
            f"outsider {name!r} is no record kind with a page or a link for "
            "somebody who is not staff"
            for name in outsiders
            if name not in reached
            and (name.partition(".")[0] in names.modules or names.why(RECORD, name, by))
        ]
        return wrong

    def _outsider_kinds(self) -> set[str]:
        """``module.kind`` of every record kind somebody not staff is shown: on a
        page of their own (``shown_to``) or by a declared link purpose."""
        from dotmac_kernel.doctype import kinds_by_table
        from dotmac_kernel.web_surfaces import STAFF

        owners = {m.db_schema: m.code for m in self._manifests if m.db_schema}
        linked = {p.kind for m in self._manifests for p in m.link_purposes}
        return {
            f"{owners[model.__table__.schema]}.{kind.code}"
            for kind, model in kinds_by_table().values()
            if model.__table__.schema in owners
            and (
                kind.code in linked
                or any(shown.audience != STAFF for shown in kind.shown)
            )
        }

    def _off(self, disabled: Set[str]) -> frozenset[str]:
        """``disabled`` and the links that therefore don't run."""
        running = self.loaded(disabled).codes
        return frozenset(disabled) | {
            m.code for m in self._manifests if m.joins and m.code not in running
        }

    def choice_says(self, disabled: Set[str] = frozenset()) -> tuple[Any, ...]:
        disabled = self._off(disabled)
        return tuple(
            said
            for _, (module, said) in sorted(self._says.items())
            if module not in disabled
        )

    def own_choices(self, disabled: Set[str] = frozenset()) -> dict[str, Any]:
        disabled = self._off(disabled)
        return {
            code: target
            for code, (module, target) in self._choices.items()
            if module not in disabled
        }

    def command_grounds(
        self, disabled: Set[str] = frozenset()
    ) -> dict[str, CommandGround]:
        disabled = self._off(disabled)
        return {
            name: ground
            for name, (module, ground) in self._grounds.items()
            if module not in disabled
        }

    def loaded(self, disabled: Set[str] = frozenset()) -> LoadedModules:
        return LoadedModules.of(self._manifests, disabled)

    def datasets(self, disabled: Set[str] = frozenset()) -> tuple[Dataset, ...]:
        """The declared datasets of modules that are not `disabled`, by code,
        each with the fields the loaded modules add to it."""
        disabled = self._off(disabled)
        loaded = self.loaded(disabled)
        found = []
        for code, (module_code, dataset) in sorted(self._datasets.items()):
            if module_code in disabled:
                continue
            additions = [
                item
                for by, item in self._added.get(code, ())
                if loaded.has(by) and all(map(loaded.has, item.needs))
            ]
            if additions:
                from dotmac_kernel.dataset_query import add_fields

                dataset = add_fields(dataset, additions)
            found.append(dataset)
        return tuple(found)

    def entries(
        self, point: str, disabled: Set[str] = frozenset()
    ) -> tuple[object, ...]:
        """The entries of `point` from modules that are not `disabled`, by key.
        A `STILL_ASKED` point has them all; a `Check` of a disabled module is
        asked in a savepoint and says who holds it."""
        if point not in self._points:
            raise ContributionError(f"no installed module declares {point!r}")
        if self._points[point][1].absent is not Absence.STILL_ASKED:
            return self.running_entries(point, disabled)
        from dotmac_kernel.module_choice import never_on

        disabled, nobody = self._off(disabled), never_on()
        return tuple(
            _asked_while_off(entry, module_code)
            if module_code in disabled and isinstance(entry, Check)
            else entry
            for _, (module_code, entry) in sorted(self._entries[point].items())
            # off and never used: no data to guard
            if not (module_code in disabled and module_code in nobody)
        )

    def running_entries(
        self, point: str, disabled: Set[str] = frozenset()
    ) -> tuple[object, ...]:
        """The entries of modules that run, also of a point that is still asked:
        for what needs a giver that works."""
        if point not in self._points:
            raise ContributionError(f"no installed module declares {point!r}")
        disabled = self._off(disabled)
        return tuple(
            entry
            for _, (module_code, entry) in sorted(self._entries[point].items())
            if module_code not in disabled
        )

    def asleep(self, disabled: Set[str] = frozenset()) -> dict[tuple[str, str], str]:
        """``(point, key)`` of each entry that is asked although its module is
        off, and that module."""
        from dotmac_kernel.module_choice import never_on

        disabled = self._off(disabled) - never_on()
        return {
            (name, key): module_code
            for name, (_, point) in self._points.items()
            if point.absent is Absence.STILL_ASKED
            for key, (module_code, _) in self._entries[name].items()
            if module_code in disabled
        }

    def _switched_off(
        self, disabled: Set[str], never: Set[str] | None
    ) -> frozenset[str]:
        """The modules not running that may hold data: all of them but those
        that never ran here (``module_choice.never_on``), a link also by what it
        joins. What a never-on one would have said may be read as nothing."""
        if never is None:
            from dotmac_kernel.module_choice import never_on

            never = never_on()
        off = self._off(disabled)
        composed = {m.code for m in self._manifests}
        return frozenset(
            m.code
            for m in self._manifests
            if m.code in off
            and not {m.code, *m.joins} & never
            and set(m.joins) <= composed
        )

    def missing_parts(
        self,
        disabled: Set[str] = frozenset(),
        never: Set[str] | None = None,
    ) -> dict[str, tuple[str, ...]]:
        """By point: what its switched-off givers would have given, in words.
        A point still asked misses nothing."""
        off = self._switched_off(disabled, never)
        found = {}
        for name, (_, point) in self._points.items():
            if point.absent is Absence.STILL_ASKED:
                continue
            words = tuple(
                dict.fromkeys(
                    getattr(entry, "part", "") or code.replace("_", " ")
                    for _, (code, entry) in sorted(self._entries[name].items())
                    if code in off
                )
            )
            if words:
                found[name] = words
        return found

    def missing_keys(
        self,
        disabled: Set[str] = frozenset(),
        never: Set[str] | None = None,
    ) -> dict[str, frozenset[str]]:
        """By point: the keys of its switched-off givers."""
        off = self._switched_off(disabled, never)
        return {
            name: found
            for name, (_, point) in self._points.items()
            if point.absent is not Absence.STILL_ASKED
            and (
                found := frozenset(
                    key for key, (code, _) in self._entries[name].items() if code in off
                )
            )
        }

    def file_feeds(
        self,
        disabled: Set[str] = frozenset(),
    ) -> tuple[tuple[FileKind, FileFeed], ...]:
        """Each feed with its kind, where no module of the two or of the feed
        itself is `disabled`."""
        disabled = self._off(disabled)
        found = []
        for (kind_code, dataset_code), (module_code, feed) in sorted(
            self._feeds.items()
        ):
            kind_module, kind = self._kinds[kind_code]
            modules = {module_code, kind_module, self._datasets[dataset_code][0]}
            if not modules & disabled:
                found.append((kind, feed))
        return tuple(found)

    def followers(
        self, disabled: Set[str] = frozenset()
    ) -> dict[str, tuple[Callable[..., None], ...]]:
        """What each running module follows with, in startup order, and the
        ``even_off`` ones of a module switched off."""
        from dotmac_kernel.module_choice import owing_call, still_owes

        disabled = self._off(disabled)
        found: dict[str, list[Callable[..., None]]] = {}
        for manifest in self._manifests:
            off = manifest.code in disabled
            if off and not still_owes(manifest):
                continue
            switch = getattr(manifest, "switch", None)
            for follower in manifest.followers:
                if off and not follower.even_off:
                    continue
                call = follower.call
                if follower.even_off:
                    flush = follower.on not in ("after_flush", "after_rollback")
                    call = owing_call(manifest.code, call, flush=flush)
                if switch is not None and not follower.even_off:
                    call = _held(call, switch)
                found.setdefault(follower.on, []).append(call)
        return {on: tuple(calls) for on, calls in found.items()}

    def links(self, disabled: Set[str] = frozenset()) -> dict[str, Any]:
        """The running links and their switches."""
        disabled = self._off(disabled)
        return {
            m.code: m.switch
            for m in self._manifests
            if getattr(m, "joins", ()) and m.code not in disabled
        }

    def unmet(self, disabled: Set[str] = frozenset()) -> list[tuple[str, str]]:
        """``(owner, point)`` of each required point of a running module that no
        running module gives to."""
        disabled = self._off(disabled)
        running = self.loaded(disabled).codes
        return sorted(
            (owner, name)
            for name, (owner, point) in self._points.items()
            if point.required
            and owner in running
            and not self.running_entries(name, disabled)
        )

    def owner_of(self, point: str) -> str:
        """The module that declares ``point``."""
        return self._points[point][0]

    def points(self) -> tuple[ExtensionPoint, ...]:
        return tuple(point for _, (_, point) in sorted(self._points.items()))


def check_lets_see(modules: Sequence[Any]) -> None:
    """At start, after `doctype.check_kinds`: every `LetsSee` names fields of
    the giver's own records, or for a link of a module it joins, none of them
    one that may never be let out."""
    from dotmac_kernel.relationships import declared_kinds

    kinds = declared_kinds()
    installed = {module.code: module for module in modules}
    faults = [
        f"{module.code} to {given.point}: {name}: {why}"
        for module in modules
        for given in getattr(module, "contributions", ())
        if given.lets_see is not None
        for name in given.lets_see.fields
        if (why := _not_to_be_let_out(module, name, kinds, installed))
    ]
    if faults:
        raise ContributionError("lets_see: " + "; ".join(sorted(faults)))


#: A way to reach a person, which `looks_private` does not name.
_REACHES_SOMEBODY: Final = re.compile(
    r"(?:^|_)(?:phone|mobile|msisdn|e?mail|address)(?:_|$)"
)


def _not_to_be_let_out(
    module: Any,
    name: str,
    kinds: Mapping[str, Any],
    installed: Mapping[str, Any] | None = None,
) -> str:
    """Why the field ``module.record.field`` can't be let out by ``module``; "".
    ``installed``: the application's manifests by code, asked of the owner of a
    joined module's field."""
    from dotmac_kernel.audit_columns import declaration_of, looks_private
    from dotmac_kernel.doctype import (
        field_of,
        holds_secret,
        never_outward,
        restricted_columns,
    )

    if getattr(module, "holds_staff_money", False):
        return "the module holds staff's pay"
    owner, code, field = name.split(".")
    if owner != module.code:
        if owner not in getattr(module, "joins", ()):
            return "not a record of the giver"
        joined = (installed or {}).get(owner)
        if joined is None:
            return "its owner is not in the application"
        if getattr(joined, "holds_staff_money", False):
            return "the module holds staff's pay"
    found = kinds.get(code)
    if found is None or found[0].read.split(".", 1)[0] != owner:
        return "no such record"
    kind, table = found
    if field not in table.columns:
        return "no such field"
    if never_outward(code):
        return "these records never go outward"
    held = declaration_of(table)
    if (held is not None and field in held.private) or any(
        field in shown.private for shown in kind.shown
    ):
        return "a private field"
    # also where the table is not recorded, and so declares nothing private
    harmless = held.harmless if held is not None else frozenset()
    if field not in harmless and (
        looks_private(field) or _REACHES_SOMEBODY.search(field)
    ):
        return "a name that looks private"
    column = table.columns[field]
    said = field_of(column)
    if holds_secret(column) or (said is not None and said.secret):
        return "a sealed field"
    if field in restricted_columns(table):
        return "it has a right of its own"
    return ""


def _holds(module_code: str) -> str:
    name = module_code.replace("_", " ").capitalize()
    return f"{name} holds this and is switched off; an administrator can switch it on."


def _asked_while_off(check: Check, module_code: str) -> Check:
    """The check of a switched-off module: inside a savepoint that is always
    rolled back, refusing when it changed rows or can't be asked."""

    def ask(*args: Any, **kwargs: Any) -> str:
        from sqlalchemy.orm import Session

        sessions = (
            found
            for value in (*args, *kwargs.values())
            for found in (value, getattr(value, "db", None))
            if isinstance(found, Session)
        )
        db = next(sessions, None)
        try:
            if db is None:
                answer = check.ask(*args, **kwargs)
            else:
                nested = db.begin_nested()
                try:
                    answer = check.ask(*args, **kwargs)
                    changed = db.new or db.deleted or any(map(db.is_modified, db.dirty))
                finally:
                    nested.rollback()
                if changed:
                    raise ContributionError(f"the guard {check.code} changes rows")
        except Exception as exc:
            _log.warning("guard %s not answered: %s", check.code, type(exc).__name__)
            return f"It cannot be asked. {_holds(module_code)}"
        if not answer:
            return ""
        return f"{answer.rstrip('.')}. {_holds(module_code)}"

    return replace(check, ask=ask)


def held_by(point: str, entry: object) -> str:
    """For a guard that is not a `Check`: who holds it, where its module is
    switched off; "" where it runs."""
    declared = _points.get(point)
    if declared is None:
        return ""
    code = _asleep.get((point, str(getattr(entry, declared.key, ""))))
    return _holds(code) if code else ""


def missing_parts(point: str) -> tuple[str, ...]:
    """What the switched-off givers of ``point`` would have given, in words."""
    return _missing.get(point, ())


def switched_off_keys(point: str) -> frozenset[str]:
    """The keys of the givers of ``point`` whose module is switched off."""
    return _off_keys.get(point, frozenset())


_off_keys: dict[str, frozenset[str]] = {}
_missing: dict[str, tuple[str, ...]] = {}
_asleep: dict[tuple[str, str], str] = {}
_saving: ContextVar[bool] = ContextVar("dotmac_following_a_save", default=False)
_active: dict[str, tuple[object, ...]] | None = None
_datasets: tuple[Dataset, ...] = ()
_feeds: tuple[tuple[FileKind, FileFeed], ...] = ()
_loaded: LoadedModules | None = None
_manifests: tuple[Any, ...] = ()
_points: dict[str, ExtensionPoint] = {}
_followers: dict[str, tuple[Callable[..., None], ...]] = {}
#: The running links and their switches (``None``: a link with no effect).
_links: dict[str, Any] = {}
#: Event handlers of switched links, by name. Filled where the link is declared,
#: so a process that installed nothing holds them back too.
_held_handlers: dict[str, Any] = {}


def hold_handler(name: str, switch: Any) -> None:
    _held_handlers[name] = switch


def handler_switch(name: str) -> Any:
    """The switch that holds this event handler back, or ``None``."""
    return _held_handlers.get(name)


def switched_by(domain: str, key: str) -> tuple[Any, list[str]] | None:
    """The running link switch of this setting and the handlers it holds."""
    ref = (domain, key)
    for switch in _links.values():
        if switch is not None and (str(switch.domain), switch.key) == ref:
            names = [
                name
                for name, held in _held_handlers.items()
                if (str(held.domain), held.key) == ref
            ]
            return switch, names
    return None


def switch_on(db: Any, tenant_id: object, switch: Any) -> bool:
    """A link's switch for one organisation, read now. Raises when it can't be
    read: the caller runs nothing."""
    from uuid import UUID

    from dotmac_kernel.setting_scopes import SettingScope
    from dotmac_kernel.settings_resolver import resolve_strict

    if not isinstance(tenant_id, UUID):
        raise ContributionError("a link's switch is read for one organisation")
    return resolve_strict(db, switch, scope=SettingScope.tenant(tenant_id)) is True


def link_on(db: Any, tenant_id: object, code: str) -> bool:
    """Whether the link ``code`` runs for this organisation: loaded, both
    modules on, and its switch on. For an answer at a point, which the kernel
    can't hold back by itself. Anything unreadable is no."""
    if code not in _links:
        return False
    switch = _links[code]
    if switch is None:
        return True
    try:
        return switch_on(db, tenant_id, switch)
    except Exception:
        _log.warning("link %s held back: its switch can't be read", code)
        return False


def _asked_by(args: tuple[Any, ...]) -> tuple[Any, object]:
    """The session and organisation of a follower's first argument: a context
    with ``db`` and ``tenant_id``, or a session."""
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    first = args[0] if args else None
    if isinstance(first, Session):
        with first.no_autoflush:
            return first, first.scalar(select(func.app_current_tenant_id()))
    return getattr(first, "db", None), getattr(first, "tenant_id", None)


def _held(call: Callable[..., None], switch: Any) -> Callable[..., None]:
    def held(*args: Any, **kwargs: Any) -> None:
        try:
            db, tenant_id = _asked_by(args)
        except Exception:
            _log.warning("a link's follower held back: no organisation can be read")
            return None
        if db is None:
            # A programming fault, not an unreadable setting: never silent.
            raise ContributionError(
                "a link's follower is called with a session or a context first"
            )
        try:
            on = switch_on(db, tenant_id, switch)
        except Exception:
            _log.warning("a link's follower held back: its switch can't be read")
            return None
        return call(*args, **kwargs) if on else None

    return held


_choices: dict[str, Any] = {}
_says: tuple[Any, ...] = ()
_grounds: dict[str, CommandGround] = {}


@dataclass(frozen=True, slots=True)
class CommandGround:
    """A ground a module lets other commands run on (`commands.Ground`).

    ``check(db, *, tenant_id, run_id, command, subject_id, content_digest,
    refused, acted_by, act_key)`` (``refused``: "", "rejected" or
    "sent_back") raises unless the proof covers exactly that,
    and marks it used.

    ``hold(db, tenant_id, run_id)`` only locks the proof. A command takes it
    before its record, the order in which a decision is taken."""

    name: str
    check: Callable[..., None]
    hold: Callable[[Any, Any, Any], object]


def command_ground(name: str) -> CommandGround | None:
    return _grounds.get(name)


def choice_says() -> tuple[Any, ...]:
    """What the running modules say of a chosen record (`choice_says`)."""
    return _says


def own_choice(kind: str) -> Any:
    """``names(db, tenant_id, person_id, ids=())`` of the records of
    ``module.kind`` a person may name; ``None`` when its module offers none."""
    return _choices.get(kind)


def install_contributions(
    registry: ContributionRegistry, disabled: Set[str] = frozenset()
) -> None:
    """Install what the process's modules contribute, for code with no registry
    in hand, and let each owner derive what it needs from it."""
    global _active, _datasets, _feeds, _loaded, _choices, _grounds, _points
    global _followers, _links, _asleep, _missing, _off_keys, _says, _manifests
    loaded = registry.loaded(disabled)
    # Also what is off by default, which a caller's names need not hold.
    disabled = loaded.absent
    if unmet := registry.unmet(disabled):
        said = ", ".join(f"{owner} needs {point}" for owner, point in unmet)
        raise ContributionError(f"no running module gives: {said}")
    names = registry.names()
    if wrong := registry.wrong_names(names):
        raise ContributionError(
            "names of things that do not exist:\n" + "\n".join(wrong)
        )
    install_names(names)
    installed = {}
    for point in registry.points():
        found = registry.entries(point.name, disabled)
        if (
            point.on_install is not None
            and registry.owner_of(point.name) not in disabled
        ):
            point.on_install(
                registry.entries(point.name) if point.installed_too else found
            )
        if point.asks:
            from dotmac_kernel.point_calls import wrapped

            found = tuple(wrapped(point, entry) for entry in found)
        installed[point.name] = found
    _active = installed
    _asleep = registry.asleep(disabled)
    _missing = registry.missing_parts(disabled)
    _off_keys = registry.missing_keys(disabled)
    _loaded = loaded
    _manifests = tuple(m for m in registry._manifests if m.code not in disabled)
    _points = {point.name: point for point in registry.points()}
    _followers = registry.followers(disabled)
    _links = registry.links(disabled)
    if _followers:
        _listen()
    _datasets = registry.datasets(disabled)
    _feeds = registry.file_feeds(disabled)
    _choices = registry.own_choices(disabled)
    _says = registry.choice_says(disabled)
    _grounds = registry.command_grounds(disabled)


def active_contributions(point: str) -> tuple[object, ...]:
    if _active is None:
        raise ContributionError("no contributions are installed in this process")
    if point not in _active:
        raise ContributionError(f"no installed module declares {point!r}")
    return _active[point]


def installed_manifests() -> tuple[Any, ...]:
    """The manifests of the running modules."""
    return _manifests


def installed_points() -> Mapping[str, tuple[object, ...]]:
    """Every point of the process with what the running modules give to it."""
    return _active or {}


def followers(on: str) -> tuple[Callable[..., None], ...]:
    """The running modules' followers of ``on``, asked when it happens. A
    process that installed none has none."""
    return _followers.get(on, ())


# The one listener of each session event: it asks who runs, each time.
def _after_flush(session: Any, context: Any) -> None:
    with _while_saving():
        for call in followers("after_flush"):
            call(session, context)


def _before_commit(session: Any) -> None:
    with _while_saving():
        for call in followers("before_commit"):
            call(session)


def saving() -> bool:
    """Whether a follower of a running save is being called."""
    return _saving.get()


@contextmanager
def _while_saving() -> Iterator[None]:
    token = _saving.set(True)
    try:
        yield
    finally:
        _saving.reset(token)


def _after_rollback(session: Any) -> None:
    for call in followers("after_rollback"):
        call(session)


def _listen() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    for name, heard in zip(
        SESSION_EVENTS, (_after_flush, _before_commit, _after_rollback), strict=True
    ):
        if not event.contains(Session, name, heard):
            event.listen(Session, name, heard)


def partner(point: str) -> Any:
    """What the one running giver of the single point gives (a `Partner`'s
    target), asked at the moment it is needed and never kept. With no giver the
    point says what happens: a `ModuleSwitchedOff` refusal, or ``None``, which
    the caller leaves out (never zero, never "no")."""
    if _active is None:
        raise NothingInstalled(f"{point!r}: no contributions installed here")
    declared = _points.get(point)
    if declared is None or point not in _active:
        raise ContributionError(f"no installed module declares {point!r}")
    if not declared.single:
        raise ContributionError(f"{point!r} is not a single point")
    found = _active[point]
    if not found:
        if declared.absent is Absence.REFUSED:
            from dotmac_kernel.module_choice import ModuleSwitchedOff

            raise ModuleSwitchedOff(point)
        return None
    entry = found[0]
    return entry.target if isinstance(entry, Partner) else entry


def is_absent(code: str) -> bool:
    """Whether this process knows module ``code`` and does not run it."""
    return _loaded is not None and code in _loaded.absent


def lacks_module(code: str) -> bool:
    """Whether this process has its modules installed and ``code`` is none of
    them, running or not: a release that left it out."""
    return (
        _loaded is not None and code not in _loaded.codes and code not in _loaded.absent
    )


def loaded_modules() -> LoadedModules:
    """The set installed for this process."""
    if _loaded is None:
        raise ContributionError("no contributions are installed in this process")
    return _loaded


def installed_file_feeds() -> tuple[tuple[FileKind, FileFeed], ...]:
    """Each installed feed with its file kind."""
    return _feeds


def refuse_undeclared_data(code: str) -> None:
    """A name no installed module declares is a mistake, said aloud: answered
    with nothing it looks like "there are none". A name whose module is absent
    or switched off here is left alone."""
    if _loaded is None or code.partition(".")[0] not in _loaded.codes:
        return
    if all(data.code != code for data in _datasets):
        raise ContributionError(f"no installed module declares the data {code!r}")


def read_data(
    ctx: Any,
    code: str,
    fields: Sequence[str],
    *,
    ids: Sequence[str] = (),
    limit: int = 200,
) -> tuple[Mapping[str, Any], ...]:
    """Rows of another module's data as this person may see them; nothing when
    its module isn't installed or they may not read it. A name its running module
    doesn't declare is refused. No module is imported."""
    from dotmac_kernel.cache import TenantScope
    from dotmac_kernel.datasets import DatasetQuery, GuardedReader, Use, Viewer

    refuse_undeclared_data(code)
    data = next((d for d in _datasets if d.code == code), None)
    if data is None or ctx.actor is None:
        return ()
    viewer = Viewer(ctx.actor.id, ctx.can, ctx.audience, db=ctx.db)
    # a reader that can't say who may read it gives nothing
    if not isinstance(data.reader, GuardedReader) or not data.reader.may_read(viewer):
        return ()
    query = DatasetQuery(
        viewer, tuple(fields), {}, None, limit, ids=tuple(ids), road=Use.LIST
    )
    return tuple(data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows)


def installed_datasets() -> tuple[Dataset, ...]:
    """The datasets the installed modules declare on their manifests."""
    if _active is None:
        raise ContributionError("no contributions are installed in this process")
    return _datasets


__all__ = [
    "SESSION_EVENTS",
    "Absence",
    "Ask",
    "Check",
    "Contribution",
    "ContributionError",
    "ContributionRegistry",
    "EventHandlerSpec",
    "ExtensionPoint",
    "Follower",
    "LetsSee",
    "LoadedModules",
    "NothingInstalled",
    "Partner",
    "active_contributions",
    "check_lets_see",
    "followers",
    "install_contributions",
    "installed_datasets",
    "installed_file_feeds",
    "is_absent",
    "lacks_module",
    "link_on",
    "loaded_modules",
    "missing_parts",
    "partner",
    "read_data",
    "switched_off_keys",
]
