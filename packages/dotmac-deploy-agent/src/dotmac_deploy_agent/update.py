"""Replacing the agent itself. The launcher returns to the old one by itself."""

from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import BUILD
from .config import ServerFile
from .engine import REVISION_LABEL
from .files import private_dir, read_json, write_json
from .refusal import Refusal

#: Where the image carries the agent.
AGENT_PATH = "/dotmac/agent/agent.pyz"
PROBATION_SECONDS = 300
BUILD_LABEL = "io.dotmac.agent.build"


def releases(server: ServerFile) -> Path:
    private_dir(server.agent_dir)
    return private_dir(server.agent_dir / "releases")


def state(server: ServerFile) -> dict[str, Any] | None:
    found = read_json(server.agent_dir / "update.json")
    return None if found is None else dict(found)


def save(server: ServerFile, value: dict[str, Any] | None) -> None:
    path = server.agent_dir / "update.json"
    if value is None:
        path.unlink(missing_ok=True)
    else:
        write_json(path, value)


def _run(*argv: str) -> None:
    done = subprocess.run(  # noqa: S603  # nosec B603
        list(argv), capture_output=True, timeout=1800, check=False
    )
    if done.returncode != 0:
        raise Refusal("signature" if "verify" in argv else "image_unavailable")


def verify_signature(server: ServerFile, image: str, source_commit: str) -> None:
    """Signed by our build for this commit: the signer of apps, from the same
    root-owned table."""
    signer = server.signer
    cosign = [str(part) for part in signer.get("cosign", [])]
    if signer.get("key"):
        who = ["--key", str(signer["key"]), "-a", f"commit={source_commit}"]
    else:
        who = [
            "--certificate-identity",
            str(signer.get("identity", "")),
            "--certificate-oidc-issuer",
            str(signer.get("issuer", "")),
            "--certificate-github-workflow-sha",
            source_commit,
        ]
    if not cosign:
        raise Refusal("signature")
    options = [str(o) for o in signer.get("options", [])]
    _run(*cosign, "verify", *who, *options, image)


def switch(folder: Path, target: str) -> None:
    link = folder / "current"
    part = folder / f".current.{uuid.uuid4().hex}"
    os.symlink(target, part)
    os.replace(part, link)


def history(server: ServerFile) -> dict[str, Any]:
    """Which agents this server has run, so that an order cannot bring one back."""
    found = read_json(server.agent_dir / "agent.json")
    if found is None:
        return {"build": 0, "image": None, "previous": None, "superseded": []}
    return dict(found)


def _labels(server: ServerFile, image: str) -> dict[str, Any]:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [server.docker, "image", "inspect", image], capture_output=True, check=False
    )
    try:
        return dict(json.loads(done.stdout)[0]["Config"]["Labels"])
    except (ValueError, KeyError, TypeError, IndexError):
        return {}


def install(
    server: ServerFile,
    image: str,
    source_commit: str,
    order_number: int,
    clock: Callable[[], float] = time.time,
) -> None:
    """Verify, unpack beside the running one, switch, and start probation."""
    folder = releases(server)
    previous = os.readlink(folder / "current")
    seen = history(server)
    if image == seen["image"]:
        raise Refusal("agent_current")
    if image in seen["superseded"]:
        raise Refusal("older_agent")
    # Checked in the registry first: nothing unsigned is downloaded.
    verify_signature(server, image, source_commit)
    _run(server.docker, "pull", "-q", image)
    labels = _labels(server, image)
    if labels.get(REVISION_LABEL) != source_commit:
        raise Refusal("image_label")
    number = str(labels.get(BUILD_LABEL, ""))
    if not (number.isascii() and number.isdigit() and len(number) < 10):
        raise Refusal("agent_build_missing")
    if int(number) <= max(BUILD, seen["build"]):
        raise Refusal("older_agent")
    name = f"{image.rsplit(':', 1)[1]}.pyz"
    if name == previous:
        raise Refusal("agent_current")
    container = f"dotmac-agent-{uuid.uuid4().hex[:12]}"
    _run(server.docker, "create", "--name", container, image, "none")
    try:
        _run(server.docker, "cp", f"{container}:{AGENT_PATH}", str(folder / name))
    finally:
        subprocess.run(  # noqa: S603  # nosec B603
            [server.docker, "rm", "-f", container], capture_output=True, check=False
        )
    if not (folder / name).is_file() or (folder / name).is_symlink():
        raise Refusal("image_unavailable")
    save(
        server,
        {
            "previous": previous,
            "candidate": name,
            "deadline": clock() + PROBATION_SECONDS,
            "confirmed": False,
            "reverted": False,
            "order_number": order_number,
            "image": image,
            "build": int(number),
        },
    )
    try:
        switch(folder, name)
    except OSError:
        save(server, None)
        raise Refusal("update_failed") from None


def settle(server: ServerFile, pending: dict[str, Any]) -> bool:
    """After contact: did the new agent really take over?"""
    folder = releases(server)
    took_over = not pending["reverted"] and (
        os.readlink(folder / "current") == pending["candidate"]
    )
    if took_over:
        seen = history(server)
        replaced = [seen["image"]] if seen["image"] else []
        write_json(
            server.agent_dir / "agent.json",
            {
                "build": pending["build"],
                "image": pending["image"],
                "previous": {
                    "file": pending["previous"],
                    "image": seen["image"],
                    "build": seen["build"],
                },
                "superseded": [*seen["superseded"], *replaced],
            },
        )
        keep = {"current", pending["candidate"], pending["previous"]}
        for old in folder.iterdir():
            if old.name not in keep:
                old.unlink()
    save(server, None)
    return took_over


def go_back(server: ServerFile) -> str:
    """Typed on the server only: return to the agent this one replaced."""
    folder, seen = releases(server), history(server)
    before = seen["previous"]
    if not before or not (folder / before["file"]).is_file():
        raise Refusal("no_previous_agent")
    switch(folder, before["file"])
    gone = [seen["image"]] if seen["image"] else []
    write_json(
        server.agent_dir / "agent.json",
        {
            "build": before["build"],
            "image": before["image"],
            "previous": None,
            "superseded": [
                *(i for i in seen["superseded"] if i != before["image"]),
                *gone,
            ],
        },
    )
    return str(before["file"])


def revert_if_overdue(
    server: ServerFile, clock: Callable[[], float] = time.time
) -> bool:
    """Called by the launcher, never by the agent on probation."""
    update = state(server)
    if not update or update["confirmed"] or update["reverted"]:
        return False
    if clock() < update["deadline"]:
        return False
    switch(releases(server), update["previous"])
    save(server, {**update, "reverted": True})
    return True
