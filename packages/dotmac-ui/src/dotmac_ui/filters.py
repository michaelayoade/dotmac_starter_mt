"""Declarative filter forms for GET list and report pages.

A page declares *what* can be filtered (``FilterFormDefinition``) and binds the
current request state to it (``bind``).  The template macro
``dotmac_ui/components/filter_form.html`` draws the one ``<form method="get">`` from the
resulting ``FilterFormView``; pages never write filter markup by hand.

Pure: no database, no request object.  Everything fails closed at import or bind
time instead of silently dropping a parameter:

* a control needs a valid key and a combination of options that makes sense;
* with a ``ListDefinition`` every control key must be one of its filterable keys
  (``search`` maps to the list search), checked at construction;
* a current value that is not an offered option is shown as such, never dropped;
* a runtime option set that is missing (or unexpected) raises;
* a ``ListQuery`` filter that has neither a control nor a declared preserved
  value raises, because Apply would otherwise lose it.

Applying always returns to page 1 (no ``page`` is submitted).  Clearing keeps the
sort, page size and the explicitly preserved scope.  The form has an explicit
Apply button; nothing auto-submits.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from urllib.parse import urlencode

from dotmac_ui.entities import EntityLink
from dotmac_ui.lists import ListDefinition, ListQuery

__all__ = [
    "ControlKind",
    "FilterChip",
    "FilterControl",
    "FilterFieldView",
    "FilterFormDefinition",
    "FilterFormView",
    "FilterOption",
    "HtmxTarget",
    "PreservedValue",
    "view_from_query",
    "scoped_search_view",
]

MAX_PRIMARY_CONTROLS = 3
FILTER_LAYOUT_GROUPED = "grouped"
FILTER_LAYOUT_FLAT = "flat"
FILTER_LAYOUTS = (FILTER_LAYOUT_GROUPED, FILTER_LAYOUT_FLAT)
_KEY = re.compile(r"^[a-z][a-z0-9_]*$")
_SELECTOR = re.compile(r"^#[A-Za-z][A-Za-z0-9_-]*$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
# Names the list contract owns; a control may never shadow them.
_RESERVED = frozenset({"sort", "dir", "page", "per_page"})


class ControlKind(StrEnum):
    SEARCH = "search"
    SELECT = "select"
    DATE = "date"
    DATE_RANGE = "date_range"
    CHECKBOX = "checkbox"
    NUMBER = "number"
    TEXT = "text"
    MONTH = "month"
    LOOKUP = "lookup"  # typeahead over a suggestion list (datalist)


_OPTION_KINDS = frozenset({ControlKind.SELECT, ControlKind.LOOKUP})
_PLACEHOLDER_KINDS = frozenset(
    {ControlKind.SEARCH, ControlKind.TEXT, ControlKind.NUMBER, ControlKind.LOOKUP}
)


@dataclass(frozen=True, slots=True)
class FilterOption:
    value: str
    label: str
    parent_value: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value.strip():
            raise ValueError("A filter option needs a non-empty value")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError(f"Filter option {self.value!r} needs a label")


@dataclass(frozen=True, slots=True)
class FilterControl:
    """One declared filter input.

    ``options`` are static; ``runtime_options=True`` says the page supplies them
    at bind time (for example the list of ACS servers).  ``select`` and
    ``lookup`` need one or the other, every other kind takes neither.
    A ``date_range`` owns two request keys: ``key`` (from) and ``end_key`` (to).
    """

    key: str
    label: str
    kind: ControlKind
    options: tuple[FilterOption, ...] = ()
    runtime_options: bool = False
    placeholder: str = ""
    help_text: str = ""
    empty_label: str = "All"
    #: A ``select`` of more choices than are drawn: where words find the others
    #: (the address answers ``?q=`` with ``<option>`` elements).
    search_url: str = ""
    end_key: str | None = None
    from_label: str = "From"
    to_label: str = "To"
    checked_value: str = "true"
    minimum: str | None = None
    maximum: str | None = None
    # An explicit blank can override a nonempty route default.
    retain_empty: bool = False
    input_id: str | None = None
    end_id: str | None = None
    required: bool = False
    allow_blank: bool = True
    max_length: int | None = None
    step: int | None = None
    # Explicit defaults that mean the same as omitting the parameter.
    inactive_values: tuple[str, ...] = ()
    # Stays on the main row of an admin filter bar; the rest go under "More filters".
    primary: bool = False

    def __post_init__(self) -> None:
        if self.primary and self.kind is ControlKind.SEARCH:
            raise ValueError(f"Control {self.key}: search is always primary")
        if self.inactive_values and (
            self.kind not in (ControlKind.SELECT, ControlKind.NUMBER)
            or any(
                not isinstance(item, str) or not item.strip()
                for item in self.inactive_values
            )
            or (
                self.kind is ControlKind.NUMBER
                and any(not _NUMBER.fullmatch(item) for item in self.inactive_values)
            )
            or (
                self.kind is ControlKind.SELECT
                and not self.runtime_options
                and not set(self.inactive_values)
                <= {option.value for option in self.options}
            )
        ):
            raise ValueError(
                "inactive_values must be valid select options or numeric defaults"
            )
        if self.step is not None and (
            self.kind is not ControlKind.NUMBER
            or type(self.step) is not int
            or self.step <= 0
        ):
            raise ValueError("step requires a positive integer and a number control")
        if self.max_length is not None and (
            type(self.max_length) is not int
            or self.max_length <= 0
            or self.kind
            not in (ControlKind.SEARCH, ControlKind.TEXT, ControlKind.LOOKUP)
        ):
            raise ValueError("max_length requires a positive integer and a text field")
        for identifier in (self.input_id, self.end_id):
            if identifier is not None and not _SELECTOR.fullmatch("#" + identifier):
                raise ValueError(f"Invalid filter input id: {identifier!r}")
        if self.end_id is not None and self.kind is not ControlKind.DATE_RANGE:
            raise ValueError("end_id belongs to a date range")
        if not self.allow_blank and (
            self.kind is not ControlKind.SELECT or self.retain_empty
        ):
            raise ValueError(
                "Only a select without retained empty values can omit its blank option"
            )
        if not isinstance(self.kind, ControlKind):
            raise ValueError(f"Control {self.key}: kind must be a ControlKind")
        for key in self.keys:
            if not _KEY.match(key or ""):
                raise ValueError(f"Control key is not a valid parameter name: {key!r}")
            if key in _RESERVED:
                raise ValueError(
                    f"Control key {key!r} is reserved by the list contract"
                )
        if not self.label.strip():
            raise ValueError(f"Control {self.key} needs a label")
        if self.key == "search" and self.kind is not ControlKind.SEARCH:
            raise ValueError("Only a search control can use the key 'search'")
        if (self.kind is ControlKind.DATE_RANGE) != (self.end_key is not None):
            raise ValueError(
                f"Control {self.key}: end_key belongs to date_range controls only"
            )
        if self.end_key is not None and self.end_key == self.key:
            raise ValueError(f"Control {self.key}: range ends must differ")
        takes_options = self.kind in _OPTION_KINDS
        if self.options and self.runtime_options:
            raise ValueError(
                f"Control {self.key}: options are static or runtime-supplied, not both"
            )
        if takes_options and not (self.options or self.runtime_options):
            raise ValueError(f"Control {self.key}: {self.kind.value} needs options")
        if not takes_options and (self.options or self.runtime_options):
            raise ValueError(
                f"Control {self.key}: {self.kind.value} does not take options"
            )
        values = [option.value for option in self.options]
        if len(set(values)) != len(values):
            raise ValueError(f"Control {self.key}: duplicate option values")
        if self.placeholder and self.kind not in _PLACEHOLDER_KINDS:
            raise ValueError(
                f"Control {self.key}: {self.kind.value} has no placeholder"
            )
        if self.kind is ControlKind.CHECKBOX:
            if not self.checked_value.strip():
                raise ValueError(f"Control {self.key}: checked_value is required")
        elif self.checked_value != "true":
            raise ValueError(f"Control {self.key}: checked_value is for checkboxes")
        for bound in (self.minimum, self.maximum):
            if bound is None:
                continue
            if self.kind in (ControlKind.DATE, ControlKind.DATE_RANGE):
                if date.fromisoformat(bound).isoformat() != bound:
                    raise ValueError(f"Control {self.key}: expected a YYYY-MM-DD bound")
            elif self.kind is not ControlKind.NUMBER or not _NUMBER.match(bound):
                raise ValueError(f"Control {self.key}: invalid numeric bound {bound!r}")

    @property
    def keys(self) -> tuple[str, ...]:
        return (self.key,) if self.end_key is None else (self.key, self.end_key)


@dataclass(frozen=True, slots=True)
class HtmxTarget:
    """Progressive enhancement: submit with htmx, push the URL, swap one region.

    The form keeps ``method="get"`` and ``action``, so without JavaScript it is
    an ordinary page load.  ``select`` picks the region out of a full-page
    response (the page route is reused; no fragment route is needed).
    """

    target: str
    select: str | None = None
    # A fragment endpoint may differ from the full-page GET fallback.
    get_url: str | None = None
    push_url: bool = True
    outer: bool = False
    # Auto-submit is scoped to controls inside this form, including a typeahead.
    submit_on_change: bool = False
    indicator: str | None = None
    live_links: bool = False
    sync: str | None = None

    def __post_init__(self) -> None:
        if self.sync not in (None, "this:replace"):
            raise ValueError("Only a local replacement request is supported")
        if self.live_links and self.get_url:
            raise ValueError("Live filter links require a shared page and fragment URL")
        if self.get_url is not None and (
            not self.get_url.startswith("/")
            or self.get_url.startswith("//")
            or "\\" in self.get_url
            or any(ord(char) < 32 for char in self.get_url)
        ):
            raise ValueError("A filter fragment URL must be a local path")
        for selector in (self.target, self.select, self.indicator):
            if selector is not None and not _SELECTOR.match(selector):
                raise ValueError(f"htmx selector must be a simple #id: {selector!r}")


@dataclass(frozen=True, slots=True)
class PreservedValue:
    """A value carried through Apply, chip removal and pagination.

    Set render_input=False for a custom control whose input is rendered by
    the caller. Set retain_on_clear=False for a removable advanced filter.
    """

    name: str
    value: str
    render_input: bool = True
    retain_on_clear: bool = True

    def __post_init__(self) -> None:
        if not _KEY.match(self.name) or self.name in _RESERVED:
            raise ValueError(f"Preserved name is not valid: {self.name!r}")


@dataclass(frozen=True, slots=True)
class FilterFieldView:
    """One ready-to-draw field."""

    key: str
    kind: str
    label: str
    input_id: str
    value: str
    options: tuple[FilterOption, ...] = ()
    placeholder: str = ""
    help_text: str = ""
    help_id: str = ""
    empty_label: str = ""
    search_url: str = ""
    checked: bool = False
    checked_value: str = "true"
    end_key: str | None = None
    end_value: str = ""
    end_id: str = ""
    from_label: str = ""
    to_label: str = ""
    minimum: str | None = None
    maximum: str | None = None
    datalist_id: str = ""
    # The current value is not one of the offered options (shown, never dropped).
    unknown: bool = False
    required: bool = False
    allow_blank: bool = True
    max_length: int | None = None
    step: int | None = None
    # On the main row of an admin filter bar (see FilterFormView.grouped).
    primary: bool = True


@dataclass(frozen=True, slots=True)
class FilterChip:
    key: str
    label: str
    value_label: str
    remove_url: str
    #: A resolved entity the chip names; drawn as the shared entity link.
    link: EntityLink | None = None


@dataclass(frozen=True, slots=True)
class FilterFormView:
    key: str
    action: str
    form_id: str
    fields: tuple[FilterFieldView, ...]
    state: tuple[tuple[str, str], ...]
    preserved: tuple[PreservedValue, ...]
    chips: tuple[FilterChip, ...]
    clear_url: str
    pagination_params: str = ""
    htmx: HtmxTarget | None = None
    apply_label: str = "Apply filters"
    clear_label: str = "Clear filters"
    page_sizes: tuple[int, ...] = ()
    page_size_input_id: str | None = None
    aria_label: str = ""
    role: str = ""
    table_filter_key: str = ""
    date_preset: str = ""
    submit_on_change: bool = False
    # Active filters that sit under "More filters".
    more_active: int = 0
    # "grouped" keeps search, primary controls and Apply on one row; "flat" is one
    # plain form. Set on the definition.
    layout: str = "flat"

    @property
    def grouped(self) -> bool:
        """The grouped layout keeps search, primary controls and Apply on one row.

        The flat layout is one plain form. A date preset keeps its range beside it.
        """
        return (
            self.layout == FILTER_LAYOUT_GROUPED
            and not self.date_preset
            and any(not field.primary for field in self.fields)
        )

    @property
    def active_count(self) -> int:
        """Active filters other than the search (the Filters button count)."""
        search = {f.key for f in self.fields if f.kind == "search"}
        return sum(1 for chip in self.chips if chip.key not in search)

    @property
    def has_active(self) -> bool:
        return bool(self.chips) or any(
            item.value and not item.retain_on_clear for item in self.preserved
        )


@dataclass(frozen=True, slots=True)
class _Active:
    key: str
    label: str
    value: str
    shown: str


def _clean(value: object | None) -> str:
    if isinstance(value, bool):
        return "true" if value else ""
    return str(value).strip() if value is not None else ""


def _url(action: str, params: Iterable[tuple[str, str]]) -> str:
    query = urlencode(list(params))
    return f"{action}?{query}" if query else action


@dataclass(frozen=True, slots=True)
class FilterFormDefinition:
    """What one page can filter by.

    ``carry_state=False`` is for a page whose route does not read the list's
    ``sort`` / ``dir`` / ``per_page`` names; the form then submits only its own
    controls and preserved scope.
    """

    key: str
    controls: tuple[FilterControl, ...]
    list: ListDefinition | None = None
    carry_state: bool = True
    htmx: HtmxTarget | None = None
    form_id: str = ""
    apply_label: str = "Apply filters"
    clear_label: str = "Clear filters"
    # List filters this form deliberately does not offer: Apply drops them. Named
    # so the omission is visible (for example a status that does not apply to a
    # lifecycle), instead of a filter vanishing unnoticed.
    dropped_keys: tuple[str, ...] = ()
    # A preset with mandatory start/end dates is one removable selection.
    remove_together: tuple[tuple[str, ...], ...] = ()
    page_size_input_id: str | None = None
    aria_label: str = ""
    role: str = ""
    table_filter_key: str = ""
    date_preset: str = ""
    submit_on_change: bool = False
    # Staff pages use the grouped bar; portal definitions state "flat".
    layout: str = FILTER_LAYOUT_GROUPED

    def __post_init__(self) -> None:
        if self.layout not in FILTER_LAYOUTS:
            raise ValueError(f"Filter form {self.key}: unknown layout {self.layout!r}")
        if (
            sum(c.primary for c in self.controls if c.kind is not ControlKind.SEARCH)
            > MAX_PRIMARY_CONTROLS
        ):
            raise ValueError(
                f"Filter form {self.key}: at most "
                f"{MAX_PRIMARY_CONTROLS} primary controls"
            )
        if not _KEY.match(self.key or ""):
            raise ValueError(f"Filter form key is not valid: {self.key!r}")
        if self.table_filter_key and not _KEY.fullmatch(self.table_filter_key):
            raise ValueError("Invalid table filter key")
        if self.date_preset:
            periods = [
                field
                for field in self.controls
                if field.key == self.date_preset and field.kind is ControlKind.SELECT
            ]
            ranges = [
                field for field in self.controls if field.kind is ControlKind.DATE_RANGE
            ]
            if (
                len(periods) != 1
                or not any(o.value == "custom" for o in periods[0].options)
                or len(ranges) != 1
            ):
                raise ValueError(
                    "A date preset requires a custom choice and one date range"
                )
            if not any(
                {self.date_preset, *ranges[0].keys} <= set(group)
                for group in self.remove_together
            ):
                raise ValueError("Custom dates must clear together with their preset")
        if self.role not in ("", "search"):
            raise ValueError("Only the search role is supported on filter forms")
        if self.submit_on_change and self.htmx:
            raise ValueError("Use HtmxTarget.submit_on_change for HTMX forms")
        if not self.controls:
            raise ValueError(f"Filter form {self.key} needs at least one control")
        if self.form_id and not _SELECTOR.match("#" + self.form_id):
            raise ValueError(f"Filter form id is not valid: {self.form_id!r}")
        if self.page_size_input_id is not None and not _SELECTOR.fullmatch(
            "#" + self.page_size_input_id
        ):
            raise ValueError("Invalid page size input id")
        identifiers = [
            identifier
            for identifier in (self.form_id, self.page_size_input_id)
            if identifier
        ]
        for control in self.controls:
            base = f"ff-{self.key}-{control.key}"
            identifiers.append(control.input_id or base)
            if control.end_key:
                identifiers.append(control.end_id or f"{base}-to")
            if control.help_text:
                identifiers.append(f"{base}-help")
            if control.kind is ControlKind.LOOKUP:
                identifiers.append(f"{base}-list")
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Duplicate filter input id")
        for group in self.remove_together:
            if len(set(group)) < 2 or not set(group) <= set(self.control_keys):
                raise ValueError("Grouped removal requires declared control keys")
        seen: set[str] = set()
        for control in self.controls:
            for key in control.keys:
                if key in seen:
                    raise ValueError(f"Filter form {self.key}: duplicate key {key!r}")
                seen.add(key)
        if self.dropped_keys and self.list is None:
            raise ValueError(f"Filter form {self.key}: dropped_keys need a list")
        if self.list is not None:
            filterable = set(self.list.filterable_keys)
            bad_dropped = set(self.dropped_keys) - filterable
            if bad_dropped:
                raise ValueError(
                    f"Filter form {self.key}: dropped keys are not filterable: "
                    f"{', '.join(sorted(bad_dropped))}"
                )
            if set(self.dropped_keys) & set(self.control_keys):
                raise ValueError(
                    f"Filter form {self.key}: a key cannot be a control and dropped"
                )
            for control in self.controls:
                if control.kind is ControlKind.SEARCH:
                    if control.key != "search":
                        raise ValueError("ListQuery requires the search key 'search'")
                    if not self.list.searchable_keys:
                        raise ValueError(
                            f"Filter form {self.key}: list {self.list.key} "
                            "has no search"
                        )
                    continue
                for key in control.keys:
                    if key not in filterable:
                        raise ValueError(
                            f"Filter form {self.key}: {key!r} is not a filterable "
                            f"key of list {self.list.key}"
                        )

    @property
    def control_keys(self) -> tuple[str, ...]:
        return tuple(key for control in self.controls for key in control.keys)

    @property
    def primary_keys(self) -> frozenset[str]:
        """Controls kept on the main row: search, required, and at most three more.

        A definition that marks none keeps its first three plain controls (not
        checkboxes or date ranges) there. Up to three controls need no grouping.
        """
        others = [c for c in self.controls if c.kind is not ControlKind.SEARCH]
        if len(others) <= MAX_PRIMARY_CONTROLS:
            chosen = others
        else:
            chosen = [c for c in others if c.primary] or [
                c
                for c in others
                if c.kind not in (ControlKind.CHECKBOX, ControlKind.DATE_RANGE)
            ][:MAX_PRIMARY_CONTROLS]
        keep = {c.key for c in self.controls if c.kind is ControlKind.SEARCH}
        keep |= {c.key for c in chosen} | {c.key for c in others if c.required}
        return frozenset(keep)

    def bind(
        self,
        *,
        base_url: str,
        query: ListQuery | None = None,
        page_size: int | None = None,
        page_sizes: tuple[int, ...] = (),
        values: Mapping[str, object | None] | None = None,
        runtime_options: Mapping[str, Iterable[FilterOption]] | None = None,
        preserved: Iterable[PreservedValue] | Mapping[str, str] = (),
        preserved_links: Mapping[str, EntityLink] | None = None,
    ) -> FilterFormView:
        """Bind current request state; return the view the macro draws.

        ``preserved_links`` names a preserved value by the entity it stands for: it
        is then an active, removable filter drawn with the shared entity link, and
        Clear drops it. Only pass links the viewer may see."""

        if not base_url.startswith("/"):
            raise ValueError("Filter form base URL must be application-relative")
        if (query is None) == (values is None):
            raise ValueError("Bind exactly one of query or values")
        if query is not None and self.list is None:
            raise ValueError(f"Filter form {self.key} has no list definition")
        if query is not None and self.list is not None:
            if query.definition.key != self.list.key:
                raise ValueError(
                    f"Query is for list {query.definition.key}, not {self.list.key}"
                )

        keeps = self._preserved(preserved)
        if query is not None:
            # Page state the list declares (view, columns, selection) travels with every
            # link and with Apply, so no control can drop it.
            have = {item.name for item in keeps}
            keeps = keeps + tuple(
                PreservedValue(name, value)
                for name, value in query.extras
                if name not in have
            )
        kept_names = {item.name for item in keeps}
        clash = kept_names & set(self.control_keys)
        if clash:
            raise ValueError(
                f"Preserved values collide with controls: {', '.join(sorted(clash))}"
            )
        if query is not None:
            uncovered = (
                {key for key, _ in query.filters}
                - set(self.control_keys)
                - set(self.dropped_keys)
                - kept_names
            )
            if uncovered:
                raise ValueError(
                    f"Filters with no control or preserved value would be lost on "
                    f"Apply: {', '.join(sorted(uncovered))}"
                )

        supplied = self._runtime(runtime_options)
        current = self._current(query, values)

        fields: list[FilterFieldView] = []
        active: list[_Active] = []
        main_row = self.primary_keys
        hidden_keys: set[str] = set()
        for control in self.controls:
            options = control.options or supplied.get(control.key, ())
            field = self._field(control, current, options)
            if control.key not in main_row:
                field = replace(field, primary=False)
                hidden_keys.update(control.keys)
            fields.append(field)
            active.extend(self._active(control, field))

        state: tuple[tuple[str, str], ...] = ()
        if page_size is not None:
            if query is not None or not self.carry_state:
                raise ValueError("page_size requires values and carry_state=True")
            if (
                isinstance(page_size, bool)
                or not isinstance(page_size, int)
                or page_size < 1
            ):
                raise ValueError("page_size must be a positive integer")
            state = (("per_page", str(page_size)),)
        elif query is not None and self.carry_state:
            state = (
                ("sort", query.sort_by),
                ("dir", query.sort_dir),
                ("per_page", str(query.per_page)),
            )
        if page_sizes:
            current_size = (
                query.per_page if query is not None and self.carry_state else page_size
            )
            if current_size is None or any(
                type(size) is not int or size < 1 for size in page_sizes
            ):
                raise ValueError(
                    "page_sizes requires a current page_size and positive sizes"
                )
            page_sizes = tuple(sorted({*page_sizes, current_size}))
        # Links (chips, clear) land on page 1 of the list; plain pages have no page.
        link_state = state + (
            (("page", "1"),) if query is not None and self.carry_state else ()
        )
        scope = tuple((item.name, item.value) for item in keeps)
        linked = {
            n: ent for n, ent in (preserved_links or {}).items() if n in kept_names
        }

        def link(skip: str | None) -> str:
            params = [(n, v) for n, v in scope if n != skip] + list(link_state)
            removed = next((g for g in self.remove_together if skip in g), (skip,))
            params += [(a.key, a.value) for a in active if a.key not in removed]
            return _url(base_url, params)

        chips = tuple(FilterChip(a.key, a.label, a.shown, link(a.key)) for a in active)
        labels = {f.key: f.label for f in self.list.fields} if self.list else {}
        chips += tuple(
            FilterChip(
                name,
                labels.get(name, name.replace("_", " ").title()),
                entity.label,
                link(name),
                entity,
            )
            for name, entity in linked.items()
            if any(i.name == name and i.value for i in keeps)
        )
        clear_params = (
            tuple(
                (item.name, item.value)
                for item in keeps
                if item.retain_on_clear and item.name not in linked
            )
            + link_state
        )
        # The pagination macro owns page and per_page. Encode the rest once.
        paging = urlencode(
            [
                *scope,
                *((k, v) for k, v in state if k != "per_page"),
                *((a.key, a.value) for a in active),
            ]
        )
        return FilterFormView(
            key=self.key,
            action=base_url,
            form_id=self.form_id,
            aria_label=self.aria_label,
            role=self.role,
            table_filter_key=self.table_filter_key,
            date_preset=self.date_preset,
            submit_on_change=self.submit_on_change,
            layout=self.layout,
            fields=tuple(fields),
            state=state,
            preserved=keeps,
            chips=chips,
            clear_url=_url(base_url, clear_params),
            page_sizes=page_sizes,
            page_size_input_id=self.page_size_input_id,
            pagination_params=f"&{paging}" if paging else "",
            htmx=self.htmx,
            apply_label=self.apply_label,
            clear_label=self.clear_label,
            more_active=sum(1 for a in active if a.key in hidden_keys),
        )

    # -- helpers ---------------------------------------------------------

    @staticmethod
    def _preserved(
        preserved: Iterable[PreservedValue] | Mapping[str, str],
    ) -> tuple[PreservedValue, ...]:
        if isinstance(preserved, Mapping):
            items = tuple(PreservedValue(n, _clean(v)) for n, v in preserved.items())
        else:
            items = tuple(preserved)
        names = [item.name for item in items]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate preserved values")
        return items

    def _runtime(
        self, runtime_options: Mapping[str, Iterable[FilterOption]] | None
    ) -> dict[str, tuple[FilterOption, ...]]:
        given = {k: tuple(v) for k, v in (runtime_options or {}).items()}
        wanted = {c.key for c in self.controls if c.runtime_options}
        missing = wanted - set(given)
        if missing:
            raise ValueError(
                f"Runtime options missing for: {', '.join(sorted(missing))}"
            )
        extra = set(given) - wanted
        if extra:
            raise ValueError(
                f"Runtime options for controls that do not take them: "
                f"{', '.join(sorted(extra))}"
            )
        for key, options in given.items():
            values = [o.value for o in options]
            if len(set(values)) != len(values):
                raise ValueError(f"Runtime options for {key} repeat a value")
        return given

    def _current(
        self,
        query: ListQuery | None,
        values: Mapping[str, object | None] | None,
    ) -> dict[str, str]:
        if query is not None:
            current = dict(query.filters)
            current["search"] = query.search or ""
            return current
        return {key: _clean(value) for key, value in (values or {}).items()}

    def _field(
        self,
        control: FilterControl,
        current: Mapping[str, str],
        options: tuple[FilterOption, ...],
    ) -> FilterFieldView:
        value = _clean(current.get(control.key))
        base = f"ff-{self.key}-{control.key}"
        known = {option.value for option in options}
        shown = options
        if control.kind is ControlKind.SELECT and value and value not in known:
            # Never silently drop what the URL asked for.
            shown = (*options, FilterOption(value, f"{value} (not in list)"))
        return FilterFieldView(
            key=control.key,
            kind=control.kind.value,
            label=control.label,
            input_id=control.input_id or base,
            required=control.required,
            allow_blank=control.allow_blank,
            value=value,
            options=shown,
            placeholder=control.placeholder,
            max_length=control.max_length,
            step=control.step,
            help_text=control.help_text,
            help_id=f"{base}-help" if control.help_text else "",
            empty_label=control.empty_label,
            search_url=control.search_url,
            checked=control.kind is ControlKind.CHECKBOX
            and value == control.checked_value,
            checked_value=control.checked_value,
            end_key=control.end_key,
            end_value=_clean(current.get(control.end_key)) if control.end_key else "",
            end_id=control.end_id or (f"{base}-to" if control.end_key else ""),
            from_label=control.from_label,
            to_label=control.to_label,
            minimum=control.minimum,
            maximum=control.maximum,
            datalist_id=f"{base}-list" if control.kind is ControlKind.LOOKUP else "",
            unknown=shown is not options,
        )

    @staticmethod
    def _active(control: FilterControl, field: FilterFieldView) -> Sequence[_Active]:
        out: list[_Active] = []
        if control.kind is ControlKind.DATE_RANGE:
            if field.value:
                out.append(
                    _Active(
                        control.key,
                        f"{control.label} {control.from_label.lower()}",
                        field.value,
                        field.value,
                    )
                )
            if field.end_key and field.end_value:
                out.append(
                    _Active(
                        field.end_key,
                        f"{control.label} {control.to_label.lower()}",
                        field.end_value,
                        field.end_value,
                    )
                )
            return out
        if not field.value:
            if control.kind is ControlKind.SELECT and control.retain_empty:
                out.append(_Active(control.key, control.label, "", control.empty_label))
            return out
        if field.value in control.inactive_values and not field.unknown:
            return out
        shown = field.value
        if control.kind is ControlKind.SELECT and not field.unknown:
            shown = next(
                (o.label for o in field.options if o.value == field.value),
                field.value,
            )
        elif control.kind is ControlKind.CHECKBOX and field.checked:
            shown = "Yes"
        out.append(_Active(control.key, control.label, field.value, shown))
        return out


def scoped_search_view(
    *, action: str, key: str, label: str, search: str, scope: Mapping[str, str]
) -> FilterFormView:
    """Bind a caller-drawn search field on a page with multiple independent lists."""
    if not action.startswith("/") or action.startswith("//") or not _KEY.fullmatch(key):
        raise ValueError("Invalid search form action or key")
    if key in scope:
        raise ValueError("Search field collides with the preserved scope")
    preserved = tuple(PreservedValue(k, v) for k, v in scope.items())
    clear = _url(action, scope.items())
    search = search.strip()
    active = [(key, search)] if search else []
    paging = urlencode([*scope.items(), *active])
    return FilterFormView(
        key=key,
        form_id=f"filter-{key}",
        action=action,
        fields=(),
        state=(),
        preserved=preserved,
        chips=(FilterChip(key, label, search, clear),) if search else (),
        clear_url=clear,
        pagination_params=f"&{paging}" if paging else "",
        apply_label="Search",
        clear_label="Clear search",
    )


def view_from_query(
    query: ListQuery,
    base_url: str,
    *,
    value_labels: Mapping[str, Mapping[str, str]] | None = None,
    htmx: HtmxTarget | None = None,
    apply_label: str = "Apply filters",
    clear_label: str = "Clear filters",
) -> FilterFormView:
    """A view with no declared fields, for ``filter_bar``'s caller-block mode.

    The caller draws its own inputs inside the one form; the chips, the hidden
    list state, Apply and Clear still come from the same code as a declared form.
    """

    if not base_url.startswith("/"):
        raise ValueError("Filter form base URL must be application-relative")
    labels = {f.key: f.label for f in query.definition.fields}
    state = (
        ("sort", query.sort_by),
        ("dir", query.sort_dir),
        ("per_page", str(query.per_page)),
    )
    link_state = (*state, ("page", "1"))
    active: list[_Active] = []
    if query.search:
        active.append(_Active("search", "Search", query.search, query.search))
    for key, raw in query.filters:
        shown = (value_labels or {}).get(key, {}).get(raw, raw)
        label = labels.get(key) or key.replace("_", " ").capitalize()
        active.append(_Active(key, label, raw, shown))
    chips = tuple(
        FilterChip(
            a.key,
            a.label,
            a.shown,
            _url(
                base_url,
                list(link_state) + [(o.key, o.value) for o in active if o.key != a.key],
            ),
        )
        for a in active
    )
    return FilterFormView(
        key=query.definition.key,
        action=base_url,
        form_id="",
        fields=(),
        state=state,
        preserved=(),
        chips=chips,
        clear_url=_url(base_url, link_state),
        htmx=htmx,
        apply_label=apply_label,
        clear_label=clear_label,
    )


def options_from(pairs: Sequence[tuple[object, object]]) -> tuple[FilterOption, ...]:
    """Build options from ``(value, label)`` pairs, e.g. database rows."""

    return tuple(FilterOption(str(value), str(label)) for value, label in pairs)
