# ruff: noqa: F811, S608 -- pytest fixtures imported by name
"""A second signing key, the trial's reach, and a deploy under steady writes."""

from __future__ import annotations

import json

import pytest
from dotmac_deployment_foundation.errors import PreconditionFailed

from tests.unit.deploy_engine_support import REVISION, App, docker
from tests.unit.test_deploy_engine_docker import app, lab  # noqa: F401

pytestmark = [pytest.mark.slow]


def test_an_image_signed_with_a_second_key_is_refused(app: App) -> None:
    lab = app.lab
    image = lab.images["unsigned"]
    (lab.keys / "second").mkdir(exist_ok=True)
    (lab.keys / "second").chmod(0o777)
    second = [*lab.cosign()]
    second[second.index("-w") + 1] = "/keys/second"
    docker(*second, "generate-key-pair")
    docker(
        *lab.cosign(
            "sign",
            "--key",
            "/keys/second/cosign.key",
            "-a",
            f"commit={REVISION['v2']}",
            "--tlog-upload=false",
            "--allow-insecure-registry",
            "--yes",
            image,
        )
    )
    with pytest.raises(PreconditionFailed) as refused:
        app.engine().prepare(image, REVISION["v2"])
    assert refused.value.code == "signature"
    assert app.served() == "v1"


def test_the_trial_has_no_live_network_and_no_live_volume(app: App) -> None:
    app.engine().prepare(*app.image("v8"))
    assert app.engine().deploy(*app.image("v8"))["result"] == "succeeded"
    slot = app.engine().status()["current"]["slot"]
    (live,) = docker(
        "ps",
        "-q",
        "--filter",
        f"label=com.docker.compose.project={app.name}-web-{'ab'[slot]}",
    ).split()
    docker("exec", live, "sh", "-c", "echo live > /data/upload")
    engine = app.engine()
    looked = []
    checks = engine._trial_checks

    def look(release, values, network):  # type: ignore[no-untyped-def]
        for container in docker(
            "ps", "-q", "--filter", f"label=com.docker.compose.project={network}-web"
        ).split():
            found = json.loads(docker("container", "inspect", container))[0]
            assert set(found["NetworkSettings"]["Networks"]) == {network}
            assert network != app.lab.network
            names = {m.get("Name") for m in found["Mounts"]}
            assert names and f"{app.name}_uploads" not in names
            assert not found["HostConfig"]["PortBindings"]
            assert docker("exec", container, "ls", "/data") == ""
            looked.append(container)
        return checks(release, values, network)

    engine._trial_checks = look  # type: ignore[method-assign]
    engine.prepare(*app.image("v8"))
    assert looked


def test_an_open_deploy_under_steady_writes(app: App) -> None:
    app.sql("CREATE TABLE busy (at timestamptz)")
    app.engine().prepare(*app.image("v2"))
    flag = f"/tmp/{app.db_name}.writing"  # noqa: S108
    docker("exec", app.lab.db, "touch", flag)
    docker(
        "exec",
        "-d",
        "-u",
        "postgres",
        app.lab.db,
        "sh",
        "-c",
        f"while [ -e {flag} ]; do psql -d {app.db_name} "
        "-c 'INSERT INTO busy VALUES (now())' >/dev/null 2>&1; sleep 0.2; done",
    )
    try:
        app.write_values("migfail")
        report = app.engine().deploy(*app.image("v2"))
    finally:
        docker("exec", app.lab.db, "rm", flag)
    assert (report["database"], report["result"]) == ("cannot_tell", "went_back")
    assert report["running_image"] == app.image("v1")[0]
    assert "do not restore" in app.engine().status()["run"]["reason"]
    assert report["restore_loses_work_since"] == report["backup_at"]
    assert app.served() == "v1"
    assert int(app.sql("SELECT count(*) FROM busy")) > 0
