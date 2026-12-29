"""`dotmac-deploy-agent run`: what the launcher starts."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from .agent import Agent, run_forever
from .client import Client
from .config import DEFAULT_PATH, ServerFile, load
from .engine import Engine
from .journal import Journal
from .keys import ServerKey
from .refusal import Refusal
from .run import Runner
from .transport import Https, Transport


def build(server: ServerFile, transport: Transport | None = None) -> Agent:
    if not server.server_id or not server.order_keys:
        raise Refusal("not_enrolled")
    log = server.agent_dir / "engine.log"
    return Agent(
        server,
        Client(
            transport or Https(server.cp_url, server.ca_file),
            ServerKey(server.agent_dir),
            server.server_id,
        ),
        Journal(server.agent_dir),
        Engine(
            server.engine,
            server.path,
            server.docker,
            log,
        ),
        Runner(server.agent_dir / "runs", log, server.runner),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dotmac-deploy-agent")
    parser.add_argument("command", choices=("run",))
    parser.add_argument("--server", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        run_forever(build(load(args.server)))
    except Refusal as refusal:
        logging.getLogger("dotmac.deploy_agent").error("refused: %s", refusal.code)
        return 2
    return 0
