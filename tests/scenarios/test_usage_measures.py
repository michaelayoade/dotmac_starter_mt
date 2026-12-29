"""PostgreSQL: how long it takes (M1 and M4 of the 201st's section 1). Run only
with DOTMAC_MEASURES=1, on a machine of one's own; M1 lasts an hour. The figures
are printed (``-s``). Written new, not run.

M1 is read as: 40,000 sessions open, all of one login and one day; two database
connections keep 67 new reports a second for an hour, in pages of 200, and send
again two for every three new; usage is counted every 15 minutes. The
connector's re-read page is not in it (F1).
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import record_accounting

from alembic import command
from tests.scenarios.conftest import _own_company
from tests.scenarios.filled_usage import (
    cast_of,
    made_company,
    migrating,
    rows,
    saved,
    superuser,
)

pytestmark = pytest.mark.skipif(
    os.getenv("DOTMAC_MEASURES") != "1", reason="run measures/run.sh: DOTMAC_MEASURES=1"
)

_OPEN = 40_000
_SECONDS = 3600
_EVERY = 900
_PAGE = 200
_A_SECOND = 67 / 2  # for each of the two connections

_SESSIONS = (
    "INSERT INTO mod_netaccess.sessions (id, tenant_id, subject_ref, nas_ref,"
    " session_ref, state, started_at, last_seen_at, input_octets, output_octets,"
    " connection_ref) SELECT gen_random_uuid(), :t, :login,"
    " 'nas-' || (n % :servers), n::text, 'active', now() - interval '2 hours',"
    " now() - interval '1 hour', 0, 0, 'one'"
    " FROM generate_series(1, :many) n"
)


@pytest.fixture(scope="module")
def made(database: dict[str, str]) -> Iterator[tuple[Any, ...]]:
    worlds = _own_company(database)
    world = next(worlds)
    cast = cast_of(world, database, world.organisation)
    company = made_company(cast, 0, ("m1",))
    yield database, company
    cast.close()
    next(worlds, None)


def _command(login: str, number: int, said: int, began: datetime) -> RecordAccounting:
    at = datetime.now(UTC)
    return RecordAccounting(
        login,
        f"nas-{number % 4}",
        str(number),
        "interim",
        said * 1_000_000,
        0,
        int((at - began).total_seconds()),
        f"radacct:{number}-{said}",
        at,
        f"{number}-{said}",
        connection_ref="one",
        started_at=began,
    )


def _keep(company: Any, part: int, began: datetime) -> float:
    """One connection's hour; the longest a page's save took."""
    cast, login = company.cast, company.logins["m1"]
    start, sent, longest = time.monotonic(), 0, 0.0
    last_page: list[RecordAccounting] = []
    while time.monotonic() - start < _SECONDS:
        page = [
            _command(
                login,
                2 * ((sent + n) % (_OPEN // 2)) + part + 1,
                1 + (sent + n) // (_OPEN // 2),
                began,
            )
            for n in range(_PAGE)
        ]
        before = time.monotonic()
        saved(cast, *page, *last_page[: 2 * _PAGE // 3])
        longest = max(longest, time.monotonic() - before)
        sent, last_page = sent + _PAGE, page
        time.sleep(max(0.0, sent / _A_SECOND - (time.monotonic() - start)))
    assert sent >= _A_SECOND * _SECONDS * 0.98, "the machine didn't keep the pace"
    return longest


def test_m1_usage_keeps_up_with_two_connections(made: tuple[Any, ...]) -> None:
    database, company = made
    superuser(
        database,
        _SESSIONS,
        {
            "t": company.organisation,
            "login": company.logins["m1"],
            "servers": 4,
            "many": _OPEN,
        },
    )
    cast = company.cast
    began = datetime.now(UTC) - timedelta(hours=2)

    def count() -> tuple[float, Any]:
        before = time.monotonic()
        outcome = cast.run_job("usage", "count_usage")
        return time.monotonic() - before, outcome

    def lag() -> timedelta:
        found = rows(
            database,
            "SELECT read_to FROM mod_usage.usage_feed_places WHERE tenant_id = :t",
            t=company.organisation,
        )
        return datetime.now(UTC) - found[0].read_to

    with ThreadPoolExecutor(2) as pool:
        keeping = [pool.submit(_keep, company, part, began) for part in (0, 1)]
        for run in range(_SECONDS // _EVERY):
            time.sleep(_EVERY)
            took, outcome = count()
            behind = lag()
            print(f"run {run + 1}: {took:.0f} s, {outcome.detail}, lag {behind}")
            assert took < _EVERY
            assert behind <= timedelta(minutes=40)
        longest = max(each.result() for each in keeping)
    print(f"longest save {longest:.1f} s")
    assert longest <= 10

    # one save held for a minute: the run says busy, the next one doesn't
    def read_to() -> datetime:
        return rows(
            database,
            "SELECT read_to FROM mod_usage.usage_feed_places WHERE tenant_id = :t",
            t=company.organisation,
        )[0].read_to

    with cast.staff("collector", frozenset()) as ctx:
        record_accounting(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=_command(company.logins["m1"], 1, 999, began),
        )
        held = time.monotonic()
        assert count()[1].detail == "busy"
        time.sleep(max(0.0, 60 - (time.monotonic() - held)))
    stood = read_to()
    assert count()[1].detail != "busy"
    assert read_to() > stood


def test_m4_how_long_the_upgrade_holds_the_sessions(made: tuple[Any, ...]) -> None:
    database, company = made
    with migrating(database) as config:
        command.downgrade(config, "nac_0010_report_withheld")
    superuser(database, "DELETE FROM mod_netaccess.sessions", {})
    superuser(database, "DELETE FROM mod_netaccess.counting_connections", {})
    superuser(
        database,
        _SESSIONS,
        {
            "t": company.organisation,
            "login": company.logins["m1"],
            "servers": 400,
            "many": 5_000_000,
        },
    )
    superuser(database, "ANALYZE mod_netaccess.sessions", {})
    with migrating(database) as config:
        before = time.monotonic()
        command.upgrade(config, "nac_0011_counting_at_upgrade")
        took = time.monotonic() - before
    print(f"nac_0011 on 5,000,000 sessions: {took:.0f} s, the lock as long")
    chosen = rows(database, "SELECT count(*) FROM mod_netaccess.counting_connections")[
        0
    ][0]
    assert chosen == 400
    with migrating(database) as config:
        command.upgrade(config, "heads")
