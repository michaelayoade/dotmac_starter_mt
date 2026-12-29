#!/usr/bin/env python3
# script-kind: developer-check
"""Build one LOCAL ONLY wheel set, each new build under a file name of its own.

A rebuilt package keeps its released version and gains the commit in the local
part (`0.1.0a8+g1234abcde`, `0.1.0a113+dev.g1234abcde`), so an installer cannot
take an older build for it. Packages unchanged since the previous set are copied
from it byte for byte, after its SHA256SUMS is checked.

    local_wheels.py OUT_ROOT [--previous SET --since COMMIT] [--commit REF]
                    [--linux aarch64[,x86_64]] [APPLY]

Without APPLY it lists what would happen and writes nothing. The set is built in
`<name>.partial` and renamed when complete; an existing folder is never reused.
A package whose previous Linux wheel cannot be rebuilt here fails the run.

`--linux` builds the native packages' Linux wheels in containers, with the
toolchain the image build uses. A native package the previous set has no wheel
for on an asked architecture is built again, so that all its wheels come from
one commit.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

ROOT = Path(__file__).resolve().parents[1]
#: The commit in a set's LOCAL-ONLY.txt, with or without the repository's name.
_BUILT_FROM = re.compile(r"Built from [^\n]*?\b([0-9a-f]{7,40})\. Not a release")
_VERSION = re.compile(r'^(version\s*=\s*")([^"]+)(")', re.MULTILINE)


#: Architecture as a wheel names it -> as Docker names it.
_LINUX = {"aarch64": "linux/arm64", "x86_64": "linux/amd64"}
_POETRY_LOCK = ".github/bootstrap/poetry-requirements-py312.txt"
#: The image build's dependency stage (Dockerfile), with its hash-locked Poetry.
_BUILDER_IMAGE = """\
FROM rust:1.90.0-slim-bookworm AS rust-toolchain
FROM python:3.12-slim-bookworm
COPY --from=rust-toolchain /usr/local/cargo /usr/local/cargo
COPY --from=rust-toolchain /usr/local/rustup /usr/local/rustup
ENV CARGO_HOME=/usr/local/cargo RUSTUP_HOME=/usr/local/rustup \\
    RUSTUP_TOOLCHAIN=1.90.0 PATH=/usr/local/cargo/bin:$PATH
RUN apt-get update \\
    && apt-get install -y --no-install-recommends gcc libc6-dev make \\
    && rm -rf /var/lib/apt/lists/*
COPY poetry-requirements.txt /tmp/
RUN python -m pip install --disable-pip-version-check --no-cache-dir \\
    --require-hashes --only-binary=:all: -r /tmp/poetry-requirements.txt
"""


class Refused(RuntimeError):
    """The set cannot be built as asked; nothing is left under its final name."""


def labelled(version: str, commit: str) -> str:
    return f"{version}{'.' if '+' in version else '+'}g{commit[:9]}"


def relabel(pyproject: str, commit: str) -> str:
    """The same project file with the commit in its one version line."""
    if len(_VERSION.findall(pyproject)) != 1:
        raise Refused("a package needs exactly one version line")
    return _VERSION.sub(lambda m: m[1] + labelled(m[2], commit) + m[3], pyproject)


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True
    ).stdout


def _distribution(wheel: Path) -> str:
    return wheel.name.split("-", 1)[0].replace("_", "-")


def _previous_wheels(previous: Path) -> list[Path]:
    """The previous set's wheels, refused unless they match its sums."""
    sums = dict(
        reversed(line.split(None, 1))
        for line in (previous / "SHA256SUMS").read_text().splitlines()
    )
    wheels = sorted(previous.glob("*.whl"))
    if {w.name for w in wheels} != set(sums):
        raise Refused("the previous set and its SHA256SUMS list different wheels")
    for wheel in wheels:
        if hashlib.sha256(wheel.read_bytes()).hexdigest() != sums[wheel.name]:
            raise Refused(f"{wheel.name} is not the file SHA256SUMS records")
    return wheels


def _check_since(root: Path, previous: Path, since: str) -> None:
    """Refuse a `--since` that is not the commit the previous set says it is from:
    a later one would copy a package's old wheel over its changes."""
    note = previous / "LOCAL-ONLY.txt"
    found = _BUILT_FROM.findall(note.read_text()) if note.is_file() else []
    if len(found) != 1:
        raise Refused(f"{note} does not say which one commit the set was built from")
    stated, given = (
        _git(root, "rev-parse", f"{ref}^{{commit}}").decode().strip()
        for ref in (found[0], since)
    )
    if stated != given:
        raise Refused(
            f"--since is {given[:9]} but the previous set was built from {stated[:9]}"
        )


def _is_linux(wheel: Path, arch: str) -> bool:
    """By the platform tag: `linux_<arch>` or `manylinux_<glibc>_<arch>`."""
    platform = wheel.stem.rsplit("-", 1)[-1]
    return "linux" in platform and platform.endswith(f"_{arch}")


def _has_linux(wheels: Sequence[Path], name: str, arch: str) -> bool:
    return any(_distribution(w) == name and _is_linux(w, arch) for w in wheels)


def plan(
    root: Path,
    commit: str,
    previous: Path | None,
    since: str | None,
    linux: Sequence[str] = (),
) -> tuple[list[str], list[Path]]:
    """Package folders to build, and previous wheels to copy."""
    listed = _git(root, "ls-tree", "--name-only", commit, "packages/").decode()
    packages = [
        name.split("/", 1)[1]
        for name in listed.split()
        if _git(root, "ls-tree", commit, f"{name}/pyproject.toml")
    ]
    if previous is None:
        return packages, []
    if since is None:
        raise Refused("--previous needs --since, the commit that set was built from")
    _check_since(root, previous, since)
    changed = {
        line.split("/")[1]
        for line in _git(root, "diff", "--name-only", since, commit, "--", "packages")
        .decode()
        .split()
    }
    wheels = _previous_wheels(previous)
    held = {_distribution(w) for w in wheels}
    build = [
        p
        for p in packages
        if p in changed
        or p not in held
        or (
            _git(root, "ls-tree", commit, f"packages/{p}/build.py")
            and not all(_has_linux(wheels, p, arch) for arch in linux)
        )
    ]
    copy = [
        w
        for w in wheels
        if _distribution(w) in packages and _distribution(w) not in build
    ]
    return build, copy


def _poetry(package: Path, out: Path) -> None:
    subprocess.run(
        ["poetry", "build", "--format", "wheel", "--output", str(out)],
        cwd=package,
        check=True,
        capture_output=True,
    )


def _linux_image(root: Path, commit: str, arch: str) -> str:
    image = f"dotmac-wheel-builder:{arch}"
    with tempfile.TemporaryDirectory() as context:
        (Path(context) / "poetry-requirements.txt").write_bytes(
            _git(root, "show", f"{commit}:{_POETRY_LOCK}")
        )
        subprocess.run(
            [
                *("docker", "build", "--platform", _LINUX[arch]),
                "-t",
                image,
                "-f",
                "-",
                context,
            ],
            input=_BUILDER_IMAGE.encode(),
            check=True,
            capture_output=True,
        )
    return image


def _in_container(package: Path, out: Path, arch: str, image: str) -> None:
    """`poetry build` of one package on Linux; the source is mounted read-only."""
    script = (
        "cp -r /source /tmp/package && cd /tmp/package "
        "&& poetry build --format wheel --output /out"
    )
    mounts = ["-v", f"{package.resolve()}:/source:ro", "-v", f"{out.resolve()}:/out"]
    subprocess.run(
        [
            *("docker", "run", "--rm", "--platform", _LINUX[arch]),
            *mounts,
            *(image, "sh", "-c", script),
        ],
        check=True,
        capture_output=True,
    )


def build_set(
    root: Path,
    commit: str,
    out: Path,
    build: list[str],
    copy: list[Path],
    previous: Path | None = None,
    builder: Callable[[Path, Path], None] = _poetry,
    linux: Sequence[str] = (),
    linux_builder: Callable[[Path, Path, str], None] | None = None,
) -> None:
    staging = out.with_name(out.name + ".partial")
    if out.exists() or staging.exists():
        raise Refused(f"{out} or its .partial already exists")
    staging.mkdir(parents=True)
    for wheel in copy:
        shutil.copyfile(wheel, staging / wheel.name)
    with tempfile.TemporaryDirectory() as temporary:
        archive = _git(root, "archive", commit, "packages")
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(temporary, filter="data")
        images: dict[str, str] = {}
        for name in build:
            package = Path(temporary) / "packages" / name
            project = package / "pyproject.toml"
            project.write_text(relabel(project.read_text(), commit))
            builder(package, staging.resolve())
            if not (package / "build.py").is_file():
                continue
            for arch in linux:
                with tempfile.TemporaryDirectory() as built:
                    if linux_builder is not None:
                        linux_builder(package, Path(built), arch)
                    else:
                        if arch not in images:
                            images[arch] = _linux_image(root, commit, arch)
                        _in_container(package, Path(built), arch, images[arch])
                    made = [w for w in Path(built).glob("*.whl") if _is_linux(w, arch)]
                    if len(made) != 1:
                        raise Refused(f"no {arch} Linux wheel was built for {name}")
                    shutil.copyfile(made[0], staging / made[0].name)
    wheels = sorted(staging.glob("*.whl"))
    if previous is not None:
        lost = sorted(
            {
                _distribution(w)
                for w in previous.glob("*linux*.whl")
                for arch in _LINUX
                if _is_linux(w, arch)
                and _distribution(w) in build
                and not _has_linux(wheels, _distribution(w), arch)
            }
        )
        if lost:
            raise Refused(f"no Linux wheel could be built here for {', '.join(lost)}")
    (staging / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(w.read_bytes()).hexdigest()}  {w.name}\n" for w in wheels
        )
    )
    (staging / "LOCAL-ONLY.txt").write_text(
        f"LOCAL ONLY. Built from commit {commit[:9]}. Not a release.\n"
    )
    for path in staging.iterdir():
        path.chmod(0o444)
    staging.rename(out)


def main(arguments: list[str]) -> int:
    apply = arguments[-1:] == ["APPLY"]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_root", type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--since")
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--linux", default="", help="aarch64, x86_64 or both")
    options = parser.parse_args(arguments[:-1] if apply else arguments)
    try:
        commit = _git(ROOT, "rev-parse", f"{options.commit}^{{commit}}").decode()
        commit = commit.strip()
        linux = [a for a in options.linux.split(",") if a]
        if unknown := sorted(set(linux) - set(_LINUX)):
            raise Refused(f"unknown Linux architecture: {', '.join(unknown)}")
        build, copy = plan(ROOT, commit, options.previous, options.since, linux)
        today = datetime.date.today().strftime("%Y%m%d")
        out = options.out_root / f"starter-{today}-{commit[:9]}"
        print(f"{out}: build {len(build)}, copy {len(copy)}")
        for name in build:
            native = _git(ROOT, "ls-tree", commit, f"packages/{name}/build.py")
            also = "".join(f" +linux_{arch}" for arch in linux) if native else ""
            print(f"  build {name}{also}")
        if not apply:
            print("Dry run. Nothing was written. Add APPLY to build.")
            return 0
        build_set(ROOT, commit, out, build, copy, options.previous, linux=linux)
    except (Refused, subprocess.CalledProcessError, OSError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
