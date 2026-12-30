"""The checks a deployment description names (`dotmac_kernel.deploy_checks`,
`dotmac_durable_timers.one_job`): each passes on a working program only."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_durable_timers import installed, one_job, run
from dotmac_durable_timers.jobs import JobCatalogue, JobEntry, JobOutcome
from dotmac_durable_timers.signs import SIGN_JOB
from dotmac_kernel import deploy_checks as checks
from dotmac_kernel import module_choice, session_runtime
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.config import settings
from dotmac_kernel.errors import envelope

NAMES = ["nobody.erp.example.test"]


def _ask(answers: dict[tuple[str, str], tuple[int, str]]) -> checks.Ask:
    return lambda path, host: answers.get((path, host), (400, "Invalid host header"))


def test_names_let_in_are_those_of_the_trusted_list() -> None:
    root = "erp.example.test"
    assert checks.names_let_in("*.erp.example.test, erp.example.test", root) == NAMES
    assert checks.names_let_in("erp.example.test", root) == []
    assert checks.names_let_in("", root) == ["nobody.invalid"]


def test_the_database_page() -> None:
    ready = ("/health/ready", NAMES[0])
    assert checks.database_fault(_ask({ready: (200, '{"status":"ok"}')}), NAMES) == ""
    behind = '{"status":"database is behind"}'
    assert "503" in checks.database_fault(_ask({ready: (503, behind)}), NAMES)
    assert "400" in checks.database_fault(_ask({}), NAMES)
    assert "TRUSTED_HOSTS" in checks.database_fault(_ask({}), [])


def test_the_sign_in_page() -> None:
    page = '<input type="password" name="password">'
    good = _ask({("/admin/login", "one.erp.example.test"): (200, page)})
    hosts = ["old.example.test", "one.erp.example.test"]
    assert checks.signin_fault(good, "/admin/login", hosts, NAMES) == ""
    # another path, a page without the question, a program that fails
    assert checks.signin_fault(good, "/login", hosts, NAMES)
    for answer in ((200, "welcome"), (500, page)):
        bad = _ask({("/admin/login", "one.erp.example.test"): answer})
        assert checks.signin_fault(bad, "/admin/login", hosts, NAMES)


def test_without_a_company_the_program_has_to_say_so() -> None:
    none = str(envelope("tenant_not_found", "Tenant not found")).replace("'", '"')
    says = _ask({("/admin/login", NAMES[0]): (404, none)})
    assert checks.signin_fault(says, "/admin/login", [], NAMES) == ""
    # any other 404 is a page that isn't there
    other = _ask({("/admin/login", NAMES[0]): (404, '{"code":"not_found"}')})
    assert checks.signin_fault(other, "/admin/login", [], NAMES)


def test_a_program_that_is_not_there_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def gone(port: int) -> checks.Ask:
        def ask(path: str, host: str) -> tuple[int, str]:
            raise ConnectionRefusedError("made up")

        return ask

    monkeypatch.setattr(checks, "_asker", gone)
    assert checks.main(["database", "--port", "1"]) == 1
    said = capsys.readouterr().err
    assert "ConnectionRefusedError" in said and "made up" not in said


# ── one job ────────────────────────────────────────────────────────────────


class _Runtime:
    """What the database would hold after: nothing, or what was committed."""

    def __init__(self) -> None:
        self.kept: list[object] = []
        self.done: list[object] = []
        self.closed = 0
        shut = SimpleNamespace(dispose=self._shut)
        self.engine = self.platform_engine = shut

    def _shut(self) -> None:
        self.closed += 1

    @contextmanager
    def tenant_session(self, tenant_id: object) -> Iterator[Any]:
        now = datetime(2026, 12, 29, tzinfo=UTC)
        given: list[object] = []
        yield SimpleNamespace(
            execute=lambda _: SimpleNamespace(scalar_one=lambda: now),
            flush=lambda: self.done.extend(given),
            add=given.append,
        )
        self.kept += given


@pytest.fixture()
def company(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """The runner's own loading and organisations, stood in at their edges."""
    said: dict[str, Any] = {"ids": [uuid4(), uuid4()], "runtime": _Runtime()}
    entry = JobEntry("durable_timers", SIGN_JOB)
    catalogue = JobCatalogue([entry])

    def sign(db: Any, scope: object, context: Any) -> JobOutcome:
        if said.get("broken"):
            raise RuntimeError("a customer's name")
        db.add(context.tenant_id)
        return JobOutcome()

    monkeypatch.setitem(catalogue._handlers, entry.key, sign)
    spec = ProductAssemblySpec(name="erp", modules=[])
    monkeypatch.setattr(run, "load_assembly", lambda _: spec)
    monkeypatch.setattr(module_choice, "for_worker", lambda spec, *, wait: spec)
    monkeypatch.setattr(run, "prepare", lambda spec, **_: (catalogue, None))
    monkeypatch.setattr(
        session_runtime.DatabaseRuntime, "from_urls", lambda **_: said["runtime"]
    )

    def active(self: object) -> list[UUID]:
        found: list[UUID] = said["ids"]
        return found

    monkeypatch.setattr(one_job.Organisations, "active", active)
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://x@127.0.0.1:1/x")
    yield said


def test_one_job_runs_and_nothing_stays(
    company: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert installed.main("a:b", "erp", ["--one-job"]) == 0
    runtime = company["runtime"]
    assert runtime.done == [company["ids"][0]]
    assert runtime.kept == []
    assert runtime.closed == 2
    assert "run and undone" in capsys.readouterr().out


def test_a_job_that_fails_fails_the_check_and_repeats_no_text(
    company: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    company["broken"] = True
    assert installed.main("a:b", "erp", ["--one-job"]) == 1
    said = capsys.readouterr().err
    assert "RuntimeError" in said and "customer" not in said
    assert company["runtime"].closed == 2


def test_without_an_organisation_there_is_no_job_to_run(
    company: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    company["ids"] = []
    assert installed.main("a:b", "erp", ["--one-job"]) == 0
    assert company["runtime"].done == []
    assert "no organisation yet" in capsys.readouterr().out


def test_the_check_takes_the_installation_s_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[str] = []

    def check(assembly: str, name: str, environ: object) -> int:
        given.append(name)
        return 0

    monkeypatch.setattr(one_job, "main", check)
    for configured in ("", " my_company "):
        monkeypatch.setattr(settings, "source_application", configured)
        assert installed.main("a:b", "erp", ["--one-job"]) == 0
    assert given == ["erp", "my_company"]


def test_every_other_argument_is_the_runner_s(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[list[str]] = []

    def runner(argv: list[str]) -> int:
        given.append(argv)
        return 0

    monkeypatch.setattr(run, "main", runner)
    monkeypatch.setattr(installed, "dsn_arguments", lambda environ: ["--dsn", "f"])
    assert installed.main("a:b", "erp", ["--check"]) == 0
    assert given == [
        ["--assembly", "a:b", "--source-application", "erp", "--dsn", "f", "--check"]
    ]
