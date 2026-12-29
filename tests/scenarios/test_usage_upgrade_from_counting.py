"""PostgreSQL: the upgrade of an installation as the line is today, at
nac_0009 (A14 of the 201st's section 1), and an upgrade refused halfway and run
again (the rest of A12). One database: A14 has a server of its own, with its
counting row; A1 and A15 have none before the upgrade. Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError

from tests.scenarios.conftest import _own_company
from tests.scenarios.filled_usage import (
    FROM_0009,
    Company,
    G,
    bring_up,
    cast_of,
    clock,
    counted_session,
    made_company,
    old_report,
    rows,
    say,
    superuser,
    take_down,
    there,
    zone_of,
)


@dataclass
class Upgraded:
    database: dict[str, str]
    company: Company
    #: what stood after the refused upgrade
    halfway: dict[str, Any] = field(default_factory=dict)


def _state(database: dict[str, str]) -> dict[str, Any]:
    return {
        "at": {
            row.version_num
            for row in rows(database, "SELECT version_num FROM public.alembic_version")
        },
        "added": there(database, FROM_0009.added()),
        "rows": rows(
            database, "SELECT count(*) FROM mod_netaccess.counting_connections"
        )[0][0],
        "forced": [
            row.relforcerowsecurity
            for row in rows(
                database,
                "SELECT relforcerowsecurity FROM pg_class WHERE oid IN ("
                "'mod_netaccess.sessions'::regclass,"
                " 'mod_netaccess.counting_connections'::regclass)",
            )
        ],
    }


@pytest.fixture(scope="module")
def upgraded(database: dict[str, str]) -> Iterator[Upgraded]:
    worlds = _own_company(database)
    world = next(worlds)
    cast = cast_of(world, database, world.organisation)
    company = made_company(cast, 0, ("a1", "a14", "a15"))
    zone = zone_of(cast)

    def at(day: int, hour: int = 12) -> datetime:
        return datetime(2026, 2, day, hour, tzinfo=zone)

    made = Upgraded(database, company)
    organisation, login = company.organisation, company.logins
    began, heard = at(10, 7), at(10, 11)

    take_down(database, FROM_0009)
    counted_session(
        company, database, zone, "a1", "nas-1", "1001", began, heard, 40 * G
    )
    for via in ("one", "two"):
        counted_session(
            company, database, zone, "a15", "nas-15", "1015", began, at(10, 10),
            40 * G, via=via,
        )  # fmt: skip
    # A14: the stop of 43 was kept, with its moment, and not yet counted
    session = counted_session(
        company, database, zone, "a14", "nas-14", "1014", began, at(10, 9), 40 * G,
        closed="accounting-stop", use_state="proven",
    )  # fmt: skip
    old_report(
        database, organisation, session, "nas-14", "1014", login["a14"], "one",
        began, at(10, 10), 43 * G, kind="stop", kept_at=at(10, 10),
    )  # fmt: skip
    superuser(
        database,
        "UPDATE mod_netaccess.sessions SET input_octets = :o, last_seen_at = :a,"
        " closed_at = :a WHERE id = :s",
        {"o": 43 * G, "a": at(10, 10), "s": session},
    )
    superuser(
        database,
        "INSERT INTO mod_netaccess.counting_connections (id, tenant_id, nas_ref,"
        " connection_ref, from_at, chosen_by) VALUES"
        " (:i, :t, 'nas-14', 'one', :a, 'first report')",
        {"i": uuid.uuid4(), "t": organisation, "a": began},
    )

    superuser(
        database,
        "CREATE FUNCTION public.refuse_one() RETURNS trigger LANGUAGE plpgsql"
        " AS $$ BEGIN RAISE 'refused'; END $$",
        {},
    )
    superuser(
        database,
        "CREATE TRIGGER refuse_one BEFORE INSERT ON"
        " mod_netaccess.counting_connections FOR EACH ROW"
        " EXECUTE FUNCTION public.refuse_one()",
        {},
    )
    with pytest.raises(DBAPIError, match="refused"):
        bring_up(database)
    made.halfway = _state(database)
    superuser(
        database, "DROP TRIGGER refuse_one ON mod_netaccess.counting_connections", {}
    )
    bring_up(database)
    cast.engine.dispose()

    with clock(at(10)):
        say(cast, "nas-1", "1001", login["a1"], "one", began, at(10), 45 * G)
        for via in ("one", "two"):
            say(cast, "nas-15", "1015", login["a15"], via, began, at(10), 45 * G)
    # what is said under a clock is counted after it
    with clock(at(10) + timedelta(minutes=1)):
        cast.run_job("usage", "count_usage")
        cast.run_job("usage", "count_usage")
    yield made
    cast.close()
    next(worlds, None)


def _used(made: Upgraded, case: str) -> int:
    return int(
        rows(
            made.database,
            "SELECT coalesce(sum(total_bytes), 0) FROM mod_usage.usage_days"
            " WHERE service_id = :s",
            s=made.company.services[case],
        )[0][0]
    )


def _counting(made: Upgraded, nas: str) -> list[tuple[str, str]]:
    found = rows(
        made.database,
        "SELECT connection_ref, chosen_by FROM mod_netaccess.counting_connections"
        " WHERE tenant_id = :t AND nas_ref = :n",
        t=made.company.organisation,
        n=nas,
    )
    return [tuple(row) for row in found]


def test_a12_a_refused_upgrade_leaves_nothing(upgraded: Upgraded) -> None:
    stood = upgraded.halfway
    assert {
        "nac_0009_one_counting_connection",
        "us_0005_session_start",
        "ur_0008_top_up_lapsed",
    } <= stood["at"]
    assert stood["added"] == set()
    assert stood["rows"] == 1  # A14's own, from before
    assert stood["forced"] == [True, True]


def test_a12_run_again_it_counts_once(upgraded: Upgraded) -> None:
    assert _used(upgraded, "a1") == 45 * G
    assert _used(upgraded, "a15") == 85 * G
    assert _counting(upgraded, "nas-1") == [("one", "upgrade")]
    assert _counting(upgraded, "nas-15") == [("one", "upgrade")]


def test_a14_a_kept_stop_is_counted_once_and_the_row_stays(
    upgraded: Upgraded,
) -> None:
    assert _used(upgraded, "a14") == 43 * G
    assert _counting(upgraded, "nas-14") == [("one", "first report")]
