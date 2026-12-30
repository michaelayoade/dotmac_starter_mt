"""What an image's compose file may ask for, read by the real `docker compose`.

No daemon is needed: nothing is started.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from dotmac_deployment_foundation.app.config import load_server
from dotmac_deployment_foundation.app.engine import Engine
from dotmac_deployment_foundation.app.release import Release, load_release
from dotmac_deployment_foundation.errors import (
    DeploymentFoundationError,
    PreconditionFailed,
    SpecError,
)

from tests.unit.test_deploy_engine import FIXTURE, IMAGE, _server

DOCKER = shutil.which("docker") or ""
pytestmark = pytest.mark.skipif(not DOCKER, reason="needs docker")
BASE = (FIXTURE / "deploy" / "v8" / "compose.yml").read_text()
APP = '    command: ["python", "/app/app.py", "web"]\n'


def _engine(tmp_path: Path) -> Engine:
    path = _server(tmp_path)
    path.write_text(path.read_text().replace("/usr/bin/docker", DOCKER))
    return Engine(load_server(path), "one")


def _release(tmp_path: Path, compose: str) -> Release:
    facts = tmp_path / "facts"
    facts.mkdir(exist_ok=True)
    for name in ("product.toml", "release.json"):
        (facts / name).write_text((FIXTURE / "deploy" / "v8" / name).read_text())
    (facts / "compose.yml").write_text(compose)
    return load_release(facts, image=IMAGE, source_commit="b" * 40)


def _run(tmp_path: Path, compose: str, *, trial: bool = False) -> dict:
    return _engine(tmp_path)._compose_file(
        _release(tmp_path, compose),
        env_file="/srv/values",
        port=4321,
        network="net",
        trial=trial,
    )


def _app(extra: str) -> str:
    assert BASE.count(APP) == 1
    return BASE.replace(APP, APP + extra)


def _swap(old: str, new: str) -> str:
    assert old in BASE
    return BASE.replace(old, new, 1)


def test_the_accepted_file_is_the_engines_own(tmp_path: Path) -> None:
    ran = _run(tmp_path, BASE)
    for service in ran["services"].values():
        assert service["env_file"] == [
            {"path": "/srv/values", "format": "raw", "required": True}
        ]
        assert service["volumes"][0]["source"] == "uploads"
    assert ran["volumes"] == {"uploads": {"external": True, "name": "one_uploads"}}
    assert ran["networks"] == {"default": {"name": "net", "external": True}}
    trial = _run(tmp_path, BASE, trial=True)
    assert trial["volumes"] == {}
    assert "ports" not in trial["services"]["app"]
    assert trial["services"]["app"]["volumes"] == [
        {"type": "volume", "target": "/data", "read_only": False}
    ]


@pytest.mark.parametrize(
    "compose,named",
    [
        (_app("    privileged: true\n"), "privileged"),
        (_app("    network_mode: host\n"), "network"),
        (_app("    pid: host\n"), "pid"),
        (_app('    devices: ["/dev/null:/dev/x"]\n'), "devices"),
        (_app("    cap_add: [SYS_ADMIN]\n"), "cap_add"),
        (_app('    extra_hosts: ["a:192.0.2.1"]\n'), "extra_hosts"),
        (_app("    environment: {A: b}\n"), "environment"),
        (_app("    user: root\n"), "user"),
        (
            _swap("uploads:/data]", 'uploads:/data, "/var/run/docker.sock:/s"]'),
            "mount: bind",
        ),
        (_swap("uploads:/data]", 'uploads:/data, "/etc:/x:ro"]'), "mount: bind"),
        (_swap("uploads:/data]", "uploads:/data, other:/o]"), "compose"),
        (_swap("    volumes: [uploads:/data]\n", ""), "not exactly those"),
        (
            _swap("  uploads:\n", "  uploads:\n    driver_opts: {type: none}\n"),
            "driver_opts",
        ),
        (_swap("  uploads:\n", "  uploads:\n    name: elsewhere\n"), "uploads"),
        (_swap("${DOTMAC_IMAGE}", "nginx"), "image"),
        (_swap("${DOTMAC_ENV_FILE}", "/etc/hostname"), "env_file"),
        (_swap("127.0.0.1:", "0.0.0.0:"), "publishes"),
        (_swap("name: ${DOTMAC_NETWORK}", "name: other"), "default network"),
        (
            _app("    networks: [default, extra]\n") + "  extra:\n    external: true\n",
            "networks",
        ),
        (
            _swap("services:\n", "services:\n  more:\n    image: ${DOTMAC_IMAGE}\n"),
            "more",
        ),
    ],
)
def test_anything_else_is_refused_by_name(
    tmp_path: Path, compose: str, named: str
) -> None:
    with pytest.raises(DeploymentFoundationError, match=named):
        _run(tmp_path, compose)


def test_the_servers_own_variables_are_not_interpolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SERVER_ONLY", "must-not-appear")
    ran = _run(tmp_path, BASE.replace('"web"]', '"web", "x${SERVER_ONLY}"]'))
    assert ran["services"]["app"]["command"][-1] == "x"


def test_an_uploads_volume_may_not_disappear(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    now = _release(tmp_path, BASE)
    without = tmp_path / "without"
    without.mkdir()
    for name in ("product.toml", "release.json", "compose.yml"):
        (without / name).write_text((FIXTURE / "deploy" / "v2" / name).read_text())
    then = load_release(without, image=IMAGE, source_commit="b" * 40)
    engine._load = lambda record: now  # type: ignore[method-assign]
    with pytest.raises(PreconditionFailed, match="uploads"):
        engine._require_volumes({"image": IMAGE}, then)


def test_the_engine_sets_the_limits_an_app_leaves_out(tmp_path: Path) -> None:
    web = _run(tmp_path, BASE)["services"]["app"]
    assert web["security_opt"] == ["no-new-privileges:true"]
    assert web["cap_drop"] == ["ALL"] and "cap_add" not in web
    assert (web["mem_limit"], web["pids_limit"], web["cpus"]) == (256 * 1024**2, 512, 1)


def test_an_app_may_tighten_its_limits(tmp_path: Path) -> None:
    web = _run(
        tmp_path,
        _app(
            "    mem_limit: 128m\n    memswap_limit: 256m\n    cpus: 0.5\n"
            "    pids_limit: 100\n    read_only: true\n    cap_drop: [ALL]\n"
            "    security_opt: [no-new-privileges:true]\n"
        ),
    )["services"]["app"]
    assert int(web["mem_limit"]) == 128 * 1024**2
    assert int(web["memswap_limit"]) == 256 * 1024**2
    assert (web["cpus"], web["pids_limit"], web["read_only"]) == (0.5, 100, True)


@pytest.mark.parametrize(
    "extra,named",
    [
        ('security_opt: ["seccomp:unconfined"]', "security_opt"),
        ('security_opt: ["apparmor=unconfined"]', "security_opt"),
        ('security_opt: ["no-new-privileges:false"]', "security_opt"),
        ("mem_limit: 1g", "mem_limit"),
        ("memswap_limit: -1", "memswap_limit"),
        ("memswap_limit: 4g", "memswap_limit"),
        ("cpus: 8", "cpus"),
        ("pids_limit: -1", "pids_limit"),
    ],
)
def test_an_app_may_not_loosen_them(tmp_path: Path, extra: str, named: str) -> None:
    with pytest.raises(PreconditionFailed, match=named):
        _run(tmp_path, _app(f"    {extra}\n"))


@pytest.mark.parametrize("capability", ["NET_BIND_SERVICE", "SYS_ADMIN"])
def test_only_listed_capabilities_come_back(tmp_path: Path, capability: str) -> None:
    release = _release(tmp_path, BASE)
    descriptor = (tmp_path / "facts" / "product.toml").read_text()
    descriptor = descriptor.replace(
        "[roles.resources]",
        "[[roles.security.exceptions]]\n"
        f'kind = "capability"\nvalue = "{capability}"\n'
        'justification = "a made-up reason long enough to be accepted"\n'
        'approved_by = "nobody"\n[roles.resources]',
        1,
    )
    (tmp_path / "facts" / "product.toml").write_text(descriptor)
    release = load_release(tmp_path / "facts", image=IMAGE, source_commit="b" * 40)
    engine = _engine(tmp_path)
    wanted = {
        "env_file": "/srv/values",
        "port": 4321,
        "network": "net",
    }
    if capability == "SYS_ADMIN":
        with pytest.raises(PreconditionFailed, match=capability):
            engine._compose_file(release, **wanted)
    else:
        ran = engine._compose_file(release, **wanted)
        assert ran["services"]["app"]["cap_add"] == [capability]


def test_a_role_without_a_memory_limit_is_refused(tmp_path: Path) -> None:
    _release(tmp_path, BASE)
    file = tmp_path / "facts" / "product.toml"
    file.write_text(file.read_text().replace('memory = "256m"\n', "", 1))
    with pytest.raises(SpecError, match="memory"):
        load_release(tmp_path / "facts", image=IMAGE, source_commit="b" * 40)
