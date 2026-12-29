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

import pytest
from dotmac_deployment_foundation.app.install import ROLES, SETTINGS_KEY_NAMES
from dotmac_deployment_foundation.app.release import FACTS_PATH, load_release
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


def test_the_engine_refuses_the_image_until_its_release_facts_are_made(
    tmp_path: Path,
) -> None:
    """The heads in the file are no revision, on purpose: a forgotten release
    command can't put out an ERP whose description fits no database."""
    (tmp_path / "product.toml").write_text(DESCRIPTION.read_text("utf-8"), "utf-8")
    (tmp_path / "compose.yml").write_text("services: {}\n", "utf-8")
    (tmp_path / "release.json").write_text(
        json.dumps(
            {
                "schema": "dotmac.release.v1",
                "revisions": {
                    head: {"after": [], "previous_version_can_run": True}
                    for head in _facts()["start"]["heads"]
                },
            }
        ),
        "utf-8",
    )
    with pytest.raises(SpecError, match="disagree on the heads") as refused:
        load_release(tmp_path, image=IMAGE, source_commit="0" * 40)
    assert refused.value.where == FACTS_PATH
