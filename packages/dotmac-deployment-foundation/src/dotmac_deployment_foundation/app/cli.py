"""`dotmac-deploy app …`: the orders, on the server itself. Dry run unless --execute."""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404 -- argv lists, shell=False
import sys
import time
from pathlib import Path

from .config import load_server
from .engine import Engine

DEFAULT_SERVER = "/etc/dotmac-deploy/server.toml"
#: order -> (engine method, takes an image)
ORDERS = {
    "status": ("status", False),
    "init": ("init", True),
    "adopt": ("adopt", True),
    "first-admin": ("first_admin", False),
    "prepare": ("prepare", True),
    "deploy": ("deploy", True),
    "go-back": ("go_back", False),
    "rollback": ("go_back", False),
    "try-again": ("try_again", False),
    "confirm": ("confirm", False),
    "restore": ("restore", False),
    "resume": ("resume", False),
}
_PERSON = (
    "organisation",
    "organisation_name",
    "email",
    "first_name",
    "last_name",
    # which application's rights the administrator starts with
    "assembly",
)
_BAD = (
    "failed_unchanged",
    "went_back",
    "needs_choice",
    "abandoned",
    "refused",
)


def add_order_arguments(parser: argparse.ArgumentParser, order: str) -> None:
    parser.add_argument("--server", default=DEFAULT_SERVER)
    # `init` also sets up a new server, which has no environment yet.
    needed = order != "init"
    parser.add_argument("--env", required=needed)
    parser.set_defaults(order=order, handler=cmd_order)
    if order == "init":
        for name in ("agent", "engine", "unit", "signer-key", "ca"):
            parser.add_argument(f"--{name}", help="server set-up: a file")
        parser.add_argument("--identity", default="")
        parser.add_argument("--issuer", default="")
        parser.add_argument("--cosign-option", action="append", default=[])
        parser.add_argument("--remove", action="store_true")
    if ORDERS[order][1]:
        parser.add_argument("--image", required=needed, help="name@sha256:<digest>")
        parser.add_argument("--source-commit", required=needed, help="the full commit")
        parser.add_argument(
            "--value",
            action="append",
            default=[],
            metavar="NAME=TEXT",
            help="a declared non-secret value",
        )
    if order == "restore":
        parser.add_argument(
            "--confirm", default="", help="the environment name, when work is lost"
        )
    if order == "first-admin":
        for name in _PERSON:
            parser.add_argument(f"--{name.replace('_', '-')}", required=True)
    if order != "status":
        parser.add_argument("--execute", action="store_true")


def add_carry_out_arguments(parser: argparse.ArgumentParser) -> None:
    """The agent's way in: one order as JSON on standard input."""
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--env", required=True)
    parser.set_defaults(handler=cmd_carry_out)


def cmd_carry_out(args: argparse.Namespace) -> int:
    """Step lines, then one finish report, on standard output.

    It acts: the order, whose signature the agent has checked, is the
    authorization. Fields arrive on standard input, never as arguments.
    """

    def step(name: str, state: str) -> None:
        print(json.dumps({"step": name, "state": state}), flush=True)

    request = json.load(sys.stdin)
    engine = Engine(load_server(Path(args.server)), args.env, report=step)
    if request["operation"] == "resume":
        report = engine.resume()
    else:
        report = engine.carry_out(request["operation"], **request["fields"])
    print(json.dumps({"finish": report}), flush=True)
    return 0


def add_backup_status_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.set_defaults(handler=cmd_backup_status)


def cmd_backup_status(args: argparse.Namespace) -> int:
    """The nightly timer's command: for each environment whose folder holds a
    ``backup.toml``, check the backups and write what the agent reports. An
    environment without one writes nothing, and the control plane alarms."""
    server = load_server(Path(args.server))
    worst = 0
    for name, folder in sorted(server.environments.items()):
        declared = folder / "backup.toml"
        if not declared.is_file():
            print(f"{name}: no backup.toml", file=sys.stderr)
            continue
        status = server.state_dir / "backup-status" / f"{name}.json"
        status.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(  # noqa: S603  # nosec B603 -- argv, no shell
            [
                sys.executable,
                "-I",
                sys.argv[0],
                "--descriptor",
                str(declared),
                "backup-health",
                "--environment",
                name,
                "--root",
                str(server.backup_root),
                "--docker-bin",
                server.docker,
                "--status-file",
                str(status),
                "--check-interval-seconds",
                "86400",
            ],
            check=False,
        )
        worst = max(worst, done.returncode)
    return worst


def _server_setup(args: argparse.Namespace) -> int:
    from . import server_setup

    if args.remove:
        server_setup.remove(execute=args.execute)
        return 0

    def path(value: str | None) -> Path | None:
        return Path(value) if value else None

    server_setup.install(
        server_setup.Wanted(
            agent=Path(args.agent or ""),
            engine=Path(args.engine or ""),
            unit=Path(args.unit or ""),
            signer_key=path(args.signer_key),
            identity=args.identity,
            issuer=args.issuer,
            cosign_options=tuple(args.cosign_option),
            ca=path(args.ca),
        ),
        execute=args.execute,
    )
    return 0


def cmd_order(args: argparse.Namespace) -> int:
    if args.order == "init" and (args.agent or args.remove):
        return _server_setup(args)
    if args.order == "init" and not (args.env and args.image and args.source_commit):
        print(
            "init takes --env, --image and --source-commit, or the server "
            "set-up files (--agent, --engine, --unit)",
            file=sys.stderr,
        )
        return 2
    engine = Engine(load_server(Path(args.server)), args.env)
    method, takes_image = ORDERS[args.order]
    if args.order != "status" and not args.execute:
        print(json.dumps(engine.status(), indent=2))
        print(f"\nDRY RUN. {args.order} was not executed. Re-run with --execute.")
        return 0
    positional = [args.image, args.source_commit] if takes_image else []
    named: dict[str, object] = {}
    if args.order == "first-admin":
        named = {name: getattr(args, name) for name in _PERSON}
    if args.order in ("prepare", "deploy"):
        named["values"] = dict(item.partition("=")[::2] for item in args.value)
    if args.order == "restore" and args.confirm != args.env:
        kept = engine.status().get("restorable") or {}
        when = time.strftime(
            "%Y-%m-%d %H:%M:%SZ", time.gmtime(kept.get("backup_at", 0))
        )
        if files := kept.get("files"):
            print(files)
        print(
            f"A restore loses the work since {when}. Confirm with --confirm {args.env}"
        )
        return 1
    result = getattr(engine, method)(*positional, **named)
    print(json.dumps(result, indent=2))
    return 1 if result.get("result") in _BAD else 0
