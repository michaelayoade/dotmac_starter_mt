"""Client-mode backup capture for `ComposeHostEffects` (Foundation 0.4.0a2).

Opt-in, via `[backup.datasets.capture] mode = "client"`. A descriptor without
that table never reaches this module: `ComposeHostEffects` branches on
`dataset.capture is None` first, so service-mode capture is byte-identical to
before.

Why a client container
----------------------
Service mode execs `pg_dump` inside a compose service called `db`. A product
whose database is a shared server outside its compose project has no such
service, and its `[database]` contract forbids the `--no-owner` /
`--no-privileges` arguments service mode defaults to. Client mode instead runs a
short-lived, digest-pinned `pg_dump` container on one of the product's INTERNAL
networks, connecting with the dataset's own DSN material.

What never happens
------------------
* The DSN is never placed in argv, an exception, a log, a receipt or a `repr`.
  It is parsed here into `PG*` variables that exist only in the docker CLI's
  environment; the container is started with `-e NAME` (name only), so docker
  copies the value from the CLI's environment into the container's.
* No owner or ACL data is stripped. `refuse_identity_stripping` is applied to
  the dump arguments, which carry only `--no-password`.
* `age` is NOT in `toolchain.DEFAULT_TOOLS`. It is resolved here, lazily, and
  only for a plan that declares `encryption = "age"` in client mode, so a host
  without `age` still builds an effects object and deploys everything else.

Decryptability
--------------
`verify_age_backup` can check size, a full ciphertext re-hash and the age header
(version line, one X25519 stanza per recipient, the MAC line). It cannot
decompress without the identity, which is held offline. That a backup can be
decrypted and restored is proven only by a restore rehearsal and by
`restore_proof_max_age_days`, never by this check.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import stat
import subprocess  # nosec B404 -- argv lists, shell=False
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Final

from ..engine.run import BackupResult, CommandResult
from ..errors import PreconditionFailed, StepFailed
from ..recovery import refuse_identity_stripping
from ..spec import BackupDataset
from ..toolchain import resolve_tool

__all__ = [
    "AGE_BIN",
    "AGE_SUFFIX",
    "ClientPreflight",
    "RECIPIENTS_REQUIRED_UID",
    "build_client_argv",
    "capture_client_backup",
    "client_preflight",
    "client_network_name",
    "NETWORK_REFUSAL",
    "pg_env_from_dsn",
    "read_recipients",
    "verify_age_backup",
]

#: The pinned host `age` binary. Resolved lazily by `client_preflight`.
AGE_BIN: Final = "/usr/bin/age"
#: Output suffix of an age-encrypted capture; also how `verify_backup` knows.
AGE_SUFFIX: Final = ".sql.gz.age"
PLAIN_SUFFIX: Final = ".sql.gz"
#: The recipients file must be owned by this uid (root on a real host).
RECIPIENTS_REQUIRED_UID: Final = 0

_RECIPIENT = re.compile(r"^age1[02-9ac-hj-np-z]{58}$")
_RECIPIENTS_MAX_BYTES = 64 * 1024
_HEADER_MAX_BYTES = 64 * 1024
_AGE_VERSION_LINE = b"age-encryption.org/v1"
_SSLMODES = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)
#: Stable code for a capture network that is absent or not internal.
NETWORK_REFUSAL: Final = "backup.capture.network_not_internal"
_PG_APPNAME = "dotmac-foundation-backup"
_CLEANUP_TIMEOUT_SECONDS = 30
_INSPECT_TIMEOUT_SECONDS = 30

Runner = Callable[..., CommandResult]
PopenFactory = Callable[
    [Sequence[str], "Mapping[str, str] | None"], "subprocess.Popen[bytes]"
]
AgePopen = Callable[[Sequence[str]], "subprocess.Popen[bytes]"]


def _default_age_popen(argv: Sequence[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(  # nosec B603  # noqa: S603 - argv list, shell=False
        list(argv),
        shell=False,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
    )


# ── the DSN: parsed, never echoed ───────────────────────────────────────────


def pg_env_from_dsn(dsn: str) -> dict[str, str]:
    """`PG*` variables from a `postgresql://` URL. Every refusal is value-free.

    Refused: any other scheme, a socket-path host, a missing user, password or
    database, any query key other than `sslmode`, and control characters. The
    messages name the rule, never the value, because the value is the secret.
    """
    if not dsn or not dsn.strip():
        raise PreconditionFailed("the backup DSN material has no value")
    try:
        parts = urllib.parse.urlsplit(dsn.strip())
        host = parts.hostname or ""
        port = parts.port
        query = urllib.parse.parse_qsl(
            parts.query, keep_blank_values=True, strict_parsing=bool(parts.query)
        )
    except ValueError:
        raise PreconditionFailed("the backup DSN is not a valid URL") from None
    if parts.scheme not in ("postgresql", "postgres"):
        raise PreconditionFailed("the backup DSN scheme must be postgresql")
    host = urllib.parse.unquote(host)
    user = urllib.parse.unquote(parts.username or "")
    password = urllib.parse.unquote(parts.password or "")
    database = urllib.parse.unquote(parts.path[1:] if parts.path else "")
    if not host or host.startswith("/"):
        raise PreconditionFailed(
            "the backup DSN must name a network host, not a socket path"
        )
    if not user or not password or not database:
        raise PreconditionFailed(
            "the backup DSN needs a user, a password and a database"
        )
    if "/" in database:
        raise PreconditionFailed("the backup DSN database name is not a single name")
    sslmode = ""
    for key, value in query:
        if key != "sslmode":
            raise PreconditionFailed(
                "the backup DSN carries a query parameter other than sslmode"
            )
        if value not in _SSLMODES:
            raise PreconditionFailed("the backup DSN sslmode is not recognised")
        sslmode = value
    env = {
        "PGHOST": host,
        "PGPORT": str(port if port is not None else 5432),
        "PGDATABASE": database,
        "PGUSER": user,
        "PGPASSWORD": password,
        "PGAPPNAME": _PG_APPNAME,
    }
    if sslmode:
        env["PGSSLMODE"] = sslmode
    for value in env.values():
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
            raise PreconditionFailed(
                "the backup DSN contains a control character after decoding"
            )
    return env


def _redact(text: str, pg_env: Mapping[str, str]) -> str:
    """Remove every DSN-derived value (raw and URL-quoted) from child output."""
    for name in ("PGPASSWORD", "PGUSER", "PGHOST", "PGDATABASE"):
        value = pg_env.get(name, "")
        if not value:
            continue
        for form in {value, urllib.parse.quote(value, safe="")}:
            text = text.replace(form, f"<{name}>")
    return text[:500]


# ── recipients: public keys only, root-owned ────────────────────────────────


def read_recipients(
    path_value: str, *, required_uid: int | None = None
) -> tuple[str, ...]:
    """The recipients in a root-owned file, or a refusal. Never echoes a line.

    The file is opened without following a symlink and checked through the open
    descriptor, so the file that was checked is the file that was read. Any
    `AGE-SECRET-KEY-` line is refused outright: a private key has no business
    on a host that only ever encrypts.
    """
    if required_uid is None:
        required_uid = RECIPIENTS_REQUIRED_UID
    if not path_value or not path_value.startswith("/"):
        raise PreconditionFailed("the age recipients path must be absolute")
    if ".." in PurePosixPath(path_value).parts:
        raise PreconditionFailed("the age recipients path must not traverse")
    try:
        fd = os.open(path_value, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise PreconditionFailed(
            f"the age recipients file cannot be opened without following a "
            f"symlink ({type(exc).__name__})"
        ) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise PreconditionFailed("the age recipients file is not a regular file")
        if info.st_uid != required_uid:
            raise PreconditionFailed("the age recipients file is not root-owned")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PreconditionFailed(
                "the age recipients file is writable by group or other"
            )
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(_RECIPIENTS_MAX_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > _RECIPIENTS_MAX_BYTES:
        raise PreconditionFailed("the age recipients file is implausibly large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise PreconditionFailed("the age recipients file is not text") from None
    recipients: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "AGE-SECRET-KEY-" in stripped.upper():
            raise PreconditionFailed(
                "the age recipients file contains a secret key; refusing to "
                "proceed on a host that holds a decryption identity"
            )
        if not _RECIPIENT.match(stripped):
            raise PreconditionFailed(
                "the age recipients file has a line that is neither a comment "
                "nor an X25519 recipient"
            )
        recipients.append(stripped)
    if not recipients:
        raise PreconditionFailed("the age recipients file names no recipient")
    if len(set(recipients)) != len(recipients):
        raise PreconditionFailed("the age recipients file repeats a recipient")
    return tuple(recipients)


# ── argv ────────────────────────────────────────────────────────────────────


def _container_name(product: str, dataset: str) -> str:
    return f"foundation-backup-{product}-{dataset}-{uuid.uuid4().hex[:12]}"


def client_network_name(product: str, network: str) -> str:
    """The Docker network name Compose gives a declared network."""
    return f"{product.lower()}_{network}"


def build_client_argv(
    *, product: str, dataset: BackupDataset, docker_bin: str
) -> list[str]:
    """The `docker run` argv for the pg_dump client. Names only, no values."""
    capture = dataset.capture
    if capture is None:
        raise PreconditionFailed("the dataset declares no client capture")
    pg_dump_args = ("--no-password",)
    refuse_identity_stripping(pg_dump_args, where=f"backup dataset {dataset.code!r}")
    return [
        docker_bin,
        "run",
        "--rm",
        "--pull",
        "never",
        "--name",
        _container_name(product, dataset.code),
        "--label",
        f"dotmac.foundation.backup={product}/{dataset.code}",
        "--network",
        client_network_name(product, capture.network),
        "--read-only",
        "--tmpfs",
        "/tmp",  # nosec B108 -- the container's own tmpfs mount  # noqa: S108
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "65534:65534",
        "--pids-limit",
        "64",
        "--memory",
        "1g",
        "--cpus",
        "1",
        "-e",
        "PGHOST",
        "-e",
        "PGPORT",
        "-e",
        "PGDATABASE",
        "-e",
        "PGUSER",
        "-e",
        "PGPASSWORD",
        "-e",
        "PGSSLMODE",
        "-e",
        "PGAPPNAME",
        "--entrypoint",
        "pg_dump",
        capture.image,
        *pg_dump_args,
    ]


# ── admission preflight: read-only ──────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ClientPreflight:
    age_bin: str
    recipients_path: str
    recipients: tuple[str, ...]


def client_preflight(
    *,
    product: str,
    dataset: BackupDataset,
    docker_bin: str,
    runner: Runner,
    env: Mapping[str, str],
    age_bin: str | None = None,
    required_uid: int | None = None,
) -> ClientPreflight:
    """Read-only checks so a bad host never spends a dispatch.

    The image is present locally by exactly the pinned digest; for age, the
    recipients file is acceptable and the pinned `age` binary resolves.
    """
    capture = dataset.capture
    if capture is None:
        raise PreconditionFailed("the dataset declares no client capture")
    digest = capture.image.split("@", 1)[1]
    inspected = runner(
        [
            docker_bin,
            "image",
            "inspect",
            "--format",
            "{{range .RepoDigests}}{{println .}}{{end}}",
            capture.image,
        ],
        timeout=_INSPECT_TIMEOUT_SECONDS,
        env=None,
        capture=True,
    )
    held = [line.strip() for line in inspected.stdout.splitlines() if line.strip()]
    if not inspected.ok or not any(line.endswith("@" + digest) for line in held):
        raise PreconditionFailed(
            "the pinned pg_dump client image is not present locally by its "
            "declared digest; load it by digest before deploying"
        )
    network = client_network_name(product, capture.network)
    net = runner(
        [docker_bin, "network", "inspect", "--format", "{{.Internal}}", network],
        timeout=_INSPECT_TIMEOUT_SECONDS,
        env=None,
        capture=True,
    )
    if not net.ok or net.stdout.strip() != "true":
        raise PreconditionFailed(
            f"the capture network {network!r} must exist and be internal "
            "(`docker network create --internal`); the backup credential "
            "never travels on a routable network",
            code=NETWORK_REFUSAL,
        )
    # Pure: validates the DSN so a malformed one never spends a dispatch. The
    # result is discarded and every refusal message is value-free.
    pg_env_from_dsn(env.get(dataset.material, ""))
    if dataset.encryption != "age":
        return ClientPreflight("", "", ())
    path_value = env.get(capture.recipients_material, "")
    recipients = read_recipients(path_value, required_uid=required_uid)
    resolved = resolve_tool(age_bin or AGE_BIN, what="age")
    return ClientPreflight(resolved, path_value, recipients)


# ── capture ─────────────────────────────────────────────────────────────────


class _Tee:
    """`write`-only file object hashing exactly what it writes (ciphertext)."""

    __slots__ = ("_fh", "_hasher", "size")

    def __init__(self, fh: IO[bytes], hasher: hashlib._Hash) -> None:
        self._fh = fh
        self._hasher = hasher
        self.size = 0

    def write(self, data: bytes) -> int:
        self._hasher.update(data)
        self.size += len(data)
        return self._fh.write(data)

    def flush(self) -> None:
        self._fh.flush()


class _CountingSink:
    """Counts the uncompressed bytes that reach gzip, so an empty dump fails."""

    __slots__ = ("plain",)

    def __init__(self) -> None:
        self.plain = 0


def _pump(source: IO[bytes], sink: _Tee, errors: list[Exception], chunk: int) -> None:
    try:
        read = getattr(source, "read1", source.read)
        while True:
            block = read(chunk)
            if not block:
                return
            sink.write(block)
    except Exception as exc:  # surfaced by the caller
        errors.append(exc)


def _stderr_text(proc: object, pg_env: Mapping[str, str]) -> str:
    stream = getattr(proc, "stderr", None)
    if stream is None:
        return ""
    try:
        return _redact(stream.read().decode("utf-8", "replace").strip(), pg_env)
    except (OSError, ValueError):
        return ""


def capture_client_backup(
    *,
    product: str,
    dataset: BackupDataset,
    argv: Sequence[str],
    base_env: Mapping[str, str],
    docker_bin: str,
    runner: Runner,
    popen_factory: PopenFactory,
    backup_dir: Path,
    chunk_bytes: int,
    clock: Callable[[], float],
    timeout_seconds: int,
    preflight: ClientPreflight,
    age_popen: AgePopen = _default_age_popen,
) -> BackupResult:
    """Stream `pg_dump` -> gzip -> (age) -> a 0600 file in a 0700 directory."""
    capture = dataset.capture
    if capture is None:
        raise StepFailed("backup", "the dataset declares no client capture")
    container = argv[list(argv).index("--name") + 1]
    pg_env = pg_env_from_dsn(base_env.get(dataset.material, ""))
    child_env = {
        key: value
        for key, value in base_env.items()
        if key not in (dataset.material, capture.recipients_material)
    }
    child_env.update(pg_env)
    use_age = dataset.encryption == "age"
    try:
        hasher = hashlib.new(dataset.checksum)
    except ValueError as exc:
        raise StepFailed(
            "backup", f"unknown checksum algorithm {dataset.checksum!r}"
        ) from exc

    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(backup_dir, 0o700)
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime(clock()))
    suffix = AGE_SUFFIX if use_age else PLAIN_SUFFIX
    out_path = backup_dir / f"{product}_{dataset.code}_{stamp}{suffix}"
    tmp_path = out_path.with_name(out_path.name + ".part")
    deadline = clock() + timeout_seconds

    proc: subprocess.Popen[bytes] | None = None
    age_proc: subprocess.Popen[bytes] | None = None
    timed_out = threading.Event()

    def _kill_all() -> None:
        for child in (proc, age_proc):
            if child is not None:
                try:
                    child.kill()
                except Exception:  # nosec B110 -- best effort  # noqa: S110
                    pass

    def _on_timeout() -> None:
        timed_out.set()
        _kill_all()
        _remove_container()

    def _remove_container() -> None:
        try:
            runner(
                [docker_bin, "rm", "-f", container],
                timeout=_CLEANUP_TIMEOUT_SECONDS,
                env=None,
                capture=True,
            )
        except Exception:  # nosec B110 -- best effort; the label finds leftovers  # noqa: S110
            pass

    watchdog = threading.Timer(max(1.0, float(timeout_seconds)), _on_timeout)
    watchdog.daemon = True
    plain = _CountingSink()
    try:
        fd = os.open(
            tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600
        )
        with os.fdopen(fd, "wb") as raw:
            tee = _Tee(raw, hasher)
            watchdog.start()
            proc = popen_factory(argv, child_env)
            if proc.stdout is None:
                raise StepFailed("backup", "the dump process exposed no stdout to read")
            pump: threading.Thread | None = None
            pump_errors: list[Exception] = []
            sink: IO[bytes] | _Tee
            if use_age:
                age_proc = age_popen(
                    [preflight.age_bin, "-R", preflight.recipients_path]
                )
                if age_proc.stdin is None or age_proc.stdout is None:
                    raise StepFailed("backup", "the age process exposed no pipes")
                sink = age_proc.stdin
                pump = threading.Thread(
                    target=_pump,
                    args=(age_proc.stdout, tee, pump_errors, 65536),
                    daemon=True,
                )
                pump.start()
            else:
                sink = tee
            try:
                with gzip.GzipFile(fileobj=sink, mode="wb") as gz:
                    while True:
                        chunk = proc.stdout.read(chunk_bytes)
                        if not chunk:
                            break
                        plain.plain += len(chunk)
                        gz.write(chunk)
                        if clock() > deadline or timed_out.is_set():
                            _kill_all()
                            raise StepFailed(
                                "backup",
                                f"the client capture exceeded {timeout_seconds}s "
                                "and was killed",
                            )
                if age_proc is not None and age_proc.stdin is not None:
                    age_proc.stdin.close()
            except BrokenPipeError:
                raise StepFailed(
                    "backup",
                    "the age process closed its input early: "
                    + _stderr_text(age_proc, pg_env),
                ) from None
            if pump is not None:
                pump.join(timeout=max(0.1, deadline - clock()))
                if pump.is_alive():
                    raise StepFailed("backup", "the age output did not finish in time")
                if pump_errors:
                    raise StepFailed("backup", "reading the age output failed")
            remaining = max(0.1, deadline - clock())
            try:
                proc.wait(timeout=remaining)
                if age_proc is not None:
                    age_proc.wait(timeout=max(0.1, deadline - clock()))
            except subprocess.TimeoutExpired:
                _kill_all()
                raise StepFailed(
                    "backup",
                    f"the client capture did not exit within {timeout_seconds}s",
                ) from None
            if timed_out.is_set():
                raise StepFailed(
                    "backup",
                    f"the client capture exceeded {timeout_seconds}s and was killed",
                )
            if proc.returncode != 0:
                raise StepFailed(
                    "backup",
                    f"the pg_dump client exited {proc.returncode}: "
                    + _stderr_text(proc, pg_env),
                )
            if age_proc is not None and age_proc.returncode != 0:
                raise StepFailed(
                    "backup",
                    f"age exited {age_proc.returncode}: "
                    + _stderr_text(age_proc, pg_env),
                )
            if plain.plain <= 0 or tee.size <= 0:
                raise StepFailed(
                    "backup", f"backup of {dataset.code!r} produced an empty archive"
                )
            size = tee.size
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(tmp_path, out_path)
    except BaseException:
        _kill_all()
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        watchdog.cancel()
        _remove_container()
    return BackupResult(
        dataset.code, str(out_path), size, hasher.hexdigest(), dataset.checksum
    )


# ── verification of an age artefact ─────────────────────────────────────────


def _header_ok(path: Path, recipient_count: int) -> bool:
    """age v1 header: version line, one X25519 stanza per recipient, MAC line.

    age adds random "grease" stanzas, so only X25519 stanzas are counted.
    """
    try:
        with open(path, "rb") as handle:
            first = handle.readline(256)
            if first.rstrip(b"\n") != _AGE_VERSION_LINE:
                return False
            consumed = len(first)
            x25519 = 0
            while consumed < _HEADER_MAX_BYTES:
                line = handle.readline(4096)
                if not line:
                    return False
                consumed += len(line)
                if line.startswith(b"--- "):
                    return x25519 == recipient_count
                if line.startswith(b"-> "):
                    fields = line[3:].split()
                    if fields and fields[0] == b"X25519":
                        x25519 += 1
    except OSError:
        return False
    return False


def verify_age_backup(
    result: BackupResult,
    *,
    recipient_count: int,
    chunk_bytes: int,
) -> bool:
    """Size, a full ciphertext re-hash and the age header. NOT decryptability."""
    path = Path(result.path)
    try:
        if path.stat().st_size != result.size_bytes:
            return False
        hasher = hashlib.new(result.checksum_algorithm)
        with open(path, "rb") as handle:
            while True:
                block = handle.read(chunk_bytes)
                if not block:
                    break
                hasher.update(block)
    except (OSError, ValueError):
        return False
    if hasher.hexdigest() != result.checksum:
        return False
    return _header_ok(path, recipient_count)
