# script-kind: developer-check
"""A stand-in control plane for the practice server, and the person's commands.

It runs the real deployment-control service on SQLite and adds only what the
control plane will add: the agent's HTTP routes, signing, and the one-time code.
It listens on the Mac's loopback only. The person's commands work on the same
files and have no HTTP route, so the practice server cannot reach them. Not for
any real server: no sign-in and no second step (`second_step_done` is stated).

    python control_plane.py serve | register NAME | confirm NAME --fingerprint F
        | target NAME SERVER | order NAME OPERATION [--version V] | show NAME
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import secrets
import ssl
import sys
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import dotmac_deployment_control as control
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Base
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

PORT = 8127
ORDER_DOMAIN = b"dotmac.deployment-order/v1\n"
REQUEST_DOMAIN = b"dotmac.agent-request/v1\n"
CODE_SECONDS = 900
PERSON = {"actor_ref": "practice-person", "second_step_done": True}
KERNEL_TABLES = {
    "platform_idempotency_records",
    "platform_audit_events",
    "platform_admins",
    "platform_outbox_events",
}


def fingerprint(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def cmd() -> str:
    return uuid.uuid4().hex


class Practice:
    def __init__(self, state: Path) -> None:
        self.state = state
        self.order_key = Ed25519PrivateKey.from_private_bytes(
            (state / "order.key").read_bytes()
        )
        self.public = self.order_key.public_key().public_bytes(
            Encoding.Raw, PublicFormat.Raw
        )
        install_audit_actions(AuditActionRegistry.from_manifests([control.module]))
        self.engine = create_engine(
            f"sqlite:///{state / 'cp.db'}", connect_args={"timeout": 30}
        )

        @event.listens_for(self.engine, "connect")
        def _attach(connection, _record):
            connection.isolation_level = None
            connection.execute(f"ATTACH DATABASE '{state / 'cp-mod.db'}' AS mod_deploy")

        @event.listens_for(self.engine, "begin")
        def _begin(connection):
            connection.exec_driver_sql("BEGIN")

        Base.metadata.create_all(
            self.engine,
            tables=[
                t
                for t in Base.metadata.tables.values()
                if t.schema == "mod_deploy" or t.name in KERNEL_TABLES
            ],
        )

    # ── the few facts the module does not keep ──
    def book(self) -> dict:
        path = self.state / "book.json"
        if path.exists():
            return json.loads(path.read_text())
        return {"codes": {}, "keys": {}, "servers": {}, "targets": {}}

    def keep(self, book: dict) -> None:
        path = self.state / "book.json"
        part = path.with_suffix(".part")
        part.write_text(json.dumps(book, indent=1))
        part.replace(path)

    # ── the agent's routes ──
    def enrol(self, data: dict) -> tuple[int, dict]:
        book = self.book()
        digest = hashlib.sha256(str(data.get("code", "")).encode()).hexdigest()
        held = book["codes"].pop(digest, None)
        if held is None or held["expires"] < time.time():
            return 409, {}
        book["keys"][held["server_id"]] = data["public_key"]
        self.keep(book)
        key = base64.b64encode(self.public).decode()
        return 200, {"server_id": held["server_id"], "order_keys": [key]}

    def proven(self, path: str, headers, body: bytes) -> uuid.UUID | None:
        server = headers.get("X-Dotmac-Server", "")
        public = self.book()["keys"].get(server)
        try:
            at = int(headers["X-Dotmac-Time"])
            signed = (
                REQUEST_DOMAIN
                + "\n".join(
                    ("POST", path, str(at), hashlib.sha256(body).hexdigest())
                ).encode()
            )
            Ed25519PublicKey.from_public_bytes(base64.b64decode(public)).verify(
                base64.b64decode(headers["X-Dotmac-Signature"]), signed
            )
        except Exception:  # any failure is the same refusal
            return None
        return uuid.UUID(server) if abs(time.time() - at) < 300 else None

    def envelope(self, order) -> dict[str, str]:
        payload = json.dumps(order.as_mapping()).encode()
        signature = self.order_key.sign(ORDER_DOMAIN + payload)
        return {
            "payload": base64.b64encode(payload).decode(),
            "signature": base64.b64encode(signature).decode(),
        }

    def agent(self, path: str, server: uuid.UUID, data: dict) -> tuple[int, dict]:
        with Session(self.engine, autoflush=False) as db:
            view = control.get_server(db, server)
            if view is None or view.status != "active":
                return 503, {}  # not confirmed yet: tried again
            reply: dict = {}
            if path == "/agent/v1/poll":
                control.record_server_contact(
                    db, control.ContactReport(server_id=server, **data)
                )
                waiting = control.pending_orders(db, server)
                reply = {"orders": [self.envelope(o) for o in waiting]}
            elif path == "/agent/v1/reports/step":
                data["time"] = datetime.fromisoformat(data["time"])
                control.report_step(db, control.StepReport(server_id=server, **data))
            elif path == "/agent/v1/reports/finish":
                for name in (
                    "backup_time",
                    "reopened_at",
                    "restore_loses_work_since",
                    "confirm_by",
                ):
                    if data.get(name):
                        data[name] = datetime.fromisoformat(data[name])
                control.finish_deployment(
                    db, control.FinishReport(server_id=server, **data)
                )
            else:
                return 503, {}
            db.commit()
            return 200, reply

    def serve(self) -> None:
        practice = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                data: dict = {}
                try:
                    data = json.loads(body)
                    if self.path == "/agent/v1/enrol":
                        status, reply = practice.enrol(data)
                    elif server := practice.proven(self.path, self.headers, body):
                        status, reply = practice.agent(self.path, server, data)
                    else:
                        status, reply = 401, {}
                except control.DeploymentControlError as refused:
                    print(f"refused {self.path}: {refused}", flush=True)
                    status, reply = 409, {}
                except Exception as failed:  # try again later
                    print(f"error {self.path}: {failed!r}", flush=True)
                    status, reply = 503, {}
                quiet = self.path == "/agent/v1/poll" and status == 200
                if not quiet or reply.get("orders"):
                    told = data.get("step") or data.get("result") or ""
                    state = data.get("state") or data.get("code") or ""
                    print(f"{self.path} {status} {told} {state}", flush=True)
                said = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

            def log_message(self, *args: object) -> None:
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.state / "cp.pem", self.state / "cp.key")
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
        print(f"stand-in control plane on https://127.0.0.1:{PORT}", flush=True)
        httpd.serve_forever()

    # ── what a person does ──
    def register(self, db: Session, args) -> None:
        view = control.register_server(
            db, control.RegisterServerCommand(cmd(), args.name, **PERSON)
        )
        code = secrets.token_urlsafe(18)
        book = self.book()
        book["servers"][args.name] = str(view.id)
        book["codes"][hashlib.sha256(code.encode()).hexdigest()] = {
            "server_id": str(view.id),
            "expires": time.time() + CODE_SECONDS,
        }
        self.keep(book)
        print(f"code {code}")
        print(f"order key {fingerprint(self.public)}")

    def confirm(self, db: Session, args) -> None:
        book = self.book()
        server = book["servers"][args.name]
        public = book["keys"].get(server)
        if public is None:
            raise SystemExit("that server has not presented a key yet")
        own = fingerprint(base64.b64decode(public))
        if args.fingerprint != own:
            raise SystemExit(f"refused: the key presented is {own}")
        view = control.get_server(db, uuid.UUID(server))
        control.confirm_server(
            db,
            control.ConfirmServerCommand(
                cmd(), view.id, public, view.record_version, **PERSON
            ),
        )
        print(f"confirmed {args.name} with key {own}")

    def target(self, db: Session, args) -> None:
        book = self.book()
        view = control.register_target(
            db,
            control.RegisterTargetCommand(
                cmd(), args.name, "practice", "demo", "practice"
            ),
        )
        view = control.set_desired_state(
            db,
            control.SetDesiredStateCommand(
                cmd(),
                view.id,
                control.DesiredDeployment(release_ref="practice", spec={}),
            ),
        )
        control.assign_server(
            db,
            control.AssignServerCommand(
                cmd(),
                view.id,
                uuid.UUID(book["servers"][args.server]),
                view.record_version,
                **PERSON,
            ),
        )
        book["targets"][args.name] = str(view.id)
        self.keep(book)
        print(f"environment {args.name} is on {args.server}")

    def order(self, db: Session, args) -> None:
        book = self.book()
        images = json.loads((self.state / "images.json").read_text())
        operation = args.operation
        version = images[args.version] if args.version else None
        if operation == "update_agent":
            made = control.update_agent(
                db,
                control.UpdateAgentCommand(
                    cmd(),
                    uuid.UUID(book["servers"][args.name]),
                    images["agent"]["image"],
                    images["agent"]["commit"],
                    actor_ref=PERSON["actor_ref"],
                ),
            )
        else:
            target = uuid.UUID(book["targets"][args.name])
            actor = PERSON["actor_ref"]
            if operation == "go_back":
                made = control.go_back(
                    db, control.GoBackCommand(cmd(), target, actor_ref=actor)
                )
            elif operation == "try_again":
                made = control.try_again(
                    db, control.TryAgainCommand(cmd(), target, actor_ref=actor)
                )
            else:
                made = control.propose_deployment(
                    db,
                    control.ProposeDeploymentCommand(
                        cmd(),
                        target,
                        operation,
                        version["image"] if version else None,
                        actor_ref=actor,
                        source_commit=version["commit"] if version else None,
                    ),
                )
        made = control.start_deployment(
            db,
            control.StartDeploymentCommand(
                cmd(), made.id, made.record_version, **PERSON
            ),
        )
        print(f"ordered {made.order_number} {operation} {args.version or ''}")

    def show(self, db: Session, args) -> None:
        book = self.book()
        server = control.get_server(db, uuid.UUID(book["servers"][args.name]))
        if server:
            print(f"server {server.status} agent {server.agent_version}")
            print(f"running {dict(server.running_images or {})}")
        for target in book["targets"].values():
            for row in control.history(db, uuid.UUID(target))[: args.last]:
                self._line(row)
        for row_id in args.id:
            self._line(control.get_deployment(db, uuid.UUID(row_id)))

    def _line(self, row) -> None:
        steps = " ".join(f"{s.name}:{s.state}" for s in row.steps)
        print(
            f"{row.order_number} {row.operation} {row.status} "
            f"code={row.result_code} database_changed={row.database_changed}\n"
            f"  running={row.running_image}\n  steps={steps}"
        )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, default=Path.home() / ".dotmac-practice")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve")
    sub.add_parser("register").add_argument("name")
    made = sub.add_parser("confirm")
    made.add_argument("name")
    made.add_argument("--fingerprint", required=True)
    made = sub.add_parser("target")
    made.add_argument("name")
    made.add_argument("server")
    made = sub.add_parser("order")
    made.add_argument("name", help="the environment; the server for update_agent")
    made.add_argument("operation")
    made.add_argument("--version")
    made = sub.add_parser("show")
    made.add_argument("name")
    made.add_argument("--last", type=int, default=3)
    made.add_argument("--id", action="append", default=[])
    args = parser.parse_args()
    practice = Practice(args.state.resolve())
    if args.command == "serve":
        practice.serve()
        return 0
    with Session(practice.engine, autoflush=False) as db:
        try:
            getattr(practice, args.command)(db, args)
        except control.DeploymentControlError as refused:
            print(f"refused: {refused}")
            return 2
        db.commit()
    return 0


if __name__ == "__main__":
    sys.exit(main())
