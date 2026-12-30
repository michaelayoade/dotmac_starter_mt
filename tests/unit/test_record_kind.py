"""What a record kind refuses at the start, and what it unfolds into."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.dataset_query import field
from dotmac_kernel.dataset_query import field as dataset_field
from dotmac_kernel.datasets import (
    CHANGE,
    FILE,
    FILTER,
    FORM,
    LIST,
    SEARCH,
    SORT,
    TABS,
    ColumnType,
)
from dotmac_kernel.lists import (
    ACTION_REASON_REQUIRED,
    FIELD_ERROR_WORDS,
    LISTS_DOMAIN,
    ActionField,
    ActionSpec,
    FieldErrors,
    ListSpecError,
)
from dotmac_kernel.record_kind import form
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from dotmac_kernel.web_surfaces import LocalizedText as T

from tests.record_kind_examples import (
    BILLING,
    PRICE,
    WRITE,
    Payee,
    Plan,
    payee_data,
    payee_data_filters,
    payee_fields,
    payee_kind,
    plan_data,
    plan_kind,
)


def _command(*args: Any) -> None:
    return None


START = ACTION_REASON_REQUIRED
SECRET_SETTING: SettingSpec[str] = SettingSpec(
    domain=LISTS_DOMAIN,
    key="probe_secret_start",
    value_type=SettingValueType("string"),
    default="",
    label="A key",
    is_secret=True,
)
register_specs([SECRET_SETTING])


def _now(ctx: Any, record_id: str) -> dict[str, str]:
    return {}


def _ask(name: str) -> tuple[ActionField, ...]:
    return (ActionField(name, T(f"probe.{name}", name)),)


def test_the_two_examples_unfold_into_a_list() -> None:
    payees = payee_kind()
    spec = payees.declared.spec
    assert (spec.code, spec.route) == ("probe.payees", "probe_payees_list")
    assert [f.key for f in spec.filters] == ["payee_type", "is_active"]
    assert [tab.code for tab in spec.tabs] == ["active", "all"]
    columns = {c.key: c for c in payees.declared.catalogue.columns}
    assert "notes" in columns and not columns["notes"].default
    assert columns["name"].default and columns["name"].sortable
    assert plan_kind().declared.spec.code == "probe.plans"


def _with(**changed: Any) -> Any:
    return payee_data(fields=payee_fields(**changed))


@pytest.mark.parametrize(
    ("why", "build"),
    [
        ("path of its own", lambda: payee_kind(address="finance/payees")),
        (
            "opens a new record only",
            lambda: payee_kind(change=form(WRITE, _command, start={"name": START})),
        ),
        (
            "not on the create form",
            lambda: payee_kind(create=form(WRITE, _command, start={"x": START})),
        ),
        (
            "not a registered setting",
            lambda: payee_kind(create=form(WRITE, _command, start={"name": "x"})),
        ),
        ("path of its own", lambda: payee_kind(address="/finance/payees/")),
        ("path of its own", lambda: payee_kind(address="/finance/{id}")),
        (
            "names its records",
            lambda: payee_kind(payee_data(title=None, order=())),
        ),
        (
            "no declared shape",
            lambda: payee_kind(
                _with(
                    extra=field(
                        "extra", Payee.extra, "Extra", label_id="p.x", uses=LIST
                    )
                )
            ),
        ),
        ("no form is declared", lambda: payee_kind(create=None)),
        ("no form is declared", lambda: payee_kind(change=None)),
        ("not a right", lambda: payee_kind(create=form("", _command))),
        ("not a right", lambda: payee_kind(create=form((WRITE, ""), _command))),
        ("needs a command", lambda: payee_kind(create=form(WRITE, None))),
        (
            "named like a field",
            lambda: payee_kind(
                change=form(WRITE, _command, ask=_ask("notes"), now=_now)
            ),
        ),
        (
            "named like a secret",
            lambda: payee_kind(
                change=form(WRITE, _command, ask=_ask("api_key"), now=_now)
            ),
        ),
        (
            "asks a question twice",
            lambda: payee_kind(
                change=form(WRITE, _command, ask=_ask("why") + _ask("why"), now=_now)
            ),
        ),
        (
            "opens the questions of a change",
            lambda: payee_kind(create=form(WRITE, _command, now=_command)),
        ),
        (
            "a date and time",
            lambda: payee_kind(
                _with(
                    seen_at=field(
                        "seen_at",
                        Payee.seen_at,
                        "Seen",
                        type=ColumnType.DATETIME,
                        label_id="p.s",
                        uses=CHANGE,
                    )
                )
            ),
        ),
        (
            "not a column a form can write",
            lambda: payee_kind(
                _with(
                    shout=field(
                        "shout",
                        Payee.name + "!",
                        "Shout",
                        label_id="p.h",
                        private=False,
                        uses=CHANGE,
                    )
                )
            ),
        ),
        (
            "not typed by a person",
            lambda: payee_kind(
                _with(
                    id=field("id", Payee.id, "Id", label_id="p.i", uses=LIST | CHANGE)
                )
            ),
        ),
        (
            "are not filters of the data",
            lambda: payee_kind(filters=(_stray_filter(),)),
        ),
    ],
)
def test_a_declaration_that_could_not_work_does_not_start(why: str, build: Any) -> None:
    with pytest.raises((ListSpecError, ValueError), match=why):
        build()


def _stray_filter() -> Any:
    from dotmac_kernel.lists import FilterSpec

    return FilterSpec("nothing", T("p.n", "Nothing"))


def _new(kind: Any) -> Any:
    return next(a for a in kind.declared.spec.actions if a.code == "create")


def test_a_new_record_needs_the_rights_of_its_required_fields() -> None:
    plain = _new(payee_kind())
    assert plain.on == "list" and plain.permission == (WRITE,)
    assert plain.label.default == "New Payee"
    # a required field only a price holder may set: nobody else could complete
    guarded = _with(
        name=field(
            "name",
            Payee.name,
            "Payee name",
            label_id="probe_payee.name",
            private=False,
            change_permission=PRICE,
            uses=LIST | FORM | FILE | SEARCH | SORT,
        )
    )
    assert _new(payee_kind(guarded)).permission == (WRITE, PRICE)


def test_a_field_with_a_default_is_not_required_on_a_new_record() -> None:
    fields = {f.name: f for f in _new(payee_kind()).fields}
    assert fields["name"].required and not fields["is_active"].required


def _plan(name: str, **options: Any) -> Any:
    options.setdefault("uses", LIST | FORM)
    extra = field(name, getattr(Plan, name), name, label_id=f"p.{name}", **options)
    return plan_kind(plan_data(extra))


async def _later(ctx: Any, values: Any) -> None:
    return None


def _filtering(*keep: str) -> Any:
    return payee_data(filters=tuple(f for f in payee_data_filters() if f.name in keep))


@pytest.mark.parametrize(
    ("why", "build"),
    [
        (
            "no filter searches",
            lambda: payee_kind(_filtering("payee_type", "is_active")),
        ),
        ("no filter reads", lambda: payee_kind(_filtering("q", "payee_type"))),
        ("is a link", lambda: _plan("owner_id")),
        ("set by the server", lambda: _plan("tenant_id")),
        ("set by the server", lambda: _plan("created_by")),
        ("worked out by the database", lambda: _plan("twice", type=ColumnType.INTEGER)),
        (
            "can't be stored",
            lambda: payee_kind(
                _with(
                    payee_type=field(
                        "payee_type",
                        Payee.payee_type,
                        "Type",
                        label_id="p.t",
                        type=ColumnType.CHOICE,
                        choices=(("x" * 21, T("p.x", "X")),),
                        uses=LIST | FORM | FILE | FILTER | TABS,
                    )
                )
            ),
        ),
        (
            "declared text",
            lambda: payee_kind(
                _with(
                    rank=field(
                        "rank",
                        Payee.rank,
                        "Rank",
                        type=ColumnType.TEXT,
                        label_id="p.r",
                        uses=LIST | FORM,
                    )
                )
            ),
        ),
        (
            "named like a column",
            lambda: payee_kind(
                change=form(WRITE, _command, ask=_ask("seen_at"), now=_now)
            ),
        ),
        ("takes", lambda: payee_kind(create=form(WRITE, lambda ctx: None))),
        ("takes", lambda: payee_kind(change=form(WRITE, lambda ctx, values: None))),
        ("may not be async", lambda: payee_kind(create=form(WRITE, _later))),
        (
            "declared word",
            lambda: payee_kind(create=form(WRITE, _command, refusals=("no",))),
        ),
    ],
)
def test_a_wrong_declaration_is_refused_at_the_start(why: str, build: Any) -> None:
    with pytest.raises(ListSpecError, match=why):
        build()


def _term(*values: str) -> Any:
    return _plan(
        "term",
        type=ColumnType.CHOICE,
        choices=tuple((v, T(f"p.{v.lower()}", v)) for v in values),
    )


def test_an_enum_column_is_chosen_by_value() -> None:
    assert _term("month", "year")
    with pytest.raises(ListSpecError, match="can't be stored"):
        _term("MONTHLY")


@pytest.mark.parametrize(
    ("why", "build"),
    [
        (
            "secret",
            lambda: payee_kind(
                create=form(WRITE, _command, start={"name": SECRET_SETTING})
            ),
        ),
        (
            "holds",
            lambda: payee_kind(create=form(WRITE, _command, start={"name": START})),
        ),
        (
            "opens its questions",
            lambda: payee_kind(change=form(WRITE, _command, ask=_ask("why"))),
        ),
        ("use action", lambda: payee_kind(actions=(ActionSpec,))),
    ],
)
def test_a_start_a_question_or_an_action_that_could_not_work(
    why: str, build: Any
) -> None:
    with pytest.raises(ListSpecError, match=why):
        build()


def _priced(sent: list[Any]) -> Any:
    def made(ctx: Any, values: Any) -> Any:
        sent.append(values)
        return uuid.uuid4()

    kind = plan_kind(create=form((WRITE, BILLING), made))
    return _new(kind).command


EVERY = SimpleNamespace(can=lambda right: True, db=None)


@pytest.mark.parametrize(
    ("currency", "price", "said"),
    [
        ("NGN", "1.234", "too_many_decimals"),
        ("JPY", "1.5", "too_many_decimals"),
        ("", "1.00", "no_currency"),
        ("12", "1.00", "no_currency"),
    ],
)
def test_money_is_held_to_the_decimals_of_its_currency(
    currency: str, price: str, said: str
) -> None:
    sent: list[Any] = []
    values = {"name": "A", "speed": "1", "currency": currency, "price": price}
    with pytest.raises(FieldErrors) as refused:
        _priced(sent)(EVERY, "", values, "")
    assert refused.value.errors["price"].word == FIELD_ERROR_WORDS[said]
    assert sent == []


def test_money_within_its_currency_arrives_as_a_decimal() -> None:
    sent: list[Any] = []
    values = {"name": "A", "speed": "1", "currency": "NGN", "price": "1.20"}
    _priced(sent)(EVERY, "", values, "")
    assert sent[0]["price"] == Decimal("1.20")


def test_money_with_no_currency_declared_does_not_start() -> None:
    with pytest.raises(ListSpecError, match="names no currency"):
        plan_kind(plan_data(currencies={}))
    money = ActionField("fee", T("probe.fee", "Fee"), kind="number", value_type="money")
    with pytest.raises(ListSpecError, match="names no currency"):
        payee_kind(change=form(WRITE, _command, ask=(money,), now=_now))


def test_a_form_field_reads_its_type_words_and_choices_from_the_column() -> None:
    term = dataset_field("term", Plan.term, uses=LIST | FORM).column
    assert (term.type, term.label) == (ColumnType.CHOICE, "Term")
    assert [value for value, _ in term.choices] == ["month", "year"]
    speed = dataset_field("speed", Plan.speed, uses=FORM).column
    assert speed.type is ColumnType.INTEGER
    price = dataset_field("price", Plan.price, uses=FORM).column
    assert price.type is ColumnType.DECIMAL
    # a field that is on no form is declared as before
    assert dataset_field("speed", Plan.speed, uses=LIST).column.type is ColumnType.TEXT
    assert plan_kind(plan_data(dataset_field("term", Plan.term, uses=LIST | FORM)))


def test_a_form_field_without_a_message_id_gets_its_columns() -> None:
    kind = plan_kind(
        plan_data(dataset_field("term", Plan.term, "Term", uses=LIST | FORM))
    )
    labels = {f.name: f.label.message_id for f in _new(kind).fields}
    assert labels["term"] == "probe_plan.term"
