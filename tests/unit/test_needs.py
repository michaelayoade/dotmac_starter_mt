"""When a field or a relationship is needed. Written new, not run."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import sqlalchemy as sa
from dotmac_kernel import (
    commands,
    doctype,
    doctype_resource,
    needs,
    needs_net,
    record_actions,
    record_kind,
    settings_resolver,
    still_missing,
    write_rules,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    Record,
    action,
    choice,
    flag,
    kind,
    must,
    none,
    outsider_action,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, FieldErrors, ListSpecError, SaidRefusal
from dotmac_kernel.models import MissingNote
from dotmac_kernel.needs import (
    Incomplete,
    Missing,
    blank,
    blank_texts,
    held_in,
    missing,
    together,
)
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_models import SettingValueType
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_records import company_needs
from dotmac_records import own_fields as own
from dotmac_records.models import PickList, PickValue, RecordField, RecordFieldValue
from sqlalchemy import create_engine
from sqlalchemy.orm import Mapped, Session

TENANT, ACTOR, RECORD = uuid.uuid4(), str(uuid.uuid4()), uuid.uuid4()
KIND = "ticketing.ticket"


@pytest.mark.parametrize("value", [None, "", "   ", "\n\t", [], ()])
def test_nothing_and_only_spaces_are_blank(value: object) -> None:
    assert blank(value)


@pytest.mark.parametrize("value", [0, False, 0.0, "0", "No", " x ", [0]])
def test_zero_and_no_are_values(value: object) -> None:
    assert not blank(value)


_TABLE = sa.Table(
    "needed_texts",
    sa.MetaData(),
    sa.Column("name", sa.String(50), nullable=False),
    sa.Column("note", sa.String(50)),
    sa.Column("code", sa.String(50), nullable=False, server_default=""),
)


def test_only_spaces_in_a_needed_text_is_refused() -> None:
    assert blank_texts(_TABLE, {"name": "   "}) == ("name",)


def test_a_text_that_may_be_empty_is_left_alone() -> None:
    assert blank_texts(_TABLE, {"note": "", "code": ""}) == ()


def test_a_needed_text_emptied_by_editing_is_refused() -> None:
    held = SimpleNamespace(name="Before")
    assert blank_texts(_TABLE, {"name": ""}, held) == ("name",)


def test_a_needed_text_left_empty_as_it_was_is_not_judged() -> None:
    held = SimpleNamespace(name="")
    assert blank_texts(_TABLE, {"name": ""}, held) == ()


def _answers(values: dict[str, Any], *, optional: tuple[str, ...] = ()) -> None:
    step = action(
        "send",
        "Send",
        right="zz.zz_head.send",
        from_states=("draft",),
        ask={"reference": text("Reference", 50)},
        optional=optional,
    )
    record_actions._check_answers(
        None,
        _SENT,
        step,
        uuid.uuid4(),
        values,  # type: ignore[arg-type]
    )


def test_an_answer_of_only_spaces_is_refused() -> None:
    with pytest.raises(FieldErrors):
        _answers({"reference": "   "})


def test_an_answer_is_accepted() -> None:
    _answers({"reference": "A-1"})


def test_an_optional_answer_may_be_left_empty() -> None:
    _answers({"reference": ""}, optional=("reference",))


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(own, "write_audit_event", lambda db, **k: None)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_records": None}},
    )
    for model in (PickList, PickValue, RecordField, RecordFieldValue):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _own(db: Session) -> SimpleNamespace:
    own.add_field(
        db,
        tenant_id=TENANT,
        actor_id=ACTOR,
        record_type=KIND,
        label="Meter",
        kind="text",
        outside=frozenset(),
        used_names=frozenset(),
        panels=frozenset(),
        required=True,
    )
    return SimpleNamespace(
        db=db, tenant_id=TENANT, actor_id=ACTOR, now=datetime.now(UTC)
    )


def test_an_own_field_made_later_leaves_an_old_record_usable(db: Session) -> None:
    ctx = _own(db)
    assert not own._save(ctx, KIND, RECORD, {"own_meter": ""}, False)


def test_an_own_field_is_needed_on_a_new_record(db: Session) -> None:
    ctx = _own(db)
    with pytest.raises(FieldErrors):
        own._save(ctx, KIND, RECORD, {"own_meter": "  "}, True)


def test_a_filled_own_field_cannot_be_emptied(db: Session) -> None:
    ctx = _own(db)
    assert own._save(ctx, KIND, RECORD, {"own_meter": "M-7"}, True)
    with pytest.raises(FieldErrors):
        own._save(ctx, KIND, RECORD, {"own_meter": ""}, False)


def test_an_owners_sentence_is_a_word_a_screen_can_draw() -> None:
    refusal = SaidRefusal("Say why it goes back.")
    assert refusal.word is not None
    assert refusal.word.default == "Say why it goes back."


# ── the words and what is refused at start ──────────────────────────────────


#: what ``_check_answers`` reads of a record: the types of what a step writes
_SENT: Any = SimpleNamespace(
    __table__=sa.Table(
        "zz_sent",
        sa.MetaData(),
        sa.Column("until", sa.Date),
        sa.Column("agreed", sa.Boolean),
    )
)


def test_a_yes_or_no_left_unticked_is_an_answer() -> None:
    step = action(
        "confirm",
        "Confirm",
        right="zz.zz_head.confirm",
        from_states=("on",),
        sets=("agreed",),
    )
    record_actions._check_answers(None, _SENT, step, uuid.uuid4(), {})


def _pause(*, optional: tuple[str, ...] = ()) -> Any:
    return action(
        "pause",
        "Pause",
        right="zz.zz_head.pause",
        from_states=("on",),
        to="paused",
        sets=("until",),
        optional=optional,
    )


def test_an_action_without_its_date_is_refused() -> None:
    with pytest.raises(FieldErrors) as refused:
        record_actions._check_answers(None, _SENT, _pause(), uuid.uuid4(), {})
    assert set(refused.value.errors) == {"until"}


def test_an_action_with_its_date_passes() -> None:
    record_actions._check_answers(
        None, _SENT, _pause(), uuid.uuid4(), {"until": date(2027, 1, 1)}
    )


def test_a_field_the_owner_names_optional_may_be_left() -> None:
    record_actions._check_answers(
        None, _SENT, _pause(optional=("until",)), uuid.uuid4(), {}
    )


def test_a_field_not_written_cannot_be_named_optional() -> None:
    with pytest.raises(KindError):
        _pause(optional=("since",))


@pytest.mark.parametrize(
    "said",
    [
        lambda: must(),
        lambda: must("lines:zz_row"),  # a count names its action
        lambda: must("name", "lines:zz_row", at="send"),
        lambda: must("name", least=2),
        lambda: must("name", when=(("name", "like", "x"),)),
    ],
)
def test_a_need_that_says_nothing_clear_is_refused(said: Any) -> None:
    with pytest.raises(ValueError):
        said()


@pytest.fixture
def declare() -> Iterator[Any]:
    # a refused declaration is registered already, so forget whatever is new
    before = {cls for _, cls in doctype._KINDS.values()}

    def build(
        *wanted: Any, shown: tuple[Any, ...] = (), acts: tuple[Any, ...] = ()
    ) -> type:
        class Need(Record):
            __tablename__ = "zz_needs"
            __table_args__: ClassVar = {"schema": "mod_zz"}
            __kind__ = kind(
                "zz_need",
                "Need",
                read="zz.zz_need.read",
                change="zz.zz_need.change",
                lifecycle=none("a test"),
                sees=EVERYONE_WITH_THE_RIGHT,
                must=wanted,
                shown=shown,
                acts=acts,
            )
            name: Mapped[str] = text("Name", 50, uses=Use.LIST | Use.CREATE)
            phone: Mapped[str | None] = text("Phone", 50, uses=Use.CREATE)
            agreed: Mapped[bool] = flag("Agreed", False, uses=Use.CREATE)
            hidden_note: Mapped[str | None] = text("Note", 50, uses=Use.LIST)

        return Need

    yield build
    for cls in [c for _, c in doctype._KINDS.values() if c not in before]:
        doctype.forget(cls)


def test_a_need_of_a_field_is_accepted(declare: Any) -> None:
    assert declare(must("phone")).__kind__.must[0].names == ("phone",)


@pytest.mark.parametrize(
    "need",
    [
        must("unknown"),
        must("phone", at="no_such_action"),
        must("agreed"),  # yes or no is never empty
        must("hidden_note"),  # no form fills it
        must("phone", when=(("unknown", "is", "x"),)),
    ],
)
def test_a_need_that_could_never_be_met_is_refused(declare: Any, need: Any) -> None:
    with pytest.raises(KindError):
        declare(need)


@pytest.mark.parametrize(
    "need",
    [
        must("lines:zz_no_such", at="no_such.zz_need.send"),
        must("zz_no_such.parent_id", at="no_such.zz_need.send"),
    ],
)
def test_a_count_of_no_kind_is_a_fault_at_start(declare: Any, need: Any) -> None:
    declare(need)
    with pytest.raises(KindError, match="zz_no_such"):
        doctype.check_kinds()


def test_a_count_in_a_module_that_is_not_installed_is_passed_over(
    declare: Any,
) -> None:
    declare(must("lines:zz_absent.zz_no_such", at="no_such.zz_need.send"))
    doctype.check_kinds()


# ── what is missing ─────────────────────────────────────────────────────────


@pytest.fixture
def lead() -> Iterator[type]:
    """A record with each kind of need of a field."""

    class Stage(StrEnum):
        NEW = "new"
        ON = "on"
        PAUSED = "paused"

    class Lead(Record):
        __tablename__ = "zz_leads"
        __table_args__: ClassVar = {"schema": "mod_zz"}
        __kind__ = kind(
            "zz_lead",
            "Lead",
            read="zz.zz_lead.read",
            change="zz.zz_lead.change",
            lifecycle=steps(
                "status",
                start="new",
                actions=(
                    action(
                        "activate",
                        "Activate",
                        right="zz.zz_lead.activate",
                        from_states=("new",),
                        to="on",
                    ),
                    action(
                        "pause",
                        "Pause",
                        right="zz.zz_lead.pause",
                        from_states=("on",),
                        to="paused",
                    ),
                ),
            ),
            sees=EVERYONE_WITH_THE_RIGHT,
            must=(
                must("phone", "email", at="activate"),
                must("company_number", when=(("business", "is", True),)),
                must("tax_account", when=(("tax", "greater", 0),)),
            ),
        )
        name: Mapped[str] = text("Name", 50, uses=Use.LIST | Use.CREATE)
        phone: Mapped[str | None] = text("Phone", 50, uses=Use.CREATE | Use.CHANGE)
        email: Mapped[str | None] = text("E-mail", 50, uses=Use.CREATE | Use.CHANGE)
        business: Mapped[bool] = flag("Business", False, uses=Use.CREATE)
        company_number: Mapped[str | None] = text(
            "Company number", 50, uses=Use.CREATE | Use.CHANGE
        )
        tax: Mapped[int] = whole("Tax", uses=Use.CREATE | Use.CHANGE)
        tax_account: Mapped[str | None] = text(
            "Tax account", 50, uses=Use.CREATE | Use.CHANGE
        )
        status: Mapped[Stage] = choice(
            "Status", Stage, default=Stage.NEW, uses=Use.LIST
        )

    yield Lead
    doctype.forget(Lead)


CTX = SimpleNamespace(db=None, tenant_id=TENANT, audience="staff", can=lambda _: True)


def _lead(**held: object) -> SimpleNamespace:
    said: dict[str, object] = {
        "id": uuid.uuid4(),
        "status": "new",
        "phone": None,
        "email": None,
        "business": False,
        "company_number": None,
        "tax": 0,
        "tax_account": None,
    }
    return SimpleNamespace(**(said | held))


def _lacks(model: type, row: Any, step: str = "", **given: object) -> set[str]:
    found = missing(CTX, model, row, step, given)
    return {name for one in found for name in one.names}


def test_one_of_several_is_needed_before_its_step(lead: type) -> None:
    assert _lacks(lead, _lead(), "activate") == {"phone", "email"}
    assert not _lacks(lead, _lead(email="a@example.org"), "activate")


def test_a_need_of_a_step_is_not_asked_when_saving(lead: type) -> None:
    assert not _lacks(lead, None, name="A")


def test_what_is_typed_at_the_step_counts(lead: type) -> None:
    assert not _lacks(lead, _lead(), "activate", phone="0800")


def test_only_spaces_do_not_meet_a_need(lead: type) -> None:
    assert _lacks(lead, _lead(phone="   "), "activate") == {"phone", "email"}


def test_a_condition_asks_only_when_it_holds(lead: type) -> None:
    assert not _lacks(lead, None, business=False)
    assert _lacks(lead, None, business=True) == {"company_number"}
    assert not _lacks(lead, None, business=True, company_number="RC-1")


def test_zero_is_a_value_and_no_amount_to_ask_for(lead: type) -> None:
    assert not _lacks(lead, None, tax=0)
    assert _lacks(lead, None, tax=5) == {"tax_account"}


def test_an_old_record_stays_usable_until_its_part_changes(lead: type) -> None:
    old = _lead(business=True)
    assert not _lacks(lead, old, name="B")
    assert not _lacks(lead, old, company_number="")
    assert _lacks(lead, old, business=True, tax=1) == {"tax_account"}


def test_a_needed_field_cannot_be_emptied_in_a_status_that_holds_it(
    lead: type,
) -> None:
    held = _lead(status="on", phone="0800")
    assert _lacks(lead, held, phone="") == {"phone", "email"}
    assert not _lacks(lead, _lead(phone="0800"), phone="")  # still new


def test_a_status_holds_what_every_way_there_asks(lead: type) -> None:
    life = lead.__kind__.lifecycle
    assert held_in(life, lead.__kind__.must[0]) == {"on", "paused"}


def test_the_jobs_own_step_is_no_way_round_a_need_at_a_step() -> None:
    def one(code: str, job_only: bool) -> SimpleNamespace:
        return SimpleNamespace(
            code=code, from_states=("new",), to="suspended", job_only=job_only
        )

    life = SimpleNamespace(
        start="new", actions=(one("suspend", False), one("set_suspended", True))
    )
    assert held_in(life, SimpleNamespace(at=("suspend",))) == {"suspended"}


def test_a_save_that_lacks_something_is_said_at_the_fields(lead: type) -> None:
    with pytest.raises(FieldErrors) as refused:
        doctype_resource.refuse_missing(
            missing(CTX, lead, None, "", {"business": True})
        )
    error = refused.value.errors["company_number"]
    assert error.word.default.format(**error.params) == "Company number is needed."


def test_a_person_without_the_right_is_told_who_and_never_the_name(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = doctype.field_of(lead.__table__.c.company_number)
    monkeypatch.setitem(
        lead.__table__.c.company_number.info,
        doctype._FIELD,
        replace(said, right="zz.zz_lead.number"),
    )
    monkeypatch.setattr(needs, "_who", lambda ctx, right: "Registrar")
    ctx = SimpleNamespace(
        db=None, tenant_id=TENANT, audience="staff", can=lambda right: False
    )
    (one,) = missing(ctx, lead, _lead(business=True), "", {"company_number": "  "})
    assert one.who_can == "Registrar"
    assert one.sentence == "Something you may not see is needed. Ask Registrar."
    assert one.names == () and one.labels == (needs.HIDDEN,)


def test_the_owners_sentence_of_a_hidden_field_is_not_repeated(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = doctype.field_of(lead.__table__.c.company_number)
    monkeypatch.setitem(
        lead.__table__.c.company_number.info,
        doctype._FIELD,
        replace(said, right="zz.zz_lead.number"),
    )
    monkeypatch.setattr(needs, "_who", lambda ctx, right: "Registrar")
    kept = lead.__kind__.must
    object.__setattr__(
        lead.__kind__,
        "must",
        (must("company_number", says="Give the company number"),),
    )
    ctx = SimpleNamespace(
        db=None, tenant_id=TENANT, audience="staff", can=lambda right: False
    )
    (one,) = missing(ctx, lead, _lead(), "", {"company_number": " "})
    object.__setattr__(lead.__kind__, "must", kept)
    assert "ompany number" not in one.sentence


def test_a_condition_may_read_a_private_field(declare: Any) -> None:
    declare(must("phone", when=(("name", "is", "x"),)))


@pytest.mark.parametrize("holds", [False, True])
def test_who_may_not_see_the_condition_is_not_told_what_it_asks(
    lead: type, monkeypatch: pytest.MonkeyPatch, holds: bool
) -> None:
    said = doctype.field_of(lead.__table__.c.business)
    monkeypatch.setitem(
        lead.__table__.c.business.info,
        doctype._FIELD,
        replace(said, right="zz.zz_lead.business"),
    )
    monkeypatch.setattr(needs, "_who", lambda ctx, right: "Registrar")
    ctx = SimpleNamespace(
        db=None, tenant_id=TENANT, audience="staff", can=lambda right: holds
    )
    (one,) = missing(ctx, lead, _lead(business=True), "", {})
    if holds:
        assert one.sentence == "Company number is needed."
    else:
        assert one.sentence == "Something you may not see is needed. Ask Registrar."
        assert one.names == ()


def test_a_closed_record_is_not_on_a_list_nobody_could_clear(lead: type) -> None:
    declared = lead.__kind__
    assert still_missing._fillable(declared, ("phone",), declared.lifecycle.start)
    # fixed once past the start, and no step asks for it
    assert not still_missing._fillable(declared, ("name",), "paused")
    # a step leaves "on", so the record goes on and can still be completed
    assert still_missing._fillable(declared, ("name",), "on")


def _command(model: type, *, on_report: bool = False) -> Any:
    return SimpleNamespace(
        record=model,
        name="zz.zz_lead.activate",
        move=object(),
        bookings=lambda: (),
        on_report=on_report,
    )


def _press_it(
    command: Any,
    row: Any,
    act: Any,
    *,
    key: str = "form",
    actor: str = "user",
    pressed: bool = True,
) -> list[str]:
    return commands._needs(CTX, command, row, act, Key(key, "k"), actor, pressed)


def test_every_wired_step_refuses_what_is_missing(lead: type) -> None:
    act = SimpleNamespace(values={})
    with pytest.raises(Incomplete) as refused:
        _press_it(_command(lead), _lead(), act)
    assert str(refused.value) == "Phone or E-mail is needed to activate."


def test_a_step_somebody_only_reported_is_not_held_up(lead: type) -> None:
    act = SimpleNamespace(values={})
    command = _command(lead, on_report=True)
    commands._needs(CTX, command, _lead(), act, Key("message", "k"), "system", True)


def test_the_page_says_beforehand_what_is_still_missing(lead: type) -> None:
    said = commands._still(CTX, _command(lead), _lead())
    assert said == "Still missing for Activate: Phone or E-mail"
    assert commands._still(CTX, _command(lead), _lead(phone="0800")) == ""


def test_another_audience_is_not_told_the_names_of_fields(lead: type) -> None:
    ctx = SimpleNamespace(**(vars(CTX) | {"audience": "customer"}))
    assert commands._still(ctx, _command(lead), _lead()) == commands.HELD_BY_COMPANY


def test_the_portal_must_offer_what_a_module_needs(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), creates=("name",), account="id")
    with pytest.raises(KindError, match="isn't asked phone"):
        declare(must("phone"), shown=(said,))


def test_the_portal_offering_what_is_needed_is_accepted(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), creates=("name",), account="id")
    assert declare(must("name"), shown=(said,))


def test_a_need_may_stand_at_an_outsiders_action(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), actions=("pay",), account="id")
    made = declare(
        must("name", at="pay"), shown=(said,), acts=(outsider_action("pay", "Pay"),)
    )
    assert made.__kind__.must[0].at == ("pay",)


def _installed(*datasets: Any) -> dict[str, Any]:
    return {"zz": SimpleNamespace(db_schema="mod_zz", datasets=datasets)}


def test_a_name_that_is_nowhere_stops_the_start(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), actions=("pay",), account="id")
    declare(
        must("reach", at="pay"), shown=(said,), acts=(outsider_action("pay", "Pay"),)
    )
    with pytest.raises(KindError, match="it may name"):
        doctype._check_worked(_installed())


def test_a_worked_out_column_is_read_for_the_one_record(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), actions=("pay",), account="id")
    made = declare(
        must("reach", at="pay"), shown=(said,), acts=(outsider_action("pay", "Pay"),)
    )
    filled = uuid.uuid4()

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        return {filled: "0800"} if filled in ids else {}

    data = SimpleNamespace(
        code=doctype_resource._data_code(made.__kind__),
        reader=SimpleNamespace(answered={"reach": SimpleNamespace(read=read)}),
    )
    doctype._check_worked(_installed(data))
    assert not _lacks(made, SimpleNamespace(id=filled), "pay")
    assert _lacks(made, SimpleNamespace(id=uuid.uuid4()), "pay") == {"reach"}


def test_another_audience_is_asked_only_what_their_form_has(lead: type) -> None:
    found = missing(CTX, lead, None, "", {"business": True, "tax": 1})
    with pytest.raises(FieldErrors) as refused:
        doctype_resource.refuse_missing(found, ("company_number",))
    assert set(refused.value.errors) == {"company_number"}
    doctype_resource.refuse_missing(found, ("name",))  # goes on, stands listed


def test_a_money_setting_is_compared_with_an_amount_only() -> None:
    limit = SimpleNamespace(value_type="money")
    with pytest.raises(KindError, match="is no amount"):
        doctype._check_condition("x", _TABLE, "name", "greater", limit)


def test_an_empty_amount_setting_asks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_resolver, "resolve", lambda *a, **k: None)
    limit = settings_resolver.SettingSpec(
        domain=SettingDomain("zz"),
        key="limit",
        value_type=SettingValueType("money"),
        default=None,
        label="Limit",
        description="",
    )
    assert not needs._test(CTX, _TABLE, None, {}, "name", Decimal(5), "greater", limit)


def _marked(lead: type, monkeypatch: pytest.MonkeyPatch) -> Any:
    command = _command(lead)
    step = replace(lead.__kind__.lifecycle.actions[0], even_off=True)
    monkeypatch.setattr(commands, "_asking", lambda _: step)
    return command


@pytest.mark.parametrize("how", [{"key": "job", "actor": "system"}, {"pressed": False}])
def test_a_marked_step_that_code_presses_goes_on_and_says_what_lacks(
    lead: type, monkeypatch: pytest.MonkeyPatch, how: dict[str, Any]
) -> None:
    act = SimpleNamespace(values={})
    said = _press_it(_marked(lead, monkeypatch), _lead(), act, **how)
    assert said == ["Phone or E-mail"]


def test_a_person_who_presses_a_marked_step_is_still_asked(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    act = SimpleNamespace(values={})
    with pytest.raises(Incomplete):
        _press_it(_marked(lead, monkeypatch), _lead(), act)


def test_an_unmarked_step_that_code_presses_is_refused(lead: type) -> None:
    act = SimpleNamespace(values={})
    with pytest.raises(Incomplete):
        _press_it(_command(lead), _lead(), act, key="job", actor="system")


def test_no_named_unmarked_step_is_pressed_below_a_marked_one() -> None:
    one, other = ("zz", "end", RECORD), ("zz", "credit", RECORD)
    with commands.pressing(one, marked=True):
        with commands.pressing(one, marked=False, named=lambda: True) as own:
            assert own  # the same step, by its own module
        with commands.pressing(other, marked=False, named=lambda: False):
            pass  # no need names it: nothing can be refused
        with commands.pressing(other, marked=True, named=lambda: True):
            pass
        with pytest.raises(RuntimeError):
            with commands.pressing(other, marked=False, named=lambda: True):
                pass


def test_a_need_names_its_step_for_both_roads(lead: type) -> None:
    named = commands.named_by_a_need
    assert named("zz_lead", "activate", "zz.zz_lead.activate")
    assert not named("zz_lead", "pause", "zz.zz_lead.pause")


def test_a_company_need_names_no_step_for_the_nesting_rule(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = {"zz_lead": [must("number", at="pause")]}
    monkeypatch.setattr(commands, "company_needs", lambda _ctx: extra, raising=False)
    assert not commands.named_by_a_need("zz_lead", "pause", "zz.zz_lead.pause")


@pytest.mark.parametrize(
    ("even_off", "offered"), [(True, True), (False, False), (None, False)]
)
def test_a_company_need_is_offered_only_at_a_step_that_goes_on(
    even_off: bool | None, offered: bool
) -> None:
    step = SimpleNamespace(code="activate", even_off=even_off, job_only=False)
    kind_of = SimpleNamespace(__kind__=SimpleNamespace(record_actions=(step,)))
    assert (company_needs.steps_of(kind_of) == ["activate"]) is offered


def test_a_company_need_is_never_offered_at_a_step_of_the_job() -> None:
    step = SimpleNamespace(code="set_closed", even_off=True, job_only=True)
    kind_of = SimpleNamespace(__kind__=SimpleNamespace(record_actions=(step,)))
    assert company_needs.steps_of(kind_of) == []


@pytest.mark.parametrize(("source", "goes_on"), [("company", True), ("module", False)])
def test_only_a_modules_own_need_stops_somebody_who_is_not_staff(
    lead: type, monkeypatch: pytest.MonkeyPatch, source: str, goes_on: bool
) -> None:
    lacked = Missing(("number",), ("Number",), "Number is needed.", source=source)
    monkeypatch.setattr(commands, "missing", lambda *_a, **_k: [lacked])
    monkeypatch.setattr(commands, "missing_elsewhere", lambda *_a, **_k: [])
    ctx = SimpleNamespace(**(vars(CTX) | {"audience": "customer"}))
    action = SimpleNamespace(
        code="activate",
        reverses=False,
        even_off=True,
        takes_access=False,
        own_sets=(),
        ask=(),
    )
    monkeypatch.setattr(commands, "_asking", lambda _command: action)
    act = SimpleNamespace(values={})
    key = commands.Key("form", "zz")
    said = lambda: commands._needs(  # noqa: E731
        ctx, _command(lead), _lead(), act, key, "user", True
    )
    if goes_on:
        assert said() == ["Number"]
        return
    action.even_off = None
    with pytest.raises(ConflictError, match="missing on our side"):
        said()


def test_what_the_modules_code_checks_is_shown_and_refuses_nothing(
    lead: type,
) -> None:
    kept = lead.__kind__.must
    object.__setattr__(
        lead.__kind__,
        "must",
        (must("phone", at="pause", checked_in_code=True),),
    )
    row = _lead()
    assert not missing(CTX, lead, row, "pause")
    assert [one.names for one in missing(CTX, lead, row, "pause", shown=True)] == [
        ("phone",)
    ]
    assert not commands.named_by_a_need("zz_lead", "pause", "zz.zz_lead.pause")
    object.__setattr__(lead.__kind__, "must", kept)


def test_a_company_need_never_holds_up_taking_access_away(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    lacked = Missing(("number",), ("Number",), "Number is needed.", source="company")
    monkeypatch.setattr(commands, "missing", lambda *_a, **_k: [lacked])
    monkeypatch.setattr(commands, "missing_elsewhere", lambda *_a, **_k: [])
    action = SimpleNamespace(
        code="activate",
        reverses=False,
        even_off=True,
        takes_access=True,
        own_sets=(),
        ask=(),
    )
    monkeypatch.setattr(commands, "_asking", lambda _command: action)
    act, key = SimpleNamespace(values={}), commands.Key("form", "zz")
    said = commands._needs(CTX, _command(lead), _lead(), act, key, "user", True)
    assert said == ["Number"]


def test_a_standing_need_is_seen_without_anybody_touching_it(lead: type) -> None:
    old = _lead(business=True)
    found = missing(CTX, lead, old, standing=True)
    assert {name for one in found for name in one.names} == {"company_number"}
    held = _lead(status="on")
    found = missing(CTX, lead, held, standing=True)
    assert {name for one in found for name in one.names} == {"phone", "email"}


def test_a_job_that_could_not_take_a_step_is_noted(lead: type) -> None:
    act = SimpleNamespace(values={})
    row = _lead()
    with needs.noting() as notes, pytest.raises(Incomplete):
        _press_it(_command(lead), row, act, key="job", actor="system")
    assert notes == {("zz_lead", row.id, "activate")}


def test_a_persons_refused_press_leaves_no_note(lead: type) -> None:
    act = SimpleNamespace(values={})
    with needs.noting() as notes, pytest.raises(Incomplete):
        _press_it(_command(lead), _lead(), act)
    assert not notes


def test_a_note_is_written_once(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = create_engine("sqlite:///:memory:")
    MissingNote.__table__.create(engine)
    one = {("zz_lead", RECORD, "activate")}
    with Session(engine) as session:
        needs.save_notes(session, TENANT, one)
        needs.save_notes(session, TENANT, one)
        assert session.scalar(sa.select(sa.func.count(MissingNote.id))) == 1
    engine.dispose()


def test_a_field_kept_from_the_reader_is_not_named(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    column = lead.__table__.c.company_number
    monkeypatch.setitem(
        column.info,
        doctype._FIELD,
        replace(doctype.field_of(column), right="zz.zz_lead.number"),
    )
    (one,) = missing(CTX, lead, _lead(business=True), standing=True)
    assert still_missing._shown(lead, one, lambda _: False) == ()
    assert still_missing._shown(lead, one, lambda _: True) == ("Company number",)


def test_a_step_that_is_done_removes_its_note(lead: type) -> None:
    engine = create_engine("sqlite:///:memory:")
    MissingNote.__table__.create(engine)
    with Session(engine) as session:
        needs.save_notes(session, TENANT, {("zz_lead", RECORD, "activate")})
        name = "zz.zz_lead.activate"
        needs.forget_note(session, TENANT, "zz_lead", RECORD, "activate", name)
        assert session.scalar(sa.select(sa.func.count(MissingNote.id))) == 0
    engine.dispose()


def test_a_box_is_marked_only_where_a_browser_can_tell() -> None:
    declared = SimpleNamespace(
        code="zz_marked",
        must=(
            must("title"),
            must("company_number", when=[("business", "is", True)]),
            must("source", when=[("amount", "greater", "10")]),
            must("notes", at="activate"),
            must("phone", "email"),
        ),
    )
    assert needs.box_marks(declared, {}) == {
        "title": (),
        "company_number": ("business",),
    }


def test_the_net_is_registered_only_where_a_need_is_declared(lead: type) -> None:
    needs_net.install_net()
    needs_net.install_net()
    assert write_rules.CHECKS.count(needs_net._unpressed) == 1
    assert write_rules.AT_END.count(needs_net._at_end) == 1
    write_rules.CHECKS.remove(needs_net._unpressed)
    write_rules.AT_END.remove(needs_net._at_end)


def test_a_company_row_can_only_add(
    lead: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    added = must("source")
    monkeypatch.setattr(needs, "_company", [lambda _db, _tenant: {"zz_lead": [added]}])
    asked = needs.needs_of(
        lead.__kind__, needs.company_needs(SimpleNamespace(db=1, tenant_id=None))
    )
    assert asked[-1] == (added, "company")
    assert [need for need, whose in asked if whose == "module"] == list(
        lead.__kind__.must
    )


@pytest.mark.parametrize(
    "said",
    [
        {"names": "nothing_there"},
        {"names": "tenant_id"},
        {"names": "title", "at_step": "no_such_step"},
        {"names": "title", "when_field": "title", "when_test": "like"},
    ],
)
def test_a_company_need_names_only_what_is_there(
    lead: type, said: dict[str, str]
) -> None:
    given = {
        "at_step": "",
        "when_field": "",
        "when_test": "is",
        "when_value": "",
        "least": 1,
        **said,
    }
    with pytest.raises(company_needs.NeedRefused):
        company_needs._build("zz_lead", **given)


# ── fields that go together, and a question that fills a field ───────────────


@pytest.mark.parametrize(
    "said",
    [
        lambda: together("name"),
        lambda: together("name", "name"),
        lambda: together("lines:zz_row", at="send"),
    ],
)
def test_a_pair_names_two_fields(said: Any) -> None:
    with pytest.raises(ValueError):
        said()


def test_a_pair_is_given_whole_or_not_at_all(declare: Any) -> None:
    made = declare(together("name", "phone"))
    assert not _lacks(made, None, name="", phone="")
    assert _lacks(made, None, name="A", phone="") == {"phone"}
    assert not _lacks(made, None, name="A", phone="0800")
    held = SimpleNamespace(name="A", phone="0800")
    assert _lacks(made, held, phone="") == {"phone"}
    assert not _lacks(made, held, name="", phone="")


def test_a_pair_says_both_names(declare: Any) -> None:
    made = declare(together("name", "phone"))
    (one,) = missing(CTX, made, None, "", {"phone": "0800"})
    assert one.sentence == "Give Name and Phone together, or neither."


def test_an_audience_is_asked_all_of_a_pair_or_none(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), creates=("name",), account="id")
    with pytest.raises(KindError, match="half of"):
        declare(together("name", "phone"), shown=(said,))


def test_an_audience_may_be_asked_neither_half(declare: Any) -> None:
    said = shown_to("customer", fields=("name",), creates=("agreed",), account="id")
    assert declare(together("name", "phone"), shown=(said,))


def _filling(name: str, column: str) -> ActionField:
    return ActionField(name, LocalizedText(f"zz.{name}", "Type"), fills=column)


def test_a_form_question_may_fill_a_field(declare: Any) -> None:
    table = declare().__table__
    record_kind._check_questions(
        "zz", (_filling("as_phone", "phone"),), set(), table, ("name",)
    )


@pytest.mark.parametrize(
    ("questions", "boxes"),
    [
        ((("as_phone", "phone"),), None),  # an action fills no field
        ((("as_x", "unknown"),), ()),
        ((("as_name", "name"),), ("name",)),  # asked twice
        ((("one", "phone"), ("two", "phone")), ()),
    ],
)
def test_a_question_that_could_not_fill_is_refused(
    declare: Any, questions: Any, boxes: Any
) -> None:
    asked = tuple(_filling(*one) for one in questions)
    with pytest.raises(ListSpecError):
        record_kind._check_questions("zz", asked, set(), declare().__table__, boxes)


def test_the_box_of_the_question_is_marked_and_read(declare: Any) -> None:
    made = declare(must("phone", when=(("name", "is", "x"),)))
    assert needs.box_marks(made.__kind__, {}, {"name": "as_name"}) == {
        "phone": ("as_name=x",)
    }
    assert needs.box_marks(made.__kind__, {}, {"phone": "as_phone"}) == {
        "as_phone": ("name=x",)
    }


# ── a count answers a question, so it asks what reading asks ─────────────────


def test_a_secret_is_never_a_field_to_ask_about() -> None:
    table = sa.Table(
        "zz_keys",
        sa.MetaData(),
        sa.Column("name", sa.String(50)),
        sa.Column("api_key", sa.String(50)),
    )
    held = SimpleNamespace(
        __kind__=SimpleNamespace(lifecycle=SimpleNamespace(actions=())),
        __table__=table,
    )
    assert company_needs.fields_of(held) == ["name"]  # type: ignore[arg-type]


def test_who_may_not_read_the_records_is_told_no_count(lead: type) -> None:
    with pytest.raises(company_needs.NeedRefused, match="may not read"):
        company_needs._refuse_unseen("zz_lead", "phone", "", lambda _: False)


@pytest.mark.parametrize(("names", "when_field"), [("phone", ""), ("name", "phone")])
def test_a_field_one_may_not_see_is_not_counted_by(
    lead: type, names: str, when_field: str
) -> None:
    column = lead.__table__.c.phone  # type: ignore[attr-defined]
    said = column.info[doctype._FIELD]
    column.info[doctype._FIELD] = replace(said, right="zz.zz_lead.phone")
    company_needs._refuse_unseen("zz_lead", names, when_field, lambda _: True)
    with pytest.raises(company_needs.NeedRefused, match="no such field"):
        company_needs._refuse_unseen(
            "zz_lead", names, when_field, lambda right: right != "zz.zz_lead.phone"
        )


def _ended(left: str) -> Any:
    return SimpleNamespace(
        code="zz.zz_row",
        record_actions=(),
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                action("end", "End", right="zz.end", from_states=("draft",), to="done"),
            ),
            left_otherwise=(left,),
        ),
    )


def test_a_status_left_otherwise_is_not_closed() -> None:
    assert still_missing._fillable(_ended("done"), ("note",), "done")


def test_a_status_a_step_leaves_is_not_named_again() -> None:
    with pytest.raises(KindError, match="leaves"):
        doctype._check_statuses(_ended("draft"), sa.Table("zz_r", sa.MetaData()))


@pytest.mark.parametrize("reported", [False, True])
def test_the_net_goes_through_a_press_of_a_declared_action(
    lead: type, reported: bool
) -> None:
    row = lead()
    write = SimpleNamespace(target=row)
    with Session() as session:
        session.add(row)
        with commands.pressing(
            ("zz_lead", "activate", RECORD), marked=False, reported=reported
        ):
            assert needs_net._unpressed(write) == ""
        skipped = session.info.get(needs_net._SKIP, set())
        assert skipped == ({id(row)} if reported else set())
        session.expunge(row)


@pytest.mark.parametrize(
    ("on_report", "key", "reported"),
    [
        (True, "message", True),
        (True, "form", False),
        (False, "message", False),
    ],
)
def test_only_a_report_that_asked_the_step_is_a_report(
    lead: type,
    monkeypatch: pytest.MonkeyPatch,
    on_report: bool,
    key: str,
    reported: bool,
) -> None:
    command = _command(lead, on_report=on_report)
    command.carried = False
    command.then = command.needs_reason = command.job_only = False
    command.person_only = on_report
    seen: list[bool] = []

    def once(db: Any, **kwargs: Any) -> Any:
        press = commands._press.get()
        assert press is not None
        seen.append(press.reported)
        return SimpleNamespace(result={"outcome": commands.DONE}, replayed=False)

    for name, stand_in in (
        ("_signed_in", lambda ctx, key: "user"),
        ("_permitted", lambda ctx, command, actor_type: True),
        ("_fingerprint", lambda command, value, ctx: "f"),
        ("_asking", lambda command: None),
        ("execute_once", once),
        ("_remember", lambda db, taken: None),
        ("_answer", lambda ctx, command, result, outcome: outcome),
    ):
        monkeypatch.setattr(commands, name, stand_in)
    command.move = None
    commands.run_command(CTX, command, SimpleNamespace(), Key(key, "k"))
    assert seen == [reported]
