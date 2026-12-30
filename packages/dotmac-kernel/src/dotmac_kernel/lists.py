"""One declaration per list: ``ListSpec`` and the parts it is made of.

A module declares each list ONCE, in kernel types. ``dotmac-ui`` only draws: it
reads the declaration by shape and imports nothing from here, so the field names
below are the contract the drawing parts depend on (``code``, ``label``,
``tone``, ``confirm``, ``bulk``, ``fields``; a field has ``name``, ``label``,
``kind``, ``required``, ``options``). The kernel never imports a module.

====================  =========================================================
Declared              Holds
====================  =========================================================
``ListSpec``          code, title, route, read permission, columns (a catalogue
                      code), filters, tabs, actions, export permission, one
                      reader
``TabSpec``           a label and a set of filters, with a true count
``ActionSpec``        one action: drawn as the button, the row-menu item, the
                      bulk item, and (with ``fields``) its form, from this one
                      declaration. ``on="list"`` creates ("New customer")
``FigureSpec``        a number that is a list plus filters (OPTIONAL: a list or a
                      module with none is complete)
====================  =========================================================

**One reader, one filter.** The module supplies ``page(query)`` and
``count(query)``, both built from the same conditions. The table, tabs, figures,
export and "select all matching" all go through it, so they cannot disagree
unless the data changes in between. ``ids`` and ``rows`` are the same
conditions asked for the whole matching set.

**Who decides what shows**: the module's catalogue, then the tenant's choice,
then the person's (``dotmac_kernel.wording.load_effective_columns``). A column
the viewer may not see is never read from the reader's rows into the response,
whatever was chosen.

**Start-up checks** (``validate_lists``): the app does not start if a list names
an unknown column catalogue, filter, permission, route or action, has no default
sort, repeats a code, or has a bulk action without a confirmation; or if a figure
names an unknown list, filter or permission.

**The command context.** Every command is ``(ctx, record_id, values,
expected_version)`` with the same ``ListContext`` a reader gets (session, tenant,
person, permissions, now, the submission's one-time key), so it re-checks its own
permissions; there is no ambient session. ``clean_action_values`` checks a form's
fields (kinds ``text textarea select checkbox date number email record``; rules
``max_length``, ``min_value``, ``max_value``) and refuses with ``FieldErrors``
carrying what was typed. ``dotmac_kernel.records`` holds the record, relation and
reference declarations; ``dotmac_kernel.list_action.run_action`` runs one action.

Also stops the start: a red (``negative``) action without a ``confirm``, a list
column of kind ``note`` (long text belongs to a record's facts).

Pure declarations and checks: no ORM, no templating, no module import.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from enum import Enum, StrEnum
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, runtime_checkable
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.audit_columns import holds_secret
from dotmac_kernel.datasets import MOST_IDS, NONE_VALUE, STAFF, Viewer
from dotmac_kernel.display import moment_of
from dotmac_kernel.field_values import Formats, ValueRefused, read_value
from dotmac_kernel.semantic_encoding import canonical_decimal
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.status_vocabulary import STATUS_TONES
from dotmac_kernel.web_surfaces import LocalizedText

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from dotmac_kernel.modules import AnyManifest
    from dotmac_kernel.permissions import PermissionCatalogue
    from dotmac_kernel.wording import ColumnCatalogueSpec

_CODE = re.compile(r"^[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*$")
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

#: How an action's form field is drawn. A closed set, read by the drawing part.
FIELD_KINDS: Final[tuple[str, ...]] = (
    "text",
    "textarea",
    "select",
    "checkbox",
    "date",
    "datetime",
    "number",
    "email",
    "file",
    "record",
    "password",  # typed, never shown back
)
#: Where an action lives: on one record, or on the list (it creates).
ACTION_PLACES: Final[tuple[str, ...]] = ("record", "list")
#: ``count`` reads a list's total; ``amount`` totals one column per currency.
FIGURE_KINDS: Final[tuple[str, ...]] = ("count", "amount")


@dataclass(frozen=True, slots=True)
class FigureLevel:
    """A heading figures are grouped under on the home. The tenant renames,
    reorders or hides it; a level with nothing to show is absent."""

    key: str
    label: LocalizedText
    order: int = 0

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.key):
            raise ListSpecError(f"figure level key is not stable: {self.key!r}")


#: The default levels, in order. Kernel-owned words; an app may declare its own
#: (``ProductAssemblySpec.figure_levels``) and must keep every level its installed
#: modules use.
DEFAULT_FIGURE_LEVELS: Final[tuple[FigureLevel, ...]] = (
    FigureLevel(
        "attention", LocalizedText("lists.level.attention", "Needs attention"), 10
    ),
    FigureLevel("work", LocalizedText("lists.level.work", "My work"), 20),
    FigureLevel(
        "performance", LocalizedText("lists.level.performance", "Performance"), 30
    ),
)


class ListSpecError(ValueError):
    """A list declaration is incoherent."""


class ActionRefused(Exception):
    """A command refuses one record; the reason is shown, the others still run.

    ``reason`` is a declared word (``LocalizedText``) or a code. For an action
    with a kind only a declared word reaches the person."""

    def __init__(self, reason: str | LocalizedText) -> None:
        self.word = reason if isinstance(reason, LocalizedText) else None
        self.reason = (
            reason.message_id if isinstance(reason, LocalizedText) else str(reason)
        )
        super().__init__(self.reason)


class SaidRefusal(ActionRefused):
    """A refusal in the owner's own sentence, which no list of words holds."""

    def __init__(self, sentence: str) -> None:
        super().__init__(LocalizedText("lists.refused.said", sentence))


class RecordChanged(Exception):
    """The record changed since it was read (a stale version); shown as such."""


#: A right, or several that are ALL needed.
Rights = str | tuple[str, ...]


def rights_of(permission: Rights) -> tuple[str, ...]:
    codes = (permission,) if isinstance(permission, str) else tuple(permission)
    if not codes or not all(isinstance(c, str) and c for c in codes):
        raise ListSpecError(f"not a right or rights: {permission!r}")
    return codes


@dataclass(frozen=True, slots=True)
class ListContext:
    """Who is asking, for which tenant, on which session. The first argument of
    every ``ListReader`` method; there is no ambient session or context variable.

    ``db`` is the request's tenant-scoped session (the row-level rule applies to
    it). ``actor`` is the signed-in person; any narrower scope (a reseller, a
    site) is read from the actor by the module's service, as it is today, and a
    reader never accepts a scope from the address. ``permissions`` are the codes
    the actor holds.
    """

    db: Session
    tenant_id: UUID
    actor: Any
    #: The signed-in person's id as text. The only identity bulk tokens are tied
    #: to; nothing else is accepted as "who is asking".
    actor_id: str
    now: datetime
    permissions: frozenset[str] = frozenset()
    #: The one-time key of the submission a command runs for (``run_action``
    #: and the bulk runner set it; a reader never needs it). Empty outside one.
    key: str = ""
    #: Who is asking (``STAFF``, a portal's customers). Said by every caller:
    #: there is no default to forget.
    audience: str = field(kw_only=True)

    def can(self, permission: Rights) -> bool:
        """Whether the person holds it; several rights mean all of them."""
        return all(code in self.permissions for code in rights_of(permission))


#: The one context every loader, reader and command receives. A command is
#: given the same object a reader is, never a bare session and actor.
ActionContext = ListContext


@runtime_checkable
class ListReader(Protocol):
    """What a module supplies to read its list. All five are built from the same
    conditions, so the screen, tabs, figures, export and "select all matching"
    cannot disagree. ``query`` is whatever shape the module's list uses. Each
    returns only what the context's tenant and permissions allow."""

    def page(self, ctx: ListContext, query: Any) -> Sequence[Mapping[str, Any]]:
        """One page of rows, in the query's sort."""
        ...

    def count(self, ctx: ListContext, query: Any) -> int:
        """How many rows match, ignoring paging."""
        ...

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        """The rows for these ids that the viewer's tenant and permissions
        allow; an id that does not exist, or is not theirs, is absent."""
        ...

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        """The ids of matching rows in id order, at most ``limit`` (so a caller
        can tell "at the cap" from "fewer")."""
        ...

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[Mapping[str, Any]]:
        """Matching rows, ignoring paging, at most ``limit`` (export reads
        ``limit + 1`` to learn whether it is over)."""
        ...


@runtime_checkable
class TotalsReader(Protocol):
    """Optional: a reader that can total one column. Required by any list that an
    ``amount`` figure names. Never one sum across currencies."""

    def total(self, ctx: ListContext, query: Any, column: str) -> Mapping[str, Decimal]:
        """``{currency code: amount}`` for the rows matching ``query``."""
        ...


#: A governed command: ``(ctx, record_id, values, expected_version) -> str |
#: None``. ``ctx`` is the ``ListContext`` (session, tenant, actor, permissions,
#: now, the submission's one-time key): a command re-checks the permissions it
#: needs from ``ctx`` itself (hidden is not enough). ``record_id`` is ``""`` for
#: an action declared ``on="list"``, which returns the new record's id (the
#: framework opens it); a record action returns ``None``. ``expected_version`` is
#: the record's ``version`` as the person saw it (bulk: when previewed; a single
#: action: the form's hidden value). The command re-checks that version, raises
#: ``ActionRefused`` / ``RecordChanged`` / ``FieldErrors``, and writes its own
#: audit entry.
ActionCommand = Callable[[ListContext, str, Mapping[str, str], Any], "str | None"]
#: ``initial(ctx, record) -> {field: value}``: what an edit form opens with.
InitialFn = Callable[[ListContext, Mapping[str, Any]], Mapping[str, str]]
#: ``applies_to(record) -> bool``: legal for this record's state, from data
#: already loaded.
AppliesTo = Callable[[Mapping[str, Any]], bool]


@dataclass(frozen=True, slots=True)
class FieldError:
    """One reason a field was refused: a declared word and its numbers (for
    ``{limit}``-style placeholders), never prose built in code."""

    word: LocalizedText
    params: Mapping[str, str] = field(default_factory=dict)


class FieldErrors(Exception):
    """A form was refused field by field.

    ``errors`` maps a declared field name to its reason (a ``FieldError`` or a
    bare ``LocalizedText``). ``values`` is what the person typed, for the form to
    draw again: the framework fills it, so a module raising across fields writes
    only ``FieldErrors({"ends_on": T("x.before_start", "Must follow the start")})``.
    """

    def __init__(
        self,
        errors: Mapping[str, FieldError | LocalizedText],
        values: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(", ".join(sorted(errors)))
        self.errors: dict[str, FieldError] = {
            name: (e if isinstance(e, FieldError) else FieldError(e))
            for name, e in errors.items()
        }
        self.values: dict[str, str] = dict(values or {})


def _word(code: str, default: str) -> LocalizedText:
    return LocalizedText(f"lists.field.{code}", default)


#: The kernel's own field refusals. Words a tenant can rename; registered by
#: ``create_app`` with the app's words.
FIELD_ERROR_WORDS: Final[Mapping[str, LocalizedText]] = {
    "required": _word("required", "This is required"),
    "needed": _word("needed", "{what}"),
    "too_long": _word("too_long", "At most {limit} characters"),
    "no_currency": _word("no_currency", "No currency is set"),
    "not_text": _word("not_text", "Holds a character that can't be saved"),
    "too_small": _word("too_small", "At least {limit}"),
    "too_large": _word("too_large", "At most {limit}"),
    "not_offered": _word("not_offered", "Choose one of the offered values"),
    "not_a_date": _word("not_a_date", "Enter a date as year-month-day"),
    "not_a_number": _word("not_a_number", "Enter a number"),
    "too_many_decimals": _word("too_many_decimals", "At most {limit} decimals"),
    "not_an_email": _word("not_an_email", "Enter an email address"),
    "not_same": _word("not_same", "The two don't match"),
    "retired": _word("retired", "{name} is retired: choose another"),
    "not_found": _word("not_found", "This record was not found"),
}


#: While an action's command runs: whether it declared ``shows_once``. ``None``
#: outside an action.
MAY_SHOW_ONCE: Final[ContextVar[bool | None]] = ContextVar(
    "may_show_once", default=None
)


@dataclass(frozen=True, slots=True)
class ActionField:
    """One field an action asks for (for example a reason).

    Kinds: ``text``, ``textarea``, ``select``, ``checkbox``, ``date``,
    ``number``, ``email``, ``password`` (typed, never shown back) and ``record``
    (the shared lookup of another record kind, named by ``record``). Rules:
    ``max_length`` (text kinds), ``min_value`` / ``max_value`` (number).
    ``options`` of a select is a tuple of ``(value, word)`` or a function of the
    context returning ``(value, label)``
    pairs, as on ``FilterSpec``.
    """

    name: str
    label: LocalizedText
    kind: str = "text"
    required: bool = False
    #: ``select`` only.
    options: Sequence[tuple[str, LocalizedText]] | OptionsFn = ()
    max_length: int | None = None
    min_value: Decimal | int | None = None
    max_value: Decimal | int | None = None
    #: ``record`` only: the kind of record chosen (a ``RecordSpec.kind``).
    record: str | None = None
    #: What a form for a list action opens with (a record action opens with its
    #: ``initial``): for example a priority that starts at Medium.
    default: str = ""
    #: Read by its type, as a file would be (``field_values``): ``integer``,
    #: ``decimal``, ``money`` or ``date``; ``decimals`` is the most allowed.
    value_type: str = ""
    decimals: int | None = None
    #: A question: passed and checked whether or not the person touched it.
    always: bool = False
    #: One sentence shown under the box.
    help: LocalizedText | None = None
    #: What an imported file does with this question of a create form. None: as
    #: its kind allows. True, for a ``select`` whose choices are made when
    #: asked: the cell must be one of them (value or name). False: the file has
    #: no column for it and the form's own default stands.
    from_file: bool | None = None
    #: A question of a create or change form: the column its answer fills. The
    #: needs of that column mark this box, speak at it and read its answer.
    fills: str = ""

    def __post_init__(self) -> None:
        if self.value_type not in ("", "integer", "decimal", "money", "date"):
            raise ListSpecError(f"action field {self.name!r}: unknown value type")
        if not _NAME.fullmatch(self.name):
            raise ListSpecError(f"action field name is not stable: {self.name!r}")
        if self.kind not in FIELD_KINDS:
            raise ListSpecError(f"action field kind must be one of {FIELD_KINDS}")
        if not callable(self.options):
            object.__setattr__(self, "options", tuple(self.options))
        has_options = callable(self.options) or bool(self.options)
        if (self.kind == "select") != has_options:
            raise ListSpecError(
                f"action field {self.name!r}: only a select has options, and a "
                "select needs them"
            )
        if (self.kind == "record") != (self.record is not None):
            raise ListSpecError(
                f"action field {self.name!r}: a record field names its kind, "
                "and only a record field does"
            )
        # a record kind, or the code of the data a record kind's question picks
        if self.record is not None and not _CODE.fullmatch(self.record):
            raise ListSpecError(f"action field {self.name!r} record kind is not stable")
        text_kinds = ("text", "textarea", "email")
        if self.max_length is not None and (
            self.kind not in text_kinds or self.max_length < 1
        ):
            raise ListSpecError(
                f"action field {self.name!r}: max_length is a positive limit of a "
                "text, textarea or email"
            )
        for bound in (self.min_value, self.max_value):
            if bound is not None and self.kind != "number":
                raise ListSpecError(
                    f"action field {self.name!r}: min_value and max_value belong "
                    "to a number"
                )
        if (
            self.min_value is not None
            and self.max_value is not None
            and Decimal(self.min_value) > Decimal(self.max_value)
        ):
            raise ListSpecError(f"action field {self.name!r}: min_value exceeds max")


class ActionKind(StrEnum):
    """What an action is. The kind fixes its behaviour (``KIND_RULES``), so
    nobody chooses confirmation, reason or recording page by page."""

    LOOK = "look"
    SHOW_SECRET = "show_secret"  # noqa: S105 - the name of a kind
    HELP = "help"
    CHANGE = "change"
    HARD = "hard"


@dataclass(frozen=True, slots=True)
class KindRules:
    #: ``""`` none; ``effect`` shows the effect; ``preview`` shows it with counts.
    confirm: str
    #: ``""`` never asked; ``setting`` asked when the tenant says; ``required``.
    reason: str
    recorded: bool
    #: Limited per person.
    limited: bool
    #: The version the person saw is compared under the row lock.
    versioned: bool
    writes: bool


KIND_RULES: Final[Mapping[ActionKind, KindRules]] = {
    ActionKind.LOOK: KindRules("", "", False, False, False, False),
    ActionKind.SHOW_SECRET: KindRules("", "setting", True, True, False, False),
    ActionKind.HELP: KindRules("", "", True, True, False, True),
    ActionKind.CHANGE: KindRules("effect", "setting", True, False, True, True),
    ActionKind.HARD: KindRules("preview", "required", True, False, True, True),
}


def _action_word(code: str, default: str) -> LocalizedText:
    return LocalizedText(f"lists.action.{code}", default)


#: The kernel's own words for an action. Registered by ``create_app``.
ACTION_WORDS: Final[Mapping[str, LocalizedText]] = {
    "reason": _action_word("reason", "Reason"),
    "refused": _action_word("refused", "This is not allowed"),
    "nothing_changed": _action_word("nothing_changed", "Nothing changed"),
    "set": _action_word("set", "Set"),
    "already_saved": _action_word("already_saved", "Already saved"),
    "already_shown": _action_word("already_shown", "Already shown: make a new one."),
    "failed": _action_word("failed", "This did not work. Reference ID: {reference}"),
    "too_often": _action_word("too_often", "Too many times. Try again shortly"),
    "unavailable": _action_word("unavailable", "This is not available"),
    "own_code": _action_word("own_code", "Your authenticator code"),
    "own_code_needed": _action_word("own_code_needed", "Type your code."),
    "own_code_wrong": _action_word("own_code_wrong", "That code was not accepted."),
    "own_code_locked": _action_word(
        "own_code_locked", "Too many wrong codes. Try again later."
    ),
    "own_code_not_set_up": _action_word(
        "own_code_not_set_up", "Set up your own second sign-in step first."
    ),
    "own_code_unopenable": _action_word(
        "own_code_unopenable",
        "Your second sign-in step cannot be opened. Have it reset.",
    ),
}
#: The box of a ``confirm_self`` form. No action may declare a field so named.
OWN_CODE_FIELD: Final[str] = "own_code"
REASON_FIELD_NAME: Final[str] = "reason"
REASON_MAX: Final[int] = 500


def _check_kind(action: ActionSpec) -> None:
    how = action.how
    assert how is not None
    where = f"action {action.code!r} of kind {how.value!r}"
    if REASON_FIELD_NAME in {f.name for f in action.fields}:
        raise ListSpecError(f"{where}: the reason is the kind's, not a field")
    rules = KIND_RULES[how]
    if not rules.confirm and (action.confirm is not None or action.bulk):
        raise ListSpecError(f"{where} is never confirmed and never bulk")
    if how in (ActionKind.LOOK, ActionKind.HELP, ActionKind.SHOW_SECRET):
        if action.on != "record":
            raise ListSpecError(f"{where} works on a record")
    if how is ActionKind.SHOW_SECRET and (
        action.initial is not None or action.counts is not None
    ):
        raise ListSpecError(f"{where} opens with nothing and counts nothing")
    if how is ActionKind.CHANGE and action.confirm is None and not action.fields:
        if action.on == "record":
            raise ListSpecError(f"{where} shows its effect: it needs a confirm")
    if how is ActionKind.HARD and (
        action.on != "record" or action.confirm is None or action.counts is None
    ):
        raise ListSpecError(
            f"{where} works on a record, is confirmed and counts what changes"
        )


@dataclass(frozen=True, slots=True)
class Worked:
    """What an action comes to, worked out without writing anything: a small
    table and its totals, shown before the action is pressed."""

    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    #: ``(label, amount)``: the amount is a Decimal for everybody, a count too,
    #: and where it is money its label names the currency. Over many records
    #: they are added up by label, so two currencies never share one.
    totals: tuple[tuple[str, Decimal], ...] = ()
    #: ``False`` where the rows move by themselves (the next number of a busy
    #: series): a press is then not refused because they moved. The answers and
    #: the record's version are still compared, and the command keeps its rules.
    compared: bool = True
    #: Ids of the records the answer is about: two answers that read the same
    #: about other records are not the same. Sealed, never shown.
    bound: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for label, amount in self.totals:
            if not isinstance(amount, Decimal):
                raise TypeError(
                    f"the total {label!r} is a {type(amount).__name__}, not a Decimal"
                )


@dataclass(frozen=True, slots=True)
class LineRow:
    """A line an action may lower: drawn with a box for the amount and one for
    why. ``allowed`` is what stands now; it is posted back as ``version``."""

    id: str
    title: str
    allowed: str


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """One action, declared once. A form is an action with fields.

    ``permission`` decides who may use it; ``applies_to`` whether it is legal for
    a record; ``command`` is the module's existing governed function. ``bulk`` is
    opt-in (none is bulk by default) and a bulk action must carry a
    ``confirm``: the effect in words, always shown for many records. So must a
    ``negative`` (red) action; ``validate_lists`` stops the start otherwise.

    ``on="list"`` declares an action that creates ("New customer"): it has no
    record, no ``applies_to``, is never bulk, and its command returns the new
    record's id. ``initial`` gives an edit form the values it opens with.
    """

    code: str
    label: LocalizedText
    #: Who may use it: a right, or several that are all needed.
    permission: Rights
    command: ActionCommand
    tone: str = "neutral"
    confirm: LocalizedText | None = None
    fields: Sequence[ActionField] = ()
    #: ``"each"``: one command and one save per ticked row (`list_bulk.run_each`),
    #: for a module's own command that books and takes its own locks. It needs
    #: ``works_out``, the preview of each row.
    bulk: bool | Literal["each"] = False
    #: A bulk action that books: previewed jointly, row by row (`list_bulk`).
    books: bool = False
    #: ``works_out(ctx, record_id, values) -> Worked``: what the action comes
    #: to. It only reads; the page shows the answer before the press, and the
    #: command calls ``confirm_worked()`` after its locks.
    works_out: Callable[[ListContext, str, Mapping[str, Any]], Worked] | None = None
    #: ``first(ctx, record_id)``: rows that others take before this record's
    #: own, locked before its version is read, so both go in one order.
    first: Callable[[ListContext, str], None] | None = None
    #: ``lock(ctx, ids)``: a booking run takes all its rows first.
    lock: Callable[[ListContext, Sequence[str]], None] | None = None
    #: Drawn in the row menu and on the record page.
    row: bool = True
    applies_to: AppliesTo | None = None
    #: Records it is not drawn for at all: the command refuses them itself.
    drawn_for: AppliesTo | None = None
    #: The command hands the person a value they see once (`record_actions.give`
    #: with a `ShownOnce`): one record or one new one at a time, never previewed.
    shows_once: bool = False
    #: The person types their own authenticator code for each press
    #: (``confirm_self``). A staff screen only: one record or one new one.
    confirm_self: bool = False
    #: Questions answered by ticking boxes: ``(field name, of(ctx))``, where
    #: ``of`` gives the boxes (`suggestions.Suggestion`). The field is a
    #: ``textarea``; the command gets a JSON list of the ticked values and
    #: checks them itself. For the actions of a hand-declared list.
    ticks: Sequence[tuple[str, Callable[[ListContext], Sequence[Any]]]] = ()
    #: Why it does not apply to a record, shown beside the disabled item.
    unavailable: LocalizedText | None = None
    #: Every word the command may refuse with (``ActionRefused(word)``).
    refusals: Sequence[LocalizedText] = ()
    #: ``record`` (default) or ``list``.
    on: str = "record"
    initial: InitialFn | None = None
    #: ``on="list"`` only: what the form opens with for this person,
    #: ``start(ctx)``, over each field's ``default``.
    start: Callable[[ListContext], Mapping[str, str]] | None = None
    #: Drawn under the shared "More" menu of the record page, not as a button of
    #: its head. Without this the action is a head button.
    more: bool = False
    #: The words on the form's submit button ("Send reply"); else the shared "Save".
    submit: LocalizedText | None = None
    #: The effect with numbers for one record, with ``{name}`` placeholders that
    #: ``counts`` fills. Shown on the confirmation page; ``confirm`` elsewhere.
    counted: LocalizedText | None = None
    counts: Callable[[ListContext, Mapping[str, Any]], Mapping[str, int]] | None = None
    #: The kind of action. ``None``: as declared above and nothing more.
    how: ActionKind | None = None
    #: ``held(ctx, record_id)``: what boxes that are not drawn hold, as
    #: ``(label, value)``; ``None`` for a value this person may not be shown.
    held: (
        Callable[[ListContext, str | None], Sequence[tuple[LocalizedText, str | None]]]
        | None
    ) = None
    #: ``untouched(ctx, record_id, posted)``: the offered names the person left
    #: as the form opened them. They are not checked and not passed on; an
    #: emptied field is passed as ``""``. With nothing else, nothing runs.
    untouched: (
        Callable[[ListContext, str | None, Mapping[str, str]], Collection[str]] | None
    ) = None
    #: ``offered(ctx, record_id)``: the names of ``fields`` this person is asked,
    #: for this record. The form is drawn from it and the post is checked against
    #: it: then every offered field is posted and no other may be.
    offered: Callable[[ListContext, str | None], Collection[str]] | None = None
    #: ``line_rows(ctx, record_id)``: lines the person may lower with this
    #: action, posted as ``lines``: a JSON list of ``{"id", "version",
    #: "amount", "why"}``.
    line_rows: Callable[[ListContext, str], Sequence[LineRow]] | None = None
    #: ``when(ctx)``: whether the organisation has the action on. Off: it is not
    #: shown and can't be run.
    when: Callable[[ListContext], bool] | None = None
    #: A module this action is nothing without (its right is that module's):
    #: where that module is not installed, the action is not there.
    needs_module: str = ""

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise ListSpecError(f"action code is not stable: {self.code!r}")
        if self.works_out is not None and self.books:
            raise ListSpecError(
                f"action {self.code!r} works out its answer or books in bulk"
            )
        if self.tone not in STATUS_TONES:
            raise ListSpecError(f"action {self.code!r} tone must be in {STATUS_TONES}")
        if not callable(self.command):
            raise ListSpecError(f"action {self.code!r} needs a command")
        if self.on not in ACTION_PLACES:
            raise ListSpecError(
                f"action {self.code!r} on must be one of {ACTION_PLACES}"
            )
        if self.bulk not in (False, True, "each"):
            raise ListSpecError(f'action {self.code!r}: bulk is True, False or "each"')
        if self.bulk == "each" and (
            self.works_out is None or any(f.kind == "password" for f in self.fields)
        ):
            raise ListSpecError(
                f'action {self.code!r}: bulk="each" shows each row first '
                "(works_out) and takes no hidden answer"
            )
        if self.bulk and self.confirm is None:
            raise ListSpecError(
                f"bulk action {self.code!r} needs a confirm: a change to many "
                "records always states its effect"
            )
        boxes = {f.name for f in self.fields if f.kind == "textarea"}
        if unknown := [name for name, _ in self.ticks if name not in boxes]:
            raise ListSpecError(
                f"action {self.code!r}: {unknown} is ticked and no textarea of it"
            )
        if self.confirm_self and (
            self.bulk
            or self.books
            or self.works_out is not None
            or (self.how is not None and not KIND_RULES[self.how].writes)
            or any(f.name == OWN_CODE_FIELD for f in self.fields)
        ):
            raise ListSpecError(
                f"action {self.code!r} asks the person's own code: one press on "
                "one record, not previewed, and no field of that name"
            )
        if self.shows_once and (self.bulk or self.works_out is not None):
            raise ListSpecError(
                f"action {self.code!r} shows a value once: it is not run on many "
                "rows and not previewed"
            )
        if (self.counted is None) != (self.counts is None):
            raise ListSpecError(
                f"action {self.code!r} declares counted and counts together"
            )
        if self.on == "list":
            if self.bulk or self.applies_to is not None or self.initial is not None:
                raise ListSpecError(
                    f"action {self.code!r} is on the list: it is not bulk and has "
                    "no applies_to or initial (it has no record)"
                )
            object.__setattr__(self, "row", False)
        if self.untouched is not None and (
            self.offered is None or self.on != "record" or self.bulk
        ):
            raise ListSpecError(
                f"action {self.code!r}: untouched= is for one record's offered fields"
            )
        if self.on != "list" and self.start is not None:
            raise ListSpecError(f"action {self.code!r}: start= is for a new record")
        fields = tuple(self.fields)
        names = [f.name for f in fields]
        if len(set(names)) != len(names):
            raise ListSpecError(f"action {self.code!r} repeats a field")
        object.__setattr__(self, "fields", fields)
        object.__setattr__(self, "refusals", tuple(self.refusals))
        rights_of(self.permission)
        if not isinstance(self.permission, str):
            object.__setattr__(self, "permission", tuple(self.permission))
        if self.how is not None:
            _check_kind(self)
            if self.how is ActionKind.SHOW_SECRET:
                object.__setattr__(self, "row", False)  # nothing draws it yet

    def applies(self, record: Mapping[str, Any]) -> bool:
        if self.drawn_for is not None and not self.drawn_for(record):
            return False
        return True if self.applies_to is None else bool(self.applies_to(record))


def counted_seal(
    ctx: ListContext, code: str, record_id: str, counts: Mapping[str, object]
) -> str:
    """The numbers a preview showed, bound to the person, action and record. A
    ``hard`` action runs only while they are still the numbers."""
    body = json.dumps(
        [str(ctx.tenant_id), ctx.actor_id, code, record_id, sorted(counts.items())],
        default=str,
        separators=(",", ":"),
    )
    mac = hmac.new(purpose_key("lists.counted"), body.encode(), hashlib.sha256)
    return mac.hexdigest()[:32]


def asked_fields(
    ctx: ListContext, action: ActionSpec, record_id: str | None = None
) -> tuple[ActionField, ...]:
    """What this person is asked: the declared fields, and the reason when the
    action's kind (or, for a change, the tenant's setting) asks for one. The
    form, the preview and the run all read it here."""
    fields = tuple(action.fields)
    if action.offered is not None:
        names = set(action.offered(ctx, record_id))
        fields = tuple(f for f in fields if f.name in names)
    if record_id:
        # what a box already holds stays among its choices for this record
        fields = tuple(
            replace(f, options=f.options.for_record(ctx, record_id))
            if isinstance(f.options, RecordOptions)
            else f
            for f in fields
        )
    rule = KIND_RULES[action.how].reason if action.how is not None else ""
    if rule != "required" and not (
        action.how is ActionKind.CHANGE
        and resolve(ctx.db, ACTION_REASON_REQUIRED, tenant_id=ctx.tenant_id)
    ):
        return fields
    return (
        *fields,
        ActionField(
            REASON_FIELD_NAME,
            ACTION_WORDS["reason"],
            required=True,
            max_length=REASON_MAX,
        ),
    )


#: What one request has already worked out, on its session: dropped when a
#: record is read fresh under its lock and after a command.
REQUEST_MEMO: Final = "dotmac.lists.request"


FILTER_KINDS: Final[tuple[str, ...]] = ("text", "choice", "date", "record")
SORT_DIRECTIONS: Final[tuple[str, ...]] = ("asc", "desc")
#: Options asked of the context at request time (assignees, sites): ``(value,
#: label text)`` pairs. A label here is data, not a word.
OptionsFn = Callable[["ListContext"], Sequence[tuple[str, str]]]


class FilterRefused(ValueError):
    """A filter value the list does not offer."""


@runtime_checkable
class SearchedOptions(Protocol):
    """Choices that may be too many to load: the first are offered, one outside
    them is looked up by its value, and words find the others. Every answer is
    of the records the person of ``ctx`` may see."""

    def __call__(self, ctx: ListContext) -> Sequence[tuple[str, str]]: ...

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> Sequence[tuple[str, str]]: ...

    def find(self, ctx: ListContext, words: str) -> Sequence[tuple[str, str]]: ...

    def more(self, ctx: ListContext) -> bool: ...


@runtime_checkable
class RecordOptions(SearchedOptions, Protocol):
    """Choices of a form's box that depend on the record it is drawn for."""

    def for_record(self, ctx: ListContext, record_id: str) -> SearchedOptions: ...


@runtime_checkable
class FormOptions(SearchedOptions, Protocol):
    """Choices of a new record's box that another box of the same form narrows:
    ``narrowed_by`` names that box, empty where nothing narrows them."""

    @property
    def narrowed_by(self) -> str: ...

    def given(self, values: Mapping[str, str]) -> SearchedOptions: ...


#: What the page itself keeps in a list's address; no filter has such a name.
PAGE_STATE: Final = frozenset(
    {"search", "sort", "dir", "page", "per_page", "peek", "select", "view", "tab"}
)


@dataclass(frozen=True, slots=True)
class FilterSpec:
    """A filter the list offers. ``common`` ones show first; the rest sit under
    More.

    ``options`` makes it a choice: a tuple of ``(value, label as a word)`` or a
    function of the ``ListContext`` returning ``(value, label)`` pairs. Without
    options it is free text, unless ``kind="date"``: a date range written
    ``2026-01-01..2026-01-31`` (either end may be left out).
    """

    key: str
    label: LocalizedText
    common: bool = True
    options: Sequence[tuple[str, LocalizedText]] | OptionsFn | None = None
    kind: str = "text"
    #: The ``RecordSpec.kind`` this filter's value is the id of.
    record: str | None = None
    #: A filter on what only some people may see: for anyone else it does not exist
    #: (refused as an unknown filter, with the same answer for any value).
    permission: str | None = None
    #: A choice filter that takes several offered values separated by commas, at
    #: most ``MOST_IDS``; ``NONE_VALUE`` stands alone.
    many: bool = False

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.key):
            raise ListSpecError(f"filter key is not stable: {self.key!r}")
        if self.key in PAGE_STATE:
            raise ListSpecError(f"filter {self.key!r}: the page itself uses that name")
        if self.kind not in FILTER_KINDS:
            raise ListSpecError(f"filter kind must be one of {FILTER_KINDS}")
        if self.record is not None:
            if not _NAME.fullmatch(self.record):
                raise ListSpecError(f"filter {self.key!r} record kind is not stable")
            if self.options is not None or self.kind not in ("text", "record"):
                raise ListSpecError(
                    f"filter {self.key!r} is a record filter: it has no options "
                    "and is not a date"
                )
            object.__setattr__(self, "kind", "record")
        elif self.kind == "record":
            raise ListSpecError(
                f"filter {self.key!r} is a record filter naming no kind"
            )
        if self.options is not None:
            if self.kind == "date":
                raise ListSpecError(
                    f"filter {self.key!r} cannot be a date and a choice"
                )
            object.__setattr__(self, "kind", "choice")
            if not callable(self.options):
                options = tuple(self.options)
                values = [v for v, _ in options]
                if not options or len(set(values)) != len(values):
                    raise ListSpecError(
                        f"filter {self.key!r} options are empty or repeat a value"
                    )
                object.__setattr__(self, "options", options)
        elif self.kind == "choice":
            raise ListSpecError(f"filter {self.key!r} is a choice with no options")

    def static_values(self) -> tuple[str, ...] | None:
        """The offered values when they are declared, else ``None``."""
        if self.options is None or callable(self.options):
            return None
        return tuple(v for v, _ in self.options)


def filter_options(ctx: ListContext, flt: FilterSpec) -> tuple[tuple[str, str], ...]:
    """The ``(value, label)`` pairs to draw: declared ones with their default
    text (the screen words them through the registry), or the function's."""
    if flt.options is None:
        return ()
    if callable(flt.options):
        return tuple((str(v), str(label)) for v, label in flt.options(ctx))
    return tuple((v, label.default) for v, label in flt.options)


def action_field_options(
    ctx: ListContext, field: ActionField
) -> tuple[tuple[str, str], ...]:
    """The ``(value, label)`` pairs a select field offers this person."""
    if callable(field.options):
        return tuple((str(v), str(label)) for v, label in field.options(ctx))
    return tuple((v, label.default) for v, label in field.options)


def _date_range_ok(value: str) -> bool:
    low, sep, high = value.partition("..")
    try:
        for part in (low, high) if sep else (low,):
            if part:
                date.fromisoformat(part)
    except ValueError:
        return False
    return bool(low or high)


def read_filters(
    ctx: ListContext,
    spec: ListSpec,
    raw: Mapping[str, str],
    *,
    strict: bool = True,
    record_reads: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """``(clean filters, ignored keys)``. A key the list does not declare, a
    choice that is not offered, or a malformed date range is refused
    (``strict``: ``FilterRefused``) or, for a link someone followed, ignored and
    reported.

    ``record_reads`` maps a record kind to the permission that reads it
    (``RecordRegistry.read_permissions()``). A record filter whose kind is not
    in it, or whose permission the context lacks, is refused as "not a filter of
    this list": the same words as an undeclared key, so nothing leaks. Without
    the map every record filter is refused (closed)."""
    declared = {f.key: f for f in spec.filters}
    clean: dict[str, str] = {}
    ignored: list[str] = []
    for key, value in raw.items():
        if value is None or not str(value).strip():
            continue  # a filter form sends empty fields: blank is "not set"
        flt = declared.get(key)
        problem: str | None = None
        if flt is not None and flt.permission and not ctx.can(flt.permission):
            flt = None
        if flt is None or (
            flt.record is not None
            and not (
                record_reads is not None
                and flt.record in record_reads
                and ctx.can(record_reads[flt.record])
            )
        ):
            problem = "is not a filter of this list"
        elif flt.kind == "record" and (
            len(str(value)) > 64 or str(value) != str(value).strip()
        ):
            problem = "is not a record id"
        elif flt.kind == "choice":
            offered = {v for v, _ in filter_options(ctx, flt)}
            parts = str(value).split(",") if flt.many else [str(value)]
            refused = len(parts) > MOST_IDS or (len(parts) > 1 and NONE_VALUE in parts)
            missing = [part for part in parts if part not in offered]
            if missing and not refused and isinstance(flt.options, SearchedOptions):
                offered |= {v for v, _ in flt.options.named(ctx, missing)}
            if refused or not offered.issuperset(parts):
                problem = "is not one of the offered values"
        elif flt.kind == "date" and not _date_range_ok(str(value)):
            problem = "is not a date range"
        if problem is None:
            clean[key] = str(value)
        elif strict:
            raise FilterRefused(f"filter {key!r} {problem}")
        else:
            ignored.append(key)
    return clean, tuple(sorted(ignored))


@dataclass(frozen=True, slots=True)
class TabSpec:
    """A tab is a set of filters. Its count is the list's true count of them with
    the current search kept; a count that cannot be read shows "Unavailable"."""

    code: str
    label: LocalizedText
    filters: Mapping[str, str] = field(default_factory=dict)
    #: ``False``: the tab shows only while it has rows (or is the one open).
    always: bool = True
    #: The plain address of the list opens this tab; the tab without filters is
    #: then at ``?tab=all``.
    opens: bool = False

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.code):
            raise ListSpecError(f"tab code is not stable: {self.code!r}")
        object.__setattr__(self, "filters", dict(self.filters))


@dataclass(frozen=True, slots=True)
class FigureSpec:
    """A figure is a list plus filters. Its number is that list's ``count`` and
    its link is the address of the same query. OPTIONAL: nothing requires a
    module or a list to declare one, and the home works with none.

    ``refresh_seconds`` is ``None`` for live, or how long a kept value may be
    shown (with its time). ``amount`` totals ``amount_column`` per currency from
    the same conditions.
    """

    key: str
    label: LocalizedText
    list_code: str
    permission: str
    #: A key of one of the app's figure levels; checked at start-up
    #: (``validate_lists``), because the app's list is not known here.
    level: str
    filters: Mapping[str, str] = field(default_factory=dict)
    kind: str = "count"
    amount_column: str | None = None
    #: A figure over a period (``amount``) states its period and comparison basis
    #: (ADR-0006 reports amendment); a live ``count`` needs neither.
    period: str | None = None
    comparison: str | None = None
    refresh_seconds: int | None = None
    position: int = 0
    on_by_default: bool = True

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.key):
            raise ListSpecError(f"figure key is not stable: {self.key!r}")
        if not _NAME.fullmatch(self.level):
            raise ListSpecError(f"figure {self.key!r} level is not a stable key")
        if self.kind not in FIGURE_KINDS:
            raise ListSpecError(f"figure kind must be one of {FIGURE_KINDS}")
        if (self.kind == "amount") != (self.amount_column is not None):
            raise ListSpecError(
                f"figure {self.key!r}: an amount names its column, a count does not"
            )
        if self.kind == "amount" and not (self.period and self.comparison):
            raise ListSpecError(
                f"figure {self.key!r} is over a period, so it states its period "
                "and its comparison basis"
            )
        if self.kind == "count" and (self.period or self.comparison):
            raise ListSpecError(
                f"figure {self.key!r} is a live count: it has no period or comparison"
            )
        if self.refresh_seconds is not None and self.refresh_seconds < 1:
            raise ListSpecError(f"figure {self.key!r} refresh must be positive")
        object.__setattr__(self, "filters", dict(self.filters))


@dataclass(frozen=True, slots=True)
class Figure:
    """One number read from a data object: how many records, or with ``total``
    the sum of that field (money per currency, never added together), of those
    ``filters`` leave. On a list it is a summary card, over what the list shows;
    ``data`` then stays empty or names the list's own."""

    label: LocalizedText
    filters: Mapping[str, str] = field(default_factory=dict)
    total: str = ""
    data: str = ""
    #: The number of records a row's own right keeps from this person.
    unseen: bool = False


def figure(
    data: str = "",
    *,
    label: LocalizedText,
    filters: Mapping[str, str] | None = None,
    total: str = "",
    unseen: bool = False,
) -> Figure:
    return Figure(label, dict(filters or {}), total, data, unseen)


VersionOf = Callable[[Mapping[str, Any]], str]
VersionRead = Callable[["ListContext", str], "str | None"]
VersionMany = Callable[["ListContext", Sequence[str]], Mapping[str, str]]


@dataclass(frozen=True, slots=True)
class VersionSpec:
    """The ONE version of a record, always text, declared once on its list.

    ``of(row)`` is the version of a row the reader returned: the list, the bulk
    preview, the record page and the form all show this, never a value of the
    reader's own. ``read(ctx, record_id)`` is the same version read FRESH from
    storage with the row locked (``FOR UPDATE``), or ``None`` when the record is
    gone: ``run_action`` and the bulk runner compare it themselves, so a command
    that ignores versions can never accept a stale form. The two must agree on an
    unchanged record (each module's tests declare it).

    ``many(ctx, ids)`` replaces ``of`` when the version is read from storage and
    not from the reader's row (``derived_version``)."""

    of: VersionOf | None = None
    read: VersionRead | None = None
    many: VersionMany | None = None
    #: The rights the version depends on; a context must answer them.
    rights: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.read is None or (self.of is None) == (self.many is None):
            raise ListSpecError("a version has read and exactly one of of and many")


def _canonical(value: Any) -> Any:
    """A value as tagged JSON data, so that two values never share a form."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return _canonical(value.value)
    if isinstance(value, int | str):
        return value
    if isinstance(value, Decimal):
        return ["d", canonical_decimal(value)]
    if isinstance(value, float):
        return ["f", repr(value)]
    if isinstance(value, datetime | date | time):
        return [type(value).__name__, value.isoformat()]
    if isinstance(value, UUID):
        return ["u", str(value)]
    if isinstance(value, bytes):
        return ["b", value.hex()]
    if isinstance(value, list | tuple):
        return ["l", [_canonical(v) for v in value]]
    if isinstance(value, set | frozenset):
        return ["s", sorted(json.dumps(_canonical(v)) for v in value)]
    if isinstance(value, Mapping):
        return ["m", sorted([str(k), _canonical(v)] for k, v in value.items())]
    raise ListSpecError(f"no version of a value of type {type(value).__name__}")


def purpose_key(purpose: str) -> bytes:
    """The app's own key for one purpose, from the session hash secret."""
    from dotmac_kernel.config import settings

    if not settings.session_hash_secret.strip():
        raise ListSpecError(f"{purpose} needs SESSION_HASH_SECRET")
    return hmac.new(
        settings.session_hash_secret.encode(), purpose.encode(), hashlib.sha256
    ).digest()


def derived_version(
    model: Any,
    *,
    kind: str,
    key: Any,
    organisation: Any,
    fields: Sequence[Any],
    state: Sequence[Any] = (),
    change_rights: Mapping[str, Rights] | None = None,
    opened: Callable[[ListContext, str], Mapping[str, str]] | None = None,
    joined: Any = None,
) -> VersionSpec:
    """The version of a record as a keyed fingerprint, read from storage (under a
    row lock when an action runs) and tied to the organisation, ``kind``, record
    and person.

    It covers the changeable ``fields`` THIS person may change (``change_rights``
    names the rights of a field that has its own) and the ``state`` fields that
    actions change. Another column, ``updated_at`` included, is not a change, and
    a field the person may not change is not read. A secret is never covered.
    ``key``, ``organisation``, ``fields`` and ``state`` are mapped attributes.
    ``opened(ctx, record_id)`` gives values a form opens with that are not
    columns: a colleague changing one changes the version too.
    ``joined`` is the data's own joined tables, read where a covered field is
    another record's; only this record's row is locked."""
    from dotmac_kernel.dataset_query import _check_organisation, _in_organisation

    declared = tuple(fields) + tuple(state)
    if not (declared or opened) or organisation is None or not kind:
        raise ListSpecError("a derived version has a kind, fields and an organisation")
    needs = {name: rights_of(r) for name, r in (change_rights or {}).items()}
    if set(needs) - {f.key for f in fields}:
        raise ListSpecError("a change right names a field the version does not cover")
    for attribute in declared:
        if any(holds_secret(c) for c in attribute.property.columns):
            raise ListSpecError(f"a secret is never in a version: {attribute.key!r}")
    state = tuple(state)
    _check_organisation(kind, organisation, key.property.parent.local_table)

    def parsed(record_id: str) -> Any:
        try:
            wanted = key.type.python_type
        except NotImplementedError:
            return record_id
        if wanted not in (int, UUID):
            return record_id
        try:
            return wanted(record_id)
        except ValueError:
            return None

    def covered(ctx: ListContext) -> tuple[Any, ...]:
        mine = tuple(f for f in fields if f.key not in needs or ctx.can(needs[f.key]))
        return mine + state

    def fingerprint(
        ctx: ListContext, columns: Sequence[Any], record_id: str, values: Sequence[Any]
    ) -> str:
        body = json.dumps(
            [
                str(ctx.tenant_id),
                kind,
                record_id,
                ctx.actor_id,
                [[c.key, _canonical(v)] for c, v in zip(columns, values, strict=True)],
                sorted(opened(ctx, record_id).items()) if opened else [],
            ],
            separators=(",", ":"),
        )
        mac = hmac.new(purpose_key("lists.version"), body.encode(), hashlib.sha256)
        return mac.hexdigest()[:32]

    def select_rows(
        ctx: ListContext, columns: Sequence[Any], keys: Sequence[Any]
    ) -> Any:
        from sqlalchemy import select

        # the one condition of who sees what; it looks only at the audience
        asker = Viewer(UUID(int=0), ctx.can, ctx.audience)
        statement = select(key, *columns).where(
            key.in_(keys), _in_organisation(organisation, ctx.tenant_id, asker)
        )
        own = key.property.parent.local_table
        if joined is not None and any(
            c.property.columns[0].table is not own for c in columns
        ):
            statement = statement.select_from(joined)
        return statement

    def read(ctx: ListContext, record_id: str) -> str | None:
        wanted = parsed(record_id)
        if wanted is None:
            return None
        columns = covered(ctx)
        # FOR NO KEY UPDATE: a row that only names this record does not wait.
        statement = select_rows(ctx, columns, [wanted]).with_for_update(
            key_share=True, of=key.class_
        )
        row = ctx.db.execute(statement).first()
        return None if row is None else fingerprint(ctx, columns, str(row[0]), row[1:])

    def many(ctx: ListContext, ids: Sequence[str]) -> Mapping[str, str]:
        keys = [k for k in (parsed(i) for i in ids) if k is not None]
        if not keys:
            return {}
        columns = covered(ctx)
        return {
            str(row[0]): fingerprint(ctx, columns, str(row[0]), row[1:])
            for row in ctx.db.execute(select_rows(ctx, columns, keys))
        }

    rights = tuple(sorted({code for codes in needs.values() for code in codes}))
    return VersionSpec(read=read, many=many, rights=rights)


class _VersionedReader:
    """The list's reader, with ``version`` on every row set from the list's
    ``VersionSpec`` (a reader cannot set its own)."""

    __slots__ = ("_version", "inner")

    def __init__(self, inner: ListReader, version: VersionSpec) -> None:
        self.inner = inner
        self._version = version

    def __getattr__(self, name: str) -> Any:
        # anything else the module's reader offers (a ``total``) is passed on
        if name in ("inner", "_version"):
            raise AttributeError(name)
        return getattr(self.inner, name)

    def _stamp(self, row: Mapping[str, Any], version: Any) -> dict[str, Any]:
        if not isinstance(version, str):
            raise ListSpecError(f"a record version is text, got {type(version)}")
        return {**row, "version": version}

    def _stamped(
        self, ctx: ListContext, rows: Sequence[tuple[str, Mapping[str, Any]]]
    ) -> list[dict[str, Any]]:
        of, many = self._version.of, self._version.many
        if of is not None:
            return [self._stamp(row, of(row)) for _, row in rows]
        assert many is not None
        stored = many(ctx, [record_id for record_id, _ in rows])
        out: list[dict[str, Any]] = []
        for record_id, row in rows:
            # gone or not this tenant's: no version, so no action on it
            clean = {k: v for k, v in row.items() if k != "version"}
            found = stored.get(record_id)
            out.append(clean if found is None else self._stamp(clean, found))
        return out

    def _by_id(
        self, ctx: ListContext, rows: Sequence[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        if self._version.many is not None and any("id" not in r for r in rows):
            raise ListSpecError("a derived version needs each row's id")
        return self._stamped(ctx, [(str(r.get("id")), r) for r in rows])

    def page(self, ctx: ListContext, query: Any) -> Sequence[Mapping[str, Any]]:
        return self._by_id(ctx, list(self.inner.page(ctx, query)))

    def count(self, ctx: ListContext, query: Any) -> int:
        return self.inner.count(ctx, query)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return self.inner.ids(ctx, query, limit=limit)

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[Mapping[str, Any]]:
        return self._by_id(ctx, list(self.inner.rows(ctx, query, limit=limit)))

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        found = self.inner.records(ctx, ids)
        stamped = self._stamped(ctx, list(found.items()))
        return dict(zip(found, stamped, strict=True))


class _VersionedTotalsReader(_VersionedReader):
    """The same, for a reader that also totals an amount column."""

    __slots__ = ()

    def total(self, ctx: ListContext, query: Any, column: str) -> Any:
        inner = self.inner
        assert isinstance(inner, TotalsReader)  # why the list chose this class
        return inner.total(ctx, query, column)


@dataclass(frozen=True, slots=True)
class ListSpec:
    """Everything the shared routes need to draw, filter, act on and export one
    list."""

    code: str
    title: LocalizedText
    #: A route name on the module's staff web surface.
    route: str
    read: str
    #: The code of the module's ``ColumnCatalogueSpec`` for this list.
    columns: str
    reader: ListReader
    filters: Sequence[FilterSpec] = ()
    tabs: Sequence[TabSpec] = ()
    actions: Sequence[ActionSpec] = ()
    #: ``None``: this list cannot be exported.
    export_permission: str | None = None
    #: Required when any action works on a record (``validate_lists`` refuses
    #: the start otherwise).
    version: VersionSpec | None = None
    #: How many tabs stand in the row; the rest sit under "More".
    tabs_shown: int = 6
    #: Summary cards above the list; the reader answers ``figure(ctx, query, card)``.
    cards: Sequence[Figure] = ()
    #: For rows that are no record kind and have a page of the module's own:
    #: ``(route name, query parameter)``. The first column links there with the
    #: row's id.
    row_page: tuple[str, str] | None = None
    #: What the list says when it holds nothing and no filter is on, where the
    #: shared words ("records appear here as they are added") would be wrong.
    empty_message: LocalizedText | None = None

    def __post_init__(self) -> None:
        if self.tabs_shown < 1:
            raise ListSpecError(f"list {self.code!r} shows at least one tab")
        if not _CODE.fullmatch(self.code):
            raise ListSpecError(f"list code is not stable: {self.code!r}")
        if not isinstance(self.reader, ListReader):
            raise ListSpecError(
                f"list {self.code!r} needs one reader: page, count, records, ids, rows"
            )
        if self.version is not None:
            wrap = (
                _VersionedTotalsReader
                if isinstance(self.reader, TotalsReader)
                else _VersionedReader
            )
            object.__setattr__(self, "reader", wrap(self.reader, self.version))
        if self.cards and not hasattr(self.reader, "figure"):
            raise ListSpecError(
                f"list {self.code!r} has cards and a reader that reads no figure"
            )
        for name in ("filters", "tabs", "actions", "cards"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        opening = [tab for tab in self.tabs if tab.opens]
        if opening and (
            len(opening) > 1
            or not opening[0].filters
            or all(tab.filters for tab in self.tabs)
        ):
            raise ListSpecError(
                f"list {self.code!r} opens on one tab with filters, beside a tab "
                "without any"
            )

    def action(self, code: str) -> ActionSpec:
        for action in self.actions:
            if action.code == code:
                return action
        raise KeyError(code)

    def bulk_actions(self) -> tuple[ActionSpec, ...]:
        return tuple(a for a in self.actions if a.bulk)


class ListRegistry:
    """Every declared list and figure, with the module that declared it."""

    __slots__ = ("_figures", "_lists")

    def __init__(
        self,
        lists: Iterable[tuple[str, ListSpec]] = (),
        figures: Iterable[tuple[str, FigureSpec]] = (),
    ) -> None:
        self._lists: dict[str, tuple[str, ListSpec]] = {}
        for owner, spec in lists:
            if spec.code in self._lists:
                raise ListSpecError(
                    f"list {spec.code!r} declared by both "
                    f"{self._lists[spec.code][0]!r} and {owner!r}"
                )
            self._lists[spec.code] = (owner, spec)
        self._figures: dict[str, tuple[str, FigureSpec]] = {}
        for owner, figure in figures:
            if figure.key in self._figures:
                raise ListSpecError(
                    f"figure {figure.key!r} declared by both "
                    f"{self._figures[figure.key][0]!r} and {owner!r}"
                )
            self._figures[figure.key] = (owner, figure)

    @classmethod
    def from_manifests(
        cls, manifests: Iterable[AnyManifest], enabled: Collection[str] | None = None
    ) -> ListRegistry:
        """``enabled``: the modules that run; what needs another is left out
        where that one is switched off as where it isn't installed."""
        manifests = tuple(manifests)
        here = {m.name for m in manifests} if enabled is None else set(enabled)

        def present(spec: ListSpec) -> ListSpec:
            actions = tuple(
                a for a in spec.actions if not a.needs_module or a.needs_module in here
            )
            if len(actions) == len(spec.actions):
                return spec
            return replace(spec, actions=actions)

        return cls(
            ((m.name, present(s)) for m in manifests for s in getattr(m, "lists", ())),
            ((m.name, f) for m in manifests for f in getattr(m, "figures", ())),
        )

    def lists(self) -> tuple[ListSpec, ...]:
        return tuple(s for _, s in self._lists.values())

    def figures(self) -> tuple[FigureSpec, ...]:
        return tuple(f for _, f in self._figures.values())

    def figure_owner(self, key: str) -> str:
        return self._figures[key][0]

    def get(self, code: str) -> ListSpec:
        return self._lists[code][1]

    def owner(self, code: str) -> str:
        return self._lists[code][0]

    def __bool__(self) -> bool:
        return bool(self._lists or self._figures)


def validate_lists(
    manifests: Iterable[AnyManifest],
    *,
    permissions: PermissionCatalogue,
    catalogues: Mapping[str, tuple[str, ColumnCatalogueSpec]],
    levels: Sequence[FigureLevel] | None = None,
    enabled: Collection[str] | None = None,
) -> ListRegistry:
    """Refuse the start on any incoherent list or figure. Returns the registry.

    ``catalogues`` maps a column-catalogue code to ``(owner, spec)`` (from the
    wording registry).
    """
    manifests = tuple(manifests)
    registry = ListRegistry.from_manifests(manifests, enabled)
    by_name = {m.name: m for m in manifests}

    for spec in registry.lists():
        owner = registry.owner(spec.code)
        where = f"list {spec.code!r}"
        surfaces = getattr(by_name[owner], "web_surfaces", ())
        routes = {p.route_name for s in surfaces for p in s.pages}
        if spec.route not in routes:
            raise ListSpecError(
                f"{where} route {spec.route!r} is not a page of module "
                f"{owner!r}'s web surface"
            )
        _require_permission(permissions, spec.read, where)
        if spec.row_page is not None and spec.row_page[0] not in routes:
            raise ListSpecError(
                f"{where} row page {spec.row_page[0]!r} is not a page of module "
                f"{owner!r}'s web surface"
            )
        if spec.version is None and any(a.on == "record" for a in spec.actions):
            raise ListSpecError(
                f"{where} has record actions and declares no version: say what a "
                "record's one text version is (VersionSpec)"
            )
        for code in spec.version.rights if spec.version is not None else ():
            _require_permission(permissions, code, f"{where} version")
        if spec.export_permission is not None:
            _require_permission(permissions, spec.export_permission, where)
        held = catalogues.get(spec.columns)
        if held is None or held[0] != owner:
            raise ListSpecError(
                f"{where} names column catalogue {spec.columns!r}, which module "
                f"{owner!r} does not declare"
            )
        catalogue = held[1]
        notes = sorted(c.key for c in catalogue.columns if c.kind == "note")
        if notes:
            raise ListSpecError(
                f"{where} column(s) {notes} are of kind 'note': long text belongs "
                "to a record's facts, never to a list"
            )
        if catalogue.default_sort is None:
            raise ListSpecError(
                f"{where} has no default sort: its column catalogue "
                f"{spec.columns!r} declares none"
            )
        filter_keys = [f.key for f in spec.filters]
        reserved = sorted(
            name
            for name in {*filter_keys, *(c.key for c in catalogue.columns)}
            if name.startswith("own_")
        )
        if reserved:
            raise ListSpecError(
                f"{where}: names beginning 'own_' are reserved for the fields "
                f"people make: {reserved}"
            )
        if len(set(filter_keys)) != len(filter_keys):
            raise ListSpecError(f"{where} repeats a filter")
        tab_codes = [t.code for t in spec.tabs]
        if len(set(tab_codes)) != len(tab_codes):
            raise ListSpecError(f"{where} repeats a tab")
        for tab in spec.tabs:
            _require_filters(
                tab.filters, list(spec.filters), f"{where} tab {tab.code!r}"
            )
        action_codes = [a.code for a in spec.actions]
        if len(set(action_codes)) != len(action_codes):
            raise ListSpecError(f"{where} repeats an action")
        for action in spec.actions:
            for code in rights_of(action.permission):
                _require_permission(permissions, code, f"{where} action")
            if action.tone == "negative" and action.confirm is None:
                raise ListSpecError(
                    f"{where} action {action.code!r} is red (negative) and has no "
                    "confirm: a destructive action states its effect"
                )
            if action.how is ActionKind.SHOW_SECRET and set(
                rights_of(action.permission)
            ) <= {
                spec.read,
                *(
                    code
                    for a in spec.actions
                    if a.how is not ActionKind.SHOW_SECRET
                    for code in rights_of(a.permission)
                ),
            }:
                raise ListSpecError(
                    f"{where} action {action.code!r} shows a secret and needs its "
                    "own permission"
                )

    _check_column_sources(manifests, catalogues)

    declared = tuple(DEFAULT_FIGURE_LEVELS if levels is None else levels)
    level_keys = [lv.key for lv in declared]
    if len(set(level_keys)) != len(level_keys):
        raise ListSpecError("the app declares a figure level twice")
    for figure in registry.figures():
        where = f"figure {figure.key!r} of module {registry.figure_owner(figure.key)!r}"
        if figure.level not in level_keys:
            raise ListSpecError(
                f"{where} names level {figure.level!r}, which the app does not "
                f"declare (it has {level_keys}); an app keeps every level its "
                "installed modules use"
            )
        try:
            target = registry.get(figure.list_code)
        except KeyError:
            raise ListSpecError(
                f"{where} names unknown list {figure.list_code!r}"
            ) from None
        _require_permission(permissions, figure.permission, where)
        _require_filters(figure.filters, list(target.filters), where)
        if figure.amount_column is not None:
            columns = {c.key for c in catalogues[target.columns][1].columns}
            if figure.amount_column not in columns:
                raise ListSpecError(
                    f"{where} totals unknown column {figure.amount_column!r}"
                )
            if not isinstance(target.reader, TotalsReader):
                raise ListSpecError(
                    f"{where} totals a column, but the reader of list "
                    f"{target.code!r} has no total(ctx, query, column) returning "
                    "an amount per currency"
                )
    return registry


#: How a list may draw a value of each type of a data object's column.
_DRAWN_AS: Final = {
    "text": ("text", "record_link", "status", "note"),
    "integer": ("number", "record_link"),
    "decimal": ("number",),
    "money": ("money",),
    "datetime": ("date",),
    "date": ("date",),
    "boolean": ("text", "status"),
    "choice": ("text", "status"),
}


def _check_column_sources(
    manifests: Sequence[AnyManifest],
    catalogues: Mapping[str, tuple[str, ColumnCatalogueSpec]],
) -> None:
    """A list column of a data object's field is that field: the data object owns
    its name, label and type, and the right to see it."""
    datasets = {d.code: d for m in manifests for d in getattr(m, "datasets", ())}
    for code, (_, catalogue) in sorted(catalogues.items()):
        if not catalogue.dataset:
            continue
        dataset = datasets.get(catalogue.dataset)
        if dataset is None:
            raise ListSpecError(
                f"column catalogue {code!r} shows unknown data {catalogue.dataset!r}"
            )
        sources = {column.name: column for column in dataset.columns}
        keys = {column.key for column in catalogue.columns}
        stray = [k for k in catalogue.own if k not in keys or k in sources]
        if stray:
            raise ListSpecError(
                f"column catalogue {code!r} names as its own {stray}: not its "
                "columns, or fields of its data"
            )
        for column in catalogue.columns:
            source = sources.get(column.key)
            if source is None:
                if column.key in catalogue.own:
                    continue
                raise ListSpecError(
                    f"column {column.key!r} of {code!r} is not a field of "
                    f"{dataset.code!r} and is not named as the list's own"
                )
            differs = []
            if column.label.default != source.label:
                differs.append("label")
            if column.label.message_id != source.label_id:
                differs.append("label id")
            if column.kind not in _DRAWN_AS[source.type]:
                differs.append("type")
            if column.permission != source.permission:
                differs.append("permission")
            if differs:
                raise ListSpecError(
                    f"column {column.key!r} of {code!r} differs from "
                    f"{dataset.code!r} in: {', '.join(differs)}"
                )


# -- a form's values -----------------------------------------------------------
@runtime_checkable
class RecordLookup(Protocol):
    """What ``clean_action_values`` asks to check a chosen record: does the id
    exist, for this tenant, and may this viewer read that kind. A missing record
    and a record the viewer may not read answer the same."""

    def exists(self, ctx: ListContext, kind: str, record_id: str) -> bool: ...


_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TICKED = frozenset({"1", "on", "true", "yes"})
EMAIL_MAX: Final[int] = 254
RECORD_ID_MAX: Final[int] = 64
UTC_ZONE: Final = ZoneInfo("UTC")


def _refuse(code: str, **params: object) -> FieldError:
    return FieldError(FIELD_ERROR_WORDS[code], {k: str(v) for k, v in params.items()})


def _check_field(
    ctx: ListContext, fld: ActionField, value: str, records: RecordLookup | None
) -> tuple[str | None, FieldError | None]:
    """``(clean value or None when left blank, refusal or None)``."""
    kind = fld.kind
    if "\x00" in value:
        return None, _refuse("not_text")
    if kind == "checkbox":
        ticked = value.lower() in _TICKED
        if fld.required and not ticked:
            return None, _refuse("required")
        return ("1" if ticked else "0"), None
    if not value:
        return None, (_refuse("required") if fld.required else None)
    if fld.value_type:
        try:
            value = read_value(fld.value_type, value, Formats(), decimals=fld.decimals)
        except ValueRefused as exc:
            code = {
                "invalid_date": "not_a_date",
                "too_many_decimals": "too_many_decimals",
            }.get(exc.code, "not_a_number")
            return None, _refuse(code, limit=fld.decimals or 0)
    if kind in ("text", "textarea", "email", "password"):
        limit = fld.max_length or (EMAIL_MAX if kind == "email" else None)
        if limit is not None and len(value) > limit:
            return None, _refuse("too_long", limit=limit)
        if kind == "email" and not _EMAIL.fullmatch(value):
            return None, _refuse("not_an_email")
    elif kind == "date":
        try:
            date.fromisoformat(value)
        except ValueError:
            return None, _refuse("not_a_date")
    elif kind == "datetime":
        try:  # the zone is the caller's; here only the writing is judged
            moment_of(value, UTC_ZONE)
        except ValueError:
            return None, _refuse("not_a_date")
    elif kind == "number":
        try:
            number = Decimal(value)
        except InvalidOperation:
            return None, _refuse("not_a_number")
        if not number.is_finite():
            return None, _refuse("not_a_number")
        if fld.min_value is not None and number < Decimal(fld.min_value):
            return None, _refuse("too_small", limit=fld.min_value)
        if fld.max_value is not None and number > Decimal(fld.max_value):
            return None, _refuse("too_large", limit=fld.max_value)
    elif kind == "select" and isinstance(fld.options, SearchedOptions):
        # looked up, not listed: there may be more than are offered at once
        if len(value) > RECORD_ID_MAX or not fld.options.named(ctx, [value]):
            return None, _refuse("not_offered")
    elif kind == "select":
        offered = (
            {str(v) for v, _ in fld.options(ctx)}
            if callable(fld.options)
            else {v for v, _ in fld.options}
        )
        if value not in offered:
            return None, _refuse("not_offered")
    elif kind == "record":
        assert fld.record is not None
        if (
            len(value) > RECORD_ID_MAX
            or records is None
            or not records.exists(ctx, fld.record, value)
        ):
            return None, _refuse("not_found")
    return value, None


def left_as_opened(kind: str, posted: str, opened: str) -> bool:
    """Whether a browser posting ``posted`` left a box of ``kind`` that opened
    with ``opened``."""
    if kind == "checkbox":
        ticked = ("1", "true", "on")
        return (posted.lower() in ticked) == (opened in ticked)
    if kind == "textarea":
        posted, opened = (
            text.replace("\r\n", "\n").replace("\r", "\n") for text in (posted, opened)
        )
        return posted in (opened, opened.removeprefix("\n"))
    return posted in (opened, opened.replace("\r", "").replace("\n", ""))


def clean_action_values(
    ctx: ListContext,
    action: ActionSpec,
    raw: Mapping[str, str],
    *,
    records: RecordLookup | None = None,
    record_id: str | None = None,
    kept: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The values an action may be given, checked field by field.

    A name the action does not declare is refused outright (``ActionRefused``:
    it is tampering, not a typo). Every other problem is collected and raised
    together as ``FieldErrors`` carrying what was typed, so the form can be drawn
    again with each error beside its field. A ``record`` field is refused when
    ``records`` is not given (closed). Blank optional fields are left out; a
    checkbox is always ``"1"`` or ``"0"``.

    ``kept``: what the record already holds in an optional ``record`` box this
    person was not shown, as the server read it (never as posted). It is carried
    on unchanged without asking whether they may read it.
    """
    fields = asked_fields(ctx, action, record_id)
    if set(raw) - {f.name for f in fields}:
        raise ActionRefused("undeclared_field")
    if action.offered is not None and any(
        # an unticked box sends nothing; anything else offered is posted
        f.name not in raw and f.kind != "checkbox" and f.name != REASON_FIELD_NAME
        for f in fields
    ):
        raise ActionRefused("undeclared_field")
    typed = {f.name: str(raw.get(f.name) or "") for f in fields}
    clean: dict[str, str] = {}
    errors: dict[str, FieldError] = {}
    same: Collection[str] = (
        () if action.untouched is None else action.untouched(ctx, record_id, raw)
    )
    # nothing to do: every box as it opened and no required question left empty
    idle = all(f.name in same for f in fields if f.name != REASON_FIELD_NAME) and (
        not any(f.always and f.required and not typed[f.name].strip() for f in fields)
    )
    for fld in fields:
        if fld.name in same and (idle or not fld.always):
            continue
        if kept and fld.name in kept and fld.kind == "record" and not fld.required:
            if action.untouched is None:  # otherwise left out means left as it is
                clean[fld.name] = kept[fld.name]
            continue
        value, error = _check_field(ctx, fld, typed[fld.name].strip(), records)
        # newly chosen; a form that opens with what is held checks it on saving
        if error is None and value and fld.kind == "record" and action.initial is None:
            error = _retired(ctx, fld.record, value, records)
        if error is not None:
            errors[fld.name] = error
        elif value is not None:
            clean[fld.name] = value
        elif action.untouched is not None:
            clean[fld.name] = ""
    if errors:
        raise FieldErrors(errors, typed)
    return clean


def _retired(
    ctx: ListContext, kind: str | None, value: str, records: RecordLookup | None
) -> FieldError | None:
    """A retired record can't be chosen anew: the refusal names it."""
    from dotmac_kernel.doctype_resource import retired_choice

    name = retired_choice(ctx, kind, value, records)
    if name is None:
        return None
    return FieldError(FIELD_ERROR_WORDS["retired"], {"name": name})


def action_initial(
    ctx: ListContext, action: ActionSpec, record: Mapping[str, Any]
) -> dict[str, str]:
    """The values an edit form opens with: the action's ``initial``, only for the
    fields it declares."""
    # ``record`` is the list's row: it has the record's id
    if action.initial is None:
        return {}
    given = action.initial(ctx, record)
    return {f.name: str(given[f.name]) for f in action.fields if f.name in given}


# -- the one route a list is served on -------------------------------------
LIST_SLOT_ATTR: Final[str] = "list_slot_code"
LIST_SLOT_DECLARED_ATTR: Final[str] = "list_slot_declared"
#: Where the app's workspace installs the page handler:
#: ``app.state.list_page_handler(request, list_code, db, tenant, party)``.
LIST_PAGE_HANDLER_ATTR: Final[str] = "list_page_handler"


def list_slot(router: Any, code: str, *, name: str, path: str, permission: str) -> None:
    """Register the one GET route a list is served on.

    A plain ``def`` route, marked with ``list_slot_code``, that calls the page
    handler the app's workspace installs on ``app.state``. The module imports no
    workspace and the kernel imports no UI package: the module says WHERE and for
    WHOM (``name`` is the ``ListSpec.route``, ``permission`` the list's read), the
    workspace says HOW. ``validate_list_slots`` checks the declaration against the
    list and against what is actually served.
    """
    from fastapi import Depends, Request
    from fastapi.responses import HTMLResponse

    from dotmac_kernel.deps import get_db, require_tenant
    from dotmac_kernel.web_deps import require_web_party, require_web_permission

    # The same dependencies the permission guard resolves (FastAPI caches them
    # per request), so the workspace never resolves session, tenant or person a
    # second way.
    def slot(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Any:
        handler = getattr(request.app.state, LIST_PAGE_HANDLER_ATTR, None)
        if handler is None:
            raise RuntimeError(f"no list page handler is installed for {code!r}")
        return handler(request, code, db, tenant, party)

    # This module postpones annotations, and the names above are local: give
    # FastAPI the real classes, or it reads ``request`` as a query parameter.
    from sqlalchemy.orm import Session as _Session

    slot.__annotations__ = {
        "request": Request,
        "db": _Session,
        "tenant": Any,
        "party": Any,
        "return": Any,
    }
    slot.__name__ = "list_slot_" + re.sub(r"\W", "_", code)
    setattr(slot, LIST_SLOT_ATTR, code)
    setattr(slot, LIST_SLOT_DECLARED_ATTR, (name, path, permission))
    router.add_api_route(
        path,
        slot,
        methods=["GET"],
        name=name,
        response_class=HTMLResponse,
        include_in_schema=False,
        dependencies=[Depends(require_web_permission(permission))],
    )


def validate_list_slots(
    app: Any, registry: ListRegistry, *, unselected: Collection[str] = ()
) -> None:
    """Fail the start unless every installed list has exactly one slot, each slot
    belongs to an installed list on that list's route and read permission, no
    other route serves the same path, and a page handler is installed."""
    from dotmac_kernel.effective_routes import iter_effective_routes

    slots: dict[str, list[Any]] = {}
    served = list(iter_effective_routes(app.routes))
    for route in served:
        endpoint = getattr(route.original, "endpoint", None)
        code = getattr(endpoint, LIST_SLOT_ATTR, None)
        if code is not None:
            slots.setdefault(str(code), []).append(route)
    known = {spec.code for spec in registry.lists()}
    stray = sorted(set(slots) - known)
    if stray:
        raise ListSpecError(f"list slot(s) {stray} belong to no installed list")
    for spec in registry.lists():
        found = slots.get(spec.code, [])
        if not found and spec.code in unselected:
            continue  # its slot is on a surface the assembly does not serve
        if len(found) != 1:
            raise ListSpecError(
                f"list {spec.code!r} needs exactly one list_slot, found {len(found)}"
            )
        route = found[0]
        name, path, permission = getattr(
            route.original.endpoint, LIST_SLOT_DECLARED_ATTR
        )
        if name != spec.route:
            raise ListSpecError(
                f"list {spec.code!r} is served on route {name!r}, but its "
                f"declaration says {spec.route!r}"
            )
        if permission != spec.read:
            raise ListSpecError(
                f"list {spec.code!r} slot requires {permission!r}, but the list's "
                f"read permission is {spec.read!r}"
            )
        if not str(route.path).endswith(path):
            raise ListSpecError(
                f"list {spec.code!r} slot is mounted at {route.path!r}, not {path!r}"
            )
        clash = [
            other
            for other in served
            if other is not route
            and other.path == route.path
            and "GET" in (other.methods or ())
        ]
        if clash:
            raise ListSpecError(
                f"another route also serves GET {route.path!r}, the list "
                f"{spec.code!r} slot"
            )
    if slots and getattr(app.state, LIST_PAGE_HANDLER_ATTR, None) is None:
        raise ListSpecError(
            "lists are declared but no list page handler is installed: set "
            "ProductAssemblySpec.list_page_handler (the staff workspace provides it)"
        )


# -- the caps, as settings ---------------------------------------------------
LISTS_DOMAIN: Final[SettingDomain] = SettingDomain("lists")

BULK_BOOKING_CAP: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="bulk_booking_cap",
    value_type=SettingValueType("integer"),
    default=100,
    min_value=1,
    max_value=1000,
    label="Most bookings at once",
    description="Most records one press may approve or book together.",
)

BULK_CAP: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="bulk_cap",
    value_type=SettingValueType("integer"),
    default=200,
    min_value=1,
    max_value=5000,
    label="Largest bulk change",
    description="Most records one bulk action may change at once.",
)
EXPORT_ROW_LIMIT: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="export_row_limit",
    value_type=SettingValueType("integer"),
    default=100_000,
    min_value=1,
    max_value=1_000_000,
    label="Largest export",
    description=(
        "Most rows one export may hold. Above it the export is refused and asks "
        "for a narrower filter; it is never cut short."
    ),
)
BULK_TOKEN_TTL_SECONDS: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="bulk_token_ttl_seconds",
    value_type=SettingValueType("integer"),
    default=600,
    min_value=30,
    max_value=3600,
    label="Bulk confirmation lifetime",
    description="How long a previewed bulk change may be confirmed (seconds).",
)
BULK_EACH_CAP: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="bulk_each_cap",
    value_type=SettingValueType("integer"),
    default=25,
    min_value=0,
    max_value=25,
    label="Most records saved one by one at once",
    description=(
        "Most records one press may change where each is saved by itself, such as "
        "voiding invoices. 0 switches such presses off."
    ),
)
REQUEST_KEY_HOURS: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="request_key_hours",
    value_type=SettingValueType("integer"),
    default=24,
    min_value=1,
    max_value=720,
    label="Repeat protection (hours)",
    description="How long a sent form is remembered so it cannot run twice.",
)
ACTION_REASON_REQUIRED: SettingSpec[bool] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="change_reason_required",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Reason for changes",
    description="Ask for a reason when a record is changed.",
)
HELP_ACTION_LIMIT: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="help_limit_per_minute",
    value_type=SettingValueType("integer"),
    default=10,
    min_value=1,
    max_value=600,
    label="Tests and resends per minute",
    description="Most times one person may run one such action in a minute.",
)
PORTAL_SEND_LIMIT: SettingSpec[int] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="portal_send_limit_per_hour",
    value_type=SettingValueType("integer"),
    default=10,
    min_value=1,
    max_value=600,
    label="Records one portal person may send per hour",
    description="Most records of a kind one signed-in outsider may send in an hour.",
)
#: The one switch of each kind of outsider. A portal the app mounts answers as
#: if it did not exist while its switch is off. All start shut; step
#: 0078_customer_portal_kept keeps open the portal customers already use.
PORTAL_OPEN: Final[dict[str, SettingSpec[bool]]] = {
    who: SettingSpec(
        domain=LISTS_DOMAIN,
        key=f"portal_open_{who}",
        value_type=SettingValueType("boolean"),
        default=False,
        label=label,
        description="Off: the pages answer as if they did not exist.",
    )
    for who, label in (
        ("customer", "Customer portal open"),
        ("reseller", "Reseller portal open"),
        ("installer", "Contractor portal open"),
        ("visitor", "Website visitors may write in"),
    )
}
#: What a supplier's person sees beside signing in at all; two modules show it.
SUPPLIERS_SEE: Final[SettingSpec[bool]] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="portal_suppliers_see",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Suppliers see quotes, orders and bills",
    description="Off: their pages show none of them.",
)
register_specs(
    [
        SUPPLIERS_SEE,
        *PORTAL_OPEN.values(),
        BULK_CAP,
        BULK_BOOKING_CAP,
        BULK_EACH_CAP,
        EXPORT_ROW_LIMIT,
        BULK_TOKEN_TTL_SECONDS,
        ACTION_REASON_REQUIRED,
        HELP_ACTION_LIMIT,
        REQUEST_KEY_HOURS,
        PORTAL_SEND_LIMIT,
    ]
)


def _require_permission(
    permissions: PermissionCatalogue, code: str, where: str
) -> None:
    if not permissions.is_declared(code):
        raise ListSpecError(f"{where} names undeclared permission {code!r}")


def _require_filters(
    named: Mapping[str, str] | Collection[str],
    known: Sequence[str] | Sequence[FilterSpec],
    where: str,
) -> None:
    flts = {f.key: f for f in known if isinstance(f, FilterSpec)}
    keys = list(flts) if flts else [str(k) for k in known]
    unknown = sorted(set(named) - set(keys))
    if unknown:
        raise ListSpecError(f"{where} names unknown filter(s) {unknown}")
    if isinstance(named, Mapping):
        for key, value in named.items():
            offered = flts[key].static_values() if key in flts else None
            if offered is not None and str(value) not in offered:
                raise ListSpecError(
                    f"{where} filters {key!r} by {value!r}, which the filter does "
                    f"not offer ({list(offered)})"
                )


__all__ = [
    "ACTION_REASON_REQUIRED",
    "ACTION_WORDS",
    "ActionKind",
    "HELP_ACTION_LIMIT",
    "KIND_RULES",
    "OWN_CODE_FIELD",
    "KindRules",
    "REASON_FIELD_NAME",
    "REASON_MAX",
    "STAFF",
    "REQUEST_KEY_HOURS",
    "Rights",
    "purpose_key",
    "rights_of",
    "asked_fields",
    "counted_seal",
    "derived_version",
    "BULK_BOOKING_CAP",
    "BULK_CAP",
    "BULK_EACH_CAP",
    "BULK_TOKEN_TTL_SECONDS",
    "EXPORT_ROW_LIMIT",
    "DEFAULT_FIGURE_LEVELS",
    "FIELD_KINDS",
    "LineRow",
    "FIGURE_KINDS",
    "ACTION_PLACES",
    "FIELD_ERROR_WORDS",
    "ActionCommand",
    "ActionContext",
    "ActionField",
    "ActionRefused",
    "SaidRefusal",
    "ActionSpec",
    "AppliesTo",
    "FigureLevel",
    "FigureSpec",
    "FilterSpec",
    "LIST_PAGE_HANDLER_ATTR",
    "LIST_SLOT_ATTR",
    "FILTER_KINDS",
    "FieldError",
    "FieldErrors",
    "FilterRefused",
    "InitialFn",
    "action_field_options",
    "ListContext",
    "ListReader",
    "ListRegistry",
    "ListSpec",
    "LISTS_DOMAIN",
    "ListSpecError",
    "RecordChanged",
    "Worked",
    "RecordLookup",
    "SORT_DIRECTIONS",
    "TabSpec",
    "TotalsReader",
    "action_initial",
    "clean_action_values",
    "filter_options",
    "list_slot",
    "read_filters",
    "validate_list_slots",
    "validate_lists",
]
