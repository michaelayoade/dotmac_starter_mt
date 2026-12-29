"""Who is told when an enquiry comes, a quote is accepted, an order waits."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import definitions, messages


def test_each_message_has_one_reader_and_a_shipped_text() -> None:
    texts = {text.code for text in messages.TEXTS}
    for notice in messages.NOTICES:
        assert len(notice.audiences) == 1
        assert notice.code in texts


def test_an_unknown_owner_is_nobody_not_a_fault() -> None:
    party = uuid4()
    assert messages._to("recipient", party) == {"recipient": (party,)}
    assert messages._to("owner", None) == {"owner": ()}


def test_nobody_is_asked_to_sign_where_signing_cannot_be_told(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(definitions, "SIGNED", [])
    assert messages.ask_to_sign(None, uuid4(), datetime.now(UTC)) == 0


@pytest.mark.parametrize(
    ("typed", "said"), [("A. Obi", "A. Obi"), (None, "Ada Obi Ltd")]
)
def test_the_owner_is_told_the_name_typed_or_whose_quote_it_is(
    monkeypatch: pytest.MonkeyPatch, typed: str | None, said: str
) -> None:
    owner, account_id, lead_id = uuid4(), uuid4(), uuid4()
    quote = SimpleNamespace(
        id=uuid4(),
        number="Q-7",
        customer_id=account_id,
        lead_id=lead_id,
        accepted_typed_name=typed,
    )
    account = SimpleNamespace(party_id=uuid4(), name="Ada Obi Ltd")
    lead = SimpleNamespace(owner_id=owner, party_id=None, subject_label="Ada")
    held = {quote.id: quote, lead_id: lead}
    told: list[dict[str, object]] = []
    monkeypatch.setattr(
        messages,
        "raise_notice",
        stand_in(
            messages.raise_notice,
            lambda _db, _t, notice, **k: told.append({"code": notice.code, **k}),
        ),
    )
    db = SimpleNamespace(
        get=lambda _model, key: held[key],
        execute=lambda _q: SimpleNamespace(first=lambda: account),
    )
    messages.quote_accepted(db, uuid4(), quote.id)
    values = {one["code"]: one["values"] for one in told}
    assert values["sales.quote_won"] == {"number": "Q-7", "name": said}
    assert values["sales.quote_accepted"] == {"number": "Q-7"}
