"""The route table of the running application, read by importing it.

This runs the app's own code, in a separate process, with the app's own
interpreter and environment: use it only where importing the app is safe. Routes
an app adds while starting up are not seen.
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

from dotmac_app_check.checks import Finding
from dotmac_app_check.source import CheckFailed

_MARK = "app-check-routes:"
_READ = """
import importlib, json, sys

sys.path.insert(0, ".")
name, _, attribute = sys.argv[1].partition(":")
application = getattr(importlib.import_module(name), attribute or "app")

def walk(routes, prefix):
    for route in routes:
        path = prefix + getattr(route, "path", "")
        endpoint = getattr(route, "endpoint", None)
        for method in getattr(route, "methods", None) or ():
            if method not in ("HEAD", "OPTIONS"):
                yield [method, path, getattr(endpoint, "__module__", "") or ""]
        yield from walk(getattr(route, "routes", None) or (), path)

print(sys.argv[2] + json.dumps(list(walk(application.routes, ""))))
"""


def read_routes(root: Path, target: str, python: str) -> list[list[str]]:
    """[method, path, handler's module] for every route of `module:attribute`."""
    try:
        done = subprocess.run(  # noqa: S603 - the caller's interpreter, no shell
            [python, "-c", _READ, target, _MARK],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CheckFailed(f"cannot import {target}: {type(error).__name__}") from None
    for line in done.stdout.splitlines():
        if done.returncode == 0 and line.startswith(_MARK):
            return json.loads(line.removeprefix(_MARK))
    # The traceback can carry settings values: only its last line's type.
    last = (done.stderr.strip().splitlines() or ["no output"])[-1]
    raise CheckFailed(f"cannot import {target}: {last.split(':', 1)[0][:80]}")


def route_findings(routes: list[list[str]], sign_in) -> Iterator[Finding]:
    owned = Counter((method, path) for method, path, _ in routes)
    for (method, path), count in sorted(owned.items()):
        if count > 1:
            yield Finding("start-up", "route-owned-twice", f"{method} {path}", count)
    for method, path, module in sorted(routes):
        # Starter's own sign-in is the one an app is meant to have.
        if method == "POST" and sign_in.search(path):
            if not module.startswith("dotmac_"):
                yield Finding("start-up", "own-sign-in", f"{module}:{path}")
