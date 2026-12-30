"""What the steps leave standing between two companies, read without a database
(``scripts/company_apart.py``). Planted steps; the real ones are judged by
``scripts/state_checks.py``. Not run."""

from __future__ import annotations

import pytest

from scripts import company_apart
from scripts.company_apart import Company, findings

_NO = frozenset[str]()

_RIGHT = """
CREATE TABLE sessions (
    id UUID NOT NULL, tenant_id UUID NOT NULL, token VARCHAR(64) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_sessions_token UNIQUE (tenant_id, token),
    CONSTRAINT uq_sessions_id UNIQUE (tenant_id, id)
);
ALTER TABLE public.sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY apart ON public.sessions USING (tenant_id = public.mine());
CREATE TABLE devices (
    id UUID NOT NULL, tenant_id UUID NOT NULL, session_id UUID NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_devices FOREIGN KEY(tenant_id, session_id)
        REFERENCES sessions (tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE devices ENABLE ROW LEVEL SECURITY, FORCE ROW LEVEL SECURITY;
CREATE POLICY apart ON devices USING (tenant_id = public.mine());
CREATE TABLE switches (code TEXT NOT NULL, PRIMARY KEY (code));
GRANT SELECT ON public.switches TO app_user;
"""


def _said(*more: str, readable: frozenset[str] = frozenset({"switches"})) -> list[str]:
    company = Company()
    for text in (_RIGHT, *more):
        company.read(text, "planted")
    assert company.unread == []
    return findings(
        company,
        {},
        readable=readable,
        private=frozenset(),
        both_scopes=frozenset(),
    )


def test_steps_that_keep_companies_apart_have_no_finding() -> None:
    assert _said() == []


@pytest.mark.parametrize(
    "step, said",
    [
        # the three of run R1
        (
            "ALTER TABLE devices DROP CONSTRAINT fk_devices;"
            "ALTER TABLE devices ADD FOREIGN KEY(session_id) REFERENCES sessions (id)",
            "devices_session_id_fkey",
        ),
        ("ALTER TABLE sessions ADD CONSTRAINT uq_one UNIQUE (token)", "uq_one"),
        ("ALTER TABLE sessions NO FORCE ROW LEVEL SECURITY", "forced=False"),
        ("DROP POLICY apart ON sessions", "no RLS policy"),
        ("ALTER TABLE sessions ALTER COLUMN tenant_id DROP NOT NULL", "NOT NULL"),
        ("ALTER TABLE sessions ADD COLUMN code TEXT UNIQUE", "sessions_code_key"),
        ("GRANT INSERT, UPDATE (code) ON switches TO app_user", "holds UPDATE"),
        ("CREATE TABLE late (id UUID NOT NULL)", "late: RLS must be ENABLEd"),
    ],
)
def test_a_step_that_lets_companies_meet_is_a_finding(step: str, said: str) -> None:
    found = _said(step + ";")
    assert any(said in line for line in found), found


def test_a_table_of_no_company_is_named_or_found() -> None:
    assert [line.split(":")[0] for line in _said(readable=frozenset())] == [
        "public.switches",
        "public.switches",
    ]


def test_a_later_step_that_repairs_a_key_ends_the_finding() -> None:
    bare = "ALTER TABLE sessions ADD CONSTRAINT uq_one UNIQUE (token);"
    assert _said(bare)
    assert _said(bare, "ALTER TABLE sessions DROP CONSTRAINT uq_one;") == []


def test_a_modules_schema_is_judged_by_the_live_rule() -> None:
    company = Company()
    company.read(
        _RIGHT.replace("TABLE sessions", "TABLE mod_x.sessions")
        + "CREATE TABLE mod_x.lines (id UUID NOT NULL, tenant_id UUID NOT NULL,"
        " CONSTRAINT uq_lines UNIQUE (id));",
        "planted",
    )
    found = findings(
        company,
        {"mod_x": (frozenset({"sessions", "lines"}), frozenset())},
        readable=frozenset({"switches"}),
        private=frozenset(),
        both_scopes=frozenset(),
        known=("mod_x.sessions",),
    )
    assert any(line.startswith("mod_x.lines.uq_lines:") for line in found), found
    assert not any(line.startswith("mod_x.sessions:") for line in found)


def test_a_table_of_a_plane_not_chosen_is_said_not_judged() -> None:
    company = Company()
    company.read("CREATE TABLE mod_x.platform_lines (id UUID NOT NULL);", "planted")
    module = {"mod_x": (frozenset[str](), frozenset({"platform_lines"}))}
    assert findings(company, module, readable=_NO, private=_NO, both_scopes=_NO) == []
    assert company.unplaced == ["mod_x.platform_lines"]


def test_a_table_the_reading_lost_is_a_finding(monkeypatch) -> None:
    """A step that stopped, and a changed table nobody made (party_role_grants)."""

    def said() -> list[str]:
        company = Company()
        company.read("ALTER TABLE grants ENABLE ROW LEVEL SECURITY;", "planted")
        found = findings(
            company,
            {"mod_x": (frozenset({"lines"}), _NO)},
            readable=_NO,
            private=_NO,
            both_scopes=_NO,
            models={"grants"},
        )
        return [line.split(":")[0] for line in found]

    assert said() == ["mod_x.lines", "public.grants"]
    monkeypatch.setitem(company_apart.NOT_JUDGED, "mod_x.lines", "judged by hand")
    assert said() == ["public.grants"]


def test_what_is_built_while_it_runs_is_said() -> None:
    company = Company()
    company.read(
        "DO $$ BEGIN EXECUTE format('CREATE POLICY p ON %I USING (true)', t);"
        " END $$;",
        "planted",
    )
    assert len(company.unread) == 1
