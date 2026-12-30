"""Every application of ``app/``: its list is whole, its programs start through the
check, and the shared deployment description says what the image and the modules
need, of each application that has an image.

No case but Books' own names a module, so a new block needs no change here. What
an application declares is read in a process of its own
(``tests/unit/application_facts.py``)."""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import replace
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
from dotmac_deployment_foundation.spec import ProductDeploymentSpec
from dotmac_durable_timers.run import opens_passwords
from dotmac_kernel.migrations.gate import version_locations_from_ini
from dotmac_kernel.migrations.start_check import starts_a_server
from dotmac_kernel.modules import ModuleManifest

from app.frame.application import Application, Block, application_of, applications
from app.frame.description import (
    SHARED,
    DescriptionError,
    connector_folders,
    description_of,
    write,
)
from app.frame.listed import composed
from app.frame.migrations import ini_of
from tests.books_set import LINKS, MODULES, PACKAGES

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "registry.example.test/application@sha256:" + "0" * 64
EVERY = applications()
#: Those a server installs from an image: they name their backups.
INSTALLED = [one for one in EVERY if application_of(one).backup_line]

each = pytest.mark.parametrize("package", EVERY)
installed = pytest.mark.parametrize("package", INSTALLED)


def _ini(package: str) -> Path:
    return ini_of(application_of(package))


def _said_of(application: Application) -> dict[str, Any]:
    return tomllib.loads(description_of(application))


def _said(package: str) -> dict[str, Any]:
    return _said_of(application_of(package))


@cache
def _facts(package: str, **environment: str) -> dict[str, Any]:
    run = subprocess.run(  # noqa: S603 - a program of this repository
        [sys.executable, "-m", "tests.unit.application_facts", package],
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


def _spec_of(application: Application) -> ProductDeploymentSpec:
    """As the engine reads it: the order gives the image, and the values and
    checks are read apart (`load_release`)."""
    said = _said_of(application)
    for apart in ("values", "checks"):
        said.pop(apart, None)
    said["image"] = {"reference": IMAGE, "source_revision": "0" * 40}
    return ProductDeploymentSpec.from_document(said, source=application.package)


def _spec(package: str) -> ProductDeploymentSpec:
    return _spec_of(application_of(package))


# ── The list ───────────────────────────────────────────────────────────────


def _strange(package: str, loaded: Iterable[str]) -> list[str]:
    """What of ``app`` a process of this application may not hold. Allowed: the
    frame, its own folder, and of another application only its list, whose blocks
    it may take. Books takes nobody's."""
    lists = {f"{one}.application" for one in EVERY} | set(EVERY)
    allowed = {"app"} | (lists if package != "app.books" else set())
    return [
        name
        for name in loaded
        if name not in allowed
        and not any(
            name == own or name.startswith(f"{own}.") for own in ("app.frame", package)
        )
    ]


@each
def test_no_other_application_is_loaded(package: str) -> None:
    loaded = _facts(package)["loaded"]
    assert f"{package}.assembly" in loaded
    assert _strange(package, loaded) == []


@each
def test_what_belongs_to_another_application_is_seen(package: str) -> None:
    """The reference application's files lie beside the lists; one of them loaded
    is a wrong application as much as another one's assembly."""
    theirs = [
        "app.assembly",
        "app.example",
        "app.example.assembly",
        "app.jobs",
        "app.main",
        "app.migration_bindings",
        *(f"{one}.assembly" for one in EVERY if one != package),
    ]
    assert _strange(package, theirs) == theirs
    if package == "app.books":
        assert _strange(package, ["app.staff.application"])


@each
def test_every_module_has_its_version_folder_and_every_question_an_answer(
    package: str,
) -> None:
    facts = _facts(package)
    assert facts["name"] == application_of(package).name
    assert facts["tables_of_everybody"] == []
    assert facts["no_folder"] == []
    assert facts["tables_without_lineage"] == []
    assert facts["unmet"] == []
    assert facts["not_bound"] == []


@each
def test_the_ini_names_every_folder_once_and_each_is_there(package: str) -> None:
    folders = version_locations_from_ini(_ini(package))
    assert (
        len(folders) == len(set(folders)) == len(_facts(package)["start"]["lineages"])
    )
    assert [str(folder) for folder in folders if not folder.is_dir()] == []


def test_an_ini_that_says_something_else_stops_the_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.frame import migrations

    application = application_of("app.erp")
    written = tmp_path / "alembic.ini"
    monkeypatch.setattr(migrations, "ini_of", lambda _: written)
    with pytest.raises(migrations.MigrationListError, match="does not follow"):
        migrations.require_written(application)  # not made yet
    text = migrations.ini_text(application)
    written.write_text(text, "utf-8")
    assert migrations.require_written(application) == written
    # the last module's folder forgotten
    written.write_text(text.rpartition(" ")[0] + "\n", "utf-8")
    with pytest.raises(migrations.MigrationListError, match="does not follow"):
        migrations.require_written(application)


@each
def test_disabled_features_takes_no_module_away(package: str) -> None:
    """D-2514: only the page Modules switches one off, behind its guards. The
    staff application reads it: it holds no money and no open work."""
    named = ",".join(_facts(package)["running"])
    said = _facts(package, DISABLED_FEATURES=named)
    reads = application_of(package).reads_disabled_features
    assert bool(said["switched_off"]) == reads
    assert not (reads and package in INSTALLED)
    assert said["running"] == _facts(package)["running"]


@each
def test_each_role_of_a_block_is_in_the_rights_pack_and_gets_rights(
    package: str,
) -> None:
    rights = _facts(package)["rights"]
    assert rights
    assert [role for role, given in rights.items() if not given] == []


# ── The programs ───────────────────────────────────────────────────────────


@each
def test_the_start_check_is_given_every_module_and_folder(package: str) -> None:
    start = _facts(package)["start"]
    # whose database this is, by the list and not by the server's file
    assert start["application"] == application_of(package).name
    assert start["modules"] == _facts(package)["running"]
    assert start["upgrade"].split()[1:] == [
        "-c",
        str(_ini(package)),
        "upgrade",
        "heads",
    ]
    assert len(start["heads"]) == len(start["lineages"])


@installed
def test_every_program_starts_behind_the_check(package: str) -> None:
    commands = {role.code: role.command for role in _spec(package).roles}
    assert set(commands) == {"app", "jobs", "relay"}
    for command in commands.values():
        assert command[:4] == ("python", "-m", "app.frame.start", package)
        assert starts_a_server(command[4:])
        # each program is told the same application
        assert {word for word in command if word in EVERY} == {package}
    # a migration is no server: it runs on the database the check would refuse
    assert not starts_a_server(_spec(package).migration.command)


# ── The description ────────────────────────────────────────────────────────


def _with_connections(package: str) -> Application:
    """The application as it is once connections are added to its list."""
    from dotmac_integration.manifest import module as integration

    application = application_of(package)
    assert opens_passwords(application.modules()) is False  # else ask it itself
    more = Block("connections", (integration,))
    return replace(application, blocks=(*application.blocks, more))


def _mounts(application: Application) -> dict[str, set[str]]:
    return {
        role.code: {entry.value for entry in role.security.of_kind("bind_mount")}
        for role in _spec_of(application).roles
    }


@installed
def test_no_program_sees_the_key_that_opens_passwords_without_connections(
    package: str,
) -> None:
    """The job runner is refused where it could read a key it has no use for."""
    keys = f"/etc/dotmac/app-keys/{application_of(package).name}"
    each_reads = {f"{keys}/web"}
    assert _mounts(application_of(package)) == {
        "app": each_reads,
        "jobs": each_reads,
        "relay": each_reads,
    }


@installed
def test_with_connections_only_the_job_runner_holds_that_key(package: str) -> None:
    keys = f"/etc/dotmac/app-keys/{application_of(package).name}"
    assert _mounts(_with_connections(package)) == {
        "app": {f"{keys}/web"},
        "jobs": {f"{keys}/web", f"{keys}/worker"},
        "relay": {f"{keys}/web"},
    }


def test_a_description_that_lost_the_part_about_the_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = tmp_path / "application.toml"
    lost.write_text(SHARED.read_text("utf-8").replace("<with-stored", "<with"), "utf-8")
    monkeypatch.setattr("app.frame.description.SHARED", lost)
    with pytest.raises(DescriptionError, match="stored passwords"):
        description_of(application_of("app.books"))


@installed
def test_the_files_are_on_a_volume_that_is_backed_up(package: str) -> None:
    spec = _spec(package)
    for role in spec.roles:
        (volume,) = role.volumes
        assert volume.target == dict(role.environment)["FILES_STORAGE_DIR"]
        assert not volume.read_only
    assert not files_not_named(spec.backup_datasets, uploads=True)
    (files,) = (d.volume for d in spec.backup_datasets if d.volume is not None)
    assert files.storage_code == "local_disk"
    # the backup reads the volume the engine makes for this installation
    assert files.role_volume == "files"


@installed
def test_nothing_is_typed_by_a_person_into_a_file(package: str) -> None:
    """`app init` makes every secret; what is no secret comes with the order."""
    spec = _spec(package)
    made = {setting for _, setting, _ in ROLES} | set(SETTINGS_KEY_NAMES)
    by_hand = [
        name
        for name in (*spec.runtime_materials, spec.migration.owner_material)
        if name not in made and not name.endswith("_SECRET")
    ]
    assert by_hand == []
    # refuses an address anywhere in it
    assert spec.to_canonical_document()


@installed
def test_every_command_of_the_description_is_there(package: str) -> None:
    spec = _spec(package)
    commands = [role.command for role in spec.roles]
    commands += [role.worker.ping_command for role in spec.roles if role.worker]
    migration = spec.migration
    # an empty one would start the web program instead: the image's own command
    commands += [
        migration.command,
        migration.heads_command,
        migration.preflight_command,
    ]
    commands += [check["command"] for check in _said(package)["checks"]]
    for command in commands:
        named = [part for word, part in pairwise(command) if word == "-m"]
        folders = [part for word, part in pairwise(command) if word == "-c"]
        assert named or folders, command
        assert [name for name in named if find_spec(name) is None] == []
        assert [path for path in folders if not (ROOT / path).is_file()] == []


@installed
def test_the_sign_in_limits_are_there_from_the_start(package: str) -> None:
    values: Mapping[str, str] = {
        value["name"]: value["default"]
        for value in _said(package)["values"]
        if "default" in value
    }
    name = "ANONYMOUS_RATE_LIMIT_ROUTES"
    assert _facts(package, **{name: ""})["sign_in_refused"]
    assert _facts(package, **{name: values[name]})["sign_in_refused"] == []


# ── The image ──────────────────────────────────────────────────────────────


def _stage() -> str:
    text = (ROOT / "Dockerfile").read_text("utf-8")
    stage = text.split("FROM app AS application\n", 1)[1].split("\nFROM ", 1)[0]
    return stage.replace("\\\n", " ")


def _of(text: str, package: str) -> str:
    """As the build reads it with ``APPLICATION`` given."""
    return text.replace("${APPLICATION}", package.removeprefix("app."))


@installed
def test_the_image_says_what_the_description_says(package: str) -> None:
    """The engine gives a container the secrets and values only; the rest has
    to be in the image, or files would go to the container's own disk."""
    stage = _of(_stage(), package)
    (line,) = re.findall(r"^ENV (.*)$", stage, re.M)
    said = dict(pair.split("=", 1) for pair in line.split())
    for role in _spec(package).roles:
        assert dict(role.environment) == said
    assert f"10001 -m 0750 {said['FILES_STORAGE_DIR']}\n" in stage
    assert re.findall(r"^USER (.*)$", stage, re.M)[-1] == "10001:10001"
    # started by hand, without the engine: the same application
    (own,) = re.findall(r"^CMD (.*)$", stage, re.M)
    short = said["DOTMAC_APP_NAME"].removeprefix("dotmac_")
    own = own.replace("${DOTMAC_APP_NAME#dotmac_}", short)
    assert f'python -m app.frame.start "{package}" ' in own
    assert f'--app "{package}.main:app"' in own


def test_an_image_of_no_application_is_not_built() -> None:
    first = _stage().split("USER root", 1)[0]
    assert 'test -n "${APPLICATION}"' in first
    assert 'test -f "app/${APPLICATION}/application.py"' in first


@installed
def test_the_image_has_the_connectors_of_the_list(package: str, tmp_path: Path) -> None:
    write(application_of(package), tmp_path / "described")
    said = (tmp_path / "described" / "connectors.txt").read_text("utf-8").split()
    assert said == list(connector_folders(application_of(package)))
    for folder in said:
        text = (ROOT / folder / "pyproject.toml").read_text("utf-8")
        plugins = tomllib.loads(text)["tool"]["poetry"]["plugins"]
        assert plugins["dotmac_integration.connectors"]
    # a connector is read by Integration; without it none is any use
    assert not said or package == "app.erp"
    assert "pip install" in _stage()
    assert "< /tmp/described/connectors.txt" in _stage()


@installed
def test_the_image_is_built_with_its_release_facts(package: str) -> None:
    stage = _of(_stage(), package)
    assert "COPY deploy/application.toml ./deploy/application.toml\n" in stage
    assert f'app.frame.description "{package}" --into /tmp/described' in stage
    (step,) = re.findall(r"^RUN (.* image-facts .*)$", stage, re.M)
    words = step.replace('"', "").split()
    said = {word: value for word, value in pairwise(words) if word.startswith("--")}
    assert said["--description"] == "/tmp/described/product.toml"  # noqa: S108
    assert ROOT / said["--alembic"] == _ini(package)
    assert said["--into"] == FACTS_PATH
    # a tool of the build, in no program's installed packages
    (path,) = re.findall(r"PYTHONPATH=(\S+)", step)
    assert (ROOT / path / "dotmac_deployment_foundation/cli.py").is_file()
    # it compares the environment the image will run with
    assert stage.index("ENV DOTMAC_APP_NAME") < stage.index("image-facts")


def _environment(package: str) -> dict[str, str]:
    return dict(_spec(package).roles[0].environment)


@installed
def test_the_engine_takes_the_files_the_command_makes(
    package: str, tmp_path: Path
) -> None:
    """With the application's real steps, read as the image step reads them."""
    facts = read_revisions(str(_ini(package)))
    described = tmp_path / "described"
    write(application_of(package), described)
    release = write_facts(
        described / "product.toml",
        tmp_path / "deploy",
        facts,
        environ=_environment(package),
    )
    # a head another module's step waits for has no row of its own in a database
    ends = set(_facts(package)["start"]["heads"])
    waited_for = {one for after in release.migrations.after.values() for one in after}
    assert set(release.migrations.heads) == ends - waited_for
    # read again, as the server does
    read = load_release(tmp_path / "deploy", image=IMAGE, source_commit="0" * 40)
    assert read.spec.migration.expected_heads == release.migrations.heads
    assert read.web_roles == ("app",)
    assert set(read.worker_roles) == {"jobs", "relay"}
    assert {check.kind for check in read.checks} == set(CHECK_KINDS)


@installed
def test_the_engine_refuses_the_description_by_itself(
    package: str, tmp_path: Path
) -> None:
    """The heads in the file are no revision, on purpose: a forgotten step can't
    put out an ERP whose description fits no database."""
    facts = {
        "schema": "dotmac.release.v1",
        "revisions": {
            head: {"after": []} for head in _facts(package)["start"]["heads"]
        },
    }
    described = description_of(application_of(package))
    (tmp_path / "product.toml").write_text(described, "utf-8")
    (tmp_path / "compose.yml").write_text("services: {}\n", "utf-8")
    (tmp_path / "release.json").write_text(json.dumps(facts), "utf-8")
    with pytest.raises(SpecError, match="disagree on the heads") as refused:
        load_release(tmp_path, image=IMAGE, source_commit="0" * 40)
    assert refused.value.where == FACTS_PATH


@pytest.mark.parametrize("path", ["/health/live", "/health/ready"])
@pytest.mark.parametrize("trusted", ["*.erp.example.test", "erp.example.test, x"])
@installed
def test_the_probes_ask_under_a_name_the_program_lets_in(
    package: str, trusted: str, path: str
) -> None:
    """In production `127.0.0.1` is refused (TrustedHostMiddleware)."""
    role = next(role for role in _spec(package).roles if role.code == "app")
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


# ── Beside each other, and Books by itself ─────────────────────────────────


def test_two_applications_on_one_machine_share_no_name() -> None:
    """Each has its keys, backups and history under its own; its database and
    files have the name of the environment."""
    names = [application_of(one).name for one in EVERY]
    lines = [application_of(one).backup_line for one in INSTALLED]
    assert len(set(names)) == len(names) and len(set(lines)) == len(lines)
    assert {"app.erp", "app.books"} <= set(INSTALLED)
    held = []
    for package in INSTALLED:
        spec, name = _spec(package), application_of(package).name
        said = {spec.product, dict(spec.roles[0].environment)["DOTMAC_APP_KEY_DIR"]}
        said |= {d.lineage for d in spec.backup_datasets if d.lineage}
        assert all(name.removeprefix("dotmac_") in one for one in said), said
        held.append(said)
    assert not set.intersection(*held)


def test_every_folder_with_a_list_is_an_application_and_the_frame_is_none(
    tmp_path: Path,
) -> None:
    assert {"app.staff", "app.erp", "app.books"} <= set(EVERY)
    for name in ("frame", "books", "later"):
        (tmp_path / "app" / name).mkdir(parents=True)
        (tmp_path / "app" / name / "application.py").touch()
    (tmp_path / "app" / "example").mkdir()
    assert applications(tmp_path) == ("app.books", "app.later")


def test_an_application_without_a_backup_line_has_no_image() -> None:
    with pytest.raises(DescriptionError, match="backup_line"):
        description_of(application_of("app.staff"))


def test_books_is_named_for_ever_and_stands_alone() -> None:
    """The databases record the name; what people see is a label."""
    application = application_of("app.books")
    assert (application.name, application.title) == ("dotmac_books", "Dotmac Books")
    assert application.backup_line == "books-primary-c90cc24c"
    facts = _facts("app.books")
    held = [m.code for m in application.modules() if isinstance(m, ModuleManifest)]
    assert len(held) == len(application.modules())
    assert sorted(held) == sorted(MODULES)
    assert set(facts["running"]) - MODULES == LINKS
    assert set(facts["packages"]) == PACKAGES
    assert set(facts["jobs"]) <= set(facts["running"])
    assert application.connectors == ()


def test_the_erp_is_named_for_ever_and_brings_its_two_connectors() -> None:
    """Its backups are found by the line; mail and reading another Dotmac
    application need the connectors in the image."""
    application = application_of("app.erp")
    assert (application.name, application.title) == ("dotmac_erp", "ERP")
    assert application.backup_line == "erp-primary-7c20e4d9"
    assert set(connector_folders(application)) == {
        "./packages/dotmac-connector-smtp",
        "./packages/dotmac-connector-app-feed",
    }


@pytest.mark.parametrize("package", ["app.nowhere", "app.frame"])
def test_a_name_that_is_no_application_is_refused(package: str) -> None:
    with pytest.raises((ImportError, LookupError, AttributeError)):
        application_of(package)


def _tree_with(tmp_path: Path, *names: str) -> Path:
    for name in names:
        (tmp_path / "app" / name).mkdir(parents=True)
        (tmp_path / "app" / name / "application.py").touch()
    return tmp_path


def test_a_new_folder_with_a_list_is_an_application_at_once(tmp_path: Path) -> None:
    assert {"app.staff", "app.erp", "app.books"} <= set(EVERY)
    root = _tree_with(tmp_path, "frame", "newest", "erp")
    (root / "app/example").mkdir()  # no list of its own
    assert applications(root) == ("app.erp", "app.newest")
    assert composed("main", root) == (
        "app.main",
        "app.example.main",
        "example_control.main",
        "app.erp.main",
        "app.newest.main",
    )


CHECKS = (
    "action_ids admission_check audit_names command_guards command_writes "
    "job_rights questions_build template_routes"
).split()


def test_nothing_composed_is_left_without_a_list() -> None:
    composes = {
        f"app.{path.parent.name}.assembly" for path in ROOT.glob("app/*/assembly.py")
    }
    assert composes <= set(composed("assembly"))


@pytest.mark.parametrize("name", CHECKS)
def test_every_check_of_the_whole_asks_which_applications_there_are(
    name: str, tmp_path: Path
) -> None:
    """These scripts compose each application; one left out is never looked at."""
    path = ROOT / "scripts" / f"{name}.py"
    root = _tree_with(tmp_path, "newest")
    asked = runpy.run_path(str(path))["_composed"]
    assert "app.newest.main" in asked("main", root)
    # none names one itself, except the widest one, which has no list
    text = path.read_text("utf-8")
    said = set(re.findall(r'"(app(?:\.\w+)?)\.(?:main|assembly)"', text))
    assert said <= {"app.example"}
    assert re.search(r"_composed\(\"", text), "it never asks"


def test_the_runs_of_the_levels_take_every_application() -> None:
    from scripts.every_step import APPLICATIONS as steps
    from tests.composition_declared import CONFIGURATIONS

    levels = runpy.run_path(str(ROOT / "scripts/test_levels.py"))
    for package in EVERY:
        name = package.removeprefix("app.")
        assert steps[name] == f"app/{name}/alembic.ini"
        assert name in levels["STEPS_OF"]["R0"]
        assert set(CONFIGURATIONS[name]) <= {
            module.code
            for module in application_of(package).modules()
            if isinstance(module, ModuleManifest)
        }
