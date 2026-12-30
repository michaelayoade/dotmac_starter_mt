# ruff: noqa: F811 -- pytest fixtures imported by name
"""The order and report format, values per version, and held backups."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed

from tests.unit.deploy_engine_support import REVISION, App, docker
from tests.unit.test_deploy_engine_docker import OLD, app, lab  # noqa: F401

pytestmark = [pytest.mark.slow]


def _order(app: App, number: int, version: str, **more: object) -> dict:
    image, commit = app.image(version)
    return {
        "order_number": number,
        "image": image,
        "source_commit": commit,
        "expected_running_image": app.engine().status()["current"]["image"],
        "values": {},
        **more,
    }


def _greeting(app: App) -> str:
    project = app.engine().status()["current"]["slot"]
    web = docker(
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={app.name}-web-{'ab'[project]}",
    )
    return docker("exec", web, "printenv", "GREETING")


def test_an_order_from_prepare_to_go_back_keeps_each_versions_values(app: App) -> None:
    seen: list[tuple[str, str]] = []
    engine = app.engine(report=lambda step, state: seen.append((step, state)))
    values = {"GREETING": "bonjour"}
    ready = engine.carry_out("prepare", **_order(app, 1, "v2", values=values))
    assert ready["result"] == "succeeded", ready
    assert ready["closes_app"] is False and ready["free_space"] > 0
    assert set(ready["measured"]) >= {"backup", "migrate"}
    order = _order(
        app,
        2,
        "v2",
        values=values,
        prepare_id=ready["prepare_id"],
        closes_app=False,
        confirm_seconds=0,
    )
    number = 2
    for wrong, code in (
        ({"closes_app": True}, "closes_app"),
        ({"prepare_id": "0" * 32}, "not_prepared"),
        ({"expected_running_image": "other"}, "running_image"),
        ({"values": {"GREETING": "else"}}, "stale_prepare"),
        ({"values": {"DATABASE_URL": "x"}}, "secret_name"),
        ({"values": {"OTHER": "x"}}, "undeclared_value"),
        ({"values": {"GREETING": "a\nBREAK=ready"}}, "bad_value"),
    ):
        number += 1
        refused = engine.carry_out(
            "deploy", **{**order, "order_number": number, **wrong}
        )
        assert (refused["result"], refused["code"]) == ("refused", code)
    extra = {**order, "order_number": 20, "extra": 1}
    assert engine.carry_out("deploy", **extra)["code"] == "fields"
    assert engine.carry_out("deploy", **order)["code"] == "number_used"
    order["order_number"] = 21
    done = engine.carry_out("deploy", **order)
    steps = len(seen)
    assert engine.carry_out("deploy", **order) == done
    assert len(seen) == steps, "delivered twice, carried out once"
    assert done["order_number"] == 21
    assert done["result"] == "succeeded" and done["database_changed"] is True
    assert done["running_image"] == app.lab.images["v2"]
    assert done["backup_ref"] and done["backup_at"]
    assert ("migrate", "done") in seen and ("close", "skipped") in seen
    assert _greeting(app) == "bonjour"

    app.values.write_text(app.values.read_text().replace("=hello", "=changed"))
    back = engine.carry_out(
        "go_back", order_number=22, expected_running_image=done["running_image"]
    )
    assert back["result"] == "succeeded", back
    assert _greeting(app) == "hello"


def test_a_failed_run_that_changed_the_database_forgets_the_earlier_version(
    app: App,
) -> None:
    """Z to A, then A to B fails: Z was never tried on what B left behind."""
    app.engine().prepare(*app.image("v6"))
    assert app.engine().deploy(*app.image("v6"))["result"] == "succeeded"
    assert app.engine().status()["previous"]["image"] == app.lab.images["v1"]
    app.engine().prepare(*app.image("v2"))
    app.write_values("ready")
    failed = app.engine().deploy(*app.image("v2"))
    assert (failed["result"], failed["database_changed"]) == ("went_back", True)
    with pytest.raises(PreconditionFailed, match="no earlier version"):
        app.engine().go_back()


def test_an_image_signed_for_another_commit_is_refused(app: App) -> None:
    with pytest.raises(PreconditionFailed) as refused:
        app.engine().prepare(app.lab.images["other-commit"], REVISION["v2"])
    assert refused.value.code == "signature"
    assert app.running_versions() == OLD


def test_a_held_backup_stops_the_prepare(app: App) -> None:
    app.engine().prepare(*app.image("v2"))
    newest = max((app.state / "backups").rglob("*.dmbackup.json"))
    data = json.loads(Path(newest).read_text())
    data["database_bytes"] *= 1000
    newest.write_text(json.dumps(data))
    with pytest.raises(StepFailed, match=r"database-shrank.*accepted"):
        app.engine().prepare(*app.image("v2"))
    assert app.engine().status()["prepared"] is None


def test_two_datasets_are_backed_up_and_restored_together(app: App) -> None:
    other = f"{app.db_name}_more"
    app.lab.psql(f"CREATE DATABASE {other} OWNER demo_owner")
    app.lab.psql(
        "CREATE TABLE notes (id int); INSERT INTO notes VALUES (1); "
        "GRANT SELECT ON notes TO demo_app",
        other,
    )
    path = app.folder / "environment.toml"
    path.write_text(
        path.read_text()
        + f'\n[datasets.secondary]\ncontainer = "{app.lab.db}"\nname = "{other}"\n'
    )
    app.engine().prepare(*app.image("v7"))
    app.write_values("ready")

    def hook(step: str, point: str) -> None:
        if (step, point) == ("migrate", "done"):
            app.lab.psql("INSERT INTO notes VALUES (2)", other)

    assert app.engine(hook=hook).deploy(*app.image("v7"))["result"] == "needs_choice"
    assert app.lab.psql("SELECT count(*) FROM notes", other) == "2"
    assert app.engine().restore()["result"] == "succeeded"
    assert app.lab.psql("SELECT count(*) FROM notes", other) == "1"
    assert app.heads() == "r1"
    assert (
        len(
            [
                d
                for d in app.lab.psql("SELECT datname FROM pg_database").split()
                if d.startswith(f"{other}_failed_")
            ]
        )
        == 1
    )


def test_the_agents_command_backs_up_rehearses_and_refuses_confirm(app: App) -> None:
    """`app carry-out`: fields on standard input, step lines, one finish report."""

    def carry_out(operation: str, **fields: object) -> list[dict]:
        done = app.command(
            "carry-out",
            stdin=json.dumps({"operation": operation, "fields": fields}),
        )
        assert done.returncode == 0, done.stderr
        return [json.loads(line) for line in done.stdout.splitlines()]

    running = app.lab.images["v1"]
    taken = carry_out("back_up", expected_running_image=running)[-1]["finish"]
    assert taken["result"] == "succeeded" and taken["backup_ref"]
    rehearsed = carry_out("rehearse_backup", expected_running_image=running)
    assert rehearsed[-1]["finish"]["result"] == "succeeded", rehearsed
    refused = carry_out("confirm", expected_running_image=running)[-1]["finish"]
    assert (refused["result"], refused["code"]) == ("refused", "nothing_to_confirm")
    lines = carry_out(
        "prepare",
        image=app.lab.images["v2"],
        source_commit=REVISION["v2"],
        expected_running_image=running,
        values={},
    )
    assert lines[-1]["finish"]["prepare_id"]


def _deploy_and_wait(app: App, **more: object) -> dict:
    app.engine().prepare(*app.image("v2"))
    done = app.engine().deploy(*app.image("v2"), confirm_seconds=600, **more)
    assert done["result"] == "succeeded" and done["confirm_by"], done
    return done


def test_a_confirmed_deploy_stays_and_until_then_nothing_else_starts(
    app: App,
) -> None:
    _deploy_and_wait(app)
    with pytest.raises(PreconditionFailed) as refused:
        app.engine().prepare(*app.image("v1"))
        app.engine().deploy(*app.image("v1"))
    assert refused.value.code == "awaiting_confirm"
    assert app.engine().confirm()["result"] == "succeeded"
    assert app.engine().resume()["confirm_by"] is None
    assert app.engine().status()["current"]["image"] == app.lab.images["v2"]


def test_a_deploy_nobody_confirms_goes_back_by_itself(app: App) -> None:
    _deploy_and_wait(app)
    later = app.engine(clock=lambda: time.time() + 601)
    with pytest.raises(PreconditionFailed) as refused:
        later.confirm()
    assert refused.value.code == "confirm_too_late"
    assert later.resume()["result"] == "succeeded"
    state = app.engine().status()
    assert state["current"]["image"] == app.lab.images["v1"]
    assert state["confirm"] is None
    assert state["confirm_expired"]["image"] == app.lab.images["v2"]


def test_values_files_of_versions_no_longer_kept_are_removed(app: App) -> None:
    app.engine().prepare(*app.image("v2"))
    app.engine().deploy(*app.image("v2"))
    state = app.engine().status()
    kept = {state["current"]["env"], state["previous"]["env"]}
    found = {str(p) for p in (app.state / app.name / "releases").glob("*/*.env")}
    assert kept <= found
    assert not [name for name in found if "/owner-" in name]

