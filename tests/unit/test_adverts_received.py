"""What a connection reads of a network's adverts, kept and shown."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import ingress, reads
from dotmac_integration.flows import flows_of
from dotmac_integration.reads import advert_day
from dotmac_media_observations import received, service
from dotmac_media_observations.contracts import ExactMoney, InvalidObservation


def test_a_figure_that_was_not_sent_is_not_kept() -> None:
    assert received._values({"seen": None, "clicks": None, "spend": ""}) == {}
    sent = received._values({"seen": 0, "spend": "12.50", "currency": "NGN"})
    assert sent["seen"].value == 0
    assert "clicks" not in sent
    spend = sent["spend"]
    assert isinstance(spend, ExactMoney) and spend.minor_units == 1250


def test_spend_without_a_currency_is_not_kept() -> None:
    assert received._values({"spend": "12.50", "currency": ""}) == {}


def test_spend_that_is_no_number_is_refused() -> None:
    with pytest.raises(InvalidObservation):
        received._values({"spend": "a lot", "currency": "NGN"})


def test_a_record_with_no_receiver_waits() -> None:
    record = SimpleNamespace(tenant_id=uuid4(), payload={})
    with pytest.raises(reads.NoReceiver):
        reads._keep_advert(None, record)


def test_the_adverts_list_is_of_whichever_connector_reads_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_integration import flows

    monkeypatch.setattr(flows, "declared_flows", lambda: (reads.ADVERTS_FLOW,))
    assert flows_of("any_one", {}) == ()
    bound = {reads.ADVERTS_CAPABILITY}
    assert flows_of("any_one", {}, bound) == (reads.ADVERTS_FLOW,)


def test_a_figure_restated_back_is_kept_and_an_unchanged_read_is_not() -> None:
    kept: list[tuple[str, dict[str, object]]] = []

    class _Latest:
        def execute(self, _statement: object) -> object:
            last = (uuid4(), kept[-1][1]) if kept else None
            return SimpleNamespace(first=lambda: last)

    prepared = SimpleNamespace(tenant_id=uuid4(), binding_id=uuid4())
    for minute, seen in enumerate((5, 5, 7, 5)):
        event = advert_day(
            platform="p",
            account="a",
            ref="1",
            level="campaign",
            day="2026-01-01",
            observed_at=f"2026-01-02T00:0{minute}:00+00:00",
            seen=seen,
        )
        held, event_id = ingress._statement(_Latest(), prepared, event)  # type: ignore[arg-type]
        if held is None:
            kept.append((event_id, event.payload))
    assert [payload["seen"] for _, payload in kept] == [5, 7, 5]
    assert len({event_id for event_id, _ in kept}) == 3


def test_a_figure_rewrites_only_its_own_day() -> None:
    said: list[str] = []
    fact = SimpleNamespace(period_id=uuid4())
    envelope = SimpleNamespace(
        id=uuid4(),
        source_observed_at=datetime(2026, 1, 2, tzinfo=UTC),
        restatement_depth=0,
        source_observation_id="one",
        content_fingerprint="f",
    )

    added: list[object] = []

    class _Held:
        def execute(self, statement: object) -> object:
            said.append(str(statement))
            return SimpleNamespace(all=lambda: [(fact, envelope)])

        def add(self, row: object) -> None:
            added.append(row)

        def flush(self) -> None:
            pass

    held = _Held()
    service._refresh_metric(held, uuid4(), fact.period_id)  # type: ignore[arg-type]
    removed = [text for text in said if text.startswith("DELETE")]
    assert len(removed) == 1 and "period_id" in removed[0]
    assert len(added) == 1
