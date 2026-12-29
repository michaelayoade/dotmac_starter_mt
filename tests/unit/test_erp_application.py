"""The ERP (`app/erp`): its list is whole, its programs start through the check,
and its deployment description says what the image and the modules need.

No case names a module, so a new block needs no change here. What the
application declares is read in a process of its own
(``tests/unit/erp_application_facts.py``)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.util import find_spec
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from dotmac_deployment_foundation.app.image_facts import read_revisions, write_facts
from dotmac_deployment_foundation.app.install import ROLES, SETTINGS_KEY_NAMES
from dotmac_deployment_foundation.app.release import (
    CHECK_KINDS,
    FACTS_PATH,
    load_release,
)
from dotmac_deployment_foundation.dataset_backup import files_not_named
from dotmac_deployment_foundation.errors import SpecError
from dotmac_deployment_foundation.spec import ProductDeploymentSpec, Role
from dotmac_kernel.migrations.gate import version_locations_from_ini
from dotmac_kernel.migrations.start_check import starts_a_server

ROOT = Path(__file__).resolve().parents[2]
DESCRIPTION = ROOT / "deploy" / "erp.toml"
IMAGE = "registry.example.test/erp@sha256:" + "0" * 64


def _said() -> dict[str, Any]:
    return tomllib.loads(DESCRIPTION.read_text("utf-8"))


@cache
def _facts(**environment: str) -> dict[str, Any]:
    run = subprocess.run(  # noqa: S603 - a program of this repository
        [sys.executable, "-m", "tests.unit.erp_application_facts"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": "", **environment},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    line = next(x for x in run.stdout.splitlines() if x.startswith("FACTS "))
    found: dict[str, Any] = json.loads(line.removeprefix("FACTS "))
    return found


def _spec() -> ProductDeploymentSpec:
    """As the engine reads it: the order gives the image, and the values and
    checks are read apart (`load_release`)."""
    said = _said()
    for apart in ("values", "checks"):
        said.pop(apart, None)
    said["image"] = {"reference": IMAGE, "source_revision": "0" * 40}
    return ProductDeploymentSpec.from_document(said, source=str(DESCRIPTION))


# ── The list ───────────────────────────────────────────────────────────────


def test_no_other_application_is_loaded() -> None:
    allowed = re.compile(r"app(\.erp(\.\w+)*|\.staff(\.\w+)*)?")
    loaded = _facts()["loaded"]
    assert "app.erp.assembly" in loaded
    assert [name for name in loaded if not allowed.fullmatch(name)] == []


def test_every_module_has_its_version_folder_and_every_question_an_answer() -> None:
    facts = _facts()
    assert facts["name"] == "dotmac_erp"
    assert facts["no_folder"] == []
    assert facts["tables_without_lineage"] == []
    assert facts["unmet"] == []
    assert facts["not_bound"] == []


def test_the_ini_names_every_folder_once_and_each_is_there() -> None:
    folders = version_locations_from_ini(ROOT / "app/erp/alembic.ini")
    assert len(folders) == len(set(folders)) == len(_facts()["start"]["lineages"])
    assert [str(folder) for folder in folders if not folder.is_dir()] == []


def test_an_ini_that_says_something_else_stops_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.erp import migrations
    from app.erp.blocks import added

    written = tmp_path / "alembic.ini"
    monkeypatch.setattr(migrations, "INI", written)
    text = migrations.ini_text(added())
    written.write_text(text, "utf-8")
    assert migrations.require_written(added()) == written
    # the last module's folder forgotten
    written.write_text(text.rpartition(" ")[0] + "\n", "utf-8")
    with pytest.raises(migrations.MigrationListError, match="does not follow"):
        migrations.require_written(added())


def test_disabled_features_takes_no_module_away() -> None:
    """D-2514: only the page Modules switches one off, behind its guards."""
    named = ",".join(_facts()["running"])
    said = _facts(DISABLED_FEATURES=named)
    assert said["switched_off"] == []
    assert said["running"] == _facts()["running"]


def test_each_role_of_a_block_is_in_the_rights_pack_and_gets_rights() -> None:
    assert [role for role, rights in _facts()["rights"].items() if not rights] == []
    assert _facts()["rights"]


# ── The programs ───────────────────────────────────────────────────────────


def test_the_start_check_is_given_every_module_and_folder() -> None:
    start = _facts()["start"]
    assert start["modules"] == _facts()["running"]
    assert start["upgrade"].split()[1:] == [
        "-c",
        str(ROOT / "app/erp/alembic.ini"),
        "upgrade",
        "heads",
    ]
    assert len(start["heads"]) == len(start["lineages"])


def test_every_program_starts_behind_the_check() -> None:
    commands = {role.code: role.command for role in _spec().roles}
    assert set(commands) == {"app", "jobs", "relay"}
    for command in commands.values():
        assert command[:3] == ("python", "-m", "app.erp.start")
        assert starts_a_server(command[3:])
    # a migration is no server: it runs on the database the check would refuse
    assert not starts_a_server(_spec().migration.command)


# ── The description ────────────────────────────────────────────────────────


def _mounts(role: Role) -> set[str]:
    return {entry.value for entry in role.security.of_kind("bind_mount")}


def test_only_the_job_runner_holds_the_key_that_opens_passwords() -> None:
    keys = "/etc/dotmac/app-keys/dotmac_erp"
    assert {role.code: _mounts(role) for role in _spec().roles} == {
        "app": {f"{keys}/web"},
        "jobs": {f"{keys}/web", f"{keys}/worker"},
        "relay": {f"{keys}/web"},
    }


def test_the_files_are_on_a_volume_that_is_backed_up() -> None:
    spec = _spec()
    for role in spec.roles:
        (volume,) = role.volumes
        assert volume.target == dict(role.environment)["FILES_STORAGE_DIR"]
        assert not volume.read_only
    assert not files_not_named(spec.backup_datasets, uploads=True)
    (files,) = (d.volume for d in spec.backup_datasets if d.volume is not None)
    assert files.storage_code == "local_disk"


def test_nothing_is_typed_by_a_person_into_a_file() -> None:
    """`app init` makes every secret; what is no secret comes with the order."""
    spec = _spec()
    made = {setting for _, setting, _ in ROLES} | set(SETTINGS_KEY_NAMES)
    by_hand = [
        name
        for name in (*spec.runtime_materials, spec.migration.owner_material)
        if name not in made and not name.endswith("_SECRET")
    ]
    assert by_hand == []
    # refuses an address anywhere in it
    assert spec.to_canonical_document()


def test_every_command_of_the_description_is_there() -> None:
    spec = _spec()
    commands = [role.command for role in spec.roles]
    commands += [role.worker.ping_command for role in spec.roles if role.worker]
    migration = spec.migration
    # an empty one would start the web program instead: the image's own command
    commands += [
        migration.command,
        migration.heads_command,
        migration.preflight_command,
    ]
    commands += [check["command"] for check in _said()["checks"]]
    for command in commands:
        named = [part for word, part in pairwise(command) if word == "-m"]
        folders = [part for word, part in pairwise(command) if word == "-c"]
        assert named or folders, command
        assert [name for name in named if find_spec(name) is None] == []
        assert [path for path in folders if not (ROOT / path).is_file()] == []


def test_the_sign_in_limits_are_there_from_the_start() -> None:
    values: Mapping[str, str] = {
        value["name"]: value["default"]
        for value in _said()["values"]
        if "default" in value
    }
    name = "ANONYMOUS_RATE_LIMIT_ROUTES"
    assert _facts(**{name: ""})["sign_in_refused"]
    assert _facts(**{name: values[name]})["sign_in_refused"] == []


# ── The image ──────────────────────────────────────────────────────────────


def _stage() -> str:
    text = (ROOT / "Dockerfile").read_text("utf-8")
    return text.split("FROM app AS erp\n", 1)[1].split("\nFROM ", 1)[0]


def test_the_image_says_what_the_description_says() -> None:
    """The engine gives a container the secrets and values only; the rest has
    to be in the image, or files would go to the container's own disk."""
    stage = _stage().replace("\\\n", " ")
    (line,) = re.findall(r"^ENV (.*)$", stage, re.M)
    said = dict(pair.split("=", 1) for pair in line.split())
    for role in _spec().roles:
        assert dict(role.environment) == said
    assert f"10001 -m 0750 {said['FILES_STORAGE_DIR']}\n" in stage
    assert re.findall(r"^USER (.*)$", stage, re.M)[-1] == "10001:10001"


def test_the_image_has_mail_and_the_application_feed() -> None:
    wanted = {"dotmac-connector-smtp", "dotmac-connector-app-feed"}
    assert set(re.findall(r"\./packages/(dotmac-connector-[\w-]+)", _stage())) == wanted
    for name in wanted:
        package = tomllib.loads((ROOT / f"packages/{name}/pyproject.toml").read_text())
        plugins = package["tool"]["poetry"]["plugins"]
        assert plugins["dotmac_integration.connectors"]


def test_the_image_is_built_with_its_release_facts() -> None:
    stage = _stage().replace("\\\n", " ")
    assert "COPY deploy/erp.toml /tmp/erp.toml\n" in stage
    (step,) = re.findall(r"^RUN (.* image-facts .*)$", stage, re.M)
    words = step.split()
    said = {word: value for word, value in pairwise(words) if word.startswith("--")}
    assert said["--description"] == "/tmp/erp.toml"  # noqa: S108
    assert said["--alembic"] == "app/erp/alembic.ini"
    assert said["--into"] == FACTS_PATH
    # a tool of the build, in no program's installed packages
    (path,) = re.findall(r"PYTHONPATH=(\S+)", step)
    assert (ROOT / path / "dotmac_deployment_foundation/cli.py").is_file()
    # it compares the environment the image will run with
    assert stage.index("ENV DOTMAC_APP_NAME") < stage.index("image-facts")


def _environment() -> dict[str, str]:
    return dict(_spec().roles[0].environment)


def test_the_engine_takes_the_files_the_command_makes(tmp_path: Path) -> None:
    """With the application's real steps, read as the image step reads them."""
    facts = read_revisions(str(ROOT / "app/erp/alembic.ini"))
    release = write_facts(
        DESCRIPTION, tmp_path / "deploy", facts, environ=_environment()
    )
    # a head another module's step waits for has no row of its own in a database
    ends = set(_facts()["start"]["heads"])
    waited_for = {one for after in release.migrations.after.values() for one in after}
    assert set(release.migrations.heads) == ends - waited_for
    # read again, as the server does
    read = load_release(tmp_path / "deploy", image=IMAGE, source_commit="0" * 40)
    assert read.spec.migration.expected_heads == release.migrations.heads
    assert read.web_roles == ("app",)
    assert set(read.worker_roles) == {"jobs", "relay"}
    assert {check.kind for check in read.checks} == set(CHECK_KINDS)


def test_the_engine_refuses_the_description_by_itself(tmp_path: Path) -> None:
    """The heads in the file are no revision, on purpose: a forgotten step can't
    put out an ERP whose description fits no database."""
    facts = {
        "schema": "dotmac.release.v1",
        "revisions": {head: {"after": []} for head in _facts()["start"]["heads"]},
    }
    (tmp_path / "product.toml").write_text(DESCRIPTION.read_text("utf-8"), "utf-8")
    (tmp_path / "compose.yml").write_text("services: {}\n", "utf-8")
    (tmp_path / "release.json").write_text(json.dumps(facts), "utf-8")
    with pytest.raises(SpecError, match="disagree on the heads") as refused:
        load_release(tmp_path, image=IMAGE, source_commit="0" * 40)
    assert refused.value.where == FACTS_PATH


@pytest.mark.parametrize("path", ["/health/live", "/health/ready"])
@pytest.mark.parametrize("trusted", ["*.erp.example.test", "erp.example.test, x"])
def test_the_probes_ask_under_a_name_the_program_lets_in(
    trusted: str, path: str
) -> None:
    """In production `127.0.0.1` is refused (TrustedHostMiddleware)."""
    role = next(role for role in _spec().roles if role.code == "app")
    check = {one.path: one for one in (role.live, role.ready) if one}[path]
    python, option, script = check.probe_command()
    assert (python, option) == ("python", "-c")
    asked: list[Any] = []

    def urlopen(request: Any, timeout: int) -> None:
        asked.append(request)

    with (
        patch.dict(os.environ, {"TRUSTED_HOSTS": trusted}),
        patch("urllib.request.urlopen", urlopen),
    ):
        exec(script, {})  # noqa: S102 - the description's own command
    (request,) = asked
    assert request.full_url == f"http://127.0.0.1:{check.port}{path}"
    name = request.get_header("Host")
    pattern = trusted.split(",")[0]
    assert name.endswith(pattern.removeprefix("*")) and "*" not in name
