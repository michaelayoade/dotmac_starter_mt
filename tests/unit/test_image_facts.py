"""`dotmac-deploy image-facts`: what an image says of itself is made from its
application's version folders and its description, and is what the engine takes."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_deployment_foundation.app import image_facts
from dotmac_deployment_foundation.app.image_facts import UNKNOWN_HEADS, write_facts
from dotmac_deployment_foundation.app.release import load_release
from dotmac_deployment_foundation.errors import PreconditionFailed, SpecError
from dotmac_kernel.migrations.release_facts import MARK, release_facts

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/deploy_engine_app/deploy/v2"
KEYS = "/etc/dotmac/app-keys/demo"
ENVIRONMENT = {"DOTMAC_APP_NAME": "demo", "DOTMAC_APP_KEY_DIR": KEYS}
FACTS = {
    "schema": "dotmac.release.v1",
    "revisions": {
        "k1": {"after": [], MARK: False},
        "k2": {"after": ["k1"], MARK: True},
        # its own lineage; it waits for k1, which is no head then
        "m1": {"after": ["k1"], MARK: False},
    },
    "trial_companions": [],
}


def _description(
    folder: Path, change: Callable[[str], str] = lambda text: text
) -> Path:
    """The engine's invented app, with a volume and a key folder."""
    text = (FIXTURE / "product.toml").read_text("utf-8")
    text = text.replace('["r2"]', f'["{UNKNOWN_HEADS}"]')
    environment = "".join(f'{k} = "{v}"\n' for k, v in ENVIRONMENT.items())
    text = text.replace(
        "[roles.health.ready]",
        f"""[roles.environment]
{environment}
[[roles.volumes]]
name = "files"
target = "/files"
[roles.security]
user = "10001:10001"
[[roles.security.exceptions]]
kind = "bind_mount"
value = "{KEYS}/web"
justification = "The public half: it opens no stored password."
approved_by = "a test"
[roles.health.ready]""",
    )
    path = folder / "app.toml"
    path.write_text(change(text), "utf-8")
    return path


def test_the_files_are_what_the_engine_takes(tmp_path: Path) -> None:
    source = _description(tmp_path, lambda text: "# a remark\n" + text)
    into = tmp_path / "deploy"
    write_facts(source, into, FACTS, environ=ENVIRONMENT)

    assert {one.name for one in into.iterdir()} == {
        "product.toml",
        "release.json",
        "compose.yml",
    }
    assert (into / "product.toml").read_text("utf-8").startswith("# a remark\n")
    release = load_release(
        into, image="r.example.test/a@sha256:" + "1" * 64, source_commit="1" * 40
    )
    assert release.spec.migration.expected_heads == ("k2", "m1")
    # from m1 and k2: nothing waits. From k1: k2 is safe, m1 isn't
    assert release.migrations.pending(("k2", "m1")) == ()
    assert release.migrations.previous_can_run(("k2",))
    assert not release.migrations.previous_can_run(release.migrations.pending(("k1",)))

    said = json.loads((into / "compose.yml").read_text("utf-8"))
    web, worker = said["services"]["app"], said["services"]["worker"]
    assert web["command"] == ["python", "/app/app.py", "web"]
    assert [port["published"] for port in web["ports"]] == ["${DOTMAC_WEB_PORT}"]
    assert [mount["source"] for mount in web["volumes"]] == ["files", f"{KEYS}/web"]
    assert "ports" not in worker
    assert {one["image"] for one in said["services"].values()} == {"${DOTMAC_IMAGE}"}


def test_a_dollar_in_a_command_stays_one(tmp_path: Path) -> None:
    source = _description(
        tmp_path, lambda text: text.replace('"/app/app.py", "work"', '"$HOME", "work"')
    )
    write_facts(source, tmp_path / "deploy", FACTS, environ=ENVIRONMENT)
    said = json.loads((tmp_path / "deploy/compose.yml").read_text("utf-8"))
    assert said["services"]["worker"]["command"][1] == "$$HOME"


@pytest.mark.parametrize(
    ("change", "environ", "why"),
    [
        (lambda text: text.replace(UNKNOWN_HEADS, "k2"), ENVIRONMENT, "expected_heads"),
        (lambda text: text, {}, "DOTMAC_APP_KEY_DIR, DOTMAC_APP_NAME"),
        (
            lambda text: text.replace('kind = "signin_page"', 'kind = "database_page"'),
            ENVIRONMENT,
            "signin_page",
        ),
        # a folder of the server that is no key folder of this app
        (
            lambda text: text.replace(f"{KEYS}/web", "/etc/dotmac-deploy"),
            ENVIRONMENT,
            "key folders",
        ),
        (
            lambda text: text.replace(f"{KEYS}/web", f"{KEYS}/main.key"),
            ENVIRONMENT,
            "key folders",
        ),
    ],
)
def test_what_the_engine_would_refuse_is_refused_at_the_build(
    tmp_path: Path, change: Callable[[str], str], environ: dict[str, str], why: str
) -> None:
    into = tmp_path / "deploy"
    with pytest.raises((SpecError, PreconditionFailed), match=why):
        write_facts(_description(tmp_path, change), into, FACTS, environ=environ)
    assert not (into / "compose.yml").exists()


def test_a_folder_with_something_in_it_is_refused(tmp_path: Path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy/login.sql").write_text("x", "utf-8")
    with pytest.raises(SpecError, match="is not empty: login.sql"):
        write_facts(
            _description(tmp_path), tmp_path / "deploy", FACTS, environ=ENVIRONMENT
        )


def test_an_application_that_does_not_load_stops_the_build(tmp_path: Path) -> None:
    ini = tmp_path / "alembic.ini"
    ini.write_text("[alembic]\nscript_location = .\n", "utf-8")
    with pytest.raises(SpecError, match="do not load"):
        image_facts.read_revisions(str(ini))


def _step(name: str, **said: Any) -> SimpleNamespace:
    module = SimpleNamespace(**({MARK: said.pop("mark")} if "mark" in said else {}))
    return SimpleNamespace(
        revision=name,
        down_revision=said.get("down"),
        dependencies=said.get("waits"),
        module=module,
    )


def _scripts(*steps: SimpleNamespace) -> SimpleNamespace:
    named = {step.revision: step for step in steps} | {"kernel@head": steps[0]}
    return SimpleNamespace(
        walk_revisions=lambda: iter(steps),
        get_revisions=lambda name: (named[name],),
    )


def test_a_step_comes_after_its_parent_and_what_it_waits_for() -> None:
    said = release_facts(
        _scripts(
            _step("k1"),
            _step("m1", waits="kernel@head", mark=True),
            _step("m2", down="m1", waits=("k1",), mark=False),
            _step("join", down=("m1", "m2")),
        )
    )["revisions"]
    assert {name: one["after"] for name, one in said.items()} == {
        "k1": [],
        "m1": ["k1"],
        "m2": ["k1", "m1"],
        "join": ["m1", "m2"],
    }
    # silence means no
    assert [name for name, one in said.items() if one[MARK]] == ["m1"]


def test_a_mark_that_is_no_yes_or_no_is_refused() -> None:
    with pytest.raises(ValueError, match="m1: .* is True or False"):
        release_facts(_scripts(_step("m1", mark="yes")))


def test_the_reader_is_the_kernel_s_and_this_python_s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[list[str]] = []

    def run(argv: list[str], **_: object) -> SimpleNamespace:
        asked.append(argv)
        return SimpleNamespace(returncode=0, stdout='a log line\n{"x": 1}\n')

    monkeypatch.setattr("subprocess.run", run)
    assert image_facts.read_revisions("some.ini") == {"x": 1}
    assert asked == [[sys.executable, "-m", release_facts.__module__, "some.ini"]]
