"""MongoDB, the other engine a backup can read and rehearse.

The same lock, manifest, holds, second place and health as PostgreSQL; only the
tools differ. The whole server is dumped, so its users come with it. That means
the archive holds their stored password hashes, unlike a PostgreSQL run.

WHAT A RUN GUARANTEES. A standalone server has no oplog, so this is not a
picture of one moment. Each document is as it was when it was read; a document
written during the dump may or may not be in it, and two collections can
disagree. Collections, indexes and users must not change during the run. A
rehearsal requires every stored file (GridFS) to have all its parts.

The tools run inside the database container. The password is read there from the
container's own environment and handed to the tool on standard input, so it is
in no argument list, on no disk and never seen by this process.
"""

from __future__ import annotations

import gzip
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any, Final

from . import dataset_backup as capture
from .dataset_backup import Docker
from .errors import StepFailed
from .spec import BackupDataset, BackupServer

__all__ = [
    "capture_run",
    "compare",
    "gridfs_problems",
    "holds_data",
    "load",
    "marked",
    "NOT_ONE_MOMENT",
    "snapshot",
    "wait_ready",
]

#: Printed wherever a MongoDB run is reported taken or restorable.
NOT_ONE_MOMENT: Final = (
    "note: the dump is not one single moment; collections can disagree"
)

_MARK: Final = "DM|"
_DONE: Final = re.compile(r"\tdone dumping (.+) \((\d+) documents?\)$", re.M)

# Log in with the container's own account when it has one.
_LOGIN: Final = """
var user = _getEnv("MONGO_INITDB_ROOT_USERNAME");
if (user && !db.getSiblingDB("admin").auth(
    user, _getEnv("MONGO_INITDB_ROOT_PASSWORD"))) { quit(11); }
function say(value) { print("DM|" + JSON.stringify(value)); }
function names() {
  var found = db.adminCommand({listDatabases: 1});
  if (!found.ok) { quit(12); }
  return found.databases.map(function (d) { return d.name; })
    .filter(function (n) { return n !== "local" && n !== "config"; }).sort();
}
function collections(name) {
  return db.getSiblingDB(name).getCollectionInfos().filter(function (c) {
    return c.name.indexOf("system.") !== 0;
  });
}
"""

# One line for every collection, index, user and role; plus the server's facts.
_SNAPSHOT: Final = r"""
var bytes = 0;
var identity = db.getSiblingDB("admin").getCollectionInfos({name: "system.version"});
names().forEach(function (name) {
  var base = db.getSiblingDB(name);
  bytes += base.stats().dataSize;
  collections(name).forEach(function (c) {
    var full = name + "." + c.name;
    say(["line", "collection|" + full + "|" + c.type + "|" +
         JSON.stringify(c.options)]);
    if (c.type !== "collection") { return; }
    say(["collection", full]);
    base.getCollection(c.name).getIndexes().forEach(function (index) {
      if (index.expireAfterSeconds !== undefined) { say(["expiring", full]); }
      var kept = {};
      Object.keys(index).sort().forEach(function (k) {
        if (k !== "v" && k !== "ns") { kept[k] = index[k]; }
      });
      say(["line", "index|" + full + "|" + JSON.stringify(kept)]);
    });
  });
});
["system.users", "system.roles"].forEach(function (kind) {
  db.getSiblingDB("admin").getCollection(kind)
    .find({}, {credentials: 0, userId: 0}).forEach(function (row) {
      say(["line", kind + "|" + JSON.stringify(row)]);
    });
});
say(["facts", {
  system_identifier: identity.length ? identity[0].info.uuid.toString() : "",
  database_bytes: bytes,
  server_version: db.version(),
  databases: names().filter(function (n) { return n !== "admin"; })
}]);
say(["end", 1]);
"""

_COUNT: Final = r"""
var wanted = %s;
wanted.forEach(function (full) {
  var at = full.indexOf(".");
  say([full, db.getSiblingDB(full.slice(0, at))
    .getCollection(full.slice(at + 1)).countDocuments({})]);
});
say(["end", 1]);
"""

_GRIDFS: Final = r"""
names().forEach(function (name) {
  var base = db.getSiblingDB(name);
  collections(name).forEach(function (c) {
    if (!/\.files$/.test(c.name)) { return; }
    var bucket = c.name.slice(0, -6), short = 0;
    base.getCollection(c.name).find({}, {length: 1, chunkSize: 1})
      .forEach(function (f) {
        if (!f.chunkSize) { return; }
        var there = base.getCollection(bucket + ".chunks")
          .countDocuments({files_id: f._id});
        if (there !== Math.ceil(Number(f.length) / f.chunkSize)) { short += 1; }
      });
    if (short) { say([name + "." + bucket, short]); }
  });
});
say(["end", 1]);
"""

# Strings that an app sealed or encrypted, wherever they sit in a document,
# also inside JSON text. A bare Fernet token counts: it needs a key too.
_MARKED: Final = r"""
function walk(value) {
  if (typeof value === "string") {
    return /(^|["{,\[])(sealed:v1:|enc:|gAAAA[A-Za-z0-9_-]{60,})/.test(value)
      ? 1 : 0;
  }
  if (value === null || typeof value !== "object") { return 0; }
  return Object.keys(value).reduce(function (n, k) {
    return n + walk(value[k]);
  }, 0);
}
names().forEach(function (name) {
  collections(name).forEach(function (c) {
    if (c.type !== "collection" || /\.chunks$/.test(c.name)) { return; }
    var found = 0;
    db.getSiblingDB(name).getCollection(c.name).find().forEach(function (d) {
      found += walk(d);
    });
    if (found) { say([name + "." + c.name, found]); }
  });
});
say(["end", 1]);
"""

# The password goes to the tool on standard input.
_PASSWORD: Final = r"""
esc=$(printf %s "$MONGO_INITDB_ROOT_PASSWORD" | sed 's/\\/\\\\/g; s/"/\\"/g')
printf 'password: "%s"\n' "$esc" |
"""

# Under memory pressure the dump is stopped first, never the live database.
# One collection at a time keeps memory low.
_DUMP: Final = f"""
echo 1000 >/proc/self/oom_score_adj || exit 1
{_PASSWORD.strip()} mongodump --config=/dev/stdin \\
  --username "$MONGO_INITDB_ROOT_USERNAME" --authenticationDatabase admin \\
  --numParallelCollections=1 --archive --gzip
"""

# The archive arrives on standard input, so it moves to fd 3 when the password
# needs standard input. A server without accounts takes it directly.
_LOAD: Final = f"""
set -- --gzip --stopOnError --nsExclude='config.*'
[ -n "$MONGO_INITDB_ROOT_USERNAME" ] || exec mongorestore --archive "$@"
exec 3<&0
{_PASSWORD.strip()} mongorestore --config=/dev/stdin \\
  --username "$MONGO_INITDB_ROOT_USERNAME" --authenticationDatabase admin \\
  --archive=/dev/fd/3 "$@"
"""


def _ask(
    docker: Docker,
    server: BackupServer,
    script: str,
    *,
    what: str,
    log: IO[bytes],
    seconds: int,
) -> list[Any]:
    """Run a shell script in the database and return what it said. A reply
    without its last line was cut short and is a failure."""
    text = docker.output(
        docker.inside(
            server,
            seconds,
            "mongo",
            "--quiet",
            "--norc",
            "mongodb://127.0.0.1/admin",
            "--eval",
            _LOGIN + script,
        ),
        what=what,
        log=log,
        seconds=seconds,
    )
    said = [
        json.loads(line[len(_MARK) :])
        for line in text.split("\n")
        if line.startswith(_MARK)
    ]
    if not said or said[-1] != ["end", 1]:
        raise capture._ToolFailed(what, 1)
    return said[:-1]


def snapshot(
    docker: Docker, server: BackupServer, log: IO[bytes], seconds: int
) -> dict[str, Any]:
    said = _ask(
        docker,
        server,
        _SNAPSHOT,
        what="reading the server",
        log=log,
        seconds=seconds,
    )
    of = {
        kind: [value for found, value in said if found == kind]
        for kind in ("line", "collection", "expiring", "facts")
    }
    return {
        "catalogue": sorted(of["line"]),
        "collections": sorted(of["collection"]),
        "expiring": sorted(set(of["expiring"])),
        "facts": of["facts"][0],
    }


def _counts(
    docker: Docker,
    server: BackupServer,
    wanted: list[str],
    log: IO[bytes],
    seconds: int,
) -> dict[str, int]:
    said = _ask(
        docker,
        server,
        _COUNT % json.dumps(wanted),
        what="counting documents",
        log=log,
        seconds=seconds,
    )
    return {name: int(count) for name, count in said}


def capture_run(
    *,
    folder: Path,
    stem: str,
    dataset: BackupDataset,
    server: BackupServer,
    docker: Docker,
    log: IO[bytes],
    log_path: Path,
    seconds: int,
    reserve_bytes: int,
    previous: list[tuple[Path, dict[str, Any]]],
    artifacts: list[dict[str, Any]],
    at: Callable[[str], None],
) -> tuple[dict[str, Any], dict[str, int]]:
    """The dump, the full read and the catalogue. Returns the server's facts
    and, per collection, the documents the archive holds."""
    before = snapshot(docker, server, log, seconds)
    facts = before["facts"]
    if not facts["system_identifier"]:
        raise StepFailed("backup", "the server has no identity to record")
    capture._need_room(folder, previous, reserve_bytes, int(facts["database_bytes"]))
    counts = _counts(docker, server, list(server.not_empty), log, seconds)
    if empty := [name for name in server.not_empty if not counts.get(name)]:
        raise StepFailed("backup", f"collection(s) {empty} hold no document")

    at("dump")
    name = f"{stem}.archive.gz"
    start = log_path.stat().st_size
    with capture._artifact(
        folder, name, "dump", artifacts, dataset.checksum, compress=False
    ) as to:
        docker.run(
            docker.inside(server, seconds, "sh", "-c", _DUMP),
            what="mongodump",
            log=log,
            seconds=seconds,
            sink=to,
        )
    said = log_path.read_bytes()[start:].decode("utf-8", "replace")
    dumped = {found: int(count) for found, count in _DONE.findall(said)}

    at("full read")
    with gzip.open(folder / f"{name}.part", "rb") as packed:
        while packed.read(1024 * 1024):
            pass

    at("catalogue")
    after = snapshot(docker, server, log, seconds)
    if any(after[k] != before[k] for k in ("catalogue", "collections")):
        raise StepFailed(
            "backup",
            "collections, indexes or users changed during the run; run again",
        )
    if missed := [n for n in before["collections"] if n not in dumped]:
        raise StepFailed("backup", f"the dump does not cover {missed}")
    rows = {n: dumped[n] for n in before["collections"]}
    with capture._artifact(
        folder,
        f"{stem}.catalogue.gz",
        "catalogue",
        artifacts,
        dataset.checksum,
        compress=True,
    ) as to:
        to("\n".join(before["catalogue"]).encode())
    facts["expiring"] = before["expiring"]
    facts["one_moment"] = False
    return facts, rows


def load(
    files: dict[str, Path],
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
) -> None:
    docker.run(
        docker.inside(target, seconds, "sh", "-c", _LOAD),
        what="mongorestore",
        log=log,
        seconds=seconds,
        stdin=files["dump"],
    )


def compare(
    manifest: dict[str, Any],
    files: dict[str, Path],
    docker: Docker,
    target: BackupServer,
    log: IO[bytes],
    seconds: int,
    *,
    server_is_live: bool,
) -> list[str]:
    """Collections, indexes, users and the count of every collection. A live
    server removes expired documents and has an account of its own."""
    problems = []
    with gzip.open(files["catalogue"], "rt", encoding="utf-8") as packed:
        taken = set(packed.read().split("\n"))
    restored = set(snapshot(docker, target, log, seconds)["catalogue"])
    missing, extra = taken - restored, restored - taken
    if server_is_live:
        extra = {line for line in extra if not line.startswith("system.users|")}
    if missing or extra:
        for sign, lines in (("-", missing), ("+", extra)):
            text = "".join(f"{sign} {line}\n" for line in sorted(lines))
            log.write(text.encode())
        problems.append(
            f"collections, indexes or users differ: {len(missing)} missing and "
            f"{len(extra)} extra; see the log"
        )
    there = _counts(docker, target, sorted(manifest["rows"]), log, seconds)
    expiring = set(manifest["expiring"]) if server_is_live else set()
    wrong = sorted(
        f"{name} ({there.get(name, 0)} of {count})"
        for name, count in manifest["rows"].items()
        if there.get(name, 0) != count
        and not (name in expiring and there.get(name, 0) < count)
    )
    if wrong:
        problems.append(f"document counts differ after the restore: {wrong}")
    return problems + gridfs_problems(docker, target, log, seconds)


def gridfs_problems(
    docker: Docker, target: BackupServer, log: IO[bytes], seconds: int
) -> list[str]:
    said = _ask(
        docker,
        target,
        _GRIDFS,
        what="checking stored files",
        log=log,
        seconds=seconds,
    )
    return [f"{bucket}: {n} stored file(s) lack parts" for bucket, n in said]


def marked(
    docker: Docker, target: BackupServer, log: IO[bytes], seconds: int
) -> list[str]:
    """Values this tool cannot show any key opens: it has no key check for
    MongoDB, so finding one means the run is not fully restorable."""
    said = _ask(
        docker,
        target,
        _MARKED,
        what="searching for stored secrets",
        log=log,
        seconds=seconds,
    )
    return [
        f"{name}: {count} value(s) carry a sealed or encrypted marker and there "
        "is no key check for MongoDB"
        for name, count in said
    ]


def wait_ready(docker: Docker, target: BackupServer, log: IO[bytes]) -> None:
    deadline = time.monotonic() + 180
    while True:
        try:
            _ask(
                docker,
                target,
                'say(["end", 1]);',
                what="waiting for the server",
                log=log,
                seconds=30,
            )
            return
        except capture._ToolFailed:
            if time.monotonic() >= deadline:
                raise StepFailed(
                    "rehearse", "the rehearsal server did not start"
                ) from None
            time.sleep(1)


def holds_data(
    docker: Docker, target: BackupServer, log: IO[bytes], seconds: int
) -> list[str]:
    """What a would-be restore target already holds."""
    found = snapshot(docker, target, log, seconds)
    return sorted({*found["facts"]["databases"], *found["collections"]})
