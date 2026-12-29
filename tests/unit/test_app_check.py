"""The app check: each rule finds what it names, and a clean app is clean."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/app_check"))

from dotmac_app_check import (  # noqa: E402
    baseline,
    checks,
    cli,
    database,
    mechanisms,
    numbers,
    scripts,
)
from dotmac_app_check.source import App, CheckFailed, checkout  # noqa: E402

RULES = cli.load_rules()
STANDARD = {
    "building_blocks": {"fastapi": "1.0", "python": "3.12"},
    "distributions": {
        "dotmac-kernel": {"version": "2.0", "needs": []},
        "dotmac-files": {"version": "1.0", "needs": ["dotmac-kernel"]},
    },
    "environment": ["DATABASE_URL", "ENVIRONMENT"],
    "logins": ["app_user"],
    "tables": ["roles"],
}

CLEAN = {
    "app/main.py": "from dotmac_kernel.app_factory import create_app\n"
    "app = create_app(spec)\n",
    ".env.example": "ENVIRONMENT=dev\n",
    "Dockerfile": "FROM python:3.12-slim\n",
    "pyproject.toml": '[tool.poetry.dependencies]\ndotmac-kernel = "2.0"\n',
    "poetry.lock": '[[package]]\nname = "dotmac-kernel"\nversion = "2.0"\n'
    '[[package]]\nname = "fastapi"\nversion = "1.0"\n',
}


def _app(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "app-under-check"
    for name, text in {**CLEAN, **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _ids(root: Path) -> dict[str, int]:
    return {f.id: f.count for f in checks.run_all(App(root, RULES), RULES, STANDARD)}


def test_a_standard_app_has_no_differences(tmp_path: Path) -> None:
    assert _ids(_app(tmp_path)) == {}


@pytest.mark.parametrize(
    ("files", "difference", "count"),
    [
        (
            {"poetry.lock": CLEAN["poetry.lock"].replace('"2.0"', '"1.9"')},
            "modules:version:dotmac-kernel",
            1,
        ),
        (
            {
                "pyproject.toml": '[tool.poetry.dependencies]\ndotmac-files = "1.0"\n',
                "poetry.lock": '[[package]]\nname = "dotmac-files"\nversion = "1.0"\n',
            },
            "modules:missing:dotmac-files->dotmac-kernel",
            1,
        ),
        (
            {"app/services/audit_log.py": "def write_audit():\n    pass\n"},
            "modules:own-code:Audit",
            2,
        ),
        ({"app/broken.py": "def ("}, "modules:unreadable:app/broken.py", 1),
        (
            {"app/main.py": "app = FastAPI()\n"},
            "start-up:not-through-starter:application",
            1,
        ),
        ({".env.example": "X=1\n"}, "start-up:environment-not-stated:ENVIRONMENT", 1),
        (
            {"app/web/door.py": "@router.post('/x/login')\ndef f(): ...\n"},
            "start-up:own-sign-in:app/web/door.py:/x/login",
            1,
        ),
        (
            {
                "app/one.py": "from fastapi import APIRouter\n"
                "router = APIRouter(prefix='/a')\n"
                "@router.get('/b')\ndef f(): ...\n",
                "app/two.py": "from fastapi import APIRouter\n"
                "other = APIRouter()\n"
                "@other.get('/b')\ndef g(): ...\n",
                "app/main.py": CLEAN["app/main.py"]
                + "from app.one import router\nfrom app.two import other\n"
                "def mount(given):\n    app.include_router(given)\n"
                "mount(router)\napp.include_router(other, prefix='/a')\n",
            },
            "start-up:route-owned-twice:GET /a/b",
            2,
        ),
        (
            {"app/c.py": "import os\nx = os.getenv('HOME_GROWN')\n"},
            "settings:read-around:app/c.py",
            1,
        ),
        (
            {"app/c.py": "import os\nx = os.environ['HOME_GROWN']\n"},
            "settings:name-not-starters:HOME_GROWN",
            1,
        ),
        (
            {"app/m.py": "class DomainSetting:\n    __tablename__ = 'x'\n"},
            "settings:own-store:app/m.py:DomainSetting",
            1,
        ),
        (
            {"app/m.py": "class Grant:\n    __tablename__ = 'roles'\n"},
            "database:starter-table-name:roles",
            1,
        ),
        (
            {"templates/a.html": '<p style="x">\n<p data-style="y" style = "z">'},
            "screens:inline-style:templates/a.html",
            2,
        ),
        (
            {"templates/a.html": '<table></table><input type="hidden"><select>'},
            "screens:raw-element:templates/a.html",
            2,
        ),
        (
            {"templates/components/x.html": "{% macro card() %}{% endmacro %}"},
            "screens:own-component:templates/components/x.html",
            1,
        ),
        (
            {"poetry.lock": CLEAN["poetry.lock"].replace('"1.0"', '"0.9"')},
            "versions:differs:fastapi",
            1,
        ),
        ({"Dockerfile": "FROM python:3.11\n"}, "versions:differs:python", 1),
        (
            {"app/p.py": "if user.role == 'boss' or app_name in ('sub',): pass\n"},
            "exceptions:named-in-comparison:app/p.py",
            2,
        ),
        (
            {"app/p.py": "gate = require_role('boss')\n"},
            "exceptions:named-role-gate:app/p.py",
            1,
        ),
        (
            {"app/p.py": "OWNER = 'ada@company.ng'\nOTHER = 'x@example.com'\n"},
            "exceptions:address-in-code:app/p.py",
            1,
        ),
    ],
)
def test_each_rule_finds_what_it_names(
    tmp_path: Path, files: dict[str, str], difference: str, count: int
) -> None:
    assert _ids(_app(tmp_path, **files)).get(difference) == count


def test_a_job_has_moved_only_with_the_module_used_and_the_old_code_gone(
    tmp_path: Path,
) -> None:
    def files_job(root: Path) -> checks.Job:
        return next(
            j for j in checks.jobs(App(root, RULES), RULES) if j.name == "Files"
        )

    use = "import dotmac_files\n"
    assert not files_job(_app(tmp_path / "1")).moved
    both = _app(
        tmp_path / "2",
        **{
            "app/u.py": use,
            "app/storage.py": "import boto3\nclient = boto3.client('s3')\n",
        },
    )
    assert files_job(both).used and not files_job(both).moved
    assert files_job(_app(tmp_path / "3", **{"app/u.py": use})).moved


def test_the_recorded_list_may_only_get_shorter(tmp_path: Path) -> None:
    root = _app(tmp_path, **{"app/audit.py": "def write_audit():\n    pass\n"})
    path = root / "app-check-baseline.json"
    assert cli.main([str(root), "--record"]) in (0, 1)
    before = path.read_text()
    assert cli.main([str(root), "--record"]) == 2  # once only

    findings = checks.run_all(App(root, RULES), RULES, cli.load_standard())
    recorded = baseline.load(path)
    assert recorded is not None and baseline.compare(findings, recorded).ok
    (root / "app/audit.py").write_text("def write_audit():\n    pass\n    pass\n")
    assert cli.main([str(root)]) == 1  # grew
    (root / "app/audit.py").write_text("def write_audit(): ...\n")
    assert cli.main([str(root)]) == 1  # shrank and the list still says two
    assert cli.main([str(root), "--shrink"]) == 0
    assert cli.main([str(root)]) == 0

    old = root / "old.json"
    old.write_text(path.read_text())
    path.write_text(before)
    assert cli.main([str(root), "--against", str(old)]) == 1


def test_a_hand_edit_or_an_unexplained_excuse_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    baseline.save(path, baseline.Baseline({"a:b:c": 1}))
    data = json.loads(path.read_text())

    path.write_text(json.dumps(data | {"recorded": {"a:b:c": 9}}))
    with pytest.raises(CheckFailed, match="edited by hand"):
        baseline.load(path)

    path.write_text(json.dumps(data | {"excused": [{"id": "x", "reason": "y"}]}))
    with pytest.raises(CheckFailed, match="reason and owner"):
        baseline.load(path)


def test_it_refuses_rather_than_reporting_a_clean_nothing(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    assert cli.main([str(tmp_path / "empty")]) == 2
    assert cli.main([str(tmp_path / "missing")]) == 2
    root = _app(tmp_path)
    (root / "poetry.lock").unlink()
    assert cli.main([str(root)]) == 2
    assert cli.main([str(_app(tmp_path / "db")), "--database"]) == 2


def test_a_commit_is_checked_not_the_working_files(tmp_path: Path) -> None:
    root = _app(tmp_path)
    identity = ("-c", "user.name=t", "-c", "user.email=t@t")

    def git(*arguments: str) -> None:
        subprocess.run(  # noqa: S603 - fixed program, no shell
            ["git", "-C", str(root), *identity, *arguments],  # noqa: S607
            check=True,
            capture_output=True,
        )

    git("init")
    git("add", ".")
    git("commit", "-m", "one")
    (root / "app/audit.py").write_text("def write_audit(): ...\n")

    with checkout(root, "HEAD") as tree:
        assert "modules:own-code:Audit" not in _ids(tree)
    assert "modules:own-code:Audit" in _ids(root)


def test_logins_rights_and_names_are_compared_with_starters() -> None:
    starter = {
        "roles": {"app_user": [False, False, True]},
        "tables": {"public.roles": [True, True], "public.parties": [True, True]},
        "grants": ["app_user SELECT public.roles"],
    }
    app = {
        "roles": {"app_user": [True, False, True]},
        "tables": {"public.roles": [False, True], "sub.parties": [False, False]},
        "grants": ["app_user DELETE public.roles"],
    }
    found = {f.id for f in database.differences(app, starter, {"parties", "roles"})}

    assert found == {
        "database:login:app_user",
        "database:not-installed:public.parties",
        "database:row-security:public.roles",
        "database:extra-right:app_user DELETE public.roles",
        "database:missing-right:app_user SELECT public.roles",
        "database:starter-table-name:sub.parties",
    }
    assert not list(database.differences(starter, starter, {"parties", "roles"}))


def test_an_own_alembic_environment_must_record_migrations(tmp_path: Path) -> None:
    own = "context.configure(connection=c)\ncontext.run_migrations()\n"
    shared = "run_online_migrations(context, c)\n"
    root = _app(
        tmp_path,
        **{
            "alembic/env.py": own,
            "shared/alembic/env.py": shared,
            "tests/migration_env/env.py": own,
        },
    )
    found = [
        f
        for f in checks.run_all(App(root, RULES), RULES, STANDARD)
        if f.rule == "unrecorded-migrations"
    ]
    assert [f.subject for f in found] == ["alembic/env.py"]
    assert "run_online_migrations" in found[0].detail


def test_an_app_login_that_can_alter_audit_lines_is_found() -> None:
    roles = {"app_admin": [False, True, True], "app_user": [False, False, True]}
    base = {"roles": roles, "tables": {}, "grants": []}
    writes = [
        "app_admin DELETE public.platform_audit_events",
        "app_user UPDATE public.audit_events",
    ]
    app = base | {"audit_writes": writes}
    assert [f.id for f in database.differences(app, base, set())] == [
        "database:audit-writable:app_user UPDATE public.audit_events"
    ]


def test_the_shipped_standard_matches_this_repository() -> None:
    done = subprocess.run(  # noqa: S603 - fixed program, no shell
        [sys.executable, "-m", "tools.build_app_standard", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr or "run tools.build_app_standard"


def test_starters_own_app_has_only_its_recorded_differences() -> None:
    assert cli.main([str(ROOT)]) == 0


def test_the_real_route_table_can_be_read_by_importing_the_app(
    tmp_path: Path,
) -> None:
    main = (
        "from fastapi import APIRouter, FastAPI\n"
        "app = FastAPI()\n"
        "columns_readable = lambda *tables: None\n"
        "register_check = lambda *args: None\n"
        "register_check('tables', columns_readable())\n"
        "for prefix in ('/a', '/a'):\n"
        "    router = APIRouter(prefix=prefix)\n"
        "    router.add_api_route('/login', lambda: 1, methods=['POST'])\n"
        "    app.include_router(router)\n"
    )
    files = {"app/__init__.py": "", "app/main.py": main}
    files[".env.example"] = "ENVIRONMENT=dev\nMONITORING_REQUIRED_CHECKS=tables\n"
    root = _app(tmp_path, **files)
    path = root / "app-check-baseline.json"
    report = tmp_path / "report.json"

    recorded = [str(root), "--import-routes", "app.main:app", "--record"]
    assert cli.main([*recorded, "--json", str(report)]) == 0
    found = {d["id"]: d["count"] for d in json.loads(report.read_text())["differences"]}
    assert found["start-up:route-owned-twice:POST /a/login"] == 2
    assert "start-up:own-sign-in:app.main:/a/login" in found
    assert json.loads(path.read_text())["routes"] == "imported"
    # Nothing is imported by default, and the two ways are not compared.
    assert cli.main([str(root)]) == 2


def test_an_app_that_cannot_be_imported_is_refused_without_its_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "app/__init__.py": "",
        "app/main.py": "raise RuntimeError('token-value')\n",
    }
    root = _app(tmp_path, **files)

    assert cli.main([str(root), "--import-routes", "app.main:app"]) == 2
    error = capsys.readouterr().err
    assert "RuntimeError" in error and "token-value" not in error


def _scripts(tmp_path: Path, **files: str) -> dict[str, scripts.Script]:
    root = _app(tmp_path, **files)
    return {s.path: s for s in scripts.classify(root, RULES)}


MAIN = "def main():\n    pass\nif __name__ == '__main__':\n    main()\n"


@pytest.mark.parametrize(
    ("files", "kind"),
    [
        ({}, "unclassified"),
        ({"crontab": "0 2 * * * /opt/app/scripts/job.py\n"}, "repeated"),
        ({"docs/run.md": "    */5 * * * * python scripts/job.py\n"}, "repeated"),
        (
            {
                "deploy/job.timer": "[Timer]\n",
                "deploy/job.service": "ExecStart=/opt/app/scripts/job.py\n",
            },
            "repeated",
        ),
        (
            {".github/workflows/deploy.yml": "  run: python -m scripts.job\n"},
            "deployment",
        ),
        ({"docker-compose.yml": "  command: python scripts/job.py\n"}, "deployment"),
        ({"alembic/versions/1.py": "from scripts.job import f\n"}, "database-change"),
        ({"alembic/versions/1.py": "WHY = 'run scripts/job.py'\n"}, "unclassified"),
        (
            {".github/workflows/ci.yml": "  run: python scripts/job.py\n"},
            "developer-check",
        ),
        ({"Makefile": "lint:\n\tpython scripts/job.py\n"}, "developer-check"),
        # A file listed as a path filter or copied into an image is not run.
        ({".github/workflows/ci.yml": "    - 'scripts/job.py'\n"}, "unclassified"),
        ({"Dockerfile": "COPY scripts/job.py /app/\n"}, "unclassified"),
        # Two kinds with equal evidence is no decision.
        (
            {
                "alembic/versions/1.py": "import scripts.job\n",
                "docker-compose.yml": "  command: python scripts/job.py\n",
            },
            "unclassified",
        ),
        ({"docs/deploy.md": "Run scripts/job.py after a deploy.\n"}, "unclassified"),
    ],
)
def test_a_scripts_kind_comes_from_who_calls_it(
    tmp_path: Path, files: dict[str, str], kind: str
) -> None:
    files = {"Dockerfile": CLEAN["Dockerfile"], **files, "scripts/job.py": MAIN}
    assert _scripts(tmp_path, **files)["scripts/job.py"].kind == kind


@pytest.mark.parametrize(
    ("path", "text", "kind"),
    [
        ("scripts/a.py", "from alembic import op\n" + MAIN, "database-change"),
        ("scripts/a.py", "import dotmac_imports\n" + MAIN, "old-import"),
        ("scripts/a.py", "x = ['pg_dump', '-Fc']\n" + MAIN, "deployment"),
        ("scripts/a.py", "# pg_dump is not run here\n" + MAIN, "unclassified"),
        ("scripts/a.sh", "#!/bin/sh\npg_dump -Fc db > f\n", "deployment"),
        ("scripts/a.sh", "#!/bin/sh\n# pg_dump\necho\n", "unclassified"),
        ("scripts/a.sql", "ALTER TABLE t ADD c int;\n", "database-change"),
        ("scripts/a.sql", "SELECT 1;\n", "unclassified"),
        ("scripts/one_off/a.py", MAIN, "one-time"),
        # A directory name never makes a script pass.
        ("scripts/ci/a.py", MAIN, "unclassified"),
    ],
)
def test_a_scripts_kind_comes_from_what_it_is(
    tmp_path: Path, path: str, text: str, kind: str
) -> None:
    assert _scripts(tmp_path, **{path: text})[path].kind == kind


def test_entry_points_are_found_and_helpers_are_not(tmp_path: Path) -> None:
    found = _scripts(
        tmp_path,
        **{
            "scripts/helper.py": "import sys\ndef f(): ...\n",
            "scripts/top_level.py": "print(1)\n",
            "app/worker.py": MAIN,
            "app/library.py": "def f(): ...\n",
            "tests/scripts/x.py": MAIN,
            "tool/pyproject.toml": '[tool.poetry.scripts]\nrun-it = "gone.cli:main"\n',
        },
    )
    assert set(found) == {
        "app/worker.py",
        "scripts/top_level.py",
        "tool/pyproject.toml#run-it",
    }


def test_ci_does_not_make_a_script_that_saves_data_a_check(tmp_path: Path) -> None:
    found = _scripts(
        tmp_path,
        **{
            ".github/workflows/ci.yml": "  run: python scripts/seed.py\n",
            "scripts/seed.py": "def f(db):\n    db.commit()\n" + MAIN,
        },
    )
    assert found["scripts/seed.py"].kind == "unclassified"


def test_ci_does_not_make_part_of_the_application_a_check(tmp_path: Path) -> None:
    found = _scripts(
        tmp_path,
        **{
            ".github/workflows/ci.yml": "  run: python -m app.worker\n",
            "app/worker.py": MAIN,
        },
    )
    assert found["app/worker.py"].kind == "unclassified"


def test_a_sql_repair_is_not_a_migration(tmp_path: Path) -> None:
    sql = "CREATE TEMP TABLE t AS SELECT 1;\nDROP TABLE t;\n"
    found = _scripts(tmp_path, **{"scripts/fix.sql": sql})
    assert found["scripts/fix.sql"].kind == "unclassified"


def test_what_a_deploy_script_runs_is_deployment_work(tmp_path: Path) -> None:
    found = _scripts(
        tmp_path,
        **{
            ".github/workflows/deploy.yml": "  run: bash scripts/go.sh\n",
            "scripts/go.sh": "python scripts/step.py\n",
            "scripts/step.py": MAIN,
        },
    )
    assert found["scripts/step.py"].kind == "deployment"


def test_a_schedule_overrules_a_declared_developer_check(tmp_path: Path) -> None:
    found = _scripts(
        tmp_path,
        **{
            "crontab": "0 2 * * * scripts/job.py\n",
            "scripts/job.py": "# script-kind: developer-check\n" + MAIN,
        },
    )
    assert found["scripts/job.py"].kind == "repeated"


@pytest.mark.parametrize(
    ("head", "difference"),
    [
        ("", "scripts:outside-rule:scripts/a.py"),
        ("# script-kind: developer-check\n", None),
        ("# script-kind: admin-action\n", "scripts:outside-rule:scripts/a.py"),
        ("# script-kind: nonsense\n", "scripts:outside-rule:scripts/a.py"),
        ("# script-kind: one-time\n", "scripts:outside-rule:scripts/a.py"),
        (
            "# script-kind: one-time ends=2027-01-01\n",
            "scripts:outside-rule:scripts/a.py",
        ),
        (
            "# script-kind: one-time ends=soon owner=ops\n",
            "scripts:outside-rule:scripts/a.py",
        ),
        ("# script-kind: one-time ends=2027-01-01 owner=ops\n", None),
        (
            "# script-kind: one-time ends=2026-12-31 owner=ops\n",
            "scripts:expired:scripts/a.py",
        ),
    ],
)
def test_only_a_check_or_dated_one_time_work_may_stay(
    tmp_path: Path, head: str, difference: str | None
) -> None:
    root = _app(tmp_path, **{"scripts/a.py": head + MAIN})
    found = checks.run_all(App(root, RULES), RULES, STANDARD, today=date(2027, 1, 1))
    assert [f.id for f in found] == ([difference] if difference else [])


def test_work_past_its_date_is_never_recorded_or_excused(tmp_path: Path) -> None:
    late = "# script-kind: one-time ends=2020-01-01 owner=ops\n" + MAIN
    root = _app(tmp_path, **{"scripts/a.py": late})
    path = root / "app-check-baseline.json"

    assert cli.main([str(root), "--record"]) == 1
    key = "scripts:expired:scripts/a.py"
    recorded = baseline.load(path)
    assert recorded is not None and key not in recorded.recorded
    recorded.excused[key] = {"id": key, "reason": "later", "owner": "ops"}
    baseline.save(path, recorded)
    assert cli.main([str(root)]) == 1


def test_an_unreadable_set_list_is_never_recorded_or_excused(tmp_path: Path) -> None:
    root = _app(tmp_path, **{"starter-set.json": "{"})
    path = root / "app-check-baseline.json"

    assert cli.main([str(root), "--record"]) == 1
    key = "versions:bad-set-list:starter-set.json"
    recorded = baseline.load(path)
    assert recorded is not None and key not in recorded.recorded
    recorded.excused[key] = {"id": key, "reason": "later", "owner": "ops"}
    baseline.save(path, recorded)
    assert cli.main([str(root)]) == 1


def test_a_new_check_enters_an_older_list_once(tmp_path: Path) -> None:
    root = _app(tmp_path, **{"scripts/a.py": MAIN})
    path = root / "app-check-baseline.json"
    standard = cli.load_standard()
    others = checks.run_all(App(root, RULES), RULES, standard)
    older = {f.id: f.count for f in others if f.check != "scripts"}
    baseline.save(path, baseline.Baseline(older))
    before = root / "before.json"
    before.write_text(path.read_text())
    assert cli.main([str(root)]) == 1

    add = [str(root), "--record-check", "scripts", "--against", str(before)]
    assert cli.main(add) == 0
    (root / "scripts/b.py").write_text(MAIN)
    assert cli.main([str(root)]) == 1  # a new script fails
    assert cli.main([str(root), "--record-check", "scripts"]) == 2
    assert cli.main([str(root), "--record-check", "settings"]) == 2


def test_an_app_without_a_table_check_fails_even_when_recorded() -> None:
    own = checks.Finding("health", "no-table-check", "application")
    listed = baseline.Baseline({own.id: 1}, {own.id: {"id": own.id}})

    assert baseline.compare([own], listed).new == [own]


_REGISTERED = (
    "from fastapi import FastAPI\napp = FastAPI()\n"
    'register_check("tables", columns_readable(Person))\n'
)


@pytest.mark.parametrize(
    ("main", "required", "found"),
    [
        ("from fastapi import FastAPI\napp = FastAPI()\n", "tables", True),
        (_REGISTERED, "database,tables", False),
        (_REGISTERED, "database", True),
        (CLEAN["app/main.py"], "", False),
    ],
)
def test_who_must_register_a_table_check(
    tmp_path: Path, main: str, required: str, found: bool
) -> None:
    env = f"ENVIRONMENT=dev\nMONITORING_REQUIRED_CHECKS={required}\n"
    ids = _ids(_app(tmp_path, **{"app/main.py": main, ".env.example": env}))

    assert ("health:no-table-check:application" in ids) is found


def test_alerts_that_can_never_fire_are_found(tmp_path: Path) -> None:
    tasks = (
        "@shared_task\ndef post_journals():\n    pass\n"
        '@app.task(name="named.job")\ndef other():\n    pass\n'
    )
    quantile = (
        "histogram_quantile(0.95, sum(rate("
        'job_duration_seconds_bucket{task="app.tasks.gl.post_journals"}[10m]))'
        " by (le))"
    )
    product = f"""
[[alerts]]
code = "SLOW_ENOUGH"
expression = '''{quantile} > 60'''

[[alerts]]
code = "TOO_SLOW_TO_SEE"
expression = '''{quantile} > 7200'''

[[alerts]]
code = "SHORT_NAME"
expression = "increase(job_runs_total{{task=\\"post_journals\\"}}[1h]) == 0"
"""
    rules = (
        "groups:\n  - name: g\n    rules:\n      - alert: Web\n"
        "        expr: |\n          histogram_quantile(0.95,\n"
        "            http_request_duration_seconds_bucket) > 30\n"
        "      - alert: Named\n"
        '        expr: job_runs_total{task=~"named\\\\..*"} > 0\n'
        "      - alert: Gone\n"
        '        expr: job_runs_total{task="app.tasks.gl.removed"} > 0\n'
    )
    ids = _ids(
        _app(
            tmp_path,
            **{
                "app/tasks/gl.py": tasks,
                "deploy/product.toml": product,
                "deploy/alerts/a.rules.yml": rules,
            },
        )
    )

    assert sorted(i for i in ids if i.startswith("alerts:")) == [
        "alerts:job-not-recorded:Gone:app.tasks.gl.removed",
        "alerts:job-not-recorded:SHORT_NAME:post_journals",
        "alerts:time-above-buckets:TOO_SLOW_TO_SEE",
        "alerts:time-above-buckets:Web",
    ]


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("# MONITORING_REQUIRED_CHECKS=tables", True),
        ("MONITORING_REQUIRED_CHECKS=database # tables", True),
        ("MONITORING_REQUIRED_CHECKS=tables", False),
    ],
)
def test_a_commented_setting_counts_for_nothing(
    tmp_path: Path, line: str, found: bool
) -> None:
    files = {"app/main.py": _REGISTERED, ".env.example": line + "\n"}

    ids = _ids(_app(tmp_path, **files))

    assert ("health:no-table-check:application" in ids) is found


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("MONITORING_ERRORS_DSN=https://k@errors.example.com/1", "error-reports-on"),
        ("MONITORING_TRACING_ENABLED=true", "tracing-on"),
        ("      MONITORING_TRACING_ENABLED: ${TRACING:-true}", "tracing-on"),
        ("MONITORING_ERRORS_DSN=", ""),
        ("MONITORING_ERRORS_DSN=${ERRORS_DSN:-}", ""),
        ("MONITORING_TRACING_ENABLED=false", ""),
        ("# MONITORING_TRACING_ENABLED=true", ""),
    ],
)
def test_switching_on_error_reports_or_tracing_is_said(
    tmp_path: Path, line: str, found: str
) -> None:
    ids = _ids(_app(tmp_path, **{".env.example": line + "\n"}))

    said = {i.split(":")[1] for i in ids if i.split(":")[1].endswith("-on")}
    assert said == ({found} if found else set())


@pytest.mark.parametrize(
    ("locked", "differs"), [("2.0+g123456789", False), ("2.1+g123456789", True)]
)
def test_a_local_build_is_read_as_the_version_it_builds(
    tmp_path: Path, locked: str, differs: bool
) -> None:
    lock = CLEAN["poetry.lock"].replace('version = "2.0"', f'version = "{locked}"')
    app = App(_app(tmp_path, **{"poetry.lock": lock}), RULES)
    findings = [f for f in checks.modules(app, RULES, STANDARD) if f.rule == "version"]
    assert bool(findings) is differs


def test_a_money_module_that_has_not_said_what_is_open_is_listed(
    tmp_path: Path,
) -> None:
    files = {"version": "1.0", "needs": [], "open_work_unsaid": True}
    standard = {**STANDARD, "distributions": {"dotmac-files": files}}
    project = CLEAN["pyproject.toml"] + 'dotmac-files = "1.0"\n'
    app = App(_app(tmp_path, **{"pyproject.toml": project}), RULES)
    found = checks.modules(app, RULES, standard)
    assert [f.subject for f in found if f.rule == "open-work-unsaid"] == [
        "dotmac-files"
    ]


def _model(table: str, name: str = "Row") -> str:
    return f"class {name}:\n    __tablename__ = '{table}'\n"


#: Per job: a file that is the mechanism, and a namesake that only has the word.
PLANTED = {
    "Sign-in": (
        "def verify_password(plain, stored): ...\n",
        ("app/auth_letters.py", _model("letters_of_authorisation")),
    ),
    "Sessions": (
        _model("auth_sessions"),
        ("app/session_store.py", _model("training_sessions")),
    ),
    "Roles": (
        "def require_permission(key): ...\n",
        ("app/roles.py", _model("job_descriptions")),
    ),
    "Settings": (
        _model("domain_settings"),
        ("app/settings.py", _model("org_bank_directory")),
    ),
    "Audit": (
        _model("audit_log"),
        ("app/asset_audit.py", _model("asset_audit_plan")),
    ),
    "Files": (
        "import boto3\nclient = boto3.client('s3')\n",
        ("app/storage.py", _model("warehouse_bins")),
    ),
    "Notices": (
        "import smtplib\ndef f():\n    return smtplib.SMTP()\n",
        ("app/email_addresses.py", _model("supplier_contacts")),
    ),
    "Tasks and timers": (
        "from celery import shared_task\n@shared_task\ndef run(): ...\n",
        ("app/tasks/project_tasks.py", _model("project_tasks")),
    ),
    "Event delivery": (
        _model("event_outbox"),
        ("app/relay.py", _model("radio_relay_sites")),
    ),
    "Numbering": (
        _model("numbering_sequence"),
        ("app/sequence.py", _model("boot_order_steps")),
    ),
    "Exports": (
        "import csv\ndef f(out):\n    return csv.writer(out)\n",
        ("app/export_licences.py", _model("export_licences")),
    ),
    "PDF": (
        "import weasyprint\ndef f(html):\n    return weasyprint.HTML(html)\n",
        ("app/pdf_uploads.py", "PDF = 'application/pdf'\n"),
    ),
    "Templates": (
        _model("email_templates"),
        ("app/project_template.py", _model("project_template")),
    ),
    "Imports": (
        "import csv\ndef f(source):\n    return csv.DictReader(source)\n",
        ("app/imports.py", _model("imported_goods")),
    ),
    "Approvals": (
        _model("approval_request"),
        ("app/approved_vendors.py", _model("approved_vendors")),
    ),
    "Health": (
        "def health_check(): ...\n",
        ("app/network_monitoring.py", _model("monitored_devices")),
    ),
}


def _job(root: Path, name: str) -> checks.Job:
    app = App(root, RULES)
    # The call is what these tests judge; the running test has tests of its own.
    app.cache["export_test"] = True
    return next(j for j in checks.jobs(app, RULES) if j.name == name)


def test_every_job_has_a_signature_and_a_planted_pair() -> None:
    assert [job["name"] for job in RULES["job"]] == list(PLANTED)
    assert all(job["signature"] for job in RULES["job"])


@pytest.mark.parametrize("name", PLANTED)
def test_the_mechanism_counts_and_the_namesake_does_not(
    tmp_path: Path, name: str
) -> None:
    mechanism, (path, namesake) = PLANTED[name]
    root = _app(tmp_path, **{"app/engine.py": mechanism, path: namesake})

    assert _job(root, name).paths == ("app/engine.py",)


def test_pdf_counts_engine_code_not_gathering_content(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        **{
            "app/engine.py": "from weasyprint import HTML\n"
            "def f(html):\n    return HTML(string=html).write_pdf()\n",
            "app/page.py": "CSS = '@page { size: A4; margin: 1cm }'\n",
            "app/payslip_pdf.py": "from dotmac_document_rendering import make_pdf\n"
            "def generate_payslip_pdf(slip, policy):\n"
            "    return make_pdf(f'<p>{slip.net}</p>', policy=policy)\n",
            "app/routes.py": "from app.payslip_pdf import generate_payslip_pdf\n"
            "def f(s, p):\n    return generate_payslip_pdf(s, p)\n",
        },
    )

    job = _job(root, "PDF")

    assert job.paths == ("app/engine.py", "app/page.py")
    assert job.callers == ()


def test_writing_the_audit_table_counts_wherever_it_is(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/models.py": _model("audit_log", "AuditLog"),
            "app/history.py": "from app.models import AuditLog\n"
            "def f(db):\n    return db.scalars(select(AuditLog))\n",
            "app/payroll.py": "def f(db):\n"
            "    db.execute(text('INSERT INTO audit.audit_log VALUES (1)'))\n",
            "app/asset_count.py": "from app.history import f\n",
        },
    )

    job = _job(root, "Audit")

    assert job.paths == ("app/models.py", "app/payroll.py")
    assert job.callers == (("app/history.py", 1),)


def test_a_helper_and_a_package_index_count_with_their_mechanism(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/audit/record.py": "from app.audit.masking import mask\n"
            "def write_audit(): ...\n",
            "app/audit/masking.py": "def mask(v): ...\n",
            "app/audit/__init__.py": "from app.audit.record import write_audit\n",
            "app/stock/audit_counting.py": "def count(): ...\n",
        },
    )

    assert _job(root, "Audit").paths == (
        "app/audit/__init__.py",
        "app/audit/masking.py",
        "app/audit/record.py",
    )


def test_a_package_named_for_the_job_counts_whole_once_it_holds_it(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/audit/record.py": "def write_audit(): ...\n",
            "app/audit/adapter.py": "def publish(): ...\n",
            "app/asset_audit/count.py": "def count(): ...\n",
        },
    )

    assert _job(root, "Audit").paths == ("app/audit/adapter.py", "app/audit/record.py")


def _business(lines: int, extra: str) -> str:
    body = "".join(f"    row_{n} = {n}\n" for n in range(lines - 2))
    return f"def run_payroll(rows):\n{body}    return rows\n\n\n{extra}"


def test_a_business_file_counts_only_the_lines_of_its_mechanism(
    tmp_path: Path,
) -> None:
    audit = "def write_audit(db):\n" + "    db.flush()\n" * 9
    source = _business(1000, audit)
    root = _app(tmp_path, **{"app/payroll.py": source})

    job = _job(root, "Audit")

    assert (job.files, job.lines, job.places) == (1, 10, 0)
    assert checks.old_lines(App(root, RULES), RULES) == 10


def test_using_the_apps_own_mechanism_is_counted_as_places_not_lines(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/audit.py": "def write_audit(db, what): ...\n",
            "app/payroll.py": "from app.audit import write_audit\n"
            "def pay(db):\n"
            "    write_audit(db, 'paid')\n"
            "    write_audit(db, 'sent')\n",
        },
    )

    job = _job(root, "Audit")

    assert job.paths == ("app/audit.py",)
    assert job.callers == (("app/payroll.py", 2),)
    assert not job.moved


def test_a_table_and_the_function_that_writes_it_count_and_a_reader_is_a_place(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/models.py": "class Payslip:\n    __tablename__ = 'payslips'\n\n\n"
            "class AuditLog:\n    __tablename__ = 'audit_log'\n",
            "app/pay.py": "from app.models import AuditLog, Payslip\n"
            "def keep(db):\n"
            "    db.add(AuditLog())\n"
            "def slips(db):\n"
            "    return db.query(Payslip), db.query(AuditLog)\n",
        },
    )

    job = _job(root, "Audit")

    assert job.lines == 4  # the table's two lines and the writer's two
    assert job.callers == (("app/pay.py", 1),)


@pytest.mark.parametrize(
    "body",
    [
        "def create(db):\n    total = db.scalar(q) or 0\n"
        "    return Row(number=f'FAMR-{int(total) + 1:06d}')\n",
        "def create(db):\n    last = db.scalar(q)\n    seq = int(last[-4:]) + 1\n"
        "    return Row(number=f'GRV-{seq:04d}')\n",
        "def create(db):\n    count = db.scalar(q) or 0\n"
        "    return 'ADV-' + str(count + 1).zfill(5)\n",
        "class Importer:\n    def create(self, row):\n"
        "        self.counter += 1\n        return f'CUST{self.counter:05d}'\n",
        "def serials(top, many):\n"
        "    return [f'S-{n:04d}' for n in range(top + 1, top + many)]\n",
    ],
    ids=["count", "highest", "zfill", "counter", "range"],
)
def test_a_number_worked_out_by_hand_counts(tmp_path: Path, body: str) -> None:
    root = _app(
        tmp_path,
        **{
            "app/business.py": body,
            "app/routes.py": "from app.business import create\n"
            "def f(db):\n    return create(db)\n",
        },
    )

    job = _job(root, "Numbering")

    assert job.paths == ("app/business.py",)
    assert job.callers == ()


def test_adding_one_or_padding_alone_is_not_making_a_number(tmp_path: Path) -> None:
    root = _app(
        tmp_path,
        **{
            "app/pages.py": "def f(page):\n    return page + 1\n",
            "app/clock.py": "def f(t):\n    return f'{t.hour:02d}:{t.minute:02d}'\n",
            "app/months.py": "def f(year, mon):\n"
            "    return f'{year}-{mon + 1:02d}-01'\n",
            "app/rows.py": "def f(rows):\n"
            "    return [f'row {i + 1}' for i in range(len(rows))]\n",
        },
    )

    assert _job(root, "Numbering").paths == ()


# ── numbers ──────────────────────────────────────────────────────────────────

PLANTS = json.loads(
    (Path(__file__).parent / "data" / "numbering_plants.json").read_text("utf-8")
)


def _numbers(root: Path, columns: list | None = None) -> dict[str, int]:
    app = App(root, RULES)
    if columns is not None:
        app.cache["columns"] = columns
    return {f"{f.rule}:{f.subject}": f.count for f in checks.numbering(app, RULES)}


@pytest.mark.parametrize("plant", PLANTS, ids=[p["name"] for p in PLANTS])
def test_a_planted_way_of_making_a_number_is_on_the_help_list(
    tmp_path: Path, plant: dict
) -> None:
    app = App(_app(tmp_path, **{plant["file"]: plant["source"]}), RULES)
    signs, unreadable = numbers.read(app, RULES["numbers"])
    assert signs or unreadable


@pytest.mark.parametrize(
    "source",
    [
        "def when(d):\n    return d.strftime('%Y-%m-%d %H:%M')\n",
        "def pages(page):\n    return page + 1\n",
        "def tally(rows):\n    count = 0\n    for r in rows:\n        count += 1\n",
        "def pay(v):\n    return f'{v:,.2f} {v:.0f}'\n",
        "def add(db):\n    return Row(id=uuid4(), created_at=datetime.now())\n",
        '"""Numbers look like X-000001, from nextval( )."""\n',
    ],
)
def test_ordinary_code_shows_no_sign(tmp_path: Path, source: str) -> None:
    app = App(_app(tmp_path, **{"app/b.py": source}), RULES)
    assert numbers.read(app, RULES["numbers"]) == ((), ())


def _column(name: str, **facts) -> dict:
    schema, table, column = name.split(".")
    return {
        "schema": schema,
        "table": table,
        "name": column,
        "type": "varchar",
        "foreign_key": False,
        "unique": False,
        "sequenced": False,
        "set_by_trigger": False,
    } | facts


INVOICE = "ar.invoice.invoice_number"
COLUMNS = [
    _column(INVOICE, unique=True),
    _column("ar.invoice.currency_code", foreign_key=True),
    _column("ar.invoice.note"),
    _column("ar.invoice.created_at", type="timestamptz"),
]
SERIES = "class Codes:\n    SALE = 'SALES_INVOICE'\n"
POINTER = "series_codes = 'app/series.py::Codes'\n"
ANSWER = f"[[column]]\nname = '{INVOICE}'\n"
BY_SERIES = ANSWER + "series = 'SALES_INVOICE'\n"
OUTSIDE = ANSWER + "source = 'typed'\nreason = 'the supplier prints it'\n"


@pytest.mark.parametrize(
    ("answer", "found"),
    [
        ("", {f"column:{INVOICE}": 1}),
        (POINTER + BY_SERIES, {}),
        (OUTSIDE, {}),
        # Text that is somewhere in the source is not a declared series.
        (BY_SERIES, {f"series-unknown:{INVOICE}": 1}),
        (
            POINTER + ANSWER + "series = 'invoice'\n",
            {f"series-unknown:{INVOICE}": 1},
        ),
        (
            POINTER + BY_SERIES + "[[column]]\nname = 'ar.gone.number'\n"
            "series = 'SALES_INVOICE'\n",
            {"declaration-stale:ar.gone.number": 1},
        ),
        # A column filled by several series names them all.
        (POINTER + ANSWER + "series = ['SALES_INVOICE']\n", {}),
        (
            POINTER + ANSWER + "series = ['SALES_INVOICE', 'credit']\n",
            {f"series-unknown:{INVOICE}": 1},
        ),
    ],
)
def test_a_column_holding_a_number_is_answered_for(
    tmp_path: Path, answer: str, found: dict
) -> None:
    files = {"app/series.py": SERIES, "app-numbers.toml": answer}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == found


@pytest.mark.parametrize(
    "maker",
    [
        "def make(n):\n    return Invoice(invoice_number=f'INV-{n + 1:06d}')\n",
        "def make(row, n):\n    row.invoice_number = f'INV-{n:06d}'\n",
    ],
)
def test_a_column_said_to_come_from_outside_may_not_be_made(
    tmp_path: Path, maker: str
) -> None:
    model = "class Invoice(Base):\n    __tablename__ = 'invoice'\n"
    files = {"app/b.py": maker, "app/m.py": model, "app-numbers.toml": OUTSIDE}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == {f"made-value:{INVOICE}": 1}


_ROWS = "class Invoice(Base):\n    __tablename__ = 'invoice'\n" + (
    "class Note(Base):\n    __tablename__ = 'note'\n"
)


@pytest.mark.parametrize(
    "code",
    [
        # A record's fields, after a clock or random value made its key.
        "def f(db):\n    bill = Invoice(id=uuid4())\n"
        "    audit(record_id=str(bill.id), "
        "new={'invoice_number': bill.invoice_number})\n",
        # What a query for a date returns.
        "def f(db):\n    found = db.first(q(date.today()))\n"
        "    return Price(invoice_number=found.invoice_number)\n",
        # A random key beside a number that was handed in.
        "def up(c, given):\n    c.execute(text('INSERT INTO ar.invoice (id, "
        "invoice_number) VALUES (gen_random_uuid(), :invoice_number)'), "
        "{'invoice_number': given})\n",
        'def up(op, given):\n    op.execute(f"DO $$ DECLARE v uuid := '
        "gen_random_uuid(); INSERT INTO ar.invoice (id, invoice_number) "
        "VALUES (v, '{given}');\")\n",
        # A number written to another table's row.
        "def f(n):\n    invoice_number = f'N-{n:06d}'\n"
        "    return Note(invoice_number=invoice_number)\n",
        "def f(db):\n    invoice_number = issue(db, date.today())\n"
        "    return Note(invoice_number=invoice_number[:30])\n",
        # A choice made on what a query for a date returns.
        "def f(db, row):\n    late = db.first(q(date.today()))\n"
        "    row.invoice_number = 'A' if late else 'B'\n",
        # A list of values without a FROM; one that is more than another column.
        "def up(c):\n    c.execute('INSERT INTO ar.invoice (id, invoice_number) '\n"
        "        'SELECT gen_random_uuid(), :given WHERE NOT EXISTS (SELECT 1 '\n"
        "        'FROM ar.invoice)')\n",
        "def up(c):\n    c.execute('INSERT INTO ar.invoice (line, invoice_number) '\n"
        "        'SELECT count(*) + 1, :given FROM ar.invoice')\n",
    ],
    ids=[
        "record",
        "query",
        "insert",
        "declared",
        "other-row",
        "other-slice",
        "choice",
        "no-from",
        "other-column",
    ],
)
def test_a_value_is_matched_to_where_it_is_written(tmp_path: Path, code: str) -> None:
    files = {"app/b.py": code, "app/m.py": _ROWS, "app-numbers.toml": OUTSIDE}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == {}


@pytest.mark.parametrize(
    "code",
    [
        "def up(c):\n    c.execute('INSERT INTO ar.invoice (id, invoice_number) '\n"
        "        'VALUES (1, md5(random()::text))')\n",
        # The values cannot be lined up with the columns: still reported.
        "def up(c):\n    c.execute('INSERT INTO ar.invoice (id, invoice_number) '\n"
        "        'SELECT gen_random_uuid()')\n",
        # The table cannot be told: still reported.
        "def f(db):\n    invoice_number = f'N-{uuid4().hex}'\n"
        "    save(invoice_number)\n",
        # Highest + 1 in SQL, as it stands and by way of a variable.
        "def up(c):\n    c.execute('INSERT INTO ar.invoice (id, invoice_number) '\n"
        "        'SELECT 1, max(invoice_number::int) + 1 FROM ar.invoice')\n",
        "def up(c):\n    c.execute('DO $$ DECLARE v int; BEGIN '\n"
        "        'SELECT max(invoice_number::int) + 1 INTO v FROM ar.invoice; '\n"
        "        'INSERT INTO ar.invoice (id, invoice_number) VALUES (1, v); '\n"
        "        'END $$')\n",
        "def up(c):\n    c.execute('DO $$ DECLARE code text; BEGIN '\n"
        "        'code := md5(random()::text); '\n"
        "        'INSERT INTO ar.invoice (id, invoice_number) VALUES (1, code); '\n"
        "        'END $$')\n",
        "def f():\n    when = datetime.now()\n"
        "    return Invoice(invoice_number=when.strftime('%H%M%S'))\n",
    ],
    ids=[
        "sql-value",
        "unaligned",
        "unknown-table",
        "sql-highest",
        "sql-variable",
        "sql-set",
        "clock-method",
    ],
)
def test_a_made_value_is_still_reported(tmp_path: Path, code: str) -> None:
    files = {"app/b.py": code, "app/m.py": _ROWS, "app-numbers.toml": OUTSIDE}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == {f"made-value:{INVOICE}": 1}


_SERIAL = "inv.unit.serial_number"
_UNITS = "class Unit:\n    __tablename__ = 'unit'\n"
_BY_HAND = (
    "def generate_receipt_serial_numbers(db, base, count):\n"
    "    top = max(int(s) for s in db.scalars(select(Unit.serial_number)))\n"
    "    return [f'{base}-{n:04d}' for n in range(top + 1, top + count + 1)]\n"
)
_TICKET = "ops.ticket.ticket_number"
_KEY = (
    "[[column]]\nname = 'inv.unit.serial_number'\n"
    "source = 'technical-key'\nreason = 'as entered'\n"
)


def test_a_maker_named_for_the_column_is_not_believed(tmp_path: Path) -> None:
    """The value leaves by return and is written elsewhere; the name tells."""
    files = {
        "app/web.py": "from app.m import Unit\n" + _BY_HAND,
        "app/m.py": _UNITS,
        "app-numbers.toml": _KEY,
    }
    assert _numbers(_app(tmp_path, **files), [_column(_SERIAL)]) == {
        f"made-value:{_SERIAL}": 1
    }


def test_a_whole_number_counter_is_not_a_technical_key(tmp_path: Path) -> None:
    code = (
        "from app.m import Ticket\n"
        "def next_ticket_number(db):\n"
        "    return (db.scalar(select(func.max(Ticket.ticket_number))) or 0) + 1\n"
        "def add(db):\n"
        "    db.add(Ticket(ticket_number=next_ticket_number(db)))\n"
    )
    files = {
        "app/b.py": code,
        "app/m.py": "class Ticket(Base):\n    __tablename__ = 'ticket'\n",
        "app-numbers.toml": _KEY.replace("inv.unit.serial_number", _TICKET),
    }
    assert _numbers(_app(tmp_path, **files), [_column(_TICKET, type="int4")]) == {
        f"made-value:{_TICKET}": 1
    }


def test_a_maker_in_a_file_without_the_table_is_another_matter(
    tmp_path: Path,
) -> None:
    files = {"app/b.py": _BY_HAND.replace("Unit.serial_number", "Box.id")}
    files.update({"app/m.py": _UNITS, "app-numbers.toml": _KEY})
    assert _numbers(_app(tmp_path, **files), [_column(_SERIAL)]) == {}


_TICKETS = "class Ticket(Base):\n    __tablename__ = 'ticket'\n"


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ("    top = db.scalar(q)\n    add(ticket_number=(top or 0) + 1)\n", True),
        ("    last = db.scalar(q)\n    add(ticket_number=last.ticket_number + 1)\n", 1),
        (
            "    n = db.scalar(func.max(Ticket.ticket_number)) + 1\n"
            "    db.add(Ticket(ticket_number=n))\n",
            True,
        ),
        ("    rows = db.scalars(q)\n    add(ticket_number=len(rows) + 1)\n", True),
        ("    n = 0\n    n = db.scalar(q) or n\n    add(ticket_number=n + 1)\n", True),
        (
            "    number = 1\n    while db.scalar(taken(number)):\n"
            "        number += 1\n    add(ticket_number=number)\n",
            True,
        ),
        ("    row.ticket_number += 1\n", True),
        (
            "    for i in range(db.scalar(q), 9):\n        add(ticket_number=i + 1)\n",
            True,
        ),
        # The place in a loop or in the list being made is no highest one.
        ("    for i, x in enumerate(rows):\n        add(ticket_number=i + 1)\n", False),
        ("    for i in range(9):\n        add(ticket_number=i + 1)\n", False),
        (
            "    number = 0\n    for x in rows:\n        number += 1\n"
            "        add(ticket_number=number)\n",
            False,
        ),
        (
            "    out = []\n    for x in rows:\n"
            "        out.append(Ticket(ticket_number=len(out) + 1))\n",
            False,
        ),
    ],
    ids=[
        "highest",
        "last-row",
        "before",
        "count",
        "either",
        "until-free",
        "kept",
        "range-from-highest",
        "enumerate",
        "range",
        "counter",
        "list",
    ],
)
def test_one_more_than_the_highest_is_no_technical_key(
    tmp_path: Path, body: str, found: object
) -> None:
    add = "from functools import partial\nadd = partial(Ticket)\n"
    code = "from app.m import Ticket\n" + add + "def f(db, q, rows, row):\n" + body
    files = {
        "app/b.py": code,
        "app/m.py": _TICKETS,
        "app-numbers.toml": _KEY.replace("inv.unit.serial_number", _TICKET),
    }
    columns = [_column(_TICKET, type="int4")]
    expected = {f"made-value:{_TICKET}": 1} if found else {}
    assert _numbers(_app(tmp_path, **files), columns) == expected


_VERSION = "ops.policy_version.version_number"
_WITHIN = {
    "type": "int4",
    "refers": [["tenants", ["tenant_id"]], ["policy", ["tenant_id", "policy_id"]]],
    "unique_beside": [[["policy_id", True]]],
}
_NEXT_VERSION = (
    "from app.m import PolicyVersion\n"
    "def next_version_number(db, policy):\n"
    "    return (db.scalar(select(func.max(PolicyVersion.version_number))) or 0) + 1\n"
    "def add(db, last, policy):\n"
    "    db.add(PolicyVersion(version_number=last.version_number + 1))\n"
)
_PER_CUSTOMER = {
    "refers": [["customer", ["customer_id"]]],
    "unique_beside": [[["customer_id", True]]],
}
_POLICIES = "class PolicyVersion(Base):\n    __tablename__ = 'policy_version'\n"
_NO_RULE = "no unique rule over its parent and itself"


@pytest.mark.parametrize(
    ("column", "facts", "code", "why"),
    [
        (_VERSION, {}, "", ""),
        (
            _VERSION,
            {"unique_beside": [[["tenant_id", True], ["policy_id", True]]]},
            "",
            "",
        ),
        # A document counter that calls itself a version.
        (
            "ar.invoice.invoice_number",
            _PER_CUSTOMER,
            "",
            "not named for what is counted within a parent",
        ),
        (_VERSION, {"unique_beside": None}, "", _NO_RULE),
        (_VERSION, {"unique_beside": [[]]}, "", _NO_RULE),
        (
            _VERSION,
            {"unique_beside": [[["policy_id", True], ["kind", True]]]},
            "",
            _NO_RULE,
        ),
        # An empty parent is not held to the rule.
        (_VERSION, {"unique_beside": [[["policy_id", False]]]}, "", _NO_RULE),
        (_VERSION, {"refers": None}, "", _NO_RULE),
        # A tenant or organisation alone is no parent, whatever it is called.
        (_VERSION, {"unique_beside": [[["tenant_id", True]]]}, "", _NO_RULE),
        (
            _VERSION,
            {
                "refers": [["organization", ["owner_id"]]],
                "unique_beside": [[["owner_id", True]]],
            },
            "",
            _NO_RULE,
        ),
        (
            _VERSION,
            {"sequenced": True},
            "",
            "not a whole number counted within a parent",
        ),
        (
            _VERSION,
            {"type": "varchar"},
            "",
            "not a whole number counted within a parent",
        ),
        # Quoted as a document's number.
        (_VERSION, {}, "def t(v):\n    return f'POL-{v.version_number}'\n", "made"),
        (_VERSION, {}, "def t(v):\n    return f'{v.version_number:06d}'\n", "made"),
        (_VERSION, {}, "def t(v):\n    return 'POL-%s' % v.version_number\n", "made"),
        (_VERSION, {}, "def t(v):\n    return f'version {v.version_number}'\n", ""),
        (
            _VERSION,
            {},
            "def t(db):\n    next_number = db.scalar("
            "func.max(PolicyVersion.version_number)) + 1\n"
            "    db.add(PolicyVersion(version_number=next_number))\n",
            "",
        ),
        # Made by chance, it was not counted.
        (
            _VERSION,
            {},
            "def t(v):\n    v.version_number = random.randint(1, 9)\n",
            "made",
        ),
    ],
)
def test_a_version_is_proven_by_the_database(
    tmp_path: Path, column: str, facts: dict, code: str, why: str
) -> None:
    files = {
        "app/b.py": _NEXT_VERSION + code,
        "app/m.py": _POLICIES,
        "app/series.py": SERIES,
        "app-numbers.toml": POINTER + f"[[column]]\nname = '{column}'\n"
        "source = 'version-of-parent'\nreason = 'each change is a new one'\n",
    }
    app = App(_app(tmp_path, **files), RULES)
    app.cache["columns"] = [_column(column, **(_WITHIN | facts))]
    found = [
        "made" if f.rule == "made-value" else f.detail
        for f in checks.numbering(app, RULES)
    ]
    assert found == ([why] if why else [])


_BILL = (
    "class Invoice(Base):\n    __tablename__ = 'invoice'\n"
    "    invoice_number: Mapped[int] = mapped_column(Integer)\n"
)
_ADD_BILL = (
    "from app.m import Invoice\n"
    "def add(db, customer):\n"
    "    top = db.scalar(select(func.max(Invoice.invoice_number))) or 0\n"
    "    db.add(Invoice(customer_id=customer.id, invoice_number=top + 1))\n"
)


@pytest.mark.parametrize(
    "beside",
    [
        {},
        {
            "app/x.py": "@router.get('/invoices')\n"
            "def f(db):\n    return db.scalars(select(Invoice)).all()\n"
        },
        {"app/x.py": "def f(row):\n    return jsonable_encoder(row)\n"},
        {"app/x.py": "def f(row):\n    return dict(row.__dict__)\n"},
        {
            "app/x.py": "def f(row):\n    return "
            "{c.name: getattr(row, c.name) for c in Invoice.__table__.columns}\n"
        },
        {
            "app/x.py": "def f(db):\n"
            "    return db.execute(text('SELECT * FROM invoice'))\n"
        },
        {
            "templates/a.html": "{% for c in columns %}{{ row[c] }}{% endfor %}\n",
        },
        {
            "app/x.py": "from app.m import Invoice\ndef f(db):\n"
            "    last = db.scalar(select(func.max(Invoice.invoice_number)))\n"
            "    return f'the last number was {last}'\n"
        },
        {
            "app/m.py": _BILL
            + "    def to_dict(self):\n        return {'no': self.invoice_number}\n"
        },
        {
            "app/m.py": _BILL + "    @property\n    def title(self):\n"
            "        return f'Invoice {self.invoice_number}'\n"
        },
    ],
    ids=[
        "nowhere",
        "rows",
        "encoder",
        "dict",
        "columns",
        "select-all",
        "page",
        "highest",
        "to-dict",
        "property",
    ],
)
def test_a_document_number_is_no_version_however_it_goes_out(
    tmp_path: Path, beside: dict
) -> None:
    """Counted per customer, with no series and nowhere named where it is shown."""
    files = {
        "app/b.py": _ADD_BILL,
        "app/m.py": _BILL,
        "app-numbers.toml": f"[[column]]\nname = '{INVOICE}'\n"
        "source = 'version-of-parent'\nreason = 'each customer has its own'\n",
        **beside,
    }
    columns = [_column(INVOICE, type="int4", **_PER_CUSTOMER)]
    assert _numbers(_app(tmp_path, **files), columns) == {
        f"version-unproven:{INVOICE}": 1
    }


_PERIOD = "gl.period.period_number"


@pytest.mark.parametrize(
    ("file", "source", "found"),
    [
        # Two figures hold a place in the year.
        (
            "app/x.py",
            "def f(p):\n    return f'{p.year}/P{p.period_number:02d}'\n",
            False,
        ),
        ("app/x.py", "def f(p):\n    return str(p.period_number).zfill(2)\n", False),
        ("app/x.py", "def f(p):\n    return 'P%02d' % p.period_number\n", False),
        # A document's number, with a letter in front of its zeros.
        ("app/x.py", "def f(p):\n    return f'P{p.period_number:06d}'\n", True),
        ("app/x.py", "def f(p):\n    return f'P{p.period_number:0>4}'\n", True),
        ("app/x.py", "def f(p):\n    return 'P%06d' % p.period_number\n", True),
        ("app/x.py", "def f(p):\n    return 'P{:05d}'.format(p.period_number)\n", True),
        ("app/x.py", "def f(p):\n    return 'P' + str(p.period_number).zfill(5)\n", 1),
        ("app/x.py", "def f(p, w):\n    return f'P{p.period_number:0{w}d}'\n", True),
        ("app/x.py", "def f(p):\n    return f'DEP-{p.period_number:02d}'\n", True),
        ("templates/a.html", "P{{ '%05d' % p.period_number }}\n", True),
        ("templates/a.html", "P{{ '%05d'|format(p.period_number) }}\n", True),
        ("static/a.js", "'P' + String(p.period_number).padStart(6, '0')\n", True),
        ("static/a.js", "'P' + String(p.period_number).padStart(2, '0')\n", False),
    ],
)
def test_two_figures_are_a_place_and_more_are_a_document_number(
    tmp_path: Path, file: str, source: str, found: object
) -> None:
    files = {
        file: source,
        "app/m.py": "class Period(Base):\n    __tablename__ = 'period'\n",
        "app-numbers.toml": f"[[column]]\nname = '{_PERIOD}'\n"
        "source = 'version-of-parent'\nreason = 'place in the year'\n",
    }
    column = _column(
        _PERIOD,
        type="int4",
        refers=[["year", ["year_id"]]],
        unique_beside=[[["year_id", True]]],
    )
    expected = {f"made-value:{_PERIOD}": 1} if found else {}
    assert _numbers(_app(tmp_path, **files), [column]) == expected


@pytest.mark.parametrize(
    ("column", "body", "found"),
    [
        ("version_number", "    row.version_number += 1\n", False),
        ("version_number", "    row.version_number = row.version_number + 1\n", False),
        (
            "version_number",
            "    row.version_number = (row.version_number or 0) + 1\n",
            False,
        ),
        # The highest there is, or another row's, and one.
        (
            "version_number",
            "    db.add(Doc(version_number=last.version_number + 1))\n",
            1,
        ),
        ("version_number", "    row.version_number = last.version_number + 1\n", True),
        (
            "version_number",
            "    row.version_number = db.scalar(func.max(Doc.version_number)) + 1\n",
            True,
        ),
        # A kept counter is no version, whatever it is called.
        ("doc_number", "    row.doc_number += 1\n", True),
        (
            "version_number",
            "    row.version_number += 1\n"
            "    row.title = f'INV-{row.version_number}'\n",
            True,
        ),
        (
            "version_number",
            "    row.version_number += 1\n"
            "    db.add(Invoice(invoice_number=str(row.version_number)))\n",
            True,
        ),
    ],
    ids=[
        "raised",
        "written-back",
        "or-none",
        "new-row",
        "other-row",
        "highest",
        "counter",
        "quoted",
        "given-to-a-document",
    ],
)
def test_a_rows_own_version_is_not_the_highest(
    tmp_path: Path, column: str, body: str, found: object
) -> None:
    name = f"crm.doc.{column}"
    files = {
        "app/b.py": "from app.m import Doc\ndef f(db, row, last):\n" + body,
        "app/m.py": "class Doc(Base):\n    __tablename__ = 'doc'\n",
        "app-numbers.toml": _KEY.replace("inv.unit.serial_number", name),
    }
    expected = {f"made-value:{name}": 1} if found else {}
    columns = [_column(name, type="int4")]
    assert _numbers(_app(tmp_path, **files), columns) == expected


def test_a_version_quoted_on_a_page_is_a_document_number(tmp_path: Path) -> None:
    files = {
        "app/m.py": _POLICIES,
        "templates/a.html": "<b>POL-{{ row.version_number }}</b>\n",
        "app-numbers.toml": f"[[column]]\nname = '{_VERSION}'\n"
        "source = 'version-of-parent'\nreason = 'each change is a new one'\n",
    }
    found = _numbers(_app(tmp_path, **files), [_column(_VERSION, **_WITHIN)])
    assert found == {f"made-value:{_VERSION}": 1}


@pytest.mark.parametrize(
    ("code", "found"),
    [
        (
            "def bill(db, n):\n"
            "    db.add(Invoice(invoice_number=f'INV-{n + 1:06d}'))\n",
            True,
        ),
        ("def bill(row, n):\n    row.invoice_number = f'INV-{n + 1:06d}'\n", True),
        # Issued by the series, which is asked with a date.
        (
            "def bill(db):\n"
            "    db.add(Invoice(invoice_number=issue(db, date.today())))\n",
            False,
        ),
        ("def bill(row):\n    row.invoice_number = 'INV-' + str(uuid4())\n", True),
        (
            "def bill(row):\n    key = uuid4().hex\n"
            "    row.invoice_number = f'INV-{key[:8]}'\n",
            True,
        ),
    ],
    ids=["row", "attribute", "issued", "random", "random-before"],
)
def test_a_column_of_a_series_is_not_filled_by_hand_beside_it(
    tmp_path: Path, code: str, found: bool
) -> None:
    files = {
        "app/b.py": code,
        "app/m.py": _ROWS,
        "app/series.py": SERIES,
        "app-numbers.toml": POINTER + BY_SERIES,
    }
    expected = {f"made-value:{INVOICE}": 1} if found else {}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == expected


_NOTE = "ar.note.invoice_number"
_FILL = "def f(row, n):\n    row.invoice_number = f'N-{n + 1:06d}'\n"


@pytest.mark.parametrize(
    ("names", "reported"),
    [
        ("from app.m import Note\n", {_NOTE}),
        ("from app.m import Note as N\n", {_NOTE}),
        ("def g(db):\n    db.execute(text('UPDATE ar.note SET a = 1'))\n", {_NOTE}),
        ("def g(db):\n    return db.get(models.Invoice, 1)\n", {INVOICE}),
        ("from app.m import Invoice, Note\n", {INVOICE, _NOTE}),
        ("from app.m import Other\n", set()),
        # It names no table, so it may be writing to both.
        ("", {INVOICE, _NOTE}),
        ('"""Rows from note."""\n', {INVOICE, _NOTE}),
    ],
    ids=["import", "alias", "sql", "attribute", "both", "other", "none", "docstring"],
)
def test_a_line_without_its_table_counts_for_the_tables_its_file_names(
    tmp_path: Path, names: str, reported: set[str]
) -> None:
    files = {
        "app/b.py": names + _FILL,
        "app/m.py": _ROWS + "class Other(Base):\n    __tablename__ = 'other'\n",
        "app-numbers.toml": OUTSIDE + OUTSIDE.replace(INVOICE, _NOTE),
    }
    found = _numbers(_app(tmp_path, **files), [_column(INVOICE), _column(_NOTE)])
    assert found == {f"made-value:{name}": 1 for name in reported}


_COUNTED = "def export(out, rows):\n    invoice_number = 1\n    for row in rows:\n"


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ("        out.writerow([str(invoice_number), row])\n", {}),
        ("        out.add(Invoice(invoice_number=str(invoice_number)))\n", 1),
        (
            "        label = str(invoice_number)\n        row.invoice_number = label\n",
            1,
        ),
        ("        out.send({'invoice_number': invoice_number})\n", 1),
    ],
    ids=["report-line", "row", "attribute", "key"],
)
def test_a_counter_is_a_number_where_it_is_written(
    tmp_path: Path, body: str, found: object
) -> None:
    code = _COUNTED + body + "        invoice_number += 1\n"
    files = {"app/b.py": code, "app/m.py": _ROWS, "app-numbers.toml": OUTSIDE}
    expected = {f"made-value:{INVOICE}": 1} if found else {}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == expected


_DEMO = "# script-kind: demo-data\n"
_SEED = (
    "def main(db):\n    for i in range(3):\n"
    "        db.add(Invoice(invoice_number=f'D-{i + 1:04d}'))\n"
)


@pytest.mark.parametrize(
    ("path", "head", "answer", "found"),
    [
        ("scripts/seed.py", _DEMO, OUTSIDE, False),
        ("scripts/seed.py", "", OUTSIDE, True),
        # The application cannot call itself demo data.
        ("app/seed.py", _DEMO, OUTSIDE, True),
        # A column a series issues is issued by nobody else, demo or not.
        ("scripts/seed.py", _DEMO, POINTER + BY_SERIES, True),
    ],
    ids=["outside", "not-declared", "in-the-app", "issued"],
)
def test_demo_data_is_not_issuing_except_where_a_series_issues(
    tmp_path: Path, path: str, head: str, answer: str, found: bool
) -> None:
    files = {"app/m.py": _ROWS, "app-numbers.toml": answer, path: head + _SEED}
    files["app/series.py"] = SERIES
    expected = {f"made-value:{INVOICE}": 1} if found else {}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == expected


_RUNS = "import subprocess\ndef go():\n    subprocess.run(['python', '{}'])\n"


@pytest.mark.parametrize(
    ("beside", "believed"),
    [
        ({"app/r.py": "from scripts.seed import main\n"}, False),
        ({"app/r.py": "def go(db):\n    from scripts import seed\n"}, False),
        ({"app/r.py": "import seed\n"}, False),
        ({"app/r.py": _RUNS.format("scripts/seed.py")}, False),
        ({"app/jobs.py": "TASKS = {'a': 'scripts.seed'}\n"}, False),
        ({"scripts/load.py": "from .seed import main\nmain(db)\n"}, False),
        ({"scripts/load.sh": "python scripts/seed.py\n"}, False),
        ({"deploy/crontab": "0 3 * * * python scripts/seed.py\n"}, False),
        (
            {"docker-compose.yml": "a:\n  command: python scripts/seed.py\n"},
            False,
        ),
        # Called through another script that claims the same.
        (
            {
                "scripts/more.py": _DEMO + "from scripts.seed import main\n",
                "app/r.py": "from scripts.more import main\n",
            },
            False,
        ),
        ({"scripts/more.py": _DEMO + "from scripts.seed import main\n"}, True),
        ({"tests/test_a.py": "from scripts.seed import main\n"}, True),
        ({".github/workflows/ci.yml": "run: python scripts/seed.py\n"}, True),
        ({"app/r.py": '"""Not like scripts/seed.py."""\n'}, True),
        ({"app/r.py": "from app.seed import main\n"}, True),
    ],
    ids=[
        "imported",
        "imported-late",
        "search-path",
        "subprocess",
        "task-name",
        "script",
        "shell",
        "schedule",
        "compose",
        "through-another",
        "other-demo-data",
        "test",
        "check",
        "docstring",
        "namesake",
    ],
)
def test_a_script_that_something_runs_is_not_demo_data(
    tmp_path: Path, beside: dict, believed: bool
) -> None:
    files = {"scripts/seed.py": _DEMO + _SEED, "app/m.py": _ROWS, **beside}
    files["app-numbers.toml"] = OUTSIDE
    expected = {} if believed else {f"made-value:{INVOICE}": 1}
    assert _numbers(_app(tmp_path, **files), COLUMNS) == expected


@pytest.mark.parametrize(
    "answer",
    [
        "[[column]]\nname = 'a.b.number'\n",
        "[[column]]\nname = 'a.b.number'\nsource = 'typed'\n",
        "[[column]]\nname = 'a.b.number'\nsource = 'typed'\nreason = '  '\n",
        "[[column]]\nname = 'a.b.number'\nsorce = 'typed'\nseries = 'X'\n",
        "[[maker]]\nwhere = 'app/b.py'\n",
        "series_codes = 'app/main.py::NoSuch'\n",
        "[[column]\n",
    ],
)
def test_an_answer_without_its_facts_stops_the_check(
    tmp_path: Path, answer: str
) -> None:
    with pytest.raises(CheckFailed):
        _numbers(_app(tmp_path, **{"app-numbers.toml": answer}))


@pytest.mark.parametrize("name", ["scripts/load.py", "static/js/a.js"])
def test_a_file_that_cannot_be_read_is_a_difference(tmp_path: Path, name: str) -> None:
    root = _app(tmp_path)
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"def (\xff")
    assert _numbers(root) == {f"unreadable:{name}": 1}


@pytest.mark.parametrize(
    ("columns", "moved"),
    [(None, False), ([], True), (COLUMNS, False)],
    ids=["not read", "nothing to answer", "unanswered"],
)
def test_numbering_has_moved_only_when_the_columns_prove_it(
    tmp_path: Path, columns: list | None, moved: bool
) -> None:
    app = App(_app(tmp_path, **{"app/b.py": "import dotmac_numbering\n"}), RULES)
    if columns is not None:
        app.cache["columns"] = columns
    job = next(j for j in checks.jobs(app, RULES) if j.name == "Numbering")
    assert job.moved is moved


#: The reviewer's column forms, as the database they make: a bare or renamed
#: attribute, a Core table, an own type, a mixin and migration-only SQL all end
#: up as columns, whatever wrote them.
PLANTED_DDL = """
CREATE DOMAIN short_code AS varchar(20);
CREATE TABLE inv (id uuid PRIMARY KEY, invoice_number varchar UNIQUE,
  typed short_code UNIQUE, login text UNIQUE, customer_id varchar(20) UNIQUE,
  serial text, note text, total numeric, made_at timestamptz);
CREATE TABLE crn (id uuid PRIMARY KEY, org uuid, invoice_number text,
  label text, UNIQUE (org, label));
ALTER TABLE crn ADD COLUMN reference text;
CREATE SEQUENCE ticket_no;
CREATE TABLE ticket (seq_value integer DEFAULT nextval('ticket_no'),
  turn integer GENERATED ALWAYS AS IDENTITY, stamped text,
  invoice uuid REFERENCES inv(id));
CREATE TABLE step (id integer GENERATED ALWAYS AS IDENTITY, tenant_id uuid NOT NULL,
  inv_id uuid NOT NULL REFERENCES inv(id), loose_id uuid REFERENCES inv(id),
  version_number integer, retry_number integer, attempt_number integer,
  revision_number integer, UNIQUE (tenant_id, inv_id, version_number),
  UNIQUE (loose_id, retry_number), UNIQUE (tenant_id, attempt_number));
CREATE UNIQUE INDEX ON step (inv_id, revision_number) WHERE revision_number > 1;
CREATE FUNCTION stamp() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN NEW.stamped := 'T-1'; RETURN NEW; END $$;
CREATE TRIGGER stamp BEFORE INSERT ON ticket FOR EACH ROW EXECUTE FUNCTION stamp();
"""
PLANTED_COLUMNS = [
    "crn.invoice_number",
    "crn.label",
    "crn.reference",
    "inv.customer_id",
    "inv.invoice_number",
    "inv.login",
    "inv.serial",
    "inv.typed",
    "step.attempt_number",
    "step.id",
    "step.retry_number",
    "step.revision_number",
    "step.version_number",
    "ticket.seq_value",
    "ticket.stamped",
    "ticket.turn",
]


@pytest.mark.skipif(
    not os.environ.get("APP_CHECK_TEST_DATABASE_URL"),
    reason="needs a disposable PostgreSQL database",
)
def test_the_number_columns_of_a_real_database_are_found(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, text

    url = os.environ["APP_CHECK_TEST_DATABASE_URL"]
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS planted CASCADE"))
        conn.execute(text("CREATE SCHEMA planted"))
        conn.execute(text("SET LOCAL search_path = planted"))
        conn.exec_driver_sql(PLANTED_DDL)
    try:
        app = App(_app(tmp_path), RULES)
        app.cache["columns"] = database.columns(url)
        found = numbers.number_columns(app, RULES["numbers"]) or []
        assert [c[8:] for c in found if c.startswith("planted.")] == PLANTED_COLUMNS
        steps = {c["name"]: c for c in app.cache["columns"] if c["table"] == "step"}
        proven = {
            name
            for name, column in steps.items()
            if not numbers._unproven(column, numbers._Rules(RULES["numbers"]))
        }
        # Not: a parent that may be empty, the tenant alone, a rule for some rows.
        assert proven == {"version_number"}
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA planted CASCADE"))
        engine.dispose()


_MAKERS_UNDER_INNOCENT_NAMES = {
    "count_in_a_chain": (
        "def sync(db, Order):\n"
        "    found = db.query(func.max(Order.id)).filter(Order.open).scalar()\n"
        "    spare = int(found or 0)\n"
        "    return spare + 1\n"
    ),
    "count_plus_one": (
        "def refresh_row(db, Invoice):\n"
        "    total = db.query(Invoice).count()\n"
        "    return total + 1\n"
    ),
    "max_plus_one": (
        "def tidy_up(db, Invoice):\n"
        "    last = db.scalar(select(func.max(Invoice.id)))\n"
        "    return (last or 0) + 1\n"
    ),
    "max_plus_one_in_sql": (
        "def load_report(db):\n"
        "    return db.execute(\n"
        "        text('SELECT COALESCE(MAX(invoice_no), 0) + 1 FROM invoices')\n"
        "    ).scalar()\n"
    ),
    "counter_table": (
        "def prepare(db, row):\n"
        "    value = row.next_value\n"
        "    row.next_value = value + 1\n"
        "    return value\n"
    ),
    "counter_update": (
        "def touch(db, Counter):\n"
        "    db.execute(update(Counter).values(next_value=Counter.next_value + 1))\n"
    ),
    "f_string_number": (
        "def describe(row):\n    return f'INV-{row.year}-{row.id:05d}'\n"
    ),
}


@pytest.mark.parametrize(
    "source",
    _MAKERS_UNDER_INNOCENT_NAMES.values(),
    ids=list(_MAKERS_UNDER_INNOCENT_NAMES),
)
def test_a_number_is_told_by_what_the_code_does(tmp_path: Path, source: str) -> None:
    job = _job(_app(tmp_path, **{"app/helpers.py": source}), "Numbering")
    assert job.paths == ("app/helpers.py",)
    assert job.lines == len(source.splitlines())


_NO_NUMBERS = (
    "def save(db, Version):\n"
    "    last = db.scalar(select(func.max(Version.version)))\n"
    "    return (last or 0) + 1\n",
    "def page(query, size):\n    return query.count() // size + 1\n",
    "def add(db, Item):\n"
    "    top = db.scalar(select(func.max(Item.sort_order)))\n"
    "    return (top or 0) + 1\n",
    "def room(db, Port, limit):\n"
    "    used = int(db.scalar(select(func.count(Port.id))) or 0)\n"
    "    return used + 1 > limit\n",
    "def tally(accounts):\n"
    "    stats = {'seen': len(accounts.all()), 'paid': 0}\n"
    "    stats['paid'] = int(stats['paid']) + 1\n",
    "def show(db, Run, meta):\n"
    "    total = db.scalar(select(func.count(Run.id)))\n"
    "    shown = meta(total)\n"
    "    return shown.page + 1\n",
    "def seen(row):\n    row.retry_count += 1\n",
    "def day(at):\n    return f'at {at.hour:02d}:{at.minute:02d}'\n",
)


@pytest.mark.parametrize("source", _NO_NUMBERS)
def test_counting_that_is_no_number_is_left_alone(tmp_path: Path, source: str) -> None:
    assert _job(_app(tmp_path, **{"app/helpers.py": source}), "Numbering").paths == ()


_ASKS = (
    "import tomllib\nfrom pathlib import Path\n"
    "from dotmac_numbering import NumberSeries, ensure_series\n\n\n"
)
_ONLY_ASKS = {
    "list_of_columns": (
        "def series_columns():\n"
        "    declared = Path(__file__).parent / 'app-numbers.toml'\n"
        "    entries = tomllib.loads(declared.read_text())['column']\n"
        "    return frozenset(e['name'] for e in entries if e.get('series'))\n"
    ),
    "hold_the_series": (
        "def hold_lot_numbering(db, scope):\n"
        "    ensure_series(db, scope=scope)\n"
        "    db.execute(select(NumberSeries.series_code).with_for_update())\n"
    ),
}


@pytest.mark.parametrize("body", _ONLY_ASKS.values(), ids=list(_ONLY_ASKS))
def test_a_function_that_only_asks_is_no_number_maker(
    tmp_path: Path, body: str
) -> None:
    root = _app(tmp_path, **{"app/helpers.py": _ASKS + body})
    assert _job(root, "Numbering").paths == ()


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n    store(db)\n",
        ),
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n    db.add(scope)\n",
        ),
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n    scope.number = make()\n",
        ),
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n    return 'LOT-' + scope\n",
        ),
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n    return own_number(db)\n",
        ),
        (
            "    ensure_series(db, scope=scope)\n",
            "    ensure_series(db, scope=scope)\n"
            "    db.execute(text('UPDATE lots SET n = 1'))\n",
        ),
        ("    ensure_series(db, scope=scope)\n", "    pass\n"),
    ],
)
def test_a_named_function_that_does_more_is_still_reported(
    tmp_path: Path, old: str, new: str
) -> None:
    body = _ONLY_ASKS["hold_the_series"].replace(old, new)
    if new == "    pass\n":
        body = "def hold_lot_numbering(db, scope):\n    pass\n"
    root = _app(tmp_path, **{"app/helpers.py": _ASKS + body})
    assert _job(root, "Numbering").paths == ("app/helpers.py",)


def _numbering(tmp_path: Path, files: dict[str, str], *tables: str) -> checks.Job:
    """The Numbering job, with the migrated database's tables when given."""
    app = App(_app(tmp_path, **files), RULES)
    if tables:
        app.cache["columns"] = [
            {
                "schema": "public",
                "table": table,
                "name": "id",
                "type": "uuid",
                "foreign_key": False,
                "unique": True,
                "sequenced": False,
                "set_by_trigger": False,
                "unique_beside": None,
                "refers": None,
            }
            for table in tables
        ]
    return next(j for j in checks.jobs(app, RULES) if j.name == "Numbering")


@pytest.mark.parametrize(
    "source",
    [
        "def tidy(db, Invoice):\n    n = db.query(Invoice).count()\n"
        "    n += 1\n    return f'INV-{n}'\n",
        "def tidy(db):\n    n = db.scalar(text(\"SELECT nextval('s')\"))\n"
        "    return n\n",
        "def tidy(row):\n    row.value += 1\n    return f'INV-{row.value}'\n",
        "def tidy(r):\n    return f\"INV-{r.incr('i')}\"\n",
        "def tidy(db):\n    db.execute(text("
        "\"UPDATE invoice SET invoice_number = 'INV-' || id\"))\n",
    ],
    ids=["plus-equals", "nextval", "value-plus-equals", "incr", "sql-set"],
)
def test_a_number_moved_on_in_place_is_seen(tmp_path: Path, source: str) -> None:
    assert _numbering(tmp_path, {"app/helpers.py": source}).paths == ("app/helpers.py",)


_DOCUMENT_NUMBERS = (
    "from dotmac_numbering import allocate\n\n\n"
    "def next_number(db, series, key=None):\n"
    "    hold(db, series)\n"
    "    return allocate(db, series=series, idempotency_key=f'{series}:{key}').number\n"
    "\n\n"
    "def hold(db, series):\n"
    "    db.connection().execute(select(func.pg_advisory_xact_lock("
    "func.hashtext(f'n:{series}'))))\n"
)
_THROUGH = (
    "from app import document_numbers\n\n\n"
    "def next_invoice_number(db):\n"
    "    return document_numbers.next_number(db, 'invoice')\n\n\n"
    "class _Numbering:\n"
    "    def __init__(self, keep=None):\n"
    "        self._keep = keep\n\n"
    "    def allocate(self, db, series):\n"
    "        return self._keep or document_numbers.next_number(db, series)\n"
)


def test_asking_through_an_app_function_that_only_asks_is_asking(
    tmp_path: Path,
) -> None:
    files = {"app/document_numbers.py": _DOCUMENT_NUMBERS, "app/orders.py": _THROUGH}
    assert _numbering(tmp_path, files).paths == ()


def test_asking_through_a_function_that_also_makes_one_is_not_asking(
    tmp_path: Path,
) -> None:
    own = _DOCUMENT_NUMBERS.replace(
        "    hold(db, series)\n    return", "    store(db)\n    return"
    )
    files = {"app/document_numbers.py": own, "app/orders.py": _THROUGH}
    assert "app/orders.py" in _numbering(tmp_path, files).paths


def test_a_name_the_module_and_something_else_filled_is_not_asking(
    tmp_path: Path,
) -> None:
    source = (
        "from dotmac_numbering import issue_number\n\n\n"
        "def next_invoice_number(db, row):\n"
        "    got = issue_number(db)\n    got = row.own\n    return got\n"
    )
    assert _numbering(tmp_path, {"app/helpers.py": source}).paths


_CHART = (
    "def series_payload(buckets):\n"
    "    return [{'at': k, 'bytes': int(v)} for k, v in buckets.items()]\n"
)
_REVISION = (
    "def _next_policy_version_number(db, Version, policy):\n"
    "    latest = db.query(func.max(Version.version_number)).scalar() or 0\n"
    "    return int(latest) + 1\n"
)


def test_chart_series_and_revision_numbers_are_no_makers(tmp_path: Path) -> None:
    files = {"app/usage.py": _CHART, "app/intake.py": _REVISION}
    assert _numbering(tmp_path, files).paths == ()


@pytest.mark.parametrize(
    "source",
    [
        "def series_next(db, Invoice):\n"
        "    return f'INV-{db.query(Invoice).count() + 1}'\n",
        "def series_next():\n    return 'INV-' + uuid4().hex\n",
        "def next_order_line_number(db, Line):\n"
        "    return f'ORD-{db.query(Line).count() + 1}'\n",
        "def next_invoice_revision_number(db):\n    return 'INV-' + token_hex(4)\n",
    ],
    ids=["series-counted", "series-chance", "step-counted", "step-chance"],
)
def test_a_real_maker_under_those_names_is_caught(tmp_path: Path, source: str) -> None:
    assert _numbering(tmp_path, {"app/usage.py": source}).paths == ("app/usage.py",)


_TABLES = (
    "from sqlalchemy import Table\n\n"
    "OLD = Table('document_sequences', metadata)\n"
    "LIVE = Table('number_sequences', metadata)\n"
)


def test_a_table_the_database_dropped_does_not_count(tmp_path: Path) -> None:
    old = {"app/retired.py": _TABLES.split("LIVE")[0]}
    assert _numbering(tmp_path, old).paths == ("app/retired.py",)
    assert _numbering(tmp_path, old, "invoices").paths == ()


def test_a_maker_writing_to_a_table_that_exists_is_caught(tmp_path: Path) -> None:
    files = {
        "app/retired.py": _TABLES,
        "app/maker.py": "def tidy(db):\n    db.execute(text("
        "'UPDATE number_sequences SET next_value = next_value + 1'))\n",
    }
    job = _numbering(tmp_path, files, "number_sequences")
    assert job.paths == ("app/maker.py", "app/retired.py")


_RESTORE = (
    "def restore_counters(bind):\n"
    "    bind.execute(text('INSERT INTO document_sequences (next_value) VALUES (1)'))\n"
)


def test_code_only_migrations_use_is_a_migration(tmp_path: Path) -> None:
    files = {
        "app/number_series_migration.py": _RESTORE,
        "alembic/versions/r1.py": "from app.number_series_migration import "
        "restore_counters\n",
    }
    assert _numbering(tmp_path, files).paths == ()
    used = {**files, "app/jobs.py": "from app import number_series_migration\n"}
    assert "app/number_series_migration.py" in _numbering(tmp_path / "2", used).paths


@pytest.mark.parametrize(
    "source",
    [
        "def ref(batch_id):\n"
        "    return f\"ICB-{str(batch_id).split('-')[0].upper()}\"\n",
        "def ref(slip):\n"
        "    base = slip.number or f'SAL-{slip.slip_id.hex[:8].upper()}'\n"
        "    return f'{base}-1'\n",
        "def ref(payment_id):\n    return f'#RCP-{payment_id.hex[:8].upper()}'\n",
        "def ref(uisp_id, serial):\n" "    return serial or f'UISP-{uisp_id[:8]}'\n",
        "def ref(row):\n" "    short = str(row.id)[:8]\n" "    return 'ORD-' + short\n",
        "def ref(row):\n    return f'INV-{str(row.id)[-6:]}'\n",
        "def ref(row):\n    return f'INV-{str(row.id).split(\"-\")[-1]}'\n",
        "def ref(row):\n    return f'INV-{str(row.id).partition(\"-\")[0]}'\n",
        "def ref(row, year):\n    return f'INV-{year}-{str(row.id)[:8]}'\n",
        "def ref(db, row):\n"
        "    code = f'EMP-{row.id.hex[:8]}'\n"
        "    if not db.scalar(select(S).where(S.code == code)):\n"
        "        db.add(S(code=code))\n",
    ],
    ids=[
        "split",
        "fallback",
        "hash",
        "foreign",
        "held",
        "end",
        "last-part",
        "partition",
        "behind",
        "compared-then-stored",
    ],
)
def test_a_cut_row_id_behind_a_codes_letters_is_a_number(
    tmp_path: Path, source: str
) -> None:
    assert _numbering(tmp_path, {"app/refs.py": source}).paths == ("app/refs.py",)


@pytest.mark.parametrize(
    "source",
    [
        "def old(db, row):\n"
        "    for code in (f'EMP-{row.employee_id.hex[:8]}', f'EMP-{row.code}'):\n"
        "        if found := db.scalar(select(S).where(S.code == code)):\n"
        "            return found\n",
        "def old(db, row):\n"
        "    return db.query(S).filter(S.code.in_([f'EMP-{row.id.hex[:8]}']))\n",
        "def ref():\n    return f'TRF-{uuid.uuid4().hex[:12].upper()}'\n",
        "def ref():\n" "    new_id = uuid4().hex\n" "    return f'TRF-{new_id[:12]}'\n",
        "def ref(row):\n    return f'NODE-{row.root_node_id}'\n",
        "def ref(start):\n    return f'PSK-{start.isoformat()[:7]}'\n",
    ],
    ids=["looked-up", "in-list", "drawn", "drawn-held", "whole", "period"],
)
def test_a_cut_value_that_is_no_number_is_left_alone(
    tmp_path: Path, source: str
) -> None:
    assert _numbering(tmp_path, {"app/refs.py": source}).paths == ()


@pytest.mark.parametrize(
    "use",
    [
        "import app.fill\n\napp.fill.restore_counters(None)\n",
        "TASK = 'app.fill:restore_counters'\n",
        "TASK = 'app.fill.restore_counters'\n",
    ],
    ids=["import", "colon", "dotted"],
)
def test_code_the_app_reaches_by_name_is_no_migration(tmp_path: Path, use: str) -> None:
    files = {
        "app/fill.py": _RESTORE,
        "alembic/versions/r1.py": "from app.fill import restore_counters\n",
        "app/jobs.py": use,
    }
    assert "app/fill.py" in _numbering(tmp_path, files).paths


def test_code_a_project_script_runs_is_no_migration(tmp_path: Path) -> None:
    files = {
        "app/fill.py": _RESTORE,
        "alembic/versions/r1.py": "from app.fill import restore_counters\n",
        "pyproject.toml": CLEAN["pyproject.toml"]
        + '\n[project.scripts]\nfill = "app.fill:restore_counters"\n',
    }
    assert "app/fill.py" in _numbering(tmp_path, files).paths


def test_a_joined_code_is_not_harmless(tmp_path: Path) -> None:
    source = "def series_next(n):\n    return '-'.join(['INV', str(n)])\n"
    assert _numbering(tmp_path, {"app/usage.py": source}).paths == ("app/usage.py",)


@pytest.mark.parametrize(
    "put",
    [
        "room_name=f'OUTAGE-{scope}-{str(row.id)[:8]}'",
        "public_id=f'WO-{row.id.hex[:8]}'",
        "external_id=f'WO-{row.id.hex[:8]}'",
        "title=f'WO-{row.id.hex[:8]}'",
        "document_label=f'WO-{row.id.hex[:8]}'",
        "number_label=f'WO-{row.id.hex[:8]}'",
        "display_name=f'WO-{row.id.hex[:8]}'",
        "filename=f'WO-{row.id.hex[:8]}'",
        "data={'label': f'WO-{row.id.hex[:8]}'}",
    ],
)
def test_a_code_cut_from_an_id_counts_whatever_it_is_put_into(
    tmp_path: Path, put: str
) -> None:
    source = f"def made(link, row, scope):\n    link({put})\n"
    assert _numbering(tmp_path, {"app/refs.py": source}).paths == ("app/refs.py",)


@pytest.mark.parametrize(
    "source",
    [
        "def f(order):\n    raw = str(order.id)\n    short = raw[:8]\n"
        "    return f'Order {short}'\n",
        "def f(order):\n    return f'Order {str(order.id)[:32]}'\n",
        "def short(value):\n    return str(value)[:8]\n\n"
        "def f(order):\n    return f'Order {short(order.id)}'\n",
        "def f(row):\n    return row.code or str(row.id)[:8]\n",
    ],
    ids=["two-steps", "thirty-two", "helper", "code-or"],
)
def test_a_cut_id_reached_indirectly_is_counted(tmp_path: Path, source: str) -> None:
    assert _cut(tmp_path, "app/shown.py", source)[0] == 1


@pytest.mark.parametrize(
    "source",
    [
        "def f(order):\n    return f'Order {order.id.hex[:32]}'\n",
        "def short(value):\n    return value[:8]\n\n"
        "def f(order):\n    return f'Order {short(order.title)}'\n",
    ],
    ids=["whole-hex", "helper-on-words"],
)
def test_what_is_no_cut_of_an_id_stays_out(tmp_path: Path, source: str) -> None:
    assert _cut(tmp_path, "app/shown.py", source) == (0, 0)


@pytest.mark.parametrize(
    ("page", "counted", "listed"),
    [
        ("<p>Order {{ order.id|slice(8) }}</p>", 1, 0),
        ('<p>Quote <b x-text="row.id.slice(0, 8)"></b></p>', 1, 0),
        ("<b x-text=\"'Invoice #' + row.id?.slice(0, 8)\"></b>", 1, 0),
        ("{% set ref = order.id[:8] %}\n<p>{{ ref }}</p>", 1, 0),
        ("{% set short = order.id[:8] %}\n<p>Order {{ short }}</p>", 1, 0),
        ("{% set short = order.id[:8] %}\n<p>Tariff ID {{ short }}</p>", 0, 1),
    ],
)
def test_the_other_ways_a_page_shows_a_cut_id(
    tmp_path: Path, page: str, counted: int, listed: int
) -> None:
    assert _cut(tmp_path, "templates/row.html", page + "\n") == (counted, listed)


@pytest.mark.parametrize(
    "body",
    [
        "return f'Invoice {str(getattr(r, 'id'))[:8]}'",
        "return f'Invoice {str(r['id'])[:8]}'",
        "return f'Invoice {str(r.get('id'))[:8]}'",
        "return f'Invoice {str(_value(r, 'id'))[:8]}'",
        "key = r.get('id')\n    return f'Invoice {key[:8]}'",
        "return _value(r, 'invoice_number') or str(_value(r, 'id'))[:8]",
    ],
    ids=["getattr", "key", "get", "helper", "held", "missing-number"],
)
def test_an_id_read_by_its_name_as_text_is_an_id(tmp_path: Path, body: str) -> None:
    source = f"def shown(r):\n    {body}\n"
    assert _cut(tmp_path, "app/shown.py", source) == (1, 0)


@pytest.mark.parametrize(
    "page",
    [
        '<p>Quote #{{ row["id"][:8] }}</p>',
        "<p>Quote #{{ row.get('id')[:8] }}</p>",
        "<p>{{ row.get('quote_number') or row['id'][:8] }}</p>",
    ],
)
def test_a_page_reads_an_id_by_its_key_too(tmp_path: Path, page: str) -> None:
    assert _cut(tmp_path, "templates/row.html", page + "\n") == (1, 0)


@pytest.mark.parametrize(
    "body",
    [
        "return f'Invoice {r.get('title')[:8]}'",
        "return f'Invoice {_value(r, 'name')[:8]}'",
        "return f'Invoice {format(r, 'id')[:8]}'",
    ],
)
def test_other_fields_read_by_name_are_no_ids(tmp_path: Path, body: str) -> None:
    source = f"def shown(r):\n    {body}\n"
    assert _cut(tmp_path, "app/shown.py", source) == (0, 0)


def _cut(tmp_path: Path, path: str, text: str) -> tuple[int, int]:
    """(lines read as a number, lines only listed)."""
    ids = _numbers(_app(tmp_path, **{path: text}))
    return ids.get(f"cut-id:{path}", 0), ids.get(f"cut-id-shown:{path}", 0)


@pytest.mark.parametrize(
    ("page", "counted", "listed"),
    [
        ("<p>Journal #{{ txn.journal_entry_id[:8] }}</p>", 1, 0),
        ("<p>Journal #{{ txn.journal_entry_id[-6:] }}</p>", 1, 0),
        ("<p>{{ payment.receipt_number or (payment.id|string)[:8] }}</p>", 1, 0),
        ("<p>Quote {{ quote.id|string|truncate(8, True, '') }}</p>", 1, 0),
        ("<p>{{ title or ('Quote ' ~ quote.id|string|truncate(8)) }}</p>", 1, 0),
        ("{% call table_cell('Subscription') %}{{ row.id[:8] }}{% endcall %}", 1, 0),
        ("<dt>Sales Order</dt>\n<dd><a>{{ order.id[:8] }}</a></dd>", 1, 0),
        (
            "<table><thead><tr><th>Name</th><th>Application</th></tr></thead>\n"
            "<tr>\n<td>{{ row.name }}</td>\n<td>\n<a>{{ row.id[:8] }}</a></td>",
            1,
            0,
        ),
        ("<p>Tariff ID</p>\n<p>{{ offer.id|truncate(20) }}</p>", 0, 1),
        ("<p>{{ row.title or row.id[:8] }}</p>", 0, 1),
        ("<p>{{ cpe.serial_number or cpe.id[:8] }}</p>", 0, 1),
        ("<p>Customer · {{ row.account_id[:8] }}</p>", 0, 1),
        ('<a href="/x/{{ row.id }}" data-short="{{ row.id[:8] }}">open</a>', 0, 0),
        ("<p>{{ row.title|truncate(8) }} {{ row.id }}</p>", 0, 0),
    ],
)
def test_a_cut_id_on_a_page_is_counted_when_it_reads_as_a_number(
    tmp_path: Path, page: str, counted: int, listed: int
) -> None:
    assert _cut(tmp_path, "templates/row.html", page + "\n") == (counted, listed)


@pytest.mark.parametrize(
    ("body", "counted", "listed"),
    [
        ("return f'Payment #{str(payment.id)[:8]}'", 1, 0),
        ("return f'Ticket {ticket.number or str(ticket.id)[:8]}'", 1, 0),
        ("ref = ticket.number or str(ticket.id)[:8]\n    return ref", 1, 0),
        ("return {'receipt': payment.receipt_number or str(payment.id)[-6:]}", 1, 0),
        ("short = str(order.id)[:8]\n    return f'Order {short}'", 1, 0),
        ("return f'Device ID {str(device.id)[:8]}'", 0, 1),
        ("return {'name': device.name or str(device.id)[:8]}", 0, 1),
        ("return f'projection-request:{str(request.id)[:8]}'", 0, 1),
        ("return cache.get(str(row.id)[:8])", 0, 0),
        ("logger.info(f'Order {str(order.id)[:8]}')", 0, 0),
        ("return f'Order {str(order.id)}'", 0, 0),
        ("payment.reference = str(order.id)[:120]", 0, 0),
    ],
)
def test_a_cut_id_in_text_made_in_python_is_judged_the_same(
    tmp_path: Path, body: str, counted: int, listed: int
) -> None:
    source = f"def shown(payment, ticket, order, device, request, row):\n    {body}\n"
    assert _cut(tmp_path, "app/shown.py", source) == (counted, listed)


def test_only_a_counted_cut_id_holds_the_job(tmp_path: Path) -> None:
    listed = {"templates/row.html": "<p>Tariff ID {{ offer.id[:8] }}</p>\n"}
    assert _numbering(tmp_path, listed).paths == ()
    counted = {"templates/row.html": "<p>Quote #{{ quote.id[:8] }}</p>\n"}
    job = _numbering(tmp_path / "2", counted)
    assert (job.paths, job.lines, job.moved) == (("templates/row.html",), 1, False)


# -- the lock and the package set ------------------------------------------------

_ONE, _TWO, _OTHER = "a" * 64, "b" * 64, "c" * 64
_SET_VERSION = "2.0+g97256707c"


def _lock(version: str = _SET_VERSION, *hashes: str) -> str:
    files = ", ".join(f'{{file = "k.whl", hash = "sha256:{h}"}}' for h in hashes)
    return (
        f'[[package]]\nname = "dotmac-kernel"\nversion = "{version}"\n'
        f"files = [{files}]\n"
    )


def _set(*rows: tuple[str, str, str, str]) -> str:
    return json.dumps(
        {
            "packages": [
                {
                    "package": package,
                    "version": version,
                    "source_commit": commit,
                    "file": f"{package}.whl",
                    "sha256": digest,
                }
                for package, version, commit, digest in rows
            ]
        }
    )


def _row(
    digest: str = _ONE,
    version: str = _SET_VERSION,
    commit: str = "97256707c",
    package: str = "dotmac-kernel",
) -> tuple[str, str, str, str]:
    return (package, version, commit, digest)


def _set_findings(tmp_path: Path, **files: str) -> list[str]:
    app = App(_app(tmp_path, **files), RULES)
    return [f.id for f in checks.versions(app, STANDARD) if f.rule not in ("differs",)]


def test_a_lock_that_matches_its_set_is_no_difference(tmp_path: Path) -> None:
    files = {
        "poetry.lock": _lock(_SET_VERSION, _ONE, _TWO),
        "starter-set.json": _set(_row(_ONE), _row(_TWO), _row(_OTHER)),
    }
    assert _set_findings(tmp_path, **files) == []


def test_a_uv_lock_is_read_the_same_way(tmp_path: Path) -> None:
    lock = (
        f'[[package]]\nname = "dotmac-kernel"\nversion = "{_SET_VERSION}"\n'
        f'wheels = [{{filename = "k.whl", hash = "sha256:{_OTHER}"}}]\n'
    )
    root = _app(tmp_path, **{"uv.lock": lock, "starter-set.json": _set(_row())})
    (root / "poetry.lock").unlink()
    found = [f.rule for f in checks.versions(App(root, RULES), STANDARD)]
    assert "set-hash" in found


@pytest.mark.parametrize(
    ("lock", "rows", "rule"),
    [
        (_lock(_SET_VERSION, _OTHER), [_row()], "set-hash"),
        (_lock(_SET_VERSION, _ONE, _OTHER), [_row()], "set-hash"),
        (_lock(_SET_VERSION), [_row()], "no-hash"),
        (_lock("2.0+g52e836cc3", _ONE), [_row()], "set-version"),
        (_lock("2.0", _ONE), [_row()], "set-version"),
        (
            _lock(_SET_VERSION, _ONE),
            [_row(package="dotmac-ui")],
            "not-in-set",
        ),
        (
            _lock(_SET_VERSION, _ONE),
            [_row(), _row(commit="52e836cc3", package="dotmac-ui")],
            "mixed-set",
        ),
    ],
)
def test_a_lock_that_does_not_match_its_set_is_found(
    tmp_path: Path, lock: str, rows: list, rule: str
) -> None:
    found = _set_findings(
        tmp_path, **{"poetry.lock": lock, "starter-set.json": _set(*rows)}
    )
    assert [f.split(":")[:2] for f in found] == [["versions", rule]]


def test_every_entry_of_a_package_is_compared(tmp_path: Path) -> None:
    lock = _lock(_SET_VERSION, _ONE) + _lock(_SET_VERSION, _OTHER)
    found = _set_findings(
        tmp_path, **{"poetry.lock": lock, "starter-set.json": _set(_row())}
    )
    assert found == ["versions:set-hash:dotmac-kernel"]


def test_a_build_from_a_set_without_its_list_is_found(tmp_path: Path) -> None:
    found = _set_findings(tmp_path, **{"poetry.lock": _lock(_SET_VERSION, _ONE)})
    assert found == ["versions:no-set-list:starter-set.json"]


def test_a_workspace_package_from_source_needs_no_list(tmp_path: Path) -> None:
    assert _set_findings(tmp_path, **{"poetry.lock": _lock("2.0+dev")}) == []


def test_released_versions_need_no_list(tmp_path: Path) -> None:
    assert _set_findings(tmp_path, **{"poetry.lock": _lock("2.0", _ONE)}) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  \n",
        "{",
        "[]",
        "{}",
        '{"packages": []}',
        '{"packages": {}}',
        '{"packages": "dotmac-kernel"}',
        '{"packages": [{"package": "dotmac-kernel"}]}',
        _set(_row(digest="not-a-hash")),
    ],
)
def test_a_list_that_cannot_be_read_is_a_difference(tmp_path: Path, text: str) -> None:
    found = _set_findings(
        tmp_path,
        **{"poetry.lock": _lock(_SET_VERSION, _ONE), "starter-set.json": text},
    )
    assert found == ["versions:bad-set-list:starter-set.json"]


def _entry(name: str, version: str, digest: str) -> str:
    return (
        f'[[package]]\nname = "{name}"\nversion = "{version}"\n'
        f'files = [{{file = "x.whl", hash = "sha256:{digest}"}}]\n'
    )


@pytest.mark.parametrize("version", ["9.9", "9.9+g97256707c"])
def test_a_dotmac_wheel_nobody_listed_is_found(tmp_path: Path, version) -> None:
    lock = _lock(_SET_VERSION, _ONE) + _entry("dotmac-unheard-of", version, _OTHER)
    found = _set_findings(
        tmp_path, **{"poetry.lock": lock, "starter-set.json": _set(_row())}
    )
    assert found == ["versions:not-in-set:dotmac-unheard-of"]


def test_no_list_says_what_cannot_be_checked(tmp_path: Path) -> None:
    lock = _lock(_SET_VERSION, _ONE) + _entry("dotmac-unheard-of", "9.9", _OTHER)
    app = App(_app(tmp_path, **{"poetry.lock": lock}), RULES)
    (finding,) = (f for f in checks.versions(app, STANDARD) if f.rule != "differs")
    assert finding.id == "versions:no-set-list:starter-set.json"
    assert finding.detail == ("cannot be checked: dotmac-kernel, dotmac-unheard-of")


# ── Exports: what a name may drop on, what "used" means, who writes a file ─────

_GATE = "from dotmac_kernel.list_export import export_workbook\n"
_GATED = _GATE + "def make(ctx, sheets):\n    return export_workbook(ctx, sheets)\n"
_QUEUED = (
    "from app.tasks_app import celery\n"
    "@celery.task\n"
    "def run_export(key):\n    return key\n"
)


def _export_paths(tmp_path: Path, **files: str) -> tuple[str, ...]:
    return _job(_app(tmp_path, **files), "Exports").paths


@pytest.mark.parametrize(
    "code",
    [
        "class ExportRequest:\n    domains: list[str] | None = None\n",
        "def start_metrics_exporter(port):\n    serve(port)\n",
        _GATE + "class SalaryExportService:\n"
        "    def schedule(self, ctx, rows):\n"
        "        return export_workbook(ctx, rows)\n",
        _GATE + "from fastapi import Response\n"
        "def open_export_file(ctx, rows):\n"
        "    made = export_workbook(ctx, rows)\n"
        "    return Response(made.body, media_type='text/csv')\n",
    ],
)
def test_a_name_match_drops_on_proof(tmp_path: Path, code: str) -> None:
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ()


@pytest.mark.parametrize(
    "body",
    [
        "    return rows.encode()\n",
        "    return io.BytesIO()\n",
        "    return b'a,b'\n",
        "    send.delay(rows)\n",
        "    storage.upload('k', rows)\n",
        "    return Response(rows)\n",
        "    return helper(rows)\n",
    ],
)
def test_a_name_match_stays_without_proof(tmp_path: Path, body: str) -> None:
    code = (
        "import io\nfrom app.files import helper\n"
        "def build_salary_export(rows):\n" + body
    )
    other = "def helper(rows):\n    storage.upload('k', rows)\n"

    found = _export_paths(tmp_path, **{"app/a.py": code, "app/files.py": other})

    assert "app/a.py" in found


@pytest.mark.parametrize(
    "code",
    [
        "from csv import writer\ndef f(o):\n    writer(o).writerow([1])\n",
        "from openpyxl import Workbook as Book\ndef f():\n    Book()\n",
        "from dotmac_kernel.tabular import csv_bytes\ndef f(r):\n    csv_bytes(r)\n",
        "from dotmac_kernel.list_export import write_csv\n"
        "def f(r):\n    write_csv(r, r, r)\n",
        "def f(h):\n    return (','.join(h) + '\\n').encode()\n",
        "def f(z):\n    z.writestr('xl/workbook.xml', '')\n",
        "def f():\n    return '<worksheet><sheetData/></worksheet>'\n",
        "def f(x):\n    return Response(x, media_type='text/csv')\n",
        "KIND = 'text/csv'\ndef f(s, x):\n    s.upload('k', x, KIND)\n",
        "def f(x):\n    return Response(x, headers={'Content-Type': 'text/csv'})\n",
    ],
)
def test_a_writer_counts_however_it_is_written(tmp_path: Path, code: str) -> None:
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ("app/a.py",)


@pytest.mark.parametrize(
    "code",
    [
        "def f(ids):\n    return ','.join(ids)\n",
        "def f(x):\n    log(','.join(x) + '\\n')\n",
        "ALLOWED = {'text/csv': '.csv'}\n",
        "def f(x):\n    return Result(content=x, content_type='text/csv')\n",
    ],
)
def test_what_is_no_writer_does_not_count(tmp_path: Path, code: str) -> None:
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ()


def test_a_shared_writers_callers_are_counted(tmp_path: Path) -> None:
    job = _job(
        _app(
            tmp_path,
            **{
                "app/shared.py": "from csv import writer\n"
                "def buffered(o, rows):\n    writer(o).writerows(rows)\n",
                "app/use.py": "from app.shared import buffered\n"
                "def report(o):\n    buffered(o, [])\n",
            },
        ),
        "Exports",
    )

    assert job.places == 1 and not job.moved


def test_scripts_and_files_made_in_the_browser_count(tmp_path: Path) -> None:
    found = _export_paths(
        tmp_path,
        **{
            "scripts/dump.py": "import csv\ndef f(o):\n    csv.writer(o)\n",
            "templates/list.html": "<script>\nnew Blob([c], {\n"
            "  type: 'text/csv' })\n</script>\n",
            "static/js/out.js": "location = 'data:text/csv,' + rows\n",
            "static/js/vendor/lib.js": "new Blob([c], {type: 'text/csv'})\n",
            "static/js/voice.js": "new Blob(chunks, {type: recorded})\n",
        },
    )

    assert found == ("scripts/dump.py", "static/js/out.js", "templates/list.html")


@pytest.mark.parametrize(
    ("code", "used"),
    [
        ("from dotmac_kernel.list_export import original_cell\n", False),
        ("import dotmac_reporting\n", False),
        ("from dotmac_kernel.list_export import export_list\n", False),
        (_GATED, True),
        (
            "from dotmac_kernel import list_export\n"
            "def f(c):\n    list_export.export_fixed_file(c)\n",
            True,
        ),
        (
            "from dotmac_reporting.exports import request_export\n"
            "def f(c):\n    request_export(c)\n",
            True,
        ),
    ],
)
def test_used_is_a_call_not_an_import(tmp_path: Path, code: str, used: bool) -> None:
    assert _job(_app(tmp_path, **{"app/a.py": code}), "Exports").used is used


@pytest.mark.parametrize(
    ("more", "used"),
    [
        ("", False),
        (
            "from dotmac_reporting.objects import queue_object_export\n"
            "def ask(c):\n    queue_object_export(c)\n",
            True,
        ),
    ],
)
def test_background_exports_also_need_the_shared_road(
    tmp_path: Path, more: str, used: bool
) -> None:
    root = _app(tmp_path, **{"app/a.py": _GATED, "app/tasks.py": _QUEUED + more})

    assert _job(root, "Exports").used is used


def test_who_gives_the_gate_its_own_columns_is_shown_not_counted(
    tmp_path: Path,
) -> None:
    root = _app(
        tmp_path,
        **{
            "app/road.py": "from dotmac_kernel.datasets import SourceColumn\n"
            "def table(headers):\n"
            "    return [SourceColumn(label=h) for h in headers]\n",
            "app/report.py": "from app.road import table\n"
            "def a():\n    table(['Name'])\n"
            "def b():\n    table(['Amount'])\n",
        },
    )
    app = App(root, RULES)

    assert checks.own_columns(app, RULES) == {"app/report.py": [3, 5]}
    assert _job(root, "Exports").lines == 0


@pytest.mark.parametrize(
    ("body", "kept"),
    [
        ("    return Result(content_type='text/csv', content=fetch(rows))\n", True),
        (
            "    made = export.file(rows)\n"
            "    return Result(content_type='text/csv', content=made)\n",
            False,
        ),
        ("    files.stage_upload(data=render(rows))\n", True),
        ("    keep(rows, content_type='application/pdf')\n", True),
        ("    path.unlink()\n", True),
        ("    return export.file(upload_sheet(rows))\n", False),
    ],
)
def test_a_file_handed_out_must_come_from_the_gate(
    tmp_path: Path, body: str, kept: bool
) -> None:
    road = (
        _GATE + "class Road:\n    def file(self, rows):\n"
        "        return export_workbook(rows, rows)\n"
    )
    # Only the cases that use the road are handed it.
    given = "rows, export: Road" if "export." in body else "rows"
    code = f"from app.road import Road\ndef build_salary_export({given}):\n{body}"

    found = _export_paths(tmp_path, **{"app/a.py": code, "app/road.py": road})

    assert ("app/a.py" in found) is kept


_DUMP = (
    "import csv\n"
    "def main(out):\n"
    "    csv.writer(out).writerow([1])\n"
    'if __name__ == "__main__":\n'
    "    main(open('a.csv', 'w'))\n"
)
_ONCE = "# script-kind: one-time ends=2099-01-01 owner=team\n"


def _writing_scripts(tmp_path: Path, **files: str) -> tuple[tuple[str, ...], list[str]]:
    """The writing files that count, and those left to the script rule."""
    app = App(_app(tmp_path, **files), RULES)
    job = next(j for j in checks.jobs(app, RULES) if j.name == "Exports")
    return job.paths, checks.scripts_that_write(app)


def test_a_declared_script_the_app_does_not_use_is_listed_apart(
    tmp_path: Path,
) -> None:
    files = {"scripts/dump.py": _ONCE + _DUMP}
    files["app/a.py"] = '"""Not like scripts/dump.py."""\n'
    assert _writing_scripts(tmp_path, **files) == ((), ["scripts/dump.py"])


@pytest.mark.parametrize(
    "header",
    [
        "",
        "# script-kind: something-else\n",
        "# script-kind: package-command\n",
    ],
)
def test_a_script_without_a_declared_kind_counts(tmp_path: Path, header: str) -> None:
    files = {"scripts/dump.py": header + _DUMP}
    assert _writing_scripts(tmp_path, **files) == (("scripts/dump.py",), [])


@pytest.mark.parametrize(
    "used",
    [
        {"app/a.py": "from scripts.dump import main\n"},
        {"app/a.py": "from scripts import dump\n"},
        {"app/a.py": "run(['python', 'scripts/dump.py'])\n"},
        {
            "app/a.py": "from scripts.helper import go\n",
            "scripts/helper.py": "from scripts.dump import main as go\n",
        },
        {"deploy/crontab": "0 3 * * * python scripts/dump.py\n"},
        {
            "deploy/crontab": "0 3 * * * scripts/night.sh\n",
            "scripts/night.sh": "python scripts/dump.py\n",
        },
    ],
)
def test_a_declared_script_the_app_or_a_schedule_uses_counts(
    tmp_path: Path, used: dict[str, str]
) -> None:
    files = {"scripts/dump.py": _ONCE + _DUMP, **used}
    counted, apart = _writing_scripts(tmp_path, **files)
    assert "scripts/dump.py" in counted
    assert apart == []


def test_an_answer_is_not_given_to_a_node_parsed_after_a_freed_one() -> None:
    job = next(j for j in RULES["job"] if j["name"] == "Exports")
    more = mechanisms.Signature.read(job["signature"], set()).exports
    assert more
    for number in range(100):
        tree = ast.parse(f"x = {number}")
        assert more._once("test", tree, lambda number=number: number) == number


@pytest.mark.parametrize(
    ("module", "function"),
    [
        ("list_export", "export_rendered_file"),
        ("dataset_export", "export_dataset"),
    ],
)
def test_a_pdf_and_a_data_object_export_use_the_gate(
    tmp_path: Path, module: str, function: str
) -> None:
    code = f"from dotmac_kernel.{module} import {function}\n{function}(ctx)\n"
    assert _job(_app(tmp_path, **{"app/a.py": code}), "Exports").used


_CSV = "text/csv"
_BESIDE = _GATE + "from fastapi import Response\n"


def _counted(tmp_path: Path, files: dict[str, str]) -> tuple[str, ...]:
    return _job(_app(tmp_path, **files), "Exports").paths


_DEF = "def f(b):\n"
_SEND = "    return Response(b, media_type="
_HEAD = "    return Response(b, headers={'Content-Disposition': "


def _one(*lines: str) -> dict[str, str]:
    return {"app/a.py": "".join(lines)}


def _with_kinds(kinds: str, name: str, used: str) -> dict[str, str]:
    code = f"from app.kinds import {name}\n{_DEF}{_SEND}{used})\n"
    return {"app/kinds.py": kinds, "app/a.py": code}


_DUMPER = "import csv\ndef f(o):\n    csv.writer(o)\n"
_RAW = (
    "def f(ctx, rows, raw):\n"
    "    if raw:\n"
    "        return Response(raw, media_type='text/csv')\n"
    "    made = export_workbook(ctx, rows)\n"
    "    return Response(made.body, media_type='text/csv')\n"
)


@pytest.mark.parametrize(
    "files",
    [
        _one("M: str = 'text/csv'\n", _DEF, _SEND, "M)\n"),
        _one("T = {'csv': 'text/csv'}\ndef f(b, k):\n", _SEND, "T[k])\n"),
        _one(_DEF, "    kind = 'text/csv'\n", _SEND, "kind)\n"),
        _with_kinds("CSV = 'text/csv'\n", "CSV", "CSV"),
        _with_kinds("class Kind:\n    CSV = 'text/csv'\n", "Kind", "Kind.CSV"),
        _one(_DEF, _HEAD, "'attachment; filename=a.csv'})\n"),
        _one(
            "def f(b, r, n):\n",
            "    r.headers['Content-Disposition'] = f'attachment; filename={n}.csv'\n",
        ),
        _one(_BESIDE, _RAW),
        _one("import csv\n", _DEF, "    w = csv.writer\n    w(b)\n"),
        _one(
            "import csv\nfrom functools import partial\n",
            _DEF,
            "    partial(csv.writer, b)()\n",
        ),
        _one("def f(frame, p):\n    frame.write_csv(p)\n"),
        _one("import pandas as pd\ndef f(p):\n    pd.ExcelWriter(p)\n"),
        {"tools/dump.py": _DUMPER},
        {"jobs/dump.py": _DUMPER},
        {"dump.py": _DUMPER},
    ],
)
def test_an_old_writer_in_another_spelling_counts(
    tmp_path: Path, files: dict[str, str]
) -> None:
    writer = next(p for p in files if not p.endswith("kinds.py"))
    assert writer in _counted(tmp_path, files)


def test_an_answer_of_what_the_gate_made_is_not_a_writer(tmp_path: Path) -> None:
    code = _BESIDE + (
        "def f(ctx, rows):\n"
        "    made = export_workbook(ctx, rows)\n"
        "    body = made.body\n"
        "    head = {'Content-Disposition': 'attachment; filename=a.xlsx'}\n"
        "    return Response(body, media_type='text/csv', headers=head)\n"
    )
    assert _counted(tmp_path, {"app/a.py": code}) == ()


_HIDDEN = (
    "def f():\n"
    "    def export_workbook(a, b):\n"
    "        return b\n"
    "    return export_workbook(1, 2)\n"
)
_TIMED = (
    "on:\n  schedule:\n    - cron: '0 3 * * *'\n"
    "jobs:\n  a:\n    steps:\n      - run: python scripts/dump.py\n"
)
_LOOP = "while true; do\n  python scripts/dump.py\n  sleep 60\ndone\n"


@pytest.mark.parametrize(
    "code",
    [
        _GATE + "if False:\n    export_workbook(1, 2)\n",
        _GATE + "def export_workbook(a, b):\n    return b\nexport_workbook(1, 2)\n",
        _GATE + _HIDDEN,
    ],
)
def test_a_dead_or_hidden_gate_call_is_no_use(tmp_path: Path, code: str) -> None:
    assert not _job(_app(tmp_path, **{"app/a.py": code}), "Exports").used


@pytest.mark.parametrize(
    "started",
    [
        {"docker-compose.yml": "a:\n  command: python scripts/dump.py\n"},
        {".github/workflows/n.yml": _TIMED},
        {"Dockerfile": 'CMD ["python", "scripts/dump.py"]\n'},
        {"deploy/loop.sh": _LOOP},
        {"pyproject.toml": '[project.scripts]\ndump = "scripts.dump:main"\n'},
    ],
)
def test_a_declared_script_that_something_starts_counts(
    tmp_path: Path, started: dict[str, str]
) -> None:
    files = {"scripts/dump.py": _ONCE + _DUMP, **started}
    counted, apart = _writing_scripts(tmp_path, **files)
    assert "scripts/dump.py" in counted
    assert apart == []


_ANSWERS_TEST = (
    "from dotmac_kernel.testing.file_answers import FileAnswers\n"
    "from fastapi import FastAPI\n"
    "from fastapi.testclient import TestClient\n"
    "def test_exports():\n"
    "    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)\n"
    "    app.get('/page')(lambda: {})\n"
    "    with FileAnswers(app) as answers:\n"
    "        TestClient(answers).get('/page')\n"
    "    answers.check(reached=set())\n"
)
_USES = _GATE + "export_workbook(1, 2)\n"


def _exports_used(root: Path, run: bool = True) -> bool:
    app = App(root, RULES)
    if run:
        app.cache["export_test"] = checks.export_test(app, RULES, sys.executable)
    return next(j for j in checks.jobs(app, RULES) if j.name == "Exports").used


_SKIPPED = "import pytest\npytest.skip(allow_module_level=True)\n"
_CHECK = "    answers.check"
_EARLY = _ANSWERS_TEST.replace(_CHECK, "    return\n" + _CHECK)


@pytest.mark.parametrize(
    ("test", "used"),
    [
        (None, False),
        ("def test_exports():\n    pass\n", False),
        (_ANSWERS_TEST + "    assert False\n", False),
        (_SKIPPED + _ANSWERS_TEST, False),
        (_EARLY, True),
    ],
)
def test_exports_is_used_only_with_the_apps_own_passing_test(
    tmp_path: Path, test: str | None, used: bool
) -> None:
    files = {"app/a.py": _USES}
    if test is not None:
        files["tests/test_export_answers.py"] = test
    assert _exports_used(_app(tmp_path, **files)) is used


def test_exports_is_not_used_when_the_test_was_not_run(tmp_path: Path) -> None:
    files = {"app/a.py": _USES, "tests/test_export_answers.py": _ANSWERS_TEST}
    assert not _exports_used(_app(tmp_path, **files), run=False)


_ONCE_SH = "#!/bin/sh\npython scripts/dump.py\n"


@pytest.mark.parametrize(
    ("started", "counts"),
    [
        ({"deploy/check.sh": _ONCE_SH}, False),
        ({"deploy/line.sh": "while true; do python scripts/dump.py; done\n"}, True),
        (
            {"Dockerfile": 'CMD ["sh", "deploy/run.sh"]\n', "deploy/run.sh": _ONCE_SH},
            True,
        ),
    ],
)
def test_a_shell_file_starts_a_script_only_in_a_loop_or_when_started(
    tmp_path: Path, started: dict[str, str], counts: bool
) -> None:
    files = {"scripts/dump.py": _ONCE + _DUMP, **started}
    counted, _ = _writing_scripts(tmp_path, **files)
    assert ("scripts/dump.py" in counted) is counts


_PLAIN = "def f(x):\n    return "
_TABLE = "import csv\n"


@pytest.mark.parametrize(
    "code",
    [
        "from fastapi import Response as R\n"
        + _PLAIN
        + "R(x, media_type='text/csv')\n",
        _PLAIN + "CsvAnswer(x, media_type='text/csv')\n",
        "class CsvResponse(Response):\n    media_type = 'text/csv'\n",
        "def f(r):\n    r.media_type = 'text/csv'\n",
        "import tablib\ndef f():\n    tablib.Dataset()\n",
        "from xlwt import Workbook\ndef f():\n    Workbook()\n",
        "import pyexcel\ndef f(r, p):\n"
        "    pyexcel.save_as(array=r, dest_file_name=p)\n",
        "from pyexcel_xlsx import save_data\ndef f(p, d):\n    save_data(p, d)\n",
        _TABLE + "KINDS = {'csv': csv.writer}\n",
        _TABLE + "def f(o, make=csv.writer):\n    make(o)\n",
        _TABLE + "class Table(csv.DictWriter):\n    pass\n",
        _TABLE + "class Kinds:\n    MAKERS = [csv.writer]\n",
        _TABLE + "def f(k):\n    return csv.writer if k else None\n",
        _TABLE + "def f(run):\n    run(cast(Any, csv.writer))\n",
    ],
)
def test_a_hidden_export_counts(tmp_path: Path, code: str) -> None:
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ("app/a.py",)


@pytest.mark.parametrize(
    "code",
    [
        "from openpyxl import Workbook\n" + _PLAIN + "isinstance(x, Workbook)\n",
        "from openpyxl import Workbook\n" + _PLAIN + "isinstance(x, (Workbook, str))\n",
        "from openpyxl import Workbook\n"
        "def f(w: dict[str, Workbook]) -> None:\n    w.clear()\n",
        _PLAIN + "Answer(x, media_type='application/pdf')\n",
    ],
)
def test_asking_about_a_workbook_writes_none(tmp_path: Path, code: str) -> None:
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ()


def _loop(head: str, tail: str = "done\n") -> dict[str, str]:
    return {"deploy/run.sh": head + "\n  python scripts/dump.py\n" + tail}


@pytest.mark.parametrize(
    "started",
    [
        {"deploy/sweep.service": "[Service]\nExecStart=python3 scripts/dump.py\n"},
        _loop("cat list | while read x; do"),
        _loop("true && while sleep 60; do"),
        _loop("(while true; do", "done) &\n"),
        {
            ".github/workflows/n.yml": "on: {schedule: [{cron: '0 3 * * *'}]}\n"
            "jobs:\n  a:\n    steps:\n      - run: python scripts/dump.py\n"
        },
    ],
)
def test_a_script_started_in_these_ways_counts(
    tmp_path: Path, started: dict[str, str]
) -> None:
    files = {"scripts/dump.py": _ONCE + _DUMP, **started}
    counted, apart = _writing_scripts(tmp_path, **files)
    assert "scripts/dump.py" in counted
    assert apart == []


def test_a_pdf_export_named_so_is_not_a_sheet(tmp_path: Path) -> None:
    code = "def stage_quote_pdf_export(db, q):\n    storage.upload('k', render(q))\n"
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ()


@pytest.mark.parametrize(
    "body",
    [
        "    storage.upload('k.csv', rows)\n",
        "    storage.upload('k', rows, 'text/csv')\n",
        "    csv.writer(rows)\n",
    ],
)
def test_a_pdf_name_hides_no_sheet(tmp_path: Path, body: str) -> None:
    code = "import csv\ndef build_pdf_export(rows):\n" + body
    assert _export_paths(tmp_path, **{"app/a.py": code}) == ("app/a.py",)


_KERNEL_HOME = {
    "install_database_error_cleaning": "dotmac_kernel.database_errors",
    "install_fresh_locked_reads": "dotmac_kernel.locked_reads",
    "install_redaction": "dotmac_kernel.monitoring.scrub",
    "install_logging": "dotmac_kernel.monitoring.logs",
    "setup_logging": "dotmac_kernel.logging",
    "setup_monitoring": "dotmac_kernel.monitoring",
}


@pytest.mark.parametrize(
    ("files", "subject"),
    [
        (
            {
                "app/main.py": "from dotmac_kernel.app_factory import make_spec\n"
                "app = FastAPI()\n"
            },
            "application",
        ),
        (
            {"alembic/env.py": "from alembic import context\n"},
            "alembic/env.py",
        ),
        (
            {
                "scripts/repair.py": "# script-kind: one-time ends=2027-01-31"
                " owner=billing-team\n"
                "from sqlalchemy import create_engine\n"
                "if __name__ == '__main__':\n"
                "    create_engine(url)\n"
            },
            "scripts/repair.py",
        ),
    ],
)
def test_a_process_that_keeps_database_values_is_found(
    tmp_path: Path, files: dict[str, str], subject: str
) -> None:
    found = _ids(_app(tmp_path, **files))
    assert f"start-up:database-errors-not-cleaned:{subject}" in found


@pytest.mark.parametrize(
    "call",
    [
        "install_database_error_cleaning",
        "install_redaction",
        "install_logging",
        "setup_logging",
        "setup_monitoring",
    ],
)
def test_a_process_that_installs_the_cleaning_is_not(tmp_path: Path, call: str) -> None:
    text = (
        "# script-kind: one-time ends=2027-01-31 owner=billing-team\n"
        f"from {_KERNEL_HOME[call]} import {call}\n"
        f"if __name__ == '__main__':\n    {call}()\n    create_engine(u)\n"
    )
    found = _ids(_app(tmp_path, **{"scripts/repair.py": text, "alembic/env.py": text}))
    assert not [name for name in found if "database-errors" in name]


@pytest.mark.parametrize(
    ("files", "subject"),
    [
        (
            {
                "app/main.py": "from dotmac_kernel.app_factory import make_spec\n"
                "app = FastAPI()\n"
            },
            "application",
        ),
        ({"alembic/env.py": "from alembic import context\n"}, "alembic/env.py"),
        (
            {
                "scripts/repair.py": "# script-kind: one-time ends=2027-01-31"
                " owner=billing-team\n"
                "if __name__ == '__main__':\n"
                "    install_database_error_cleaning()\n"
                "    create_engine(url)\n"
            },
            "scripts/repair.py",
        ),
    ],
)
def test_a_process_whose_locked_reads_stay_old_is_found(
    tmp_path: Path, files: dict[str, str], subject: str
) -> None:
    found = _ids(_app(tmp_path, **files))
    assert f"start-up:locked-reads-not-fresh:{subject}" in found


@pytest.mark.parametrize(
    "call",
    [
        "install_fresh_locked_reads",
        "install_redaction",
        "install_logging",
        "setup_logging",
        "setup_monitoring",
    ],
)
def test_a_process_with_fresh_locked_reads_is_not(tmp_path: Path, call: str) -> None:
    text = (
        "# script-kind: one-time ends=2027-01-31 owner=billing-team\n"
        f"from {_KERNEL_HOME[call]} import {call}\n"
        f"if __name__ == '__main__':\n    {call}()\n    create_engine(u)\n"
    )
    found = _ids(_app(tmp_path, **{"scripts/repair.py": text, "alembic/env.py": text}))
    assert not [name for name in found if "locked-reads" in name]


_HEAD = "# script-kind: one-time ends=2027-01-31 owner=billing-team\n"
_RUN = "if __name__ == '__main__':\n    setup_monitoring()\n    create_engine(u)\n"
_OWN = "from app.monitoring import setup_monitoring\n"


@pytest.mark.parametrize("rule", ["database-errors-not-cleaned", "locked-reads-not"])
@pytest.mark.parametrize(
    "files, found",
    [
        ({"scripts/repair.py": _HEAD + _RUN}, True),
        (
            {
                "scripts/repair.py": _HEAD + _OWN + _RUN,
                "app/monitoring.py": "def setup_monitoring():\n    pass\n",
            },
            True,
        ),
        (
            {"scripts/repair.py": _HEAD + "def setup_monitoring():\n    pass\n" + _RUN},
            True,
        ),
        (
            {
                "scripts/repair.py": _HEAD + _OWN + _RUN,
                "app/monitoring.py": "from dotmac_kernel.monitoring import scrub\n"
                "def setup_monitoring():\n    scrub.install_redaction()\n",
            },
            False,
        ),
        (
            {
                "scripts/repair.py": _HEAD + _OWN + _RUN,
                "app/monitoring.py": "from .real import setup as setup_monitoring\n",
                "app/real.py": "from dotmac_kernel.monitoring import "
                "setup_monitoring\ndef setup():\n    setup_monitoring()\n",
            },
            False,
        ),
        (
            {
                "scripts/repair.py": _HEAD + "from dotmac_kernel.monitoring import"
                " setup_monitoring as begin\n"
                "if __name__ == '__main__':\n    begin()\n    create_engine(u)\n"
            },
            False,
        ),
        (
            {
                "scripts/repair.py": _HEAD
                + "from dotmac_kernel.monitoring import setup_monitoring\n"
                "def main():\n    setup_monitoring()\n    create_engine(u)\n"
                "if __name__ == '__main__':\n    main()\n"
            },
            False,
        ),
    ],
    ids=[
        "no-import",
        "app-function-that-does-nothing",
        "own-function-that-does-nothing",
        "app-function-that-calls-it",
        "through-two-app-modules",
        "alias",
        "through-the-scripts-own-main",
    ],
)
def test_the_install_is_the_kernels_own(
    tmp_path: Path, rule: str, files: dict[str, str], found: bool
) -> None:
    got = [n for n in _ids(_app(tmp_path, **files)) if rule in n]
    assert any("scripts/repair.py" in n for n in got) is found


@pytest.mark.parametrize("rule", ["database-errors-not-cleaned", "locked-reads-not"])
def test_an_apps_own_factory_installs_nothing(tmp_path: Path, rule: str) -> None:
    files = {
        "app/main.py": "import dotmac_kernel\nfrom app.factory import create_app\n"
        "app = create_app()\n",
        "app/factory.py": "def create_app():\n    pass\n",
    }
    assert any(rule in n and "application" in n for n in _ids(_app(tmp_path, **files)))


_PLANTED = {
    "a-local-def-over-the-import": (
        "from dotmac_kernel.monitoring import setup_monitoring\n"
        "def setup_monitoring():\n    pass\n" + _RUN
    ),
    "an-assignment-over-the-import": (
        "from dotmac_kernel.monitoring import setup_monitoring\n"
        "setup_monitoring = print\n" + _RUN
    ),
    "a-parameter-over-the-import": (
        "from dotmac_kernel.monitoring import setup_monitoring\n"
        "def go(setup_monitoring):\n    setup_monitoring()\n    create_engine(u)\n"
        "go(print)\n"
    ),
    "the-name-on-another-kernel-path": (
        "from dotmac_kernel.testing import setup_monitoring\n" + _RUN
    ),
    "a-function-nothing-uses": (
        "from dotmac_kernel.monitoring import setup_monitoring\n"
        "def unused():\n    setup_monitoring()\n"
        "create_engine(u)\n"
    ),
}


@pytest.mark.parametrize("rule", ["database-errors-not-cleaned", "locked-reads-not"])
@pytest.mark.parametrize("body", _PLANTED.values(), ids=_PLANTED)
def test_a_name_that_only_looks_right_is_found(
    tmp_path: Path, rule: str, body: str
) -> None:
    got = _ids(_app(tmp_path, **{"scripts/repair.py": _HEAD + body}))
    assert any(rule in n and "scripts/repair.py" in n for n in got)


_BOOT = (
    "from dotmac_kernel.monitoring import setup_monitoring\n"
    "def boot():\n    setup_monitoring()\n"
)


@pytest.mark.parametrize("rule", ["database-errors-not-cleaned", "locked-reads-not"])
@pytest.mark.parametrize(
    "main, found",
    [
        ("", True),
        ("from app.boot import boot\nboot()\n", False),
        ("from app.boot import boot\napp = Server(lifespan=boot)\n", False),
        ("from app import boot\n@hooks.start\ndef go():\n    boot.boot()\n", False),
    ],
    ids=["nothing-uses-it", "called", "handed-over", "registered"],
)
def test_the_application_needs_a_use_of_the_install(
    tmp_path: Path, rule: str, main: str, found: bool
) -> None:
    files = {"app/main.py": "import dotmac_kernel\n" + main, "app/boot.py": _BOOT}
    got = _ids(_app(tmp_path, **files))
    assert any(rule in n and "application" in n for n in got) is found


_COMPOSE = """services:
  web:
    command: ["uvicorn", "app.main:app", "--port", "8000"]
  worker:
    command:
    - celery
    - -A
    - app.jobs.celery_app
    - worker
  beat:
    command: celery -A app.jobs beat
  cache:
    command: redis-server
"""
_INSTALL = "from dotmac_kernel.monitoring import setup_monitoring\n"
_SIGNAL = (
    "from celery import signals\n" + _INSTALL + "@signals.worker_process_init.connect\n"
    "def go(**kw):\n    setup_monitoring()\n"
)
_INNER = _INSTALL + "def make():\n    def later():\n        setup_monitoring()\n"


@pytest.mark.parametrize(
    "rule", ["database-errors-not-cleaned", "locked-reads-not-fresh"]
)
@pytest.mark.parametrize(
    "web, jobs, found",
    [
        (_INSTALL + "setup_monitoring()\n", "", {"worker:app.jobs", "beat:app.jobs"}),
        ("import app.boot\n", "from app import boot\n", set()),
        ("", _INSTALL + "setup_monitoring()\n", {"web:app.main"}),
        ("import app.boot\n", _SIGNAL, {"beat:app.jobs"}),
        (
            "import app.boot\n",
            _INNER + "    return 1\nmake()\n",
            {"worker:app.jobs", "beat:app.jobs"},
        ),
        ("import app.boot\n", _INNER + "    later()\nmake()\n", set()),
        ("import app.boot\n", "def make():\n    import app.boot\nmake()\n", set()),
    ],
    ids=[
        "web-only",
        "both-import-it",
        "jobs-only",
        "a-worker-signal-is-not-beat",
        "inner-function-nobody-calls",
        "inner-function-called",
        "imported-inside-a-called-function",
    ],
)
def test_each_start_installs_for_itself(
    tmp_path: Path, rule: str, web: str, jobs: str, found: set[str]
) -> None:
    files = {
        "docker-compose.yml": _COMPOSE,
        "app/main.py": "import dotmac_kernel\n" + web,
        "app/jobs.py": jobs,
        "app/boot.py": _INSTALL + "setup_monitoring()\n",
    }
    got = _ids(_app(tmp_path, **files))
    head = f"start-up:{rule}:"
    assert {
        n.removeprefix(head) for n in got if n.startswith(head) and ":app." in n
    } == found


def test_a_dockerfile_start_is_checked(tmp_path: Path) -> None:
    files = {
        "Dockerfile": 'CMD ["gunicorn", "-c", "gunicorn.conf.py", "app.main:app"]\n',
        "app/main.py": "import dotmac_kernel\n",
    }
    got = _ids(_app(tmp_path, **files))
    assert "start-up:locked-reads-not-fresh:web:app.main" in got
