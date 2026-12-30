"""Docker, the database container, the proxy file. Nothing here decides anything.

Tool output goes to the log file in the state folder; a refusal names the act and
the exit code only.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 -- argv lists, shell=False
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..errors import PreconditionFailed, StepFailed
from .config import Environment, Server
from .journal import write_private
from .release import FACTS_PATH, IMAGE, REVISION_LABEL


class Host:
    def __init__(self, server: Server, env: Environment, log: Path) -> None:
        self.server = server
        self.env = env
        self.log = log

    # ── processes ──
    def run(
        self,
        what: str,
        *argv: str,
        seconds: int = 300,
        stdin: str | None = None,
        variables: Mapping[str, str] | None = None,
        check: bool = True,
        inherit: bool = True,
        merge: bool = False,
    ) -> tuple[int, str]:
        base = dict(os.environ)
        if not inherit:
            base = {
                k: v
                for k, v in base.items()
                if k in ("PATH", "HOME", "TMPDIR") or k.startswith(("DOCKER_", "XDG_"))
            }
        fd = os.open(self.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "ab") as log:
            try:
                done = subprocess.run(  # noqa: S603  # nosec B603
                    argv,
                    input=stdin.encode() if stdin is not None else None,
                    stdin=subprocess.DEVNULL if stdin is None else None,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT if merge else log,
                    env={**base, **(variables or {})},
                    timeout=seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                if check:
                    raise StepFailed(what, f"took more than {seconds}s") from None
                return 124, ""
            except OSError as exc:
                raise StepFailed(what, f"cannot run: {exc.strerror}") from None
            if merge:  # the server's log keeps it all the same
                log.write(done.stdout)
        if check and done.returncode != 0:
            raise StepFailed(
                what,
                f"exited {done.returncode}; its output is in {self.log.name}",
                exit_code=done.returncode,
            )
        return done.returncode, done.stdout.decode("utf-8", "replace")

    def docker(self, what: str, *args: str, **options: Any) -> tuple[int, str]:
        return self.run(what, self.server.docker, *args, **options)

    # ── images ──
    def verify_signature(self, image: str, source_commit: str) -> None:
        """Signed by our build, and signed for this commit."""
        signer = self.server.signer
        who = (
            ("--key", signer.key, "-a", f"commit={source_commit}")
            if signer.key
            else (
                "--certificate-identity",
                signer.identity,
                "--certificate-oidc-issuer",
                signer.issuer,
                "--certificate-github-workflow-sha",
                source_commit,
            )
        )
        code, _ = self.run(
            "signature",
            *signer.cosign,
            "verify",
            *who,
            *signer.options,
            image,
            check=False,
        )
        if code != 0:
            raise PreconditionFailed(
                "the image carries no signature this server accepts",
                code="signature",
            )

    def image(self, reference: str) -> dict[str, Any] | None:
        code, out = self.docker(
            "reading the image", "image", "inspect", reference, check=False
        )
        return json.loads(out)[0] if code == 0 else None

    def fetch(self, image: str, source_commit: str, facts: Path) -> None:
        """Check the signature in the registry, only then pull; check the label
        and copy the facts out. Nothing unsigned reaches the image store."""
        if not IMAGE.match(image):
            raise PreconditionFailed("an image is named by digest", code="not_a_digest")
        self.verify_signature(image, source_commit)
        self.docker("pull", "pull", "-q", image, seconds=1800)
        found = self.image(image)
        labels = ((found or {}).get("Config") or {}).get("Labels") or {}
        if labels.get(REVISION_LABEL) != source_commit:
            raise PreconditionFailed(
                "the image was not built from the ordered commit", code="label"
            )
        facts.mkdir(mode=0o700, parents=True, exist_ok=True)
        name = f"{self.env.name}-facts"
        self.remove(name)
        self.docker("reading the image", "create", "--name", name, image)
        try:
            self.docker("reading the image", "cp", f"{name}:{FACTS_PATH}/.", str(facts))
        finally:
            self.remove(name)

    # ── the trial's network ──
    def create_trial_network(self, name: str) -> None:
        """No way out: no route beyond it, and no address of this server on it
        (`isolated`; Docker 28 or newer, an older one refuses)."""
        self.docker(
            "trial network",
            "network",
            "create",
            "--internal",
            "--opt",
            "com.docker.network.bridge.gateway_mode_ipv4=isolated",
            name,
        )

    # ── containers ──
    def start_job(
        self,
        name: str,
        image: str,
        command: Sequence[str],
        *,
        env_file: Path,
        network: str,
        limits: Sequence[str],
    ) -> None:
        self.remove(name)
        self.docker(
            "start job",
            "run",
            "-d",
            "--name",
            name,
            "--label",
            f"dotmac.env={self.env.name}",
            "--network",
            network,
            "--env-file",
            str(env_file),
            "-e",
            f"PGAPPNAME={name}",
            *limits,
            image,
            *command,
        )

    def inspect(self, container: str) -> dict[str, Any] | None:
        code, out = self.docker(
            "reading a container", "container", "inspect", container, check=False
        )
        return json.loads(out)[0] if code == 0 else None

    def wait_job(self, name: str, seconds: int) -> int | None:
        """The exit code, or None when it is still running at the limit."""
        deadline = time.monotonic() + seconds
        while True:
            found = self.inspect(name)
            if found is None:
                raise StepFailed("job", f"{name} is gone")
            if found["State"]["Status"] in ("exited", "dead"):
                return int(found["State"]["ExitCode"])
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.3)

    def job_output(self, name: str, *, both: bool = False) -> str:
        """`both` for a complaint, which a tool writes to the error stream."""
        return self.docker("job output", "logs", name, merge=both)[1]

    def remove(self, *containers: str) -> None:
        for name in containers:
            self.docker("remove", "rm", "-f", "-v", name, check=False, seconds=180)

    def compose(
        self,
        project: str,
        file: Path,
        variables: Mapping[str, str],
        *args: str,
        seconds: int = 600,
    ) -> str:
        return self.docker(
            "compose",
            "compose",
            "-p",
            project,
            "-f",
            str(file),
            # A `.env` beside the file and this process's own variables are not
            # part of the image: neither is interpolated.
            "--env-file",
            os.devnull,
            *args,
            variables=variables,
            inherit=False,
            seconds=seconds,
        )[1]

    def containers(self, project: str, service: str = "") -> list[str]:
        filters = ["--filter", f"label=com.docker.compose.project={project}"]
        if service:
            filters += ["--filter", f"label=com.docker.compose.service={service}"]
        return self.docker("list", "ps", "-a", "-q", *filters)[1].split()

    def stop_project(self, project: str, grace: int) -> None:
        for container in self.containers(project):
            self.docker(
                "stop", "stop", "-t", str(grace), container, seconds=grace + 120
            )

    def remove_project(self, project: str, grace: int) -> None:
        self.stop_project(project, grace)
        self.remove(*self.containers(project))

    def runs(self, project: str, service: str, image_id: str) -> bool:
        """Whether the service's containers were made from that exact image."""
        found = [self.inspect(c) for c in self.containers(project, service)]
        return bool(found) and all(
            f is not None and f["Image"] == image_id for f in found
        )

    def healthy(
        self, project: str, service: str, probe: Sequence[str], image_id: str
    ) -> bool:
        """Running the exact image, never restarted, and its probe passes."""
        containers = self.containers(project, service)
        if not containers:
            return False
        for container in containers:
            found = self.inspect(container)
            if (
                found is None
                or not found["State"]["Running"]
                or found["State"]["Restarting"]
                or found["RestartCount"] != 0
                or found["Image"] != image_id
            ):
                return False
            code, _ = self.docker(
                "probe", "exec", container, *probe, check=False, seconds=60
            )
            if code != 0:
                return False
        return True

    # ── the database ──
    def psql(
        self,
        sql: str,
        *,
        database: str = "postgres",
        container: str = "",
        seconds: int = 300,
        one_transaction: bool = False,
        user: str = "",
    ) -> str:
        return self.docker(
            "database",
            "exec",
            "-i",
            "-u",
            "postgres",
            container or self.env.db_container,
            "psql",
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
            *(("-1",) if one_transaction else ()),
            "--no-password",
            "-U",
            user or self.env.db_user,
            "-d",
            database,
            stdin=sql,
            seconds=seconds,
        )[1].strip()

    def schema(self) -> str:
        """The schema as text, without pg_dump's random per-run lines."""
        out = self.docker(
            "reading the schema",
            "exec",
            "-u",
            "postgres",
            self.env.db_container,
            "pg_dump",
            "--no-password",
            "--schema-only",
            "-U",
            self.env.db_user,
            "-d",
            self.env.db_name,
        )[1]
        return "\n".join(
            line
            for line in out.splitlines()
            if not line.startswith(("\\restrict", "\\unrestrict", "--"))
        )

    def memory_available(self) -> int:
        """Of the Docker host: a container sees the host's own figure."""
        out = self.docker(
            "reading memory", "exec", self.env.db_container, "cat", "/proc/meminfo"
        )[1]
        for line in out.splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
        raise StepFailed("memory", "the available memory cannot be read")

    # ── the proxy ──
    def route(self, port: int | None) -> None:
        """Send pages to `port`, or show the maintenance answer."""
        upstream = f"proxy_pass http://{self.env.proxy_upstream}:{port};\n"
        line = upstream if port else "return 503;\n"
        write_private(self.env.proxy_file, line)
        os.chmod(self.env.proxy_file, 0o644)
        self.run("proxy reload", *self.env.proxy_reload, seconds=60)
