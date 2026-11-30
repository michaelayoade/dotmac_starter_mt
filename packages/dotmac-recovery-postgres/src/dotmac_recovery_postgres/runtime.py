"""Process plumbing: running a command in a container, streaming bytes through it.

Plaintext never lands on disk. A dump is a pipe: `pg_dump` -> (hash + count) ->
`age`, and a restore is `age -d` -> (hash) -> `pg_restore`. This module owns the
small amount of threading that makes that safe from pipe deadlock, and the
stderr scrub that keeps row data out of every message this package produces.
"""

from __future__ import annotations

import hashlib
import re
import subprocess  # nosec B404 -- argv lists, shell=False
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import IO, Any, Final, Protocol

from . import errors

__all__ = [
    "CHUNK",
    "ContainerExec",
    "DockerExec",
    "Drain",
    "PsqlSession",
    "StreamResult",
    "pump",
    "scrub_stderr",
]

CHUNK: Final = 1024 * 1024

_QUOTED = re.compile(r"""("[^"]*"|'[^']*'|\([^)]*\))""")
_KEEP = re.compile(
    r"^(?:psql: |pg_restore: |pg_dump: |pg_dumpall: )?(ERROR|FATAL|error)\b"
)
_SQLSTATE = re.compile(r"\b(?:SQLSTATE|sqlstate)[ :=]*([0-9A-Z]{5})\b")


def scrub_stderr(text: str, *, limit: int = 600) -> str:
    """Keep the first line of each error and any SQLSTATE; drop everything else.

    `CONTEXT:`, `DETAIL:`, `QUERY:`, `STATEMENT:` and `Command was:` lines can
    carry row data (a failed `COPY` prints the offending line). Of the lines
    kept, every quoted or parenthesised span is masked, because an
    `invalid input syntax ... "<value>"` message embeds the value itself.
    """
    kept: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        state = _SQLSTATE.search(line)
        if state:
            kept.append(f"SQLSTATE {state.group(1)}")
        if _KEEP.match(line):
            kept.append(_QUOTED.sub("<masked>", line)[:200])
    return "\n".join(kept)[:limit]


class Drain(threading.Thread):
    """Read a pipe to EOF on a thread so the child can never block on it."""

    def __init__(self, stream: IO[bytes], *, limit: int = 1_000_000) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self._chunks: list[bytes] = []
        self._size = 0
        self.start()

    def run(self) -> None:
        while True:
            data = self._stream.read(65536)
            if not data:
                return
            if self._size < self._limit:
                self._chunks.append(data)
                self._size += len(data)

    def text(self) -> str:
        self.join(timeout=10)
        return b"".join(self._chunks).decode("utf-8", errors="replace")


class ContainerExec(Protocol):
    """Run one command inside one container, with pipes."""

    def popen(
        self,
        container: str,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdin: int | IO[bytes] | None = None,
    ) -> subprocess.Popen[bytes]: ...


class DockerExec:
    """`docker exec -i` over the docker CLI. Argv list, shell never involved."""

    def __init__(self, docker_binary: str) -> None:
        self._docker = docker_binary

    def popen(
        self,
        container: str,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdin: int | IO[bytes] | None = subprocess.PIPE,
    ) -> subprocess.Popen[bytes]:
        command = [self._docker, "exec", "-i"]
        for key, value in (env or {}).items():
            command += ["-e", f"{key}={value}"]
        command += [container, *argv]
        return subprocess.Popen(  # noqa: S603  # nosec B603 -- argv list, shell=False
            command,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )


class StreamResult:
    """What a pump saw: digest and size of the plaintext, and both exit codes."""

    __slots__ = ("producer_status", "consumer_status", "sha256", "size", "stderr")

    def __init__(self) -> None:
        self.producer_status = 0
        self.consumer_status = 0
        self.sha256 = ""
        self.size = 0
        self.stderr = ""


def pump(
    producer: subprocess.Popen[bytes],
    consumer: subprocess.Popen[bytes],
    *,
    on_chunk: Callable[[bytes], None] | None = None,
) -> StreamResult:
    """Copy producer.stdout into consumer.stdin, hashing the plaintext as it goes.

    Both processes' stderr are drained on threads; neither can block the other.
    The consumer's stdin is always closed, so a consumer waiting for EOF ends.
    """
    assert producer.stdout is not None and consumer.stdin is not None  # nosec B101
    drains = []
    for process in (producer, consumer):
        if process.stderr is not None:
            drains.append(Drain(process.stderr))
    consumer_out = Drain(consumer.stdout) if consumer.stdout is not None else None
    digest = hashlib.sha256()
    size = 0
    try:
        while True:
            chunk = producer.stdout.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            if on_chunk is not None:
                on_chunk(chunk)
            try:
                consumer.stdin.write(chunk)
            except BrokenPipeError:
                break
    finally:
        try:
            consumer.stdin.close()
        except BrokenPipeError:  # pragma: no cover - consumer already gone
            pass
    result = StreamResult()
    result.producer_status = producer.wait()
    result.consumer_status = consumer.wait()
    result.sha256 = digest.hexdigest()
    result.size = size
    result.stderr = "\n".join(drain.text() for drain in drains)
    if consumer_out is not None:
        consumer_out.text()
    return result


class PsqlSession:
    """One long-lived `psql` over stdin, framed by sentinels.

    A snapshot-consistent capture needs ONE session that holds a transaction
    open (so the exported snapshot stays valid) while other processes read at
    that snapshot, so a fire-and-forget `psql -c` cannot be used. Every answer is
    one line of jsonb text or a scalar; `\\echo` flushes, so a sentinel line marks
    the end of each answer.
    """

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise errors.refuse(errors.SQL_FAILED, "psql session has no pipes")
        self._process = process
        self._stderr = Drain(process.stderr)
        self._counter = 0

    def query(self, sql: str) -> str:
        self._counter += 1
        sentinel = f"__RB_END_{self._counter}_{id(self)}__"
        script = f"{sql.rstrip()}\n\\echo {sentinel}\n"
        stdin = self._process.stdin
        stdout = self._process.stdout
        assert stdin is not None and stdout is not None  # nosec B101
        try:
            stdin.write(script.encode("utf-8"))
            stdin.flush()
        except BrokenPipeError as exc:
            raise self._failure() from exc
        lines: list[str] = []
        while True:
            raw = stdout.readline()
            if not raw:
                raise self._failure()
            line = raw.decode("utf-8", errors="replace").rstrip("\n")
            if line == sentinel:
                return "\n".join(lines)
            lines.append(line)

    def _failure(self) -> errors.RecoveryRefused:
        self._process.poll()
        return errors.refuse(
            errors.SQL_FAILED,
            "a psql session ended before answering: "
            + scrub_stderr(self._stderr.text()),
        )

    def close(self) -> int:
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except BrokenPipeError:  # pragma: no cover
            pass
        return self._process.wait()

    def __enter__(self) -> PsqlSession:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
