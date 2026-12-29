"""The agent driving the real deploy engine: real Docker, PostgreSQL, a registry
and cosign. Skips until the engine is in the tree; `DOTMAC_REQUIRE_DOCKER=1`
turns a missing image into a failure.
"""

from __future__ import annotations

import base64
import os
import sys
from collections.abc import Iterator

import pytest

pytest.importorskip("dotmac_deployment_foundation.app")

from dotmac_deploy_agent.agent import Agent  # noqa: E402
from dotmac_deploy_agent.cli import build  # noqa: E402
from dotmac_deploy_agent.config import load  # noqa: E402
from dotmac_deploy_agent.keys import ServerKey  # noqa: E402

from tests.unit import deploy_engine_support as lab_support  # noqa: E402
from tests.unit.deploy_agent_support import SERVER_ID, ControlPlane  # noqa: E402

pytestmark = [pytest.mark.slow]


@pytest.fixture(scope="module")
def lab(tmp_path_factory: pytest.TempPathFactory) -> Iterator[lab_support.Lab]:
    if not lab_support.usable():
        if os.environ.get("DOTMAC_REQUIRE_DOCKER") == "1":
            pytest.fail("Docker or a needed image is not there")
        pytest.skip("run docker_images/run.sh: postgres, registry and cosign images")
    made = lab_support.Lab(tmp_path_factory.mktemp("lab").resolve())
    try:
        made.start()
        # A second key, as a practice machine would have.
        lab_support.docker(
            *made.cosign("generate-key-pair", "--output-key-prefix", "practice")
        )
        made.images["practice"] = made.build(
            "practice", "v2", sign=False, extra="practice"
        )
        lab_support.docker(
            *made.cosign(
                "sign",
                "--key",
                "/keys/practice.key",
                "-a",
                f"commit={lab_support.REVISION['v2']}",
                "--tlog-upload=false",
                "--allow-insecure-registry",
                "--yes",
                made.images["practice"],
            )
        )
        yield made
    finally:
        made.stop()


def test_orders_end_to_end(
    lab: lab_support.Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    app = lab_support.App(lab)
    try:
        app.start()
        cp = ControlPlane()
        server_file = app.folder / "server.toml"
        command = (sys.executable, "-m", "dotmac_deployment_foundation.cli")
        parts = ", ".join(f'"{part}"' for part in command)
        with server_file.open("a") as handle:
            handle.write(
                f'[agent]\nserver_id = "{SERVER_ID}"\nengine = [{parts}]\n'
                'runner = "process"\n'
                f'order_keys = ["{base64.b64encode(cp.public).decode()}"]\n'
            )
        os.chmod(server_file, 0o600)
        os.chmod(app.folder, 0o700)
        os.chmod(lab.root, 0o700)

        def agent() -> Agent:
            state = load(server_file, owner_uid=os.getuid()).agent_dir
            state.parent.mkdir(mode=0o700, exist_ok=True)
            ServerKey(state, create=True)
            made = build(load(server_file, owner_uid=os.getuid()), cp)
            cp.server_public = made.client.key.public
            return made

        def order(operation: str, running: str, **changes: object) -> dict:
            return cp.order(
                operation,
                environment=app.name,
                expected_running_image=lab.images[running],
                **changes,
            )

        def version(name: str, commit: str = "") -> dict:
            return {
                "image": lab.images[name],
                "source_commit": lab_support.REVISION[commit or name],
            }

        def send(envelope: dict) -> dict:
            cp.orders = [envelope]
            before = len(cp.finishes())
            made = agent()
            made.cycle()
            made.wait()
            assert len(cp.finishes()) == before + 1
            return [r for r in cp.reports if r["kind"] == "finish"][-1]

        for refused in ("unsigned", "practice"):
            said = send(order("prepare", "v1", **version(refused, "v2")))
            assert (said["result"], said["code"]) == ("refused", "signature")
            assert app.served() == "v1"

        prepared = send(order("prepare", "v1", **version("v2")))
        assert prepared["result"] == "succeeded", prepared
        deploy = order(
            "deploy",
            "v1",
            prepare_id=prepared["prepare_id"],
            closes_app=prepared["closes_app"],
            **version("v2"),
        )
        said = send(deploy)
        assert said["result"] == "succeeded", said
        assert app.served() == "v2"
        assert [r["step"] for r in cp.reports if r["kind"] == "step"]
        assert send(deploy) == said  # delivered again: the same answer

        said = send(order("go_back", "v2"))
        assert said["result"] == "succeeded", said
        assert app.served() == "v1"

        prepared = send(order("prepare", "v1", **version("v3")))
        assert prepared["result"] == "succeeded", prepared
        away = agent()
        envelope = order(
            "deploy",
            "v1",
            prepare_id=prepared["prepare_id"],
            closes_app=prepared["closes_app"],
            **version("v3"),
        )
        cp.away, before = True, len(cp.reports)
        away.handle(envelope)
        away.wait()
        assert app.served() == "v3" and len(cp.reports) == before
        cp.away, cp.orders = False, []
        agent().cycle()
        assert cp.finishes()[-1] == ("succeeded", None)
    finally:
        app.remove()
