# ruff: noqa: F811, S608 -- pytest fixtures imported by name
"""Against the lab: odd characters in values, uploads, a client that will not go."""

from __future__ import annotations

import pytest
from dotmac_deployment_foundation.errors import PreconditionFailed

from tests.unit.deploy_engine_support import App, docker
from tests.unit.test_deploy_engine_docker import app, lab  # noqa: F401

pytestmark = [pytest.mark.slow]

ODD = """a$b ${HOME} $$ "double" 'single' back\\slash #tail"""


def _env_of(container: str) -> str:
    return docker(
        "container",
        "inspect",
        container,
        "--format",
        "{{range .Config.Env}}{{println .}}{{end}}",
    )


def _service(app: App, project: str, service: str) -> str:
    (found,) = docker(
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={app.name}-{project}",
        "--filter",
        f"label=com.docker.compose.service={service}",
    ).split()
    return found


def test_odd_characters_reach_web_worker_and_migration_unchanged(app: App) -> None:
    jobs = []

    def hook(step: str, point: str) -> None:
        if (step, point) == ("migrate", "job"):
            # The trial's migration first, then the live one.
            names = docker("ps", "-a", "--format", "{{.Names}}").split()
            for name in (f"{app.name}-trial-migrate", f"{app.name}-migrate"):
                if name in names:
                    jobs.append(_env_of(name))

    values = {"GREETING": ODD}
    engine = app.engine(hook=hook)
    engine.prepare(*app.image("v2"), values=values)
    assert engine.deploy(*app.image("v2"), values=values)["result"] == "succeeded"
    web = "web-" + "ab"[engine.status()["current"]["slot"]]
    seen = [
        _env_of(_service(app, web, "app")),
        _env_of(_service(app, "work", "worker")),
        *jobs,
    ]
    assert len(seen) == 4
    for env in seen:
        assert f"GREETING={ODD}" in env.splitlines()


def test_uploads_are_shared_kept_and_may_not_be_dropped(app: App) -> None:
    app.engine().prepare(*app.image("v8"))
    assert app.engine().deploy(*app.image("v8"))["result"] == "succeeded"
    slot = app.engine().status()["current"]["slot"]
    web = _service(app, "web-" + "ab"[slot], "app")
    docker("exec", web, "sh", "-c", "echo kept > /data/upload")
    worker = _service(app, "work", "worker")
    assert docker("exec", worker, "cat", "/data/upload") == "kept"
    with pytest.raises(PreconditionFailed) as refused:
        app.engine().prepare(*app.image("v3"))
    assert refused.value.code == "volume_removed"


def test_a_client_that_reconnects_at_once_does_not_stop_a_restore(app: App) -> None:
    app.engine().prepare(*app.image("v3"))
    app.write_values("ready")
    app.did(app.engine().deploy(*app.image("v3")))
    app.write_values("none")
    flag = f"/tmp/{app.db_name}.stay"  # noqa: S108
    docker("exec", app.lab.db, "touch", flag)
    docker(
        "exec",
        "-d",
        "-u",
        "postgres",
        app.lab.db,
        "sh",
        "-c",
        f"while [ -e {flag} ]; do "
        f"psql -d {app.db_name} -c 'select pg_sleep(30)' >/dev/null 2>&1; done",
    )
    try:
        assert app.engine().restore()["result"] == "succeeded"
    finally:
        docker("exec", app.lab.db, "rm", flag)
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert (
        app.lab.psql(
            "SELECT bool_and(datallowconn) FROM pg_database "
            f"WHERE datname LIKE '{app.db_name}%'"
        )
        == "t"
    )
