"""A watched router behind an ACS is up while it goes on reporting there."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from dotmac_network_control.readings import _reported

NOW = datetime(2030, 1, 2, 12, tzinfo=UTC)
SILENT = timedelta(minutes=60)


def _said(last):
    return {"devices": [{"last_inform": last}]}


def test_up_while_it_reports_and_down_after_the_silence():
    for minutes, up in ((5, 1), (61, 0)):
        last = (NOW - timedelta(minutes=minutes)).isoformat()
        read = _reported(_said(last), now=NOW, silent=SILENT)
        assert read == {"reachable": (up, "yes_no")}


def test_a_server_that_says_nothing_says_nothing_of_the_router():
    for said in ({"devices": []}, _said(None), {}):
        assert _reported(said, now=NOW, silent=SILENT) is None
