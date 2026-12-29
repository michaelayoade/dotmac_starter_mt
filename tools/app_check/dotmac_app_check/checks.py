"""The checks. Each yields differences; none decides whether one is allowed."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

from dotmac_app_check import exports, mechanisms, numbers, scripts
from dotmac_app_check.source import App, CheckFailed, Module


@dataclass(frozen=True, order=True)
class Finding:
    check: str
    rule: str
    subject: str
    #: How much of it there is; a recorded difference may only shrink.
    count: int = 1
    detail: str = ""

    @property
    def id(self) -> str:
        return f"{self.check}:{self.rule}:{self.subject}"


@dataclass(frozen=True)
class Job:
    name: str
    used: bool
    #: Files with a definition, and the lines of those definitions.
    files: int
    lines: int
    paths: tuple[str, ...] = ()
    #: Places in other code that still call the mechanism, by file.
    places: int = 0
    callers: tuple[tuple[str, int], ...] = ()
    #: Differences of the job's own check that the app has not answered.
    open: int = 0

    @property
    def moved(self) -> bool:
        return self.used and not self.lines and not self.places and not self.open


def _used(app: App, prefixes: list[str]) -> bool:
    return any(
        name == p or name.startswith((p + ".", p + "_"))
        for name in app.imports
        for p in prefixes
    )


def _asks_every_route(text: str) -> bool:
    """Imports the running helper, wraps the app in it and states `reached`."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "dotmac_kernel.testing.file_answers"
        for alias in node.names
        if alias.name == "FileAnswers"
    }
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    return any(
        isinstance(n.func, ast.Name) and n.func.id in names for n in calls
    ) and any(
        isinstance(n.func, ast.Attribute)
        and n.func.attr == "check"
        and any(k.arg == "reached" for k in n.keywords)
        for n in calls
    )


def export_test(app: App, rules: dict, python: str) -> bool:
    """Whether the app's own export test is there, and passes when run.

    This runs the app's code, so it happens only when the caller asks.
    """
    name = next(j["runtime_test"] for j in rules["job"] if "runtime_test" in j)
    path = app.root / name
    if not path.is_file() or not _asks_every_route(path.read_text("utf-8", "replace")):
        return False
    try:
        done = subprocess.run(  # noqa: S603
            [python, "-m", "pytest", name, "-q", "-p", "no:cacheprovider"],
            cwd=app.root,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and bool(re.search(r"\b[1-9]\d* passed\b", done.stdout))


def _job_used(app: App, job: dict) -> bool:
    """A job that says what a call of its module is, is judged by calls."""
    signature = job["signature"]
    if "gate" not in signature:
        return _used(app, job["uses"])
    if "runtime_test" in job and app.cache.get("export_test") is not True:
        return False
    modules, reexports = mechanisms.export_modules(app)
    return exports.used(modules, signature, reexports)


def own_columns(app: App, rules: dict) -> dict[str, list[int]]:
    """Informative: where app code still gives the gate columns or headings."""
    modules, reexports = mechanisms.export_modules(app)
    found: dict[str, list[int]] = {}
    for job in rules["job"]:
        if "columns" in job["signature"]:
            found |= exports.own_columns(modules, job["signature"], reexports)
    return found


def scripts_that_write(app: App) -> list[str]:
    """Informative, known once `jobs` has run: left to the script rule."""
    return list(app.cache.get("scripts_that_write", []))  # type: ignore[call-overload]


def jobs(app: App, rules: dict) -> list[Job]:
    owned = mechanisms.holders(app, rules)
    # Unread columns are unanswered ones: nothing proves the job is done.
    unread = numbers.number_columns(app, rules["numbers"]) is None
    # A cut id counts by its line, if it reads as a number, and not otherwise.
    open_numbers = [
        found
        for found in _number_differences(app, rules)
        if not found[0].startswith("cut-id")
    ]
    unanswered = {"Numbering": len(open_numbers) + unread}
    return [
        Job(
            job["name"],
            _job_used(app, job),
            len(held.files),
            sum(len(lines) for _, lines in held.files),
            tuple(path for path, _ in held.files),
            sum(places for _, places in held.callers),
            held.callers,
            unanswered.get(job["name"], 0),
        )
        for job in rules["job"]
        for held in (owned[job["name"]],)
    ]


#: What `scripts/local_wheels.py` adds to a version.
_LOCAL_BUILD = re.compile(r"[+.]g[0-9a-f]{9}$")


def old_lines(app: App, rules: dict) -> int:
    """Lines of every definition, once however many jobs it belongs to."""
    counted: dict[str, set[int]] = {}
    for held in mechanisms.holders(app, rules).values():
        for path, lines in held.files:
            counted.setdefault(path, set()).update(lines)
    return sum(map(len, counted.values()))


def modules(app: App, rules: dict, standard: dict) -> Iterator[Finding]:
    known = standard["distributions"]
    for name, version in sorted(app.locked.items()):
        # A local build names its commit; it is still that version of the module.
        if name in known and _LOCAL_BUILD.sub("", version) != known[name]["version"]:
            yield Finding(
                "modules",
                "version",
                name,
                detail=f"{version}, the standard set has {known[name]['version']}",
            )
    for name in sorted(app.direct & set(known)):
        if known[name].get("open_work_unsaid"):
            yield Finding(
                "modules",
                "open-work-unsaid",
                name,
                detail="keeps money and declares no still_open",
            )
        for need in known[name]["needs"]:
            if need not in app.locked:
                yield Finding("modules", "missing", f"{name}->{need}")
    for module in app.python:
        if module.tree is None:
            yield Finding("modules", "unreadable", module.path)
    for job in jobs(app, rules):
        if job.lines:
            yield Finding(
                "modules",
                "own-code",
                job.name,
                job.lines,
                f"{job.files} files, module {'used' if job.used else 'not used'}",
            )


def _constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _constant(node.slice) or _name(node.value)
    return ""


def _call(node: ast.AST) -> str:
    return _name(node.func) if isinstance(node, ast.Call) else ""


_METHODS = frozenset({"get", "post", "put", "patch", "delete"})


def _helpers(tree: ast.Module) -> dict[str, list[tuple[str, str]]]:
    """Functions that include the router they are given: name to (app, prefix)."""
    found: dict[str, list[tuple[str, str]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.args.args:
            continue
        given = node.args.args[0].arg
        for call in ast.walk(node):
            if (
                _call(call) == "include_router"
                and call.args  # type: ignore[attr-defined]
                and _name(call.args[0]) == given  # type: ignore[attr-defined]
            ):
                keywords = {k.arg: k.value for k in call.keywords}  # type: ignore[attr-defined]
                found.setdefault(node.name, []).append(
                    (
                        _name(call.func.value),  # type: ignore[attr-defined]
                        _constant(keywords.get("prefix")) or "",
                    )
                )
    return found


def _resolver(dotted: str, aliases: dict[str, tuple[str, str]]):
    """Which router an expression in one file names: (module, variable)."""

    def ref(node: ast.AST) -> tuple[str, str] | None:
        if isinstance(node, ast.Name):
            return aliases.get(node.id, (dotted, node.id))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base = aliases.get(node.value.id)
            if base:
                return (".".join(base), node.attr)
        return None

    return ref


def routes(app: App) -> tuple[Counter[tuple[str, str]], int]:
    """(method, path) to how many handlers declare it, for routers whose way to
    the application is readable from literals; and how many handlers it is not."""
    routers: dict[tuple[str, str], str] = {}
    applications: set[tuple[str, str]] = set()
    declared: list[tuple[tuple[str, str], str, str]] = []
    included: dict[tuple[str, str], list[tuple[tuple[str, str], str]]] = {}
    for module in app.python:
        if module.tree is None:
            continue
        dotted = module.path.removesuffix(".py").removesuffix("/__init__")
        dotted = dotted.replace("/", ".")
        aliases: dict[str, tuple[str, str]] = {}
        for node in ast.walk(module.tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    aliases[alias.asname or alias.name] = (node.module, alias.name)

        ref = _resolver(dotted, aliases)

        helpers = _helpers(module.tree)
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Assign) and _call(node.value) in {
                "APIRouter",
                "FastAPI",
                "create_app",
            }:
                keywords = {k.arg: k.value for k in node.value.keywords}
                for target in node.targets:
                    key = (dotted, _name(target))
                    routers[key] = _constant(keywords.get("prefix")) or ""
                    if _call(node.value) != "APIRouter":
                        applications.add(key)
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                for mark in node.decorator_list:
                    if (
                        isinstance(mark, ast.Call)
                        and isinstance(mark.func, ast.Attribute)
                        and mark.func.attr in _METHODS
                        and mark.args
                        and (path := _constant(mark.args[0])) is not None
                        and (owner := ref(mark.func.value))
                    ):
                        declared.append((owner, mark.func.attr, path))
            elif _call(node) == "include_router" and node.args:
                child = ref(node.args[0])
                parent = ref(node.func.value)  # type: ignore[attr-defined]
                keywords = {k.arg: k.value for k in node.keywords}
                if child and parent:
                    included.setdefault(child, []).append(
                        (parent, _constant(keywords.get("prefix")) or "")
                    )
            elif _call(node) in helpers and node.args:
                if child := ref(node.args[0]):
                    for owner_name, prefix in helpers[_call(node)]:
                        included.setdefault(child, []).append(
                            ((dotted, owner_name), prefix)
                        )

    def mounted(key: tuple[str, str], seen: frozenset) -> list[str]:
        """The full prefixes this router is served under; empty when unread."""
        own = routers.get(key)
        if own is None or key in seen:
            return []
        if key in applications:
            return [""]
        return [
            outer + given + own
            for parent, given in included.get(key, ())
            for outer in mounted(parent, seen | {key})
        ]

    found: Counter[tuple[str, str]] = Counter()
    unread = 0
    for owner, method, path in declared:
        prefixes = set(mounted(owner, frozenset()))
        unread += not prefixes
        for prefix in prefixes:
            found[(method.upper(), prefix + path)] += 1
    return found, unread


def start(app: App, rules: dict) -> Iterator[Finding]:
    rule = rules["start"]
    factories = set(rule["factories"])
    started = any(
        _call(node) in factories
        and any(n.startswith("dotmac_kernel") for n in module.imports)
        for module in app.python
        if module.tree
        for node in ast.walk(module.tree)
    )
    if not started:
        yield Finding("start-up", "not-through-starter", "application")
    text = "\n".join(app.read(n) for n in rule["environment_files"])
    for name in rule["environment_names"]:
        if not re.search(rf"\b{name}\b", text):
            yield Finding("start-up", "environment-not-stated", name)
    found, _ = routes(app)
    sign_in = re.compile(rule["sign_in_paths"])
    # A sign-in route counts whether or not its mounting could be read.
    for module in app.python:
        for node in ast.walk(module.tree) if module.tree else ():
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for mark in node.decorator_list:
                if (
                    isinstance(mark, ast.Call)
                    and isinstance(mark.func, ast.Attribute)
                    and mark.func.attr == "post"
                    and mark.args
                    and sign_in.search(path := _constant(mark.args[0]) or "")
                ):
                    yield Finding("start-up", "own-sign-in", f"{module.path}:{path}")
    for (method, path), count in sorted(found.items()):
        if count > 1:
            yield Finding("start-up", "route-owned-twice", f"{method} {path}", count)


def _programs(app: App, rules: dict) -> set[str]:
    """The modules the installation starts: the roles of its description, or
    without one the processes of its compose file and Dockerfile."""
    text = app.read(rules["description_file"])
    if not text:
        return {module for _, module in _starts(app, rules["start_files"])}
    try:
        roles = tomllib.loads(text).get("roles", [])
    except tomllib.TOMLDecodeError as error:
        raise CheckFailed(f"{rules['description_file']}: {error}") from error
    found: set[str] = set()
    for role in roles:
        command = role.get("command", [])
        if role.get("replicas", 1):
            found |= {b for a, b in pairwise(command) if a == "-m"}
    return found


def background(app: App, rules: dict) -> Iterator[Finding]:
    """Jobs and events are carried by two programs beside the web one. An app
    that declares either and starts neither does nothing in the background."""
    rule = rules["start"]
    declares = any(
        name.split(".")[0] in rule["background_packages"] for name in app.imports
    ) or any(_called(m.tree) & set(rule["background_calls"]) for m in app.python)
    if not declares:
        return
    started = _programs(app, rule)
    for missing, endings in (
        ("no-job-runner", rule["job_runners"]),
        ("no-relay", rule["relays"]),
    ):
        if not any(f".{m}".endswith(f".{e}") for m in started for e in endings):
            yield Finding("start-up", missing, "application")


def _reached(app: App, command: list[str]) -> frozenset[str]:
    """What the program of this command imports, followed through the app's own
    files: a part of the repository it never imports says nothing about it. A
    command that names none of the app's files is judged by the whole app."""
    by_path = {m.path: m for m in app.python}

    def local(name: str) -> list[Module]:
        parts = name.split(".")
        paths = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
        return [
            by_path[p]
            for path in paths
            for p in (f"{path}.py", f"{path}/__init__.py")
            if p in by_path
        ]

    waiting = [m for arg in command for m in local(arg.split(":")[0])]
    if not waiting:
        return app.imports
    seen: set[str] = set()
    found: set[str] = set()
    while waiting:
        module = waiting.pop()
        if module.path not in seen:
            seen.add(module.path)
            found.update(module.imports)
            waiting.extend(m for name in module.imports for m in local(name))
    return frozenset(found)


KEY_FOLDERS = ("web", "worker", "signing")


def key_folders(app: App, rules: dict) -> Iterator[Finding]:
    """Every program of the description mounts the public key folder, and one
    that opens stored secrets the private one too: else it cannot start, or
    nothing with a password works."""
    rule = rules["start"]
    text = app.read(rule["description_file"])
    if not text:
        return
    try:
        roles = tomllib.loads(text).get("roles", [])
    except tomllib.TOMLDecodeError as error:
        raise CheckFailed(f"{rule['description_file']}: {error}") from error
    own = {
        str(g)
        for role in roles
        if any(
            str(a).endswith(f".{e}")
            for a in role.get("command", [])
            for e in rule["signers"]
        )
        for g in role.get("security", {}).get("groups", [])
    }
    for role in roles:
        command = role.get("command", [])
        runs = [f".{b}" for a, b in pairwise(command) if a == "-m"]

        def is_one(endings: list[str], runs: list[str] = runs) -> bool:
            return any(m.endswith(f".{e}") for m in runs for e in endings)

        signs = is_one(rule["signers"])
        opens = is_one(rule["job_runners"]) and any(
            n.split(".")[0] == "dotmac_integration" for n in _reached(app, command)
        )
        web = "ready" in role.get("health", {})
        binds = [
            (str(e.get("value", "")), e.get("mode", "ro"))
            for e in role.get("security", {}).get("exceptions", [])
            if e.get("kind") == "bind_mount"
        ]
        groups = {str(g) for g in role.get("security", {}).get("groups", [])}
        # The signer has a group of its own, and no other program is given it.
        if (signs and not groups) or (not signs and groups & own):
            yield Finding("start-up", "signer-group", str(role.get("code")))
        for value, _ in binds:
            folder = value.rstrip("/").rsplit("/", 1)[-1]
            # The signing folder, or a whole key folder with it inside.
            if (folder == "signing" and not signs) or (
                rule["key_root"] in value and folder not in KEY_FOLDERS
            ):
                yield Finding("start-up", "signing-folder", str(role.get("code")))
            if folder == "worker" and signs:
                yield Finding("start-up", "signer-app-key", str(role.get("code")))
        if not (web or opens or signs or is_one(rule["job_runners"] + rule["relays"])):
            continue
        mounted = {v.rsplit("/", 1)[-1] for v, mode in binds if mode == "ro"}
        needed = ("web", "signing") if signs else ("web", "worker")
        for folder in needed if opens or signs else ("web",):
            if folder not in mounted:
                yield Finding(
                    "start-up", "no-key-folder", f"{role.get('code')}:{folder}"
                )


def _called(tree: ast.Module | None) -> set[str]:
    if tree is None:
        return set()
    return {_call(node) for node in ast.walk(tree) if isinstance(node, ast.Call)}


def _parsed(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def _dotted(path: str) -> str:
    """The import name of a file of the app."""
    parts = path.removesuffix(".py").split("/")
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


_Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def _level(statements: list[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements of one level, into `if`, `try`, `with` and loops."""
    for node in statements:
        yield node
        if isinstance(node, _Scope):
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _level(getattr(node, field, []))
        for handler in getattr(node, "handlers", []):
            yield from _level(handler.body)


def _imported(nodes: Iterable[ast.AST], path: str) -> dict[str, str]:
    """What each name these imports bind stands for, as a dotted name."""
    package = _dotted(path).split(".")
    if not path.endswith("__init__.py"):
        package = package[:-1]
    found: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for name in node.names:
                first = name.name.split(".")[0]
                found[name.asname or first] = name.name if name.asname else first
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *filter(None, [node.module])])
            for name in node.names:
                found[name.asname or name.name] = f"{module}.{name.name}"
    return found


def _loads(nodes: Iterable[ast.AST], path: str) -> list[str]:
    """What these imports load: a module, or a name that may be one."""
    package = _dotted(path).split(".")
    if not path.endswith("__init__.py"):
        package = package[:-1]
    found: list[str] = []
    for node in nodes:
        if isinstance(node, ast.Import):
            found += [name.name for name in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *filter(None, [node.module])])
            found += [f"{module}.{name.name}" for name in node.names]
    return found


def _set_names(nodes: Iterable[ast.AST]) -> set[str]:
    """The names these nodes give a value of their own, hiding an import."""
    found: set[str] = set()
    for node in nodes:
        if isinstance(node, _Scope):
            found.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            found.add(node.id)
        elif isinstance(node, ast.arg):
            found.add(node.arg)
    return found


def _walked(root: ast.AST) -> list[ast.AST]:
    """The nodes that run with `root`: a function inside a function only when
    something here names it or a decorator registers it."""
    found: list[ast.AST] = []
    waiting: dict[str, ast.AST] = {}
    todo = [root]
    while todo:
        while todo:
            node = todo.pop()
            found.append(node)
            for child in ast.iter_child_nodes(node):
                if (
                    isinstance(child, _Scope)
                    and not child.decorator_list
                    and not isinstance(node, ast.ClassDef)
                ):
                    waiting[child.name] = child
                else:
                    todo.append(child)
        named = {
            n.id
            for n in found
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
        }
        todo = [waiting.pop(name) for name in sorted(named & set(waiting))]
    return found


def _other_start(decorators: list[ast.expr], names: dict[str, str], kind: str) -> bool:
    """A celery signal that a start of this kind never sends."""
    for mark in decorators:
        node = mark.func if isinstance(mark, ast.Call) else mark
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.insert(0, node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            continue
        full = ".".join([names.get(node.id, node.id), *parts]).split(".")
        if full[:2] != ["celery", "signals"] or len(full) < 3:
            continue
        sent_by = "beat" if full[2].startswith("beat_") else None
        if full[2].startswith(("worker_", "celeryd_")):
            sent_by = "worker"
        if sent_by and kind in ("web", "worker", "beat") and kind != sent_by:
            return True
    return False


_APP_OBJECT = re.compile(r"[A-Za-z_]\w*(\.\w+)*:\w+(\(\))?")


def _starts(app: App, files: list[str]) -> list[tuple[str, str]]:
    """The processes the app's compose file and Dockerfile start: kind, module."""
    found: set[tuple[str, str]] = set()
    for name in files:
        lines = app.read(name).splitlines()
        text = "\n".join(n for n in lines if not n.lstrip().startswith("#"))
        words = [w for w in re.split(r"[\s,\[\]\"'=]+", text) if w and w != "-"]
        for at, word in enumerate(words):
            program = word.rsplit("/", 1)[-1]
            after = words[at + 1 : at + 14]
            if program in ("uvicorn", "gunicorn"):
                served = next((w for w in after if _APP_OBJECT.fullmatch(w)), None)
                if served:
                    found.add(("web", served.split(":")[0]))
            elif program == "celery":
                if "celery" in after:
                    after = after[: after.index("celery")]
                option = next(
                    (i for i, w in enumerate(after) if w in ("-A", "--app")), None
                )
                if option is None or option + 1 >= len(after):
                    continue
                module = after[option + 1].split(":")[0]
                rest = after[option + 2 :]
                if "worker" in rest:
                    found.add(("worker", module))
                    if {"-B", "--beat"} & set(rest):
                        found.add(("beat", module))
                elif "beat" in rest:
                    found.add(("beat", module))
            elif program.startswith("python") and after:
                if after[0] == "-m" and len(after) > 1:
                    if after[1] not in ("celery", "uvicorn", "gunicorn"):
                        found.add(("process", after[1]))
                elif after[0].endswith(".py"):
                    found.add(("process", _dotted(after[0].removeprefix("./"))))
    return sorted(found)


class _Installs:
    """Whether what a file runs leads to one of the kernel's own functions.

    By full name: the function itself, under any alias, or through the app's own
    functions and classes. It starts from what runs when the file is loaded
    (and what a decorator registers) and follows the names used from there, so
    a function that nothing uses does not count, nor one that only has the same
    name. Only what is written is read: a call behind a condition that never
    holds still counts, as does a module nothing imports.
    """

    def __init__(self, app: App, wanted: set[str]) -> None:
        self.wanted = wanted
        self.modules = {_dotted(m.path): (m.path, m.tree) for m in app.python if m.tree}
        self.imported: list[str] = []

    def called(self, tree: ast.Module | None, path: str) -> bool:
        if tree is None:
            return False
        # A script is not one of the app's modules; its own functions count.
        self.modules.setdefault(_dotted(path), (path, tree))
        names = self._names(tree, path)
        runs = self._runs(tree, names, "process")
        return self._reaches(runs, tree, path, names, set())

    def module(self, name: str) -> str | None:
        """The app's module that `name` (or `name.object`) stands in."""
        while name and name not in self.modules:
            name = name.rpartition(".")[0]
        return name or None

    def start(self, module: str, kind: str) -> bool:
        """Whether a start that loads `module` installs: its own code and all it
        imports, which runs on import."""
        self.imported = [module]
        seen: set[str] = set()
        loaded: set[str] = set()
        while self.imported:
            parts = self.imported.pop().split(".")
            for end in range(1, len(parts) + 1):
                one = ".".join(parts[:end])
                if one in loaded or one not in self.modules:
                    continue
                loaded.add(one)
                path, tree = self.modules[one]
                names = self._names(tree, path)
                self.imported += _loads(_level(tree.body), path)
                runs = self._runs(tree, names, kind)
                if self._reaches(runs, tree, path, names, seen):
                    return True
        return False

    def _runs(
        self, tree: ast.Module, names: dict[str, str], kind: str
    ) -> list[ast.AST]:
        """What runs when the file is loaded, and what a decorator registers."""
        runs: list[ast.AST] = []
        for node in tree.body:
            if not isinstance(node, _Scope):
                runs.append(node)
            elif node.decorator_list:
                if not _other_start(node.decorator_list, names, kind):
                    runs.append(node)
            elif isinstance(node, ast.ClassDef):
                runs += [n for n in node.body if not isinstance(n, _Scope)]
        return runs

    def _names(self, tree: ast.Module, path: str) -> dict[str, str]:
        """The file's own names: a definition or assignment beats an import."""
        level = list(_level(tree.body))
        own = _set_names(level) | _set_names(
            target
            for node in level
            if isinstance(node, ast.Assign | ast.AnnAssign)
            for target in ast.walk(node)
        )
        found = {k: v for k, v in _imported(level, path).items() if k not in own}
        for node in level:
            if isinstance(node, _Scope):
                found[node.name] = f"{_dotted(path)}.{node.name}"
        return found

    def _full(self, target: str) -> str:
        """Past the app's own re-imports of a name."""
        passed: set[str] = set()
        while target not in passed:
            passed.add(target)
            module, _, name = target.rpartition(".")
            if module not in self.modules:
                break
            path, tree = self.modules[module]
            again = self._names(tree, path).get(name)
            if again is None or again == target:
                break
            target = again
        return target

    def _target(self, node: ast.expr, names: dict[str, str]) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.insert(0, node.attr)
            node = node.value
        if not isinstance(node, ast.Name) or node.id not in names:
            return None
        return self._full(".".join([names[node.id], *parts]))

    def _reaches(
        self,
        runs: list[ast.AST],
        tree: ast.Module,
        path: str,
        names: dict[str, str],
        seen: set[str],
    ) -> bool:
        inside = [node for root in runs for node in _walked(root)]
        # A function's own parameters and variables hide the file's imports.
        hidden = {n.arg for n in inside if isinstance(n, ast.arg)} | {
            n.id
            for n in inside
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        here = f"{_dotted(path)}."
        local = {
            k: v for k, v in names.items() if k not in hidden or v.startswith(here)
        }
        # The file's level imports are in `names`; here, a function's own.
        level = {id(n) for n in _level(tree.body)}
        imports = [
            n
            for n in inside
            if isinstance(n, ast.Import | ast.ImportFrom) and id(n) not in level
        ]
        local.update(_imported(imports, path))
        self.imported += _loads(imports, path)
        for node in inside:
            if isinstance(node, ast.Call):
                if self._target(node.func, local) in self.wanted:
                    return True
            if isinstance(node, ast.Name | ast.Attribute):
                target = self._target(node, local)
                if target and self._follow(target, seen):
                    return True
        return False

    def _follow(self, target: str, seen: set[str]) -> bool:
        """Into the app's own function or class of that name."""
        module, _, name = target.rpartition(".")
        if target in seen or module not in self.modules:
            return False
        seen.add(target)
        path, tree = self.modules[module]
        names = self._names(tree, path)
        return any(
            self._reaches([node], tree, path, names, seen)
            for node in _level(tree.body)
            if isinstance(node, _Scope) and node.name == name
        )


def _missing_install(
    app: App, rules: dict, calls: str, classified: list[scripts.Script]
) -> Iterator[str]:
    """The processes that open a database and never make one of `calls`."""
    rule = rules["start"]
    installs = _Installs(app, set(rule[calls]))
    # The application's factory sets up the log, and with it the install.
    served = _Installs(app, set(rule[calls]) | set(rule["factory_calls"]))
    declared = False
    for kind, name in _starts(app, rule["start_files"]):
        module = served.module(name)
        if module:
            declared = True
            if not served.start(module, kind):
                yield f"{kind}:{module}"
    if not declared and not any(served.called(m.tree, m.path) for m in app.python):
        yield "application"
    for name in rule["alembic_environments"]:
        text = app.read(name)
        if text and not installs.called(_parsed(text), name):
            yield name
    for script in classified:
        # A developer check and demo data hold made-up rows only.
        if script.kind in ("developer-check", "demo-data"):
            continue
        tree = _parsed(app.read(script.path))
        opens = _called(tree) & set(rule["engine_calls"])
        if opens and not installs.called(tree, script.path):
            yield script.path


def database_errors(
    app: App, rules: dict, classified: list[scripts.Script]
) -> Iterator[Finding]:
    """A process whose database error texts keep the values of rows."""
    for subject in _missing_install(app, rules, "cleaning_calls", classified):
        yield Finding("start-up", "database-errors-not-cleaned", subject)


def locked_reads(
    app: App, rules: dict, classified: list[scripts.Script]
) -> Iterator[Finding]:
    """A process where a locked read hands back the values from before the lock."""
    calls = "locked_read_calls"
    for subject in _missing_install(app, rules, calls, classified):
        yield Finding("start-up", "locked-reads-not-fresh", subject)


def _environment_reads(module: Module) -> Iterator[str]:
    for node in ast.walk(module.tree) if module.tree else ():
        if isinstance(node, ast.Call) and node.args:
            func = ast.unparse(node.func)
            if func in {"os.getenv", "os.environ.get", "getenv", "environ.get"}:
                yield _constant(node.args[0]) or "(computed)"
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.ctx, ast.Load)
            and ast.unparse(node.value) in {"os.environ", "environ"}
        ):
            yield _constant(node.slice) or "(computed)"


def settings(app: App, rules: dict, standard: dict) -> Iterator[Finding]:
    names = set(standard["environment"])
    own: Counter[str] = Counter()
    for module in app.python:
        reads = list(_environment_reads(module))
        if reads:
            yield Finding("settings", "read-around", module.path, len(reads))
            own.update(n for n in reads if n not in names and n != "(computed)")
        for node in ast.walk(module.tree) if module.tree else ():
            if isinstance(node, ast.ClassDef) and re.match(
                rules["settings"]["tables"], node.name
            ):
                if any(_name(t) == "__tablename__" for t in _assigned(node)):
                    yield Finding("settings", "own-store", f"{module.path}:{node.name}")
    for name in sorted(own):
        yield Finding("settings", "name-not-starters", name)


def _assigned(node: ast.ClassDef) -> Iterator[ast.AST]:
    for item in node.body:
        if isinstance(item, ast.Assign):
            yield from item.targets


def table_names(app: App, standard: dict) -> Iterator[Finding]:
    """An app table with a Starter table's name."""
    taken = set(standard["tables"])
    for module in app.python:
        for node in ast.walk(module.tree) if module.tree else ():
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if isinstance(item, ast.Assign) and any(
                    _name(t) == "__tablename__" for t in item.targets
                ):
                    name = _constant(item.value)
                    if name in taken:
                        yield Finding("database", "starter-table-name", name)


def migrations(app: App, rules: dict) -> Iterator[Finding]:
    """An alembic environment of the app's own that does not record."""
    rule = rules["migrations"]
    for path in sorted(app.root.rglob(rule["files"])):
        name = path.relative_to(app.root)
        if set(name.parts[:-1]) & set(rule["skip_dirs"]) or path.is_symlink():
            continue
        try:
            tree = ast.parse(path.read_text("utf-8", "replace"))
        except SyntaxError:
            yield Finding("database", "migrations-unreadable", name.as_posix())
            continue
        called = {_call(node) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        if "run_migrations" in called and not called & set(rule["accepted"]):
            yield Finding(
                "database",
                "unrecorded-migrations",
                name.as_posix(),
                detail=rule["add"],
            )


def screens(app: App, rules: dict) -> Iterator[Finding]:
    rule = rules["screens"]
    elements = re.compile(rf"<({'|'.join(rule['elements'])})\b", re.I)
    hidden = re.compile(r"<input\b[^>]*type=[\"']hidden", re.I)
    for path, text in app.templates:
        styles = len(re.findall(r"(?<![-\w])style\s*=|<style\b", text, re.I))
        if styles:
            yield Finding("screens", "inline-style", path, styles)
        raw = len(elements.findall(text)) - len(hidden.findall(text))
        if raw > 0:
            yield Finding("screens", "raw-element", path, raw)
        if re.search(rule["own_component_dirs"], path) and "{% macro" in text:
            yield Finding("screens", "own-component", path)


#: The list that came with the package set the app is locked to, in its root.
SET_LIST = "starter-set.json"


def _set_list(text: str) -> tuple[dict[str, list[tuple[str, str]]], set[str]] | None:
    """Package to its (version, file hash) pairs, and the source commits named;
    ``None`` when the list cannot be read in full."""
    fields = ("package", "version", "source_commit", "file", "sha256")
    try:
        rows = json.loads(text)["packages"]
        entries = [{key: str(row[key]) for key in fields} for row in rows]
    except (ValueError, KeyError, TypeError):
        return None
    if not entries or not all(
        re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) for row in entries
    ):
        return None
    files: dict[str, list[tuple[str, str]]] = {}
    for row in entries:
        name = row["package"].lower().replace("_", "-")
        files.setdefault(name, []).append((row["version"], row["sha256"]))
    return files, {row["source_commit"] for row in entries}


def package_set(app: App, standard: dict) -> Iterator[Finding]:
    """The lock matches the set's list exactly for every Starter package: every
    ``dotmac-`` package locked to a file, and every one the standard names."""
    if not (app.root / SET_LIST).is_file():
        files = [
            (name, version)
            for name, version, hashes in app.locked_entries
            if name.startswith("dotmac-") and hashes
        ]
        # A wheel with a local version label is a build from a set: it needs the
        # list. A source directory (no file hash) is the app's own workspace.
        if any("+" in version for _, version in files):
            names = ", ".join(sorted({name for name, _ in files}))
            yield Finding(
                "versions",
                "no-set-list",
                SET_LIST,
                detail=f"cannot be checked: {names}",
            )
        return
    read = _set_list(app.read(SET_LIST))
    if read is None:
        yield Finding("versions", "bad-set-list", SET_LIST)
        return
    listed, commits = read
    if len(commits) != 1:
        yield Finding("versions", "mixed-set", SET_LIST)
    wrong: dict[tuple[str, str], str] = {}
    for name, version, hashes in app.locked_entries:
        starter = name in standard["distributions"] or name in listed
        if not (starter or (name.startswith("dotmac-") and hashes)):
            continue
        expected = listed.get(name, [])
        if not expected:
            wrong[name, "not-in-set"] = version
        elif version not in {v for v, _ in expected}:
            wrong[name, "set-version"] = version
        elif not hashes:
            wrong[name, "no-hash"] = version
        elif not hashes <= {digest for v, digest in expected if v == version}:
            wrong[name, "set-hash"] = version
    for (name, rule), version in sorted(wrong.items()):
        yield Finding("versions", rule, name, detail=f"locked {version}")


def versions(app: App, standard: dict) -> Iterator[Finding]:
    yield from package_set(app, standard)
    for name, expected in sorted(standard["building_blocks"].items()):
        if name == "python":
            match = re.search(
                r"^FROM\s+\S*python:(\d+\.\d+)", app.read("Dockerfile"), re.M
            )
            found = match.group(1) if match else "not stated"
        else:
            found = app.locked.get(name, "")
        if found and found != expected:
            yield Finding(
                "versions", "differs", name, detail=f"{found}, Starter has {expected}"
            )


def exceptions(app: App, rules: dict) -> Iterator[Finding]:
    """Code that names a role, a person or an app. Values are never reported."""
    rule = rules["exceptions"]
    identity = re.compile(rule["identity"], re.I)
    placeholder = re.compile(rule["placeholder_domains"])
    email = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")
    for module in app.python:
        found: Counter[str] = Counter()
        for node in ast.walk(module.tree) if module.tree else ():
            if isinstance(node, ast.Compare):
                sides = [node.left, *node.comparators]
                literal = any(
                    _constant(s)
                    or (
                        isinstance(s, ast.Tuple | ast.List | ast.Set)
                        and any(_constant(e) for e in s.elts)
                    )
                    for s in sides
                )
                if literal and any(identity.search(_name(s)) for s in sides):
                    found["named-in-comparison"] += 1
            elif _call(node) in rule["calls"] and any(
                _constant(a)
                for a in node.args  # type: ignore[attr-defined]
            ):
                found["named-role-gate"] += 1
            elif (
                (text := _constant(node))
                and email.match(text)
                and not placeholder.search(text)
            ):
                found["address-in-code"] += 1
        for kind, count in sorted(found.items()):
            yield Finding("exceptions", kind, module.path, count)


def _number_differences(app: App, rules: dict) -> list[tuple[str, str, int, str]]:
    if "demo_data" not in app.cache:
        app.cache["demo_data"] = scripts.demo_data(app.root, rules)
    demo: frozenset[str] = app.cache["demo_data"]  # type: ignore[assignment]
    return numbers.differences(app, rules["numbers"], demo)


def numbering(app: App, rules: dict) -> Iterator[Finding]:
    for rule, subject, count, detail in _number_differences(app, rules):
        yield Finding("numbers", rule, subject, count, detail)


def script_rule(
    found: list[scripts.Script], rules: dict, today: date
) -> Iterator[Finding]:
    for script in found:
        if problem := scripts.problem(script, rules, today):
            yield Finding("scripts", problem[0], script.path, detail=problem[1])


def inbox(app: App, rules: dict) -> Iterator[Finding]:
    """An app with channels and no way to receive their messages, or the other
    way round, or with no way to keep the ticket made of a conversation tied to
    it."""
    rule = rules["inbox"]
    if "dotmac-inbox" not in app.locked:
        return

    def calls(wanted: list[str]) -> bool:
        installs = _Installs(app, set(wanted))
        return any(installs.called(m.tree, m.path) for m in app.python)

    def nodes() -> Iterator[ast.AST]:
        for module in app.python:
            if module.tree:
                yield from ast.walk(module.tree)

    declared = any(
        isinstance(node, ast.Constant) and node.value == rule["contract"]
        for node in nodes()
    )
    declared = declared or calls(rule["contract_calls"])
    bound = calls(rule["channel_calls"])
    if bound and not declared:
        yield Finding("start-up", "inbox-contract-missing", "application")
    if declared and not bound:
        yield Finding("start-up", "inbox-channels-not-bound", "application")
    if "dotmac-ticketing" not in app.locked:
        return
    linked = any(
        (
            isinstance(node, ast.ImportFrom)
            and node.module == rule["link_module"]
            and {"LINK", "LINK_KIND"} & {a.name for a in node.names}
        )
        or (
            isinstance(node, ast.Call)
            and ast.unparse(node.func).endswith("LinkKind")
            and node.args
            and _constant(node.args[0]) == rule["link_kind"]
        )
        for node in nodes()
    )
    if not linked and not calls(rule["link_calls"]):
        yield Finding("start-up", "inbox-link-kind-missing", "application")


def run_all(
    app: App,
    rules: dict,
    standard: dict,
    classified: list[scripts.Script] | None = None,
    today: date | None = None,
) -> list[Finding]:
    if classified is None:
        classified = scripts.classify(app.root, rules)
    from dotmac_app_check.alerts import alerts, switched_on, table_check

    started = list(start(app, rules))
    thin = not any(f.rule == "not-through-starter" for f in started)
    found = [
        *table_check(app, rules, thin),
        *alerts(app, rules),
        *switched_on(app, rules),
        *script_rule(classified, rules, today or date.today()),
        *modules(app, rules, standard),
        *started,
        *background(app, rules),
        *key_folders(app, rules),
        *database_errors(app, rules, classified),
        *locked_reads(app, rules, classified),
        *inbox(app, rules),
        *table_names(app, standard),
        *migrations(app, rules),
        *settings(app, rules, standard),
        *screens(app, rules),
        *versions(app, standard),
        *exceptions(app, rules),
        *numbering(app, rules),
    ]
    merged: dict[str, Finding] = {}
    for item in found:
        if item.id in merged:
            item = Finding(
                item.check,
                item.rule,
                item.subject,
                merged[item.id].count + item.count,
                item.detail,
            )
        merged[item.id] = item
    return sorted(merged.values())
