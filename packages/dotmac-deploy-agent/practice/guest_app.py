# script-kind: developer-check
# ruff: noqa: S603, S607 -- practice tools: fixed programs, no shell
"""On the practice server, as root: the sample app as an app already running
on a server before its first order. Invented data only. Run once, after
the registry login, with `dotmac-server allow practice ...` still to come.

    python3 guest_app.py <image@sha256> <commit> <postgres image@sha256>
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

ENGINE = "/opt/dotmac-deploy/engine.pyz"
SERVER = Path("/etc/dotmac-deploy/server.toml")
FOLDER = Path("/etc/dotmac-deploy/practice")
UPSTREAM = Path("/etc/nginx/dotmac/practice.upstream")
NETWORK, DATABASE = "practice-net", "practice-db"
PORTS = (18001, 18002)


def docker(*args: str, stdin: str | None = None) -> str:
    done = subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, text=True
    )
    if done.returncode != 0:
        raise SystemExit(f"docker {args[0]} failed: {done.stderr[-1000:]}")
    return done.stdout


def psql(sql: str, database: str = "postgres") -> None:
    docker(
        "exec", "-i", "-u", "postgres", DATABASE, "psql", "-X", "-q",
        "-v", "ON_ERROR_STOP=1", "-d", database, stdin=sql,
    )  # fmt: skip


def main(image: str, commit: str, postgres: str) -> None:
    # Where the server keeps its registry login.
    os.environ["DOCKER_CONFIG"] = "/etc/dotmac-deploy/docker"
    if FOLDER.exists():
        raise SystemExit("refused: the sample app is already there")
    FOLDER.mkdir(mode=0o700)
    word = secrets.token_hex(16)  # stays on this machine
    docker("network", "create", NETWORK)
    # Run by tag: the engine's backup cannot yet read the image of a database
    # container that was started by digest.
    docker("pull", "-q", postgres)
    tagged = postgres.split("@")[0] + ":practice"
    docker("tag", postgres, tagged)
    docker(
        "run", "-d", "--name", DATABASE, "--restart", "unless-stopped",
        "--network", NETWORK, "-e", f"POSTGRES_PASSWORD={word}", tagged,
    )  # fmt: skip
    deadline = time.monotonic() + 120
    while subprocess.run(
        ["docker", "exec", DATABASE, "pg_isready", "-h", "127.0.0.1"],
        capture_output=True,
    ).returncode:
        assert time.monotonic() < deadline, "database did not start"
        time.sleep(1)
    psql(
        f"CREATE ROLE demo_owner LOGIN PASSWORD '{word}';\n"
        f"CREATE ROLE demo_app LOGIN PASSWORD '{word}';\n"
        "CREATE DATABASE demo OWNER demo_owner;\n"
        "REVOKE CONNECT ON DATABASE demo FROM PUBLIC;\n"
        "GRANT CONNECT ON DATABASE demo TO demo_app;\n"
    )
    psql("GRANT USAGE ON SCHEMA public TO demo_app", "demo")
    base = f"{word}@{DATABASE}:5432/demo"
    values = FOLDER / "values.env"
    values.touch(mode=0o600)
    values.write_text(
        f"DATABASE_URL=postgresql://demo_app:{base}\n"
        f"MIGRATION_DATABASE_URL=postgresql://demo_owner:{base}\n"
        "BACKUP_DATABASE_URL=unused\nBREAK=none\nGREETING=hello\n"
    )
    UPSTREAM.parent.mkdir(exist_ok=True)
    UPSTREAM.write_text("return 503;\n")
    Path("/etc/nginx/conf.d/practice.conf").write_text(
        "server { listen 127.0.0.1:8080; location / { " f"include {UPSTREAM}; }} }}\n"
    )
    subprocess.run(["systemctl", "reload", "nginx"], check=True)
    environment = FOLDER / "environment.toml"
    environment.write_text(
        f'product = "demo"\nvalues = "values.env"\nnetwork = "{NETWORK}"\n'
        f'[database]\ncontainer = "{DATABASE}"\nname = "demo"\n'
        f"[web]\nports = [{PORTS[0]}, {PORTS[1]}]\n"
        f'[proxy]\nfile = "{UPSTREAM}"\n'
        f"reload = {json.dumps(['systemctl', 'reload', 'nginx'])}\n"
        "[settings]\nwatch_seconds = 45\nready_seconds = 60\n"
        "migrate_seconds = 120\nlock_wait_seconds = 0\n"
        "reserve_bytes = 1048576\nmemory_reserve_bytes = 0\n"
    )
    os.chmod(environment, 0o600)
    docker("pull", "-q", image)
    docker(
        "run", "--rm", "--network", NETWORK, "--env-file", str(values), image,
        "python", "/app/migrate.py", "upgrade",
    )  # fmt: skip
    subprocess.run(
        ["dotmac-server", "allow", "practice", str(FOLDER), "--execute"], check=True
    )
    sys.path.insert(0, ENGINE)
    from dotmac_deployment_foundation.app.config import load_server
    from dotmac_deployment_foundation.app.engine import Engine

    engine = Engine(load_server(SERVER), "practice")
    release = engine._fetch(image, commit)
    running = str(engine._env_file(release, engine._resolve(release, {}, {})))
    engine._start_web(release, 0, env_file=running)
    engine._start_workers(release, running)
    engine.host.route(PORTS[0])
    subprocess.run(
        ["dotmac-server", "adopt", "practice", image, "--execute"], check=True
    )


if __name__ == "__main__":
    main(*sys.argv[1:])
