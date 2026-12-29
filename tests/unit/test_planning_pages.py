"""The planning page: unassigned on top, rows only for who is on a card, away without a
reason, and only the record's own actions."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.page_types import PageSpecError, Planning
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace.planning_pages import _card, bars, grid, on_cards, stretches

_WORDS = {
    "planning_no_team": "No team",
    "planning_unassigned": "Unassigned",
    "planning_away": "Away",
    "unknown": "Unknown",
}
_DAYS = [date(2030, 1, 7) + timedelta(days=n) for n in range(2)]


def _declared(**changes: object) -> Planning:
    said = {
        "code": "made.planning",
        "title": LocalizedText("made.planning", "Planning"),
        "address": "/made/planning",
        "read": "made.visit.read",
        "list_code": "made.visit",
        "start": "starts",
        "who": "person",
        "actions": ("plan", "move"),
        "shown": ("number", "title"),
        "people": lambda db, tenant_id: [],
    }
    return Planning(**{**said, **changes})


@pytest.mark.parametrize(
    "changes",
    [{"actions": ()}, {"shown": ()}, {"who": ""}, {"actions": ("move", "move")}],
)
def test_a_planning_page_names_its_time_person_cards_and_actions(changes) -> None:
    with pytest.raises(PageSpecError):
        _declared(**changes)


def _at(hour: int) -> dict[str, object]:
    return {"at": datetime(2030, 1, 7, hour, tzinfo=UTC), "person": ""}


def test_unassigned_is_first_and_everybody_has_a_row() -> None:
    ada, ben = uuid4(), uuid4()
    rows = grid(
        [(None, _DAYS[0], _at(9)), (ben, _DAYS[1], _at(10))],
        [(ben, "Ben", ""), (ada, "Ada", "North")],
        {(ada, _DAYS[1])},
        _DAYS,
        False,
        _WORDS,
    )
    assert [r["name"] for r in rows] == ["Unassigned", "Ada", "Ben"]
    assert rows[0]["cells"][0]["cards"]
    assert rows[1]["cells"][1]["away"] == ["Away"]
    assert rows[2]["cells"][1]["cards"]


def test_by_team_each_card_and_absence_names_its_person() -> None:
    ada = uuid4()
    rows = grid(
        [(ada, _DAYS[0], _at(9))],
        [(ada, "Ada", "North"), (ada, "Ada", "South")],
        {(ada, _DAYS[0])},
        _DAYS,
        True,
        _WORDS,
    )
    assert [r["name"] for r in rows] == ["Unassigned", "North", "South"]
    assert rows[1]["cells"][0]["away"] == ["Ada: Away"]
    assert rows[2]["cells"][0]["cards"][0]["person"] == "Ada"


def test_a_card_offers_only_actions_the_person_and_the_record_allow() -> None:
    def action(code: str, permission: str, applies: bool) -> SimpleNamespace:
        return SimpleNamespace(
            code=code,
            label=code,
            permission=permission,
            when=None,
            applies=lambda record: applies,
            fields=("x",),
            confirm=None,
        )

    opened = SimpleNamespace(
        spec=SimpleNamespace(
            actions=(
                action("plan", "change", False),
                action("move", "change", True),
                action("cancel", "change", True),
            )
        ),
        holds=lambda right: right == "change",
        ctx=None,
        label=str,
        links=SimpleNamespace(
            form=lambda code, record_id, version, **kept: f"/{code}/{record_id}"
        ),
    )
    card = _card(
        opened,
        _declared(),
        "1",
        {"number": "V-1", "starts": datetime(2030, 1, 7, 9, tzinfo=UTC)},
        "/made/planning",
        ZoneInfo("Africa/Lagos"),
    )
    assert card["actions"] == [{"label": "move", "url": "/move/1"}]
    assert card["time"] == "10:00"


def test_a_project_opens_its_own_plan_and_no_other_filter_is_named() -> None:
    from dotmac_projects.plan import PLAN

    assert PLAN.narrows == ("project_id",)
    assert PLAN.web_page.route_name == "projects_plan"


def test_only_who_is_on_a_card_the_reader_sees_has_a_row() -> None:
    mine, other = uuid4(), uuid4()
    people = [(mine, "Ada", ""), (other, "Bola", "")]
    cards = [(mine, _DAYS[0], {}), (None, _DAYS[0], {})]
    assert on_cards(people, cards) == [(mine, "Ada", "")]
    assert on_cards(people, []) == []


def test_bars_lie_in_the_days_shown_and_name_only_what_is_shown() -> None:
    first, last = date(2027, 1, 1), date(2027, 1, 10)
    items = [
        {"id": "b", "title": "Paint", "start": date(2027, 1, 5), "end": None},
        {"id": "a", "title": "Dig", "start": date(2026, 12, 20), "end": last},
    ]
    dig, paint = bars(items, {"b": ["a", "unseen"]}, first, last)
    assert (dig["title"], dig["left"], dig["width"]) == ("Dig", 0.0, 100.0)
    assert (paint["left"], paint["width"]) == (40.0, 10.0)
    assert paint["after"] == ["Dig"] and paint["unseen_after"] and paint["early"]


def test_colleagues_days_become_one_line_each_run() -> None:
    one, two = uuid4(), uuid4()
    days = {(one, date(2030, 1, n)) for n in (1, 2, 4)} | {(two, date(2030, 1, 2))}
    assert sorted((str(p), a.day, b.day) for p, a, b in stretches(days)) == sorted(
        [(str(one), 1, 2), (str(one), 4, 4), (str(two), 2, 2)]
    )
