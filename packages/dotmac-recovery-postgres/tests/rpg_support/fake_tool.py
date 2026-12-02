"""A stand-in for psql / pg_dump / pg_dumpall inside the serving container.

Run as `python fake_tool.py <tool> [args...]` with FAKE_DIR set. It answers the
framed psql session the capture code drives, serves canned catalogue documents,
and logs every statement and argv so a test can assert what the package ASKED
for (read-only transaction, one snapshot, no identity-stripping flag).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

DIR = Path(os.environ["FAKE_DIR"])


def log(entry: dict) -> None:
    entry["pid"] = os.getpid()
    entry["t"] = time.time()
    with (DIR / "log.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def psql() -> None:
    log(
        {"tool": "psql", "argv": sys.argv[2:], "pgoptions": os.environ.get("PGOPTIONS")}
    )
    buffer: list[str] = []
    for raw in sys.stdin:
        line = raw.rstrip("\n")
        if not line.startswith("\\echo "):
            buffer.append(line)
            continue
        sentinel = line.split(" ", 1)[1]
        statement = "\n".join(buffer).strip()
        buffer = []
        kind = "other"
        if "pg_export_snapshot" in statement:
            kind = "snapshot"
            print((DIR / "snapshot").read_text().strip())
        elif statement.startswith("SHOW server_version_num"):
            kind = "show"
            print("160002")
        elif "'server_version_num'" in statement:
            kind = "facts"
            print((DIR / "facts.json").read_text().strip())
        elif "eff_tables" in statement:
            kind = "effective"
            print((DIR / "effective.json").read_text().strip())
        log({"tool": "psql", "statement": statement[:120], "kind": kind})
        print(sentinel, flush=True)


def main() -> int:
    tool = sys.argv[1]
    args = sys.argv[2:]
    if tool == "psql":
        psql()
        return 0
    log({"tool": tool, "argv": args, "pgoptions": os.environ.get("PGOPTIONS")})
    if args == ["--version"]:
        print(f"{tool} (PostgreSQL) 16.2")
        return 0
    if tool == "pg_dump":
        sys.stdout.buffer.write(b"FAKE-PGDUMP-ARCHIVE\x00\x01 row=alpha-secret-row\n")
        return int(os.environ.get("FAKE_DUMP_STATUS", "0"))
    if tool == "pg_dumpall":
        sys.stdout.write((DIR / "globals.sql").read_text())
        return 0
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
