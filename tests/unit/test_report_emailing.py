"""A person e-mails a report: a link to a colleague who can open it, the file
itself to anybody else, and nothing the sender may no longer have."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_reporting import emailing, figures, web
from dotmac_reporting.errors import ReportingRefused

NOW = datetime(2026, 3, 17, 12, tzinfo=UTC)
TENANT, SENDER, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
SCOPE = SimpleNamespace(tenant_id=TENANT)
VIEWER = SimpleNamespace(person_id=SENDER)


@pytest.mark.parametrize(
    "typed", ["", "nobody", "a@b", "a@example.test, b@example.test", "<a@b.test>"]
)
def test_one_address_or_none(typed: str) -> None:
    with pytest.raises(ReportingRefused):
        emailing.address_of(typed)


def test_an_address_is_taken_without_the_space_around_it() -> None:
    assert emailing.address_of(" a@example.test ") == "a@example.test"


@pytest.mark.parametrize("held", [{figures.READ}, {"a.read"}, None])
def test_no_link_to_a_colleague_who_could_not_open_it(
    monkeypatch: pytest.MonkeyPatch, held: set[str] | None
) -> None:
    theirs = None if held is None else SimpleNamespace(holds=held.__contains__)
    sent: list[object] = []
    monkeypatch.setattr(
        emailing.access,
        "require_account",
        stand_in(emailing.access.require_account, lambda *a: None),
    )
    monkeypatch.setattr(
        emailing.access,
        "signed_in_viewer",
        stand_in(emailing.access.signed_in_viewer, lambda *a: theirs),
    )
    monkeypatch.setattr(
        emailing, "find_dataset", lambda *a: SimpleNamespace(permission="a.read")
    )
    monkeypatch.setattr(
        emailing,
        "create_dispatch",
        stand_in(emailing.create_dispatch, lambda *a, **k: sent.append(k)),
    )
    with pytest.raises(ReportingRefused, match="may not open"):
        emailing.send_link(
            None,
            scope=SCOPE,
            viewer=VIEWER,
            to=OTHER,
            address="c@example.test",
            ref="data:a.b",
            dataset_code="a.b",
            title="A",
            path="/reports/report?ref=data%3Aa.b",
            now=NOW,
        )
    assert sent == []


def test_a_file_the_sender_may_not_have_is_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(*a: object, **k: object) -> None:
        raise ReportingRefused("this export is expired")

    sent: list[object] = []
    monkeypatch.setattr(emailing.exports, "openable", refused)
    monkeypatch.setattr(
        emailing,
        "create_dispatch",
        stand_in(emailing.create_dispatch, lambda *a, **k: sent.append(k)),
    )
    with pytest.raises(ReportingRefused):
        emailing.send_file(
            None,
            scope=SCOPE,
            viewer=VIEWER,
            export_id=uuid.uuid4(),
            address="x@example.test",
            now=NOW,
        )
    assert sent == []


def test_the_address_of_a_report_with_a_period_is_not_its_last_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The form as the page posts it: the period keeps its two days and the
    address is read from its own field."""
    seen: dict[str, object] = {}

    def shown(caller: object, params: dict[str, str]) -> SimpleNamespace:
        seen["period"] = web._period(caller, params)[0]
        return SimpleNamespace(
            ref="data:a.b", dataset=SimpleNamespace(code="a.b"), title="A"
        )

    monkeypatch.setattr(web, "_shown", shown)
    monkeypatch.setattr(web, "_href", lambda caller, route, params: "/reports/report")
    monkeypatch.setattr(emailing, "colleague", lambda db, scope, address: OTHER)
    monkeypatch.setattr(
        emailing,
        "send_link",
        stand_in(
            emailing.send_link, lambda db, **said: seen.update(to=said["address"])
        ),
    )
    caller = SimpleNamespace(
        db=SimpleNamespace(begin_nested=nullcontext),
        scope=SCOPE,
        viewer=VIEWER,
        now=lambda: NOW,
    )
    form = {
        "ref": "data:a.b",
        "from": "2026-03-01",
        "to": "2026-03-31",
        "send_to": "c@example.test",
    }
    web.email_report(form=form, caller=caller)
    assert seen == {
        "period": (date(2026, 3, 1), date(2026, 3, 31)),
        "to": "c@example.test",
    }


@pytest.mark.parametrize("name", ["report", "email_preview"])
def test_neither_page_posts_the_address_as_the_periods_end(name: str) -> None:
    text = (
        Path(web.__file__).parent / f"templates/admin/reporting/{name}.html"
    ).read_text()
    assert 'name="to"' not in text and 'text_field("to"' not in text


def test_the_same_file_to_the_same_address_is_not_recorded_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(
        id=uuid.uuid4(), file_name="a.csv", file_format="csv", dataset_code="a.b"
    )
    earlier = datetime(2026, 3, 1, tzinfo=UTC)
    queued = SimpleNamespace(
        created=False,
        dispatch_id=uuid.uuid4(),
        dispatch=SimpleNamespace(created_at=earlier),
    )
    recorded: list[object] = []
    monkeypatch.setattr(emailing.exports, "openable", lambda *a, **k: (row, None))
    monkeypatch.setattr(
        emailing,
        "create_dispatch",
        stand_in(emailing.create_dispatch, lambda *a, **k: queued),
    )
    monkeypatch.setattr(emailing, "_sender", stand_in(emailing._sender, lambda *a: "A"))
    monkeypatch.setattr(
        emailing, "write_audit_event", lambda *a, **k: recorded.append(k)
    )
    said = emailing.send_file(
        None,
        scope=SCOPE,
        viewer=VIEWER,
        export_id=row.id,
        address="x@example.test",
        now=NOW,
    )
    assert said.earlier == earlier and recorded == []


def test_a_file_nobody_was_shown_is_not_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(emailing, "purpose_key", lambda purpose: b"k")
    mine = emailing.shown_seal(SCOPE, SENDER, "file", "x@example.test")
    assert mine == emailing.shown_seal(SCOPE, SENDER, "file", "X@example.test")
    for person, name, address in (
        (OTHER, "file", "x@example.test"),
        (SENDER, "other", "x@example.test"),
        (SENDER, "file", "y@example.test"),
    ):
        assert emailing.shown_seal(SCOPE, person, name, address) != mine
