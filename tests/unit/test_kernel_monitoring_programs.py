"""The log set-up in real processes, whatever order logging is configured in.

The secrets are invented. Nothing leaves the loopback interface.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.start_limit import APPLICATION_START_SECONDS

ROOT = Path(__file__).resolve().parents[2]
SECRET = "Sunny-" + "Lagos-88"
TOKEN = "Zq7" + "canaryTokenValue0123456789AbC"

COMMON = f"""
import logging, sys, warnings
from dotmac_kernel.monitoring import MonitoringSettings, setup_monitoring
SECRET, TOKEN = {SECRET!r}, {TOKEN!r}
SETTINGS = MonitoringSettings(service_name="svc")

def leak():
    local_secret = SECRET
    logging.getLogger("t").warning("value %s", SECRET)
    logging.getLogger("t").warning(f"value {{SECRET}}")
    own = logging.getLogger("own")
    own.addHandler(logging.StreamHandler())
    own.propagate = False
    own.error("own %s", SECRET)
    warnings.warn("bad " + SECRET)
    try:
        raise ValueError(SECRET)
    except ValueError:
        logging.getLogger("t").exception("work failed")
"""


def _env(tmp_path: Path) -> dict[str, str]:
    path = [str(p) for p in sorted((ROOT / "packages").glob("*/src"))]
    env = dict(os.environ)
    # Unstated is production, where the reference app needs a proxy and limits.
    env.setdefault("ENVIRONMENT", "test")
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), *path, str(ROOT)])
    return env


def _write(tmp_path: Path, name: str, body: str) -> None:
    (tmp_path / name).write_text(COMMON + textwrap.dedent(body))


def _check(output: str, *, expect: str = "work failed") -> list[str]:
    for secret in (SECRET, TOKEN):
        assert secret not in output, output
    assert expect in output, output
    return output.splitlines()


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _fetch(port: int, path: str) -> None:
    for _ in range(200):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5)
            return
        except urllib.error.HTTPError:
            return
        except OSError:
            time.sleep(0.1)
    raise AssertionError("the server did not answer")


@pytest.mark.parametrize(
    "order",
    [
        "setup_monitoring(None, SETTINGS)\nimport app.main\nleak()",
        "import app.main\nsetup_monitoring(app.main.app, SETTINGS)\nleak()",
        # create_app alone: its own `setup_logging` is closed too.
        "import app.main\nleak()",
    ],
    ids=["before", "after", "create_app-only"],
)
def test_create_app_in_either_order(tmp_path: Path, order: str) -> None:
    _write(tmp_path, "run.py", order)
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(tmp_path / "run.py")],
        env=_env(tmp_path),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=APPLICATION_START_SECONDS,
    )
    assert done.returncode == 0, done.stderr
    _check(done.stdout + done.stderr)


WEB = """
from fastapi import FastAPI
app = FastAPI()

@app.get("/reset/{code}")
def reset(code: str):
    leak()
    raise RuntimeError(SECRET)

setup_monitoring(app, SETTINGS)
"""


def _serve(tmp_path: Path, command: list[str], port: int) -> str:
    log = tmp_path / "out.log"
    with log.open("w") as sink:
        process = subprocess.Popen(  # noqa: S603
            command, env=_env(tmp_path), cwd=tmp_path, stdout=sink, stderr=sink
        )
        try:
            _fetch(port, f"/reset/{TOKEN}?p={SECRET}")
            time.sleep(0.5)
        finally:
            process.terminate()
            process.wait(timeout=30)
    return log.read_text()


def test_uvicorn_run_with_an_app_object(tmp_path: Path) -> None:
    port = _port()
    _write(
        tmp_path,
        "web.py",
        WEB + f'\nimport uvicorn\nuvicorn.run(app, host="127.0.0.1", port={port})\n',
    )
    out = _serve(tmp_path, [sys.executable, str(tmp_path / "web.py")], port)
    _check(out)
    assert "RuntimeError" in out


@pytest.mark.parametrize("preload", [[], ["--preload"]], ids=["plain", "preload"])
def test_gunicorn(tmp_path: Path, preload: list[str]) -> None:
    pytest.importorskip("gunicorn")
    port = _port()
    _write(tmp_path, "web.py", WEB)
    command = [
        sys.executable,
        "-m",
        "gunicorn",
        "web:app",
        "--bind",
        f"127.0.0.1:{port}",
        "--worker-class",
        "uvicorn.workers.UvicornWorker",
        "--access-logfile",
        "-",
        *preload,
    ]
    _check(_serve(tmp_path, command, port))


WORKER = """
from celery import Celery, signals

app = Celery("tasks_app", broker="memory://")
setup_monitoring(None, SETTINGS, "worker")

@app.task(name="billing.charge")
def charge(secret):
    print(secret)
    leak()
    raise KeyError(secret)

@signals.worker_ready.connect
def send(**_):
    charge.delay(SECRET)
"""


@pytest.mark.parametrize("pool", ["solo", "prefork"])
def test_a_real_celery_worker(tmp_path: Path, pool: str) -> None:
    pytest.importorskip("celery")
    _write(tmp_path, "tasks_app.py", WORKER)
    log = tmp_path / "out.log"
    with log.open("w") as sink:
        worker = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "tasks_app",
                "worker",
                "--loglevel=INFO",
                f"--pool={pool}",
                "--concurrency=1",
            ],
            env=_env(tmp_path),
            cwd=tmp_path,
            stdout=sink,
            stderr=sink,
        )
        try:
            # The last line of a failed task is Celery's own.
            for _ in range(600):
                if '"celery.app.trace"' in log.read_text():
                    break
                time.sleep(0.1)
        finally:
            worker.terminate()
            try:
                worker.wait(timeout=20)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
    lines = _check(log.read_text(), expect="task failed")
    failed = [json.loads(x) for x in lines if '"task failed"' in x]
    assert failed[0]["task_name"] == "billing.charge"
    assert failed[0]["exception"].startswith("KeyError")
