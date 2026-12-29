"""Grievances and appeals: every road by which somebody shut out could learn
of a case. Written new from the rules, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from dotmac_kernel import access_holds, private_records, role_rights
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import OWN, STAFF, Viewer
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.models import Party, Role
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import grievance, grievance_notices
from dotmac_people.records import Grievance, GrievancePerson
from dotmac_performance import appeals, notices
from dotmac_performance.appraisals import Appraisal
from dotmac_staff_workspace.list_runtime import make_context, permission_codes
from dotmac_template_studio.notices import register_declared_contexts

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import HR

HANDLING = tuple(
    f"people.grievance.{verb}" for verb in ("read", "change", "handle")
) + tuple(
    f"performance.appraisal_appeal.{verb}" for verb in ("read", "change", "handle")
)
#: The role of the pack the company gives the handling to, in this walk.
ROLE = "hr_officer"
WORDS = "Made up: shouted at in a meeting."


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _staff_record(cast: Cast, held: Held, name: str, party: UUID) -> str:
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "employee",
            given={"person": str(party), "joined_on": ctx.now.date().isoformat()},
        )
    return held.ids[name]


def _handler(cast: Cast, held: Held, name: str) -> UUID:
    party = cast.hired(name, ROLE)
    _staff_record(cast, held, name, party)
    return party


def _name_the_handlers(cast: Cast) -> None:
    """An administrator gives the role the handling rights; nobody holds them
    before."""
    _give(cast, HANDLING)


def _give(cast: Cast, codes: tuple[str, ...]) -> None:
    boss = cast.hired("boss", "super_administrator")
    with cast.acting("boss", "super_administrator") as ctx:
        role = ctx.db.scalar(
            sa.select(Role).where(Role.tenant_id == ctx.tenant_id, Role.slug == ROLE)
        )
        assert role is not None
        for code in codes:
            role_rights.give_right(
                ctx.db,
                tenant_id=ctx.tenant_id,
                role_id=role.id,
                code=code,
                actor_party_id=boss,
            )


def _unknown(ctx: ListContext, model: type, code: str, case: UUID) -> bool:
    """The one question the files list, the messages list, the history and the
    removal preview ask."""
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF, db=ctx.db)
    table = model.__table__  # type: ignore[attr-defined]
    return private_records.unknown_among(
        ctx.db, ctx.tenant_id, viewer, code, table, [table.c.id == case]
    )


def _knows(cast: Cast, name: str, model: type, code: str, case: UUID) -> bool:
    with cast.acting(name, cast._roles[name]) as ctx:
        return not _unknown(ctx, model, code, case)


def _own(
    cast: Cast, party: UUID, model: type, action: str, case: UUID, **values: object
) -> None:
    with cast.outside(OWN, party) as ctx:
        carry_out(
            ctx,
            model,
            action,
            case,
            key=Key("form", f"{action}:{uuid4()}"),
            values=values or None,
        )


def _staff(
    cast: Cast, name: str, model: type, action: str, case: UUID, **values: object
) -> None:
    with cast.acting(name, cast._roles[name]) as ctx:
        carry_out(
            ctx,
            model,
            action,
            case,
            key=Key("form", f"{action}:{uuid4()}"),
            values=values or None,
        )


@pytest.mark.journey("E52", part=True)
def test_a_grievance_is_known_only_to_those_it_may_be(cast: Cast) -> None:
    held = Held()
    first = _handler(cast, held, "first handler")
    _handler(cast, held, "complained of")
    typed = _handler(cast, held, "typed handler")
    _name_the_handlers(cast)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    cast.hired("hr manager", "hr_manager")

    with cast.outside(OWN, typed) as ctx:
        typed_name = grievance.work.staff_of(ctx.db, ctx.tenant_id, typed)
        assert typed_name is not None
        given = {
            "matter": "Conduct of a colleague",
            "about_words": typed_name.employee_name.upper(),
            "happened": WORDS,
        }
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("grievance"), given, "one")

    def knows(name: str) -> bool:
        return _knows(cast, name, Grievance, "grievance", case)

    # a draft: the writer and every right, nobody who handles
    for name in ("first handler", "complained of", "typed handler", "hr manager"):
        assert not knows(name), f"{name} knows of an unsent draft"
    assert knows("boss")

    with cast.outside(OWN, writer) as ctx:
        ticked = next(
            c.value
            for c in grievance.about_choices(ctx, case)
            if c.value == held.ids["complained of"]
        )
        before = grievance.send_choices(ctx, case)[0].value
    _own(cast, writer, Grievance, "say_about", case, about=[ticked])
    # the names changed after the page was drawn: refused, asked again
    with pytest.raises(FieldErrors, match=r"^to$"):
        _own(cast, writer, Grievance, "send", case, to=before)
    with cast.outside(OWN, writer) as ctx:
        now = grievance.send_choices(ctx, case)[0].value
    # nobody else sends it
    with pytest.raises(NotFoundError, match="record is not there"):
        _own(cast, first, Grievance, "send", case, to=now)
    _own(cast, writer, Grievance, "send", case, to=now)

    assert knows("first handler")
    for name in ("complained of", "typed handler", "hr manager"):
        assert not knows(name), f"{name} knows of the case"
    for name in ("complained of", "typed handler"):
        # nor by acting on an id they got hold of
        with pytest.raises(ConflictError, match="record is not there"):
            _staff(cast, name, Grievance, "take", case)

    # the writer never handles it, and reads no handler's note
    with cast.outside(OWN, writer) as ctx:
        detail = grievance.own_record(ctx, case)
        assert WORDS not in str(detail)
    with pytest.raises(FieldErrors, match=r"^handler$"):
        _staff(cast, "first handler", Grievance, "give", case, handler=ticked)

    # a handler who joins later sees it only once it is given
    later = _handler(cast, held, "later handler")
    assert not knows("later handler")
    with pytest.raises(FieldErrors, match=r"^handler$"):
        _staff(
            cast,
            "later handler",
            Grievance,
            "give",
            case,
            handler=held.ids["later handler"],
        )
    _staff(
        cast,
        "first handler",
        Grievance,
        "give",
        case,
        handler=held.ids["later handler"],
    )
    assert knows("later handler") and later

    _staff(cast, "first handler", Grievance, "take", case)
    # linking shuts out for good, also who was reading
    _staff(
        cast,
        "first handler",
        Grievance,
        "link_person",
        case,
        person=held.ids["later handler"],
    )
    assert not knows("later handler")

    _staff(cast, "first handler", Grievance, "decide", case, outcome="Made up.")
    with pytest.raises(ConflictError, match="This is decided"):
        _own(cast, writer, Grievance, "take_back", case)
    _staff(cast, "first handler", Grievance, "close", case)

    with cast.acting("boss", "super_administrator") as ctx:
        messages = ctx.db.scalars(
            sa.select(GrievancePerson).where(GrievancePerson.grievance_id == case)
        ).all()
        assert {r.why for r in messages if r.role == "shut"} == {
            "ticked",
            "named",
            "linked",
        }


@pytest.mark.journey("E52", part=True)
def test_who_decided_an_appraisal_never_knows_of_its_appeal(cast: Cast) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _handler(cast, held, "reviewer")
    _name_the_handlers(cast)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("appraisal_appeal"), given, "one")
    # one open appeal for one appraisal
    with (
        cast.outside(OWN, writer) as ctx,
        pytest.raises(ConflictError, match="already an appeal"),
    ):
        create_own(ctx, kind("appraisal_appeal"), given, "two")
    with cast.outside(OWN, writer) as ctx:
        to = appeals.send_choices(ctx, case)[0].value
    _own(cast, writer, appeals.AppraisalAppeal, "send", case, to=to)

    def knows(name: str) -> bool:
        return _knows(cast, name, appeals.AppraisalAppeal, "appraisal_appeal", case)

    assert knows("handler") and knows("boss")
    assert not knows("reviewer")
    with pytest.raises(FieldErrors, match=r"^handler$"):
        _staff(
            cast,
            "handler",
            appeals.AppraisalAppeal,
            "give",
            case,
            handler=held.ids["reviewer"],
        )


def _completed_appraisal(cast: Cast, held: Held, writer: UUID) -> str:
    """The writer's completed appraisal, reviewed by "reviewer"."""
    with cast.acting("boss", "super_administrator") as ctx:
        make(ctx, held, f"walk:{held.run}:t", "template", "appraisal_template")
        make(ctx, held, f"walk:{held.run}:r", "round", "appraisal_round")
        party = ctx.db.get(Party, writer)
        assert party is not None
        appraisal = Appraisal(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            employee_id=UUID(held.ids["writer"]),
            employee_name=party.display_name,
            round_id=UUID(held.ids["round"]),
            round_name="Made-up round",
            template_id=UUID(held.ids["template"]),
            reviewer_id=UUID(held.ids["reviewer"]),
            highest=5,
            status="self_assessment",
        )
        ctx.db.add(appraisal)
        ctx.db.flush()
        ctx.db.execute(
            sa.update(Appraisal.__table__)
            .where(Appraisal.__table__.c.id == appraisal.id)
            .values(status="completed", done_on=datetime.now(UTC).date())
        )
        return str(appraisal.id)


@pytest.mark.journey("E52", part=True)
def test_entering_an_appeal_tells_nothing_of_another(cast: Cast) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _handler(cast, held, "reviewer")
    _name_the_handlers(cast)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        draft = create_own(ctx, kind("appraisal_appeal"), given, "one")
    # suspended by the company's own action: the hold `access_holds` reads
    with cast.acting("boss", "super_administrator") as ctx:
        access_holds.place(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=writer,
            read_only=False,
            reason="Made up.",
            actor_party_id=UUID(ctx.actor_id),
        )
    entered = {
        "employee_id": held.ids["writer"],
        "appraisal_id": appraisal_id,
        "grounds": WORDS,
        "why_entered": "Made up.",
    }
    with cast.acting("reviewer", ROLE) as ctx:
        with pytest.raises(ConflictError, match="You decided this result"):
            appeals.enter_for(ctx, uuid4(), dict(entered))
    second = uuid4()
    with cast.acting("handler", ROLE) as ctx:
        # the unsent draft is not this handler's to know: entered beside it
        appeals.enter_for(ctx, second, dict(entered))
    with cast.acting("handler", ROLE) as ctx:
        # now one they may read stands
        with pytest.raises(ConflictError, match="already an appeal"):
            appeals.enter_for(ctx, uuid4(), dict(entered))
    assert second != draft


@pytest.mark.journey("E52", part=True)
def test_a_super_administrator_who_decided_is_named_truthfully(cast: Cast) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _name_the_handlers(cast)
    decider = cast.hired("reviewer", "super_administrator")
    _staff_record(cast, held, "reviewer", decider)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("appraisal_appeal"), given, "one")
    with cast.outside(OWN, writer) as ctx:
        offered = appeals.send_choices(ctx, case)[0]
        figures = dict(appeals.own_record(ctx, case).figures)
        party = ctx.db.get(Party, decider)
        assert party is not None
        name = party.display_name
    never = "Took part in the result, can read it, never handles it"
    assert figures[never] == name
    assert name not in figures["Decided the result and never see this"]
    assert f"{never}: {name}" in offered.label
    assert f"kept out: {name}" not in offered.label
    _own(cast, writer, appeals.AppraisalAppeal, "send", case, to=offered.value)
    assert _knows(cast, "reviewer", appeals.AppraisalAppeal, "appraisal_appeal", case)
    with pytest.raises(ConflictError, match="had a part in"):
        _staff(cast, "reviewer", appeals.AppraisalAppeal, "take", case)
    # and they are offered nobody to give it to
    with pytest.raises(FieldErrors, match=r"^handler$"):
        _staff(
            cast,
            "reviewer",
            appeals.AppraisalAppeal,
            "give",
            case,
            handler=held.ids["handler"],
        )


@pytest.mark.journey("E52", part=True)
def test_the_handle_right_alone_names_nobody_as_a_reader(cast: Cast) -> None:
    held = Held()
    half = _handler(cast, held, "half handler")
    _give(cast, ("people.grievance.handle",))
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    with cast.outside(OWN, writer) as ctx:
        case = create_own(
            ctx,
            kind("grievance"),
            {"matter": "Conduct of a colleague", "happened": WORDS},
            "one",
        )
    with cast.outside(OWN, writer) as ctx:
        offered = grievance.send_choices(ctx, case)[0]
        assert offered.label.startswith("Handlers: nobody.")
        assert grievance.handlers(ctx.db, ctx.tenant_id) == []
        party = ctx.db.get(Party, half)
        assert party is not None
        assert party.display_name not in offered.label
    _own(cast, writer, Grievance, "send", case, to=offered.value)
    assert not _knows(cast, "half handler", Grievance, "grievance", case)
    with cast.outside(OWN, writer) as ctx:
        figures = dict(grievance.own_record(ctx, case).figures)
        assert figures["Handlers who can read it"] == "nobody"


@pytest.mark.journey("E52", part=True)
def test_the_general_lists_answer_for_a_handler(cast: Cast) -> None:
    held = Held()
    handler = _handler(cast, held, "handler")
    _name_the_handlers(cast)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    other = cast.hired("hr manager", "hr_manager")
    with cast.outside(OWN, writer) as ctx:
        case = create_own(
            ctx,
            kind("grievance"),
            {"matter": "Conduct of a colleague", "happened": WORDS},
            "one",
        )
    with cast.outside(OWN, writer) as ctx:
        to = grievance.send_choices(ctx, case)[0].value
    _own(cast, writer, Grievance, "send", case, to=to)

    def on_a_list(name: str, person: UUID) -> bool:
        """With the rights a list page looks up, and no others: its own, and
        the read right of every kind with a page."""
        with cast.acting(name, cast._roles[name]) as ctx:
            spec = kind("employee").kind.declared.spec
            codes = permission_codes(spec) | {"people.grievance.read"}
            party = ctx.db.get(Party, person)
            assert party is not None
            page = make_context(ctx.db, ctx.tenant_id, party, ctx.can, codes)
            return not _unknown(page, Grievance, "grievance", case)

    assert on_a_list("handler", handler)
    assert not on_a_list("hr manager", other)


def test_case_messages_can_be_composed() -> None:
    """Each declares something it can say, or the application does not start."""
    register_declared_contexts(
        (
            *grievance_notices.NOTICES,
            notices.APPEAL_WAITING,
            notices.APPEAL_UPDATE,
            notices.APPEAL_UNREAD,
        )
    )


def test_case_messages_load_and_only_news_reaches_somebody_suspended() -> None:
    """Six messages: nobody outside, a text for each channel, and the news of
    one's own case alone also while suspended."""
    declared = (
        *grievance_notices.NOTICES,
        notices.APPEAL_WAITING,
        notices.APPEAL_UPDATE,
        notices.APPEAL_UNREAD,
    )
    assert len(declared) == 6
    texts = {t.key for t in (*grievance_notices.TEXTS, *notices.TEXTS)}
    for notice in declared:
        assert notice.outside == ()
        assert {f"{notice.code}:{c}" for c in notice.channels} <= texts
        assert notice.way_in == notice.code.endswith("case_update")


def _leaves_one_super_administrator(cast: Cast) -> None:
    """The pack's first administrator is switched off; "boss" alone is left."""
    first = cast.person("first administrator")
    with cast.acting("boss", "super_administrator") as ctx:
        party = ctx.db.get(Party, first)
        assert party is not None
        party.is_active = False


@pytest.mark.journey("E52", part=True)
def test_a_super_administrator_it_is_about_decides_only_when_nobody_can(
    cast: Cast,
) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _name_the_handlers(cast)
    _leaves_one_super_administrator(cast)
    _staff_record(cast, held, "boss", cast.person("boss"))
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    with cast.acting("boss", "super_administrator") as ctx:
        mine = grievance.work.staff_of(ctx.db, ctx.tenant_id, cast.person("boss"))
        assert mine is not None
        name = mine.employee_name

    def sent(words: str) -> UUID:
        given = {
            "matter": "Conduct of a colleague",
            "about_words": name,
            "happened": WORDS,
        }
        with cast.outside(OWN, writer) as ctx:
            case = create_own(ctx, kind("grievance"), given, words)
        with cast.outside(OWN, writer) as ctx:
            to = grievance.send_choices(ctx, case)[0]
            assert words in to.label
        _own(cast, writer, Grievance, "send", case, to=to.value)
        return case

    case = sent("while somebody else can")
    with pytest.raises(ConflictError, match="It is about you"):
        _staff(cast, "boss", Grievance, "take", case)

    # the handling is taken from the role: nobody else is left
    with cast.acting("boss", "super_administrator") as ctx:
        role = ctx.db.scalar(
            sa.select(Role).where(Role.tenant_id == ctx.tenant_id, Role.slug == ROLE)
        )
        assert role is not None
        for code in HANDLING:
            role_rights.take_right(
                ctx.db,
                tenant_id=ctx.tenant_id,
                role_id=role.id,
                code=code,
                actor_party_id=UUID(ctx.actor_id),
            )
    alone = sent("nobody else can handle it")
    _staff(cast, "boss", Grievance, "take", alone)
    with cast.outside(OWN, writer) as ctx:
        figures = dict(grievance.own_record(ctx, alone).figures)
    assert figures["Handled by somebody it is about, as nobody else could"] == name


@pytest.mark.journey("E52", part=True)
def test_an_appeal_nobody_can_handle_is_not_sent(cast: Cast) -> None:
    held = Held()
    _name_the_handlers(cast)
    _leaves_one_super_administrator(cast)
    _staff_record(cast, held, "boss", cast.person("boss"))
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    held.ids["reviewer"] = held.ids["boss"]
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("appraisal_appeal"), given, "one")
    with cast.outside(OWN, writer) as ctx:
        offered = appeals.send_choices(ctx, case)[0]
    assert "Nobody is there who may handle it now" in offered.label
    with pytest.raises(ConflictError, match="Nobody is there who may handle it"):
        _own(cast, writer, appeals.AppraisalAppeal, "send", case, to=offered.value)


@pytest.mark.journey("E52", part=True)
def test_the_later_appeal_is_closed_as_the_same(cast: Cast) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _handler(cast, held, "other handler")
    _handler(cast, held, "reviewer")
    _name_the_handlers(cast)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    appraisal_id = _completed_appraisal(cast, held, writer)
    with cast.acting("boss", "super_administrator") as ctx:
        access_holds.place(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=writer,
            read_only=False,
            reason="Made up.",
            actor_party_id=UUID(ctx.actor_id),
        )
    first, second = uuid4(), uuid4()
    for name, case in (("handler", first), ("other handler", second)):
        with cast.acting(name, ROLE) as ctx:
            appeals.enter_for(
                ctx,
                case,
                {
                    "employee_id": held.ids["writer"],
                    "appraisal_id": appraisal_id,
                    "grounds": WORDS,
                    "why_entered": "Made up.",
                },
            )
    # neither handler may know the other's: nothing shows they belong together
    with cast.acting("other handler", ROLE) as ctx:
        assert appeals.same_choices(ctx, second) == []
        assert appeals.same_appraisal(ctx, str(second), limit=10, offset=0) == []
    with cast.acting("boss", "super_administrator") as ctx:
        assert [c.value for c in appeals.same_choices(ctx, second)] == [str(first)]
        assert appeals.same_choices(ctx, first) == []
    _staff(
        cast,
        "boss",
        appeals.AppraisalAppeal,
        "same_as",
        second,
        first=str(first),
    )
    with cast.acting("boss", "super_administrator") as ctx:
        closed = ctx.db.get(appeals.AppraisalAppeal, second)
        assert closed.status == "closed" and closed.upheld is None
        assert closed.decision.startswith("Closed as the same as")


@pytest.mark.journey("E52", part=True)
def test_who_had_a_part_passes_it_to_everybody_or_nobody(cast: Cast) -> None:
    held = Held()
    _name_the_handlers(cast)
    _leaves_one_super_administrator(cast)
    _staff_record(cast, held, "boss", cast.person("boss"))
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    held.ids["reviewer"] = held.ids["boss"]
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("appraisal_appeal"), given, "one")
    # a handler is named, the appeal sent to them, and then they leave
    _handler(cast, held, "gone handler")
    with cast.outside(OWN, writer) as ctx:
        to = appeals.send_choices(ctx, case)[0].value
    _own(cast, writer, appeals.AppraisalAppeal, "send", case, to=to)
    with cast.acting("boss", "super_administrator") as ctx:
        party = ctx.db.get(Party, cast.person("gone handler"))
        assert party is not None
        party.is_active = False
    _handler(cast, held, "friend")
    _handler(cast, held, "another")
    with cast.acting("boss", "super_administrator") as ctx:
        offered = appeals.give_choices(ctx, case)
        assert [c.value for c in offered] == ["everybody"]
    with pytest.raises(FieldErrors, match=r"^handler$"):
        _staff(
            cast,
            "boss",
            appeals.AppraisalAppeal,
            "give",
            case,
            handler=held.ids["friend"],
        )
    _staff(cast, "boss", appeals.AppraisalAppeal, "give", case, handler="everybody")
    for name in ("friend", "another"):
        assert _knows(cast, name, appeals.AppraisalAppeal, "appraisal_appeal", case)
    with cast.outside(OWN, writer) as ctx:
        figures = dict(appeals.own_record(ctx, case).figures)
    passed = "Passed on by somebody who had a part, to everybody who may handle it"
    assert passed in figures


@pytest.mark.journey("E52", part=True)
def test_the_writer_ticks_a_super_administrator(cast: Cast) -> None:
    held = Held()
    _handler(cast, held, "handler")
    _name_the_handlers(cast)
    _staff_record(cast, held, "boss", cast.person("boss"))
    colleague = cast.hired("colleague", "staff")
    _staff_record(cast, held, "colleague", colleague)
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    given = {
        "matter": "Conduct of a colleague",
        "about_words": "Somebody Unknown",
        "happened": WORDS,
    }
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("grievance"), given, "one")
    with cast.outside(OWN, writer) as ctx:
        offered = {c.value for c in grievance.about_choices(ctx, case)}
        # no staff list for them: an ordinary colleague is not shown
        assert held.ids["boss"] in offered
        assert held.ids["colleague"] not in offered
        said = grievance.send_choices(ctx, case)[0].label
        assert "matches nobody you can tick" in said
    _own(cast, writer, Grievance, "say_about", case, about=[held.ids["boss"]])
    with cast.outside(OWN, writer) as ctx:
        said = grievance.send_choices(ctx, case)[0].label
        assert "It is about them" in said


@pytest.mark.journey("E52", part=True)
def test_a_draft_nobody_can_take_keeps_its_days(cast: Cast) -> None:
    held = Held()
    _name_the_handlers(cast)
    _leaves_one_super_administrator(cast)
    _staff_record(cast, held, "boss", cast.person("boss"))
    writer = cast.hired("writer", "staff")
    _staff_record(cast, held, "writer", writer)
    held.ids["reviewer"] = held.ids["boss"]
    appraisal_id = _completed_appraisal(cast, held, writer)
    given = {"appraisal_id": appraisal_id, "grounds": WORDS}
    with cast.outside(OWN, writer) as ctx:
        case = create_own(ctx, kind("appraisal_appeal"), given, "one")
    # the appraisal's days are long gone, the draft was looked at today
    with cast.acting("boss", "super_administrator") as ctx:
        ctx.db.execute(
            sa.update(Appraisal.__table__)
            .where(Appraisal.__table__.c.id == UUID(appraisal_id))
            .values(done_on=date(2020, 1, 1))
        )
    _handler(cast, held, "late handler")
    with cast.outside(OWN, writer) as ctx:
        to = appeals.send_choices(ctx, case)[0].value
    _own(cast, writer, appeals.AppraisalAppeal, "send", case, to=to)
