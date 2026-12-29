# ruff: noqa: S603, S607 -- inside a throwaway test container
import os
import pathlib
import subprocess
import sys

URL = os.environ["MIGRATION_DATABASE_URL"]
BREAK = os.environ.get("BREAK", "none")


def psql(sql: str) -> str:
    done = subprocess.run(
        ["psql", URL, "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-1", "-f", "-"],
        input=sql,
        capture_output=True,
        text=True,
    )
    if done.returncode:
        print(done.stderr, file=sys.stderr)
        sys.exit(1)
    return done.stdout.strip()


def current() -> list[str]:
    if not psql("select to_regclass('public.alembic_version')"):
        return []
    return psql("select version_num from alembic_version").split()


if sys.argv[1] == "current":
    print("\n".join(current()))
    sys.exit(0)

folder = pathlib.Path("/dotmac/deploy/sql")
done = current()
for script in sorted(folder.glob("*.sql")):
    name = script.stem
    if done and name <= done[0]:
        continue
    if BREAK == "migfail" and name != "r1":
        psql(script.read_text() + "\nSELECT 1/0;")
    if BREAK == "mighang" and name != "r1":
        psql(script.read_text() + "\nSELECT pg_sleep(600);")
    if BREAK == "migdata" and name != "r1":
        psql("UPDATE alembic_version SET version_num = version_num;")
        sys.exit(1)
    if BREAK == "migpartial" and name != "r1":
        psql("CREATE TABLE half_done (id int);")
        sys.exit(1)
    psql(
        script.read_text()
        + "\nCREATE TABLE IF NOT EXISTS alembic_version (version_num text);"
        + "\nDELETE FROM alembic_version;"
        + f"\nINSERT INTO alembic_version VALUES ('{name}');"
    )
