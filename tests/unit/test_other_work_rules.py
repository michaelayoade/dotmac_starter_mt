"""A job of the other application (D-1361): what a save takes and what a key may.

The rules of ``reviews/.../impact/starter-work-between-apps.md`` section 2.10.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_expenses.models import ExpenseClaimLine
from dotmac_integration import work_search
from dotmac_inventory.models import MaterialRequest
from dotmac_kernel import other_work
from dotmac_kernel.doctype_resource import FieldErrors
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_projects import found as _tasks  # noqa: F401 - declares what is found
from dotmac_ticketing import found as _tickets  # noqa: F401
from dotmac_work_orders import found as _visits  # noqa: F401

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
TENANT, PERSON, CONNECTION = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
TICKET = other_work.Found("ticket", "abc", "TKT-1043", "Fibre cut", "Zone 2")


class _Port:
    def __init__(self, connection: uuid.UUID | None) -> None:
        self.answers = connection

    def connection(self, db, tenant_id):
        return self.answers


@pytest.fixture
def asking(monkeypatch):
    """A connection that answers and a person who may search."""
    port = _Port(CONNECTION)
    monkeypatch.setattr(other_work, "_PORT", [port])
    monkeypatch.setattr(other_work, "may_find", lambda *a: True)
    return port


def _sealed(model=ExpenseClaimLine, **over) -> str:
    given = {"tenant": TENANT, "person": PERSON, "now": NOW, **over}
    return other_work.seal(
        given["tenant"],
        given["person"],
        CONNECTION,
        model.__table__.fullname,
        TICKET,
        given["now"],
    )


def _take(value, **over):
    return other_work.taken(
        None, TENANT, PERSON, ExpenseClaimLine, value, over.pop("now", NOW), **over
    )


def test_a_chosen_job_keeps_its_reference(asking) -> None:
    kept = _take(_sealed())
    assert kept["other_work_name"] == "Ticket TKT-1043: Fibre cut (Zone 2)"
    assert kept["other_work_state"] == other_work.CONFIRMED
    assert kept["other_work_connection"] == CONNECTION
    assert (kept["other_work_id"], kept["other_work_number"]) == ("abc", "TKT-1043")


def test_typed_text_is_kept_not_checked_with_no_reference(asking) -> None:
    kept = _take("typed:  1043   " + "x" * 90)
    assert kept["other_work_state"] == other_work.NOT_CHECKED
    assert len(kept["other_work_name"]) == other_work.NUMBER_WIDTH
    assert kept["other_work_id"] is None and kept["other_work_connection"] is None


@pytest.mark.parametrize(
    "value",
    [
        lambda: "Ticket TKT-1043: a name sent without a seal",
        lambda: "found:e30=.0",
        lambda: _sealed()[:-1] + "!",
        lambda: _sealed(person=uuid.uuid4()),
        lambda: _sealed(tenant=uuid.uuid4()),
        lambda: _sealed(MaterialRequest),
    ],
)
def test_what_is_not_this_box_own_answer_is_refused(asking, value) -> None:
    sent = value()  # sealed here, where the signing key is set
    with pytest.raises(FieldErrors):
        _take(sent)


def test_a_late_answer_is_kept_as_its_number_and_the_save_goes_on(asking) -> None:
    kept = _take(_sealed(), now=NOW + timedelta(hours=13))
    assert kept["other_work_name"] == "TKT-1043"
    assert kept["other_work_state"] == other_work.NOT_CHECKED
    assert kept["other_work_id"] is None


def test_a_save_asks_the_right_and_the_connection_again(asking, monkeypatch) -> None:
    value = _sealed()
    asking.answers = uuid.uuid4()
    with pytest.raises(FieldErrors):
        _take(value)
    asking.answers = CONNECTION
    monkeypatch.setattr(other_work, "may_find", lambda *a: False)
    with pytest.raises(FieldErrors):
        _take(value)


def test_an_untouched_value_is_taken_from_the_record_only(asking) -> None:
    own = dict.fromkeys(other_work.COLUMNS) | {"other_work_name": "Visit V-1"}
    assert _take("Visit V-1", held={"Visit V-1": own}) == own
    assert _take("") == dict.fromkeys(other_work.COLUMNS)
    with pytest.raises(FieldErrors):
        _take("Visit V-2", held={"Visit V-1": own})


def test_a_phone_number_or_address_in_a_title_is_not_told() -> None:
    said = other_work.masked("Call 0803 123 4567 or a.b@example.com on 2026-12-27")
    assert "4567" not in said and "example.com" not in said
    assert "2026-12-27" in said


@pytest.mark.parametrize(
    "scopes",
    [
        frozenset(),
        frozenset({"ticketing.read"}),
        frozenset({"ticketing.ticket.find_share", "ticketing.read"}),
    ],
)
def test_a_key_with_any_other_right_is_refused(monkeypatch, scopes) -> None:
    with pytest.raises(ForbiddenError):
        _let_in(monkeypatch, scopes)


def test_a_key_with_only_find_rights_is_let_in(monkeypatch) -> None:
    rights = frozenset(f.right for f in other_work.findable().values())
    assert len(rights) == 3
    assert _let_in(monkeypatch, rights).scopes == rights


def _let_in(monkeypatch, scopes):
    monkeypatch.setattr(
        work_search,
        "authenticate_machine",
        lambda db, raw: SimpleNamespace(scopes=scopes, application="sub"),
    )
    request = SimpleNamespace(
        headers={work_search.API_KEY_HEADER: "made-up"}, state=SimpleNamespace()
    )
    return work_search.require_find_key(request, db=None)


def _ctx(**over):
    return SimpleNamespace(
        db=None, tenant_id=TENANT, actor_id=str(PERSON), audience="staff", **over
    )


def test_without_the_right_nothing_is_asked_and_typing_works(
    asking, monkeypatch
) -> None:
    monkeypatch.setattr(other_work, "may_find", lambda *a: False)
    offered = other_work.OtherWorkChoices("any").find(_ctx(), "1043")
    # the stand-in port has no ``ask``: asking it would fail here
    assert [value for value, _ in offered] == ["typed:1043"]


def test_with_no_connection_the_field_is_not_offered_and_a_value_still_shows(
    asking,
) -> None:
    asking.answers = None
    box = other_work.OtherWorkChoices("any")
    assert not box.more(_ctx())
    assert box.find(_ctx(), "1043") == ()
    assert box.named(_ctx(), ["Visit V-1"]) == (("Visit V-1", "Visit V-1"),)
