"""Old event content is cleared only where the organisation chose days, and a
copied list keeps its content. Written new, not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_integration import received_clearing


def test_nothing_is_cleared_at_the_start(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(received_clearing, "resolve", lambda *_, **__: 0)
    monkeypatch.setattr(
        received_clearing,
        "purge_expired_payloads",
        lambda *_, **__: (_ for _ in ()).throw(AssertionError("cleared")),
    )
    assert received_clearing.clear_old_events(object(), uuid4()) == 0


def test_the_chosen_days_and_the_left_out_lists(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    asked: dict[str, object] = {}

    def _purge(db, **kwargs):  # type: ignore[no-untyped-def]
        asked.update(kwargs)

        class _Sweep:
            redacted = 3

        return _Sweep()

    monkeypatch.setattr(received_clearing, "resolve", lambda *_, **__: 90)
    monkeypatch.setattr(received_clearing, "purge_expired_payloads", _purge)
    assert received_clearing.clear_old_events(object(), uuid4()) == 3
    assert asked["policy"].payload_retention_days == 90  # type: ignore[attr-defined]
    assert "installation_id NOT IN" in str(asked["only"][0])  # type: ignore[index]
