"""Bank files after a restore (D-1795): each account is shut until compared.
Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import account_changes, bankfile
from dotmac_kernel.app_keys import LastRestore
from dotmac_kernel.exceptions import BadRequestError, ConflictError

TENANT = uuid4()


def _restore(day: int, since: int | None = None) -> LastRestore:
    return LastRestore(
        f"m{day}",
        None if since is None else datetime(2026, 3, since, 8, tzinfo=UTC),
        datetime(2026, 3, day, 8, tzinfo=UTC),
        datetime(2026, 3, day, 9, tzinfo=UTC),
    )


AFTER = datetime(2026, 3, 25, tzinfo=UTC)


def _ask(monkeypatch, restores, *, compared: dict, shown=lambda *a: False, said=AFTER):
    """``compared``: account id to the day a person compared it up to;
    ``said``: when."""
    monkeypatch.setattr(bankfile, "restores", lambda db: tuple(restores))
    monkeypatch.setattr(bankfile, "company_day", lambda db, t, at: at.date())
    monkeypatch.setattr(bankfile, "resolve", lambda db, spec, **k: spec.default)
    monkeypatch.setattr(bankfile, "_shown_by_statements", shown)
    db = SimpleNamespace(
        get=lambda model, key: SimpleNamespace(
            compared_until=compared.get(key), compared_at=said
        )
    )
    return lambda account: bankfile._not_before_compared(db, TENANT, account)


def test_never_restored_asks_nothing_about_the_account(monkeypatch) -> None:
    monkeypatch.setattr(bankfile, "restores", lambda db: ())
    bankfile._not_before_compared(None, TENANT, uuid4())


def test_one_account_open_the_other_shut(monkeypatch) -> None:
    done, not_done = uuid4(), uuid4()
    ask = _ask(monkeypatch, [_restore(10)], compared={done: date(2026, 3, 10)})
    ask(done)
    with pytest.raises(ConflictError):
        ask(not_done)


@pytest.mark.parametrize(("hour", "open_"), [(7, False), (9, True)])
def test_a_word_from_before_the_pause_opens_nothing(
    hour: int, open_: bool, monkeypatch
) -> None:
    account = uuid4()
    ask = _ask(
        monkeypatch,
        [_restore(10)],
        compared={account: date(2026, 3, 10)},
        said=datetime(2026, 3, 10, hour, tzinfo=UTC),
    )
    if open_:
        ask(account)
    else:
        with pytest.raises(ConflictError):
            ask(account)


def test_a_second_restore_does_not_open_what_the_first_shut(monkeypatch) -> None:
    account = uuid4()
    ask = _ask(
        monkeypatch,
        [_restore(10, since=9), _restore(20, since=19)],
        compared={account: date(2026, 3, 9)},
        # only the second restore's days are shown by statements
        shown=lambda db, t, a, restore, until: until == date(2026, 3, 20),
    )
    with pytest.raises(ConflictError, match="15 March"):
        ask(account)


def _statements(periods, *, balances=(1, 1), imported: int = 25):
    """(first day, last day, opening, closing, imported) for each period."""
    at = datetime(2026, 3, imported, 12, tzinfo=UTC)
    return [(date(2026, 3, a), date(2026, 3, b), *balances, at) for a, b in periods]


def _shown(rows, *, unaccounted=None, since=9, days=5) -> bool:
    db = SimpleNamespace(
        execute=lambda query: iter(rows), scalar=lambda query: unaccounted
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bankfile, "company_day", lambda d, t, at: at.date())
        mp.setattr(bankfile, "resolve", lambda d, spec, **k: days)
        return bankfile._shown_by_statements(
            db, TENANT, uuid4(), _restore(10, since=since), date(2026, 3, 10)
        )


@pytest.mark.parametrize(
    ("periods", "unaccounted", "open_"),
    [
        ([(9, 15)], None, True),
        ([(9, 9), (10, 10), (11, 15)], None, True),
        # two full statements that overlap
        ([(9, 12), (11, 15)], None, True),
        # not the bank's days past the pause's day
        ([(9, 13)], None, False),
        ([(9, 10)], None, False),
        # a day in no statement may hide a payment
        ([(9, 9), (11, 15)], None, False),
        ([(11, 15)], None, False),
        # money out that nothing here accounts for
        ([(9, 15)], uuid4(), False),
    ],
)
def test_what_the_statements_show(periods, unaccounted, open_) -> None:
    assert _shown(_statements(periods), unaccounted=unaccounted) is open_


@pytest.mark.parametrize("balances", [(None, 1), (1, None), (None, None)])
def test_a_statement_without_both_balances_shows_nothing(balances) -> None:
    every_day = [(day, day) for day in range(9, 16)]
    assert _shown(_statements(every_day, balances=balances)) is False


@pytest.mark.parametrize(("imported", "open_"), [(15, False), (16, True)])
def test_a_statement_shows_only_days_that_had_ended(imported, open_) -> None:
    assert _shown(_statements([(9, 15)], imported=imported)) is open_


def test_the_banks_days_are_a_setting() -> None:
    assert _shown(_statements([(9, 13)]), days=3) is True
    assert _shown(_statements([(9, 13)]), days=5) is False


def test_an_unknown_backup_time_needs_a_person() -> None:
    assert _shown(_statements([(1, 20)]), since=None) is False


def test_the_word_without_the_tick_is_refused(monkeypatch) -> None:
    person = uuid4()
    monkeypatch.setattr(
        account_changes, "signed_in_person", lambda db: SimpleNamespace(id=person)
    )
    monkeypatch.setattr(account_changes, "company_day", lambda *a: date(2026, 3, 13))
    ctx = SimpleNamespace(db=None, tenant_id=TENANT, actor_id=str(person), now=AFTER)
    with pytest.raises(BadRequestError):
        account_changes.compared_action(ctx, uuid4(), {"day": "2026-03-12"})


def test_the_comparison_is_recorded_as_the_kernel_presses_it(monkeypatch) -> None:
    """The kernel hands an action the record's id as a UUID, never as text."""
    person, account_id = uuid4(), uuid4()
    account = SimpleNamespace(
        id=account_id, tenant_id=TENANT, compared_until=None, compared_at=None
    )
    written: list[dict] = []
    monkeypatch.setattr(
        account_changes, "signed_in_person", lambda db: SimpleNamespace(id=person)
    )
    monkeypatch.setattr(account_changes, "company_day", lambda *a: date(2026, 3, 13))
    monkeypatch.setattr(
        account_changes, "write_audit_event", lambda db, **said: written.append(said)
    )
    db = SimpleNamespace(get=lambda *a, **k: account, flush=lambda: None)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id=str(person), now=AFTER)
    account_changes.compared_action(
        ctx, account_id, {"day": "2026-03-12", "looked": "1"}
    )
    assert account.compared_until == date(2026, 3, 12)
    assert [line["entity_id"] for line in written] == [str(account_id)]
