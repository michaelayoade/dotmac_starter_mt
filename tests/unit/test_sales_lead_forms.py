"""What a platform's lead form is taken as. New tests from the rules, unrun;
the save against a database is not covered here."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_sales import intake, lead_forms
from dotmac_sales.manifest import DECLARED
from dotmac_sales.models import MatchedField


class _Db:
    def __init__(self, matches: tuple[Any, ...] = ()) -> None:
        self.matches = matches
        self.added: list[Any] = []

    def scalar(self, _query: Any) -> None:
        return None

    def scalars(self, _query: Any) -> Any:
        return SimpleNamespace(all=lambda: list(self.matches))

    def add(self, row: Any) -> None:
        self.added.append(row)

    def get(self, *_: Any) -> None:
        return None


def _record(**more: Any) -> SimpleNamespace:
    lead = {
        "platform": "linkedin",
        "lead_id": "made-up-1",
        "form_id": "f1",
        "submitted_at": "2026-01-02T03:04:05+00:00",
        "person": {"name": "Made Up", "email": "made.up@example.test"},
        "answers": [{"field": "budget", "values": ["a lot"]}],
        "consents": [],
        **more,
    }
    return SimpleNamespace(tenant_id=uuid4(), installation_id=uuid4(), payload=lead)


def _match(field_name: str, ours: MatchedField, form_ref: str = "") -> SimpleNamespace:
    return SimpleNamespace(field_name=field_name, ours=ours.value, form_ref=form_ref)


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    said: dict[str, Any] = {}
    monkeypatch.setattr(lead_forms, "lead_connections", lambda *a: ())
    monkeypatch.setattr(lead_forms, "set_audit_actor", lambda *a, **k: None)
    monkeypatch.setattr(
        lead_forms, "capture_enquiry", lambda _db, **kw: said.update(kw)
    )
    return said


def test_a_test_lead_is_never_a_lead() -> None:
    assert lead_forms.take_lead(None, _record(test=True)) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("more", "refusal"),
    [
        ({"lead_id": ""}, lead_forms.LeadWithoutId),
        ({"submitted_at": "yesterday"}, lead_forms.LeadWithoutTime),
        ({"person": {"email": "a@example.test"}}, lead_forms.LeadWithoutName),
        ({"person": {"name": "Made Up"}}, lead_forms.LeadWithoutEmailOrPhone),
    ],
)
def test_a_lead_that_cannot_be_taken_says_why_by_its_name(
    taken: dict[str, Any], more: dict[str, Any], refusal: type[Exception]
) -> None:
    with pytest.raises(refusal):
        lead_forms.take_lead(_Db(), _record(**more))  # type: ignore[arg-type]
    assert not taken


def test_every_answer_is_kept_matched_or_not(taken: dict[str, Any]) -> None:
    db = _Db()
    lead_forms.take_lead(db, _record())  # type: ignore[arg-type]
    assert [(row.field_name, row.said) for row in db.added] == [("budget", "a lot")]
    assert taken["consent_how"] == ""
    assert taken["consent_channels"] == ()


@pytest.mark.parametrize(
    ("words", "given", "matched", "channels"),
    [
        ("Send me offers", True, True, ("email",)),
        ("", True, True, ()),
        ("Send me offers", False, True, ()),
        ("Send me offers", True, False, ()),
    ],
)
def test_a_marketing_yes_needs_the_words_the_yes_and_the_match(
    taken: dict[str, Any],
    words: str,
    given: bool,
    matched: bool,
    channels: tuple[str, ...],
) -> None:
    matches = (_match("c1", MatchedField.MARKETING_EMAIL),) if matched else ()
    consent = {
        "key": "c1",
        "text": words,
        "given": given,
        "at": "2026-01-02T03:04:05+00:00",
    }
    lead_forms.take_lead(_Db(matches), _record(consents=[consent]))  # type: ignore[arg-type]
    assert taken["consent_channels"] == channels


def test_what_is_said_for_one_form_wins() -> None:
    db = _Db(
        (
            _match("Company", MatchedField.MESSAGE, "f1"),
            _match("company", MatchedField.IGNORE),
        )
    )
    found = lead_forms._matches(db, uuid4(), "f1")  # type: ignore[arg-type]
    assert found == {"company": MatchedField.MESSAGE}


def test_both_platforms_that_are_asked_and_the_one_that_calls_in() -> None:
    assert [flow.connector_key for flow in lead_forms.FLOWS] == [
        "meta_social",
        "linkedin",
    ]
    assert lead_forms.CALLED_IN.connector_key == ""
    assert {flow.capability_id for flow in lead_forms.FLOWS} == {
        lead_forms.CALLED_IN.capability_id
    }


@pytest.mark.parametrize(
    ("method", "customer", "earlier_no"),
    [
        ("lead_form", True, False),
        ("form", True, False),
        ("lead_form", False, True),
        ("form", False, True),
    ],
)
def test_a_stranger_s_yes_is_not_applied(
    monkeypatch: pytest.MonkeyPatch, method: str, customer: bool, earlier_no: bool
) -> None:
    """Neither on a customer's address nor over an earlier no, on either form; a
    lead of its own is still made."""
    address = "made.up@example.test"
    monkeypatch.setattr(
        intake, "_customers_reached", lambda *a: {address} if customer else set()
    )
    monkeypatch.setattr(
        intake, "said_no", lambda *a: {address} if earlier_no else set()
    )
    monkeypatch.setattr(
        intake,
        "_open_lead",
        lambda *a: pytest.fail("a customer's is never joined") if customer else None,
    )
    monkeypatch.setattr(intake, "make_person", lambda *a, **k: uuid4())
    monkeypatch.setattr(
        intake, "resolve", lambda _db, spec, **_k: spec.key == "lead_dedup"
    )
    monkeypatch.setattr(intake, "_campaign_of_advert", lambda *a: None)
    monkeypatch.setattr(intake, "TAKEN", [])
    asked: list[list[tuple[str, str]]] = []
    monkeypatch.setattr(intake, "YES_ASKED", [lambda _d, _t, _e, to: asked.append(to)])
    monkeypatch.setattr(intake, "say_yes", lambda *a, **k: pytest.fail("not applied"))
    monkeypatch.setattr(
        intake,
        "_origin_columns",
        lambda *a: {"campaign_id": None, "advert_ref": None},
    )
    db = _Db()
    db.flush = lambda: None  # type: ignore[attr-defined]
    intake.capture_enquiry(
        db,  # type: ignore[arg-type]
        tenant_id=uuid4(),
        actor=uuid4(),
        actor_type="system",
        enquiry_id=uuid4(),
        name="Made Up",
        email=address,
        phone="",
        message="",
        method=method,
        source_kind="linkedin",
        source_ref="made-up-2",
        consent_how="lead-form:made-up",
        consent_channels=("email",),
        received_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    assert any(getattr(row, "status", None) == "new" for row in db.added)
    # a customer's address is asked to confirm; one that said no never is
    assert asked == ([[("email", address)]] if customer else [])


def test_lead_forms_are_sales_link_with_the_integrator() -> None:
    """Loaded only where both are listed; sales names nothing of it otherwise."""
    assert set(lead_forms.module.joins) == {"sales", "integration"}
    assert [ref.target for ref in DECLARED["links"]] == [
        "dotmac_sales.lead_forms:module"
    ]
