"""The local wheel set: every new build has a file name of its own."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from scripts import local_wheels as wheels

PROJECT = '[tool.poetry]\nname = "{name}"\nversion = "{version}"\n'


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for name, version in (("pack-a", "1.0a1"), ("pack-b", "2.0+dev")):
        (root / "packages" / name).mkdir(parents=True)
        (root / "packages" / name / "pyproject.toml").write_text(
            PROJECT.format(name=name, version=version)
        )
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "one")
    return root


def _fake(package: Path, out: Path) -> None:
    text = (package / "pyproject.toml").read_text()
    version = text.split('version = "')[1].split('"')[0]
    name = package.name.replace("-", "_")
    (out / f"{name}-{version}-py3-none-any.whl").write_text(text)


@pytest.mark.parametrize(
    ("version", "expected"),
    [("1.0a1", "1.0a1+g123456789"), ("2.0+dev", "2.0+dev.g123456789")],
)
def test_the_commit_goes_into_the_local_part(version: str, expected: str) -> None:
    assert wheels.labelled(version, "123456789abc") == expected


def test_a_project_without_one_version_line_is_refused() -> None:
    with pytest.raises(wheels.Refused):
        wheels.relabel('name = "x"\n', "1" * 40)


def test_only_changed_packages_are_built_again(repo: Path, tmp_path: Path) -> None:
    first = _git(repo, "rev-parse", "HEAD")
    build, copy = wheels.plan(repo, first, None, None)
    out = tmp_path / "sets" / "one"
    wheels.build_set(repo, first, out, build, copy, builder=_fake)
    (repo / "packages" / "pack-a" / "new.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "two")
    second = _git(repo, "rev-parse", "HEAD")

    build, copy = wheels.plan(repo, second, out, first)

    assert build == ["pack-a"]
    assert [w.name for w in copy] == [f"pack_b-2.0+dev.g{first[:9]}-py3-none-any.whl"]
    again = tmp_path / "sets" / "two"
    wheels.build_set(repo, second, again, build, copy, out, builder=_fake)
    assert sorted(w.name for w in again.glob("*.whl")) == [
        f"pack_a-1.0a1+g{second[:9]}-py3-none-any.whl",
        copy[0].name,
    ]
    for line in (again / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        assert hashlib.sha256((again / name).read_bytes()).hexdigest() == digest
    with pytest.raises(wheels.Refused, match="already exists"):
        wheels.build_set(repo, second, again, build, copy, builder=_fake)


def test_a_previous_set_that_drifted_is_refused(repo: Path, tmp_path: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    out = tmp_path / "set"
    wheels.build_set(
        repo, head, out, *wheels.plan(repo, head, None, None), builder=_fake
    )
    changed = next(out.glob("*.whl"))
    changed.chmod(0o644)
    changed.write_text("other bytes")

    with pytest.raises(wheels.Refused, match="SHA256SUMS records"):
        wheels.plan(repo, head, out, head)


def test_since_must_be_the_commit_the_previous_set_was_built_from(
    repo: Path, tmp_path: Path
) -> None:
    first = _git(repo, "rev-parse", "HEAD")
    out = tmp_path / "set"
    wheels.build_set(
        repo, first, out, *wheels.plan(repo, first, None, None), builder=_fake
    )
    (repo / "packages" / "pack-a" / "new.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "two")
    second = _git(repo, "rev-parse", "HEAD")

    # The later commit would copy pack-a's old wheel over its change.
    with pytest.raises(wheels.Refused, match="was built from"):
        wheels.plan(repo, second, out, second)
    assert wheels.plan(repo, second, out, first[:9])[0] == ["pack-a"]

    note = out / "LOCAL-ONLY.txt"
    note.chmod(0o644)
    note.write_text(
        f"LOCAL ONLY. Built from some_repo local/branch {first[:9]}. Not a release.\n"
    )
    assert wheels.plan(repo, second, out, first)[0] == ["pack-a"]
    note.write_text("LOCAL ONLY.\n")
    with pytest.raises(wheels.Refused, match="does not say"):
        wheels.plan(repo, second, out, first)
    note.unlink()
    with pytest.raises(wheels.Refused, match="does not say"):
        wheels.plan(repo, second, out, first)


def test_a_lost_linux_wheel_fails_the_set(repo: Path, tmp_path: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    previous = tmp_path / "previous"
    previous.mkdir()
    (previous / "pack_a-1.0a1-cp312-cp312-linux_aarch64.whl").write_text("x")
    out = tmp_path / "set"

    with pytest.raises(wheels.Refused, match="no Linux wheel"):
        wheels.build_set(repo, head, out, ["pack-a"], [], previous, builder=_fake)
    assert not out.exists()


def _linux(package: Path, out: Path, arch: str) -> None:
    text = (package / "pyproject.toml").read_text()
    version = text.split('version = "')[1].split('"')[0]
    name = package.name.replace("-", "_")
    (out / f"{name}-{version}-cp312-cp312-linux_{arch}.whl").write_text(text)


def _native(repo: Path) -> str:
    (repo / "packages" / "pack-a" / "build.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "native")
    return _git(repo, "rev-parse", "HEAD")


def test_linux_wheels_are_built_for_the_asked_architectures(
    repo: Path, tmp_path: Path
) -> None:
    head = _native(repo)
    out = tmp_path / "set"
    build, copy = wheels.plan(repo, head, None, None)

    wheels.build_set(
        repo,
        head,
        out,
        build,
        copy,
        builder=_fake,
        linux=("aarch64", "x86_64"),
        linux_builder=_linux,
    )

    assert sorted(w.name.rsplit("-", 1)[1] for w in out.glob("pack_a*")) == [
        "any.whl",
        "linux_aarch64.whl",
        "linux_x86_64.whl",
    ]
    assert not list(out.glob("pack_b*linux*"))


def test_a_new_architecture_rebuilds_the_unchanged_native_package(
    repo: Path, tmp_path: Path
) -> None:
    head = _native(repo)
    first = tmp_path / "first"
    build, copy = wheels.plan(repo, head, None, None)
    wheels.build_set(
        repo, head, first, build, copy,
        builder=_fake, linux=("aarch64",), linux_builder=_linux,
    )  # fmt: skip

    assert wheels.plan(repo, head, first, head, ("aarch64",))[0] == []
    assert wheels.plan(repo, head, first, head, ("x86_64",))[0] == ["pack-a"]


def test_one_architecture_does_not_stand_for_another(
    repo: Path, tmp_path: Path
) -> None:
    head = _native(repo)
    previous = tmp_path / "previous"
    previous.mkdir()
    (previous / "pack_a-1.0a1-cp312-cp312-linux_aarch64.whl").write_text("x")
    out = tmp_path / "set"

    with pytest.raises(wheels.Refused, match="no Linux wheel"):
        wheels.build_set(
            repo, head, out, ["pack-a"], [], previous,
            builder=_fake, linux=("x86_64",), linux_builder=_linux,
        )  # fmt: skip
    assert not out.exists()


def test_a_builder_that_makes_no_linux_wheel_fails(repo: Path, tmp_path: Path) -> None:
    head = _native(repo)

    with pytest.raises(wheels.Refused, match="no aarch64 Linux wheel"):
        wheels.build_set(
            repo, head, tmp_path / "set", ["pack-a"], [],
            builder=_fake, linux=("aarch64",), linux_builder=lambda *_: None,
        )  # fmt: skip


@pytest.mark.parametrize(
    ("platform", "arch", "expected"),
    [
        ("linux_aarch64", "aarch64", True),
        ("manylinux_2_36_x86_64", "x86_64", True),
        ("manylinux_2_36_x86_64", "aarch64", False),
        ("macosx_26_0_arm64", "aarch64", False),
    ],
)
def test_a_linux_wheel_is_known_by_its_platform_tag(
    platform: str, arch: str, expected: bool
) -> None:
    wheel = Path(f"pack_a-1.0a1-cp312-cp312-{platform}.whl")
    assert wheels._is_linux(wheel, arch) is expected


def test_without_apply_nothing_is_written(tmp_path: Path, capsys) -> None:
    assert wheels.main([str(tmp_path / "sets")]) == 0
    assert "Dry run" in capsys.readouterr().out
    assert not (tmp_path / "sets").exists()
