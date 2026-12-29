"""Only a job closes an account, and only one that never had anything."""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import close_unused, standing
from dotmac_customers.contracts import AccountStatus
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import ForbiddenError

_T = UUID(int=1)
_A = UUID(int=2)


def _source(had: bool, label: str = "Open tickets") -> SimpleNamespace:
    return SimpleNamespace(label=label, ever_in=lambda *a: had)


@pytest.mark.parametrize(
    ("sources", "said"),
    [
        ([("a", _source(False))], None),
        ([("a", _source(False)), ("b", _source(True, "Services"))], "Services"),
        (
            [("a", SimpleNamespace(label="Visits"))],
            "Visits (it can't be told)",
        ),
    ],
)
def test_one_that_cannot_say_counts_as_having_had(
    monkeypatch: pytest.MonkeyPatch,
    sources: list[tuple[str, SimpleNamespace]],
    said: str | None,
) -> None:
    monkeypatch.setattr(standing, "_ever_sources", lambda: sources)
    assert standing.ever_had(None, _T, _A) == said


@pytest.mark.parametrize("job", [None, "sales.another_job"])
def test_nobody_but_a_job_with_the_right(
    monkeypatch: pytest.MonkeyPatch, job: str | None
) -> None:
    monkeypatch.setattr(close_unused, "running_job", lambda: job)
    monkeypatch.setattr(
        close_unused,
        "active_permissions",
        lambda: SimpleNamespace(job_rights=lambda _name: frozenset()),
    )
    with pytest.raises(ForbiddenError):
        close_unused.close_unused(
            None, scope=TenantScope(_T), account_id=_A, reason="ended"
        )


@pytest.mark.parametrize(
    ("status", "had", "said"),
    [
        (AccountStatus.NEW, "Unpaid invoices", "the account is not empty: "),
        (AccountStatus.CLOSED, None, "it is closed already"),
    ],
)
def test_one_that_had_something_stays_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
    status: AccountStatus,
    had: str | None,
    said: str,
) -> None:
    right = close_unused.CLOSE_UNUSED_RIGHT
    account = SimpleNamespace(id=_A, status=status)
    monkeypatch.setattr(close_unused, "running_job", lambda: "sales.the_job")
    monkeypatch.setattr(
        close_unused,
        "active_permissions",
        lambda: SimpleNamespace(job_rights=lambda _name: frozenset({right})),
    )
    monkeypatch.setattr(
        close_unused.service, "_locked_account", lambda *a, **k: account
    )
    monkeypatch.setattr(close_unused, "_had", lambda *a: had)
    monkeypatch.setattr(
        close_unused, "write_audit_event", lambda *a, **k: pytest.fail("written")
    )
    monkeypatch.setattr(close_unused, "conflict_savepoint", lambda _db: nullcontext())
    kept = close_unused.close_unused(
        None, scope=TenantScope(_T), account_id=_A, reason="ended"
    )
    assert kept.startswith(said)
    assert account.status is status
