# ruff: noqa: S608
"""Deploys of an invented app against real Docker, PostgreSQL, a registry and
cosign. `DOTMAC_REQUIRE_DOCKER=1` turns the skip into a failure.

Run it in parts with `-k`, each well under 20 minutes; `killed_at_every` alone
is two parts.
"""

from __future__ import annotations

import atexit
import os
import signal
from collections.abc import Iterator

import pytest
from dotmac_deployment_foundation.errors import PreconditionFailed

from tests.unit import deploy_engine_support as lab_support
from tests.unit.deploy_engine_support import App, Lab

_LABS: list[Lab] = []
REQUIRED = os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1"
pytestmark = [pytest.mark.slow]


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Lab]:
    if not lab_support.usable():
        if REQUIRED:
            pytest.fail("Docker or a needed image is not there")
        pytest.skip("run docker_images/run.sh: postgres, registry and cosign images")
    # One registry and database for the whole run, whichever module asks.
    if not _LABS:
        made = Lab(tmp_path_factory.mktemp("lab").resolve())
        atexit.register(made.stop)
        made.start()
        _LABS.append(made)
    yield _LABS[0]


@pytest.fixture
def app(lab: Lab) -> Iterator[App]:
    made = App(lab)
    try:
        yield made.start()
    finally:
        made.remove()


def _prepare(app: App, version: str) -> dict:
    app.engine().prepare(*app.image(version))
    return app.engine().status()["prepared"]


def _deploy(app: App, version: str, broken: str = "none") -> dict:
    app.write_values(broken)
    return app.did(app.engine().deploy(*app.image(version)))


OLD = ["web:v1", "work:v1"]


def test_an_open_deploy_and_going_back(app: App) -> None:
    prepared = _prepare(app, "v2")
    assert prepared["closed"] is False and prepared["pending"] == ["r2"]
    assert set(prepared["measured"]) >= {"backup", "migrate", "start", "old_start"}
    assert app.heads() == "r1", "the trial must not touch the live database"
    assert not app.leftovers()
    assert _deploy(app, "v2")["status"] == "done"
    assert (app.served(), app.heads()) == ("v2", "r2")
    assert app.running_versions() == ["web:v2", "work:v2"]
    assert "return 503;" not in app.routes.read_text()

    assert app.engine().go_back()["result"] == "succeeded"
    assert (app.served(), app.heads()) == ("v1", "r2"), "nothing is downgraded"
    assert app.running_versions() == OLD
    with pytest.raises(PreconditionFailed, match="no earlier version"):
        app.engine().go_back()


def test_a_closed_deploy_then_restore_loses_and_says_so(app: App) -> None:
    assert _prepare(app, "v3")["closed"] is True
    assert _deploy(app, "v3")["status"] == "done"
    assert "return 503;" in app.routes.read_text()
    assert app.served() == "v3"
    with pytest.raises(PreconditionFailed, match="use restore"):
        app.engine().go_back()
    app.sql("INSERT INTO items VALUES (2, 'after reopening')")
    asked = app.command("restore", "--execute")
    assert asked.returncode == 1 and "loses the work since" in asked.stdout
    assert app.served() == "v3"
    assert app.engine().restore()["result"] == "succeeded"
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert app.sql("SELECT id FROM items") == "1"
    assert len(app.databases()) == 2, "the failed one is kept"
    _prepare(app, "v2")  # the kept one does not hold back later backups


@pytest.mark.parametrize(
    "version,broken,database,served,heads",
    [
        ("v2", "migfail", "unchanged", "v1", "r1"),
        ("v2", "mighang", "unchanged", "v1", "r1"),
        ("v2", "migpartial", "changed", "v1", "r1"),
        ("v2", "migdata", "cannot_tell", "v1", "r1"),
        ("v2", "ready", "changed", "v1", "r2"),
        ("v2", "watch", "changed", "v1", "r2"),
        ("v3", "migfail", "unchanged", "v1", "r1"),
        ("v3", "mighang", "unchanged", "v1", "r1"),
    ],
)
def test_it_goes_back_by_itself(
    app: App, version: str, broken: str, database: str, served: str, heads: str
) -> None:
    _prepare(app, version)
    outcome = _deploy(app, version, broken)
    assert (outcome["status"], outcome["database"]) == ("failed", database), outcome
    assert (app.served(), app.heads()) == (served, heads)
    assert app.running_versions() == OLD
    assert not app.leftovers()
    assert (
        app.lab.psql(
            "SELECT count(*) FROM pg_stat_activity WHERE query LIKE '%pg_sleep(600)%'"
            " AND pid <> pg_backend_pid()"
        )
        == "0"
    )


@pytest.mark.parametrize("broken", ["migpartial", "migdata", "ready", "watch"])
def test_a_failed_closed_deploy_stays_closed_until_chosen(
    app: App, broken: str
) -> None:
    _prepare(app, "v3")
    outcome = _deploy(app, "v3", broken)
    assert (outcome["status"], outcome["database"]) == ("needs-choice", "changed")
    assert app.served() == "maintenance"
    assert app.running_versions() == []
    with pytest.raises(PreconditionFailed, match="try-again or restore"):
        _prepare(app, "v2")
    assert app.engine().resume()["result"] == "needs_choice"
    app.write_values("none")
    if broken == "ready":
        assert app.engine().try_again()["result"] == "succeeded"
        assert (app.served(), app.heads()) == ("v3", "r2")
    else:
        assert app.engine().restore()["result"] == "succeeded"
        assert (app.served(), app.heads()) == ("v1", "r1")
        assert app.running_versions() == OLD


def test_the_restored_database_keeps_its_rights_and_settings(app: App) -> None:
    query = (
        "SELECT pg_get_userbyid(datdba),"
        " (SELECT array_agg(a::text ORDER BY a::text) FROM unnest(datacl) a),"
        " (SELECT setconfig::text FROM pg_db_role_setting"
        "   WHERE setdatabase = d.oid AND setrole = 0)"
        f" FROM pg_database d WHERE datname = '{app.db_name}'"
    )
    before = app.lab.psql(query)
    _prepare(app, "v3")
    _deploy(app, "v3", "ready")
    assert app.engine().restore()["result"] == "succeeded"
    assert app.lab.psql(query) == before


# Every step, killed before its effect and after it, then a new process.
OPEN_KILLS = [
    f"{step}:{point}"
    for step in ("check", "backup", "migrate", "start", "ready", "switch", "watch")
    for point in ("start", "done")
] + ["migrate:job", "finish:start", "finish:done"]
CLOSED_KILLS = [
    "close:start",
    "close:done",
    "backup:done",
    "migrate:start",
    "migrate:job",
    "migrate:done",
    "start:done",
    "switch:start",
    "switch:done",
    "finish:done",
]
UNDONE = ("check:", "close:", "backup:", "migrate:start")


@pytest.mark.parametrize(
    "version,kill",
    [("v2", k) for k in OPEN_KILLS] + [("v3", k) for k in CLOSED_KILLS],
)
def test_killed_at_every_step_then_continued(app: App, version: str, kill: str) -> None:
    _prepare(app, version)
    died = app.child("deploy", *app.image(version), kill=kill)
    assert died.returncode == -signal.SIGKILL, died.stderr[-2000:]
    again = app.child("resume")
    assert again.returncode == 0, again.stderr[-2000:]
    state = app.engine().status()
    if kill.startswith(UNDONE):
        assert state["run"]["status"] == "failed", state["run"]
        assert (app.served(), app.heads()) == ("v1", "r1")
        assert app.running_versions() == OLD
    else:
        assert state["run"]["status"] == "done", state["run"]
        assert (app.served(), app.heads()) == (version, "r2")
        assert app.running_versions() == [f"web:{version}", f"work:{version}"]
    assert not app.leftovers()


@pytest.mark.parametrize(
    "kill",
    [
        "recover:start",
        "restore_shut:start",
        "restore_load:done",
        "restore_numbers:done",
        "restore_swap:start",
        "restore:refusing",
        "restore:renamed",
        "restore_swap:done",
        "restore_reopen:done",
        "restore_record:start",
    ],
)
def test_killed_while_going_back_or_restoring(app: App, kill: str) -> None:
    _prepare(app, "v3")
    app.write_values("ready")
    if kill.startswith("recover"):
        died = app.child("deploy", *app.image("v3"), kill=kill)
        assert died.returncode == -signal.SIGKILL, died.stderr[-2000:]
        assert app.child("resume").returncode == 0
        assert app.engine().status()["run"]["status"] == "needs-choice"
        assert app.served() == "maintenance"
        return
    app.engine().deploy(*app.image("v3"))
    app.write_values("none")
    died = app.child("restore", kill=kill)
    assert died.returncode == -signal.SIGKILL, died.stderr[-2000:]
    assert app.child("resume").returncode == 0
    assert app.engine().status()["run"]["status"] == "restored"
    if kill == "restore_swap:start":  # shut and read again, not carried over
        history = (app.engine().journal.folder / "history.jsonl").read_text()
        assert history.count('"restore_numbers"') == 2
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert app.running_versions() == OLD
    assert len(app.databases()) == 2
