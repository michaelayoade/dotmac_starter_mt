"""PostgreSQL, two connections at once (B1 and B3 of the 201st's section 1):
the first reports of one access server arrive over two sign-in connections
together, and a report is held open while usage is counted. Written new, not
run.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import record_accounting

from tests.scenarios.conftest import _own_company
from tests.scenarios.filled_usage import (
    Company,
    cast_of,
    made_company,
    report,
    rows,
    saved,
    say,
    zone_of,
)

_M = 1_000_000


@dataclass
class Walk:
    database: dict[str, str]
    company: Company


@pytest.fixture(scope="module")
def walk(database: dict[str, str]) -> Iterator[Walk]:
    worlds = _own_company(database)
    world = next(worlds)
    cast = cast_of(world, database, world.organisation)
    yield Walk(database, made_company(cast, 0, ("b1", "b3", "other")))
    cast.close()
    next(worlds, None)


def _report(walk: Walk, nas: str, via: str, at: datetime) -> RecordAccounting:
    return report(
        nas,
        "7001",
        walk.company.logins["b1"],
        via,
        at - timedelta(seconds=600),
        at,
        _M,
    )


def test_b1_two_first_reports_of_one_server_make_one_counting_row(
    walk: Walk,
) -> None:
    cast, at = walk.company.cast, datetime.now(UTC)
    with ThreadPoolExecutor(1) as pool:
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=_report(walk, "nas-b1", "one", at),
            )
            second: Future[None] = pool.submit(
                saved, cast, _report(walk, "nas-b1", "two", at)
            )
            time.sleep(1)  # it arrives while the first is not yet saved
            assert not second.done(), "the second did not wait for the first"
        second.result(timeout=30)
    for query, expected in (
        ("SELECT count(*) FROM mod_netaccess.counting_connections", 1),
        ("SELECT count(*) FROM mod_netaccess.accounting_observations", 2),
        ("SELECT count(*) FROM mod_netaccess.sessions", 2),
    ):
        found = rows(
            walk.database,
            f"{query} WHERE tenant_id = :t AND nas_ref = 'nas-b1'",
            t=walk.company.organisation,
        )
        assert found[0][0] == expected, query


def test_b3_usage_says_busy_while_a_save_is_held_and_counts_it_once(
    walk: Walk,
) -> None:
    cast, login = walk.company.cast, walk.company.logins
    # both hours, or what there is of the month: a report over its end is unclear
    now = datetime.now(zone_of(cast))
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    span = min(timedelta(hours=2), now - first)
    start = now - span
    # the first counter of a server never heard before counts nothing
    for part, octets in ((0, 0), (1, 40 * _M)):
        say(
            cast, "nas-b3", "7003", login["b3"], "one", start,
            start + part * span / 4, octets,
        )  # fmt: skip
    cast.run_job("usage", "count_usage")

    def place() -> Any:
        return rows(
            walk.database,
            "SELECT read_to FROM mod_usage.usage_feed_places WHERE tenant_id = :t",
            t=walk.company.organisation,
        )[0].read_to

    def used() -> int:
        return int(
            rows(
                walk.database,
                "SELECT coalesce(sum(total_bytes), 0) FROM mod_usage.usage_days"
                " WHERE service_id = :s",
                s=walk.company.services["b3"],
            )[0][0]
        )

    stood = place()
    assert used() == 40 * _M

    def another() -> float:
        time.sleep(1)  # the run is then asking for its turn
        began = time.monotonic()
        saved(
            cast,
            report(
                "nas-other",
                "7004",
                login["other"],
                "one",
                start,
                datetime.now(UTC),
                _M,
            ),
        )
        return time.monotonic() - began

    with ThreadPoolExecutor(1) as pool:
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=RecordAccounting(
                    login["b3"],
                    "nas-b3",
                    "7003",
                    "interim",
                    45 * _M,
                    0,
                    int((span / 2).total_seconds()),
                    "radacct:nas-b3-held",
                    start + span / 2,
                    "nas-b3-held",
                    connection_ref="one",
                    started_at=start,
                ),
            )
            waited = pool.submit(another)
            began = time.monotonic()
            outcome = cast.run_job("usage", "count_usage")
            took = time.monotonic() - began
            assert outcome.detail == "busy"
            assert took < 16
            assert waited.result(timeout=30) < 6
            assert place() == stood
            assert used() == 40 * _M
    cast.run_job("usage", "count_usage")
    cast.run_job("usage", "count_usage")
    assert used() == 45 * _M
    assert place() > stood
