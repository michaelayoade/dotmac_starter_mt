"""Refuse to start a server on a database that is not at its image's revisions.

An image's entry point runs :func:`run` in front of its command. A web, worker
or scheduler process starts only when the database has applied exactly the
revisions the image holds; any other command (an upgrade, a one-off script)
is passed on. It only reads, so the application's own limited login is enough.

The exit code :data:`EXIT_WRONG_REVISIONS` says that this was the reason.
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Callable, Sequence, Set
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import NullPool

from dotmac_kernel.migrations.upgrade_check import applied_revisions

__all__ = ["EXIT_WRONG_REVISIONS", "run", "start_refusal", "starts_a_server"]

#: EX_CONFIG: what is installed and what the database holds do not match.
EXIT_WRONG_REVISIONS = 78

_SERVER = re.compile(
    r"(?<![\w.-])(uvicorn|gunicorn)(?![\w-])"
    r"|(?<![\w.-])celery(?![\w-])[^;&|]*\s(worker|beat)(?![\w.-])"
    r"|celery_worker_entrypoint"
    # An application's own long-running modules (relay, poller, listener).
    r"|(?<!\S)-m\s+app\."
    # The kernel packages' own job runner.
    r"|(?<!\S)-m\s+dotmac_durable_timers\.run(?![\w.])"
)


def starts_a_server(argv: Sequence[str]) -> bool:
    """Whether this command starts a web, worker or scheduler process."""
    return bool(_SERVER.search(" ".join(argv)))


def _engine(url: str) -> Engine:
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg")
    return create_engine(
        parsed, poolclass=NullPool, connect_args={"connect_timeout": 5}
    )


def _recorded(url: str) -> list[str]:
    engine = _engine(url)
    try:
        with engine.connect() as connection:
            return sorted(
                connection.execute(
                    text("SELECT version_num FROM public.alembic_version")
                ).scalars()
            )
    finally:
        engine.dispose()


def _another_application(url: str, application: str) -> str:
    from dotmac_kernel.app_keys import other_application

    engine = _engine(url)
    try:
        with engine.connect() as connection:
            return other_application(connection, application)
    except Exception as error:
        return (
            f"which application the database is of cannot be read "
            f"({type(error).__name__})"
        )
    finally:
        engine.dispose()


def start_refusal(
    url: str,
    scripts: Any,
    *,
    upgrade_command: str,
    wait_seconds: float = 0,
    modules: Set[str] | None = None,
    application: str = "",
) -> str:
    """Why nothing may start on this database; empty when it may.

    ``scripts`` is the image's Alembic ``ScriptDirectory``. A database that
    does not answer is asked again for ``wait_seconds``. With ``modules`` (the
    codes this image loads), a module of the database that is neither loaded nor
    marked off also refuses (:mod:`dotmac_kernel.removal`). With ``application``
    (the name this image says of itself), a database whose keys were recorded for
    another one refuses first: no upgrade is advised for it.
    """
    end = time.monotonic() + wait_seconds
    while True:
        try:
            recorded = _recorded(url)
            break
        except Exception as error:  # the database's own text is not repeated
            if time.monotonic() >= end:
                return (
                    "the database's revisions cannot be read "
                    f"({type(error).__name__}). If it was never upgraded, run: "
                    f"{upgrade_command}"
                )
            time.sleep(2)
    if application and (said := _another_application(url, application)):
        return said
    heads = ", ".join(sorted(scripts.get_heads()))
    found = ", ".join(recorded) or "none"
    try:
        applied = applied_revisions(scripts, recorded)
    except Exception:
        return (
            "the database records revisions this image does not hold "
            f"(database: {found}; image: {heads}). Run the release that matches "
            "the database."
        )
    if applied != {script.revision for script in scripts.walk_revisions()}:
        return (
            "the database is not at this image's revisions "
            f"(database: {found}; image: {heads}). Upgrade it with: "
            f"{upgrade_command}"
        )
    if modules is not None:
        from dotmac_kernel.removal import server_refusal

        engine = _engine(url)
        try:
            with engine.begin() as connection:
                return server_refusal(connection, modules)
        except Exception as error:
            return (
                f"the modules of the database cannot be read ({type(error).__name__})"
            )
        finally:
            engine.dispose()
    return ""


def run(
    argv: Sequence[str],
    *,
    url: str,
    load_scripts: Callable[[], Any],
    upgrade_command: str,
    wait_seconds: float = 60,
    execute: Callable[[str, list[str]], Any] = os.execvp,
    modules: Set[str] | None = None,
    application: str = "",
) -> None:
    """Check, when ``argv`` starts a server, then become that command."""
    command = list(argv)
    if not command:
        print("usage: start_check COMMAND [ARGUMENT ...]", file=sys.stderr)
        raise SystemExit(2)
    if starts_a_server(command):
        said = (
            start_refusal(
                url,
                load_scripts(),
                upgrade_command=upgrade_command,
                wait_seconds=wait_seconds,
                modules=modules,
                application=application,
            )
            if url.strip()
            else "no database address is set"
        )
        if said:
            print(f"NOT STARTED: {said}", file=sys.stderr, flush=True)
            raise SystemExit(EXIT_WRONG_REVISIONS)
    execute(command[0], command)
