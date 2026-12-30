"""A connection as an administrator sets it up: added on the Connections page,
tested and turned on there, and chosen to send. Written new, not run."""

from __future__ import annotations

from tests.scenarios.browser import Browser
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.queued import run_queued

_NEW = "/admin/connections/new"


def added_on_page(
    cast: Cast, held: Held, office: Browser, kind: str, **fields: str
) -> str:
    """Added, tested and turned on; returns the connection's page. ``fields``:
    the form's own (``c_`` settings, ``p_`` passwords)."""
    made = office.send(
        office.open(f"{_NEW}?kind={kind}"),
        _NEW,
        kind=kind,
        name=f"Walk {kind} {held.run[:8]}",
        **fields,
    )
    assert made.status_code == 303, "the connection was not added"
    address = str(made.headers["location"])
    tried = office.send(office.open(address), f"{address}/test", activate="on")
    assert tried.status_code == 303, "the test was not asked for"
    assert run_queued(cast, "integration:connection_test", "connection_test:%")
    # the page draws the full address, so only its end is looked for
    assert f'{address}/pause"' in office.open(address).text, "not turned on"
    return address


def sends_everything(office: Browser, address: str) -> None:
    """Chosen, on its page, to send what no other connection is named for."""
    saved = office.send(office.open(address), f"{address}/sends", rest="on", kinds="")
    assert saved.status_code == 303, "not chosen to send"
