#!/usr/bin/env python3
# script-kind: developer-check
"""Is this copy fit to run tests in? One line per fault, before the long run.

For dotmac_starter_mt, dotmac_sub and dotmac_erp. Standard library only; what
needs the project's packages runs in the project's own interpreter::

    python3 -I scripts/test_preflight.py --repo PATH --python VENV/bin/python \\
        --commit HASH --trunk BRANCH [--base HASH] [--impact NOTE] \
        [--tags-from SOURCE_CHECKOUT] [--no-database]

When what --commit changed since it left --trunk touches an existing expectation,
the impact note must carry an independent reader's line for that base and that list (see
test_impact.py). The reader's and author's names must differ; that is all this
can prove about who read it.

A tree that is not clean is refused. Every variable whose name ends in
DATABASE_URL must name a disposable database, also with --no-database. A .env
in the copy or a parent folder is refused by its name; it is never opened.

Run it with the environment the tests will run with. Exit 0: no fault. Exit 1:
one ``ENVIRONMENT <check>: <message>`` line per fault. Exit 2: bad arguments.
Values of variables and database URLs are never printed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess  # nosec B404 - git, docker and the project's interpreter
import sys
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

# git here never fetches what this partial clone lacks (D-1369)
os.environ["GIT_NO_LAZY_FETCH"] = "1"

#: What differs between the three repositories.
PROFILES = {
    "starter": {
        "commit_files": [],
        # The tests that read release history pass by seeing nothing without it.
        "tags": ["dotmac-kernel-v*"],
        "extensions": [],
        "roles": ["app_user", "platform_api", "app_admin"],
    },
    "sub": {
        "commit_files": [
            # The files whose commits the tests read from git; other hashes in
            # this repository name commits of other repositories.
            "scripts/ci/migrations_production_roles.py",
            "scripts/ci/immutable_predecessor.py",
        ],
        "tags": [],
        "extensions": ["postgis", "postgis_topology", "pg_trgm", "btree_gist"],
        "roles": ["app_user", "platform_api", "app_admin", "dotmac_app"],
    },
    "erp": {
        "commit_files": [],
        "tags": [],
        "extensions": [],
        "roles": ["app_user", "platform_api", "app_admin"],
        # Its integration tests set what only a superuser may set.
        "superuser": "TEST_MIGRATION_DATABASE_URL",
    },
}
_DISPOSABLE = re.compile(r"(?:^|_)(?:test|pytest|ci|e2e|migration)(?:_|$)", re.I)
_PINNED_COMMIT = re.compile(
    r"(?:_COMMIT\b[^=\n]*|\bcommit)=?\s*=\s*\(?\s*[\"']([0-9a-f]{40})[\"']"
)


def profile_of(repo: Path) -> str:
    if (repo / "packages" / "dotmac-kernel").is_dir():
        return "starter"
    if (repo / "app" / "starter_tables.py").is_file():
        return "sub"
    return "erp"


def _run(command: list[str], cwd: Path, timeout: float) -> tuple[int, str]:
    try:
        done = subprocess.run(  # nosec B603 - fixed programs, caller's paths
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, f"{command[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, f"did not finish in {timeout:.0f}s"
    return done.returncode, done.stdout + done.stderr


def check_dotenv(repo: Path) -> list[tuple[str, str]]:
    """An application loads a .env of its folder or a parent: by name only."""
    return [
        ("dotenv", f"{folder / '.env'} would be loaded; move it away")
        for folder in (repo.resolve(), *repo.resolve().parents)
        if (folder / ".env").is_file()
    ]


def check_commit(repo: Path, commit: str) -> list[tuple[str, str]]:
    code, head = _run(["git", "rev-parse", "HEAD"], repo, 20)
    if code:
        return [("commit", "not a git checkout")]
    faults = []
    code, asked = _run(["git", "rev-parse", f"{commit}^{{commit}}"], repo, 20)
    if code or asked.strip() != head.strip():
        faults.append(("commit", f"HEAD is {head[:9]}, asked for {commit}"))
    code, status = _run(
        ["git", "status", "--porcelain", "--untracked-files=all"], repo, 20
    )
    if code:
        return [*faults, ("tree", "cannot be read")]
    changed = [line[3:] for line in status.splitlines()]
    if changed:
        named = ", ".join(changed[:5]) + (" ..." if len(changed) > 5 else "")
        faults.append(("tree", f"not clean, {len(changed)} paths: {named}"))
    return faults


def check_tags(
    repo: Path, patterns: list[str], source: Path | None
) -> list[tuple[str, str]]:
    faults = []
    for pattern in patterns:
        _, found = _run(["git", "tag", "--list", pattern], repo, 20)
        if not found.strip():
            faults.append(("tags", f"no tag matches {pattern}; fetch the tags"))
    if source:
        here = set(_run(["git", "tag", "--list"], repo, 20)[1].split())
        there = set(_run(["git", "tag", "--list"], source, 20)[1].split())
        if lost := sorted(there - here):
            faults.append(
                ("tags", f"{len(lost)} tags of the source are missing: {lost[0]} ...")
            )
    return faults


def check_objects(repo: Path, files: list[str]) -> list[tuple[str, str]]:
    """Commits that the tests read from git must be in this copy."""
    named: set[str] = set()
    for name in files:
        path = repo / name
        if path.is_file():
            named.update(_PINNED_COMMIT.findall(path.read_text(errors="replace")))
    return [
        ("objects", f"commit {commit[:12]} named in the tests is not in this copy")
        for commit in sorted(named)
        if _run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], repo, 20)[0]
    ]


_PACKAGES_PROBE = """
import importlib.metadata as m, importlib.util as u, json, sys
dists = {}
for d in m.distributions():
    dists.setdefault(d.metadata["Name"], d.version)
origins = {}
for name in json.loads(sys.argv[1]):
    try:
        spec = u.find_spec(name)
    except Exception:
        spec = None
    origins[name] = getattr(spec, "origin", None)
print(json.dumps([dists, origins]))
"""


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def direct_dependencies(pyproject: dict) -> set[str]:
    names: set[str] = set()
    poetry = pyproject.get("tool", {}).get("poetry", {})
    tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    tables += [g.get("dependencies", {}) for g in poetry.get("group", {}).values()]
    for table in tables:
        for name, wanted in table.items():
            optional = isinstance(wanted, dict) and (
                wanted.get("optional") or wanted.get("markers")
            )
            if name != "python" and not optional:
                names.add(_canonical(name))
    for line in pyproject.get("project", {}).get("dependencies", []):
        if ";" not in line:
            names.add(_canonical(re.split(r"[ <>=!~\[(@]", line, maxsplit=1)[0]))
    return names


def compare_packages(
    locked: dict[str, set[str]], installed: dict[str, str], direct: set[str]
) -> list[tuple[str, str]]:
    have = {_canonical(name): version for name, version in installed.items()}
    faults = [
        (
            "packages",
            f"{name} is {have[name]}, the lock pins {'/'.join(sorted(versions))}",
        )
        for name, versions in sorted(locked.items())
        if name in have and have[name] not in versions
    ]
    faults += [
        ("packages", f"{name} is not installed")
        for name in sorted(direct & locked.keys() - have.keys())
    ]
    return faults


def check_packages(repo: Path, python: str) -> list[tuple[str, str]]:
    lock, project = repo / "poetry.lock", repo / "pyproject.toml"
    if not lock.is_file() or not project.is_file():
        return [("packages", "no poetry.lock and pyproject.toml to compare with")]
    locked: dict[str, set[str]] = {}
    for package in tomllib.loads(lock.read_text())["package"]:
        locked.setdefault(_canonical(package["name"]), set()).add(package["version"])
    # Packages kept in this repository must be imported from THIS copy.
    own = {
        path.parent.name: path.parent
        for path in repo.glob("packages/*/src/*/__init__.py")
    }
    code, out = _run([python, "-c", _PACKAGES_PROBE, json.dumps(sorted(own))], repo, 40)
    if code:
        return [("packages", f"the interpreter failed: {out.strip()[-160:]}")]
    installed, origins = json.loads(out.splitlines()[-1])
    faults = compare_packages(
        locked, installed, direct_dependencies(tomllib.loads(project.read_text()))
    )
    elsewhere = sorted(
        name
        for name, origin in origins.items()
        if origin
        and not Path(origin).is_relative_to(repo)
        # an installed wheel is judged by its version above
        and "site-packages" not in origin
    )
    if elsewhere:
        faults.append(
            (
                "packages",
                f"{len(elsewhere)} packages of this repository come from another "
                f"checkout, such as {elsewhere[0]}",
            )
        )
    return faults


def find_test_files(repo: Path, paths: list[str]) -> list[str]:
    found: list[str] = []
    for path in paths:
        target = repo / path
        if target.is_dir():
            found += sorted(str(f.relative_to(repo)) for f in target.rglob("test_*.py"))
        else:
            found.append(path)
    return found


def check_collect(repo: Path, python: str, paths: list[str]) -> list[tuple[str, str]]:
    """Collect in parallel parts, so that a whole suite fits under a minute."""
    files = find_test_files(repo, paths)
    if not files:
        return [("collect", f"no test file under {' '.join(paths)}")]
    parts = min(8, os.cpu_count() or 1, len(files))

    def collect(part: int) -> tuple[int, str]:
        return _run(
            [python, "-m", "pytest", "--collect-only", "-q", "-o", "addopts=",
             "-p", "no:cacheprovider", "--continue-on-collection-errors", "-rsfE",
             *files[part::parts]],
            repo,
            50,
        )  # fmt: skip

    with ThreadPoolExecutor(max_workers=parts) as pool:
        results = list(pool.map(collect, range(parts)))
    if any(code == 124 for code, _ in results):
        return [("collect", "did not finish in 50s; name fewer paths with --collect")]
    lines = [line for _, out in results for line in out.splitlines()]
    errors = sorted(
        {
            line.removeprefix("ERROR ").split(" - ")[0]
            for line in lines
            if line.startswith("ERROR ")
        }
    )
    if errors:
        cause = next((li for li in lines if li.startswith("E   ")), "")
        return [("collect", f"{name} does not collect") for name in errors[:20]] + (
            [("collect", f"first cause: {cause[1:].strip()[:200]}")] if cause else []
        )
    for code, out in results:
        if code not in (0, 5):
            return [("collect", f"pytest ended {code}: {out.strip()[-200:]}")]
    collected = {line.split("::", 1)[0] for line in lines if "::" in line}
    empty = sorted({name.split("::", 1)[0] for name in files} - collected)
    return [("collect", f"{name} collects no test") for name in empty[:20]] + (
        [("collect", f"{len(empty) - 20} more collect no test")]
        if len(empty) > 20
        else []
    )


_DATABASE_PROBE = """
import json, os, sys
try:
    import psycopg
    from sqlalchemy.engine import make_url

    want = json.loads(sys.argv[2])
    url = make_url(os.environ[sys.argv[1]]).set(drivername="postgresql")
    try:
        with psycopg.connect(url.render_as_string(hide_password=False),
                             connect_timeout=5) as c:
            one = lambda q, *a: c.execute(q, a).fetchone()[0]
            print(json.dumps({
                "superuser": one("select rolsuper from pg_roles "
                                 "where rolname = current_user"),
                "createdb": one("select rolcreatedb from pg_roles "
                                "where rolname = current_user"),
                "createrole": one("select rolcreaterole from pg_roles "
                                  "where rolname = current_user"),
                "create": one("select has_database_privilege(current_database(), "
                              "'CREATE')"),
                "missing_roles": [r for r in want["roles"] if not one(
                    "select exists(select 1 from pg_roles where rolname = %s)", r)],
                "missing_extensions": [e for e in want["extensions"] if not one(
                    "select exists(select 1 from pg_available_extensions "
                    "where name = %s)", e)],
            }))
    except psycopg.OperationalError as exc:
        print(json.dumps({"unreachable": str(exc).strip().splitlines()[-1]}))
except Exception as exc:  # the text may carry the address
    print(json.dumps({"failed": type(exc).__name__}))
"""


#: What may stand after "?": nothing that can name another database or host.
_QUERY_ALLOWED = {
    "application_name",
    "connect_timeout",
    "sslcert",
    "sslkey",
    "sslmode",
    "sslrootcert",
}


def is_disposable(url: str) -> bool:
    address, _, query = url.partition("?")
    keys = {unquote(part.partition("=")[0]) for part in query.split("&") if part}
    name = address.rsplit("/", 1)[-1]
    return bool(
        url.startswith("postgresql")
        and keys <= _QUERY_ALLOWED
        and re.fullmatch(r"[A-Za-z0-9_-]+", name)
        and _DISPOSABLE.search(name)
    )


def address_faults() -> list[tuple[str, str]]:
    """Every database address in the environment, whichever test reads it."""
    return [
        ("database", f"{name} does not name a disposable database")
        for name, value in sorted(os.environ.items())
        if name.endswith("DATABASE_URL")
        and value.strip()
        # SQLite is a file or memory of this machine, never a server
        and not value.strip().startswith("sqlite")
        and not is_disposable(value.strip())
    ]


def database_faults(state: dict) -> list[tuple[str, str]]:
    if "unreachable" in state:
        # The driver's text can carry host and login: keep only the kind.
        reason = state["unreachable"]
        kind = next(
            (k for k in ("refused", "password", "does not exist", "timeout")
             if k in reason),
            "no connection",
        )  # fmt: skip
        return [("database", f"not reachable ({kind})")]
    faults = []
    if not state["superuser"]:
        if not (state["createdb"] and state["create"]):
            faults.append(("database", "the login lacks migrator rights"))
        if state["missing_roles"] and not state["createrole"]:
            names = ", ".join(state["missing_roles"])
            faults.append(("database", f"roles are missing: {names}"))
    faults += [
        ("database", f"extension {name} is not available")
        for name in state["missing_extensions"]
    ]
    return faults


def probe(
    repo: Path, python: str, variable: str, profile: dict
) -> tuple[dict | None, list[tuple[str, str]]]:
    """What the login behind one address may do, or why that is not known."""
    if not os.environ.get(variable, "").strip():
        return None, [("database", f"{variable} is not set (or pass --no-database)")]
    code, out = _run(
        [python, "-c", _DATABASE_PROBE, variable, json.dumps(profile)], repo, 30
    )
    if code:
        # its text may carry the address: only the number
        return None, [("database", f"the probe of {variable} failed (exit {code})")]
    state = json.loads(out.splitlines()[-1])
    if "failed" in state:
        return None, [
            ("database", f"the probe of {variable} failed ({state['failed']})")
        ]
    return state, []


def check_database(
    repo: Path, python: str, variable: str, profile: dict, connect: bool = True
) -> list[tuple[str, str]]:
    if refused := address_faults():
        # Refused before any connection is opened.
        return refused
    if not connect:
        return []
    state, faults = probe(repo, python, variable, profile)
    if state is not None:
        faults += database_faults(state)
    if needed := profile.get("superuser"):
        state, more = probe(repo, python, needed, profile)
        faults += more
        if state is not None and "unreachable" in state:
            faults += database_faults(state)
        elif state is not None and not state["superuser"]:
            faults.append(("database", f"{needed}: the login is not a superuser"))
    return faults


SIGNATURE = re.compile(
    r"^YES (?P<commit>[0-9a-f]{7,40}) base:(?P<base>[0-9a-f]{7,40}) "
    r"list:(?P<list>[0-9a-f]+) author:(?P<author>.+?) reader:(?P<reader>.+?)\s*$",
    re.M,
)


def _impact():
    path = Path(__file__).with_name("test_impact.py")
    spec = importlib.util.spec_from_file_location("_test_impact", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


#: said with both refusals, since there is no switch for it
AFTER_A_JOIN = (
    "to check the trunk itself after a join, check the commit out detached and "
    "give the previous trunk commit as --base"
)


def merge_base(impact, repo: Path, trunk: str, commit: str) -> str:
    """Where the branch under test left the branch it goes to."""
    named = impact.git(
        repo, "rev-parse", "--symbolic-full-name", trunk, ok=(0, 128)
    ).strip()
    if trunk == "HEAD" or not named.startswith(("refs/heads/", "refs/remotes/")):
        raise ValueError(f"{trunk}: the trunk must be given as a branch name")
    fork = impact.git(repo, "merge-base", named, commit, ok=(0, 1)).strip()
    if not fork:
        raise ValueError(f"{commit} has no history in common with {trunk}")
    current = impact.git(repo, "symbolic-ref", "-q", "HEAD", ok=(0, 1)).strip()
    full = impact.git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    if named == current and fork == full:
        raise ValueError(
            f"{trunk} is the branch under test, so nothing is compared; {AFTER_A_JOIN}"
        )
    return fork


def check_impact(
    repo: Path,
    base: str | None,
    commit: str,
    note: Path | None,
    said: list[str],
    *,
    trunk: str,
) -> list[tuple[str, str]]:
    """Changed expectations need a reader's YES for exactly that list."""
    impact = _impact()

    def is_ancestor(one: str, two: str) -> bool:
        both = impact.git(repo, "merge-base", one, two, ok=(0, 1)).strip()
        return both == one

    try:
        fork = merge_base(impact, repo, trunk, commit)
    except ValueError as exc:
        return [("impact", str(exc))]
    full = fork
    if base:
        full = impact.git(repo, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
        if not is_ancestor(full, commit):
            return [("impact", f"{base} is not an ancestor of the commit")]
        if not is_ancestor(full, fork):
            return [("impact", f"{base} is after the branch left {trunk}")]
    tip = impact.git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    if fork == tip and full == tip:
        said_why = f"nothing beyond {trunk} to compare; give an older --base"
        return [("impact", f"{said_why}; {AFTER_A_JOIN}")]
    # the reader of the YES line sees a stale copy of the trunk by these
    of_trunk = impact.git(repo, "log", "-1", "--format=%h %cI", trunk, "--").split()
    said.append(
        f"impact: trunk {trunk} at {of_trunk[0]} of {of_trunk[1]}, base {full[:12]}"
    )
    changed = impact.expectations(repo, full, commit)
    if not changed:
        said.append("impact: no changed expectation found by these searches")
        return []
    digest = impact.list_digest(changed)
    text = note.read_text(encoding="utf-8") if note else ""
    signed = [
        m
        for m in SIGNATURE.finditer(text)
        if m["list"] == digest and full.startswith(m["base"])
    ]
    head = f"{len(changed)} changed expectations, list:{digest}"
    if not signed:
        return [("impact", f"{head}: no reader's YES for this list and base")]
    last = signed[-1]
    author, reader = last["author"].strip(), last["reader"].strip()
    said.append(f"impact: {head}; author: {author}; reader: {reader}")
    if author.casefold() == reader.casefold():
        return [("impact", "the reader is the author")]
    since = impact.git(repo, "diff", "--name-only", last["commit"], commit)
    code = [p for p in since.split("\n") if p and not impact.test_side(p)]
    said.append(
        f"impact: code files changed since {last['commit'][:12]}: "
        f"{', '.join(code) or 'none'}"
    )
    return []


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--trunk", required=True, help="the branch it is joined to")
    parser.add_argument("--base", help="an older base than where it left the trunk")
    parser.add_argument("--impact", type=Path, help="the impact note")
    parser.add_argument("--tags", action="append", help="tag pattern that must exist")
    parser.add_argument("--tags-from", type=Path, help="checkout with every tag")
    parser.add_argument("--collect", nargs="+", default=["tests"])
    parser.add_argument("--database-variable", default="TEST_DATABASE_URL")
    parser.add_argument("--no-database", action="store_true")
    args = parser.parse_args(arguments)
    started = time.monotonic()
    repo = args.repo.resolve()
    if not repo.is_dir():
        parser.error("--repo is not a directory")
    name = profile_of(repo)
    profile = PROFILES[name]
    python = str(Path(args.python).absolute())
    said: list[str] = []
    checks = [
        lambda: check_commit(repo, args.commit),
        lambda: check_impact(
            repo, args.base, args.commit, args.impact, said, trunk=args.trunk
        ),
        lambda: check_dotenv(repo),
        lambda: check_tags(repo, args.tags or profile["tags"], args.tags_from),
        lambda: check_objects(repo, profile["commit_files"]),
        lambda: check_packages(repo, python),
        lambda: check_collect(repo, python, args.collect),
        lambda: check_database(
            repo,
            python,
            args.database_variable,
            profile,
            connect=not args.no_database,
        ),
    ]

    def guarded(check):
        try:
            return check()
        except Exception as exc:  # a check that breaks is a fault, never a pass
            return [("preflight", f"a check failed: {type(exc).__name__}")]

    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        found = [item for result in pool.map(guarded, checks) for item in result]
    faults = found
    for kind, message in faults:
        print(f"ENVIRONMENT {kind}: {' '.join(message.split())}")
    print(
        f"preflight {name} {args.commit}: {len(faults)} faults in "
        f"{time.monotonic() - started:.0f}s{''.join(f'; {x}' for x in said)}"
    )
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
