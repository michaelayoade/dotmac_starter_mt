"""Words, value lists and columns: what a tenant may change, and what it may not.

Today a label, a status colour or a list's columns is typed into module code. The
shared way builds on two things that already exist: ``LocalizedText`` gives a
label an id, and ``StatusVocabularySpec`` gives a status its label and tone.

==============================  ==========================  ==========================
A tenant can                    A module declares (code)    Tenant's choice (one setting
                                                            row each, kernel domain
                                                            ``wording``)
==============================  ==========================  ==========================
rename any declared label       ``words`` (LocalizedText)   ``<module>.words``
colour, order, switch off       ``StatusVocabularySpec``    ``<list>.values``
values of a list
choose and order a list's       ``ColumnCatalogueSpec``     ``<list>.columns``
columns, first sort, page size
==============================  ==========================  ==========================

What a tenant can NEVER change, because code depends on it: a value's key, its
meaning, legal moves and urgency rank. A rename or recolour therefore cannot
change a move, a count or a filter. Two values may not share a word. A value that
is not optional, or that is the list's default for new records, cannot be
switched off. "Off" means not offered to people; old records still show the value
and automatic moves still set it. A column a person may not see never appears,
whatever the tenant chose. Unknown keys are refused, never ignored.

The kernel validates and applies; it enumerates nothing of any module's. History,
restore and export come free because each choice is one setting row.

Pure functions over declarations plus one reader: no module is imported.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import PERSONAL_DOMAIN, SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    SettingSpec,
    register_specs,
    resolve_value,
    upsert_by_key,
)
from dotmac_kernel.status_vocabulary import (
    STATUS_TONES,
    StatusVocabularyRegistry,
    StatusVocabularySpec,
)
from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from dotmac_kernel.datasets import SourceColumn
    from dotmac_kernel.modules import AnyManifest

WORDING_DOMAIN: Final[SettingDomain] = SettingDomain("wording")

MAX_WORD_LENGTH: Final[int] = 80
_CODE = re.compile(r"^[a-z][a-z0-9_]*$")
COLUMN_PRIORITIES: Final[tuple[int, ...]] = (1, 2, 3)
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


def _placeholders(text: str) -> frozenset[str]:
    return frozenset(_PLACEHOLDER.findall(text))


def _stray_braces(text: str) -> bool:
    """A ``{`` or ``}`` that is not part of a whole ``{name}`` placeholder."""
    return "{" in _PLACEHOLDER.sub("", text) or "}" in _PLACEHOLDER.sub("", text)


_LIST_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")
_DEFAULT_PAGE_SIZES: Final[tuple[int, ...]] = (10, 25, 50, 100)

#: How a column's value is drawn and compared. A closed set: the table draws
#: each kind one way, so a kind nothing can draw would be an unstyled cell.
COLUMN_KINDS: Final[frozenset[str]] = frozenset(
    {"text", "record_link", "status", "number", "money", "date", "note"}
)


class WordingError(ValueError):
    """A declaration or a tenant choice about words, values or columns is bad.

    ``ids`` names the words that clash, so a page can mark those fields."""

    def __init__(self, message: str = "", *, ids: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.ids: tuple[str, ...] = tuple(ids)


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """One column of a list. ``required`` columns are always shown; a column with
    a ``permission`` is shown only to a person who holds it."""

    key: str
    label: LocalizedText
    default: bool = True
    required: bool = False
    permission: str | None = None
    #: How the value is drawn (``COLUMN_KINDS``).
    kind: str = "text"
    #: The list may be sorted by this column.
    sortable: bool = False
    #: The column is included in an export (still subject to its permission).
    exportable: bool = True
    #: 1 always stays, 3 hides first on a narrow screen. A required column is 1.
    priority: int = 2

    def __post_init__(self) -> None:
        if self.priority not in COLUMN_PRIORITIES:
            raise WordingError(
                f"column {self.key!r} priority must be one of {COLUMN_PRIORITIES}"
            )
        if self.required:
            object.__setattr__(self, "priority", 1)
        if self.kind not in COLUMN_KINDS:
            raise WordingError(
                f"column {self.key!r} kind {self.kind!r} is not one of "
                f"{sorted(COLUMN_KINDS)}"
            )
        if not _CODE.fullmatch(self.key):
            raise WordingError(f"column key must be a stable code, got {self.key!r}")
        if self.required and not self.default:
            raise WordingError(f"required column {self.key!r} must be a default")

    @classmethod
    def of(cls, source: SourceColumn, **list_only: Any) -> ColumnSpec:
        """The list column of a data object's field: its key, label, kind and
        right come from the field. ``list_only`` says how this list shows it
        (``default``, ``sortable``, ``priority``...), and may name a ``kind``
        that also fits the field's type, ``record_link`` for one."""
        if not source.label_id:
            raise WordingError(f"field {source.name!r} has no label id")
        taken = {"key", "label", "permission"} & set(list_only)
        if taken:
            raise WordingError(f"the field owns {sorted(taken)}")
        kinds = {"integer": "number", "decimal": "number", "money": "money"}
        kinds |= {"date": "date", "datetime": "date"}
        list_only.setdefault("kind", kinds.get(source.type, "text"))
        return cls(
            source.name,
            LocalizedText(source.label_id, source.label),
            permission=source.permission,
            **list_only,
        )


@dataclass(frozen=True, slots=True)
class ColumnCatalogueSpec:
    """A list's columns, first sort and page sizes, declared once by its module."""

    code: str
    columns: Sequence[ColumnSpec]
    default_sort: str | None = None
    #: The first direction of ``default_sort`` (a list may start newest first).
    default_direction: str = "asc"
    page_size: int = 25
    page_sizes: Sequence[int] = _DEFAULT_PAGE_SIZES
    #: The data object (``Dataset.code``) these columns show. A column whose key
    #: is one of its columns agrees with it, or the app does not start.
    dataset: str = ""
    #: The columns of such a list that are its own, not the data object's.
    own: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _LIST_CODE.fullmatch(self.code):
            raise WordingError(f"column catalogue code is not stable: {self.code!r}")
        if self.default_direction not in ("asc", "desc"):
            raise WordingError(f"{self.code!r} direction must be asc or desc")
        columns = tuple(self.columns)
        keys = [c.key for c in columns]
        if not columns or len(set(keys)) != len(keys):
            raise WordingError(f"column catalogue {self.code!r} is empty or repeats")
        if self.default_sort is not None and self.default_sort not in keys:
            raise WordingError(f"{self.code!r} sorts by an undeclared column")
        if self.default_sort is not None and not next(
            c.sortable for c in columns if c.key == self.default_sort
        ):
            raise WordingError(f"{self.code!r} sorts by a column that is not sortable")
        sizes = tuple(self.page_sizes)
        if not sizes or self.page_size not in sizes or any(n < 1 for n in sizes):
            raise WordingError(f"{self.code!r} page size is not one of its page sizes")
        object.__setattr__(self, "columns", columns)
        object.__setattr__(self, "page_sizes", sizes)


@dataclass(frozen=True, slots=True)
class EffectiveValue:
    code: str
    label: str
    tone: str
    order: int
    #: False when the tenant switched it off: not offered, but still displayed on
    #: old records and still set by automatic moves.
    offered: bool
    meaning: str | None
    optional: bool
    added: bool = False


@dataclass(frozen=True, slots=True)
class EffectiveColumn:
    key: str
    label: str
    required: bool
    priority: int = 2


@dataclass(frozen=True, slots=True)
class EffectiveColumns:
    columns: tuple[EffectiveColumn, ...]
    sort: str | None
    page_size: int
    direction: str = "asc"


#: The change history looks a word up by this and the code it stored.
AUDIT_WORD: Final = "audit."


def audit_words(names: Mapping[str, str]) -> tuple[LocalizedText, ...]:
    """What the change history calls a module's entries, for its ``words``.
    A name is an action, a record type, or ``<record type>.<field>``."""
    return tuple(
        LocalizedText(f"{AUDIT_WORD}{code.lower()}", text)
        for code, text in names.items()
    )


class WordingRegistry:
    """Every declared word id, value list and column catalogue, with its owner."""

    __slots__ = (
        "_asked",
        "_catalogues",
        "_lists",
        "_statuses",
        "_value_sets",
        "_words",
    )

    def __init__(
        self,
        *,
        words: Mapping[str, tuple[str, LocalizedText]],
        statuses: StatusVocabularyRegistry,
        catalogues: Mapping[str, tuple[str, ColumnCatalogueSpec]],
        lists: Mapping[str, str],
        value_sets: Mapping[str, tuple[str, tuple[str, ...]]] | None = None,
    ) -> None:
        #: ``{set code: (owner module, word ids)}``: the shown words of the values
        #: one filter or one tab bar offers. Two of them may never read the same.
        self._value_sets = dict(value_sets or {})
        self._words = dict(words)
        self._statuses = statuses
        self._catalogues = dict(catalogues)
        self._lists = dict(lists)
        #: Lists whose columns are this request's own (``with_catalogue``).
        self._asked: frozenset[str] = frozenset()

    def with_catalogue(self, catalogue: ColumnCatalogueSpec) -> WordingRegistry:
        """The same registry with one list's columns as they are for this
        request (a list declared from data asks for its fields each time)."""
        owner = self._catalogues[catalogue.code][0]
        labels = {c.label.message_id: (owner, c.label) for c in catalogue.columns}
        copy = WordingRegistry(
            # a field people make brings its own name
            words={**labels, **self._words},
            statuses=self._statuses,
            catalogues={**self._catalogues, catalogue.code: (owner, catalogue)},
            lists=self._lists,
            value_sets=self._value_sets,
        )
        copy._asked = self._asked | {catalogue.code}
        return copy

    @classmethod
    def from_manifests(
        cls,
        manifests: Iterable[AnyManifest],
        *,
        assembly_words: Iterable[LocalizedText] = (),
        assembly_owner: str = "app",
        extra_columns: Mapping[str, Sequence[ColumnSpec]] | None = None,
    ) -> WordingRegistry:
        """Collect EVERY word a module or the app declares, wherever it sits:
        words, status values, columns, page titles, menu labels, settings pages,
        list titles, filters, tabs, actions, figures. A word that is only an
        inline ``LocalizedText`` in one of those is still found here, so nothing
        can hide from a tenant's rename or from the words count.
        ``assembly_words`` are the app-level ones (settings group titles, menu
        areas), owned by ``assembly_owner``."""
        manifests = tuple(manifests)
        statuses = StatusVocabularyRegistry.from_manifests(manifests)
        words: dict[str, tuple[str, LocalizedText]] = {}
        catalogues: dict[str, tuple[str, ColumnCatalogueSpec]] = {}
        lists: dict[str, str] = {}
        value_sets: dict[str, tuple[str, tuple[str, ...]]] = {}

        #: word-set code -> the module that declares it
        sets: dict[str, str] = {}

        # one kernel refusal that several modules' actions give
        from dotmac_kernel.page_addresses import ADDRESS_NOT_SET
        from dotmac_kernel.records import RECORD_TRAIL

        def add_word(owner: str, text: LocalizedText | None) -> None:
            if text is None:
                return
            held = words.get(text.message_id)
            if (
                held is not None
                and held[0] != owner
                and sets.get(held[0]) != owner
                and text is not ADDRESS_NOT_SET
                and text is not RECORD_TRAIL
            ):
                raise WordingError(
                    f"word {text.message_id!r} declared by both {held[0]!r} and "
                    f"{owner!r} — a word has one owner"
                )
            if held is not None and held[1].default != text.default:
                raise WordingError(
                    f"word {text.message_id!r} is declared twice with different "
                    f"defaults ({held[1].default!r} and {text.default!r})"
                )
            words[text.message_id] = (held[0] if held else owner, text)

        taken = {assembly_owner, *(m.name for m in manifests)}
        for manifest in manifests:
            for code, texts in getattr(manifest, "word_sets", ()):
                if code in taken or code in sets:
                    raise WordingError(f"word set {code!r} has two owners")
                sets[code] = manifest.name
                for text in texts:
                    add_word(code, text)
        for text in assembly_words:
            add_word(assembly_owner, text)
        for manifest in manifests:
            owner = manifest.name
            for text in getattr(manifest, "words", ()):
                add_word(owner, text)
            for vocab in getattr(manifest, "status_vocabularies", ()):
                if vocab.code in lists:
                    raise WordingError(f"list {vocab.code!r} has two owners")
                lists[vocab.code] = owner
                for state in vocab.states:
                    add_word(owner, state.label)
            for catalogue in getattr(manifest, "column_catalogues", ()):
                if catalogue.code in catalogues:
                    raise WordingError(f"catalogue {catalogue.code!r} has two owners")
                for column in catalogue.columns:
                    add_word(owner, column.label)
                if more := (extra_columns or {}).get(catalogue.code):
                    # their words are their own module's, added there
                    catalogue = replace(catalogue, columns=(*catalogue.columns, *more))
                catalogues[catalogue.code] = (owner, catalogue)
            for surface in getattr(manifest, "web_surfaces", ()):
                for page in getattr(surface, "pages", ()):
                    add_word(owner, page.title)
                for item in getattr(surface, "navigation", ()):
                    add_word(owner, item.label)
            for page in getattr(manifest, "settings_pages", ()):
                add_word(owner, page.title)
                for sec in getattr(page, "sections", ()):
                    add_word(owner, sec.title)
            for group in getattr(manifest, "settings_groups", ()):
                # one code may be declared by several modules (they must agree on
                # the default); the first one owns the word
                if group.title.message_id not in words:
                    add_word(owner, group.title)
            for spec in getattr(manifest, "lists", ()):
                add_word(owner, spec.title)
                if spec.empty_message is not None:
                    add_word(owner, spec.empty_message)
                for flt in spec.filters:
                    add_word(owner, flt.label)
                    if flt.options is not None and not callable(flt.options):
                        for _, option_label in flt.options:
                            add_word(owner, option_label)
                for tab in spec.tabs:
                    add_word(owner, tab.label)
                for card in spec.cards:
                    add_word(owner, card.label)
                if spec.tabs:
                    value_sets[f"{spec.code}.tabs"] = (
                        owner,
                        tuple(t.label.message_id for t in spec.tabs),
                    )
                for flt in spec.filters:
                    if flt.options is not None and not callable(flt.options):
                        value_sets[f"{spec.code}.filter.{flt.key}"] = (
                            owner,
                            tuple(label.message_id for _, label in flt.options),
                        )
                for action in spec.actions:
                    add_word(owner, action.label)
                    add_word(owner, action.confirm)
                    add_word(owner, action.counted)
                    add_word(owner, action.unavailable)
                    for refusal in action.refusals:
                        add_word(owner, refusal)
                    for fld in action.fields:
                        add_word(owner, fld.label)
                        if not callable(fld.options):
                            for _, option in fld.options:
                                add_word(owner, option)
            for figure in getattr(manifest, "figures", ()):
                add_word(owner, figure.label)
            for record in getattr(manifest, "records", ()):
                add_word(owner, record.name)
                for section in record.sections:
                    add_word(owner, section.label)
            for relation in getattr(manifest, "relations", ()):
                add_word(owner, relation.label)
        return cls(
            words=words,
            statuses=statuses,
            catalogues=catalogues,
            lists=lists,
            value_sets=value_sets,
        )

    def translator(self, words: Mapping[str, str] | None) -> Callable[[str], str]:
        """The lookup a template calls: ``t("ticket.page.title")``. An id nobody
        declared raises, so a misspelt id fails loudly instead of printing blank."""

        def text(message_id: str) -> str:
            return self.word(message_id, words)

        return text

    def list_owner(self, code: str) -> str:
        return self._lists[code]

    def catalogue_owner(self, code: str) -> str:
        return self._catalogues[code][0]

    # -- keys -----------------------------------------------------------------
    def modules(self) -> frozenset[str]:
        return frozenset(owner for owner, _ in self._words.values())

    def word_ids(self, module: str) -> frozenset[str]:
        return frozenset(i for i, (o, _) in self._words.items() if o == module)

    def default_word(self, message_id: str) -> str:
        return self._words[message_id][1].default

    def lists(self) -> frozenset[str]:
        return frozenset(self._lists)

    def catalogues(self) -> frozenset[str]:
        return frozenset(self._catalogues)

    def catalogue_map(self) -> dict[str, tuple[str, ColumnCatalogueSpec]]:
        """``{code: (owner, spec)}`` of every declared column catalogue."""
        return dict(self._catalogues)

    # -- validation -----------------------------------------------------------
    def validate_words(
        self,
        module: str,
        choice: object,
        *,
        added_labels: Mapping[str, Sequence[str]] | None = None,
        shape_only: bool = False,
    ) -> dict[str, str]:
        """``{message id: text}``. Unknown ids, empty and over-long texts, a
        changed ``{placeholder}`` set, and a rename that would give two values of
        one list the same word are refused. ``added_labels`` are the labels a
        tenant added per list (the other half of the collision check).
        ``shape_only`` skips the unknown-id check: the stored-row validator uses
        it so one retired id never drops a tenant's other renames; reads drop
        and report the retired ids (``split_words``)."""
        if not isinstance(choice, Mapping):
            raise WordingError("words must be a mapping of id to text")
        known = self.word_ids(module)
        clean: dict[str, str] = {}
        for message_id, text in choice.items():
            if message_id not in known:
                if shape_only:
                    clean[message_id] = text
                    continue
                raise WordingError(
                    f"{message_id!r} is not a word module {module!r} declares"
                )
            if not isinstance(text, str) or not text.strip():
                raise WordingError(f"the word for {message_id!r} cannot be empty")
            text = " ".join(text.split())
            if len(text) > MAX_WORD_LENGTH or not text.isprintable():
                raise WordingError(f"the word for {message_id!r} is not acceptable")
            default = self._words[message_id][1].default
            if _stray_braces(text):
                raise WordingError(
                    f"the word for {message_id!r} has a stray brace; a placeholder "
                    "is a whole {name}"
                )
            if _placeholders(text) != _placeholders(default):
                raise WordingError(
                    f"the word for {message_id!r} must keep the placeholders "
                    f"{sorted(_placeholders(default))} of {default!r}"
                )
            clean[message_id] = text
        if not shape_only:
            known_clean = {k: v for k, v in clean.items() if k in known}
            for code, owner in self._lists.items():
                if owner != module:
                    continue
                spec = self._statuses.spec_of(code)
                self._refuse_shared_words(
                    spec,
                    [
                        {"code": f"added:{i}", "label": label}
                        for i, label in enumerate((added_labels or {}).get(code, ()))
                    ],
                    known_clean,
                )
        if not shape_only:
            self._refuse_same_word_in_a_value_set(
                module, {k: v for k, v in clean.items() if k in known}
            )
        return clean

    def _same_word_clashes(
        self, module: str, chosen: Mapping[str, str]
    ) -> list[tuple[str, ...]]:
        """The ids, per value set of ``module``, whose shown words read the same."""
        found: list[tuple[str, ...]] = []
        for owner, ids in self._value_sets.values():
            if owner != module:
                continue
            seen: dict[str, list[str]] = {}
            for message_id in ids:
                if message_id not in self._words:
                    continue
                text = chosen.get(message_id, self._words[message_id][1].default)
                seen.setdefault(" ".join(str(text).split()).casefold(), []).append(
                    message_id
                )
            found.extend(tuple(v) for v in seen.values() if len(v) > 1)
        return found

    def _refuse_same_word_in_a_value_set(
        self, module: str, chosen: Mapping[str, str]
    ) -> None:
        clashes = self._same_word_clashes(module, chosen)
        if clashes:
            first = clashes[0]
            text = chosen.get(first[0], self._words[first[0]][1].default)
            raise WordingError(
                f"values of one list would share the word {text!r}; a reader "
                "could not tell them apart",
                ids=[i for group in clashes for i in group],
            )

    def split_words(
        self,
        module: str,
        stored: Mapping[str, Any],
        added_labels: Mapping[str, Sequence[str]] | None = None,
    ) -> tuple[dict[str, str], tuple[str, ...]]:
        """``(words in force, ids dropped)``. Each id is judged alone for being
        known, well formed and keeping its placeholders; then the survivors are
        judged TOGETHER for sharing a word, so a valid chain (A renamed to B while
        B is renamed to C) survives. Only an id that is itself bad, or is part of
        a remaining clash, is dropped; every other rename stays."""
        known = self.word_ids(module)
        kept: dict[str, str] = {}
        dropped: list[str] = []
        for message_id, text in stored.items():
            try:
                if message_id not in known:
                    raise WordingError("retired")
                kept.update(
                    self.validate_words(module, {message_id: text}, shape_only=True)
                )
            except WordingError:
                dropped.append(str(message_id))
        for code, owner in self._lists.items():
            if owner != module:
                continue
            spec = self._statuses.spec_of(code)
            extra = [
                {"code": f"added:{i}", "label": label}
                for i, label in enumerate((added_labels or {}).get(code, ()))
            ]
            while True:
                try:
                    self._refuse_shared_words(spec, extra, kept)
                    break
                except WordingError:
                    clash = [
                        state.label.message_id
                        for state in spec.states
                        if state.label.message_id in kept
                    ]
                    if not clash:
                        break
                    dropped.append(clash[-1])
                    del kept[clash[-1]]
        # values of one filter or tab bar that now read the same: the later renamed
        # word of each clash is dropped, the rest stays
        while True:
            clashes = self._same_word_clashes(module, kept)
            renamed = [i for group in clashes for i in group if i in kept]
            if not renamed:
                break
            dropped.append(renamed[-1])
            del kept[renamed[-1]]
        return kept, tuple(sorted(set(dropped)))

    def split_columns(
        self, list_code: str, stored: Mapping[str, Any]
    ) -> tuple[dict[str, Any], tuple[str, ...]]:
        """``(choice in force, what was dropped)``: a retired column leaves the
        choice (a required one is put back), and an unusable sort or page size
        is dropped; the rest of the choice stays."""
        catalogue = self._catalogues[list_code][1]
        known = {c.key: c for c in catalogue.columns}
        out: dict[str, Any] = {}
        dropped: list[str] = []
        if "columns" in stored:
            columns: list[str] = []
            for key in stored.get("columns") or ():
                if key in known and key not in columns:
                    columns.append(key)
                else:
                    dropped.append(f"column:{key}")
            if columns or not stored.get("columns"):
                out["columns"] = [
                    c.key
                    for c in catalogue.columns
                    if c.required and c.key not in columns
                ] + columns
            # else every chosen column is retired: no choice, so the level
            # below it keeps speaking
        if "sort" in stored:
            sort = stored["sort"]
            if sort is None or (sort in known and known[sort].sortable):
                out["sort"] = sort
            else:
                dropped.append(f"sort:{sort}")
        if "page_size" in stored:
            if stored["page_size"] in catalogue.page_sizes:
                out["page_size"] = stored["page_size"]
            else:
                dropped.append("page_size")
        if "direction" in stored:
            if stored["direction"] in ("asc", "desc"):
                out["direction"] = stored["direction"]
            else:
                dropped.append("direction")
        for key in set(stored) - {"columns", "sort", "page_size", "direction"}:
            dropped.append(f"key:{key}")
        return out, tuple(sorted(dropped))

    def validate_values(
        self,
        list_code: str,
        choice: object,
        *,
        words: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """``{"order": [...], "tone": {...}, "off": [...], "added": [...]}``."""
        if list_code not in self._lists:
            raise WordingError(f"{list_code!r} is not a declared value list")
        spec = self._statuses.spec_of(list_code)
        if not isinstance(choice, Mapping):
            raise WordingError("a value list choice must be a mapping")
        allowed = {"order", "tone", "off", "added"}
        extra = set(choice) - allowed
        if extra:
            raise WordingError(f"unknown keys in value list choice: {sorted(extra)}")
        states = {s.code: s for s in spec.states}
        added = self._validate_added(spec, choice.get("added", ()))
        known = set(states) | {a["code"] for a in added}

        order = list(choice.get("order", ()))
        if len(set(order)) != len(order) or set(order) - known:
            raise WordingError("order repeats a value or names an unknown one")
        tone = dict(choice.get("tone", {}))
        for code, value in tone.items():
            if code not in known:
                raise WordingError(f"tone names unknown value {code!r}")
            if value not in STATUS_TONES:
                raise WordingError(
                    f"tone {value!r} is not one of {sorted(STATUS_TONES)}"
                )
        off = list(choice.get("off", ()))
        for code in off:
            if code not in known:
                raise WordingError(f"off names unknown value {code!r}")
            if code in states and not states[code].optional:
                raise WordingError(f"value {code!r} is not optional and stays on")
            if code == spec.default:
                raise WordingError(
                    f"value {code!r} is the default for new records and stays on"
                )
        self._refuse_shared_words(spec, added, words or {})
        return {"order": order, "tone": tone, "off": sorted(set(off)), "added": added}

    @staticmethod
    def _validate_added(
        spec: StatusVocabularySpec, added: object
    ) -> list[dict[str, Any]]:
        entries = list(added) if isinstance(added, Sequence) else None
        if entries is None:
            raise WordingError("added must be a list")
        if entries and not spec.tenant_may_add:
            raise WordingError(f"values cannot be added to {spec.code!r}")
        declared = {s.code for s in spec.states}
        clean: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, Mapping) or set(entry) - {"code", "label", "tone"}:
                raise WordingError("an added value is {code, label, tone}")
            code, label = entry.get("code"), entry.get("label")
            if not isinstance(code, str) or not _CODE.fullmatch(code):
                raise WordingError("an added value needs a stable code")
            if code in declared or any(c["code"] == code for c in clean):
                raise WordingError(f"value {code!r} already exists")
            if not isinstance(label, str) or not label.strip():
                raise WordingError("an added value needs a word")
            tone = entry.get("tone", "neutral")
            if tone not in STATUS_TONES:
                raise WordingError(
                    f"tone {tone!r} is not one of {sorted(STATUS_TONES)}"
                )
            clean.append({"code": code, "label": " ".join(label.split()), "tone": tone})
        return clean

    @staticmethod
    def _refuse_shared_words(
        spec: StatusVocabularySpec,
        added: Sequence[Mapping[str, Any]],
        words: Mapping[str, str],
    ) -> None:
        seen: dict[str, str] = {}
        labels = [
            (s.code, words.get(s.label.message_id, s.label.default))
            for s in spec.states
        ] + [(a["code"], a["label"]) for a in added]
        for code, label in labels:
            folded = label.casefold()
            if folded in seen:
                raise WordingError(
                    f"values {seen[folded]!r} and {code!r} would share the word "
                    f"{label!r}; a reader could not tell them apart",
                    ids=[
                        s.label.message_id
                        for s in spec.states
                        if s.code in (seen[folded], code)
                    ],
                )
            seen[folded] = code

    def validate_columns(self, list_code: str, choice: object) -> dict[str, Any]:
        """``{"columns": [...], "sort": key|None, "page_size": int}``."""
        if list_code not in self._catalogues:
            raise WordingError(f"{list_code!r} is not a declared column catalogue")
        catalogue = self._catalogues[list_code][1]
        if not isinstance(choice, Mapping):
            raise WordingError("a column choice must be a mapping")
        extra = set(choice) - {"columns", "sort", "page_size", "direction"}
        if extra:
            raise WordingError(f"unknown keys in column choice: {sorted(extra)}")
        known = {c.key: c for c in catalogue.columns}
        columns = list(
            choice.get("columns", [c.key for c in catalogue.columns if c.default])
        )

        def later(key: object) -> bool:
            # A field people make is not known at start, when the stored choice
            # is checked; a request's own registry knows every one and refuses
            # the rest.
            return (
                bool(catalogue.dataset)
                and list_code not in self._asked
                and str(key).startswith("own_")
            )

        if len(set(columns)) != len(columns) or any(
            key not in known and not later(key) for key in columns
        ):
            raise WordingError("columns repeat a column or name an unknown one")
        missing = [
            c.key for c in catalogue.columns if c.required and c.key not in columns
        ]
        if missing:
            raise WordingError(f"required columns cannot be hidden: {missing}")
        sort = choice.get("sort", catalogue.default_sort)
        if sort is not None and sort not in known and not later(sort):
            raise WordingError(f"sort names unknown column {sort!r}")
        if sort is not None and sort in known and not known[sort].sortable:
            raise WordingError(f"column {sort!r} is not sortable")
        size = choice.get("page_size", catalogue.page_size)
        if size not in catalogue.page_sizes:
            raise WordingError(f"page size must be one of {list(catalogue.page_sizes)}")
        direction = choice.get("direction", catalogue.default_direction)
        if direction not in ("asc", "desc"):
            raise WordingError("direction must be asc or desc")
        return {
            "columns": columns,
            "sort": sort,
            "page_size": size,
            "direction": direction,
        }

    def combine_columns(
        self,
        list_code: str,
        tenant_choice: Mapping[str, Any] | None,
        person_choice: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """The catalogue's defaults, then the tenant's choice, then the person's.

        A key the person did not choose keeps the tenant's. A stored choice that
        no longer validates (a column removed from the catalogue) is dropped, so
        a stale row can never break a page. Required columns cannot be hidden,
        so they survive any choice.
        """
        merged: dict[str, Any] = {}
        for choice in (tenant_choice, person_choice):
            if not choice:
                continue
            # A retired column drops only itself. Only what the choice actually
            # says is kept: a person who picked columns keeps the tenant's page
            # size.
            clean, _ = self.split_columns(list_code, choice)
            merged.update(clean)
        return merged

    # -- application ----------------------------------------------------------
    def word(self, message_id: str, words: Mapping[str, str] | None) -> str:
        if words and message_id in words and message_id in self._words:
            return words[message_id]
        return self._words[message_id][1].default

    def effective_values(
        self,
        list_code: str,
        choice: Mapping[str, Any] | None = None,
        words: Mapping[str, str] | None = None,
    ) -> tuple[EffectiveValue, ...]:
        """Every value, tenant's order first; off ones are flagged, never dropped."""
        spec = self._statuses.spec_of(list_code)
        choice = choice or {}
        tone = choice.get("tone", {})
        off = set(choice.get("off", ()))
        added = {a["code"]: a for a in choice.get("added", ())}
        base = [s.code for s in spec.states] + list(added)
        order = [c for c in choice.get("order", ()) if c in base]
        order += [c for c in base if c not in order]
        states = {s.code: s for s in spec.states}
        out: list[EffectiveValue] = []
        for position, code in enumerate(order):
            if code in states:
                state = states[code]
                out.append(
                    EffectiveValue(
                        code,
                        self.word(state.label.message_id, words),
                        tone.get(code, state.tone),
                        position,
                        code not in off,
                        state.meaning,
                        state.optional,
                    )
                )
            else:
                entry = added[code]
                out.append(
                    EffectiveValue(
                        code,
                        entry["label"],
                        tone.get(code, entry["tone"]),
                        position,
                        code not in off,
                        None,
                        True,
                        True,
                    )
                )
        return tuple(out)

    def effective_columns(
        self,
        list_code: str,
        choice: Mapping[str, Any] | None = None,
        words: Mapping[str, str] | None = None,
        *,
        can_see: Callable[[str], bool],
    ) -> EffectiveColumns:
        """The columns to draw. A permission-gated column the person may not see
        never appears, whatever was chosen. ``can_see`` has no default: the caller
        supplies the check, and a missing one is a code error, not "everything"."""
        catalogue = self._catalogues[list_code][1]
        by_key = {c.key: c for c in catalogue.columns}
        choice = choice or {}
        keys = choice.get("columns") or [c.key for c in catalogue.columns if c.default]
        shown = tuple(
            EffectiveColumn(
                k,
                self.word(by_key[k].label.message_id, words),
                by_key[k].required,
                by_key[k].priority,
            )
            for k in keys
            if k in by_key
            and ((permission := by_key[k].permission) is None or can_see(permission))
        )
        sort = choice.get("sort", catalogue.default_sort)
        permitted = {
            c.key
            for c in catalogue.columns
            if c.permission is None or can_see(c.permission)
        }
        sortable = {k for k in permitted if by_key[k].sortable}
        if sort not in sortable:
            # Sorting by a column the viewer may not see would leak its order,
            # chosen or default alike: fall back to one they may.
            sort = catalogue.default_sort
        if sort not in sortable:
            sort = next((c.key for c in catalogue.columns if c.key in sortable), None)
        direction = choice.get("direction", catalogue.default_direction)
        if sort != catalogue.default_sort and "direction" not in choice:
            direction = "asc"  # a first direction belongs to the default sort only
        return EffectiveColumns(
            shown,
            sort,
            choice.get("page_size", catalogue.page_size),
            direction,
        )


# -- setting rows ---------------------------------------------------------------
def words_key(module: str) -> str:
    return f"{module}.words"


def values_key(list_code: str) -> str:
    return f"{list_code}.values"


def columns_key(list_code: str) -> str:
    return f"{list_code}.columns"


def personal_columns_key(list_code: str) -> str:
    return f"{list_code}.columns"


def personal_views_key(list_code: str) -> str:
    return f"{list_code}.views"


def shared_views_key(list_code: str) -> str:
    return f"{list_code}.shared_views"


def _views_check(value: object) -> None:
    """``{"views": [{"name", "query", "role"}]}``: short texts, nothing else."""
    views = value.get("views", []) if isinstance(value, Mapping) else None
    if not isinstance(views, list) or len(views) > 100:
        raise WordingError("saved views are a list")
    for view in views:
        if (
            not isinstance(view, Mapping)
            or set(view) != {"name", "query", "role"}
            or not all(isinstance(said, str) for said in view.values())
            or not 0 < len(view["name"]) <= 60
            or len(view["query"]) > 2000
        ):
            raise WordingError("a saved view is a name, a query and a role")


def register_wording_specs(registry: WordingRegistry) -> None:
    """One json setting row per module's words and per list's values/columns.

    The validator runs on write; a stored row that no longer validates degrades
    to "no choice" on read, like every other setting.
    """

    def spec(
        key: str,
        check: Callable[[object], None],
        description: str,
        read_check: Callable[[object], None] | None = None,
        write_check: Callable[[Any, UUID | None, object], None] | None = None,
    ) -> SettingSpec[dict[str, Any]]:
        return SettingSpec(
            domain=WORDING_DOMAIN,
            key=key,
            description=description,
            value_type=SettingValueType("json"),
            default={},
            validator=check,
            read_validator=read_check,
            write_check=write_check,
        )

    def words_check(module: str) -> Callable[[object], None]:
        def check(value: object) -> None:
            registry.validate_words(module, value)

        return check

    def shape_only(value: object) -> None:
        if not isinstance(value, Mapping):
            raise WordingError("a choice must be a mapping")

    def words_write_check(module: str) -> Callable[[Any, UUID | None, object], None]:
        def check(db: Any, tenant_id: UUID | None, value: object) -> None:
            added = {
                code: [
                    a["label"]
                    for a in _read(db, tenant_id, values_key(code)).get("added", ())
                    if isinstance(a, Mapping) and "label" in a
                ]
                for code in registry.lists()
                if registry.list_owner(code) == module
            }
            registry.validate_words(module, value, added_labels=added)

        return check

    def values_write_check(code: str) -> Callable[[Any, UUID | None, object], None]:
        def check(db: Any, tenant_id: UUID | None, value: object) -> None:
            owner = registry.list_owner(code)
            words, _ = registry.split_words(
                owner, _read(db, tenant_id, words_key(owner))
            )
            registry.validate_values(code, value, words=words)

        return check

    def values_check(code: str) -> Callable[[object], None]:
        def check(value: object) -> None:
            registry.validate_values(code, value)

        return check

    def columns_check(code: str) -> Callable[[object], None]:
        def check(value: object) -> None:
            registry.validate_columns(code, value)

        return check

    specs: list[SettingSpec[Any]] = []
    for module in sorted(registry.modules()):
        specs.append(
            spec(
                words_key(module),
                words_check(module),
                "Words this tenant uses in place of the module's own labels.",
                shape_only,
                words_write_check(module),
            )
        )
    for code in sorted(registry.lists()):
        specs.append(
            spec(
                values_key(code),
                values_check(code),
                "Colour, order and availability of the values in one list.",
                shape_only,
                values_write_check(code),
            )
        )
    for code in sorted(registry.catalogues()):
        specs.append(
            spec(
                columns_key(code),
                columns_check(code),
                "The tenant's columns, first sort and page size for one list.",
                shape_only,
            )
        )
    # A person's own column choice: same shape, own area, never in `wording`.
    for code in sorted(registry.catalogues()):
        specs.append(
            SettingSpec(
                domain=PERSONAL_DOMAIN,
                key=personal_columns_key(code),
                description="One person's own columns, first sort and page size.",
                value_type=SettingValueType("json"),
                default={},
                validator=columns_check(code),
                read_validator=shape_only,
            )
        )
    for code in sorted(registry.catalogues()):
        specs.append(
            spec(
                shared_views_key(code),
                _views_check,
                "Views of one list shared with a role.",
            )
        )
        specs.append(
            SettingSpec(
                domain=PERSONAL_DOMAIN,
                key=personal_views_key(code),
                description="One person's own saved views of one list.",
                value_type=SettingValueType("json"),
                default={},
                validator=_views_check,
            )
        )
    register_specs(specs)


def load_views(
    db: Session, tenant_id: UUID, person_id: UUID, list_code: str
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """The person's own saved views of a list, and the shared ones."""
    own = resolve_value(
        db,
        PERSONAL_DOMAIN,
        personal_views_key(list_code),
        scope=SettingScope.person(tenant_id, person_id),
        default={},
    )
    shared = _read(db, tenant_id, shared_views_key(list_code))
    said = dict(own) if isinstance(own, Mapping) else {}
    return list(said.get("views", [])), list(shared.get("views", []))


def save_views(
    db: Session,
    list_code: str,
    views: list[dict[str, str]],
    *,
    tenant_id: UUID,
    person_id: UUID | None,
) -> None:
    """Store a person's own views, or with no person the shared ones. Whoever
    calls has checked the right to share."""
    value = {"views": views}
    _views_check(value)
    if person_id is None:
        upsert_by_key(
            db,
            WORDING_DOMAIN,
            shared_views_key(list_code),
            value,
            tenant_id=tenant_id,
        )
    else:
        upsert_by_key(
            db,
            PERSONAL_DOMAIN,
            personal_views_key(list_code),
            value,
            scope=SettingScope.person(tenant_id, person_id),
        )


def _read(db: Session, tenant_id: UUID | None, key: str) -> dict[str, Any]:
    value = resolve_value(db, WORDING_DOMAIN, key, tenant_id=tenant_id, default={})
    return dict(value) if isinstance(value, Mapping) else {}


def load_personal_columns_choice(
    db: Session, tenant_id: UUID, person_id: UUID, list_code: str
) -> dict[str, Any]:
    """One person's own column choice. ``person_id`` is the signed-in session's
    person, never a form value; the row is addressed by it and by nothing else."""
    value = resolve_value(
        db,
        PERSONAL_DOMAIN,
        personal_columns_key(list_code),
        scope=SettingScope.person(tenant_id, person_id),
        default={},
    )
    return dict(value) if isinstance(value, Mapping) else {}


def save_personal_columns(
    db: Session,
    registry: WordingRegistry,
    list_code: str,
    *,
    tenant_id: UUID,
    person_id: UUID,
    choice: object,
    changed_by: SettingChangeContext | None = None,
) -> dict[str, Any]:
    """Validate and store one person's column choice at the person scope."""
    checked = registry.validate_columns(list_code, choice)
    # Store only what the person chose, so the rest keeps following the tenant.
    assert isinstance(choice, Mapping)  # validate_columns refused anything else
    clean = {key: checked[key] for key in choice if key in checked}
    upsert_by_key(
        db,
        PERSONAL_DOMAIN,
        personal_columns_key(list_code),
        clean,
        scope=SettingScope.person(tenant_id, person_id),
        changed_by=changed_by,
    )
    return clean


def load_effective_columns(
    db: Session,
    registry: WordingRegistry,
    list_code: str,
    *,
    tenant_id: UUID,
    person_id: UUID | None,
    can_see: Callable[[str], bool],
) -> EffectiveColumns:
    """The columns to draw: catalogue, then the tenant's choice, then the
    person's, filtered by what the viewer may see. Words are the tenant's."""
    owner = registry._catalogues[list_code][0]
    tenant_choice = load_columns_choice(db, tenant_id, list_code)
    person_choice = (
        load_personal_columns_choice(db, tenant_id, person_id, list_code)
        if person_id is not None
        else {}
    )
    merged = registry.combine_columns(list_code, tenant_choice, person_choice)
    return registry.effective_columns(
        list_code, merged, load_words(db, registry, tenant_id, owner), can_see=can_see
    )


def load_words_report(
    db: Session, registry: WordingRegistry, tenant_id: UUID | None, module: str
) -> tuple[dict[str, str], tuple[str, ...]]:
    """``(words in force, retired ids dropped)``. One retired id drops only
    itself; the caller shows the dropped ids to the tenant's admin."""
    return registry.split_words(module, _read(db, tenant_id, words_key(module)))


def load_words(
    db: Session, registry: WordingRegistry, tenant_id: UUID | None, module: str
) -> dict[str, str]:
    return load_words_report(db, registry, tenant_id, module)[0]


def save_words(
    db: Session,
    registry: WordingRegistry,
    module: str,
    *,
    tenant_id: UUID,
    choice: object,
    changed_by: SettingChangeContext | None = None,
) -> dict[str, str]:
    """Validate (strictly, against the lists' added values too) and store."""
    added = {
        code: [
            a["label"] for a in load_values_choice(db, tenant_id, code).get("added", ())
        ]
        for code in registry.lists()
        if registry.list_owner(code) == module
    }
    clean = registry.validate_words(module, choice, added_labels=added)
    upsert_by_key(
        db,
        WORDING_DOMAIN,
        words_key(module),
        clean,
        tenant_id=tenant_id,
        changed_by=changed_by,
    )
    return clean


def save_values(
    db: Session,
    registry: WordingRegistry,
    list_code: str,
    *,
    tenant_id: UUID,
    choice: object,
    changed_by: SettingChangeContext | None = None,
) -> dict[str, Any]:
    """Validate against the words in force (so a new value cannot share a
    renamed word) and store."""
    owner = registry.list_owner(list_code)
    words = load_words(db, registry, tenant_id, owner)
    clean = registry.validate_values(list_code, choice, words=words)
    upsert_by_key(
        db,
        WORDING_DOMAIN,
        values_key(list_code),
        clean,
        tenant_id=tenant_id,
        changed_by=changed_by,
    )
    return clean


def load_values_choice(
    db: Session, tenant_id: UUID | None, list_code: str
) -> dict[str, Any]:
    return _read(db, tenant_id, values_key(list_code))


def load_columns_choice(
    db: Session, tenant_id: UUID | None, list_code: str
) -> dict[str, Any]:
    return _read(db, tenant_id, columns_key(list_code))


__all__ = [
    "AUDIT_WORD",
    "COLUMN_KINDS",
    "COLUMN_PRIORITIES",
    "MAX_WORD_LENGTH",
    "WORDING_DOMAIN",
    "ColumnCatalogueSpec",
    "ColumnSpec",
    "EffectiveColumn",
    "EffectiveColumns",
    "EffectiveValue",
    "WordingError",
    "WordingRegistry",
    "audit_words",
    "columns_key",
    "load_columns_choice",
    "load_effective_columns",
    "load_personal_columns_choice",
    "load_views",
    "personal_columns_key",
    "save_personal_columns",
    "save_views",
    "load_values_choice",
    "load_words",
    "load_words_report",
    "save_values",
    "save_words",
    "register_wording_specs",
    "values_key",
    "words_key",
]
