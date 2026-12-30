"""Levels of an escalation and who is told at each. Not yet run."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_operational_escalations.cases import Case, case_of
from dotmac_operational_escalations.telling import _who, levels_of


def _version(**said):
    base = {
        "levels": [],
        "channel_rules": [],
        "unresolved_after_seconds": None,
        "unowned_after_seconds": None,
    }
    return SimpleNamespace(**{**base, **said})


def test_without_levels_who_has_it_then_their_leader() -> None:
    first, second = levels_of(_version(unresolved_after_seconds=4 * 3600))
    assert (first.after_hours, second.after_hours) == (4, 8)
    team, person = ("workforce.team", uuid4()), uuid4()
    leader = ("workforce.team_lead", team[1])
    case = Case(number="T-1", people=(person,), team=(team,), leaders=(leader,))
    assert _who(1, first, case)["audiences"] == {"person": [person]}
    assert _who(1, first, case)["groups"] == []
    assert _who(2, second, case)["groups"] == [leader]
    nobody_has_it = Case(number="T-1", team=(team,))
    assert _who(1, first, nobody_has_it)["groups"] == [team]


def test_chosen_names_replace_the_start() -> None:
    (level,) = levels_of(
        _version(levels=[{"after_hours": 1, "roles": ["admin"], "people": []}])
    )
    case = Case(number="T-1", people=(uuid4(),))
    said = _who(1, level, case)
    assert said["roles"] == ["admin"] and said["audiences"] == {"person": []}


def test_a_kind_nobody_answers_for_has_a_number_only() -> None:
    case = case_of(None, uuid4(), "made_up", "0123456789")
    assert case.number == "made_up 01234567" and not case.people
