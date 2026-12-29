# ruff: noqa: S103, S608
"""A throwaway registry, database server, signing key and invented app.

Every container, network and image is named with this run's own prefix and
removed by that name. All data is made up. The Docker daemon may be shared, so
nothing is ever removed by a pattern, and the database server is written to only
after its label is read back.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

from dotmac_deployment_foundation.app.config import load_server
from dotmac_deployment_foundation.app.engine import Engine

DOCKER = shutil.which("docker") or ""
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "deploy_engine_app"
POSTGRES = "postgres:16-alpine"
REGISTRY = "registry:2"
COSIGN = "ghcr.io/sigstore/cosign/cosign:v2.4.1"
PASSWORD = "made-up-password-for-this-test"
REVISION = {f"v{n}": str(n) * 40 for n in (1, 2, 3, 4, 5, 6, 7, 8)}


def docker(*args: str, check: bool = True, stdin: str | None = None, **env: str) -> str:
    done = subprocess.run(  # noqa: S603  # nosec B603
        [DOCKER, *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=900,
        env={**os.environ, **env},
    )
    if check and done.returncode != 0:
        raise AssertionError(f"docker {args[:3]} failed: {done.stderr[-2000:]}")
    return done.stdout.strip()


def usable() -> bool:
    return bool(DOCKER) and all(
        subprocess.run(  # noqa: S603  # nosec B603
            [DOCKER, "image", "inspect", image], capture_output=True
        ).returncode
        == 0
        for image in (POSTGRES, REGISTRY, COSIGN)
    )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Lab:
    """Shared by the session: registry, signed images, one database server."""

    def __init__(self, root: Path) -> None:
        self.id = f"s1d-{uuid.uuid4().hex[:6]}"
        self.root = root
        self.network = f"{self.id}-net"
        self.db = f"{self.id}-db"
        self.registry = f"{self.id}-registry"
        self.port = _free_port()
        self.keys = root / "keys"
        self.images: dict[str, str] = {}
        self.tags: list[str] = []
        self.environments: list[App] = []

    def cosign(self, *args: str) -> list[str]:
        return [
            "run",
            "--rm",
            "--network",
            f"container:{self.registry}",
            "-v",
            f"{self.keys}:/keys",
            "-w",
            "/keys",
            "-e",
            "COSIGN_PASSWORD=",
            COSIGN,
            *args,
        ]

    def start(self) -> None:
        # Nothing of this prefix may exist: whatever follows is only our own.
        assert not docker("ps", "-a", "-q", "--filter", f"name={self.id}")
        assert not docker("network", "ls", "-q", "--filter", f"name={self.id}")
        docker("network", "create", "--label", f"dotmac.s1={self.id}", self.network)
        docker(
            "run",
            "-d",
            "--name",
            self.registry,
            "--label",
            f"dotmac.s1={self.id}",
            "-e",
            f"REGISTRY_HTTP_ADDR=0.0.0.0:{self.port}",
            "-p",
            f"127.0.0.1:{self.port}:{self.port}",
            REGISTRY,
        )
        docker(
            "run",
            "-d",
            "--name",
            self.db,
            "--label",
            f"dotmac.s1={self.id}",
            "--network",
            self.network,
            "-e",
            f"POSTGRES_PASSWORD={PASSWORD}",
            POSTGRES,
        )
        self.require_own_database()
        deadline = time.monotonic() + 120
        while not self._ready():
            assert time.monotonic() < deadline, "database did not start"
            time.sleep(0.5)
        self.psql(
            f"CREATE ROLE demo_owner LOGIN PASSWORD '{PASSWORD}';\n"
            f"CREATE ROLE demo_app LOGIN PASSWORD '{PASSWORD}';\n"
        )
        self.keys.mkdir(mode=0o777)
        os.chmod(self.keys, 0o777)
        docker(*self.cosign("generate-key-pair"))
        for version in REVISION:
            self.images[version] = self.build(version, version, sign=True)
        self.images["unsigned"] = self.build(
            "unsigned", "v2", sign=False, extra="unsigned"
        )
        self.images["other-commit"] = self.build(
            "other-commit",
            "v2",
            sign=True,
            extra="other-commit",
            signed_for="8" * 40,
        )
        self.images["mislabelled"] = self.build(
            "mislabelled", "v2", sign=True, extra="mislabelled", revision="9" * 40
        )

    def _ready(self) -> bool:
        return (
            subprocess.run(  # noqa: S603  # nosec B603
                [DOCKER, "exec", self.db, "pg_isready", "-h", "127.0.0.1"],
                capture_output=True,
            ).returncode
            == 0
        )

    def require_own_database(self) -> None:
        found = json.loads(docker("container", "inspect", self.db))[0]
        assert found["Config"]["Labels"]["dotmac.s1"] == self.id

    def build(
        self,
        tag: str,
        version: str,
        *,
        sign: bool,
        extra: str = "",
        revision: str = "",
        signed_for: str = "",
    ) -> str:
        reference = f"localhost:{self.port}/demo:{tag}"
        self.tags.append(reference)
        context = FIXTURE
        docker(
            "build",
            "-q",
            "-t",
            reference,
            "--label",
            f"dotmac.s1={self.id}",
            "--label",
            f"dotmac.s1.variant={extra or version}",
            "--build-arg",
            f"VERSION={version}",
            "--build-arg",
            f"REVISION={revision or REVISION[version]}",
            str(context),
        )
        docker("push", "-q", reference)
        digest = json.loads(docker("image", "inspect", reference))[0]["RepoDigests"]
        pinned = next(d for d in digest if d.startswith(f"localhost:{self.port}/"))
        if sign:
            docker(
                *self.cosign(
                    "sign",
                    "--key",
                    "/keys/cosign.key",
                    "-a",
                    f"commit={signed_for or REVISION[version]}",
                    "--tlog-upload=false",
                    "--allow-insecure-registry",
                    "--yes",
                    pinned,
                )
            )
        return pinned

    def psql(self, sql: str, database: str = "postgres") -> str:
        return docker(
            "exec",
            "-i",
            "-u",
            "postgres",
            self.db,
            "psql",
            "-X",
            "-q",
            "-At",
            "-v",
            "ON_ERROR_STOP=1",
            "-d",
            database,
            stdin=sql,
        )

    def stop(self) -> None:
        for app in self.environments:
            app.remove()
        for name in (self.db, self.registry):
            docker("rm", "-f", "-v", name, check=False)
        docker("network", "rm", self.network, check=False)
        for tag in self.tags:
            docker("image", "rm", "-f", tag, check=False)
        for pinned in self.images.values():
            docker("image", "rm", "-f", pinned, check=False)


class App:
    """One environment on the lab, with version 1 already running."""

    def __init__(self, lab: Lab, **settings: int) -> None:
        self.lab = lab
        number = len(lab.environments) + 1
        self.name = f"{lab.id}-{number}"
        self.db_name = f"demo_{number}"
        self.folder = lab.root / self.name
        self.state = self.folder / "state"
        self.values = self.folder / "values.env"
        self.proxy = self.folder / "route"
        self.routes = self.folder / "routes.log"
        self.settings = {
            "watch_seconds": 3,
            "ready_seconds": 30,
            "migrate_seconds": 45,
            "lock_wait_seconds": 0,
            "reserve_bytes": 1024 * 1024,
            "memory_reserve_bytes": 0,
            **settings,
        }
        self.ports = (_free_port(), _free_port())
        lab.environments.append(self)

    def start(self) -> App:
        lab = self.lab
        lab.require_own_database()
        self.folder.mkdir()
        lab.psql(
            f"CREATE DATABASE {self.db_name} OWNER demo_owner;\n"
            f"REVOKE CONNECT ON DATABASE {self.db_name} FROM PUBLIC;\n"
            f"GRANT CONNECT ON DATABASE {self.db_name} TO demo_app;\n"
            f"ALTER DATABASE {self.db_name} SET statement_timeout = '900s';\n"
        )
        lab.psql("GRANT USAGE ON SCHEMA public TO demo_app", self.db_name)
        self.write_values("none")
        (self.folder / "environment.toml").write_text(self._environment())
        server = self.folder / "server.toml"
        cosign = json.dumps([DOCKER, *lab.cosign()])
        server.write_text(
            f'state_dir = "{self.state}"\ndocker = "{DOCKER}"\n'
            f'backup_root = "{self.state / "backups"}"\n'
            f"[signer]\ncosign = {cosign}\n"
            'key = "/keys/cosign.pub"\n'
            'options = ["--allow-insecure-registry", "--insecure-ignore-tlog=true"]\n'
            f'[environments]\n"{self.name}" = "{self.folder}"\n'
        )
        engine = self.engine()
        # What already runs on the server before the first order.
        image = lab.images["v1"]
        docker(
            "run",
            "--rm",
            "--network",
            lab.network,
            "--env-file",
            str(self.values),
            image,
            "python",
            "/app/migrate.py",
            "upgrade",
        )
        release = engine._fetch(image, REVISION["v1"])
        running = str(engine._env_file(release, engine._resolve(release, {}, {})))
        engine._start_web(release, 0, env_file=running)
        engine._start_workers(release, running)
        engine.host.route(self.ports[0])
        engine.adopt(image, REVISION["v1"])
        return self

    def _environment(self) -> str:
        reload = json.dumps(["sh", "-c", f'cat "{self.proxy}" >> "{self.routes}"'])
        settings = "".join(f"{k} = {v}\n" for k, v in self.settings.items())
        return (
            f'product = "demo"\nvalues = "values.env"\nnetwork = "{self.lab.network}"\n'
            f'[database]\ncontainer = "{self.lab.db}"\nname = "{self.db_name}"\n'
            f"[web]\nports = [{self.ports[0]}, {self.ports[1]}]\n"
            f'[proxy]\nfile = "{self.proxy}"\nreload = {reload}\n'
            f"[settings]\n{settings}"
        )

    def write_values(self, broken: str) -> None:
        base = f"{PASSWORD}@{self.lab.db}:5432/{self.db_name}"
        self.values.write_text(
            f"DATABASE_URL=postgresql://demo_app:{base}\n"
            f"MIGRATION_DATABASE_URL=postgresql://demo_owner:{base}\n"
            f"BACKUP_DATABASE_URL=unused\nBREAK={broken}\nGREETING=hello\n"
        )

    def did(self, report: dict) -> dict:
        """The run behind a finish report."""
        assert report["result"] != "refused", report
        return self.engine().status()["run"]

    def engine(self, **kwargs: object) -> Engine:
        server = load_server(self.folder / "server.toml")
        return Engine(server, self.name, **kwargs)  # type: ignore[arg-type]

    def image(self, version: str) -> tuple[str, str]:
        return self.lab.images[version], REVISION.get(version, REVISION["v2"])

    def child(self, op: str, *args: str, kill: str = "") -> subprocess.CompletedProcess:
        """Run one order in its own process, killed at `step:point` when given."""
        return subprocess.run(  # noqa: S603  # nosec B603
            [
                sys.executable,
                __file__,
                str(self.folder / "server.toml"),
                self.name,
                kill,
                op,
                *args,
            ],
            capture_output=True,
            text=True,
            timeout=600,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )

    # ── what a person would see ──
    def command(
        self, order: str, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess:
        """The command a person types on the server."""
        return subprocess.run(  # noqa: S603  # nosec B603
            [
                sys.executable,
                "-m",
                "dotmac_deployment_foundation.cli",
                "app",
                order,
                "--server",
                str(self.folder / "server.toml"),
                "--env",
                self.name,
                *args,
            ],
            capture_output=True,
            text=True,
            input=stdin,
        )

    def route(self) -> str:
        return self.proxy.read_text().strip()

    def served(self) -> str:
        """The version answering through the route, or 'maintenance'."""
        line = self.route()
        if line == "return 503;":
            return "maintenance"
        port = self.ports.index(int(line.rstrip(";").rsplit(":", 1)[1]))
        project = f"{self.name}-web-{'ab'[port]}"
        (container,) = docker(
            "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"
        ).split()
        answer = docker(
            "exec",
            container,
            "python",
            "-c",
            "import urllib.request;"
            "print(urllib.request.urlopen('http://127.0.0.1:8000').read().decode())",
        )
        return str(json.loads(answer)["version"])

    def running_versions(self) -> list[str]:
        out = []
        for project in ("web-a", "web-b", "work"):
            ids = docker(
                "ps",
                "-q",
                "--filter",
                f"label=com.docker.compose.project={self.name}-{project}",
            ).split()
            for container in ids:
                env = json.loads(docker("container", "inspect", container))[0]
                version = next(
                    e.split("=", 1)[1]
                    for e in env["Config"]["Env"]
                    if e.startswith("APP_VERSION=")
                )
                out.append(f"{project.split('-')[0]}:{version}")
        return sorted(out)

    def heads(self) -> str:
        return self.lab.psql("SELECT version_num FROM alembic_version", self.db_name)

    def sql(self, sql: str) -> str:
        return self.lab.psql(sql, self.db_name)

    def databases(self) -> list[str]:
        return self.lab.psql(
            f"SELECT datname FROM pg_database WHERE datname LIKE '{self.db_name}%' "
            "ORDER BY 1"
        ).split()

    def leftovers(self) -> list[str]:
        """Trial, job and facts containers or networks that should be gone."""
        names = docker(
            "ps", "-a", "--filter", f"name={self.name}-", "--format", "{{.Names}}"
        ).split()
        found = [
            n
            for n in names
            if any(
                w in n
                for w in ("-trial", "-migrate", "-heads", "-facts", "-prepare-db")
            )
        ]
        return (
            found
            + docker(
                "network", "ls", "-q", "--filter", f"name={self.name}-trial"
            ).split()
        )

    def remove(self) -> None:
        for suffix in ("web-a", "web-b", "work", "trial-web"):
            ids = docker(
                "ps",
                "-a",
                "-q",
                "--filter",
                f"label=com.docker.compose.project={self.name}-{suffix}",
                check=False,
            ).split()
            if ids:
                docker("rm", "-f", "-v", *ids, check=False)
        for suffix in (
            "migrate",
            "heads",
            "facts",
            "prepare-db",
            "trial-db",
            "trial-migrate",
            "trial-check",
        ):
            docker("rm", "-f", "-v", f"{self.name}-{suffix}", check=False)
        docker("network", "rm", f"{self.name}-trial", check=False)
        # The next environment shares the server: a database no dataset names
        # would hold its backups.
        for name in self.lab.psql("SELECT datname FROM pg_database").split():
            if name == self.db_name or name.startswith(f"{self.db_name}_"):
                self.lab.psql(f"DROP DATABASE {name} WITH (FORCE)")


def _child() -> None:
    server, name, kill, op, *args = sys.argv[1:]

    def hook(step: str, point: str) -> None:
        if f"{step}:{point}" == kill:
            os.kill(os.getpid(), signal.SIGKILL)

    engine = Engine(load_server(Path(server)), name, hook=hook)
    print(json.dumps(getattr(engine, op)(*args)))


if __name__ == "__main__":
    _child()
