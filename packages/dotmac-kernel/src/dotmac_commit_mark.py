"""pytest plugin: write the tested commit into the junit file.

    python -m pytest -p dotmac_commit_mark --junitxml=r.xml ...

It ships with dotmac-kernel but stands beside it, and imports nothing from it:
`import dotmac_kernel` loads the models, which would come before a test
suite's own set-up. It starts only with -p; there is no pytest entry point.

The commit is read before the tests and checked after them: a moved HEAD, a
changed or untracked (not ignored) file before or after, or a test root that is
not the top of its own checkout leaves the file unmarked, and test_compare.py
refuses an unmarked file. So does a partial run: a test named by ``::``,
--lf or --stepwise, a deselected, dropped or ignored test (-k, -m, --deselect,
--ignore, a conftest), or a collected test that did not run.

What the committed configuration itself leaves out does not make a run partial:
a conftest's collect_ignore and collect_ignore_glob, norecursedirs, and the
ini's addopts (--ignore, --ignore-glob, and -m while the command line says
nothing else). It is written into the file by name, as "left_out" properties,
and test_compare.py refuses a name the base did not leave out.

A folder left out by a typed --ignore keeps the mark: the run counts for the
folders it ran. It is named as "folder_not_run", and test_compare.py --full
wants every test file of the commit to have run in one of the runs. A typed,
non-empty -o addopts or -o norecursedirs gives no mark.
Not seen: a test a conftest keeps from ever being collected as an item.
"""

from __future__ import annotations

import subprocess  # nosec B404 - read-only git calls
from fnmatch import fnmatch
from pathlib import Path

import pytest
from _pytest.junitxml import xml_key
from _pytest.mark.expression import Expression


def _git(root, *arguments: str) -> str | None:
    done = subprocess.run(  # noqa: S603  # nosec B603 B607 - fixed program
        ["git", "-C", str(root), *arguments],  # noqa: S607 - git from PATH
        capture_output=True,
        text=True,
        check=False,
    )
    return None if done.returncode else done.stdout.strip()


def _clean_head(root) -> str | None:
    """The commit, only when the root is a checkout holding nothing but it."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != Path(root).resolve():
        return None
    changed = _git(root, "status", "--porcelain", "--untracked-files=all")
    return _git(root, "rev-parse", "HEAD") if changed == "" else None


class _Run:
    """What the run left out, and what it collected and finished."""

    def __init__(self) -> None:
        self.partial: set[str] = set()
        #: What the project's own configuration leaves out, by name.
        self.left_out: set[str] = set()
        #: Folders a typed --ignore kept out of this run.
        self.folders_not_run: set[str] = set()
        self.configured: set[str] = set()
        self.collected: set[str] = set()
        self.expected: set[str] = set()
        self.finished: set[str] = set()
        self.workers_done = 0

    def pytest_runtest_logfinish(self, nodeid, location) -> None:
        self.finished.add(nodeid)


_RUN = pytest.StashKey[_Run]()


def pytest_configure(config) -> None:
    config._tested_commit = _clean_head(config.rootpath)
    run = config.stash[_RUN] = _Run()
    # logfinish is given no config, so the record itself listens for it
    config.pluginmanager.register(run, "commit_mark_run")
    if any("::" in str(argument) for argument in config.args):
        run.partial.add("single tests were named")
    for entry in config.getoption("override_ini", None) or []:
        key, _, value = str(entry).partition("=")
        if key.strip() in ("addopts", "norecursedirs") and value.strip():
            run.partial.add(f"a typed -o {key.strip()} can leave tests out")
    for option in ("lf", "stepwise"):
        if config.getoption(option, False):
            run.partial.add(f"--{option} leaves tests out")


def _configured(config, option: str) -> list[str]:
    """The values the ini's addopts give one option."""
    said, values = list(config.getini("addopts")), []
    for index, word in enumerate(said):
        if word == option and index + 1 < len(said):
            values.append(said[index + 1])
        elif word.startswith(f"{option}="):
            values.append(word.partition("=")[2])
    return values


def pytest_deselected(items) -> None:
    if not items:
        return
    config = items[0].config
    run = config.stash[_RUN]
    configured = _configured(config, "-m")
    expression = configured[-1] if configured else ""
    matching = None
    if expression and config.option.markexpr == expression:
        matching = Expression.compile(expression)
    for item in items:
        if matching is not None and not matching.evaluate(
            lambda name, held=item, **_: held.get_closest_marker(name) is not None
        ):
            run.configured.add(item.nodeid)
            run.left_out.add(f"{item.nodeid} [-m {expression}]")
        else:
            run.partial.add("tests were deselected")


def _test_files(path: Path, patterns: list[str]) -> list[Path]:
    if {"__pycache__", "node_modules"} & set(path.parts):
        return []
    found = [path] if path.is_file() else sorted(path.rglob("*.py"))
    return [
        file
        for file in found
        if not (file.parent / "pyvenv.cfg").exists()
        and ".venv" not in file.parts
        and any(fnmatch(file.name, pattern) for pattern in patterns)
    ]


def _by_configuration(path: Path, config) -> bool:
    """Whether the committed configuration is what leaves this path out."""
    root, text = Path(config.rootpath), str(path)
    if any(
        (root / value).resolve() == path.resolve()
        for value in _configured(config, "--ignore")
    ):
        return True
    if any(fnmatch(text, value) for value in _configured(config, "--ignore-glob")):
        return True
    if any(fnmatch(path.name, value) for value in config.getini("norecursedirs")):
        return True
    named = config._getconftest_pathlist("collect_ignore", path=path.parent)
    if path in (named or []):
        return True
    globs = config._getconftest_pathlist("collect_ignore_glob", path=path.parent)
    return any(fnmatch(text, str(glob)) for glob in globs or [])


def _typed(path: Path, config) -> bool:
    """Whether a --ignore on the command line names this folder itself."""
    started = Path(config.invocation_params.dir)
    return any(
        (started / value).resolve() == path.resolve()
        for value in config.getoption("ignore", None) or []
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_ignore_collect(collection_path, config):
    outcome = yield
    if not outcome.get_result():
        return
    files = _test_files(collection_path, config.getini("python_files"))
    if not files:
        return
    run = config.stash[_RUN]
    if _by_configuration(collection_path, config):
        run.left_out.update(
            file.relative_to(config.rootpath).as_posix() for file in files
        )
    elif collection_path.is_dir() and _typed(collection_path, config):
        run.folders_not_run.add(collection_path.relative_to(config.rootpath).as_posix())
    else:
        run.partial.add(f"ignored: {collection_path.name}")


def pytest_itemcollected(item) -> None:
    item.config.stash[_RUN].collected.add(item.nodeid)


def pytest_collection_finish(session) -> None:
    run = session.config.stash[_RUN]
    kept = {item.nodeid for item in session.items}
    run.expected |= kept
    if run.collected - kept - run.configured:
        run.partial.add("collected tests were dropped")


# pytest-xdist: each worker collects, the main process writes the report
@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node, ids) -> None:
    node.config.stash[_RUN].expected |= set(ids)


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error) -> None:
    run = node.config.stash[_RUN]
    said = getattr(node, "workeroutput", {}).get("commit_mark")
    if error or said is None:
        run.partial.add("a worker did not report")
        return
    run.workers_done += 1
    run.partial.update(said["partial"])
    run.left_out.update(said["left_out"])
    run.folders_not_run.update(said["folders_not_run"])


def _why_partial(config) -> set[str]:
    run = config.stash[_RUN]
    why = set(run.partial)
    workers = None
    if config.getoption("dist", "no") != "no":
        workers = config.getoption("tx", None)
    if workers and run.workers_done != len(workers):
        why.add("a worker did not report")
    if not run.expected or run.expected - run.finished:
        why.add("collected tests did not run")
    return why


def _say(config, text: str) -> None:
    """A line in pytest's own terminal output."""
    writer = config.get_terminal_writer()
    writer.line()
    writer.line(f"commit_mark: {text}")


@pytest.hookimpl(tryfirst=True)
def pytest_sessionfinish(session) -> None:
    config = session.config
    if hasattr(config, "workerinput"):
        run = config.stash[_RUN]
        config.workeroutput["commit_mark"] = {
            "partial": sorted(run.partial),
            "left_out": sorted(run.left_out),
            "folders_not_run": sorted(run.folders_not_run),
        }
        return
    report = config.stash.get(xml_key, None)
    if report is None:
        return
    commit = getattr(config, "_tested_commit", None)
    why = _why_partial(config)
    if why:
        _say(config, f"a partial run ({'; '.join(sorted(why))}); not marked")
    elif commit and _clean_head(config.rootpath) == commit:
        report.add_global_property("commit", commit)
        left_out = sorted(config.stash[_RUN].left_out)
        for name in left_out:
            report.add_global_property("left_out", name)
        for name in sorted(config.stash[_RUN].folders_not_run):
            report.add_global_property("folder_not_run", name)
        if left_out:
            _say(
                config,
                "complete by the project's own configuration, "
                f"left out: {', '.join(left_out)}",
            )
    else:
        _say(config, "the tree is not one commit; the result is not marked")
