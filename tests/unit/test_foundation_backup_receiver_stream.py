"""The streamed upload and the recipient setting, without Docker or `age`.

The receiver is run as its own program, as the forced command runs it.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import time
from pathlib import Path

import pytest
from dotmac_deployment_foundation import backup_receiver
from dotmac_deployment_foundation.backup_offsite import Offsite, offsite_for
from dotmac_deployment_foundation.errors import PreconditionFailed, StepFailed
from dotmac_deployment_foundation.spec import (
    ProductDeploymentSpec,
    SpecError,
    load_backup,
)

from tests.unit import test_deployment_foundation_compose_topology as topology

SCOPE = "test/shop"
NAME = f"{SCOPE}/primary/run_1.a1b2c3d4.dump.gz.age"
DATA = b"age-encryption.org/v1\n" + b"made-up encrypted bytes" * 100


def _stream(data: bytes, *, closing: bytes | None = None) -> bytes:
    pieces = len(data).to_bytes(4, "big") + data + bytes(4)
    if closing is None:
        closing = f"{len(data)} {hashlib.sha256(data).hexdigest()}\n".encode()
    return pieces + closing


def _send(root: Path, sent: bytes, *options: str, name: str = NAME):  # type: ignore[no-untyped-def]
    return subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-I", backup_receiver.__file__, "serve", str(root), SCOPE,
         *options, "put-stream", name],
        input=sent,
        capture_output=True,
        check=False,
    )  # fmt: skip


def _files(root: Path) -> list[str]:
    return [p.name for p in root.rglob("*") if p.is_file() and p.name != ".lock"]


def test_a_whole_stream_is_kept(tmp_path: Path) -> None:
    done = _send(tmp_path, _stream(DATA))

    assert done.stdout == f"stored {hashlib.sha256(DATA).hexdigest()}\n".encode()
    assert _files(tmp_path) == [NAME.rsplit("/", 1)[-1]]


@pytest.mark.parametrize(
    "sent",
    [
        _stream(DATA)[:-1],
        _stream(DATA, closing=b""),
        _stream(DATA)[:200],
        _stream(DATA) + b"more",
        _stream(DATA, closing=f"{len(DATA)} {'0' * 64}\n".encode()),
        (2**31).to_bytes(4, "big"),
        b"",
        _stream(b"readable rows"),
        _stream(b""),
    ],
    ids=[
        "closing cut",
        "no closing",
        "data cut",
        "extra",
        "wrong sum",
        "huge",
        "none",
        "readable",
        "empty",
    ],
)
def test_a_broken_stream_is_never_a_kept_file(tmp_path: Path, sent: bytes) -> None:
    done = _send(tmp_path, sent)

    assert done.returncode == 1
    assert _files(tmp_path) == []


@pytest.mark.parametrize(
    ("options", "name"),
    [
        (("--restore",), NAME),
        (("--max-bytes", "100"), NAME),
        ((), f"{SCOPE}/primary/run_1.dmbackup.json"),
        ((), f"{SCOPE}/primary/run_1.dump.gz"),
    ],
    ids=["restore login", "over the limit", "a record", "not encrypted"],
)
def test_what_may_not_arrive_as_a_stream(
    tmp_path: Path, options: tuple[str, ...], name: str
) -> None:
    done = _send(tmp_path, _stream(DATA), *options, name=name)

    assert done.returncode == 1
    assert _files(tmp_path) == []


PUBLIC = "age1" + "q" * 58


def _declared(tmp_path: Path, extra: str):  # type: ignore[no-untyped-def]
    path = tmp_path / "backup.toml"
    path.write_text(
        '[backup]\nname = "shop"\n[[backup.datasets]]\ncode = "primary"\n'
        f'kind = "postgres"\nretention_days = 7\n{extra}[backup.datasets.server]\n'
        'container = "c"\ndatabase = "shop"\nnot_empty = ["public.people"]\n'
    )
    return load_backup(path).dataset("primary")


def test_the_recipients_are_a_declared_setting(tmp_path: Path) -> None:
    dataset = _declared(
        tmp_path, f'offsite = "FAR"\noffsite_recipients = ["{PUBLIC}"]\n'
    )

    assert dataset.offsite_recipients == (PUBLIC,)
    assert _declared(tmp_path, 'offsite = "FAR"\n').offsite_recipients is None


BAD = {
    "no second place": f'offsite_recipients = ["{PUBLIC}"]\n',
    "twice": f'offsite = "FAR"\noffsite_recipients = ["{PUBLIC}", "{PUBLIC}"]\n',
    "a secret key": 'offsite = "FAR"\noffsite_recipients = ["AGE-SECRET-KEY-1QQQQ"]\n',
    "an ssh key": 'offsite = "FAR"\noffsite_recipients = ["ssh-ed25519 AAAA"]\n',
    "not a list": f'offsite = "FAR"\noffsite_recipients = "{PUBLIC}"\n',
    "too long": f'offsite = "FAR"\noffsite_recipients = ["{PUBLIC}x"]\n',
}


@pytest.mark.parametrize("extra", BAD.values(), ids=BAD)
def test_the_nightly_reader_keeps_the_dataset_and_stops_only_the_copy(
    tmp_path: Path, extra: str
) -> None:
    dataset = _declared(tmp_path, extra)

    assert dataset.server is not None and dataset.offsite_recipients is None
    fault = dataset.offsite_recipients_fault
    assert fault and "SECRET-KEY" not in fault and PUBLIC not in fault
    if not dataset.offsite:
        return
    offsite = offsite_for(
        dataset, product="shop", environment="test", environ={"FAR": "/bin/true"}
    )
    assert offsite is not None
    with pytest.raises(PreconditionFailed, match="not copied: offsite_recipients"):
        offsite.encryption_ready()


@pytest.mark.parametrize("extra", BAD.values(), ids=BAD)
def test_validation_at_deploy_refuses_the_whole_descriptor(extra: str) -> None:
    text = topology.DESCRIPTOR
    line = "retention_days = 14\n"
    assert text.count(line) == 1

    with pytest.raises(SpecError) as refused:
        ProductDeploymentSpec.loads(text.replace(line, line + extra))

    assert refused.value.code == "backup.offsite.recipients"
    assert "SECRET-KEY" not in str(refused.value) and PUBLIC not in str(refused.value)
    good = f'offsite = "FAR"\noffsite_recipients = ["{PUBLIC}"]\n'
    ProductDeploymentSpec.loads(text.replace(line, line + good))


def _put(root: Path, name: str, data: bytes):  # type: ignore[no-untyped-def]
    return subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, "-I", backup_receiver.__file__, "serve", str(root), SCOPE,
         "put", f"{SCOPE}/primary/{name}", str(len(data)),
         hashlib.sha256(data).hexdigest()],
        input=data,
        capture_output=True,
        check=False,
    )  # fmt: skip


@pytest.mark.parametrize("name", ["run_1.dump", "run_1.sql.gz", "run_1.dump.age"])
def test_put_takes_records_only(tmp_path: Path, name: str) -> None:
    done = _put(tmp_path, name, b"readable rows")

    assert done.returncode == 1 and b"only a record" in done.stderr
    assert _files(tmp_path) == []
    assert _put(tmp_path, "1-a.attempt.json", b"{}").returncode == 0


SHELL = ("/bin/sh", "-c", "sleep 30; true")


@pytest.mark.parametrize("call", ["listing", "sending"])
def test_the_time_limit_ends_what_a_shell_wrapper_started(
    tmp_path: Path, call: str
) -> None:
    age = tmp_path / "age"
    age.write_text("#!/bin/sh\nprintf 'age-encryption.org/v1\\n'\nexec cat\n")
    age.chmod(0o700)
    offsite = Offsite(SHELL, "test/shop/primary", 2, (PUBLIC,), str(age))
    (tmp_path / "data").write_bytes(b"x" * 10_000_000)
    started = time.monotonic()

    with open(tmp_path / "log", "wb") as log, pytest.raises(StepFailed, match="timed"):
        if call == "listing":
            offsite.listing(log)
        else:
            offsite.put_encrypted(tmp_path / "data", "run_1.dump.age", log)

    assert time.monotonic() - started < 10


@pytest.mark.parametrize("program", ["exec cat", "echo readable rows"])
def test_nothing_is_sent_by_an_age_that_does_not_encrypt(
    tmp_path: Path, program: str
) -> None:
    age = tmp_path / "age"
    age.write_text(f"#!/bin/sh\n{program}\n")
    age.chmod(0o700)
    wire = tmp_path / "wire"
    far = ("/bin/sh", "-c", f"cat >> {wire}", "far")
    offsite = Offsite(far, "test/shop/primary", 30, (PUBLIC,), str(age))
    (tmp_path / "data").write_bytes(b"readable rows\n")

    with open(tmp_path / "log", "wb") as log, pytest.raises(StepFailed) as refused:
        offsite.put_encrypted(tmp_path / "data", "run_1.dump.age", log)

    assert "did not encrypt" in str(refused.value)
    assert not wire.exists() or wire.read_bytes() == b""
