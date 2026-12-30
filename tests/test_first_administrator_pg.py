"""The first administrator on PostgreSQL, made as the ``platform_api`` login.

The server's command runs in a process of its own with that login's address
(``staff_road``'s ``make``), on an empty migrated database. What the login was
given for it is exactly this, and it can neither use a link up nor remove one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from dotmac_kernel.testing.template_database import TemplateDatabases
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import ProgrammingError

from tests.scenarios.test_staff_application import _installation, _walk
from tests.start_limit import APPLICATION_START_SECONDS
from tests.test_durable_timers_isolation import _superuser_url, _url_for

_ROOT = Path(__file__).resolve().parents[1]
_ASSEMBLY = "app.staff.assembly:assembly"
_EMAIL = "ada@example.com"
_COMPANY = "made-up"


def _command(
    installation: dict[str, str], program: str, *arguments: str, name: str = ""
) -> subprocess.CompletedProcess[str]:
    """A server command as an operator starts it: a program of its own, given
    the installation's addresses. ``name``: what SOURCE_APPLICATION says."""
    return subprocess.run(  # noqa: S603 - this package's own program
        [
            sys.executable,
            "-m",
            f"dotmac_staff_workspace.signin.{program}",
            _COMPANY,
            *arguments,
        ],
        cwd=_ROOT,
        env={
            **os.environ,
            **installation,
            "TENANCY": "single",
            "ENVIRONMENT": "test",
            "SOURCE_APPLICATION": name,
            "ACCEPTED_SOURCE_APPLICATIONS": "",
        },
        capture_output=True,
        text=True,
        timeout=APPLICATION_START_SECONDS,
        check=False,
    )


#: Everything of `app.staff` and three modules more.
_LARGER = "app.assembly:assembly"
_NOT_HERE = "customers, template_studio, ticketing"


def _make(
    installation: dict[str, str], assembly: str = _ASSEMBLY
) -> subprocess.CompletedProcess[str]:
    return _command(
        installation,
        "first_administrator",
        "--organisation-name=Made-up Company",
        f"--email={_EMAIL}",
        "--first-name=Ada",
        "--last-name=Admin",
        f"--assembly={assembly}",
        "--apply",
    )


def _history(engine: Engine) -> list[tuple[str, str, str]]:
    """Every line of the company, in words that sort: action, who, application."""
    with engine.connect() as connection:
        return sorted(
            (row.action, row.actor_id, row.source_application)
            for row in connection.execute(
                text(
                    "SELECT action, actor_id, source_application "
                    "FROM public.audit_events"
                )
            )
        )


def test_the_server_commands_say_which_application_they_are(tmp_path: Path) -> None:
    """D-2540: the history refused every line of these commands, so nothing they
    did was saved: no first administrator, no link, no code, no reset."""
    templates = TemplateDatabases(_superuser_url())
    try:
        with _installation(templates) as installation:
            database = str(make_url(installation["DATABASE_URL"]).database)
            engine = create_engine(_url_for(_superuser_url(), database))
            try:
                # D-2564: another application's rights on this database
                other = _make(installation, _LARGER)
                assert other.returncode == 2
                assert "don't belong together" in other.stderr
                assert _NOT_HERE in other.stderr
                assert _history(engine) == []
                with engine.connect() as connection:
                    assert not connection.scalar(
                        text("SELECT count(*) FROM public.tenants")
                    )

                made = _make(installation)
                assert made.returncode == 0, made.stderr[-4000:]
                assert made.stdout.startswith("application: dotmac_staff\n")
                assert "?choose=1#" in made.stdout
                with engine.connect() as connection:
                    person = connection.execute(
                        text(
                            "SELECT p.id, p.email, t.slug, t.name "
                            "FROM public.parties p "
                            "JOIN public.tenants t ON t.id = p.tenant_id"
                        )
                    ).one()
                    assert tuple(person)[1:] == (_EMAIL, _COMPANY, "Made-up Company")
                    roles = connection.scalars(
                        text(
                            "SELECT r.slug FROM public.party_role_grants g "
                            "JOIN public.roles r ON r.id = g.role_id "
                            "WHERE g.party_id = :person"
                        ),
                        {"person": person.id},
                    ).all()
                    assert sorted(roles) == ["admin", "staff", "super_administrator"]
                    rights = connection.scalar(
                        text(
                            "SELECT count(*) FROM public.role_rights x "
                            "JOIN public.roles r ON r.id = x.role_id "
                            "WHERE r.slug = 'admin'"
                        )
                    )
                    assert rights
                    platform = connection.execute(
                        text(
                            "SELECT action, entity_id, details->>'organisation' "
                            "FROM public.platform_audit_events "
                            "WHERE action LIKE 'staff_workspace.%'"
                        )
                    ).one()
                    assert tuple(platform) == (
                        "staff_workspace.first_administrator.created",
                        str(person.id),
                        _COMPANY,
                    )
                first = [
                    ("access.staff_given", "staff_account", "dotmac_staff"),
                    ("one_time_link.issued", "kernel.one_time_links", "dotmac_staff"),
                ]
                assert _history(engine) == first

                again = _make(installation)
                assert again.returncode == 2
                assert "there is an administrator already" in again.stderr
                assert _history(engine) == first

                who = (f"--email={_EMAIL}", "--apply")
                # the command the first one printed, as it printed it
                printed = made.stdout.strip().splitlines()[-1].split()
                assert printed[:4] == [
                    "python",
                    "-m",
                    "dotmac_staff_workspace.signin.server_commands",
                    _COMPANY,
                ]
                code = _command(installation, "server_commands", *printed[4:])
                assert code.returncode == 0, code.stderr[-4000:]
                assert "enrolment code" in code.stdout
                named = f"--assembly={_ASSEMBLY}"
                rule = _command(
                    installation,
                    "server_commands",
                    "role-rule",
                    "--role=staff",
                    "--rule=required",
                    "--apply",
                    named,
                )
                assert rule.returncode == 0, rule.stderr[-4000:]
                second = sorted(
                    [
                        *first,
                        ("second_step.code_issued", "server_command", "dotmac_staff"),
                        ("second_step.rule_changed", "server_command", "dotmac_staff"),
                    ]
                )
                assert _history(engine) == second
                with engine.connect() as connection:
                    assert connection.scalars(
                        text("SELECT kind FROM public.second_step_tickets")
                    ).all() == ["enrolment_code"]

                reset = _command(
                    installation, "server_commands", "reset-second-step", *who, named
                )
                assert reset.returncode == 0, reset.stderr[-4000:]
                assert "belong together" not in reset.stderr
                # these programs are given no key, and it says so
                assert "old addresses told: no" in reset.stdout
                assert "are not told: " in reset.stderr
                with engine.connect() as connection:
                    assert not connection.scalar(
                        text("SELECT count(*) FROM public.second_step_tickets")
                    )
                # what the server is told goes before the composition's name
                link = _command(
                    installation,
                    "server_commands",
                    "password-link",
                    *who,
                    name="made_up_company",
                )
                assert link.returncode == 0, link.stderr[-4000:]
                assert "?choose=1#" in link.stdout
                third = sorted(
                    [
                        *second,
                        ("second_step.reset", "server_command", "dotmac_staff"),
                        (
                            "one_time_link.issued",
                            "kernel.one_time_links",
                            "made_up_company",
                        ),
                    ]
                )
                assert _history(engine) == third

                # the way back in only warns; it goes on
                warned = _command(
                    installation,
                    "server_commands",
                    "reset-second-step",
                    *who,
                    f"--assembly={_LARGER}",
                )
                assert warned.returncode == 0, warned.stderr[-4000:]
                assert "warning: " in warned.stderr and _NOT_HERE in warned.stderr
                assert "the second step is reset" in warned.stdout
                third = sorted(
                    [
                        *third,
                        ("second_step.reset", "server_command", "dotmac_starter_mt"),
                    ]
                )
                assert _history(engine) == third

                nameless = _command(
                    installation, "server_commands", "password-link", *who
                )
                assert nameless.returncode == 2
                assert "SOURCE_APPLICATION" in nameless.stderr
                assert _history(engine) == third
                with engine.connect() as connection:
                    links = connection.scalars(
                        text(
                            "SELECT superseded_at IS NULL FROM public.one_time_links "
                            "ORDER BY created_at"
                        )
                    ).all()
                assert links == [False, True]
            finally:
                engine.dispose()
    finally:
        templates.close()


def test_the_platform_login_makes_the_first_administrator_and_no_more(
    tmp_path: Path,
) -> None:
    templates = TemplateDatabases(_superuser_url())
    state = tmp_path / "road.json"
    try:
        with _installation(templates) as installation:
            _walk("make", installation, state, tmp_path / "files")
            assert json.loads(state.read_text())["link"]
            platform = create_engine(installation["PLATFORM_DATABASE_URL"])
            try:
                with platform.connect() as connection:
                    held = connection.execute(
                        text(
                            "SELECT current_user, "
                            "has_table_privilege('public.one_time_links', 'SELECT'), "
                            "has_table_privilege('public.one_time_links', 'INSERT'), "
                            "has_table_privilege('public.one_time_links', 'UPDATE'), "
                            "has_table_privilege('public.one_time_links', 'DELETE')"
                        )
                    ).one()
                    assert tuple(held) == ("platform_api", True, True, False, False)
                    columns = connection.scalars(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'one_time_links' "
                            "AND has_column_privilege('public.one_time_links', "
                            "column_name, 'UPDATE')"
                        )
                    ).all()
                    assert set(columns) == {"superseded_at", "updated_at"}
                for statement in (
                    "UPDATE public.one_time_links SET used_at = now()",
                    "DELETE FROM public.one_time_links",
                ):
                    with platform.connect() as connection:
                        with pytest.raises(ProgrammingError, match="permission denied"):
                            connection.execute(text(statement))
            finally:
                platform.dispose()
    finally:
        templates.close()
