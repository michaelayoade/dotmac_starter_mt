"""A run of one Docker volume of files, in the same folders, manifests, copy,
clean-up and rehearsal records as a database run (`dataset_backup`).

A run holds two files: ``<stem>.tar.gz`` (role ``dump``) and
``<stem>.files.gz`` (role ``catalogue``), the SHA-256 of every file, read from
the volume itself before it was packed. A run counts only when the packed copy
was read back to the end and holds every catalogued file unchanged. Files added
while it ran are kept too; one changed or removed meanwhile fails the run.

The volume the roles of an app mount has the name its installation says, now, so
a run follows the app into a volume its files were restored to. When the app that
runs doesn't use the volume that was read, the run is held.

A restore makes a new volume and never writes into one that exists. Point the
app at it when it has been looked at.

Needs `sh`, `find`, `sha256sum` and `tar` in the named image, which must already
be on the machine. Nothing here runs with a network.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tarfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import IO, Any, Final

from . import dataset_backup as capture
from .errors import PreconditionFailed, StepFailed
from .spec import BackupDataset, VolumeSource

__all__ = ["ENGINE", "read_back", "restore_into_new", "run_volume_backup"]

ENGINE: Final = "volume"
_LIST: Final = "cd /data && find . -type f -exec sha256sum {} +"
_VOLUME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_LINE: Final = re.compile(r"^([0-9a-f]{64})  (\./.+)$")


def _docker_run(
    docker: capture.Docker,
    volume: str,
    image: str,
    *command: str,
    writes: bool = False,
    feeds: bool = False,
) -> list[str]:
    mount = f"{volume}:/data" if writes else f"{volume}:/data:ro"
    return [
        docker.binary,
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        *(["-i"] if feeds else []),
        "-v",
        mount,
        "--entrypoint",
        command[0],
        image,
        *command[1:],
    ]


def _exists(docker: capture.Docker, volume: str, log: IO[bytes]) -> bool:
    # Asked first: `docker run -v` makes an empty volume of an unknown name.
    found = docker.output(
        [docker.binary, "volume", "ls", "-q", "--filter", f"name=^{volume}$"],
        what="looking for the volume",
        log=log,
        seconds=60,
    ).split()
    return volume in found


def _not_the_apps(
    docker: capture.Docker, projects: Sequence[str], volume: str, log: IO[bytes]
) -> bool:
    """Whether a running container of the app keeps its files elsewhere: none
    mounts the volume, or one mounts another where the volume belongs. An app that
    doesn't run says nothing."""
    running: list[str] = []
    for project in projects:
        label = f"label=com.docker.compose.project={project}"
        running += docker.output(
            [docker.binary, "ps", "-q", "--filter", label],
            what="looking for the app",
            log=log,
            seconds=60,
        ).split()
    if not running:
        return False
    found = json.loads(
        docker.output(
            [docker.binary, "container", "inspect", *running],
            what="reading the app's volumes",
            log=log,
            seconds=60,
        )
    )
    mounts = [
        (mount.get("Name"), mount.get("Destination"))
        for container in found
        for mount in container.get("Mounts") or ()
    ]
    places = {place for name, place in mounts if name == volume}
    return not places or any(
        place in places and name != volume for name, place in mounts
    )


def _listed(text: str) -> dict[str, str]:
    files = {}
    for line in text.split("\n"):
        if not line:
            continue
        found = _LINE.match(line)
        if found is None:
            raise StepFailed("backup", "a file name in the volume cannot be listed")
        files[found.group(2)] = found.group(1)
    return files


def _sums(
    docker: capture.Docker,
    volume: str,
    image: str,
    log: IO[bytes],
    seconds: int,
) -> dict[str, str]:
    return _listed(
        docker.output(
            _docker_run(docker, volume, image, "sh", "-c", _LIST),
            what="listing the files",
            log=log,
            seconds=seconds,
        )
    )


def _packed(path: Path) -> dict[str, str]:
    """Every file in the packed copy, read to the end."""
    found: dict[str, str] = {}
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            if member.islnk():
                found[member.name] = found[member.linkname]
                continue
            if not member.isfile():
                continue
            source = archive.extractfile(member)
            assert source is not None  # nosec B101 -- a regular file
            digest = hashlib.sha256()
            while block := source.read(1024 * 1024):
                digest.update(block)
            found[member.name] = digest.hexdigest()
    return found


def _missing(catalogue: Mapping[str, str], there: Mapping[str, str]) -> int:
    return sum(there.get(name) != digest for name, digest in catalogue.items())


def _catalogued(path: Path) -> dict[str, str]:
    with gzip.open(path, "rt", encoding="utf-8") as packed:
        return _listed(packed.read())


def read_back(files: Mapping[str, Path]) -> list[str]:
    """What is wrong with a run; empty when every catalogued file is in it."""
    try:
        catalogue = _catalogued(files["catalogue"])
        lost = _missing(catalogue, _packed(files["dump"]))
    except (OSError, EOFError, KeyError, tarfile.TarError, StepFailed):
        return ["the packed copy cannot be read to the end"]
    return [f"{lost} file(s) are missing or differ"] if lost else []


def run_volume_backup(
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    docker: capture.Docker,
    volume: str = "",
    projects: Sequence[str] = (),
    root: Path = capture.DEFAULT_ROOT,
    lock_wait_seconds: int = 0,
    after: Callable[[capture.BackupRun], None] | None = None,
    timeout_seconds: int = 3600,
    reserve_bytes: int = 1024**3,
    clock: Callable[[], float] = time.time,
) -> capture.BackupRun:
    """Capture, read back and record one run, or leave nothing that looks like
    one. `after` runs inside the same lock, with the run already complete.
    `volume` and `projects`: for a volume of the roles, its name in this
    installation and the Compose projects the app runs in."""
    source = dataset.volume
    if source is None:
        raise PreconditionFailed(f"dataset {dataset.code!r} names no volume")
    if source.role_volume is not None:
        if not volume or not projects:
            raise PreconditionFailed(
                f"dataset {dataset.code!r} is a volume of the app's roles: say its "
                "name in this installation and where the app runs"
            )
        source = replace(source, volume=volume, role_volume=None)
    else:
        projects = ()
    folder = capture.dataset_folder(root, environment, product, dataset.code)
    with capture.dataset_lock(folder, wait_seconds=lock_wait_seconds):
        run = _capture(
            folder,
            product=product,
            environment=environment,
            dataset=dataset,
            source=source,
            projects=projects,
            docker=docker,
            seconds=timeout_seconds,
            reserve_bytes=reserve_bytes,
            clock=clock,
        )
        if after is not None:
            after(run)
    return run


def _capture(
    folder: Path,
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    source: VolumeSource,
    projects: Sequence[str],
    docker: capture.Docker,
    seconds: int,
    reserve_bytes: int,
    clock: Callable[[], float],
) -> capture.BackupRun:
    previous = capture.manifests(folder)
    now = int(clock())
    named = now
    while True:
        stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime(named))
        stem = f"{dataset.code}_{stamp}"
        if not any(folder.glob(f"{stem}.*")):
            break
        named += 1
    log_path = folder / f"{stem}.log"
    artifacts: list[dict[str, Any]] = []
    step = "preflight"
    with capture._private_file(log_path) as log:
        try:
            if not _exists(docker, source.volume, log):
                raise StepFailed("backup", f"there is no volume {source.volume!r}")
            holds = []
            if _not_the_apps(docker, projects, source.volume, log):
                holds.append("not-the-apps-volume")
            capture._need_room(folder, previous, reserve_bytes, 0)
            step = "list"
            catalogue = _sums(docker, source.volume, source.image, log, seconds)
            step = "pack"
            name = f"{stem}.tar.gz"
            with capture._artifact(
                folder, name, "dump", artifacts, dataset.checksum, compress=True
            ) as to:
                docker.run(
                    _docker_run(
                        docker,
                        source.volume,
                        source.image,
                        "tar",
                        "-C",
                        "/data",
                        "-cf",
                        "-",
                        ".",
                    ),
                    what="tar",
                    log=log,
                    seconds=seconds,
                    sink=to,
                )
            listing = f"{stem}.files.gz"
            with capture._artifact(
                folder,
                listing,
                "catalogue",
                artifacts,
                dataset.checksum,
                compress=True,
            ) as to:
                to("".join(f"{d}  {n}\n" for n, d in catalogue.items()).encode())
            step = "read back"
            if lost := _missing(catalogue, _packed(folder / f"{name}.part")):
                raise StepFailed(
                    "backup",
                    f"{lost} file(s) changed during the run or did not pack; "
                    "run again",
                )
            step = "record"
            before = previous[-1][1].get("files", 0) if previous else 0
            if len(catalogue) * 100 < before * (100 - source.shrink_percent):
                holds.append("files-shrank")
            manifest = {
                "schema": capture.SCHEMA,
                "product": product,
                "environment": environment,
                "dataset": dataset.code,
                "engine": ENGINE,
                "sequence": 1
                + max((data["sequence"] for _, data in previous), default=0),
                "created_at_epoch": now,
                # What a copy of another volume must never be taken for.
                "system_identifier": source.volume,
                "files": len(catalogue),
                "holds": holds,
                "checksum": dataset.checksum,
                "artifacts": artifacts,
            }
            for entry in artifacts:
                os.replace(folder / f"{entry['file']}.part", folder / entry["file"])
            target = folder / f"{stem}{capture.MANIFEST_SUFFIX}"
            with capture._private_file(folder / f"{target.name}.part") as handle:
                handle.write(json.dumps(manifest, indent=2).encode())
                handle.flush()
                os.fsync(handle.fileno())
            capture._sync_folder(folder)
            os.replace(folder / f"{target.name}.part", target)
            capture._sync_folder(folder)
        except BaseException as error:
            capture._discard(folder, stem, step)
            if isinstance(error, capture._ToolFailed):
                raise StepFailed(
                    "backup",
                    f"{dataset.code}: {step}: {error.what} exited {error.code}; "
                    f"its output is in {log_path.name}",
                ) from None
            if isinstance(error, (OSError, tarfile.TarError)):
                raise StepFailed(
                    "backup", f"{dataset.code}: {step}: {type(error).__name__}"
                ) from None
            raise
    return capture.BackupRun(target, manifest)


def restore_into_new(
    *,
    product: str,
    environment: str,
    dataset: BackupDataset,
    docker: capture.Docker,
    into: str,
    run: str,
    root: Path = capture.DEFAULT_ROOT,
    timeout_seconds: int = 3600,
) -> int:
    """Put the named run into a volume this call makes. Returns the file count."""
    source = dataset.volume
    if source is None:
        raise PreconditionFailed(f"dataset {dataset.code!r} names no volume")
    if not _VOLUME.match(into):
        raise PreconditionFailed("the new volume's name is not a plain name")
    folder = capture.dataset_folder(root, environment, product, dataset.code)
    stem = run.removesuffix(capture.MANIFEST_SUFFIX)
    with capture.dataset_lock(folder):
        found = {path: data for path, data in capture.manifests(folder)}
        path = folder / f"{stem}{capture.MANIFEST_SUFFIX}"
        if path not in found or found[path]["engine"] != ENGINE:
            raise PreconditionFailed(f"there is no complete run {stem!r}")
        if damaged := capture.verify_run(path):
            raise StepFailed("restore", "; ".join(damaged))
        files = {a["role"]: folder / a["file"] for a in found[path]["artifacts"]}
        log_path = folder / "restore.log"
        log_path.unlink(missing_ok=True)
        with capture._private_file(log_path) as log:
            try:
                if _exists(docker, into, log):
                    raise PreconditionFailed(
                        f"the volume {into!r} exists; a restore goes into a new one"
                    )
                docker.output(
                    [docker.binary, "volume", "create", into],
                    what="making the new volume",
                    log=log,
                    seconds=60,
                )
                docker.run(
                    _docker_run(
                        docker,
                        into,
                        source.image,
                        "tar",
                        "-C",
                        "/data",
                        "-xzpf",
                        "-",
                        writes=True,
                        feeds=True,
                    ),
                    what="unpacking",
                    log=log,
                    seconds=timeout_seconds,
                    stdin=files["dump"],
                )
                there = _sums(docker, into, source.image, log, timeout_seconds)
            except capture._ToolFailed as error:
                raise StepFailed(
                    "restore",
                    f"{error.what} exited {error.code}; {into!r} is not to be used",
                ) from None
        catalogue = _catalogued(files["catalogue"])
        if lost := _missing(catalogue, there):
            raise StepFailed(
                "restore",
                f"{lost} file(s) are missing or differ; {into!r} is not to be used",
            )
    return len(catalogue)
