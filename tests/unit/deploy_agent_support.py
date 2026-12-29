# ruff: noqa: S103
"""A made-up control plane, a stand-in for the engine's command line, and
stand-ins for docker and cosign. The engine stand-in keeps the same `status`
shape as the real one (`current`, `previous`, `prepared`, `run`).
"""

from __future__ import annotations

import base64
import json
import os
import stat
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dotmac_deploy_agent import keys
from dotmac_deploy_agent.agent import Agent
from dotmac_deploy_agent.cli import build
from dotmac_deploy_agent.config import ServerFile, load
from dotmac_deploy_agent.keys import ServerKey
from dotmac_deploy_agent.refusal import Refusal

SERVER_ID = str(uuid.UUID(int=7))
OLD = "registry.example/app@sha256:" + "1" * 64
NEW = "registry.example/app@sha256:" + "2" * 64
COMMIT = "a" * 40
SECRET_TEXT = "made-up-secret-in-tool-output"

ENGINE = r"""
import json, os, sys, time
args = sys.argv[1:]
root = os.environ["FAKE_ENGINE"]
order = args[1]
env = args[args.index("--env") + 1]
with open(os.path.join(root, "calls"), "a") as calls:
    calls.write(json.dumps(args) + "\n")
path = os.path.join(root, env + ".json")
def read():
    with open(path) as handle:
        return json.load(handle)
def write(state):
    with open(path + ".part", "w") as handle:
        json.dump(state, handle)
    os.replace(path + ".part", path)
state = read()
if order == "status":
    print(json.dumps(state))
    raise SystemExit(0)
mode_path = os.path.join(root, "mode")
mode = open(mode_path).read() if os.path.exists(mode_path) else ""
print("made-up-secret-in-tool-output", file=sys.stderr)
ORIGINAL = "carry-out"
if order == ORIGINAL:
    request = json.load(sys.stdin)
    operation, fields = request["operation"], request["fields"]
else:
    operation, fields = order.replace("-", "_"), {}
    if "--image" in args:
        fields = {"image": args[args.index("--image") + 1]}
with open(os.path.join(root, "requests"), "a") as handle:
    handle.write(json.dumps([operation, fields]) + "\n")

def say(document):
    print(json.dumps(document), flush=True)

def running():
    run = state["run"] or {}
    if run.get("status") in ("needs-choice", "restoring"):
        return ""
    return state["current"]["image"] if state["current"] else ""

def finish(result, **more):
    run = state["run"] or {}
    kept = state.get("restorable") or {}
    report = {
        "result": result,
        "database_changed": bool(run) and run.get("database") == "changed",
        "running_image": running(),
        "backup_ref": kept.get("ref", ""),
        "backup_at": kept.get("backup_at"),
        "reopened_at": kept.get("reopened_at"),
        "restore_loses_work_since": kept.get("backup_at"),
        "confirm_by": (state.get("confirm") or {}).get("by"),
        **more,
    }
    if mode.startswith("database:") and report["result"] != "refused":
        said = mode.split(":", 1)[1]
        report.update(database=said, database_changed=True)
    if order == ORIGINAL:
        say({"finish": report})
    else:
        print(json.dumps(report))
    raise SystemExit(0)

def refuse(code):
    finish("refused", code=code, database_changed=False)

if mode.startswith("refuse:"):
    refuse(mode.split(":", 1)[1])
if operation in ("back_up", "rehearse_backup"):
    refuse("unsupported")
if operation == "confirm":
    if not state.get("confirm"):
        refuse("nothing_to_confirm")
    state["confirm"] = None
    write(state)
    finish("succeeded")
if operation == "resume" and state.get("confirm"):
    image = state["confirm"]["image"]
    state["confirm_expired"] = {"image": image, "at": int(time.time())}
    state["current"], state["confirm"] = state["previous"], None
    write(state)
    finish("succeeded")
if operation in ("prepare", "deploy", "go_back", "try_again", "restore"):
    expected = fields.get("expected_running_image")
    if order == ORIGINAL and expected != running():
        refuse("running_image")
record = lambda image: {"image": image}
if operation == "adopt":
    state["current"] = record(fields["image"])
    write(state)
    print(json.dumps(state["current"]))
elif operation == "prepare":
    measured = {"backup": 1.0}
    state["prepared"] = {
        "id": "p1", "image": fields["image"], "closed": False,
        "at": int(time.time()), "measured": measured, "free_space": 5,
    }
    write(state)
    shown = {"prepare_id": "p1", "closes_app": False, "free_space": 5}
    finish("succeeded", measured=measured, **shown)
elif operation in ("deploy", "go_back", "try_again", "resume"):
    if operation == "resume":
        run = state["run"]
        if run["status"] not in ("running", "restoring"):
            words = {"done": "succeeded", "needs-choice": "needs_choice"}
            finish(words.get(run["status"], "went_back"))
    else:
        image = fields.get("image") or state["previous"]["image"]
        run = {
            "id": os.urandom(4).hex(), "status": "running", "database": "unchanged",
            "old": state["current"], "target": record(image),
        }
        state["run"] = run
    for step in ("backup", "migrate", "switch"):
        run["step"] = step
        write(state)
        say({"step": step, "state": "started"})
        time.sleep(float(os.environ.get("FAKE_STEP_SECONDS", "0.05")))
        if mode == "die:" + step and operation != "resume":
            os.kill(os.getpid(), 9)
        say({"step": step, "state": "done"})
    if mode == "late-refusal":
        finish("refused", code="busy")
    run["database"] = "changed"
    if operation != "go_back":
        now = int(time.time())
        kept = {"ref": "backup-1", "backup_at": now, "reopened_at": now}
        state["restorable"] = kept
    if mode == "fail":
        run["status"] = "failed"
        write(state)
        finish("went_back")
    if mode == "needs-choice":
        run["status"] = "needs-choice"
        write(state)
        finish("needs_choice")
    run["status"] = "done"
    wait = fields.get("confirm_seconds")
    if operation == "deploy" and wait:
        by = int(time.time()) + wait
        state["confirm"] = {"by": by, "image": run["target"]["image"]}
    state["previous"], state["current"] = state["current"], run["target"]
    write(state)
    finish("succeeded")
elif operation == "restore":
    if fields.get("backup_ref") not in (None, state["restorable"]["ref"]):
        refuse("backup_ref")
    run = state["run"]
    state["current"] = run["old"]
    run.update(id=os.urandom(4).hex(), status="restored", database="changed")
    write(state)
    finish("succeeded")
else:
    refuse("unsupported")
"""

DOCKER = r"""
import json, os, sys
root = os.environ["FAKE_ENGINE"]
args = sys.argv[1:]
with open(os.path.join(root, "docker-calls"), "a") as calls:
    calls.write(json.dumps(args) + "\n")
if args[:2] == ["image", "inspect"]:
    path = os.path.join(root, "label")
    label = open(path).read() if os.path.exists(path) else "a" * 40
    number = os.path.join(root, "build")
    build = open(number).read() if os.path.exists(number) else "2"
    labels = {"org.opencontainers.image.revision": label}
    if build:
        labels["io.dotmac.agent.build"] = build
    print(json.dumps([{"Config": {"Labels": labels}}]))
elif args[0] == "cp":
    with open(os.path.join(root, "new-agent.py")) as source:
        body = source.read()
    with open(args[2], "w") as target:
        target.write(body)
"""

# cosign verify --key <key> -a commit=<sha> <image>: one file holds the signatures.
COSIGN = r"""
import json, os, sys
args = sys.argv[1:]
with open(os.path.join(os.environ["FAKE_ENGINE"], "signatures")) as handle:
    signed = json.load(handle)
key = args[args.index("--key") + 1]
commit = args[args.index("-a") + 1]
ours = signed.get(args[-1]) == key and commit == "commit=" + "a" * 40
raise SystemExit(0 if ours else 1)
"""


def _program(path: Path, body: str) -> str:
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class ControlPlane:
    """Signs orders, takes signed reports, and can be switched off."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.server_public: bytes | None = None
        self.orders: list[dict[str, str]] = []
        self.reports: list[dict] = []
        self.contacts: list[dict] = []
        self.away = False
        self.skew = 0.0
        self.refuse_reports = 0
        self.number = 0

    def order(self, operation: str, **changes: object) -> dict[str, str]:
        self.number += 1
        now = datetime.now(UTC)
        puts = operation in ("prepare", "deploy", "try_again")
        agent = operation == "update_agent"
        deploys = operation in ("deploy", "try_again")
        document = {
            "schema": "dotmac.deployment-order/v1",
            "server_id": SERVER_ID,
            "order_number": self.number,
            "deployment_id": "" if agent else str(uuid.uuid4()),
            "environment": "" if agent else "erp",
            "operation": operation,
            "image": NEW if puts or agent else None,
            "source_commit": COMMIT if puts or agent else None,
            "expected_running_image": None if agent else OLD,
            "desired_revision": 1,
            "values": {},
            "prepare_id": "p1" if deploys else None,
            "closes_app": False if deploys else None,
            "confirm_seconds": 0 if deploys else None,
            "backup_ref": "backup-1" if operation == "restore" else None,
            "issued_at": now.isoformat(),
            "not_after": (now + timedelta(minutes=15)).isoformat(),
            **changes,
        }
        return self.sign(document)

    def sign(
        self, document: dict, key: Ed25519PrivateKey | None = None
    ) -> dict[str, str]:
        payload = json.dumps(document).encode()
        signature = (key or self.key).sign(keys.ORDER_DOMAIN + payload)
        return {
            "payload": base64.b64encode(payload).decode(),
            "signature": base64.b64encode(signature).decode(),
        }

    def post(self, path: str, headers: dict, body: bytes) -> tuple[int, bytes]:
        if self.away:
            raise Refusal("cp_unreachable")
        if path == "/agent/v1/enrol":
            data = json.loads(body)
            self.server_public = base64.b64decode(data["public_key"])
            reply = {
                "server_id": SERVER_ID,
                "order_keys": [base64.b64encode(self.public).decode()],
            }
            return 200, json.dumps(reply).encode()
        assert self.server_public is not None
        signed = (
            keys.REQUEST_DOMAIN
            + "\n".join(
                (
                    "POST",
                    path,
                    headers["X-Dotmac-Time"],
                    __import__("hashlib").sha256(body).hexdigest(),
                )
            ).encode()
        )
        Ed25519PublicKey.from_public_bytes(self.server_public).verify(
            base64.b64decode(headers["X-Dotmac-Signature"]), signed
        )
        if path == "/agent/v1/poll":
            self.contacts.append(json.loads(body))
            return 200, json.dumps({"orders": self.orders}).encode()
        if self.refuse_reports:
            return self.refuse_reports, b""
        kind = path.rsplit("/", 1)[1]
        self.reports.append({"kind": kind, **json.loads(body)})
        return 200, b""

    def finishes(self) -> list[tuple[str, str | None]]:
        return [(r["result"], r["code"]) for r in self.reports if r["kind"] == "finish"]


class Bench:
    """One server folder: the root-owned file (here, ours) and its stand-ins."""

    def __init__(self, root: Path, monkeypatch: object) -> None:
        self.root = root
        monkeypatch.setenv("FAKE_ENGINE", str(root))  # type: ignore[attr-defined]
        self.etc = root / "etc"
        self.etc.mkdir(mode=0o755)
        self.envs = root / "envs" / "erp"
        self.envs.mkdir(parents=True, mode=0o755)
        (self.envs / "environment.toml").write_text("product = 'erp'\n")
        self.cp = ControlPlane()
        self.engine = _program(root / "engine", ENGINE)
        self.docker = _program(root / "docker", DOCKER)
        self.cosign = _program(root / "cosign", COSIGN)
        self.signatures({})
        self.state(current={"image": OLD, "closed": False})
        self.path = self.etc / "server.toml"
        self.path.write_text(
            f'state_dir = "{root / "state"}"\ndocker = "{self.docker}"\n'
            f'[signer]\ncosign = ["{self.cosign}"]\nkey = "our-build.pub"\n'
            f'[environments]\nerp = "{self.envs}"\n'
            f'[agent]\ncp_url = "https://cp.example.invalid"\n'
            f'server_id = "{SERVER_ID}"\nengine = ["{self.engine}"]\n'
            'runner = "process"\n'
            f'order_keys = ["{base64.b64encode(self.cp.public).decode()}"]\n'
        )
        os.chmod(self.path, 0o600)
        (root / "state").mkdir(mode=0o700)

    def key(self) -> ServerKey:
        folder = self.server.agent_dir
        folder.parent.mkdir(exist_ok=True)
        return ServerKey(folder, create=True)

    @property
    def server(self) -> ServerFile:
        return load(self.path, owner_uid=os.getuid())

    def agent(self) -> Agent:
        self.key()
        agent = build(self.server, self.cp)
        self.cp.server_public = agent.client.key.public
        return agent

    def requests(self) -> list[list]:
        return self.calls("requests")

    def current(self, env: str = "erp") -> str:
        return json.loads((self.root / f"{env}.json").read_text())["current"]["image"]

    def state(self, env: str = "erp", **parts: object) -> None:
        state = {"current": None, "previous": None, "prepared": None, "run": None}
        (self.root / f"{env}.json").write_text(json.dumps({**state, **parts}))

    def mode(self, value: str) -> None:
        (self.root / "mode").write_text(value)

    def signatures(self, signed: dict[str, str]) -> None:
        (self.root / "signatures").write_text(json.dumps(signed))

    def calls(self, name: str = "calls") -> list[list[str]]:
        path = self.root / name
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def changes(self) -> list[list[str]]:
        return [c for c in self.calls() if c[1] != "status"]

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.requests()]
