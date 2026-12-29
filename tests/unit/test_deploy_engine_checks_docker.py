# ruff: noqa: F811, S310 -- pytest fixtures imported by name; loopback only
"""Healthy is not working, rights after a restore, memory, time without pages."""

from __future__ import annotations

import gzip
import hashlib
import json
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import pytest
from dotmac_deployment_foundation import dataset_backup as capture
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed
from dotmac_deployment_foundation.spec import BackupServer

from tests.unit.deploy_engine_support import DOCKER, App, docker
from tests.unit.test_deploy_engine_docker import OLD, app, lab  # noqa: F401

pytestmark = [pytest.mark.slow]


def test_a_wrong_mark_is_caught_by_sign_in_while_health_passes(app: App) -> None:
    with pytest.raises(StepFailed, match=r"sign-in.*mark on these migrations"):
        app.engine().prepare(*app.image("v4"))
    assert app.engine().status()["prepared"] is None
    assert (app.served(), app.heads()) == ("v1", "r1")
    assert not app.leftovers()


def test_the_same_change_unmarked_deploys_closed_and_says_so(app: App) -> None:
    prepared = app.engine().prepare(*app.image("v5"))
    assert prepared["closes_app"] is True
    assert app.engine().status()["prepared"]["old_version_fails"] == ["sign-in"]
    assert app.engine().deploy(*app.image("v5"))["result"] == "succeeded"
    assert app.served() == "v5"


@pytest.mark.parametrize("broken,code", [("signin", "sign-in"), ("job", "one-job")])
def test_a_healthy_version_that_does_not_work_goes_back(
    app: App, broken: str, code: str
) -> None:
    app.engine().prepare(*app.image("v2"))
    app.write_values(broken)
    outcome = app.did(app.engine().deploy(*app.image("v2")))
    assert outcome["status"] == "failed", outcome
    assert f"checks failed: ['{code}']" in outcome["reason"]
    assert "old version fails" not in outcome["reason"]
    assert app.served() == "v1"
    assert app.running_versions() == OLD


def test_the_old_version_is_checked_after_going_back(app: App) -> None:
    app.engine().prepare(*app.image("v2"))

    def hook(step: str, point: str) -> None:
        if (step, point) == ("switch", "done"):
            app.sql("ALTER TABLE items RENAME COLUMN name TO title")

    outcome = app.did(app.engine(hook=hook).deploy(*app.image("v2")))
    assert outcome["status"] == "failed", outcome
    assert "the old version fails its checks: ['sign-in']" in outcome["reason"]


def test_a_restore_keeps_owners_and_refuses_when_they_differ(app: App) -> None:
    owner = "SELECT tableowner FROM pg_tables WHERE tablename = 'items'"
    app.sql("ALTER TABLE items OWNER TO demo_owner")
    app.engine().prepare(*app.image("v3"))
    app.write_values("ready")
    assert app.engine().deploy(*app.image("v3"))["result"] == "needs_choice"
    manifest = Path(app.engine().status()["run"]["backup"])
    data = json.loads(manifest.read_text())
    entry = next(a for a in data["artifacts"] if a["role"] == "catalogue")
    catalogue = manifest.parent / entry["file"]
    good, recorded = catalogue.read_bytes(), manifest.read_text()
    # The recorded owner differs from what a restore produces.
    text = gzip.decompress(good).decode()
    changed = text.replace(
        "relation|public|items|r|demo_owner", "relation|public|items|r|demo_app"
    )
    assert changed != text
    other = gzip.compress(changed.encode())
    catalogue.write_bytes(other)
    entry.update(bytes=len(other), digest=hashlib.sha256(other).hexdigest())
    manifest.write_text(json.dumps(data))
    outcome = app.did(app.engine().restore())
    assert outcome["status"] == "needs-choice", outcome
    assert "rights differ" in outcome["reason"]
    assert app.served() == "maintenance"
    catalogue.write_bytes(good)
    manifest.write_text(recorded)
    assert capture.run_needed(manifest, time.time() + 90 * 86400), "unfinished"
    assert app.engine().restore()["result"] == "succeeded"
    assert app.sql(owner) == "demo_owner"
    assert capture.run_needed(manifest, time.time() + 13 * 86400)
    assert not capture.run_needed(manifest, time.time() + 15 * 86400)

    # The nightly run, with the failed database kept on the server.
    night = capture.run_backup(
        product="demo",
        environment=app.name,
        dataset=app.engine()
        ._load(app.engine().status()["current"])
        .spec.backup_datasets[0],
        server=BackupServer(container=app.lab.db, database=app.db_name),
        docker=capture.Docker(DOCKER),
        root=app.state / "backups",
    )
    assert night.holds == ()
    assert [n.split("_failed_")[0] for n in night.manifest["kept_databases"]] == [
        app.db_name
    ]


def test_too_little_memory_is_refused_before_starting(app: App) -> None:
    path = app.folder / "environment.toml"
    enough = path.read_text()
    short = enough.replace(
        "memory_reserve_bytes = 0", "memory_reserve_bytes = 1000000000000000"
    )
    assert short != enough
    path.write_text(short)
    with pytest.raises(PreconditionFailed, match=r"free memory: \d+ bytes"):
        app.engine().prepare(*app.image("v2"))
    path.write_text(enough)
    app.engine().prepare(*app.image("v2"))
    path.write_text(short)
    outcome = app.did(app.engine().deploy(*app.image("v2")))
    assert outcome["status"] == "failed" and "free memory" in outcome["reason"]
    assert app.served() == "v1"
    assert app.running_versions() == OLD


def test_pages_answer_throughout_an_open_deploy(app: App) -> None:
    """Follows the route file as a proxy would; no nginx is in the path."""
    app.engine().prepare(*app.image("v2"))
    stop = threading.Event()
    seen: list[tuple[float, bool]] = []

    def watch() -> None:
        while not stop.is_set():
            try:
                port = app.route().rstrip(";").rsplit(":", 1)[1]
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health/ready", timeout=10
                ) as answer:
                    good = answer.status == 200
            except (OSError, IndexError):
                good = False
            seen.append((time.monotonic(), good))
            time.sleep(0.2)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        assert app.engine().deploy(*app.image("v2"))["result"] == "succeeded"
    finally:
        stop.set()
        watcher.join(30)
    failed = sum(1 for _, good in seen if not good)
    print(f"requests {len(seen)}, unanswered {failed}")
    assert len(seen) > 10
    assert failed == 0


def test_the_trial_network_has_no_way_out(app: App) -> None:
    """The same connection works from the app's network and fails from the
    trial's: to another network, and to this server itself."""
    host = app.engine().host
    database = docker(
        "inspect",
        "--format",
        f'{{{{(index .NetworkSettings.Networks "{app.lab.network}").IPAddress}}}}',
        app.lab.db,
    )
    name = f"{app.name}-trial"
    host.create_trial_network(name)

    def run(network: str, *command: str) -> subprocess.CompletedProcess:
        return subprocess.run(  # noqa: S603  # nosec B603
            [DOCKER, "run", "--rm", "--pull", "never", "--network", network,
             app.lab.images["v1"], *command],
            capture_output=True,
            text=True,
        )  # fmt: skip

    def reaches(network: str, address: str, port: int) -> bool:
        probe = f"import socket; socket.create_connection(('{address}', {port}), 5)"
        return run(network, "python", "-c", probe).returncode == 0

    try:
        for address, port in (
            (database, 5432),
            ("host.docker.internal", app.lab.port),
        ):
            assert reaches(app.lab.network, address, port), "control"
            assert not reaches(name, address, port)
        assert "default" not in run(name, "ip", "route").stdout
    finally:
        docker("network", "rm", name)


def test_an_open_deploy_behind_nginx(app: App) -> None:
    """The route file the engine writes, served by a real Nginx. Only the host
    differs from a server: from inside a container it is `host.docker.internal`."""
    front = f"{app.name}-nginx"
    conf = app.folder / "nginx"
    conf.mkdir(mode=0o755)
    (conf / "default.conf").write_text(
        "server { listen 80; location / { include /route/route.conf; } }\n"
    )
    route = conf / "route"
    route.mkdir(mode=0o755)
    path = app.folder / "environment.toml"
    text = path.read_text()
    start = text.index("[proxy]")
    end = text.find("\n[", start + 1)
    path.write_text(
        text[:start]
        + f'[proxy]\nfile = "{route / "route.conf"}"\n'
        + f'reload = ["{DOCKER}", "exec", "{front}", "nginx", "-s", "reload"]\n'
        + 'upstream = "host.docker.internal"\n'
        + (text[end:] if end >= 0 else "")
    )
    port = app.engine().status()["current"]["slot"]
    (route / "route.conf").write_text(
        f"proxy_pass http://host.docker.internal:{app.ports[port]};\n"
    )
    docker(
        "run", "-d", "--name", front, "--label", f"dotmac.s1={app.lab.id}",
        "-p", "127.0.0.1::80",
        "-v", f"{conf / 'default.conf'}:/etc/nginx/conf.d/default.conf:ro",
        "-v", f"{route}:/route:ro",
        "nginx:alpine",
    )  # fmt: skip
    try:
        published = docker("port", front, "80").splitlines()[0].rsplit(":", 1)[1]
        stop = threading.Event()
        seen: list[bool] = []

        def watch() -> None:
            while not stop.is_set():
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{published}/health/ready", timeout=10
                    ) as answer:
                        seen.append(answer.status == 200)
                except OSError:
                    seen.append(False)
                time.sleep(0.2)

        app.engine().prepare(*app.image("v2"))
        time.sleep(2)
        watcher = threading.Thread(target=watch)
        watcher.start()
        try:
            assert app.engine().deploy(*app.image("v2"))["result"] == "succeeded"
        finally:
            stop.set()
            watcher.join(30)
        print(f"nginx requests {len(seen)}, unanswered {seen.count(False)}")
        assert len(seen) > 10
        assert seen.count(False) == 0
    finally:
        docker("rm", "-f", "-v", front, check=False)
