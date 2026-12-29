"""A suspension holds access (A2), approvals leave the held out (A3), and an
ordered ending still closes when somebody is taken on again later (A1). Not
run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_approvals import grants
from dotmac_kernel import access_holds, role_rights
from dotmac_kernel.doctype import KindError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import work


def test_only_the_way_in_counts_under_a_hold_of_ones_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalogue = SimpleNamespace(
        is_declared=lambda code: True,
        require=lambda code: SimpleNamespace(way_in=code == "made.way_in"),
    )
    monkeypatch.setattr(role_rights, "active_permissions", lambda: catalogue)
    monkeypatch.setattr(
        role_rights,
        "reads_own_only",
        stand_in(role_rights.reads_own_only, lambda *a: True),
    )
    monkeypatch.setattr(
        role_rights,
        "role_slugs",
        stand_in(role_rights.role_slugs, lambda *a: ["staff"]),
    )
    monkeypatch.setattr(
        role_rights,
        "codes_of_roles",
        stand_in(role_rights.codes_of_roles, lambda *a: {"made.way_in", "made.read"}),
    )
    assert role_rights.held_codes(None, uuid4(), uuid4()) == {"made.way_in"}


@pytest.mark.parametrize("actor", [uuid4(), None])
def test_lifting_asks_what_placing_asks(
    monkeypatch: pytest.MonkeyPatch, actor: object
) -> None:
    def refuse(*a: object) -> None:
        raise access_holds.RoleRightsRefusal("Only a Super administrator.")

    hold = SimpleNamespace(party_id=uuid4(), lifted_at=None)
    db = SimpleNamespace(
        scalars=lambda query: SimpleNamespace(first=lambda: hold), flush=lambda: None
    )
    monkeypatch.setattr(access_holds, "require_may_act_on_super", refuse)
    monkeypatch.setattr(
        access_holds, "_audit", stand_in(access_holds._audit, lambda *a: None)
    )
    named = {"tenant_id": uuid4(), "hold_id": uuid4(), "actor_party_id": actor}
    if actor is None:  # the server command
        assert access_holds.lift(db, **named)
    else:
        with pytest.raises(access_holds.HoldRefused):
            access_holds.lift(db, **named)
        assert hold.lifted_at is None


def test_a_hold_of_ones_own_reads_only() -> None:
    with pytest.raises(access_holds.HoldRefused):
        access_holds.place(
            None,
            tenant_id=uuid4(),
            party_id=uuid4(),
            read_only=False,
            own_only=True,
            reason="made up",
            actor_party_id=uuid4(),
        )


def test_approvals_do_not_count_somebody_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        access_holds,
        "current",
        stand_in(access_holds.current, lambda *a: SimpleNamespace()),
    )
    people = grants.KernelPeople(None, uuid4())  # type: ignore[arg-type]
    assert not people.person_exists(uuid4())


@pytest.mark.parametrize(
    ("starts", "nothing_to_close"),
    [(date(2027, 2, 1), True), (date(2027, 4, 1), False)],
)
def test_taken_on_again_after_days_between_still_closes(
    starts: date, nothing_to_close: bool
) -> None:
    period = SimpleNamespace(
        tenant_id=uuid4(),
        employee_id=uuid4(),
        started_on=date(2026, 1, 1),
        ended_on=date(2027, 1, 31),
    )
    db = SimpleNamespace(scalar=lambda query: starts)
    employee = SimpleNamespace(status="active", date_of_joining=starts)
    assert work._back_in_time(db, period, employee) is nothing_to_close


def test_only_a_press_said_so_stays_open_under_a_suspension() -> None:
    from dotmac_kernel import deps
    from dotmac_kernel.doctype import shown_to
    from dotmac_people.records import DisciplineCase
    from dotmac_portal import web

    def request(endpoint: object, **path: str) -> object:
        route = SimpleNamespace(endpoint=endpoint)
        return SimpleNamespace(scope={"route": route, "path_params": path})

    said = next(s for s in DisciplineCase.__kind__.shown if s.way_in)
    assert said.way_in == ("answer",)

    def act() -> None: ...

    assert not deps._open_to_suspended(request(act))  # type: ignore[arg-type]
    act.way_in = web._own_way_in  # type: ignore[attr-defined]
    case = {"code": "people.discipline_case", "action": "answer"}
    assert deps._open_to_suspended(request(act, **case))  # type: ignore[arg-type]
    other = {"code": "people.leave_request", "action": "cancel"}
    assert not deps._open_to_suspended(request(act, **other))  # type: ignore[arg-type]
    with pytest.raises(KindError, match="stay open"):
        shown_to("customer", fields=("title",), way_in=("answer",))


@pytest.mark.parametrize(
    "said",
    [
        {"code": "made.thing.change"},
        {"code": "made.access", "sensitive": True},
        {"code": "made.access", "opens": ("made.thing.change",)},
        {"code": "made.access", "audience": "customer"},
        {"code": "made.access", "level": "do"},
    ],
)
def test_only_an_opening_right_may_stay_under_a_suspension(
    said: dict[str, object],
) -> None:
    from dotmac_kernel.permissions import PermissionSpec

    PermissionSpec(code="made.access", way_in=True)
    with pytest.raises(ValueError, match="way_in"):
        PermissionSpec(way_in=True, **said)  # type: ignore[arg-type]


def test_a_right_that_changes_a_record_never_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import app_factory
    from dotmac_kernel.exceptions import StartRefused

    lifecycle = SimpleNamespace(actions=())
    kind = SimpleNamespace(
        change="made.access", name="Made", lifecycle=lifecycle, record_actions=()
    )
    mapper = SimpleNamespace(class_=SimpleNamespace(__kind__=kind))
    monkeypatch.setattr(
        app_factory,
        "Base",
        SimpleNamespace(registry=SimpleNamespace(mappers=[mapper])),
    )
    catalogue = SimpleNamespace(
        codes=lambda: ["made.access"],
        require=lambda code: SimpleNamespace(way_in=True),
    )
    with pytest.raises(StartRefused, match="way_in"):
        app_factory._check_way_in(catalogue)  # type: ignore[arg-type]
