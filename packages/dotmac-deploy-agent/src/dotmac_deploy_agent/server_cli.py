"""`dotmac-server`: what only a person on the server can do. Changes need
`--execute`; without it the command says what it would do.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import config, update
from .agent import finish_report
from .client import enrol
from .engine import Engine
from .files import private_dir, require_owned
from .journal import Journal
from .keys import ServerKey, fingerprint
from .order import ENVIRONMENT, IMAGE
from .refusal import Refusal
from .run import Runner
from .transport import Https, Transport


def _say(text: str) -> None:
    print(text)


KEY_FINGERPRINT = re.compile(r"\Asha256:[0-9a-f]{64}\Z")


class Commands:
    def __init__(
        self,
        path: Path,
        *,
        owner_uid: int = 0,
        transport: Callable[[str, str], Transport] = Https,
        say: Callable[[str], None] = _say,
    ) -> None:
        self.path, self.owner_uid = path, owner_uid
        self.transport, self.say = transport, say

    def _server(self) -> config.ServerFile:
        return config.load(self.path, owner_uid=self.owner_uid)

    def _edit(self, change: Callable[[dict[str, Any]], None]) -> None:
        data = config.read_table(self.path, self.owner_uid)
        change(data)
        config.save(self.path, data)

    def _engine(self) -> Engine:
        server = self._server()
        private_dir(server.agent_dir)
        log = server.agent_dir / "engine.log"
        return Engine(server.engine, server.path, server.docker, log)

    def _note(self, action: str, env: str, image: str | None, result: str) -> None:
        """Kept on the server; the next contact report says what runs."""
        folder = private_dir(self._server().agent_dir)
        with (folder / "local.log").open("a", encoding="utf-8") as handle:
            at = datetime.now(UTC).isoformat()
            handle.write(f"{at} {action} {env} {image} {result}\n")

    def status(self, args: argparse.Namespace) -> int:
        server = self._server()
        self.say(f"server: {server.server_id or 'not added'}")
        try:
            own = fingerprint(ServerKey(server.agent_dir).public)
        except Refusal as refusal:
            own = refusal.code
        self.say(f"server key: {own}")
        for key in server.order_keys:
            self.say(f"order key: {fingerprint(key)}")
        journal = Journal(server.agent_dir)
        self.say(f"reports waiting: {len(journal.pending())}")
        inflight = journal.inflight()
        engine = self._engine()
        for name in sorted(server.environments):
            try:
                state = engine.status(name)
            except Refusal as refusal:
                self.say(f"{name}: {refusal.code}")
                continue
            current = (state.get("current") or {}).get("image", "nothing recorded")
            run = state.get("run") or {}
            line = f"{name}: {current} {run.get('status', '')}".rstrip()
            order = (inflight.get(name) or {}).get("order")
            if order:
                line += f" (order {order['order_number']} open)"
            self.say(line)
        return 0

    def enroll(self, args: argparse.Namespace) -> int:
        server = self._server()
        if server.server_id and not args.again:
            raise Refusal("already_added")
        if not args.url.startswith("https://"):
            raise Refusal("cp_url_invalid")
        if not KEY_FINGERPRINT.match(args.key):
            raise Refusal("key_fingerprint_invalid")
        journal = Journal(server.agent_dir)
        if journal.inflight() or journal.waiting():
            raise Refusal("order_open")
        if not args.execute:
            return self._dry(f"add this server to {args.url}")
        if args.again:
            key = ServerKey.unsaved(server.agent_dir)
        else:
            key = ServerKey(server.agent_dir, create=True)
        server_id, order_keys = enrol(
            self.transport(args.url, server.ca_file), key, args.code
        )
        raw = tuple(config.decode_key(k) for k in order_keys)
        if [fingerprint(k) for k in raw] != [args.key]:
            raise Refusal("order_key_differs")
        key.save()
        journal.forget(args.key)

        def change(data: dict[str, Any]) -> None:
            data.setdefault("agent", {}).update(
                cp_url=args.url, server_id=server_id, order_keys=list(order_keys)
            )

        self._edit(change)
        self.say(f"added as {server_id}")
        self.say(f"server key: {fingerprint(key.public)}")
        self.say("Confirm on the control plane only if it shows the same key.")
        return 0

    def allow(self, args: argparse.Namespace) -> int:
        folder = Path(args.folder).resolve()
        if not ENVIRONMENT.match(args.environment):
            raise Refusal("environment_name")
        require_owned(folder, self.owner_uid)
        require_owned(folder / "environment.toml", self.owner_uid)
        if not args.execute:
            return self._dry(f"allow {args.environment} from {folder}")

        def change(data: dict[str, Any]) -> None:
            data.setdefault("environments", {})[args.environment] = str(folder)

        self._edit(change)
        self.say(f"allowed {args.environment}")
        return 0

    def trust(self, args: argparse.Namespace) -> int:
        config.decode_key(args.key)
        if not args.execute:
            return self._dry("replace the order key this server accepts")

        def change(data: dict[str, Any]) -> None:
            data.setdefault("agent", {})["order_keys"] = [args.key]

        self._edit(change)
        self.say(f"order key: {fingerprint(config.decode_key(args.key))}")
        return 0

    def agent_go_back(self, args: argparse.Namespace) -> int:
        server = self._server()
        if not args.execute:
            return self._dry("return to the agent this one replaced")
        self.say(f"agent: {update.go_back(server)}; the launcher starts it")
        return 0

    def close(self, args: argparse.Namespace) -> int:
        """Give up on an open order whose run has ended."""
        server = self._server()
        journal = Journal(server.agent_dir)
        item = journal.inflight().get(args.environment)
        held = journal.waiting().get(args.environment)
        if item is None and held is not None:
            item = {"order": held["order"], "run": "none"}
        if item is None:
            raise Refusal("no_open_order")
        log = server.agent_dir / "engine.log"
        runner = Runner(server.agent_dir / "runs", log, server.runner)
        if runner.alive(item["run"]):
            raise Refusal("order_running")
        if not args.execute:
            return self._dry(f"close the open order on {args.environment}")
        if item["order"]:
            number = item["order"]["order_number"]
            report = finish_report(number, "abandoned")
            journal.remember(number, "finish", report)
            journal.queue("finish", report)
        runner.discard(item["run"])
        journal.end(args.environment)
        journal.stop_waiting(args.environment)
        self.say(f"{args.environment}: closed")
        return 0

    def _dry(self, what: str) -> int:
        self.say(f"DRY RUN: would {what}. Re-run with --execute.")
        return 0

    def _app(self, args: argparse.Namespace, steps: list[tuple[str, ...]]) -> int:
        env = args.environment
        if env not in self._server().environments:
            raise Refusal("environment_not_allowed")
        if not args.execute:
            return self._dry(f"{args.command} on {env}")
        engine = self._engine()
        word = ""
        for order, *extra in steps:
            word = engine.local(order, env, *extra)
            if word != "succeeded":
                break
        image = (engine.status(env).get("current") or {}).get("image")
        self._note(args.command, env, image, word)
        self.say(f"{env}: {word}; running {image}")
        return 0 if word == "succeeded" else 1

    def _versioned(self, args: argparse.Namespace) -> tuple[str, str]:
        """An image named in full, or a bare digest of the running repository."""
        image = args.image
        if image.startswith("sha256:"):
            current = self._engine().status(args.environment).get("current")
            if not current:
                raise Refusal("nothing_recorded")
            image = f"{current['image'].rsplit('@', 1)[0]}@{image}"
        if not IMAGE.match(image):
            raise Refusal("not_a_digest")
        if not args.execute:
            return image, "0" * 40
        return image, self._engine().revision(image)

    def adopt(self, args: argparse.Namespace) -> int:
        image, revision = self._versioned(args)
        return self._app(
            args, [("adopt", "--image", image, "--source-commit", revision)]
        )

    def deploy(self, args: argparse.Namespace) -> int:
        image, revision = self._versioned(args)
        named = ("--image", image, "--source-commit", revision)
        return self._app(args, [("prepare", *named), ("deploy", *named)])

    def resume(self, args: argparse.Namespace) -> int:
        """Finish, or go back from, what was cut off."""
        return self._app(args, [("resume",)])

    def go_back(self, args: argparse.Namespace) -> int:
        return self._app(args, [("go-back",)])

    def try_again(self, args: argparse.Namespace) -> int:
        return self._app(args, [("try-again",)])

    def restore(self, args: argparse.Namespace) -> int:
        return self._app(args, [("restore", "--confirm", args.confirm)])


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="dotmac-server")
    top.add_argument("--server", type=Path, default=config.DEFAULT_PATH)
    sub = top.add_subparsers(dest="command", required=True)

    def add(name: str, *positional: str, changes: bool = True) -> Any:
        made = sub.add_parser(name)
        for argument in positional:
            made.add_argument(argument)
        if changes:
            made.add_argument("--execute", action="store_true")
        return made

    add("status", changes=False)
    enroll = add("enroll", "url", "code")
    enroll.add_argument("--key", required=True, help="the order key's fingerprint")
    enroll.add_argument("--again", action="store_true", help="with a new server key")
    add("resume", "environment")
    add("close", "environment")
    add("agent-go-back")
    add("allow", "environment", "folder")
    add("trust", "key")
    add("adopt", "environment", "image")
    add("deploy", "environment", "image")
    add("go-back", "environment")
    add("try-again", "environment")
    add("restore", "environment").add_argument("--confirm", default="")
    return top


def main(argv: list[str] | None = None, commands: Commands | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    made = commands or Commands(args.server)
    method = getattr(made, args.command.replace("-", "_"))
    try:
        if commands is None and os.geteuid() != 0:
            raise Refusal("run_as_root")
        return int(method(args))
    except Refusal as refusal:
        made.say(f"refused: {refusal.code}")
        return 2
