"""Write `/dotmac/deploy` of an image, while the image is built.

    dotmac-deploy image-facts --description deploy/erp.toml \\
        --alembic app/erp/alembic.ini --into /dotmac/deploy

makes the three files `release.load_release` asks for from two things that are
kept by hand anyway: the application's description and its version folders.

- `release.json`: the order of the versions, asked of the image's own
  application (`dotmac_kernel.migrations.release_facts`).
- `product.toml`: the description, with the real heads in place of the one word
  a description says while nobody knows them (:data:`UNKNOWN_HEADS`).
- `compose.yml`: the services of its roles, in the words the engine allows.

Run it inside the image, as the last step but the user's: a container gets only
secrets and `[[values]]` from the engine, so what `[roles.environment]` says must
be in the image's own environment. A difference is refused here. At the end the
engine's own reading is asked of the result, so an image that builds is one the
engine takes. It holds no secret and names no server.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess  # nosec B404 -- argv list, shell=False
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..errors import PreconditionFailed, SpecError
from ..spec import Role
from .contain import CHECK_PROJECT, contained
from .release import Migrations, Release, load_release

#: What a description says for heads nobody can know before the image is built.
UNKNOWN_HEADS = "written-by-the-release-command"
READER = "dotmac_kernel.migrations.release_facts"
#: Any image and commit: only the facts are read, and the order names both.
_IMAGE = f"image.invalid/app@sha256:{'0' * 64}"
_COMMIT = "0" * 40


def _refuse(what: str) -> SpecError:
    return SpecError(what, where="image-facts")


def read_revisions(ini: str) -> dict[str, Any]:
    """The application's own answer, from a process of its own."""
    done = subprocess.run(  # noqa: S603  # nosec B603 -- argv, no shell
        [sys.executable, "-m", READER, ini],
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise _refuse(f"the version folders do not load: {done.stderr.strip()[-2000:]}")
    # the application's log lines come before it
    found: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return found


def with_heads(description: str, facts: Mapping[str, Any]) -> str:
    """The description's own text, every remark included."""
    after = {name: tuple(one["after"]) for name, one in facts["revisions"].items()}
    heads = Migrations(after, frozenset()).heads
    if not heads:
        raise _refuse("the application has no version step")
    word = json.dumps([UNKNOWN_HEADS])
    if description.count(word) != 1:
        raise _refuse(f"the description says expected_heads = {word}, once")
    return description.replace(word, json.dumps(list(heads)))


def _service(role: Role, *, serves: bool) -> dict[str, Any]:
    said: dict[str, Any] = {
        "image": "${DOTMAC_IMAGE}",
        # a "$" of the command is the command's, not a variable of this file
        "command": [part.replace("$", "$$") for part in role.command],
        "env_file": [{"path": "${DOTMAC_ENV_FILE}", "format": "raw"}],
        "restart": "unless-stopped",
        "stop_grace_period": f"{role.stop_grace_seconds}s",
    }
    mounts: list[dict[str, Any]] = [
        {
            "type": "volume",
            "source": volume.name,
            "target": volume.target,
            "read_only": volume.read_only,
        }
        for volume in role.volumes
    ]
    mounts += [
        {"type": "bind", "source": one.value, "target": one.value, "read_only": True}
        for one in role.security.of_kind("bind_mount")  # a wrong one is refused below
    ]
    if mounts:
        said["volumes"] = mounts
    if role.security.groups:
        said["group_add"] = list(role.security.groups)
    if serves:
        check = role.ready or role.live
        if check is None:
            raise _refuse(f"role {role.code} serves pages and has no health page")
        said["ports"] = [
            {
                "mode": "ingress",
                "host_ip": "127.0.0.1",
                "target": check.port,
                "published": "${DOTMAC_WEB_PORT}",
                "protocol": "tcp",
            }
        ]
    return said


def compose_of(release: Release) -> dict[str, Any]:
    """The compose file of a description: one service for each role that runs."""
    roles = [role for role in release.spec.roles if role.replicas]
    return {
        "services": {
            role.code: _service(role, serves=role.code in release.web_roles)
            for role in roles
        },
        "networks": {"default": {"name": "${DOTMAC_NETWORK}", "external": True}},
        "volumes": {volume.name: {} for role in roles for volume in role.volumes},
    }


def require_environment(release: Release, environ: Mapping[str, str]) -> None:
    for role in release.spec.roles:
        wrong = sorted(
            k for k, v in dict(role.environment).items() if environ.get(k) != v
        )
        if wrong:
            raise _refuse(
                f"role {role.code}: the image's environment does not say what the "
                f"description says of {', '.join(wrong)}. The server gives a "
                "container only secrets and [[values]]"
            )


def require_taken(document: Mapping[str, Any], release: Release) -> None:
    """The engine's own judgement of the compose file, as it reads it: its words
    filled in and each volume with the name docker gives it."""
    words = {
        "${DOTMAC_IMAGE}": release.image,
        "${DOTMAC_ENV_FILE}": "/dotmac-check/env",
        "${DOTMAC_WEB_PORT}": "8000",
        "${DOTMAC_NETWORK}": "network",
    }
    text = json.dumps(document)
    for word, value in words.items():
        text = text.replace(word, value)
    model = json.loads(text)
    model["volumes"] = {
        name: {"name": f"{CHECK_PROJECT}_{name}"} for name in model["volumes"]
    }
    contained(
        model,
        release,
        env_file=words["${DOTMAC_ENV_FILE}"],
        network=words["${DOTMAC_NETWORK}"],
        port=8000,
        volumes={name: name for name in model["volumes"]},
    )


def write_facts(
    description: Path,
    into: Path,
    facts: Mapping[str, Any],
    *,
    environ: Mapping[str, str],
) -> Release:
    """The three files, or a refusal that leaves the folder without a compose
    file, which the engine refuses too."""
    text = with_heads(description.read_text("utf-8"), facts)
    into.mkdir(parents=True, exist_ok=True)
    if held := sorted(one.name for one in into.iterdir()):
        raise _refuse(f"{into} is not empty: {', '.join(held)}")
    (into / "product.toml").write_text(text, "utf-8")
    (into / "release.json").write_text(
        json.dumps(facts, indent=1, sort_keys=True) + "\n", "utf-8"
    )
    compose = into / "compose.yml"
    # The loader wants the file there; what goes in follows from what it reads.
    compose.write_text("{}\n", "utf-8")
    try:
        release = load_release(into, image=_IMAGE, source_commit=_COMMIT)
        require_environment(release, environ)
        document = compose_of(release)
        require_taken(document, release)
    except BaseException:
        compose.unlink()
        raise
    # JSON is YAML too: no writer of our own, and no word to misread
    compose.write_text(json.dumps(document, indent=1) + "\n", "utf-8")
    return release


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--description", required=True, type=Path)
    parser.add_argument(
        "--alembic", required=True, help="the application's alembic.ini"
    )
    parser.add_argument("--into", required=True, type=Path)
    parser.set_defaults(handler=cmd_image_facts)


def cmd_image_facts(args: argparse.Namespace) -> int:
    try:
        release = write_facts(
            args.description,
            args.into,
            read_revisions(args.alembic),
            environ=os.environ,
        )
    except (SpecError, PreconditionFailed) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    steps = len(release.migrations.after)
    kept = steps - len(release.migrations.safe)
    print(
        f"{args.into}: {release.spec.product}, {steps} steps, "
        f"{len(release.migrations.heads)} heads, {len(release.checks)} checks. "
        f"{kept} steps do not say that the previous version can run after them"
    )
    return 0


__all__ = [
    "UNKNOWN_HEADS",
    "compose_of",
    "read_revisions",
    "with_heads",
    "write_facts",
]
