"""The second copy, and local clean-up that never leaves less than two places.

The second place is reached by a declared command, such as `ssh` to a login whose
only program is `backup_receiver.py`. The command is named by the dataset's
`offsite` setting and read from the environment, so no host name is in the
descriptor. Its error output goes to a 0600 log, never into a message.

There are two logins. The setting named by `offsite` holds the nightly one, which
cannot read data. `<setting>_RESTORE` holds the one that can, for restores and
rehearsals of the copy; it is not kept on the app server.

A run's data files are encrypted with `age` on the way out, for the public keys
in `offsite_recipients`, as a stream: no encrypted file is written here. Without
a key or without `age` nothing is copied. The run's manifest is encrypted with
them. What the second place holds in the clear, to judge runs by, is only the
run, dataset, dates, hold kinds, a hashed server identifier, the keys'
fingerprints and each encrypted file's role, size and checksum.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import signal
import subprocess  # nosec B404 -- argv lists, shell=False
import threading
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Final

from . import backup_age
from . import dataset_backup as capture
from .backup_receiver import order_has_ended
from .errors import PreconditionFailed, StepFailed
from .spec import BackupDataset
from .toolchain import require_absolute_tool

LAST_ATTEMPT: Final = "last.attempt.json"

__all__ = ["LAST_ATTEMPT", "Offsite", "apply_retention", "offsite_for", "send_pending"]

RECEIPT_SUFFIX: Final = ".offsite.json"
MANIFEST_ROLE: Final = "manifest"
REFUSED_SUFFIX: Final = ".offsite.refused.json"
RESTORE_SETTING: Final = "_RESTORE"
AGE_HEADER: Final = b"age-encryption.org/v1\n"
FAR_SCHEMA: Final = "dotmac.foundation.backup-copy.v1"
#: The record sent for a run, kept to recognise it if its answer was lost.
SENT_SUFFIX: Final = ".offsite-record.json"
_CHUNK: Final = 1024 * 1024
_DAY: Final = 86400


def _end(process: subprocess.Popen[bytes]) -> None:
    """End a command and everything it started: each has its own group."""
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


@dataclass(frozen=True, slots=True)
class Offsite:
    argv: tuple[str, ...]
    #: `<environment>/<product>/<dataset>` at the far side.
    prefix: str
    timeout_seconds: int = 3600
    recipients: tuple[str, ...] = ()
    age: str = backup_age.AGE_BIN
    #: Why the declared keys cannot be used.
    fault: str = ""

    def encryption_ready(self) -> str:
        """The `age` to use, or why nothing may be copied."""
        if self.fault:
            raise PreconditionFailed(
                f"not copied: {self.fault}; nothing is ever sent unencrypted"
            )
        if not self.recipients:
            raise PreconditionFailed(
                "not copied: no offsite_recipients key is declared, and nothing "
                "is ever sent unencrypted"
            )
        return backup_age.require_age(self.age)

    @contextmanager
    def _piped(
        self,
        what: str,
        *programs: tuple[Sequence[str], dict[str, Any]],
    ) -> Iterator[tuple[subprocess.Popen[bytes], subprocess.Popen[bytes]]]:
        """Two programs, both killed on the time limit. On any other way out
        their pipes are closed first, so the far side sees the end and clears up
        what it received, and whatever still runs is then killed."""
        started: list[subprocess.Popen[bytes]] = []
        late = threading.Event()

        def stop() -> None:
            late.set()
            for process in started:
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)

        timer = threading.Timer(self.timeout_seconds, stop)
        try:
            for argv, streams in programs:
                started.append(
                    subprocess.Popen(  # noqa: S603  # nosec B603 -- argv, no shell
                        list(argv), start_new_session=True, **streams
                    )
                )
            timer.start()
            yield started[0], started[1]
        except (OSError, StepFailed) as error:
            if late.is_set():
                raise StepFailed("offsite", f"{what}: timed out") from None
            if isinstance(error, StepFailed):
                raise
            raise StepFailed(
                "offsite", f"{what}: {error.filename}: {error.strerror}"
            ) from None
        finally:
            timer.cancel()
            for process in started:
                for stream in (process.stdin, process.stdout):
                    if stream:
                        with suppress(OSError):
                            stream.close()
            for process in started:
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=30)
                _end(process)

    def put_encrypted(self, path: Path, name: str, log: IO[bytes]) -> tuple[int, str]:
        """Encrypt `path` into the upload. Returns the size and checksum of the
        encrypted file, confirmed by the far side."""
        age = self.encryption_ready()
        what = f"sending {name}"
        keys = [part for key in self.recipients for part in ("-r", key)]
        with open(path, "rb") as source:
            with self._piped(
                what,
                (
                    (age, *keys),
                    {"stdin": source, "stdout": subprocess.PIPE, "stderr": log},
                ),
                (
                    (*self.argv, "put-stream", f"{self.prefix}/{name}"),
                    {
                        "stdin": subprocess.PIPE,
                        "stdout": subprocess.PIPE,
                        "stderr": log,
                    },
                ),
            ) as (encrypt, send):
                assert encrypt.stdout and send.stdin and send.stdout  # nosec B101
                digest, size = hashlib.sha256(), 0
                block = encrypt.stdout.read(_CHUNK)
                if not block.startswith(AGE_HEADER):
                    if encrypt.wait() != 0:
                        raise StepFailed("offsite", f"{what}: encryption failed")
                    raise StepFailed(
                        "offsite",
                        f"{what}: {age} did not encrypt; nothing was sent",
                    )
                try:
                    while block:
                        digest.update(block)
                        size += len(block)
                        send.stdin.write(len(block).to_bytes(4, "big"))
                        send.stdin.write(block)
                        block = encrypt.stdout.read(_CHUNK)
                    # The closing line only after `age` says all went well.
                    if encrypt.wait() != 0:
                        raise StepFailed("offsite", f"{what}: encryption failed")
                    send.stdin.write(bytes(4))
                    send.stdin.write(f"{size} {digest.hexdigest()}\n".encode())
                    send.stdin.close()
                except BrokenPipeError:
                    raise StepFailed(
                        "offsite", f"{what}: the far side stopped"
                    ) from None
                answer = send.stdout.read()
                if send.wait() != 0:
                    raise StepFailed(
                        "offsite",
                        f"{what}: exit {send.returncode}",
                        exit_code=send.returncode,
                    )
        sha256 = digest.hexdigest()
        if answer.decode("ascii", "replace").strip() != f"stored {sha256}":
            raise StepFailed("offsite", f"{what}: not confirmed")
        return size, sha256

    def fetch_decrypted(
        self,
        name: str,
        target: Path,
        identity: Path,
        *,
        size: int,
        sha256: str,
        log: IO[bytes],
    ) -> None:
        """Fetch and decrypt as one stream, checking the encrypted bytes against
        the run's record."""
        age = backup_age.require_age(self.age)
        what = f"fetching {name}"
        with capture._private_file(target) as handle:
            with self._piped(
                what,
                (
                    (*self.argv, "get", f"{self.prefix}/{name}"),
                    {
                        "stdin": subprocess.DEVNULL,
                        "stdout": subprocess.PIPE,
                        "stderr": log,
                    },
                ),
                (
                    (age, "-d", "-i", str(identity)),
                    {
                        "stdin": subprocess.PIPE,
                        "stdout": handle,
                        "stderr": subprocess.DEVNULL,
                    },
                ),
            ) as (get, decrypt):
                assert get.stdout and decrypt.stdin  # nosec B101
                digest, taken = hashlib.sha256(), 0
                opened = True
                while block := get.stdout.read(_CHUNK):
                    digest.update(block)
                    taken += len(block)
                    if opened:
                        try:
                            decrypt.stdin.write(block)
                        except BrokenPipeError:
                            opened = False
                try:
                    decrypt.stdin.close()
                except BrokenPipeError:
                    opened = False
                if get.wait() != 0:
                    raise StepFailed("offsite", f"{what}: exit {get.returncode}")
                if taken != size or digest.hexdigest() != sha256:
                    raise StepFailed(
                        "offsite", f"{name} is not the file the run's record names"
                    )
                if decrypt.wait() != 0 or not opened:
                    raise StepFailed(
                        "offsite", f"{name} cannot be opened with this key"
                    )

    def _call(
        self,
        arguments: Sequence[str],
        *,
        what: str,
        log: IO[bytes],
        stdin: Path | None = None,
        stdout: IO[bytes] | None = None,
    ) -> bytes:
        source = open(stdin, "rb") if stdin else None
        try:
            process = subprocess.Popen(  # noqa: S603  # nosec B603 -- argv, no shell
                [*self.argv, *arguments],
                stdin=source or subprocess.DEVNULL,
                stdout=stdout or subprocess.PIPE,
                stderr=log,
                start_new_session=True,
            )
            try:
                answer, _ = process.communicate(timeout=self.timeout_seconds)
            finally:
                _end(process)
        except subprocess.TimeoutExpired:
            raise StepFailed("offsite", f"{what}: timed out") from None
        except OSError as error:
            raise StepFailed(
                "offsite", f"{what}: {error.filename}: {error.strerror}"
            ) from None
        finally:
            if source:
                source.close()
        if process.returncode != 0:
            raise StepFailed(
                "offsite",
                f"{what}: exit {process.returncode}",
                exit_code=process.returncode,
            )
        return answer or b""

    def put(self, path: Path, name: str, log: IO[bytes]) -> None:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while block := handle.read(1024 * 1024):
                digest.update(block)
        sha256 = digest.hexdigest()
        answer = self._call(
            ["put", f"{self.prefix}/{name}", str(path.stat().st_size), sha256],
            what=f"sending {name}",
            log=log,
            stdin=path,
        )
        # Success needs the far side's own checksum, not only an exit code.
        if answer.decode("ascii", "replace").strip() != f"stored {sha256}":
            raise StepFailed("offsite", f"sending {name}: not confirmed")

    def listing(self, log: IO[bytes]) -> tuple[float, dict[str, dict[str, Any]]]:
        now, files, _ = self.survey(log)
        return now, files

    def survey(self, log: IO[bytes]) -> tuple[float, dict[str, dict[str, Any]], int]:
        """The far clock, its files and its free bytes."""
        answer = self._call(
            ["list", self.prefix], what="listing the second place", log=log
        )
        try:
            data = json.loads(answer)
            return float(data["now"]), dict(data["files"]), int(data["free_bytes"])
        except (ValueError, KeyError, TypeError):
            raise StepFailed("offsite", "the listing cannot be read") from None

    def read(self, name: str, log: IO[bytes]) -> bytes:
        return self._call(
            ["get", f"{self.prefix}/{name}"], what=f"reading {name}", log=log
        )


def offsite_for(
    dataset: BackupDataset,
    *,
    product: str,
    environment: str,
    environ: Mapping[str, str] | None = None,
    timeout_seconds: int = 3600,
    restore: bool = False,
    age: str = backup_age.AGE_BIN,
) -> Offsite | None:
    """None when the dataset declares no second place. A declared one that is
    not configured is a failure, never a quiet local-only backup."""
    if not dataset.offsite:
        return None
    values = os.environ if environ is None else environ
    setting = dataset.offsite + (RESTORE_SETTING if restore else "")
    argv = shlex.split(values.get(setting, ""))
    if not argv:
        raise PreconditionFailed(
            f"dataset {dataset.code!r} declares offsite = {dataset.offsite!r} and "
            f"the setting {setting} is empty"
        )
    require_absolute_tool(argv[0], what=setting)
    prefix = f"{environment}/{product}/{dataset.code}"
    recipients = dataset.offsite_recipients or ()
    return Offsite(
        tuple(argv),
        prefix,
        timeout_seconds,
        recipients,
        age,
        dataset.offsite_recipients_fault or "",
    )


def _receipt(manifest_path: Path) -> Path:
    stem = manifest_path.name.removesuffix(capture.MANIFEST_SUFFIX)
    return manifest_path.parent / f"{stem}{RECEIPT_SUFFIX}"


def _rehearsed(manifest_path: Path) -> str:
    stem = manifest_path.name.removesuffix(capture.MANIFEST_SUFFIX)
    try:
        record = manifest_path.parent / f"{stem}.rehearsal.json"
        return str(json.loads(record.read_text("utf-8"))["outcome"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _send_run(
    folder: Path,
    offsite: Offsite,
    manifest_path: Path,
    manifest: Mapping[str, Any],
    log: IO[bytes],
) -> dict[str, Any]:
    """Send one run encrypted; what is written into its receipt."""
    offsite.encryption_ready()
    stem = manifest_path.name.removesuffix(capture.MANIFEST_SUFFIX)
    sent = folder / f"{stem}{SENT_SUFFIX}"
    if sent.exists():
        # Sent before and the answer lost: the far side's own checksum decides.
        _, files = offsite.listing(log)
        there = (files.get(manifest_path.name) or {}).get("record") or {}
        if there.get("sha256") == hashlib.sha256(sent.read_bytes()).hexdigest():
            return _receipt_facts(sent)
        sent.unlink()
    if capture.verify_run(manifest_path):
        raise StepFailed("offsite", "it is damaged here")
    # A name of this attempt: an earlier attempt's files are never replaced.
    attempt = uuid.uuid4().hex[:8]
    # The run's own manifest goes last, encrypted like the data: table names,
    # row counts and role names are in it.
    plain = [(e["role"], e["file"]) for e in manifest["artifacts"]]
    plain.append((MANIFEST_ROLE, manifest_path.name))
    artifacts = []
    for role, name in plain:
        far = f"{stem}.{attempt}.{name.removeprefix(f'{stem}.')}.age"
        size, sha256 = offsite.put_encrypted(folder / name, far, log)
        artifacts.append({"role": role, "file": far, "bytes": size, "digest": sha256})
    # Only what the second place and a choice of run need without a key.
    record = {
        "schema": FAR_SCHEMA,
        "dataset": manifest["dataset"],
        "run": stem,
        "sequence": manifest["sequence"],
        "created_at_epoch": manifest["created_at_epoch"],
        # Which server it was, comparable but not named.
        "system_identifier": hashlib.sha256(
            str(manifest["system_identifier"]).encode()
        ).hexdigest(),
        # The kind of each hold, without the table or database it names.
        "holds": sorted({hold.split(":", 1)[0] for hold in manifest["holds"]}),
        "checksum": "sha256",
        "artifacts": artifacts,
        "encryption": {
            "scheme": "age",
            "recipients": sorted(map(backup_age.fingerprint, offsite.recipients)),
        },
    }
    with capture._private_file(sent) as handle:
        handle.write(json.dumps(record, indent=2).encode())
    offsite.put(sent, manifest_path.name, log)
    return _receipt_facts(sent)


def _receipt_facts(sent: Path) -> dict[str, Any]:
    data = sent.read_bytes()
    record = json.loads(data)
    return {
        "manifest_sha256": hashlib.sha256(data).hexdigest(),
        "recipients": record["encryption"]["recipients"],
        "files": [
            {key: entry[key] for key in ("file", "bytes", "digest")}
            for entry in record["artifacts"]
        ],
    }


def send_pending(
    folder: Path, offsite: Offsite, *, clock: Any = time.time
) -> list[str]:
    """Every complete local run not yet confirmed there, oldest first, the
    manifest of each last. A run that will not go is noted and the next ones are
    still sent; then this fails, naming it. Call it inside the dataset's lock."""
    sent: list[str] = []
    refused: dict[str, str] = {}
    for manifest_path, manifest in capture.manifests(folder):
        receipt = _receipt(manifest_path)
        if receipt.exists():
            continue
        stem = manifest_path.name.removesuffix(capture.MANIFEST_SUFFIX)
        note = folder / f"{stem}{REFUSED_SUFFIX}"
        note.unlink(missing_ok=True)
        log_path = folder / f"{stem}.offsite.log"
        log_path.unlink(missing_ok=True)
        try:
            with capture._private_file(log_path) as log:
                facts = _send_run(folder, offsite, manifest_path, manifest, log)
        except (StepFailed, PreconditionFailed) as error:
            refused[stem] = str(error)
            with capture._private_file(note) as handle:
                handle.write(json.dumps({"why": str(error)}).encode())
            continue
        with capture._private_file(receipt) as handle:
            document = {"confirmed_at_epoch": int(clock()), **facts}
            handle.write(json.dumps(document).encode())
        sent.append(stem)
    if refused:
        raise StepFailed(
            "offsite",
            "not sent: "
            + "; ".join(f"{stem} ({why})" for stem, why in refused.items())
            + (f"; sent: {sent}" if sent else ""),
        )
    return sent


def _order_ended(folder: Path, not_after: int | None, now: float) -> bool:
    """Whether the signed order behind this dataset has run out: by the order in
    hand, or else by what the last backup run recorded. A record that cannot be
    read counts as run out."""
    if not_after is None:
        try:
            record = json.loads((folder / LAST_ATTEMPT).read_bytes())
            found = record.get("order_not_after")
            not_after = None if found is None else int(found)
        except FileNotFoundError:
            return False
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            return True
    made = [float(run["created_at_epoch"]) for _, run in capture.manifests(folder)]
    return order_has_ended(not_after, now, made)


def apply_retention(
    folder: Path,
    dataset: BackupDataset,
    *,
    needs_offsite: bool,
    order_not_after: int | None = None,
    clock: Any = time.time,
) -> list[str]:
    """Remove old LOCAL runs. Call it inside the dataset's lock, after a run.
    The newest rehearsed, restorable run is always kept, and so is every run a
    deploy, restore or go-back still needs (`dataset_backup.keep_run`).

    A run goes only when it is beyond both `keep_last` and `retention_days`, and
    the newest run is intact here, confirmed at the second place (when there is
    one), not held, and from the same database server. Without `keep_last`,
    nothing is removed, and nothing once the signed order has run out.
    """
    if _order_ended(folder, order_not_after, clock()):
        return []
    runs = capture.manifests(folder)
    if not runs or dataset.keep_last is None:
        return []
    newest_path, newest = runs[-1]
    if (
        newest["holds"]
        or capture.unreadable_manifests(folder)
        or capture.verify_run(newest_path)
        or (needs_offsite and not _receipt(newest_path).exists())
    ):
        return []
    horizon = clock() - dataset.retention_days * _DAY
    restorable = next(
        (path for path, _ in reversed(runs) if _rehearsed(path) == "restorable"), None
    )
    removed = []
    for path, manifest in runs[: -dataset.keep_last]:
        if (
            path == restorable
            or capture.run_needed(path, clock())
            or manifest["created_at_epoch"] >= horizon
            or manifest["system_identifier"] != newest["system_identifier"]
            or (needs_offsite and not _receipt(path).exists())
        ):
            continue
        stem = path.name.removesuffix(capture.MANIFEST_SUFFIX)
        # The manifest first: a half-removed run never looks complete.
        path.unlink()
        for leftover in folder.glob(f"{stem}.*"):
            leftover.unlink()
        removed.append(stem)
    return removed
