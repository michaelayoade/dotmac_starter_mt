"""A rating after a conversation: once, in the channel used. Not yet run."""

from types import SimpleNamespace
from uuid import uuid4

import dotmac_inbox.screens.rating as rating
import pytest
from dotmac_inbox.screens.measures import MEASURES
from dotmac_kernel import measures, rating_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_surveys import ratings, sending


def test_the_website_chat_and_hand_written_ones_are_never_asked() -> None:
    for channel in ("webchat", "website", "review"):
        row = SimpleNamespace(channel=channel, connection_id=uuid4())
        assert not rating._reachable(None, uuid4(), row)


def test_nothing_bound_means_mail() -> None:
    assert rating_road.of("nothing") is None


def test_too_few_keeps_the_number_and_gives_no_average(monkeypatch) -> None:
    measure = next(m for m in MEASURES if m.code == "inbox.rating")
    assert measure.person and measure.fewest is not None
    monkeypatch.setattr(measures, "resolve", lambda *a, **k: 5)
    two = measures.Reading(measure, 4, 2, ())
    assert measures._enough(None, uuid4(), two).value is None
    assert measures._enough(None, uuid4(), two).number == 2


def test_its_switch_is_apart_from_the_tickets(monkeypatch) -> None:
    class Asked(Exception):
        pass

    def stop(*args, **kwargs):
        raise Asked

    monkeypatch.setattr(
        ratings,
        "read_rating_settings",
        lambda *a: SimpleNamespace(enabled=False, subjects=()),
    )
    monkeypatch.setattr(ratings, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(ratings, "ensure_rating_survey", stop)
    monkeypatch.setattr(ratings, "rated_lately", lambda *a: False)
    command = SimpleNamespace(
        subject=SimpleNamespace(subject_type="conversation"),
        facts=SimpleNamespace(customer_ref="made-up"),
    )
    with pytest.raises(Asked):
        ratings.ask_rating(None, scope=TenantScope(uuid4()), command=command)
    # asked within the pause: nothing is asked and no survey is made
    monkeypatch.setattr(ratings, "rated_lately", lambda *a: True)
    assert ratings.ask_rating(None, scope=TenantScope(uuid4()), command=command) is None


def test_a_ticket_withdraws_the_conversation_s_asking(monkeypatch) -> None:
    withdrawn: list[tuple[str, str]] = []
    monkeypatch.setattr(
        sending,
        "withdraw_rating",
        lambda db, **said: withdrawn.append((said["subject_type"], said["subject_id"])),
    )
    event = SimpleNamespace(
        tenant_id=uuid4(),
        payload={"conversation_id": "made-up", "at": "2026-01-01T00:00:00+00:00"},
    )
    sending.conversation_ticketed(event, None)
    assert withdrawn == [("conversation", "made-up")]


def test_every_measure_of_the_inbox_is_declared_once() -> None:
    codes = [m.code for m in MEASURES]
    assert len(codes) == len(set(codes))


def test_the_team_counts_people_who_have_only_few(monkeypatch) -> None:
    measure = next(m for m in MEASURES if m.code == "inbox.rating")
    me, led = uuid4(), [uuid4() for _ in range(4)]
    line = measures.Behind("inbox.conversation", "made-up", None, 4, None, None)
    monkeypatch.setattr(measures, "measures", lambda: (measure,))
    monkeypatch.setattr(measures, "may_read_team", lambda *a: True)
    monkeypatch.setattr(measures, "my_team", lambda ctx: SimpleNamespace(led=led))
    monkeypatch.setattr(measures, "resolve", lambda *a, **k: 5)
    monkeypatch.setattr(
        measures,
        "installed_datasets",
        lambda: (SimpleNamespace(code=measure.dataset, sees_all="all"),),
    )
    monkeypatch.setattr(
        measures, "_read", lambda *a, **k: measures.Reading(measure, 4, 4, (line,) * 4)
    )
    viewer = measures.Viewer(me, lambda right: True, measures.STAFF)
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(me))
    whole = measures.read_team(ctx, viewer, measure.code, first=0, last=0, zone=None)
    assert (whole.number, whole.value) == (16, 4)


def test_a_conversation_is_asked_only_while_it_is_over_and_no_ticket_has_it(
    monkeypatch,
) -> None:
    tenant = uuid4()
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant,
        channel="whatsapp",
        contact="made-up",
        connection_id=uuid4(),
        status="open",
    )
    monkeypatch.setattr(rating, "_found", stand_in(rating._found, lambda *a: row))
    monkeypatch.setattr(
        rating, "_reachable", stand_in(rating._reachable, lambda *a: True)
    )
    monkeypatch.setattr(
        rating, "_ticket_has", stand_in(rating._ticket_has, lambda *a: False)
    )
    assert rating._road(None, tenant, str(row.id)) is None
    row.status = "resolved"
    assert rating._road(None, tenant, str(row.id)) is not None
    monkeypatch.setattr(
        rating, "_ticket_has", stand_in(rating._ticket_has, lambda *a: True)
    )
    assert rating._road(None, tenant, str(row.id)) is None


def test_nothing_is_promised_where_no_address_is_known(monkeypatch) -> None:
    monkeypatch.setattr(sending, "email_of", lambda *a: "")
    db = SimpleNamespace(execute=lambda query: [])
    assert not sending.stop_asking(db, uuid4(), uuid4(), str(uuid4()))
    stopped: list[str] = []
    monkeypatch.setattr(
        sending, "suppress", lambda db, tenant, **said: stopped.append(said["channel"])
    )
    db = SimpleNamespace(execute=lambda query: [("whatsapp", "made-up")])
    assert sending.stop_asking(db, uuid4(), uuid4(), str(uuid4()))
    assert stopped == ["whatsapp"]
