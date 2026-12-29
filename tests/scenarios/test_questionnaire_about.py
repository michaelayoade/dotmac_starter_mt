"""A questionnaire about a visit is answered by who the visit's owner says, once
(D-1791, D-1792), on PostgreSQL, the staff's road and the contractor's. Written
with the code; not run. The contractor's portal cases need D-1797 cured.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_forms import web as forms_web
from dotmac_forms.models import FormSubmission
from dotmac_kernel import role_rights
from dotmac_kernel.audit_record import as_signed_in, set_audit_actor
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.doctype_resource import (
    AskedOf,
    answer_form,
    asked_about,
    asked_form,
)
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.list_action import ActionFailed, ActionNotFound
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select
from starlette.datastructures import FormData

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast

PLANNER = ("planner", "planner")
TECHNICIAN = ("technician", "field_technician")
GIVEN = {"visited_on": ["2026-01-05"], "outcome": ["done"]}
OTHER_GIVEN = {"visited_on": ["2026-01-05"], "outcome": ["again"]}
ANSWERED = "answered already"
CLOSED = "No answers are needed"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _visit(
    cast: Cast,
    *,
    questionnaire: str = "site_visit",
    installer: UUID | None = None,
    steps: tuple[str, ...] = (),
) -> UUID:
    """A visit; with an installer it is planned, then ``steps`` by staff."""
    held = Held()
    with cast.acting(*PLANNER) as ctx:
        given = {"title": "Look at the line", "warehouse_id": ""}
        if questionnaire:
            given["questionnaire"] = questionnaire
        make(ctx, held, f"walk:{held.run}:visit", "visit", "visit", given=given)
        visit = UUID(held.ids["visit"])
        if installer is not None:
            start = datetime.now(UTC) + timedelta(hours=1)
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                visit,
                key=f"walk:{held.run}:plan",
                values={
                    "installer": str(installer),
                    "scheduled_start": start.isoformat(),
                    "scheduled_end": (start + timedelta(hours=1)).isoformat(),
                },
            )
    for step in steps:
        with cast.acting(*TECHNICIAN) as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"walk:{held.run}:{step}")
    return visit


def _waiting(cast: Cast, **given) -> UUID:
    return _visit(cast, installer=cast.hired(*TECHNICIAN), **given)


def _about(visit: UUID) -> str:
    return f"work_orders.visit:{visit}"


def _answer(ctx: ListContext, visit: UUID, key: str, given=GIVEN) -> None:
    answer_form(ctx, kind("visit"), visit, given, key, code="site_visit")


def _saved(cast: Cast, visit: UUID) -> int:
    with cast.acting(*PLANNER) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(FormSubmission)
            .where(FormSubmission.subject_ref == _about(visit))
        )


def test_staff_answer_once_and_a_double_press_is_one_answer(cast: Cast) -> None:
    visit = _waiting(cast)
    key = uuid4().hex
    with cast.acting(*TECHNICIAN) as ctx:
        assert asked_about(ctx, "site_visit", _about(visit)).code == "site_visit"
        _answer(ctx, visit, key)
    with cast.acting(*TECHNICIAN) as ctx:
        _answer(ctx, visit, key)  # the same press again: saved
    with cast.acting(*TECHNICIAN) as ctx, pytest.raises(ConflictError, match="Check"):
        _answer(ctx, visit, key, OTHER_GIVEN)
    # by whomever: another person and another press
    with cast.acting(*PLANNER) as ctx:
        assert asked_form(ctx, kind("visit"), visit) is None
        with pytest.raises(ConflictError, match=ANSWERED):
            asked_about(ctx, "site_visit", _about(visit))
    with cast.acting(*PLANNER) as ctx, pytest.raises(ConflictError, match=ANSWERED):
        _answer(ctx, visit, uuid4().hex)
    assert _saved(cast, visit) == 1


@pytest.mark.parametrize(
    "about",
    [
        "work_orders.nothing:{visit}",
        "work_orders.visit:not-an-id",
        "work_orders.visit:00000000-0000-0000-0000-000000000000",
        "",
    ],
)
def test_an_unknown_record_is_not_found(cast: Cast, about: str) -> None:
    visit = _waiting(cast)
    with cast.acting(*TECHNICIAN) as ctx, pytest.raises(ActionNotFound):
        asked_about(ctx, "site_visit", about.format(visit=visit))


def test_another_questionnaire_and_another_company_are_not_found(cast: Cast) -> None:
    visit = _waiting(cast)
    bare = _waiting(cast, questionnaire="")
    for code, record in (("other", visit), ("a/b", visit), ("site_visit", bare)):
        with cast.acting(*TECHNICIAN) as ctx, pytest.raises(ActionNotFound):
            asked_about(ctx, code, _about(record))
    with cast.acting(*TECHNICIAN) as ctx:
        elsewhere = replace(ctx, tenant_id=uuid4())
        assert asked_form(elsewhere, kind("visit"), visit) is None


def test_a_visit_naming_a_code_with_a_slash_asks_nothing(cast: Cast) -> None:
    visit = _waiting(cast)
    with cast.acting(*PLANNER) as ctx:
        ctx.db.get(WorkOrder, visit).questionnaire = "a/b"  # as a file once could
    with cast.acting(*TECHNICIAN) as ctx:
        assert asked_form(ctx, kind("visit"), visit) is None


def test_forms_right_alone_answers_nothing_and_a_made_post_saves_nothing(
    cast: Cast,
) -> None:
    visit = _waiting(cast)
    with (
        cast.staff("onlooker", frozenset({"forms.questionnaires.fill"})) as ctx,
        pytest.raises(ActionNotFound),
    ):
        _answer(ctx, visit, uuid4().hex)
    # the page's own command, with the visit's id typed into the post; it asks
    # the database what the person holds, and this one has no grant at all
    with cast.staff("onlooker", frozenset()) as ctx:
        posted = FormData(
            [
                ("submission_key", uuid4().hex),
                ("_about", _about(visit)),
                ("visited_on", "2026-01-05"),
                ("outcome", "done"),
            ]
        )
        with pytest.raises(NotFoundError):
            forms_web.submit(
                request=None,
                code="site_visit",
                form=posted,
                db=ctx.db,
                tenant=SimpleNamespace(id=ctx.tenant_id),
                party=ctx.db.get(Party, ctx.actor.id),
            )
    assert _saved(cast, visit) == 0


def test_a_draft_or_cancelled_visit_takes_no_answer(cast: Cast) -> None:
    draft = _visit(cast)
    cancelled = _waiting(cast)
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "cancel",
            cancelled,
            key=f"cancel:{cancelled}",
            reason="Not needed",
        )
    for visit in (draft, cancelled):
        with (
            cast.acting(*TECHNICIAN) as ctx,
            pytest.raises(ConflictError, match=CLOSED),
        ):
            _answer(ctx, visit, uuid4().hex)
        assert _saved(cast, visit) == 0


def test_a_visit_is_finished_after_one_answer(cast: Cast) -> None:
    visit = _waiting(cast, steps=("start",))
    with (
        cast.acting(*TECHNICIAN) as ctx,
        pytest.raises(ConflictError, match="Answer the questionnaire first"),
    ):
        carry_out(ctx, WorkOrder, "complete", visit, key=f"early:{visit}")
    with cast.acting(*TECHNICIAN) as ctx:
        _answer(ctx, visit, uuid4().hex)
    with cast.acting(*TECHNICIAN) as ctx:
        carry_out(ctx, WorkOrder, "complete", visit, key=f"done:{visit}")


def test_a_declaration_may_take_more_than_one(cast: Cast) -> None:
    visit = _waiting(cast)
    item = kind("visit")
    said = item.asked_forms[STAFF]
    more = replace(item, asked_forms={STAFF: AskedOf(said.statuses, said.of, True)})
    for _ in range(2):
        with cast.acting(*TECHNICIAN) as ctx:
            answer_form(ctx, more, visit, GIVEN, uuid4().hex)
    assert _saved(cast, visit) == 2


def test_the_contractor_by_their_own_road(cast: Cast) -> None:
    contractor = cast.contractor("contractor")
    visit = _visit(cast, installer=contractor)
    item = kind("visit")
    with cast.outside("installer", contractor) as ctx:
        assert asked_form(ctx, item, visit) is None  # not started yet
        with pytest.raises(ConflictError, match=CLOSED):
            answer_form(ctx, item, visit, GIVEN, uuid4().hex)
    with cast.outside("installer", contractor) as ctx:
        carry_out(ctx, WorkOrder, "accept", visit, key=f"a:{visit}")
        carry_out(ctx, WorkOrder, "start", visit, key=f"s:{visit}")
    key = uuid4().hex
    with cast.outside("installer", contractor) as ctx:
        answer_form(ctx, item, visit, GIVEN, key)
    with cast.outside("installer", contractor) as ctx:
        answer_form(ctx, item, visit, GIVEN, key)
    with cast.outside("installer", contractor) as ctx:
        with pytest.raises(ConflictError, match=ANSWERED):
            answer_form(ctx, item, visit, GIVEN, uuid4().hex)
    # staff after the contractor: by whomever
    with cast.acting(*PLANNER) as ctx, pytest.raises(ConflictError, match=ANSWERED):
        _answer(ctx, visit, uuid4().hex)
    assert _saved(cast, visit) == 1


def test_a_visit_takes_only_a_questionnaire_there_is(cast: Cast) -> None:
    # the form, API and file roads run the same create and change
    with pytest.raises((FieldErrors, ActionFailed)):
        _visit(cast, questionnaire="typed_by_hand")
    visit = _visit(cast)
    with cast.acting(*PLANNER) as ctx, pytest.raises(FieldErrors):
        kind("visit").check(ctx, visit, {"questionnaire": "typed_by_hand"})


@contextmanager
def _own_session(cast: Cast, person: UUID) -> Iterator[ListContext]:
    """A second sign-in of one person, on a connection of its own."""
    with tenant_session(cast.engine, cast.organisation) as db:
        rights = role_rights.held_codes(db, cast.organisation, person)
        set_audit_actor(
            db,
            actor_type="user",
            actor_id=str(person),
            tenant_id=cast.organisation,
        )
        as_signed_in(db, db.get(Party, person))
        yield ListContext(
            db,
            cast.organisation,
            SimpleNamespace(id=person),
            str(person),
            datetime.now(UTC),
            frozenset(rights),
            audience=STAFF,
        )


def test_two_answers_at_the_same_moment_save_one(cast: Cast) -> None:
    visit = _waiting(cast)
    technician = cast.hired(*TECHNICIAN)
    planner = cast.hired(*PLANNER)

    def second() -> None:
        with _own_session(cast, planner) as ctx:
            _answer(ctx, visit, uuid4().hex)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with _own_session(cast, technician) as ctx:
            _answer(ctx, visit, uuid4().hex)
            waiting = pool.submit(second)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=2)  # held until the first is saved
        with pytest.raises(ConflictError, match=ANSWERED):
            waiting.result(timeout=30)
    assert _saved(cast, visit) == 1
