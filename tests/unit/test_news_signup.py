"""The sign-up's own rules: why nothing is sent, and what another answer on a
link page may be."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_campaigns import news, news_link, settings
from dotmac_campaigns.marketing_models import NewsOutcome, NewsSignup
from dotmac_kernel.access_links import LinkAct, LinkError, LinkPurpose, LinkRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText as T


class _Db:
    def __init__(self, today: int = 0) -> None:
        self.today = today

    def execute(self, _statement: Any) -> None:
        return None

    def scalar(self, _statement: Any) -> int:
        return self.today

    def begin_nested(self) -> Any:
        return nullcontext()

    def flush(self) -> None:
        return None


def _row() -> Any:
    return SimpleNamespace(
        id=uuid4(),
        email="made.up@example.test",
        outcome=NewsOutcome.WAITING,
        why="",
        asked_at=None,
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    found: list[str] = []
    monkeypatch.setattr(news, "_refused", stand_in(news._refused, lambda *a: False))
    monkeypatch.setattr(news, "receives_offers", lambda *a: False)
    monkeypatch.setattr(news, "address_asked", lambda *a, **k: True)
    monkeypatch.setattr(news, "resolve", lambda *a, **k: 2)
    monkeypatch.setattr(
        news, "make_link", stand_in(news.make_link, lambda *a, **k: "/link/show#x")
    )
    monkeypatch.setattr(
        news, "outside_address", lambda _d, _t, path: f"https://example.test{path}"
    )
    return found


def _send(sent: list[str]) -> Any:
    return lambda _db, _tenant, _id, link: sent.append(link) or 1


def test_off_at_the_start_with_the_days_and_numbers() -> None:
    assert settings.NEWS_SIGNUP.default is False
    assert settings.NEWS_ASKS_A_VISITOR.default == 3
    assert settings.NEWS_ASKS_A_DAY.default == 50
    assert settings.NEWS_KEEP_DAYS.default == 31


@pytest.mark.parametrize(
    ("name", "why"),
    [("_refused", "said_no"), ("receives_offers", "already")],
)
def test_a_no_or_an_old_yes_sends_nothing(
    sent: list[str], monkeypatch: pytest.MonkeyPatch, name: str, why: str
) -> None:
    monkeypatch.setattr(news, name, lambda *a: True)
    row = _row()
    news.ask(_Db(), uuid4(), row, _send(sent))  # type: ignore[arg-type]
    assert sent == [] and (row.outcome, row.why) == ("not_asked", why)


def test_an_address_asked_lately_by_any_road_waits(
    sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "address_asked", lambda *a, **k: False)
    row = _row()
    news.ask(_Db(), uuid4(), row, _send(sent))  # type: ignore[arg-type]
    assert sent == [] and (row.outcome, row.why) == ("waiting", "lately")
    assert row.asked_at is None


def test_the_link_lasts_as_long_as_the_address_is_left_in_peace() -> None:
    assert news_link.PURPOSE.days == 30


@pytest.mark.parametrize(("kept", "asked_after", "days"), [(31, 30, 31), (5, 60, 61)])
def test_a_sign_up_outlasts_the_days_before_its_address_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, kept: int, asked_after: int, days: int
) -> None:
    said = {settings.NEWS_KEEP_DAYS: kept, news.ADDRESS_ASK_DAYS: asked_after}
    monkeypatch.setattr(news, "resolve", lambda _d, spec, **_k: said[spec])
    seen: list[Any] = []
    db = SimpleNamespace(
        scalars=lambda query: seen.extend(query.compile().params.values()) or []
    )
    now = datetime(2030, 6, 1, tzinfo=UTC)
    news.expired(db, uuid4(), now)  # type: ignore[arg-type]
    assert now - timedelta(days=days) in seen


def test_the_form_only_keeps_the_row(monkeypatch: pytest.MonkeyPatch) -> None:
    def looked(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the public request read something of the address")

    for name in ("ask", "_refused", "receives_offers", "address_asked", "make_link"):
        monkeypatch.setattr(news, name, looked)
    kept: list[Any] = []
    db = SimpleNamespace(get=lambda *a: None, add=kept.append, flush=lambda: None)
    news.hear(
        db,  # type: ignore[arg-type]
        uuid4(),
        signup_id=uuid4(),
        email="Made.Up@example.test",
        name="Made Up",
        consent_text="News.",
        may=True,
    )
    (row,) = kept
    assert (row.outcome, row.why) == ("waiting", "")


@pytest.mark.parametrize(
    ("typed", "taken"),
    [
        (" Ada O'Neill-Bello ", "Ada O'Neill-Bello"),
        ("Adébáyọ̀", "Adébáyọ̀"),
        ("www.example.test", ""),
        ("Win 500 now!", ""),
    ],
)
def test_a_typed_name_is_taken_only_as_a_name(typed: str, taken: str) -> None:
    assert news._a_name(typed) == taken


def test_a_sign_up_holds_nobody_from_being_retired() -> None:
    for column in ("party_id", "new_party_id"):
        (said,) = NewsSignup.__table__.c[column].info.values()
        assert said.open == "false"


def test_past_the_day_s_number_it_waits(sent: list[str]) -> None:
    row = _row()
    assert not news.ask(_Db(today=2), uuid4(), row, _send(sent))  # type: ignore[arg-type]
    assert sent == [] and (row.outcome, row.why) == ("waiting", "day_limit")


def test_without_the_app_s_address_it_waits(
    sent: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(news, "outside_address", lambda _d, _t, path: path)
    row = _row()
    news.ask(_Db(), uuid4(), row, _send(sent))  # type: ignore[arg-type]
    assert sent == [] and row.outcome == "waiting" and row.asked_at is None


def test_the_press_is_refused_after_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news, "open_one", stand_in(news.open_one, lambda *a: None))
    db = SimpleNamespace(get=lambda *a, **k: None)
    for act in (news.CONFIRM, news.NOT_ME):
        with pytest.raises(LinkRefused):
            act.run(db, uuid4(), uuid4(), {})  # type: ignore[arg-type]


def test_another_answer_is_a_plain_button_beside_a_press() -> None:
    plain = LinkAct(T("x.no", "No"), lambda *a: None)  # type: ignore[arg-type,return-value]
    asking = LinkAct(
        T("x.ask", "Ask"),
        lambda *a: None,  # type: ignore[arg-type,return-value]
        fields=(("why", T("x.why", "Why"), "text"),),
    )
    for act, other in ((None, plain), (plain, asking)):
        with pytest.raises(LinkError):
            LinkPurpose(
                code="x.other",
                title=T("x.title", "X"),
                right="x.change",
                kind="x",
                fields=("y",),
                show=lambda *a: None,
                code_asked=False,
                act=act,
                other=other,
            )


@pytest.mark.parametrize(
    ("address", "sends", "said"),
    [("", True, "address"), ("https://example.test", False, "e-mail connection")],
)
def test_switching_on_is_refused_without_the_address_or_a_sender(
    monkeypatch: pytest.MonkeyPatch, address: str, sends: bool, said: str
) -> None:
    monkeypatch.setattr(settings, "app_address", lambda *a: address)
    monkeypatch.setattr(settings.channels, "would_send", lambda *a: sends)
    check = settings.NEWS_SIGNUP.write_check
    assert check is not None
    with pytest.raises(ValueError, match=said):
        check(None, uuid4(), True)
    check(None, uuid4(), False)  # switching off is never refused


def test_the_days_count_from_the_message_where_one_was_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1180: typed on day 1, asked on day 30: the link still has its days
    monkeypatch.setattr(news, "resolve", lambda _d, _spec, **_k: 30)
    seen: list[str] = []
    db = SimpleNamespace(scalars=lambda query: seen.append(str(query)) or [])

    news.expired(db, uuid4(), datetime(2030, 6, 1, tzinfo=UTC))  # type: ignore[arg-type]

    assert "coalesce(" in seen[0] and "asked_at" in seen[0].split("coalesce(")[1]
    assert "do nothing and you will get nothing" not in news.TEXT


def test_the_link_is_never_saved_to_outlast_the_sign_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1212, both settings
    (link_days, *_) = news_link.PURPOSE.settings()
    assert link_days.write_check is not None
    monkeypatch.setattr(news_link, "resolve", lambda *a, **k: 31)
    link_days.write_check(None, uuid4(), 31)
    with pytest.raises(ValueError, match="kept 31 days"):
        link_days.write_check(None, uuid4(), 90)

    assert settings.NEWS_KEEP_DAYS.write_check is not None
    monkeypatch.setattr(settings, "resolve", lambda *a, **k: 40)
    settings.NEWS_KEEP_DAYS.write_check(None, uuid4(), 40)
    with pytest.raises(ValueError, match="lasts 40 days"):
        settings.NEWS_KEEP_DAYS.write_check(None, uuid4(), 35)
