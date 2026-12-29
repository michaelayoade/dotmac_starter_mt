"""Which half of the app key the job runner of an application takes, in
production, from the folders the server gives it.

The keys, the files, the start check and what the description mounts are the real
ones; the container is a folder that holds a copy of just those mounts. The runner
and each of its task processes ask the same function
(``dotmac_durable_timers.run.install_app_keys``)."""

from __future__ import annotations

import shutil
import tomllib
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from dotmac_durable_timers.run import install_app_keys
from dotmac_integration.manifest import module as integration
from dotmac_kernel import app_keys as ak
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    supported_plane_sets,
)
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from app.books.application import APPLICATION
from app.frame.application import Application, Block
from app.frame.description import description_of

SECRET = "generated-" + uuid.uuid4().hex
CONTEXT = sc.SealContext(
    uuid.uuid4(), uuid.uuid4(), "password", ("smtp.example.test",), 587, "starttls"
)
CONNECTED = replace(
    APPLICATION, blocks=(*APPLICATION.blocks, Block("connections", (integration,)))
)

Start = Callable[[str, Application, ProductAssemblySpec], None]


def _composed(application: Application, *, off: bool = False) -> ProductAssemblySpec:
    """What the runner loads: the list, and whether Integration is switched off."""
    modules = application.modules()
    return ProductAssemblySpec(
        name=application.name,
        modules=modules,
        module_planes=tuple(
            ModulePlaneSelection(module=one.code, planes=(ModulePlane.TENANT,))
            for one in modules
            if isinstance(one, ModuleManifest) and len(supported_plane_sets(one)) > 1
        ),
        disabled_modules=frozenset({"integration"} if off else ()),
    )


def _mounted(application: Application, program: str) -> set[str]:
    """The key folders the description gives this program: ``web``, ``worker``."""
    said = tomllib.loads(description_of(application))
    (role,) = (one for one in said["roles"] if one["code"] == program)
    return {
        entry["value"].rsplit("/", 1)[1]
        for entry in role["security"]["exceptions"]
        if entry["kind"] == "bind_mount"
    }


@pytest.fixture
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    from dotmac_kernel.config import settings

    address = f"sqlite:///{tmp_path / 'app.db'}"
    for name in (
        sc.KEYRING_ENV_VAR,
        sc.KEY_ENV_VAR,
        sc.KEY_FILE_ENV_VAR,
        ak.WEB_FILE_ENV_VAR,
        ak.WORKER_FILE_ENV_VAR,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ak.NAME_ENV_VAR, APPLICATION.name)
    monkeypatch.setenv(ak.DIR_ENV_VAR, str(tmp_path / "server"))
    monkeypatch.setenv(ak.DATABASE_ENV_VAR, address)
    monkeypatch.setattr(type(settings), "is_production", property(lambda _: True))
    engine = create_engine(address)
    ak.key_checks.create(engine)
    history = PlatformAuditEvent.__tablename__
    PlatformAuditEvent.metadata.create_all(
        engine,
        tables=[
            one
            for one in PlatformAuditEvent.metadata.sorted_tables
            if one.name == history
        ],
    )
    ak.create()
    sc.clear_app_keys()
    yield engine
    sc.clear_app_keys()
    engine.dispose()


@pytest.fixture
def start(database: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Start:
    """The job runner's own question, in a container with ``program``'s folders."""

    def run(program: str, given: Application, composed: ProductAssemblySpec) -> None:
        container = tmp_path / f"container-{uuid.uuid4().hex}"
        container.mkdir(mode=0o700)
        for folder in _mounted(given, program):
            shutil.copytree(tmp_path / "server" / folder, container / folder)
        monkeypatch.setenv(ak.DIR_ENV_VAR, str(container))
        with database.connect() as connection:
            install_app_keys(composed, connection)

    return run


def _opens() -> bool:
    sealed = sc.seal_secret(SECRET, CONTEXT)
    try:
        return bool(sc.open_secret(sealed, CONTEXT) == SECRET)
    except sc.SealedValueError:
        return False


def test_without_connections_the_runner_starts_and_opens_no_password(
    start: Start,
) -> None:
    """Today's Books: it stopped at the start, for it could read a key that only
    the integrator's runner may."""
    start("jobs", APPLICATION, _composed(APPLICATION))
    assert not _opens()


def test_a_key_the_runner_has_no_use_for_stops_it(start: Start) -> None:
    """Why the description leaves it out: the protection itself stays."""
    with pytest.raises(ak.AppKeyError, match="must not"):
        start("jobs", CONNECTED, _composed(APPLICATION))


@pytest.mark.parametrize("off", [False, True])
def test_with_connections_the_runner_opens_passwords_switched_off_or_on(
    start: Start, off: bool
) -> None:
    """The server's folders don't change with the page Modules, so neither does
    which half the runner takes."""
    start("jobs", CONNECTED, _composed(CONNECTED, off=off))
    assert _opens()


@pytest.mark.parametrize("off", [False, True])
def test_with_connections_the_runner_needs_its_key(start: Start, off: bool) -> None:
    with pytest.raises(ak.AppKeyError, match="missing"):
        start("jobs", APPLICATION, _composed(CONNECTED, off=off))


@pytest.mark.parametrize("program", ["app", "relay"])
def test_no_other_program_is_given_that_key(program: str) -> None:
    assert _mounted(CONNECTED, program) == {"web"}
    assert _mounted(CONNECTED, "jobs") == {"web", "worker"}
