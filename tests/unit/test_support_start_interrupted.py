"""A start of the ticket follow-ups that stops half way has set nothing. Written
new, not run.
"""

from __future__ import annotations

import pytest
from dotmac_support_flows import standard


@pytest.mark.parametrize("before", [[], ["the flow of an earlier start"]])
def test_a_start_that_stops_sets_nothing(
    monkeypatch: pytest.MonkeyPatch, before: list[str]
) -> None:
    set_: list[str] = []
    monkeypatch.setattr(standard, "_asked", [])
    # a second start that stops leaves nothing that reads as set up
    monkeypatch.setattr(standard, "_installed", list(before))
    for name in (
        "install_obligation_ports",
        "install_escalation_ports",
        "install_cases",
        "bind_confirmation_mail",
        "bind_working_hours",
        "install_ticketing_ports",
    ):
        monkeypatch.setattr(standard, name, lambda *a, _n=name: set_.append(_n))
    monkeypatch.setattr(standard.calendar, "install", lambda: set_.append("calendar"))

    def not_there() -> None:
        raise RuntimeError("ticketing is not composed yet")

    monkeypatch.setattr(standard, "ticketing_ports", not_there)
    with pytest.raises(RuntimeError):
        standard.install()
    assert set_ == [] and standard._installed == []
    assert len(standard._asked) == 1, "the job would not try again"
