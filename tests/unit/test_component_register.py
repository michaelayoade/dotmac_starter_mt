"""The component register, on a made-up repository: a run counts whole, for this
very tree, or not at all. Not yet run."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest

from scripts import component_register as register
from scripts import journey_register, relationship_register

levels = register.test_levels
safe = register.ci_shard.safe_case

RUN = "100-1"
ACC = "tests/unit/test_acc.py"
WALK = "tests/scenarios/test_walk.py"
PART = "tests/unit/test_part.py"
KINDS = "tests/test_every_kind.py"
_ACC = """import dotmac_accounting
import dotmac_ledger


def test_a() -> None:
    pass


class TestB:
    def test_a(self) -> None:
        pass
"""
_STAND_IN = """import dotmac_accounting
import dotmac_kernel
import dotmac_ledger


def test_a(monkeypatch) -> None:
    monkeypatch.setattr({}, "post", lambda: None)
"""
_PART = """import dotmac_kernel


def test_p() -> None:
    pass


def test_q() -> None:
    pass
"""
_WALK = """import pytest


@pytest.mark.journey("E1")
@pytest.mark.parametrize("way", ["manual", "automatic"])
def test_whole(way: str) -> None:
    pass
"""
GREEN = {
    f"{ACC}::test_a": "",
    f"{ACC}::TestB::test_a": "",
    f"{PART}::test_p": "",
    f"{PART}::test_q": "",
    f"{WALK}::test_whole[manual]": "",
    f"{WALK}::test_whole[automatic]": "",
}
#: Listed and in no report.
NOT_RUN = "not run"


Cases = Mapping[str, str | None]


@pytest.fixture(autouse=True)
def _declared(monkeypatch: pytest.MonkeyPatch) -> None:
    """The run of these cases: database steps, a first job, a walk, and a file
    in two parts."""
    monkeypatch.setattr(levels, "RUNS", {"R9": {"first": (ACC,), "then": (WALK,)}})
    monkeypatch.setattr(levels, "JOBS", {})
    monkeypatch.setattr(levels, "ASIDE", {})
    monkeypatch.setattr(levels, "PARTS", {"R9": (PART, {"one": ("test_p",)})})
    monkeypatch.setattr(levels, "STEPS_OF", {"R9": ("staff",)})
    # the version the made-up tree asks for, whatever runs these cases
    monkeypatch.setattr(register.platform, "python_version", lambda: "3.12.4")


JOBS = ["steps-staff", "first", "then-rest", "part-one", "part-rest"]


def _package(name: str, *needs: str) -> dict[str, str]:
    said = "".join(f'dotmac-{n} = ">=0.1"\n' for n in needs)
    return {
        f"packages/dotmac-{name}/pyproject.toml": (
            f'[tool.poetry]\nname = "dotmac-{name}"\nversion = "0.1.0"\n'
            f"[tool.poetry.dependencies]\n{said}"
        ),
        f"packages/dotmac-{name}/src/dotmac_{name}/__init__.py": "X = 1\n",
    }


def _git(root: Path, *words: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(root), *who, *words],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def _commit(root: Path, files: dict[str, str]) -> str:
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "x")
    return _git(root, "rev-parse", "HEAD")


def _repo(tmp_path: Path, more: dict[str, str] | None = None) -> Path:
    root = tmp_path / "tree"
    root.mkdir()
    _git(root, "init", "-q")
    _commit(
        root,
        {
            **_package("kernel"),
            **_package("ledger", "kernel"),
            **_package("accounting", "kernel", "ledger"),
            ACC: _ACC,
            PART: _PART,
            WALK: _WALK,
            ".github/workflows/test-levels.yml": 'python-version: "3.12"\n',
            "docker-compose.test.yml": "    image: postgres:16\n",
            "docs/completeness.json": "{}",
            **(more or {}),
        },
    )
    return root


def _junit(path: Path, commit: str, cases: Cases, left_out: str = "") -> None:
    """As pytest writes it. No ``commit``: a run it does not mark."""
    said = ""
    for ident, inside in cases.items():
        if inside is None:
            continue
        file, *names = ident.partition("[")[0].split("::")
        names[-1] += "".join(ident.partition("[")[1:])
        where = ".".join((file[:-3].replace("/", "."), *names[:-1]))
        said += (
            f"<testcase classname={quoteattr(where)} name={quoteattr(names[-1])}>"
            f"{inside}</testcase>"
        )
    held = {"commit": commit, "left_out": left_out}
    marks = "".join(
        f'<property name="{k}" value={quoteattr(v)}/>' for k, v in held.items() if v
    )
    path.write_text(
        f"<testsuites><testsuite><properties>{marks}</properties>{said}"
        "</testsuite></testsuites>"
    )


def _hand_in(
    root: Path,
    results: Path,
    cases: Cases = GREEN,
    *,
    run: str = RUN,
    listed: Cases | None = None,
    jobs: list[str] = JOBS,
    left_out: str = "",
    related: Mapping[str, Mapping[str, str]] | None = None,
) -> Path:
    """What the jobs of one run leave, each made by the script's own functions.
    ``cases``: what is in the reports; ``listed``: what pytest listed before."""
    commit = _git(root, "rev-parse", "HEAD")
    who = register.identity(root, run, commit)
    for job in levels.declared("R9", root):
        if job.name not in jobs:
            continue
        folder = results / job.name

        def of(said: Cases, job: Any = job) -> dict[str, str | None]:
            names = {n for held in job.only.values() for n in held}
            return {
                i: how
                for i, how in said.items()
                if i.split("::")[0] in job.files
                and (not names or i.split("[")[0].rsplit("::", 1)[-1] in names)
            }

        register.begin(
            job.name,
            folder,
            who,
            job.given,
            (0, sorted(map(safe, of(cases if listed is None else listed)))),
            prepared={"database": "success"},
            postgresql="16.4\n",
        )
        ran = of(cases)
        if job.given:
            # pytest marks no report of a part of a file
            whole = "" if any("::" in w for w in job.given) else commit
            _junit(folder / "junit.xml", whole, ran, left_out if whole else "")
        if related and job.name == "then-rest":
            found = [
                {"id": ident, "property": one, "outcome": how}
                for ident, said in related.items()
                for one, how in said.items()
            ]
            (folder / "case-results-1.json").write_text(
                json.dumps({"commit": commit, "run": run, "results": found})
            )
        red = any("<failure" in (how or "") for how in ran.values())
        register.finish(job.name, folder, who, str(int(red)))
    return results


def _keep(
    root: Path, results: Path, *, run: str = RUN, gate: str = "0"
) -> dict[str, Any]:
    who = register.identity(root, run, _git(root, "rev-parse", "HEAD"))
    said = register.evidence(results, who, "R9", gate, root)
    _write(root, {f"{register.EVIDENCE}/{run}.json": json.dumps(said)})
    return said


def _proved(
    tmp_path: Path, cases: Cases = GREEN, more: dict[str, str] | None = None
) -> Path:
    root = _repo(tmp_path, more)
    _keep(root, _hand_in(root, tmp_path / "results", cases))
    return root


def _row(root: Path, component: str = "accounting") -> register.Row:
    (found,) = [r for r in register.gather(root)["rows"] if r.component == component]
    return found


def _why(root: Path) -> str:
    return register.proof(root, register.prints(root)).why


REPORT = f"{register.EVIDENCE}/reports/r.md"
ON_LIST = {"application": "bare", "cases": ["posts", "refuses"]}


def _entry(root: Path, to: str, run: str = RUN, **more: Any) -> dict[str, Any]:
    """A yes to everything it is held against, with its report written."""
    _write(root, {REPORT: "each case, and what shows it\n"})
    return {
        "by": "coordinating session",
        "on": "2026-12-29",
        "run": run,
        "report": REPORT,
        "report_digest": register._digest_of(root / REPORT),
        "case_list": register.case_list(ON_LIST),
        "cases": dict.fromkeys(ON_LIST["cases"], "accepted"),
        "contract": to,
        **more,
    }


def _kept_base(root: Path) -> dict[str, Any]:
    """The base as it is now, frozen, and every kept run compared."""
    return {
        register.BASE: {
            "by": "owner",
            "on": "2026-12-29",
            "why": "for this case",
            "contract": register.base_print(register.prints(root)),
        },
        register.VERIFIED: {
            s["run"]: {"by": "o", "on": "d", "checksum": s["checksum"]}
            for s in register.kept(root)[0]
        },
    }


SUBJECT = "accounting@bare"


def _yes(
    root: Path, more_yeses: Mapping[str, object] | None = None, **more: Any
) -> None:
    mine = register.gather(root)["prints"]
    contract = register.yes_print(root, mine, "accounting")
    held = {
        **_kept_base(root),
        SUBJECT: _entry(root, contract, **more),
        **(more_yeses or {}),
    }
    _write(
        root,
        {
            register.YESES: json.dumps(held),
            register.OWNER_LIST: json.dumps({SUBJECT: ON_LIST}),
        },
    )


# -- a whole run --------------------------------------------------------------


def test_a_whole_green_run_of_this_tree_is_executed_and_diagnosis(
    tmp_path: Path,
) -> None:
    root = _proved(tmp_path)
    said = register.kept(root)[0][0]
    assert (said["problems"], register.verdict_of(said)) == ([], "clean")
    assert list(said["jobs"]) == JOBS and said["cases_ran"] == len(GREEN)
    row = _row(root)
    assert (row.state, row.written) == ("executed", 2)
    assert "2 passed, 0 failed" in row.result
    page = register.render_page(register.gather(root))
    assert "**Diagnosis**" in page and "R9 (diagnosis)" in page
    assert "| yes | clean | 6 |" in page


@pytest.mark.parametrize("gone", JOBS)
def test_a_run_without_one_of_its_jobs_proves_nothing(
    tmp_path: Path, gone: str
) -> None:
    root = _repo(tmp_path)
    there = [job for job in JOBS if job != gone]
    said = _keep(root, _hand_in(root, tmp_path / "results", jobs=there))
    assert said["problems"] == [f"{gone}: it handed nothing in"]
    assert (said["complete"], said["components"], said["journeys"]) == (False, {}, {})
    _yes(root)
    row = _row(root)
    assert row.state == "written" and "does not prove it" in row.why
    assert "incomplete: " in _why(root)


def _edit(job: str, **more: object) -> Callable[[Path], None]:
    def spoil(results: Path) -> None:
        path = results / job / f"job-{job}.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | more))

    return spoil


def _report_changed(results: Path) -> None:
    path = results / "first" / "junit.xml"
    path.write_text(path.read_text() + "\n")


def _record_cut_off(results: Path) -> None:
    (results / "first" / "job-first.json").write_text('{"job": "first"')


def _one_twice(results: Path) -> None:
    (results / "again").mkdir()
    (results / "again" / "job-first.json").write_bytes(
        (results / "first" / "job-first.json").read_bytes()
    )


@pytest.mark.parametrize(
    "spoil, said",
    [
        (_edit("first", exit=""), "first: cut off"),
        (_edit("first", exit="137"), "first: it did not end by itself"),
        (_edit("first", prepared={}), "first: its database was not prepared"),
        (
            _edit("first", prepared={"database": "success", "identity": "failure"}),
            "first: a step before it failed",
        ),
        (_edit("steps-staff", postgresql=""), "steps-staff: its database"),
        (_edit("first", collected=2), "first: its cases could not be listed"),
        (_edit("first", expected=[]), "first: its cases could not be listed"),
        (_edit("first", given=["tests"]), "first: it ran another list"),
        (_edit("first", reports={}), "first: it has no report"),
        (_edit("first", run="100-2"), "first: of another run or content"),
        (_edit("first", commit="0" * 40), "first: of another run or content"),
        (_edit("first", tree="0" * 40), "first: of another run or content"),
        (_edit("first", python="3.11.1"), "two versions of python"),
        (_edit("part-one", missing=["x"]), "part-one: a report without the commit"),
        (_edit("first", more=1), "a job's record of another form"),
        (_report_changed, "first: a report is missing or is another"),
        (_record_cut_off, "a job's record is cut off"),
        (_one_twice, "two records of one job"),
    ],
)
def test_a_job_that_is_not_its_whole_part_makes_the_run_incomplete(
    tmp_path: Path, spoil: Callable[[Path], None], said: str
) -> None:
    root = _repo(tmp_path)
    results = _hand_in(root, tmp_path / "results")
    spoil(results)
    held = _keep(root, results)
    assert not held["complete"] and held["components"] == {}
    assert any(one.startswith(said) for one in held["problems"]), held["problems"]
    assert register.proof(root, register.prints(root)).runs == ()


@pytest.mark.parametrize(
    "gate, verdict",
    [
        ("none", "incomplete: the gate gave no verdict"),
        ("1", "its gate refused it"),
    ],
)
def test_a_run_needs_the_verdict_of_its_gate(
    tmp_path: Path, gate: str, verdict: str
) -> None:
    root = _repo(tmp_path)
    said = _keep(root, _hand_in(root, tmp_path / "results"), gate=gate)
    assert register.verdict_of(said) == verdict
    assert _why(root) == f"run {RUN}: {verdict}"


def test_a_failed_database_step_is_red_against_the_run(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    results = _hand_in(root, tmp_path / "results")
    _edit("steps-staff", exit="1")(results)
    said = _keep(root, results)
    assert said["red"] == ["steps-staff: it ended with 1"]
    assert "unsolved" in _why(root)


# -- whole cases --------------------------------------------------------------


@pytest.mark.parametrize(
    "ident, how, why",
    [
        # one way of two, or the class of two functions of one name
        (f"{WALK}::test_whole[automatic]", None, "did not run"),
        (f"{ACC}::TestB::test_a", None, "did not run"),
        (f"{ACC}::test_a", '<skipped message="no"/>', "skipped"),
    ],
)
def test_a_case_that_did_not_run_is_named_and_the_run_proves_nothing(
    tmp_path: Path, ident: str, how: str | None, why: str
) -> None:
    root = _proved(tmp_path, {**GREEN, ident: how})
    (said,), _ = register.kept(root)
    assert said["unproven"] == {safe(ident): why}
    _yes(root)
    row = _row(root)
    assert row.state == "executed" and "a yes is not counted" in row.why


def test_a_case_that_got_another_name_is_named_twice(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    new = f"{WALK}::test_whole[by hand]"
    ran = {k: v for k, v in GREEN.items() if "manual" not in k} | {new: ""}
    said = _keep(root, _hand_in(root, tmp_path / "results", ran, listed=GREEN))
    assert said["unproven"] == {
        safe(f"{WALK}::test_whole[manual]"): "did not run",
        safe(new): "was not listed",
    }


def test_a_written_case_that_nobody_listed_is_named(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    cases = {k: v for k, v in GREEN.items() if "TestB" not in k}
    said = _keep(root, _hand_in(root, tmp_path / "results", cases))
    assert said["unproven"] == {f"{ACC}::TestB::test_a": "was not listed"}


def test_what_the_configuration_leaves_out_is_named(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    left = f"{ACC}::test_slow[1] [-m not slow]"
    said = _keep(root, _hand_in(root, tmp_path / "results", left_out=left))
    assert said["unproven"] == {safe(f"{ACC}::test_slow[1]"): "left out"}


def test_a_reported_case_of_no_file_of_the_job_makes_it_incomplete(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path)
    results = tmp_path / "results"
    commit = _git(root, "rev-parse", "HEAD")
    _hand_in(root, results)
    folder = results / "first"
    _junit(folder / "junit.xml", commit, {**GREEN, "tests/unit/test_no.py::test_x": ""})
    register.finish("first", folder, register.identity(root, RUN, commit), "0")
    said = _keep(root, results)
    assert "first: a report names cases it can't place" in said["problems"]


def test_one_case_listed_by_two_jobs_makes_it_incomplete(tmp_path: Path) -> None:
    """Two jobs given one part of the sets would leave another part out."""
    root = _repo(tmp_path)
    results = _hand_in(root, tmp_path / "results")
    _edit("part-rest", expected=[f"{PART}::test_p"])(results)
    said = _keep(root, results)
    assert "part-rest: another job listed the same case" in said["problems"]


# -- one run ------------------------------------------------------------------


def test_two_attempts_are_never_put_together(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    results = tmp_path / "results"
    _hand_in(root, results, jobs=JOBS[:3])
    _hand_in(root, results, run="100-2", jobs=JOBS[3:])
    said = _keep(root, results, run="100-2")
    assert said["problems"] == [
        f"{j}: of another run or content" for j in sorted(JOBS[:3])
    ]


def test_a_newer_red_run_of_this_tree_cancels_the_older_green(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    _yes(root)
    assert _row(root).state == "accepted"
    red = {**GREEN, f"{ACC}::test_a": '<failure message="no"/>'}
    said = _keep(root, _hand_in(root, tmp_path / "two", red, run="101-1"), run="101-1")
    row = _row(root)
    assert row.state == "lapsed"
    assert f"run 101-1 is red: {ACC}::test_a, unsolved" in row.why
    # a green run after it washes nothing away
    _keep(root, _hand_in(root, tmp_path / "three", run="102-1"), run="102-1")
    assert _row(root).state == "lapsed"
    judged = {"by": "o", "on": "d", "why": "w", "checksum": said["checksum"]}
    _yes(root, {register.SOLVED: {"101-1": judged}}, run="102-1")
    assert _row(root).state == "accepted"
    # judged, but no run after it: the one from before does not come back
    (root / register.EVIDENCE / "102-1.json").unlink()
    assert _why(root) == "run 101-1: red: tests/unit/test_acc.py::test_a"


def test_a_failure_of_an_incomplete_run_still_stands(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    red = {**GREEN, f"{ACC}::test_a": '<error message="no"/>'}
    results = _hand_in(root, tmp_path / "two", red, run="101-1", jobs=["first"])
    (results / "first" / "job-first.json").unlink()
    said = _keep(root, results, run="101-1")
    assert not said["complete"] and said["red"] == [f"{ACC}::test_a"]
    assert "unsolved" in _why(root)


# -- equal content ------------------------------------------------------------


def test_another_commit_of_the_same_content_counts(tmp_path: Path) -> None:
    """The snapshot leaves the papers out, and the pages are made again."""
    root = _proved(tmp_path)
    _commit(
        root,
        {
            "docs/ERP_SUB_PRODUCT_ROADMAP.md": "a paper\n",
            "docs/JOURNEYS.md": "a page\n",
            "packages/dotmac-accounting/CHANGELOG.md": "x\n",
        },
    )
    assert _row(root).state == "executed" and _why(root) == ""


@pytest.mark.parametrize(
    "name",
    [
        "app/main.py",
        "packages/dotmac-accounting/tests/helper.py",
        "packages/dotmac-ui/src/dotmac_ui/new.py",
        "scripts/a.py",
        "README.md",
    ],
)
def test_whatever_else_changed_nothing_counts_though_it_would_be_reusable(
    tmp_path: Path, name: str
) -> None:
    root = _proved(tmp_path, more=_package("ui", "kernel"))
    _yes(root)
    kept = (root / register.YESES).read_text()
    _commit(root, {name: "Y = 2\n"})
    _write(root, {register.YESES: kept})
    row = _row(root)
    assert _why(root) == "no run of this content"
    assert row.state == "lapsed" and f"would be reusable from run {RUN}" in row.why


@pytest.mark.parametrize(
    "name, cause",
    [
        ("packages/dotmac-accounting/src/dotmac_accounting/new.py", "content: code"),
        ("packages/dotmac-kernel/src/dotmac_kernel/new.py", "base: kernel"),
        ("packages/dotmac-ledger/src/dotmac_ledger/new.py", "base: required ledger"),
        ("tests/helper.py", "base: test kit"),
        ("poetry.lock", "base: lock file"),
    ],
)
def test_a_lapse_names_its_cause(tmp_path: Path, name: str, cause: str) -> None:
    root = _proved(tmp_path)
    _yes(root)
    kept = (root / register.YESES).read_text()
    _commit(root, {name: "Y = 2\n"})
    _write(root, {register.YESES: kept})
    row = _row(root)
    assert row.state == "lapsed" and cause in row.why


def test_a_changed_tree_counts_for_nothing(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    _write(root, {"poetry.lock": "Y = 2\n"})
    assert _why(root) == "changed tree"
    assert _row(root).state == "written"
    with pytest.raises(register.Refused, match="changed tree"):
        register.identity(root, RUN, _git(root, "rev-parse", "HEAD"))


# -- nothing private ----------------------------------------------------------


def test_no_value_comes_out_in_any_public_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A value may stand in a parameter, a failure, a skip or a refusal."""
    secret = "sk-planted-9f3e"
    root = _repo(tmp_path)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_RUN_ID", "100")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SHA", _git(root, "rev-parse", "HEAD"))
    monkeypatch.setattr(register, "REPO", root)
    cases = {
        **GREEN,
        f"{WALK}::test_whole[{secret}]": f'<failure message="{secret}"/>',
        f"{WALK}::test_whole[a {secret}::b]": f'<skipped message="{secret}"/>',
    }
    results = _hand_in(root, tmp_path / "results", cases)
    out = tmp_path / "evidence"
    words = ["evidence", "--results", str(results), "--out", str(out)]
    assert register.main([*words, "--level", "R9", "--gate", "1"]) == 0
    records = "".join(p.read_text() for p in results.rglob("job-*.json"))
    (made,) = out.glob("*.json")
    _write(root, {f"{register.EVIDENCE}/{made.name}": made.read_text()})
    page = register.render_page(register.gather(root))
    # a refusal: the record is of another form, and what is in it stays in it
    (results / "first" / "job-first.json").write_text(json.dumps({secret: secret}))
    assert register.main(["end", "first", "--out", str(results / "first"),
                          "--exit", "0"]) == 2  # fmt: skip
    told = capsys.readouterr()
    everything = (
        records + made.read_text() + page + summary.read_text() + told.out + told.err
    )
    assert "Nothing counts: a job's record of another form" in summary.read_text()
    assert f"{WALK}::test_whole[#" in made.read_text()
    assert secret not in everything and "planted" not in everything


# -- acceptance ---------------------------------------------------------------


def test_a_yes_that_stands_on_all_it_names_is_accepted(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    _yes(root)
    row = _row(root)
    assert row.state == "accepted", row.why
    assert "accepted by coordinating session on 2026-12-29" in row.why


@pytest.mark.parametrize(
    "more, said",
    [
        ({"cases": {"posts": "accepted", "refuses": "partly"}}, "1 of the owner's 2"),
        ({"cases": {"posts": "accepted"}}, "1 of the owner's 2"),
        ({"cases": {"made up": "accepted"}}, "0 of the owner's 2"),
        ({"case_list": "of last week"}, "another case list"),
        ({"report": ""}, "lacks report"),
        ({"report": "README.md"}, "is not kept in docs/evidence"),
        ({"report": f"{register.EVIDENCE}/../../a.md"}, "is not kept in"),
        ({"report": f"{register.EVIDENCE}/none.md"}, "its report is not there"),
        ({"report_digest": "0"}, "its report is not there, or is another"),
        ({"run": ""}, "lacks run"),
        ({"run": "99-1"}, "the run it names is not kept"),
        ({"by": "Codex"}, "named with its model"),
    ],
)
def test_a_yes_that_is_not_whole_is_shown_and_not_counted(
    tmp_path: Path, more: dict[str, Any], said: str
) -> None:
    root = _proved(tmp_path)
    _yes(root, **more)
    row = _row(root)
    assert row.state == "executed" and said in row.why


@pytest.mark.parametrize(
    "key, value, said",
    [
        (register.VERIFIED, {}, "not compared with the original files"),
        (
            register.VERIFIED,
            {RUN: {"by": "o", "on": "d", "checksum": "0"}},
            "not compared with the original files",
        ),
        (register.BASE, None, "base: not frozen"),
        (register.BASE, {"contract": "x"}, "the freeze lacks"),
    ],
)
def test_a_yes_needs_a_compared_run_and_a_frozen_base(
    tmp_path: Path, key: str, value: object, said: str
) -> None:
    root = _proved(tmp_path)
    _yes(root, {key: value})
    row = _row(root)
    assert row.state != "accepted" and said in row.why


def test_a_yes_lapses_when_what_it_was_said_to_changed(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    _yes(root, contract="of other promises and cases")
    row = _row(root)
    assert row.state == "lapsed" and register.CHANGED in row.why


def test_no_yes_where_the_owner_has_no_list(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    _yes(root)
    (root / register.OWNER_LIST).unlink()
    assert "the owner's list has no case of it" in _row(root).why
    other = {**ON_LIST, "application": "app.books"}
    _yes(root, case_list=register.case_list(other))
    _write(root, {register.OWNER_LIST: json.dumps({SUBJECT: other})})
    assert "names another application" in _row(root).why


def test_a_changed_base_needs_a_full_run_and_keeps_the_judgement(
    tmp_path: Path,
) -> None:
    """The yes was said to run 100-1. Its contract still holds on another base:
    nobody judges again, but the proof is made again, by the whole run."""
    root = _proved(tmp_path)
    _commit(root, {"poetry.lock": "Y = 2\n"})
    said = _keep(root, _hand_in(root, tmp_path / "two", run="101-1"), run="101-1")
    _yes(root)
    row = _row(root)
    assert row.state == "lapsed" and "it needs a full run" in row.why
    full = {**said, "level": "all"}
    full["checksum"] = register._checksum(full)
    _write(root, {f"{register.EVIDENCE}/101-1.json": json.dumps(full)})
    _yes(root)
    assert _row(root).state == "accepted"


def test_what_an_application_had_set_must_be_recorded(tmp_path: Path) -> None:
    """Nothing records it yet, so no yes on an application can count."""
    said = {"run": RUN, "checksum": "c", "complete": True, "red": [], "unproven": {},
            "gate": "0", "cases_ran": 1, "configurations": {}}  # fmt: skip
    _write(tmp_path, {REPORT: "r\n"})
    owner: dict[str, Any] = {"E1": {"application": "app.books", "cases": ["a"]}}
    table = register.Bench(
        tmp_path,
        {},
        (said,),
        (),
        {register.VERIFIED: {RUN: {"by": "o", "on": "d", "checksum": "c"}}},
        owner,
    )
    yes = {
        "by": "Codex",
        "model": "m",
        "on": "d",
        "contract": "c",
        "run": RUN,
        "report": REPORT,
        "report_digest": register._digest_of(tmp_path / REPORT),
        "case_list": register.case_list(owner["E1"]),
        "cases": {"a": "accepted"},
    }
    why, once = table.judge("E1", yes, "c", "app.books", lambda run: True, journey=True)
    assert (why, once) == (
        "what its application had installed and set is not recorded",
        False,
    )


@pytest.mark.parametrize(
    "entry, counts",
    [
        (None, False),
        ({"why": "planted fault", "real": PART}, True),
        ({"why": "easier", "real": PART}, False),
        ({"why": "planted fault"}, False),
        ({"why": "planted fault", "real": PART, "file": "of another day"}, False),
        ({"why": "planted fault", "real": ACC}, False),
        ({"why": "planted fault", "real": "tests/unit/test_no.py"}, False),
    ],
)
@pytest.mark.parametrize(
    "what", ["dotmac_accounting", "dotmac_kernel", "dotmac_ledger"]
)
def test_a_case_that_replaces_what_it_proves_counts_with_a_reason_only(
    tmp_path: Path, what: str, entry: dict[str, str] | None, counts: bool
) -> None:
    """Its component, what that needs, or the kernel. The real way is proved in
    the same run by a file that replaces nothing."""
    root = _repo(tmp_path, {ACC: _STAND_IN.format(what)})
    cases = {k: v for k, v in GREEN.items() if "TestB" not in k}
    _keep(root, _hand_in(root, tmp_path / "results", cases))
    here = register._digest_of(root / ACC)
    listed = {ACC: {"by": "o", "on": "d", "file": here, **entry}} if entry else {}
    _yes(root, {register.REPLACEMENTS: listed})
    row = _row(root)
    assert (row.state == "accepted") is counts, row.why
    assert ("1 of files that replace what they prove" in row.result) is not counts


def test_an_edited_evidence_file_is_refused(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    path = root / register.EVIDENCE / f"{RUN}.json"
    said = json.loads(path.read_text())
    said["cases_ran"] += 1
    path.write_text(json.dumps(said))
    data = register.gather(root)
    assert data["runs"] == []
    assert data["refused"] == [f"{RUN}.json: its checksum does not fit what it says"]
    assert "Refused: " in register.render_page(data)


def test_the_file_is_made_again_from_the_reports(tmp_path: Path) -> None:
    root = _proved(tmp_path)
    path = root / register.EVIDENCE / f"{RUN}.json"
    assert register.verify(path, tmp_path / "results", root) == []
    (tmp_path / "results" / "first" / "junit.xml").unlink()
    differs = register.verify(path, tmp_path / "results", root)
    assert "complete: the reports say another" in differs
    assert "components: the reports say another" in differs


# -- the two other registers --------------------------------------------------


def test_a_journey_is_accepted_only_with_all_of_it(tmp_path: Path) -> None:
    root = _repo(
        tmp_path, {journey_register.INVENTORY: json.dumps({"E1": {"title": "E1"}})}
    )
    read = {f"{WALK}::test_whole": {"classes": [], "typed_rights": False}}
    _commit(
        root,
        {
            journey_register.HONESTY: json.dumps(
                {"walks": journey_register.read_hash(root), "tests": read}
            )
        },
    )
    (journey,) = journey_register.gather(root)["journeys"]
    _, _, code = journey_register.scenarios(root)
    contract = journey_register.fingerprint(root, code, journey)

    def said(run: str, **more: object) -> dict[str, Any]:
        codex = {"by": "Codex", "model": "a model", **more}
        yes = _entry(root, contract, run, **codex)
        _write(
            root,
            {
                journey_register.YESES: json.dumps({"E1": yes}),
                register.OWNER_LIST: json.dumps({"E1": ON_LIST}),
                register.YESES: json.dumps(_kept_base(root)),
            },
        )
        return journey_register.gather(root)

    assert "the run it names is not kept" in said(RUN)["refused"]["E1"]
    # one of its two ways did not run
    cases = {**GREEN, f"{WALK}::test_whole[automatic]": None}
    _keep(root, _hand_in(root, tmp_path / "one", cases))
    assert "does not prove it" in said(RUN)["refused"]["E1"]
    _keep(root, _hand_in(root, tmp_path / "two", run="101-1"), run="101-1")
    data = said("101-1")
    assert data["accepted"] == {"E1"}
    assert "| yes |" in journey_register.render_page(data)
    refused = said("101-1", by="owner")["refused"]
    assert refused == {"E1": "only Codex accepts a journey"}


LINK = "link:accounting.entry.account_id>ledger.account"
PASS = dict.fromkeys(("G1", "G2", "G3", "G4"), "passed")


def _accepted_link(root: Path, monkeypatch: pytest.MonkeyPatch) -> bool:
    run = register.kept(root)[0][0]["run"]
    _write(
        root,
        {
            "docs/relationships_accepted.json": json.dumps(
                {LINK: _entry(root, "c", run)}
            ),
            register.OWNER_LIST: json.dumps({LINK: ON_LIST}),
            register.YESES: json.dumps(_kept_base(root)),
        },
    )
    monkeypatch.setattr(relationship_register, "ROOT", root)
    monkeypatch.setattr(
        relationship_register, "YESES", root / "docs/relationships_accepted.json"
    )
    row = SimpleNamespace(id=LINK, sort="", type="link")
    return bool(relationship_register._accepted({LINK: "c"}, [row]))


def _with_kinds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tree whose second job runs the test of every relationship."""
    monkeypatch.setattr(
        levels, "RUNS", {"R9": {"first": (ACC,), "then": (WALK, KINDS)}}
    )
    return _repo(tmp_path, {KINDS: "def test_every_relationship():\n    pass\n"})


OWN = f"{KINDS}::test_every_relationship[{LINK}]"


@pytest.mark.parametrize(
    "proved, cases, accepted",
    [
        (PASS, {OWN: ""}, True),
        ({k: v for k, v in PASS.items() if k != "G4"}, {OWN: ""}, False),
        ({**PASS, "G4": "no record"}, {OWN: ""}, False),
        ({**PASS, "": "failed"}, {OWN: ""}, False),
        # results, and a green run of other cases: its own test did not run
        (PASS, {f"{KINDS}::test_every_relationship[another]": ""}, False),
    ],
)
def test_a_relationship_needs_every_property_and_its_own_test_in_one_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    proved: dict[str, str],
    cases: dict[str, str],
    accepted: bool,
) -> None:
    root = _with_kinds(tmp_path, monkeypatch)
    results = tmp_path / "results"
    _keep(root, _hand_in(root, results, {**GREEN, **cases}, related={LINK: proved}))
    assert _why(root) == ""
    assert _accepted_link(root, monkeypatch) is accepted


def test_two_runs_do_not_prove_a_relationship_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _with_kinds(tmp_path, monkeypatch)
    for run, names in (("100-1", ("G1", "G2")), ("101-1", ("G3", "G4"))):
        half = {LINK: dict.fromkeys(names, "passed")}
        results = _hand_in(
            root, tmp_path / run, {**GREEN, OWN: ""}, run=run, related=half
        )
        said = _keep(root, results, run=run)
        assert register.verdict_of(said) == "clean" and said["relationships"]
    assert not _accepted_link(root, monkeypatch)


def test_relationship_results_of_another_attempt_are_refused(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    commit = _git(root, "rev-parse", "HEAD")
    results = _hand_in(root, tmp_path / "results")
    (results / "first" / "case-results-1.json").write_text(
        json.dumps({"commit": commit, "run": "100-2", "results": []})
    )
    who = register.identity(root, RUN, commit)
    with pytest.raises(register.Refused, match="another run or commit"):
        register.finish("first", results / "first", who, "0")


def test_the_page_names_what_is_counted(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    page = register.render_page(register.gather(root))
    assert "| files | 2 | 0 | 0 | 1 | 0 | 0 |" in page
    assert "| cases | 4 | 0 | 0 | 1 | 0 | 0 |" in page
    assert "| none | - | - | - | - | - | - |" in page
    assert "**Nothing counts**: no run of this content." in page
