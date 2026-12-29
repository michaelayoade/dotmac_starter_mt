"""A service is on only when its last cause is gone."""

from __future__ import annotations

from dotmac_services.contracts import CauseKind, CauseSource, ServiceStatus
from dotmac_services.rules import (
    NOT_PAID_SOURCES,
    status_of,
    subscription_causes,
    told,
)


def _status(*causes: CauseKind, overridden: bool = False) -> ServiceStatus:
    return status_of(
        started=True, ended=False, open_causes=causes, overridden=overridden
    )


def test_one_remaining_cause_keeps_a_service_off() -> None:
    assert _status(CauseKind.NOT_PAID, CauseKind.FAULT) != ServiceStatus.ACTIVE
    assert _status(CauseKind.FAULT) == ServiceStatus.SUSPENDED
    assert _status() == ServiceStatus.ACTIVE


def test_only_a_requested_pause_reads_as_paused() -> None:
    assert _status(CauseKind.ASKED) == ServiceStatus.PAUSED
    assert _status(CauseKind.ASKED, CauseKind.BREACH) == ServiceStatus.SUSPENDED


def test_an_override_sets_aside_money_and_limits_only() -> None:
    assert (
        _status(CauseKind.NOT_PAID, CauseKind.LIMIT, overridden=True)
        == ServiceStatus.ACTIVE
    )
    for kept in (CauseKind.FAULT, CauseKind.BREACH, CauseKind.ASKED):
        assert _status(kept, overridden=True) != ServiceStatus.ACTIVE


def test_an_end_cannot_be_overridden() -> None:
    assert _status(CauseKind.END, overridden=True) == ServiceStatus.TERMINATED


def test_nothing_starts_without_an_installation() -> None:
    assert (
        status_of(started=False, ended=False, open_causes=(), overridden=False)
        == ServiceStatus.ORDERED
    )


def test_staff_and_the_module_itself_cannot_say_not_paid() -> None:
    assert CauseSource.STAFF not in NOT_PAID_SOURCES
    assert CauseSource.SYSTEM not in NOT_PAID_SOURCES


def test_a_subscription_that_is_off_gives_a_cause_even_without_a_reason() -> None:
    assert subscription_causes("blocked", frozenset()) == {
        "status:blocked": CauseKind.ASKED
    }
    assert subscription_causes("active", frozenset({"balance_low"})) == {}
    assert subscription_causes("cancelled", frozenset()) == {"ended": CauseKind.END}


def test_a_staff_hold_says_only_the_organisations_words_to_the_customer() -> None:
    assert _status(CauseKind.HOLD) == ServiceStatus.SUSPENDED
    assert _status(CauseKind.HOLD, overridden=True) == ServiceStatus.SUSPENDED
    assert told([CauseKind.HOLD], "Please contact us.") == "Please contact us."
