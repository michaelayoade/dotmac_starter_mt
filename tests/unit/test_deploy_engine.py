"""The parts of the deploy engine that need no Docker."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
from dotmac_deployment_foundation.app.config import (
    load_environment,
    load_server,
    require_one_installation,
)
from dotmac_deployment_foundation.app.engine import Engine
from dotmac_deployment_foundation.app.journal import Journal
from dotmac_deployment_foundation.app.release import Migrations, load_release
from dotmac_deployment_foundation.errors import (
    LockUnavailableError,
    PreconditionFailed,
    SpecError,
    StepFailed,
)

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "deploy_engine_app"
IMAGE = "registry.example/app@sha256:" + "a" * 64


def test_a_missing_mark_means_closed() -> None:
    migrations = Migrations({"a": (), "b": ("a",), "c": ("b",)}, safe=frozenset({"b"}))
    assert migrations.pending(("a",)) == ("b", "c")
    assert not migrations.previous_can_run(("b", "c"))
    assert migrations.previous_can_run(("b",))
    assert migrations.pending(("c",)) == ()
    with pytest.raises(PreconditionFailed, match="does not know"):
        migrations.pending(("z",))


def test_only_the_boolean_true_marks_a_migration(tmp_path: Path) -> None:
    for name in ("product.toml", "compose.yml", "release.json"):
        (tmp_path / name).write_text((FIXTURE / "deploy" / "v2" / name).read_text())
    facts = json.loads((tmp_path / "release.json").read_text())
    for value in ("yes", 1, "true", None):
        facts["revisions"]["r2"]["previous_version_can_run"] = value
        (tmp_path / "release.json").write_text(json.dumps(facts))
        release = load_release(tmp_path, image=IMAGE, source_commit="b" * 40)
        assert not release.migrations.previous_can_run(("r2",))


def test_an_image_may_not_name_an_image(tmp_path: Path) -> None:
    for name in ("compose.yml", "release.json"):
        (tmp_path / name).write_text((FIXTURE / "deploy" / "v2" / name).read_text())
    text = (FIXTURE / "deploy" / "v2" / "product.toml").read_text()
    (tmp_path / "product.toml").write_text(
        text + f'\n[image]\nreference = "{IMAGE}"\nsource_revision = "{"b" * 40}"\n'
    )
    with pytest.raises(SpecError, match="may not name an image"):
        load_release(tmp_path, image=IMAGE, source_commit="b" * 40)


def _server(tmp_path: Path, signer: str = 'key = "k.pub"') -> Path:
    names = []
    for number, name in enumerate(("one", "two")):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        (folder / "environment.toml").write_text(
            'product = "demo"\nvalues = "v.env"\nnetwork = "n"\n'
            f'[database]\ncontainer = "db"\nname = "demo_{number}"\n'
            f"[web]\nports = [{1001 + 2 * number}, {1002 + 2 * number}]\n"
            f'[proxy]\nfile = "{folder / "route"}"\nreload = ["true"]\n'
        )
        names.append(f'"{name}" = "{folder}"')
    path = tmp_path / "server.toml"
    path.write_text(
        f'state_dir = "{tmp_path / "state"}"\ndocker = "/usr/bin/docker"\n'
        f'[signer]\ncosign = ["cosign"]\n{signer}\n'
        "[environments]\n" + "\n".join(names) + "\n"
    )
    return path


@pytest.mark.parametrize(
    "signer", ["", 'identity = "x"', 'key = "a"\nidentity = "x"\nissuer = "y"']
)
def test_a_server_without_one_clear_signer_is_refused(
    tmp_path: Path, signer: str
) -> None:
    with pytest.raises(SpecError, match="signer"):
        load_server(_server(tmp_path, signer))


def test_only_allowed_environments(tmp_path: Path) -> None:
    server = load_server(_server(tmp_path))
    with pytest.raises(PreconditionFailed, match="not allowed"):
        load_environment(server, "three")


def test_the_server_lock_refuses_the_same_and_queues_another(tmp_path: Path) -> None:
    server = load_server(_server(tmp_path))
    first, same = Engine(server, "one"), Engine(server, "one")
    other = Engine(server, "two")
    order: list[str] = []

    def second() -> None:
        with other.locked():
            order.append("two")

    with first.locked():
        with pytest.raises(LockUnavailableError, match="already running: one"):
            with same.locked():
                pass
        waiting = threading.Thread(target=second)
        waiting.start()
        waiting.join(0.6)
        assert waiting.is_alive(), "another app waits"
        order.append("one")
    waiting.join(10)
    assert order == ["one", "two"]


def test_an_unreadable_journal_stops_everything(tmp_path: Path) -> None:
    journal = Journal(tmp_path)
    journal.path.write_text("{")
    with pytest.raises(PreconditionFailed, match="cannot be read"):
        journal.read()


@pytest.mark.parametrize(
    "second,match",
    [
        ('"one" = "{two}"', "cannot be read"),
        ('"one-trial" = "{two}"', "trial"),
        ('"again" = "{one}"', "one folder"),
    ],
)
def test_a_second_app_under_the_same_name_is_refused(
    tmp_path: Path, second: str, match: str
) -> None:
    path = _server(tmp_path)
    line = second.format(one=tmp_path / "one", two=tmp_path / "two")
    path.write_text(path.read_text() + line + "\n")
    with pytest.raises(SpecError, match=match):
        load_server(path)


@pytest.mark.parametrize(
    "old,new,what",
    [
        ("ports = [1003, 1004]", "ports = [1001, 1004]", "a port"),
        ('name = "demo_1"', 'name = "demo_0"', "a database"),
        ("two/route", "one/route", "the proxy file"),
    ],
)
def test_two_apps_may_not_share_what_is_one_apps(
    tmp_path: Path, old: str, new: str, what: str
) -> None:
    server = load_server(_server(tmp_path))
    file = tmp_path / "two" / "environment.toml"
    assert old in file.read_text()
    file.write_text(file.read_text().replace(old, new))
    for name in ("one", "two"):
        with pytest.raises(PreconditionFailed, match=what) as refused:
            load_environment(server, name)
        assert refused.value.code == "environment_clash"


def _products(tmp_path: Path, second: str) -> None:
    file = tmp_path / "two" / "environment.toml"
    file.write_text(file.read_text().replace('product = "demo"', second))


def test_a_second_installation_of_one_product_is_refused_before_anything_is_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both would keep their keys in the folder the image names."""
    engine = Engine(load_server(_server(tmp_path)), "two")

    def fetched(*_said: object) -> None:
        raise AssertionError("something was done before the refusal")

    monkeypatch.setattr(engine, "_fetch", fetched)
    for order in (engine.init, engine.adopt):
        with pytest.raises(PreconditionFailed, match="already, as 'one'") as refused:
            order(IMAGE, "b" * 40)
        assert refused.value.code == "product_installed"


def test_another_product_beside_it_is_let_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = load_server(_server(tmp_path))
    _products(tmp_path, 'product = "other"')
    engine = Engine(server, "two")
    fetched = StepFailed("fetch", "reached")

    def fetch(*_said: object) -> None:
        raise fetched

    monkeypatch.setattr(engine, "_fetch", fetch)
    for order in (engine.init, engine.adopt):
        with pytest.raises(StepFailed, match="reached"):
            order(IMAGE, "b" * 40)


def test_what_is_beside_it_must_be_known(tmp_path: Path) -> None:
    server = load_server(_server(tmp_path))
    found = load_environment(server, "one")
    _products(tmp_path, "product =")
    with pytest.raises(PreconditionFailed, match="can't be read") as refused:
        require_one_installation(server, found)
    assert refused.value.code == "product_unknown"
    # a folder without its file yet holds no installation
    (tmp_path / "two" / "environment.toml").unlink()
    require_one_installation(server, found)
