"""Every script and entry point of an app has one kind.

What the kinds are and what counts as evidence is data (`[scripts]` in the rules
file). A script with no evidence is "unclassified"; nothing is guessed from its
name. Nothing here runs a script.
"""

from __future__ import annotations

import ast
import re
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path

from .packaged import commands

UNCLASSIFIED = "unclassified"
#: Proven from the source (`packaged`), never granted by a declaration.
PACKAGE_COMMAND = "package-command"
_TOKEN = re.compile(r"[\w@.\-/]+")


@dataclass
class Script:
    path: str
    text: str = ""
    tree: ast.Module | None = None
    kind: str = UNCLASSIFIED
    evidence: list[str] = field(default_factory=list)
    declared: dict[str, str] = field(default_factory=dict)

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix

    @cached_property
    def imports(self) -> frozenset[str]:
        found: set[str] = set()
        for node in ast.walk(self.tree) if self.tree else ():
            if isinstance(node, ast.Import):
                found.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                found.add(node.module)
                found.update(f"{node.module}.{a.name}" for a in node.names)
        return frozenset(found)

    @cached_property
    def words(self) -> frozenset[str]:
        """String constants, so an argument list counts and a comment does not."""
        return frozenset(
            node.value
            for node in (ast.walk(self.tree) if self.tree else ())
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )

    @cached_property
    def code_words(self) -> frozenset[str]:
        """The same without docstrings, which may show how a script is run."""
        said = {
            id(node.value)
            for node in (ast.walk(self.tree) if self.tree else ())
            if isinstance(node, ast.Expr)
        }
        return frozenset(
            node.value
            for node in (ast.walk(self.tree) if self.tree else ())
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in said
        )


def _read(path: Path) -> str:
    return path.read_text("utf-8", "replace")


def _walk(root: Path, skip: set[str]) -> Iterator[tuple[str, Path]]:
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if set(relative.parts[:-1]) & skip or path.is_symlink():
            continue
        if path.is_file():
            yield relative.as_posix(), path


def _in_dirs(name: str, dirs: list[str]) -> bool:
    return any(name.startswith(f"{d}/") for d in dirs)


def _has_main(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)
        for node in tree.body
    )


def _only_defines(tree: ast.Module) -> bool:
    """A helper other scripts import: running it would do nothing."""
    quiet = (
        ast.Import,
        ast.ImportFrom,
        ast.FunctionDef,
        ast.AsyncFunctionDef,
        ast.ClassDef,
        ast.Assign,
        ast.AnnAssign,
    )
    for node in tree.body:
        if isinstance(node, quiet):
            continue
        if isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Constant):
                continue
            if ast.unparse(node.value).startswith("sys.path."):
                continue
        if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
            continue
        return False
    return True


def find(root: Path, rules: dict) -> tuple[list[Script], list[tuple[str, Path]]]:
    """The scripts and entry points, and every file that could call one."""
    rule = rules["scripts"]
    skip, dirs = set(rule["skip_dirs"]), rule["dirs"]
    schema = set(rule["schema_dirs"])
    scripts: list[Script] = []
    files = list(_walk(root, skip))
    for name, path in files:
        inside = _in_dirs(name, dirs)
        if not inside and set(name.split("/")[:-1]) & schema:
            continue
        suffix = path.suffix
        if suffix == ".py":
            text = _read(path)
            try:
                tree = ast.parse(text)
            except SyntaxError:
                tree = None
            if tree is None:
                if not inside:
                    continue
            elif not _has_main(tree) and (not inside or _only_defines(tree)):
                continue
            scripts.append(Script(name, text, tree))
        elif suffix in rule["shell_suffixes"] or (
            inside and suffix in rule["suffixes"]
        ):
            scripts.append(Script(name, _read(path)))
        elif not suffix:
            with path.open("rb") as handle:
                if handle.read(2) == b"#!":
                    scripts.append(Script(name, _read(path)))
    scripts.extend(_declared_entry_points(files, scripts))
    return sorted(scripts, key=lambda s: s.path), files


def _console_scripts(
    files: Sequence[tuple[str, Path]],
) -> Iterator[tuple[str, str, str]]:
    """(project file, entry-point name, module) for every declared console script."""
    for name, path in files:
        if path.name != "pyproject.toml":
            continue
        try:
            data = tomllib.loads(_read(path))
        except tomllib.TOMLDecodeError:
            continue
        declared = {
            **data.get("tool", {}).get("poetry", {}).get("scripts", {}),
            **data.get("project", {}).get("scripts", {}),
        }
        for entry, target in sorted(declared.items()):
            yield name, entry, str(target).split(":")[0]


def _declared_entry_points(
    files: list[tuple[str, Path]], scripts: list[Script]
) -> Iterator[Script]:
    """Console scripts of a project file whose module is not already listed."""
    listed = {s.path for s in scripts}
    for name, entry, module in _console_scripts(files):
        file = module.replace(".", "/") + ".py"
        if not any(s == file or s.endswith(f"/{file}") for s in listed):
            yield Script(f"{name}#{entry}")


class _Names:
    """Which scripts a piece of text names: by path, module or unique file name.

    A schedule also runs a command by what the installed package offers: its
    entry-point name, or the module name it is imported by.
    """

    def __init__(
        self, scripts: list[Script], files: Sequence[tuple[str, Path]] = ()
    ) -> None:
        self.by_path = {s.path: s.path for s in scripts}
        self.by_module: dict[str, str] = {}
        names: dict[str, list[str]] = {}
        for script in scripts:
            if script.suffix == ".py":
                dotted = script.path.removesuffix(".py").replace("/", ".")
                dotted = dotted.removesuffix(".__main__")
                if "." in dotted:
                    self.by_module[dotted] = script.path
            names.setdefault(Path(script.path).name, []).append(script.path)
        self.by_name = {n: p[0] for n, p in names.items() if len(p) == 1 and "." in n}
        self.installed: dict[str, set[str]] = {}
        for script in scripts:
            _, marker, inner = script.path.rpartition("src/")
            if marker and script.suffix == ".py":
                dotted = inner.removesuffix(".py").replace("/", ".")
                dotted = dotted.removesuffix(".__main__")
                self.installed.setdefault(dotted, set()).add(script.path)
        listed = {s.path for s in scripts}
        for project, entry, module in _console_scripts(files):
            file = module.replace(".", "/") + ".py"
            targets = {p for p in listed if p == file or p.endswith(f"/{file}")}
            targets = targets or {f"{project}#{entry}"}
            for name in (entry, module):
                self.installed.setdefault(name, set()).update(targets)

    def scheduled(self, line: str) -> set[str]:
        found = self.named(line)
        for token in _TOKEN.findall(line):
            token = token.strip(".")
            for name in (token, token.rsplit("/", 1)[-1]):
                found |= self.installed.get(name, set())
        return found

    def named(self, line: str) -> set[str]:
        found = set()
        for token in _TOKEN.findall(line):
            token = token.strip(".")
            parts = token.split("/")
            for start in range(len(parts)):
                if hit := self.by_path.get("/".join(parts[start:])):
                    found.add(hit)
                    break
            else:
                if hit := self.by_module.get(token) or self.by_name.get(parts[-1]):
                    found.add(hit)
        return found


def _make_lines(text: str) -> Iterator[tuple[str, str]]:
    target = ""
    for line in text.splitlines():
        if line.startswith("\t"):
            yield target, line
        elif match := re.match(r"([\w.-]+)\s*:(?!=)", line):
            target = match.group(1)


def _outside_evidence(
    rule: dict, files: list[tuple[str, Path]], names: _Names
) -> dict[str, dict[str, set[tuple[str, str]]]]:
    """script -> evidence group -> {(kind, why)} from the files that call it."""
    found: dict[str, dict[str, set[tuple[str, str]]]] = {}
    not_a_call = re.compile(rule["not_a_call"])
    crontab = re.compile(rule["crontab"])
    timers = {n.removesuffix(".timer") for n, _ in files if n.endswith(".timer")}

    def add(script: str, group: str, kind: str, why: str) -> None:
        found.setdefault(script, {}).setdefault(group, set()).add((kind, why))

    schedule = [
        (g["group"], s["kind"]) for g in rule["evidence"] for s in g.get("schedule", ())
    ]
    for name, path in files:
        callers = [
            (g["group"], c["kind"], c.get("lines", ""))
            for g in rule["evidence"]
            for c in g.get("caller", ())
            if re.search(c["files"], name)
        ]
        if name.endswith(".service") and name.removesuffix(".service") in timers:
            callers = []
        timed = name.removesuffix(".service") in timers and name.endswith(".service")
        is_cron = re.search(r"(^|/)(crontab[^/]*|cron\.d/[^/]+|[^/]+\.cron)$", name)
        is_make = path.name == "Makefile" or path.suffix == ".mk"
        is_text = path.suffix in {".md", ".sh", ".bash", ".txt", ".py", ""}
        if not (callers or timed or is_cron or is_make or is_text):
            continue
        if path.stat().st_size > 2_000_000:
            continue
        text = _read(path)
        for line in text.splitlines():
            if not (timed or is_cron or crontab.search(line)):
                continue
            for script in names.scheduled(line):
                for group, kind in schedule:
                    add(script, group, kind, f"schedule in {name}")
        if callers:
            for line in text.splitlines():
                if not_a_call.search(line):
                    continue
                for script in names.named(line):
                    for group, kind, only in callers:
                        if re.search(only, line):
                            add(script, group, kind, f"run by {name}")
        if is_make:
            for target, line in _make_lines(text):
                for script in names.named(line):
                    for group in rule["evidence"]:
                        for make in group.get("make", ()):
                            if re.search(make["targets"], target):
                                why = f"make {target}"
                                add(script, group["group"], make["kind"], why)
                                break
                        else:
                            continue
                        break
    return found


def _own_evidence(script: Script, group: dict) -> Iterator[tuple[str, str]]:
    for item in group.get("imports", ()):
        for module in item["modules"]:
            if any(i == module or i.startswith(f"{module}.") for i in script.imports):
                yield item["kind"], f"imports {module}"
    for item in group.get("runs", ()):
        for program in item["programs"]:
            in_shell = rf"^(?!\s*(?:#|--|//)).*(?<![\w-]){program}(?![\w-])"
            if (
                program in script.words
                if script.suffix == ".py"
                else re.search(in_shell, script.text, re.M)
            ):
                yield item["kind"], f"runs {program}"
    for item in group.get("text", ()):
        if re.search(item.get("files", ""), script.path) and re.search(
            item["pattern"], script.text, re.M
        ):
            if item.get("unless") and re.search(
                item["unless"], script.text, re.M | re.I
            ):
                continue
            yield item["kind"], f"contains /{item['pattern'][:40]}/"
    for item in group.get("path", ()):
        if re.search(item["pattern"], script.path):
            yield item["kind"], f"lives under /{item['pattern']}/"


def _declaration(script: Script, rule: dict) -> None:
    head = "\n".join(script.text.splitlines()[: rule["declaration_lines"]])
    if match := re.search(rule["declaration"], head, re.M):
        fields = dict(re.findall(r"(\w+)=(\S+)", match.group(2)))
        script.declared = {"kind": match.group(1), **fields}


def _scheduled(rule: dict, groups: dict[str, set[tuple[str, str]]]) -> bool:
    return any(g.get("schedule") and groups.get(g["group"]) for g in rule["evidence"])


def classify(root: Path, rules: dict) -> list[Script]:
    rule = rules["scripts"]
    scripts, files = find(root, rules)
    names = _Names(scripts, files)
    outside = _outside_evidence(rule, files, names)
    kinds = {k["id"] for k in rule["kind"]}
    saves = re.compile(rule["saves_data"], re.M)

    def decide(script: Script, groups: dict[str, set[tuple[str, str]]]) -> None:
        for group in rule["evidence"]:
            found = set(_own_evidence(script, group))
            found |= groups.get(group["group"], set())
            if script.declared.get("kind") in kinds and not group.get("schedule"):
                continue
            if not found:
                continue
            script.evidence = sorted(why for _, why in found)
            named = {kind for kind, _ in found}
            if len(named) == 1:
                script.kind = named.pop()
            return

    packaged = commands(root, rules, files)
    for script in scripts:
        _declaration(script, rule)
        declared = script.declared.get("kind", "")
        groups = outside.get(script.path, {})
        decide(script, groups)
        if packaged.get(script.path) == "" and not _scheduled(rule, groups):
            script.kind = PACKAGE_COMMAND
            script.evidence = ["a tested command its own package declares"]
        elif declared == PACKAGE_COMMAND:
            script.kind = UNCLASSIFIED
            why = packaged.get(script.path, "no package declares it as an entry point")
            script.evidence = [f"claims to be a package command: {why or 'scheduled'}"]
        elif declared in kinds:
            overruled = script.kind == "repeated" and declared == "developer-check"
            if not overruled:
                script.kind = declared
                script.evidence = ["declared in the script"]

    # What a classified script runs or imports is work of the same kind.
    by_path = {s.path: s for s in scripts}
    for _ in range(len(scripts)):
        callers: dict[str, set[tuple[str, str]]] = {}
        for caller in scripts:
            if caller.kind in (UNCLASSIFIED, PACKAGE_COMMAND):
                continue
            if caller.suffix in rule["shell_suffixes"]:
                lines = [
                    line
                    for line in caller.text.splitlines()
                    if not line.lstrip().startswith("#")
                ]
            else:
                lines = sorted(caller.imports)
            for line in lines:
                for target in names.named(line):
                    if (
                        target != caller.path
                        and by_path[target].kind == UNCLASSIFIED
                        and _in_dirs(target, rule["dirs"])
                    ):
                        callers.setdefault(target, set()).add(
                            (caller.kind, f"run by {caller.path}")
                        )
        changed = False
        for path, found in callers.items():
            named = {kind for kind, _ in found}
            script = by_path[path]
            if len(named) == 1 and not script.evidence:
                script.kind = named.pop()
                script.evidence = sorted(why for _, why in found)
                changed = True
        if not changed:
            break

    for script in scripts:
        if script.kind != "developer-check" or script.declared:
            continue
        if saves.search(script.text):
            script.kind = UNCLASSIFIED
            script.evidence.append("run by checks, but it saves data")
        elif not _in_dirs(script.path, rule["dirs"]):
            script.kind = UNCLASSIFIED
            script.evidence.append("run by checks, but it is part of the app")
    return scripts


def _uses(caller: Script, names: _Names) -> set[str]:
    """The scripts a Python or shell file imports or names in its code."""
    if caller.tree is None:
        lines = [x for x in caller.text.splitlines() if not x.lstrip().startswith("#")]
        return {hit for line in lines for hit in names.named(line)}
    found = {hit for text in caller.code_words for hit in names.named(text)}
    here = Path(caller.path).parts[:-1]
    for node in ast.walk(caller.tree):
        relative = bool(getattr(node, "level", 0))
        if isinstance(node, ast.Import):
            asked = [("", a.name) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            within = "/".join(here[: len(here) - node.level + 1]) if node.level else ""
            module = node.module or ""
            asked = [(within, module)] + [
                (within, f"{module}.{a.name}".strip(".")) for a in node.names
            ]
        else:
            continue
        for within, module in asked:
            path = "/".join(p for p in (within, module.replace(".", "/")) if p)
            for file in (f"{path}.py", f"{path}/__init__.py"):
                # A script folder may be on the search path: `import seed`.
                found.update(
                    s
                    for s in names.by_path
                    if s == file or (not relative and s.endswith(f"/{file}"))
                )
    return found


#: Files whose lines start a program, beside the shell files.
_STARTERS = re.compile(
    r"(^|/)(Dockerfile[^/]*|[^/]*\.Dockerfile|Procfile[^/]*|pyproject\.toml"
    r"|[^/]*compose[^/]*\.ya?ml|[^/]*\.service(\.(j2|in|tmpl|template))?)$"
)
_WORKFLOW = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
#: A workflow that runs by the clock, in block or inline form.
_TIMED = re.compile(
    r"""^\s*schedule\s*:|^\s*["']?on["']?\s*:\s*\{.*\bschedule\b""", re.M
)
#: A loop opens at a line's start or after what joins two commands.
_OPENS = re.compile(r"(?:^\s*|[;|&({]\s*|\b(?:do|then|else)\s+)(?:while|until|for)\b")
_CLOSES = re.compile(r"(?:^|[;&])\s*done\b")


def _looped(text: str) -> Iterator[str]:
    """The lines of a shell file that stand inside a loop."""
    depth = 0
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        depth += len(_OPENS.findall(line))
        if depth:
            yield line
        depth = max(depth - len(_CLOSES.findall(line)), 0)


def _started(rule: dict, files: list[tuple[str, Path]], names: _Names) -> set[str]:
    """Scripts a deployment, an image, a timed workflow, a shell loop or a
    project command starts: these run without a developer asking."""
    not_a_call = re.compile(rule["not_a_call"])
    found: set[str] = set()
    for name, path in files:
        shell = path.suffix in rule["shell_suffixes"]
        workflow = bool(_WORKFLOW.search(name))
        if not (shell or workflow or _STARTERS.search(name)):
            continue
        text = _read(path)
        if workflow and not _TIMED.search(text):
            continue
        for line in _looped(text) if shell else text.splitlines():
            if not not_a_call.search(line):
                found |= names.scheduled(line) - {name}
    return found


def apart(root: Path, rules: dict, paths: set[str]) -> frozenset[str]:
    """Those of `paths` that are the script rule's business alone.

    Such a script says its kind in its first lines, no code outside the script
    folders imports or names it, directly or through another script or helper,
    and nothing starts it, or a script that reaches it, on its own: no
    schedule, deployment, image, shell file or project command.
    """
    rule = rules["scripts"]
    said = {}
    for name in paths:
        if _in_dirs(name, rule["dirs"]) and (root / name).is_file():
            script = Script(name, _read(root / name))
            _declaration(script, rule)
            if script.declared:
                said[name] = script.declared["kind"]
    if not said:
        return frozenset()
    kinds = {k["id"] for k in rule["kind"]}
    declared = {
        s.path
        for s in classify(root, rules)
        if said.get(s.path) in kinds and s.kind != UNCLASSIFIED
    }
    scripts, files = find(root, rules)
    by_path = {s.path: s for s in scripts}
    product: list[Script] = []
    for name, path in files:
        if path.suffix != ".py" or name in by_path:
            continue
        text = _read(path)
        try:
            read = Script(name, text, ast.parse(text))
        except (SyntaxError, ValueError):
            read = Script(name, text)
        if _in_dirs(name, rule["dirs"]):
            by_path[name] = read  # a helper carries the use on
        else:
            product.append(read)
    names = _Names([*by_path.values()], files)
    reached = {
        script
        for script, groups in _outside_evidence(rule, files, names).items()
        if _scheduled(rule, groups)
    }
    reached |= _started(rule, files, names)
    for caller in product:
        reached |= _uses(caller, names)
    waiting = list(reached)
    while waiting:
        new = _uses(by_path[waiting.pop()], names) - reached
        reached |= new
        waiting.extend(new)
    return frozenset(declared - reached)


def demo_data(root: Path, rules: dict) -> frozenset[str]:
    """The files in a script folder that say they are demo data, and are.

    One that a schedule or a deployment runs, or that any file outside the tests
    imports or names, is part of the work and its claim does not count. Only
    checks and other demo data may run it.
    """
    rule = rules["scripts"]
    claimed: dict[str, Script] = {}
    for name, path in _walk(root, set(rule["skip_dirs"])):
        if _in_dirs(name, rule["dirs"]) and path.suffix in rule["suffixes"]:
            script = Script(name, _read(path))
            _declaration(script, rule)
            if script.declared.get("kind") == "demo-data":
                claimed[name] = script
    if not claimed:
        return frozenset()
    scripts, files = find(root, rules)
    listed = {s.path for s in scripts}
    names = _Names([*scripts, *(s for n, s in claimed.items() if n not in listed)])
    used = {
        script
        for script, groups in _outside_evidence(rule, files, names).items()
        if set(groups) - set(rule["demo_may_be_run_by"])
    }
    callers: dict[str, set[str]] = {}
    for name, path in files:
        if path.suffix != ".py" and path.suffix not in rule["shell_suffixes"]:
            continue
        text = _read(path)
        try:
            tree = ast.parse(text) if path.suffix == ".py" else None
        except (SyntaxError, ValueError):
            tree = None
        for hit in _uses(Script(name, text, tree), names) & set(claimed) - {name}:
            callers.setdefault(hit, set()).add(name)
    demo = set(claimed) - used
    while refused := {n for n in demo if callers.get(n, set()) - demo}:
        demo -= refused
    return frozenset(demo)


def problem(script: Script, rules: dict, today: date) -> tuple[str, str] | None:
    """(difference, detail) when a script may not stay as it is."""
    kinds = {k["id"]: k for k in rules["scripts"]["kind"]}
    kind = kinds.get(script.kind, {})
    if not kind.get("passes"):
        return "outside-rule", script.kind
    missing = [n for n in kind.get("needs", ()) if not script.declared.get(n)]
    if "ends" in kind.get("needs", ()) and script.declared.get("ends"):
        try:
            ends = date.fromisoformat(script.declared["ends"])
        except ValueError:
            return "outside-rule", f"{script.kind}: end date is not YYYY-MM-DD"
        if ends < today:
            return "expired", f"{script.kind}: ended {ends.isoformat()}"
    if missing:
        return "outside-rule", f"{script.kind}: no {' or '.join(missing)}"
    return None
