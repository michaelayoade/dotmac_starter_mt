"""The far side of a backup copy: it can take files in and give them back.

One file, standard library only, so it can be copied to the second place alone.
Each product has two keys, and each runs this and nothing else, for example in
`authorized_keys` (one line each)::

    restrict,command="python3 -I /opt/backup_receiver.py serve /srv/backups
        production/erp --max-bytes 200000000000" ssh-... nightly key
    restrict,command="python3 -I /opt/backup_receiver.py serve /srv/backups
        production/erp --restore" ssh-... restore key, not kept on the app server

Both see only their own product's folder. The nightly key can add runs and list
them, never read anything back: the listing carries the few facts from the
records that the health check judges. The restore key can read everything of
that product and add rehearsal records; only it can, so the app server cannot
make a run look proved or unproved. The data files arrive encrypted with `age`
for keys that are not here; the records that describe a run are readable.
A file of unknown length (`put-stream`) arrives in pieces and is kept only when
its closing size and checksum arrive and agree.

There is no verb that deletes, renames or overwrites. Old runs are removed by
`prune`, which the far side runs for itself with its own account and its own keep
times. Each run has its own folder and clean-up removes only such a folder.

A file is kept only if the checksum worked out HERE matches, and a run's manifest
only if every file it names is already here with that size and checksum. Times
are this side's clock, so a wrong clock on the sending side changes nothing.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import time
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

MANIFEST_SUFFIX: Final = ".dmbackup.json"
_PART: Final = re.compile(r"\.part-[0-9a-f]{32}")
_NAME: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,200}")
_CHUNK: Final = 1024 * 1024
_PIECE: Final = 4 * _CHUNK
#: How every `age` file begins.
_AGE_HEADER: Final = b"age-encryption.org/v1\n"
_DAY: Final = 86400
_SKEW: Final = 300
_REHEARSAL: Final = ".rehearsal.json"
_ATTEMPT: Final = ".attempt.json"
_ATTEMPTS: Final = "attempts"
_RECORD_LIMIT: Final = 8 * 1024 * 1024


class Refused(Exception):
    pass


def _parts(relative: str, depth: int) -> list[str]:
    parts = relative.split("/")
    if len(parts) != depth or not all(_NAME.fullmatch(part) for part in parts):
        raise Refused("that is not a backup path")
    return parts


def _run_of(name: str) -> str:
    """The folder a file belongs in: its run's, from the name itself."""
    return _ATTEMPTS if name.endswith(_ATTEMPT) else name.split(".", 1)[0]


def _resolve(root: Path, relative: str) -> Path:
    """`<environment>/<product>/<dataset>/<name>`, kept in the run's folder."""
    *folder, name = _parts(relative, 4)
    return root.joinpath(*folder, _run_of(name), name)


def _digest(path: Path, algorithm: str = "sha256") -> str:
    digest = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        while block := handle.read(_CHUNK):
            digest.update(block)
    return digest.hexdigest()


def _check_run(folder: Path, data: bytes, stem: str) -> None:
    """A manifest says "complete"; this side only accepts it when that is true."""
    try:
        manifest = json.loads(data)
        if manifest["created_at_epoch"] > time.time() + _SKEW:
            raise Refused("the run is dated in the future")
        algorithm = manifest["checksum"]
        if algorithm not in ("sha256", "sha512") or not manifest["artifacts"]:
            raise ValueError("checksum")
        for entry in manifest["artifacts"]:
            path = folder / entry["file"]
            if not _NAME.fullmatch(entry["file"]):
                raise Refused("the manifest names a stray path")
            if not entry["file"].startswith(f"{stem}."):
                raise Refused("the manifest names another run's file")
            if not (
                path.is_file()
                and path.stat().st_size == entry["bytes"]
                and _digest(path, algorithm) == entry["digest"]
            ):
                raise Refused(f"{entry['file']} is not here as the manifest says")
    except (ValueError, KeyError, TypeError) as error:
        raise Refused("the manifest cannot be read") from error


def _used(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def _room(root: Path, relative: str, max_bytes: int | None) -> int | None:
    if max_bytes is None:
        return None
    return max_bytes - _used(root.joinpath(*relative.split("/")[:2]))


@contextmanager
def _locked(folder: Path) -> Iterator[None]:
    lock = os.open(folder / ".lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def _keep(target: Path, part: Path, sha256: str) -> None:
    """Give a received, checked file its name, and report what is stored."""
    # Every writer is one of us and takes this lock, so a name seen to be
    # free stays free until the rename, and `prune` cannot take a file between
    # the check of a manifest and its keeping.
    with _locked(target.parent):
        if target.name.endswith(MANIFEST_SUFFIX):
            stem = target.name.removesuffix(MANIFEST_SUFFIX)
            _check_run(target.parent, part.read_bytes(), stem)
        if not target.exists():
            os.rename(part, target)
        elif _digest(target) != sha256:
            raise Refused("a different file of that name is already kept")
    # Read back from disk, so what is reported is what is stored.
    if _digest(target) != sha256:
        raise Refused("the stored file does not read back as it was received")
    print(f"stored {sha256}")


def put(
    root: Path, relative: str, size: int, sha256: str, max_bytes: int | None = None
) -> None:
    target = _resolve(root, relative)
    if not target.name.endswith((MANIFEST_SUFFIX, _REHEARSAL, _ATTEMPT)):
        raise Refused("only a record is taken whole; data arrives encrypted")
    os.umask(0o077)
    room = _room(root, relative, max_bytes)
    if room is not None and size > room:
        raise Refused("this product's limit on this server is reached")
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.parent / f".part-{uuid.uuid4().hex}"
    try:
        digest, taken = hashlib.sha256(), 0
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            while block := sys.stdin.buffer.read(_CHUNK):
                taken += len(block)
                if taken > size:
                    raise Refused("more bytes arrived than announced")
                digest.update(block)
                handle.write(block)
            handle.flush()
            os.fsync(handle.fileno())
        if taken != size:
            raise Refused(f"the transfer was cut: {taken} of {size} bytes")
        if digest.hexdigest() != sha256:
            raise Refused("the checksum here differs from the sender's")
        _keep(target, part, sha256)
    finally:
        part.unlink(missing_ok=True)


def _exactly(count: int) -> bytes:
    data = sys.stdin.buffer.read(count)
    if len(data) != count:
        raise Refused("the transfer was cut")
    return data


def put_stream(root: Path, relative: str, max_bytes: int | None = None) -> None:
    """Pieces of `<4-byte length><bytes>`, then a zero length and one line
    `<size> <sha256>`. The sender writes that line only after all went well, so
    a stream that stops anywhere is never a kept file."""
    target = _resolve(root, relative)
    if not target.name.endswith(".age"):
        raise Refused("only an encrypted file arrives as a stream")
    os.umask(0o077)
    room = _room(root, relative, max_bytes)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.parent / f".part-{uuid.uuid4().hex}"
    try:
        digest, taken = hashlib.sha256(), 0
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            while length := int.from_bytes(_exactly(4), "big"):
                if length > _PIECE:
                    raise Refused("the stream cannot be read")
                taken += length
                if room is not None and taken > room:
                    raise Refused("this product's limit on this server is reached")
                block = _exactly(length)
                if taken == length and not block.startswith(_AGE_HEADER):
                    raise Refused("that is not an encrypted file")
                digest.update(block)
                handle.write(block)
            handle.flush()
            os.fsync(handle.fileno())
        if not taken:
            raise Refused("that is not an encrypted file")
        closing = sys.stdin.buffer.read(200)
        sha256 = digest.hexdigest()
        if closing != f"{taken} {sha256}\n".encode():
            raise Refused("the transfer was cut or changed on the way")
        _keep(target, part, sha256)
    finally:
        part.unlink(missing_ok=True)


def _files(dataset: Path) -> list[Path]:
    return [
        path
        for folder in dataset.iterdir()
        if folder.is_dir()
        for path in folder.iterdir()
        if _NAME.fullmatch(path.name)
    ]


def _facts(path: Path) -> dict[str, Any] | None:
    """What the health check judges in one record, and nothing else from it.

    The nightly login cannot read a record back, so table names, row counts and
    key names stay here. A record that cannot be read is None, which the check
    reports as unreadable.
    """
    try:
        if path.stat().st_size > _RECORD_LIMIT:
            return None
        data = path.read_bytes()
        record = json.loads(data)
        if path.name.endswith(MANIFEST_SUFFIX):
            return {
                "created_at_epoch": record["created_at_epoch"],
                "holds": record["holds"],
                "artifacts": [
                    {key: entry[key] for key in ("file", "role", "bytes")}
                    for entry in record["artifacts"]
                ],
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        if path.name.endswith(_REHEARSAL):
            keys: tuple[str, ...] = ("run", "manifest_sha256", "outcome")
        elif path.name.endswith(_ATTEMPT):
            keys = ("outcome", "step", "leftovers", "free_bytes", "wanted_bytes")
            if record.get("local_proof"):
                keys += ("local_proof",)
            if record.get("order_not_after"):
                keys += ("order_not_after",)
            if record.get("order_ended"):
                keys += ("order_ended",)
            if record.get("reserve_bytes"):
                keys += ("reserve_bytes",)
        else:
            return None
        return {key: record[key] for key in keys}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def listing(root: Path, relative: str, max_bytes: int | None = None) -> None:
    folder = root.joinpath(*_parts(relative, 3))
    files: dict[str, dict[str, Any]] = {}
    if folder.is_dir():
        for path in _files(folder):
            info = path.stat()
            files[path.name] = {"bytes": info.st_size, "received": info.st_mtime}
            if path.name.endswith(".json"):
                files[path.name]["record"] = _facts(path)
    free = shutil.disk_usage(folder if folder.is_dir() else root).free
    # The product's own limit is the other way this place becomes full.
    if (room := _room(root, relative, max_bytes)) is not None:
        free = min(free, max(room, 0))
    print(json.dumps({"now": time.time(), "free_bytes": free, "files": files}))


def get(root: Path, relative: str) -> None:
    with open(_resolve(root, relative), "rb") as handle:
        while block := handle.read(_CHUNK):
            sys.stdout.buffer.write(block)


def _intact(path: Path) -> dict[str, Any] | None:
    try:
        data = path.read_bytes()
        _check_run(path.parent, data, path.name.removesuffix(MANIFEST_SUFFIX))
        manifest: dict[str, Any] = json.loads(data)
        return manifest
    except (OSError, ValueError, Refused):
        return None


def _proved(run: Path) -> bool:
    """A rehearsal found these very files restorable."""
    stem = run.name.removesuffix(MANIFEST_SUFFIX)
    for path in run.parent.glob(f"{stem}.*{_REHEARSAL}"):
        try:
            record = json.loads(path.read_bytes())
            if (
                record["outcome"] == "restorable"
                and record["run"] == stem
                and record["manifest_sha256"] == _digest(run)
            ):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


def _named(run: Path) -> set[str] | None:
    """The files the records in a run's folder name. None when any record there
    cannot be read: each file it names must be a plain name of a file here."""
    named: set[str] = set()
    try:
        for path in run.glob("*.json"):
            record = json.loads(path.read_bytes())
            if path.name.endswith(MANIFEST_SUFFIX):
                names = [entry["file"] for entry in record["artifacts"]]
                if not names or not all(
                    isinstance(name, str)
                    and _NAME.fullmatch(name)
                    and (run / name).is_file()
                    for name in names
                ):
                    return None
                named.update(names)
            elif not isinstance(record, dict):
                return None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return named


def _skip(run: Path, error: OSError) -> None:
    print(f"{run}: skipped, {error.strerror or type(error).__name__}", file=sys.stderr)


def _unnamed(folder: Path, now: float, *, execute: bool) -> list[Path]:
    """What failed attempts left: files no record names, older than a day.
    Nothing is removed through a link: a linked folder here is named and not
    gone through, and a link inside a run folder stays. A folder swapped for a
    link between that check and a removal is not covered. Returns the run and
    report folders that could not be gone through."""
    skipped = []
    # `is_symlink` first: `is_dir` follows the link, and may not be able to.
    for run in sorted(p for p in folder.iterdir() if p.is_symlink() or p.is_dir()):
        if run.is_symlink():
            print(f"{run}: skipped, a link", file=sys.stderr)
            skipped.append(run)
            continue
        if run.name == _ATTEMPTS:
            continue
        try:
            _unnamed_in(run, now, execute=execute)
        except OSError as error:
            _skip(run, error)
            skipped.append(run)
    return skipped


def _unnamed_in(run: Path, now: float, *, execute: bool) -> None:
    with _locked(run):
        named = _named(run)
        if named is None:
            print(f"{run}: a record cannot be read; no unnamed file removed")
            return
        for path in sorted(run.iterdir()):
            if (
                path.name == ".lock"
                or path.name.endswith(".json")
                or path.name in named
                or path.is_symlink()
                or not path.is_file()
                or now - path.stat().st_mtime <= _DAY
            ):
                continue
            print(f"{'remove' if execute else 'would remove'} {path}")
            if execute:
                path.unlink()


def _may_be_newer(run: Path, than: float) -> bool:
    """Whether a folder that was not gone through may hold a run as new as
    `than`. It may when even its age cannot be read; the reports' folder holds
    no run."""
    if run.name == _ATTEMPTS:
        return False
    try:
        return run.stat().st_mtime >= than
    except OSError:
        return True


def order_has_ended(
    not_after: int | None, now: float, run_times: Iterable[float]
) -> bool:
    """The one rule, for every place that removes. A run dated after the end
    shows that the end has passed, also on a clock since turned back."""
    return not_after is not None and max([now, *run_times]) > not_after


def _run_times(folder: Path) -> list[float]:
    """When the runs held here say they were made."""
    times = []
    for path in folder.glob(f"*/*{MANIFEST_SUFFIX}"):
        try:
            times.append(float(json.loads(path.read_bytes())["created_at_epoch"]))
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
    return times


def _order_ended(folder: Path, now: float) -> bool:
    """Whether the newest report that names a signed order names one that has run
    out. A report that cannot be read counts as one that has."""
    for report in _orders_reports(folder):
        try:
            end = json.loads(report.read_bytes()).get("order_not_after")
            if end is not None:
                return order_has_ended(int(end), now, _run_times(folder))
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            return True
    return False


def _orders_reports(folder: Path) -> list[Path]:
    """The attempt reports, newest first."""
    return sorted(
        folder.glob(f"{_ATTEMPTS}/*{_ATTEMPT}"),
        key=lambda p: (p.stat().st_mtime, p.name),
        reverse=True,
    )


def prune(root: Path, *, keep_days: int, keep_last: int, execute: bool) -> int:
    """Remove a run only when it is beyond BOTH limits and a newer run is intact.
    The newest proved run is never removed. Files no record names go after a
    day, whatever the limits. A run folder that cannot be gone through is
    named and left, and the answer is 1."""
    now = time.time()
    status = 0
    for folder in sorted(p for p in root.glob("*/*/*") if p.is_dir()):
        try:
            ended = _order_ended(folder, now)
        except OSError as error:
            _skip(folder, error)
            status = 1
            continue
        if ended:
            print(f"{folder}: the signed order ended; nothing removed")
            continue
        skipped = _unnamed(folder, now, execute=execute)
        status = 1 if skipped else status
        # A folder without search rights still lists its names; leave it out.
        runs = sorted(
            (
                p
                for p in folder.glob(f"*/*{MANIFEST_SUFFIX}")
                if p.parent not in skipped
            ),
            key=lambda p: (p.stat().st_mtime, p.name),
            reverse=True,
        )
        newest = _intact(runs[0]) if runs else None
        if newest is None or newest.get("holds"):
            if runs:
                print(f"{folder}: newest run is damaged or held; nothing removed")
            continue
        # A folder that cannot be read may hold a newer run, held or not.
        if any(_may_be_newer(p, runs[0].stat().st_mtime) for p in skipped):
            print(f"{folder}: a newer run may be unreadable; no run removed")
            continue
        identity = newest["system_identifier"]
        proved = next((r for r in runs if _proved(r) and _intact(r)), None)
        for index, run in enumerate(runs):
            old = now - run.stat().st_mtime > keep_days * _DAY
            manifest = _intact(run)
            if index < max(keep_last, 1) or not old or manifest is None:
                continue
            if run == proved or manifest["system_identifier"] != identity:
                continue
            # Never through a link: the files would go at its target.
            if run.is_symlink() or run.parent.is_symlink():
                continue
            if run.parent.name != run.name.removesuffix(MANIFEST_SUFFIX):
                continue
            print(f"{'remove' if execute else 'would remove'} {run}")
            if execute:
                # The manifest first: a half-removed run never looks complete.
                try:
                    run.unlink()
                    shutil.rmtree(run.parent)
                except OSError as error:
                    _skip(run.parent, error)
                    status = 1
        if execute and folder / _ATTEMPTS not in skipped:
            reports = sorted(
                folder.glob(f"{_ATTEMPTS}/*{_ATTEMPT}"), key=lambda p: p.stat().st_mtime
            )
            for report in reports[:-1]:
                if now - report.stat().st_mtime > keep_days * _DAY:
                    report.unlink()
    return status


def _split(arguments: list[str]) -> tuple[list[str], list[str]]:
    """The login's own words (root, scope, options) and the request after them.

    Split before any parsing, so no word of a request is ever read as an option,
    whatever the Python: releases differ in what argparse takes after an option.
    """
    positionals = index = 0
    while index < len(arguments):
        word = arguments[index]
        if word.startswith("-"):
            index += 2 if word == "--max-bytes" else 1
            continue
        if positionals == 2:
            break
        positionals += 1
        index += 1
    return arguments[:index], arguments[index:]


def serve(arguments: list[str]) -> None:
    """One request from a login limited to one product."""
    login, asked = _split(arguments)
    parser = argparse.ArgumentParser(
        prog="backup_receiver serve", add_help=False, allow_abbrev=False
    )
    parser.add_argument("root", type=Path)
    parser.add_argument("scope")
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--max-bytes", type=int)
    args = parser.parse_args(login)
    request = asked or shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    scope = _parts(args.scope, 2)
    verb, rest = request[0], request[1:]
    if not rest or rest[0].split("/")[:2] != scope:
        raise Refused("this login reaches only its own product's folder")
    if verb == "put" and len(rest) == 3:
        if rest[0].endswith(_REHEARSAL) != args.restore:
            raise Refused(
                "only the restore login adds rehearsal records, and nothing else"
            )
        put(args.root, rest[0], int(rest[1]), rest[2], args.max_bytes)
    elif verb == "put-stream" and len(rest) == 1:
        if args.restore:
            raise Refused("the restore login adds rehearsal records, and nothing else")
        put_stream(args.root, rest[0], args.max_bytes)
    elif verb == "list" and len(rest) == 1:
        listing(args.root, rest[0], args.max_bytes)
    elif verb == "get" and len(rest) == 1:
        if not args.restore:
            raise Refused("the nightly login reads nothing back")
        get(args.root, rest[0])
    else:
        raise Refused("only put, put-stream, list and get exist here")


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        if arguments[:1] == ["serve"]:
            serve(arguments[1:])
            return 0
        parser = argparse.ArgumentParser(prog="backup_receiver")
        parser.add_argument("command", choices=["prune"])
        parser.add_argument("root", type=Path)
        parser.add_argument("--keep-days", type=int, required=True)
        parser.add_argument("--keep-last", type=int, required=True)
        parser.add_argument("--execute", action="store_true")
        args = parser.parse_args(arguments)
        return prune(
            args.root,
            keep_days=args.keep_days,
            keep_last=args.keep_last,
            execute=args.execute,
        )
    except Refused as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"refused: {error.strerror or type(error).__name__}", file=sys.stderr)
        return 1
    except (ValueError, IndexError):
        print("refused: the request cannot be read", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
