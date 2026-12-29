#!/usr/bin/env python3
# script-kind: developer-check
"""The test levels T1 to T4: which files each runs. Standard library only.

    python3 scripts/test_levels.py plan LEVEL      # matrix and counts
    python3 scripts/test_levels.py files LEVEL LANE --shard I --of N
    python3 scripts/test_levels.py gate LEVEL --dir RESULTS --commit SHA
    python3 scripts/test_levels.py case-shards LEVEL
    python3 scripts/test_levels.py chosen RUN [first|then|sets]
    python3 scripts/test_levels.py coverage-report --data JSON --base COMMIT
    python3 scripts/test_levels.py chosen-gate RUN STAGE --dir RESULTS --commit SHA
    python3 scripts/test_levels.py jobs RUN            # the jobs of ``then``
    python3 scripts/test_levels.py job RUN NAME        # the files of one
    python3 scripts/test_levels.py parts RUN           # the jobs beside a list
    python3 scripts/test_levels.py part RUN NAME       # the cases of one
    python3 scripts/test_levels.py steps RUN           # whose database steps
    python3 scripts/test_levels.py verdict RUN --dir RESULTS --commit SHA

``chosen`` is a named list (``RUNS``), for an early look at one road. Every case
of it must pass: nothing may be absent, skipped or left out. R0 is no list: it
takes every database step (``scripts/every_step.py``).

A level is a diagnosis. It is never acceptance: that is the full run of ci.yml.
The files come from the tree, the lanes and the split from ci_shard.py. A file
no rule names is T4, so a new file is never left out.

T1 static, contracts and structure (no database). T2 central tests of shared
capabilities and the smoke walks. T3 database rules, money, relationships, the
M1 to M3 journeys, the reference transaction, every test that starts a small
application of its own and the awaited scenarios. T4 everything else.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import re
import subprocess  # nosec B404 - git, no shell
import sys
import xml.etree.ElementTree as ET  # nosec B405 - our own reports
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

REPO = Path(__file__).resolve().parent.parent


def _ci_shard():
    spec = importlib.util.spec_from_file_location(
        "_ci_shard", Path(__file__).with_name("ci_shard.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ci_shard = _ci_shard()

LEVELS = ("T1", "T2", "T3", "T4")
#: The lanes a level run can start, and how many shards each may use.
SHARDS = {"unit": 3, "integration": 5, "packages": 1}

S = "tests/scenarios/test_"
K = "tests/test_"
#: Smoke walks of M1 to M3.
SMOKE = tuple(
    f"{S}{name}.py"
    for name in (
        "second_factor users_and_roles add_a_customer staff_invoice "
        "payment_is_reversed daily_total_from_sub month_is_closed books_close "
        "staff_application small_invoicing"
    ).split()
)
#: The main scenarios of 29 December that are not all in the line yet.
#: Naming them in SMOKE and REFERENCE is due the day they are joined (a name
#: the tree does not hold is refused there); until then this says so.
AWAITED = tuple(
    f"{S}{name}.py"
    for name in (
        "staff_application small_invoicing books_close "
        "reference_case reference_variations"
    ).split()
)
#: The M0 to M3 journeys, the reference transaction and its variations.
REFERENCE = (
    tuple(
        f"{S}{name}.py"
        for name in (
            "second_factor users_and_roles sign_in_and_joining add_a_customer "
            "staff_invoice invoice_by_hand one_payment_two_invoices "
            "payment_is_reversed daily_total_from_sub totals_pulled "
            "totals_after_restore month_is_closed close_with_banking_off "
            "control_figures total_two_days ledger_read_and_exported needed_fields "
            "import_and_export books_exported total_waits_for_invoice month_end "
            "books_close staff_application small_invoicing "
            "small_invoicing_two_at_once company_and_staff "
            "reference_case reference_variations"
        ).split()
    )
    + tuple(
        f"{K}{name}.py"
        for name in (
            "billing_no_root_pg billing_command_repeats_pg cross_tenant_isolation "
            "billing_isolation customers_isolation totals_after_restore_pg "
            "restored_database_pg"
        ).split()
    )
    # a journal booked once: loaded, typed or received (GROUP 46)
    + (
        f"{S}old_records_loaded.py",
        f"{S}books_by_hand.py",
        "tests/unit/test_whole_journal_from_a_file.py",
        "tests/unit/test_accounting_hand_journals.py",
        "tests/unit/test_accounting_repeats.py",
        f"{K}integration_connection_page_flows_pg.py",
    )
    + (
        "tests/database_cases/test_role_lines_booked.py",
        "tests/database_cases/test_first_booking_of_a_month.py",
        "tests/database_cases/test_kept_around_the_opening.py",
        "tests/database_cases/test_kept_provider_payouts.py",
        "tests/unit/test_command_guards.py",
        "tests/unit/test_same_entry.py",
        "tests/unit/test_books_begin_once.py",
        "tests/unit/test_settled_account.py",
    )
)
#: Early runs of one road, chosen by name. ``then`` starts only when every case
#: of ``first`` has passed, but for those ASIDE names, in the jobs JOBS names,
#: beside each other. ``sets`` goes in jobs that wait only for the database
#: steps. A file the tree does not hold refuses the run, so a list can't be
#: started before what it names is joined.
RUNS: dict[str, dict[str, tuple[str, ...]]] = {
    # the ERP journeys: company and staff, a sale, then the books
    "R1": {
        "first": (
            f"{K}self_composed_reference_app.py",
            "tests/unit/test_composition_books.py",
            "tests/unit/test_steps_name_their_schema.py",
            "tests/unit/test_billing_collection_timing.py",
        ),
        "then": (
            # the server's command that makes the first administrator, as its login
            f"{K}first_administrator_pg.py",
            *(
                f"{S}{name}.py"
                for name in (
                    # 1. company, staff, roles and sign-in
                    *(
                        "staff_application staff_still_to_give users_and_roles "
                        "sign_in_and_joining sign_in_pages second_factor "
                        "joining_and_leaving company_and_staff"
                    ).split(),
                    # 2. the books; the reference transaction needs the invoice
                    *(
                        "small_invoicing small_invoicing_two_at_once books_close "
                        "month_is_closed close_with_banking_off daily_total_from_sub "
                        "totals_pulled total_waits_for_invoice totals_after_restore "
                        "control_figures total_two_days bank_statement_of_three "
                        "loaded_money_files asset_sold_from_use"
                    ).split(),
                    # 3 to 6, buying, expenses, payroll, stock and assets: added
                    # here once chosen (impact/erp-journeys-plan.md)
                )
            ),
        ),
        # every set of modules loads; a set that can't be made is skipped by
        # name, which is red here
        "sets": (f"{K}compositions.py",),
    },
    # the reference transaction, Sub to ERP
    "R2": {
        "first": (
            "tests/unit/test_posting_contracts.py",
            "tests/unit/test_total_check.py",
        ),
        # by itself; its variations are PARTS
        "then": (f"{S}reference_case.py",),
    },
    # customers, their portal and their plans: later
    "R3": {
        "first": (f"{K}self_composed_reference_app.py",),
        "then": (
            "tests/database_cases/test_postpaid_invoiced.py",
            *(
                f"{S}{name}.py"
                for name in (
                    "after_use_invoiced bought_data portal_asks_statement "
                    "portal_pays_online portal_adds_money portal_money_presses "
                    "pay_back_pages prospect_accepts moves_house "
                    "device_stays_away device_charge_taken_back"
                ).split()
            ),
        ),
    },
}
STAGES = ("first", "then", "sets")
#: The database steps, every one, without stopping at the first fault: no pytest
#: and no list of files (`scripts/every_step.py`).
STEPS_RUN = "R0"
#: Whose database steps a run takes, each application in a job of its own; the
#: names are ``every_step.APPLICATIONS``. R0: everything, and what is installed.
#: The others: what their journeys install, before the jobs that wait for it.
#: No journey of R1 installs app/erp yet.
STEPS_OF: dict[str, tuple[str, ...]] = {
    STEPS_RUN: ("everything", "staff", "erp"),
    "R1": ("example", "staff", "staff-invoicing", "staff-people"),
    "R2": ("example",),
}
#: The files of ``then`` that go together in one job, in the order written, each
#: whatever the one before did; every job has a database and a verdict of its
#: own. Not measured: by reading, a file that makes its database and starts the
#: example application takes 5 to 8 minutes, so at most three in a job, about 25
#: against a limit of 105. The two files with the most cases have at most one
#: other beside them. A file no job names goes into ``rest``.
JOBS: dict[str, dict[str, tuple[str, ...]]] = {
    "R1": {
        "first-administrator": (f"{K}first_administrator_pg.py",),
    }
    | {
        job: tuple(f"{S}{name}.py" for name in names.split())
        for job, names in {
            "small-applications": "staff_application company_and_staff",
            "staff": "staff_still_to_give users_and_roles joining_and_leaving",
            "sign-in": "sign_in_and_joining sign_in_pages second_factor",
            "invoicing": "small_invoicing small_invoicing_two_at_once",
            "books": "books_close",
            "month": "month_is_closed close_with_banking_off control_figures",
            "totals": "daily_total_from_sub totals_pulled total_waits_for_invoice",
            "totals-restored": "totals_after_restore total_two_days",
            "loaded": "bank_statement_of_three loaded_money_files asset_sold_from_use",
        }.items()
    },
}
#: The cases of one file that walk too long for one job: each part a job and a
#: database of its own, started whatever another part or the list does. By
#: reading (not measured) a pair of applications takes about 7 minutes; at most
#: three pairs in a part, against a limit of 90 minutes. A case no part names
#: goes into ``rest``, so a new one is never left out.
PARTS: dict[str, tuple[str, dict[str, tuple[str, ...]]]] = {
    "R2": (
        f"{S}reference_variations.py",
        {
            "books": (
                "test_the_reversal_reaches_the_books_first",
                "test_somebody_unauthorised_in_the_books",
                "test_the_month_stays_open_with_vat_on_a_wrong_account",
            ),
            "close": (
                "test_the_month_stays_open_with_a_difference_in_what_is_owed",
                "test_what_comes_after_the_close",
            ),
            "sub": ("test_a_variation_in_the_sub",),
            "interrupted": ("test_an_interrupted_transfer_or_close",),
            "second-company": ("test_the_second_company",),
            "modules": (
                "test_an_optional_module_switched_off",
                "test_accounting_added_later",
            ),
            "restored-erp": (
                "test_a_restored_erp_is_told_again",
                "test_the_sub_says_its_restore",
            ),
            "restored-sub": ("test_a_restored_sub_goes_on",),
        },
    ),
}
REST = "rest"
#: Cases of a file of ``first`` that no journey needs: whether the database's
#: tables keep companies apart says nothing about a step or a start. They run in
#: a job of their own beside the journeys, which don't wait for them; a red one
#: makes the verdict red as before. A case not named here stays in ``first``.
#: R3 has no such job: it takes no database steps for one to wait for.
ASIDE: dict[str, tuple[str, dict[str, tuple[str, ...]]]] = {
    "R1": (
        f"{K}self_composed_reference_app.py",
        {"isolation": ("test_tenant_tables_are_isolated",)},
    ),
}
#: The sets of modules, each loaded in a process of its own, go in this many jobs
#: (`tests/test_compositions.py` takes one part). 641 sets on 29 December. On a
#: busy Mac one without a module took 50 seconds, switched off 65, switched off
#: and on again 130, there are 106 of each; the others 3 to 17. Together about 8
#: hours, 25 minutes in each job.
SETS = "sets"
SETS_IN = 20
#: Central tests of each shared capability, by file name.
CAPABILITIES = (
    # document CRUD
    r"test_(doctype|record_(kind|buttons|definitions|action|mentions|comments|as_it_stood|files|file_rights|telling|line_to_come|numbers_one|ids_handed|forms|boxes|defaults)|resource|list_|declared_pages|every_kind|concurrent_edit|bulk)",
    # compulsory fields
    r"test_(needed|needs|still_missing|required_(field|setting)|record_default|write_rules|compulsory)",
    # relationships
    r"test_(relationship|in_use|doctype_relationship|compositions)",
    # permissions
    r"test_(permission|route_guard|role_|rights|command_guard|action_role|access_admin|walk_rights|nobody|every_action)",
    # separation of companies
    r"test_(tenant|rls|cross_tenant|session_(scope|provenance)|list_reader_isolation|single_tenant|transaction_isolation)|definer_pg_temp",
    # accounting posting
    r"test_(accounting_(draft|posted|posting|maintenance|ledger|books|booked|control|total|roles)|posting|ledger|money_check|booking|bulk_booking)",
    # doing things once
    r"test_(idempotenc|command_(repeat|kit|no_root|guards)|double_send|bulk_each_two|record_ids_handed)",
    # imports and exports
    r"test_(import(s)?($|_(?!rule|partition))|export|dataset|tabular)",
    # lifecycle and approvals
    r"test_(approval|lifecycle|step_|steps_|state_check|recycle|records_bin|retiring|module_removal|doctype_status|concurrent_move|records_lifecycle)",
)  # fmt: skip
RULES = re.compile(
    r"migration|upgrade|released|rls|isolation|definer|database|schema"
    r"|append_only|canary|restored"
)
MONEY = re.compile(
    r"billing|accounting|payment|money|payable|banking|relationship|composition"
    r"|posting|ledger|totals"
)
DB_NAMES = re.compile(
    r"^(TEST_(MIGRATION_|PLATFORM_)?DATABASE_URL|TEST_DATABASE_\w+"
    r"|IDENTITY_\w+_DATABASE_URL|AUDIT_RECORD_PG_URL)$"
)
#: What starts a small application of its own, beside the sets in
#: tests/composition_*.py: the staff application and the ERP, and the roads that
#: walk one.
STAFF_APP = re.compile(r"app\.(staff|erp)(\.\w+)*(:\w+)?")
ROADS = ("tests/scenarios/staff_road.py", "tests/scenarios/reference_road.py")
DB_FIXTURES = frozenset(
    "database admin_engine admin_session app_engine world shared_world cast "
    "scratch engines".split()
)


@cache
def _tree(repo: Path, name: str) -> ast.Module:
    return ast.parse((repo / name).read_text(encoding="utf-8"))


@cache
def _said(repo: Path, name: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(every module name the import statements say, every whole text written),
    in one reading of the file."""
    modules: list[str] = []
    texts: list[str] = []
    for node in ast.walk(_tree(repo, name)):
        if isinstance(node, ast.Import):
            modules += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules += [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            texts.append(node.value)
    return tuple(modules), tuple(texts)


def _imports(repo: Path, name: str) -> tuple[str, ...]:
    """Every module name this file's import statements say."""
    return _said(repo, name)[0]


def _texts(repo: Path, name: str) -> tuple[str, ...]:
    """Every whole text written in this file."""
    return _said(repo, name)[1]


def _helpers(repo: Path, name: str, *, tests_too: bool = False) -> list[str]:
    """The test helper files this file imports directly; ``tests_too``: the
    test files it imports from, as well."""
    found = []
    for module in _imports(repo, name):
        path = module.replace(".", "/") + ".py"
        for candidate in (path, f"{Path(name).parent.as_posix()}/{path}"):
            if (
                "tests" in candidate.split("/")[:-1]
                and (repo / candidate).is_file()
                and (tests_too or not candidate.rsplit("/", 1)[1].startswith("test_"))
            ):
                found.append(candidate)
    return found


@cache
def needs_database(name: str, repo: Path = REPO) -> bool:
    if name.startswith(("tests/scenarios/", "tests/database_cases/")):
        return True
    for file in (name, *_helpers(repo, name)):
        for node in ast.walk(_tree(repo, file)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if DB_NAMES.match(node.value):
                    return True
            elif file == name and isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                if {a.arg for a in node.args.args} & DB_FIXTURES:
                    return True
    return False


@cache
def _small_application_names(repo: Path) -> frozenset[str]:
    """Every way such a file is named: imported, run with `-m`, or by its path.
    Only a whole text counts, so a word in a docstring is none, and only a file
    that is there, so another module's `composition_...` is none."""
    found = [
        p.relative_to(repo).as_posix() for p in repo.glob("tests/composition_*.py")
    ]
    names = set()
    for path in (*found, *ROADS):
        module = path.removesuffix(".py").replace("/", ".")
        stem = module.rsplit(".", 1)[1]
        names |= {path, module, stem, f"{stem}.py"}
    return frozenset(names)


@cache
def _names_small_application(repo: Path, file: str) -> bool:
    """The file itself imports one, or names one as a whole text."""
    said = (*_imports(repo, file), *_texts(repo, file))
    names = _small_application_names(repo)
    return any(word in names or STAFF_APP.fullmatch(word) for word in said)


@cache
def _imported_tests(repo: Path, file: str) -> tuple[str, ...]:
    return tuple(_helpers(repo, file, tests_too=True))


@cache
def starts_small_application(name: str, repo: Path = REPO) -> bool:
    """Read from the file and everything under tests/ that it imports, however
    far: an import of a small application, or its name as a whole text (a
    process of its own is named so)."""
    seen, waiting = set(), [name]
    while waiting:
        file = waiting.pop()
        if file in seen:
            continue
        seen.add(file)
        if _names_small_application(repo, file):
            return True
        waiting += _imported_tests(repo, file)
    return False


_APPLICATION = re.compile(r"app\.(\w+)(\.\w+)*(:\w+)?")


@cache
def _applications_named(repo: Path, file: str) -> frozenset[str]:
    """The applications this one file imports or names as a whole text."""
    written = (repo / file).read_text(encoding="utf-8")
    if "app" not in written and "composition_" not in written:
        return frozenset()
    held = set()
    for word in (*_imports(repo, file), *_texts(repo, file)):
        if found := _APPLICATION.fullmatch(word):
            folder = found[1]
            own = (repo / "app" / folder / "assembly.py").is_file()
            held.add(f"app.{folder}" if own else "app")
        elif word in _small_application_names(repo):
            stem = word.removesuffix(".py").replace("/", ".").rsplit(".", 1)[-1]
            held.add(stem)
    return frozenset(held)


def configuration_of(name: str, repo: Path = REPO) -> str:
    """The applications a test file starts, read as `starts_small_application`
    reads them: ``app.<x>`` for a folder of app/, ``app`` for the reference one,
    a ``composition_...`` of its own; ``bare``: none."""
    held: set[str] = set()
    seen, waiting = set(), [name]
    while waiting:
        file = waiting.pop()
        if file not in seen:
            seen.add(file)
            held |= _applications_named(repo, file)
            waiting += _imported_tests(repo, file)
    return "+".join(sorted(held)) or "bare"


def unnamed_scenarios(repo: Path = REPO) -> list[str]:
    """Findings: a scenario in neither SMOKE nor REFERENCE that starts a small
    application (its level is right by rule; somebody still has to say whether
    it is early feedback), or that is awaited in them."""
    named = {*SMOKE, *REFERENCE}
    return [
        name
        for name in ci_shard.all_test_files(repo)
        if name.startswith("tests/scenarios/")
        and name not in named
        and (name in AWAITED or starts_small_application(name, repo))
    ]


def level_of(name: str, repo: Path = REPO) -> str:
    level = _level_by_name(name, repo)
    if level == "T4" and (name in AWAITED or starts_small_application(name, repo)):
        return "T3"
    return level


@cache
def _level_by_name(name: str, repo: Path) -> str:
    base = name.rsplit("/", 1)[1]
    if name in SMOKE:
        return "T2"
    database = needs_database(name, repo)
    scenario = name.startswith("tests/scenarios/")
    if database and RULES.search(base):
        return "T3"
    if name in REFERENCE or (database and MONEY.search(base) and not scenario):
        return "T3"
    if name.startswith("tests/architecture/") and not database:
        return "T1"
    if (not scenario or "needed" in name) and any(
        re.search(pattern, base) for pattern in CAPABILITIES
    ):
        return "T3" if database else "T2"
    return "T4"


def plan(level: str, repo: Path = REPO) -> tuple[dict[str, list[str]], list[str]]:
    """(files of the level by lane, files a level run cannot start)."""
    if level not in (*LEVELS, "all"):
        raise ValueError(f"a level is one of all, {', '.join(LEVELS)}: {level!r}")
    absent = sorted(n for n in {*SMOKE, *REFERENCE} if not (repo / n).is_file())
    if absent:
        raise ValueError(f"a level names files the tree does not hold: {absent}")
    taken: dict[str, list[str]] = {}
    left_out = []
    for lane, files in ci_shard.lanes(repo).items():
        held = [n for n in files if level in ("all", level_of(n, repo))]
        if lane in ("unit", "integration", "packages"):
            run = lane
        elif lane.startswith("packages/"):
            # in a level run the package lane takes what has its own job too
            run = "packages"
        else:
            left_out += held
            continue
        if held:
            taken.setdefault(run, []).extend(held)
    return {lane: sorted(files) for lane, files in taken.items()}, sorted(left_out)


def recorded_times(lane: str, files: list[str]) -> str:
    """What the weights file says of these files. One with no recorded time is
    unmeasured (or took under a second): no average stands in for it."""
    weights = ci_shard.load_weights(lane) if lane in ci_shard.LANES else {}
    held = [weights[name] for name in files if name in weights]
    return (
        f"recorded time {round(sum(held))} s over {len(held)} files, "
        f"{len(files) - len(held)} unmeasured"
    )


def shards(lane: str, files: list[str], repo: Path = REPO) -> list[list[str]]:
    """The level's files of one lane, split as the full run splits."""
    weights: dict[str, float] = {}
    if lane in ci_shard.LANES:
        weights = ci_shard.load_weights(lane)
    count = min(SHARDS[lane], len(files))
    if not count:
        return []
    parts = ci_shard.split(files, weights, count)
    if lane in ci_shard.LANES:
        return [sorted(p, key=lambda f: ci_shard.run_order(lane, f)) for p in parts]
    return parts


def matrix(level: str, repo: Path = REPO) -> list[dict]:
    rows = []
    for lane, files in plan(level, repo)[0].items():
        parts = shards(lane, files, repo)
        for number, held in enumerate(parts, 1):
            database = lane != "unit" and any(needs_database(n, repo) for n in held)
            rows.append(
                {
                    "lane": lane,
                    "shard": number,
                    "of": len(parts),
                    "database": database,
                }
            )
    return rows


def case_shards(level: str, repo: Path = REPO) -> tuple[list[int], int]:
    """(the integration shards of the level that must hand in relationship
    results, how many integration shards it has)."""
    parts = shards("integration", plan(level, repo)[0].get("integration", []), repo)
    return ci_shard.recording_shards(parts, repo), len(parts)


def gate(level: str, results: Path, commit: str, repo: Path = REPO) -> list[str]:
    """Return problems; empty means every planned file ran a case in a marked
    report and every skip says why."""
    reports = sorted(results.rglob("*junit*.xml"))
    if not reports:
        return ["no junit report was found"]
    problems = _unmarked(reports, commit)
    planned = [name for held in plan(level, repo)[0].values() for name in held]
    found, not_run = ci_shard.judge_files(planned, reports, repo)
    own_job = [f"{name}: own job of the full run" for name in plan(level, repo)[1]]
    ci_shard.tell_skips(reports)
    ci_shard.tell_not_run(not_run + own_job + ci_shard.not_made(repo))
    return problems + found


def chosen(run: str, stage: str | None = None, repo: Path = REPO) -> list[str]:
    """The files of a named list, one stage or both."""
    if run not in RUNS or stage not in (None, *STAGES):
        raise ValueError(f"no such list: {run!r} {stage or ''}")
    every = [name for held in STAGES for name in RUNS[run].get(held, ())]
    if absent := [n for n in every if not (repo / n).is_file()]:
        raise ValueError(f"{run} names files the tree does not hold: {absent}")
    held = every if stage is None else list(RUNS[run].get(stage, ()))
    # pytest given no file would run the whole tree
    if not held:
        raise ValueError(f"{run} has no file in {stage!r}")
    return held


def jobs_of(run: str, repo: Path = REPO) -> dict[str, list[str]]:
    """Job to the files of ``then`` it runs; together every one, once."""
    files = chosen(run, "then", repo)
    named = JOBS.get(run, {})
    said = [name for names in named.values() for name in names]
    if gone := sorted(set(said) - set(files)):
        raise ValueError(f"{run} gives a job files its list does not name: {gone}")
    if len(said) != len(set(said)) or REST in named:
        raise ValueError(f"{run} names a file or the job {REST!r} twice")
    out = {job: list(names) for job, names in named.items()}
    if rest := [name for name in files if name not in said]:
        out[REST] = rest
    return out


def beside(run: str, repo: Path = REPO) -> dict[str, list[str]]:
    """What pytest is given in each job that waits for the plan only: the parts
    of a long file, the sets of modules, and what no journey waits for."""
    out = {
        part: [f"{PARTS[run][0]}::{name}" for name in names]
        for part, names in parts_of(run, repo).items()
    }
    aside = {
        part: [f"{ASIDE[run][0]}::{name}" for name in names]
        for part, names in aside_of(run, repo).items()
    }
    return out | sets_of(run, repo) | aside


def aside_of(run: str, repo: Path = REPO) -> dict[str, list[str]]:
    """Part to the cases of ``first`` it runs beside the journeys."""
    if run not in ASIDE:
        return {}
    file, named = ASIDE[run]
    if file not in chosen(run, "first", repo):
        raise ValueError(f"{run} puts aside {file}, which its first stage lacks")
    held = ci_shard._test_names(repo / file)
    said = [name for names in named.values() for name in names]
    if gone := sorted(set(said) - held):
        raise ValueError(f"{run} names cases {file} does not hold: {gone}")
    if len(said) != len(set(said)) or not all(named.values()):
        raise ValueError(f"{run} puts a case aside twice, or none")
    if not held - set(said):
        raise ValueError(f"{run} leaves no case of {file} in its first stage")
    return {part: list(names) for part, names in named.items()}


def waited_for(run: str, repo: Path = REPO) -> dict[str, set[str]]:
    """File of ``first`` to the cases the journeys wait for: all but ASIDE's."""
    aside = {name for names in aside_of(run, repo).values() for name in names}
    return {
        file: ci_shard._test_names(repo / file)
        - (aside if run in ASIDE and file == ASIDE[run][0] else set())
        for file in chosen(run, "first", repo)
    }


def first_given(run: str, repo: Path = REPO) -> list[str]:
    """What pytest is given in the first job: each file, less what goes aside."""
    return chosen(run, "first", repo) + [
        f"--deselect={ASIDE[run][0]}::{name}"
        for names in aside_of(run, repo).values()
        for name in names
    ]


def sets_of(run: str, repo: Path = REPO) -> dict[str, list[str]]:
    if not RUNS[run].get(SETS):
        return {}
    files = chosen(run, SETS, repo)
    return {f"{SETS}-{at}-of-{SETS_IN}": files for at in range(1, SETS_IN + 1)}


def parts_of(run: str, repo: Path = REPO) -> dict[str, list[str]]:
    """Part to the test functions it runs; together every one of the file."""
    if run not in RUNS:
        raise ValueError(f"no such list: {run!r}")
    if run not in PARTS:
        return {}
    file, named = PARTS[run]
    if not (repo / file).is_file():
        raise ValueError(f"{run} names files the tree does not hold: {[file]}")
    held = ci_shard._test_names(repo / file)
    said = [name for names in named.values() for name in names]
    if gone := sorted(set(said) - held):
        raise ValueError(f"{run} names cases {file} does not hold: {gone}")
    if len(said) != len(set(said)) or REST in named:
        raise ValueError(f"{run} names a case or the part {REST!r} twice")
    out = {part: list(names) for part, names in named.items()}
    if rest := sorted(held - set(said)):
        out[REST] = rest
    return out


#: How pytest ends when it ran to its end: all passed, or some failed.
FINISHED = ("0", "1")


def _judged(
    run: str, repo: Path = REPO
) -> list[tuple[str, list[str], dict[str, set[str]]]]:
    """(folder, its files, the only cases it runs of one) of each job judged."""
    held: list[tuple[str, list[str], dict[str, set[str]]]] = []
    if RUNS[run].get("first"):
        held.append(("first", chosen(run, "first", repo), waited_for(run, repo)))
    if RUNS[run].get("then"):
        held += [
            (f"then-{job}", files, {}) for job, files in jobs_of(run, repo).items()
        ]
    held += [(f"part-{name}", files, {}) for name, files in sets_of(run, repo).items()]
    held += [
        (f"part-{part}", [file], {file: set(names)})
        for file, parts in (
            (PARTS.get(run, ("",))[0], parts_of(run, repo)),
            (ASIDE.get(run, ("",))[0], aside_of(run, repo)),
        )
        for part, names in parts.items()
    ]
    return held


class Job(NamedTuple):
    """One job a run is made of. ``given``: what its pytest is given; nothing:
    it takes the database steps and runs no case."""

    name: str
    given: tuple[str, ...] = ()
    files: tuple[str, ...] = ()
    #: File to the only test functions it runs of it; not named: all.
    only: Mapping[str, set[str]] = MappingProxyType({})
    database: bool = True


def declared(level: str, repo: Path = REPO) -> list[Job]:
    """Every job of a run. One that hands nothing in: the run is incomplete."""
    if level not in RUNS:
        parts = {
            lane: shards(lane, f, repo) for lane, f in plan(level, repo)[0].items()
        }
        return [
            Job(f"{lane}-{n}", held, held, database=bool(row["database"]))
            for row in matrix(level, repo)
            for lane, n in ((str(row["lane"]), int(row["shard"])),)
            for held in (tuple(parts[lane][n - 1]),)
        ]
    given = {"first": first_given(level, repo)} if RUNS[level].get("first") else {}
    aside = beside(level, repo)
    given |= {f"part-{part}": words for part, words in aside.items()}
    # as the workflow has it: the steps are taken for what waits on them
    steps = STEPS_OF.get(level, ()) if aside else ()
    return [Job(f"steps-{name}") for name in steps] + [
        Job(name, tuple(given.get(name, files)), tuple(files), only)
        for name, files, only in _judged(level, repo)
    ]


def verdict(
    run: str, results: Path, commit: str, repo: Path = REPO
) -> list[tuple[str, str, list[str]]]:
    """(its folder, "passed", "not passed" or "no verdict", why), for the first
    stage, each job of the journeys and each part beside them. The step
    writes how pytest ended into ``exit`` after it; a job that was cut off has
    not, and what report it left holds some of the cases only."""
    out = []
    for name, files, only in _judged(run, repo):
        ended = results / name / "exit"
        code = ended.read_text().strip() if ended.is_file() else ""
        if code not in FINISHED:
            why = f"pytest ended with {code}" if code else "it did not run to its end"
            out.append((name, "no verdict", [why]))
            continue
        try:
            problems = chosen_problems(files, results / name, commit, repo, only)
        except ET.ParseError:
            out.append((name, "no verdict", ["its report can't be read"]))
            continue
        if code != "0" and not problems:
            problems = [f"pytest ended with {code}"]
        out.append((name, "not passed" if problems else "passed", problems))
    return out


def chosen_problems(
    files: list[str],
    results: Path,
    commit: str,
    repo: Path = REPO,
    only: Mapping[str, set[str]] | None = None,
) -> list[str]:
    """Empty means every test function of every file (``only``: these, of the
    files it names) ran and every case passed."""
    reports = sorted(results.rglob("*junit*.xml"))
    if not reports:
        return ["no junit report was found"]
    problems = _unmarked(reports, commit)
    for name, cases in ci_shard.cases_by_file(files, reports).items():
        for case in cases:
            for how in ("skipped", "failure", "error"):
                if (found := case.find(how)) is not None:
                    problems.append(
                        f"{name}::{case.get('name', '')}: {how}: "
                        f"{(found.get('message') or '').strip()[:200]}"
                    )
        seen = {c.get("name", "").split("[", 1)[0] for c in cases}
        wanted = (only or {}).get(name)
        if wanted is None:
            wanted = ci_shard._test_names(repo / name)
        if missing := sorted(wanted - seen):
            problems.append(f"{name}: did not run: {missing}")
        elif not cases:
            problems.append(f"{name}: ran no case")
    return problems


def _unmarked(reports: list[Path], commit: str) -> list[str]:
    problems = []
    for report in reports:
        root = ET.parse(report).getroot()  # noqa: S314  # nosec B314 - our own CI junit
        marks = {
            p.get("value")
            for p in root.findall(".//testsuite/properties/property")
            if p.get("name") == "commit"
        }
        if marks != {commit} and (marks or not _handed_in(report, commit)):
            problems.append(f"{report.name}: not marked with {commit}")
    return problems


def _handed_in(report: Path, commit: str) -> bool:
    """Whether the job's own record (``component_register.py begin`` and ``end``)
    stands for a report without a mark. pytest given a part of a file (``::``,
    --deselect) never marks its report (``dotmac_commit_mark``), and a list may
    declare such a part. The record says what the mark says: this commit without
    changes before and after, and every case listed beforehand has run."""
    for path in report.parent.glob("job-*.json"):
        try:
            said = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if (
            isinstance(said, dict)
            and said.get("commit") == commit
            and said.get("exit") in FINISHED
            and said.get("collected") == 0
            and said.get("expected")
            and said.get("missing") == []
            and any("::" in word for word in said.get("given", ()))
            and said.get("reports", {}).get(report.name)
            == hashlib.sha256(report.read_bytes()).hexdigest()
        ):
            return True
    return False


SOURCE = re.compile(r"^packages/[^/]+/src/.+\.py$")


def _git(repo: Path, *words: str) -> str:
    return subprocess.run(  # nosec B603 - fixed program
        ["git", "-C", str(repo), *words],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def coverage_report(data: Path, base: str, repo: Path = REPO) -> str:
    """Line and branch coverage of the ``packages/*/src`` files changed since
    ``base``, as a table. It shows; nothing is refused by it."""
    commit = _git(
        repo, "rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"
    )
    changed = [
        name
        for name in _git(
            repo, "diff", "--name-only", "--diff-filter=d", commit, "HEAD", "--"
        ).splitlines()
        if SOURCE.match(name)
    ]
    held = json.loads(data.read_text(encoding="utf-8"))["files"]
    rows = [
        f"Coverage of the source files changed since {commit[:10]}: {len(changed)}. "
        "Lines run at import count.",
        "",
        "| File | Lines | Branches |",
        "|---|---:|---:|",
    ]
    total = [0, 0, 0, 0]
    for name in sorted(changed):
        if name not in held:
            rows.append(f"| {name} | never loaded | - |")
            continue
        said = held[name]["summary"]
        figures = [
            said["covered_lines"],
            said["num_statements"],
            said.get("covered_branches", 0),
            said.get("num_branches", 0),
        ]
        total = [a + b for a, b in zip(total, figures, strict=True)]
        rows.append(
            f"| {name} | {figures[0]}/{figures[1]} | {figures[2]}/{figures[3]} |"
        )
    rows.append(
        f"| Loaded files together | {total[0]}/{total[1]} | {total[2]}/{total[3]} |"
    )
    return "\n".join(rows)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "files", "gate", "case-shards"):
        command = sub.add_parser(name)
        command.add_argument("level")
        if name == "files":
            command.add_argument("lane", choices=sorted(SHARDS))
            command.add_argument("--shard", type=int, required=True, help="1-based")
            command.add_argument("--of", type=int, required=True)
        if name == "gate":
            command.add_argument("--dir", type=Path, required=True)
            command.add_argument("--commit", required=True)
    for name in ("chosen", "chosen-gate"):
        command = sub.add_parser(name)
        command.add_argument("run")
        command.add_argument("stage", nargs="?" if name == "chosen" else None)
        if name == "chosen-gate":
            command.add_argument("--dir", type=Path, required=True)
            command.add_argument("--commit", required=True)
            command.add_argument("--job")
    for name in ("jobs", "parts", "steps"):
        sub.add_parser(name).add_argument("run")
    for name in ("job", "part"):
        command = sub.add_parser(name)
        command.add_argument("run")
        command.add_argument("name")
    command = sub.add_parser("verdict")
    command.add_argument("run")
    command.add_argument("--dir", type=Path, required=True)
    command.add_argument("--commit", required=True)
    report = sub.add_parser("coverage-report")
    report.add_argument("--data", type=Path, required=True)
    report.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    if args.cmd == "coverage-report":
        try:
            print(coverage_report(args.data, args.base))
        except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"Coverage was not measured: {exc}")
        return 0
    try:
        if args.cmd == "chosen":
            given = chosen(args.run, args.stage)
            print("\n".join(first_given(args.run) if args.stage == "first" else given))
            return 0
        if args.cmd in ("jobs", "parts"):
            names = list((jobs_of if args.cmd == "jobs" else beside)(args.run))
            print(f"{args.cmd}={json.dumps(names) if names else ''}")
            return 0
        if args.cmd == "steps":
            if args.run not in (STEPS_RUN, *RUNS):
                raise ValueError(f"no such run: {args.run!r}")
            whose = STEPS_OF.get(args.run)
            print(f"steps={json.dumps(whose) if whose else ''}")
            return 0
        if args.cmd in ("job", "part"):
            found = (jobs_of if args.cmd == "job" else beside)(args.run)
            if args.name not in found:
                raise ValueError(f"{args.run} has no {args.cmd} {args.name!r}")
            print("\n".join(found[args.name]))
            return 0
        if args.cmd == "verdict":
            rows = verdict(args.run, args.dir, args.commit)
            print(f"{args.run} at {args.commit}\n\n| Part | Verdict |\n|---|---|")
            for name, said, why in rows:
                print(f"| {name} | **{said}** |")
                for line in why:
                    print(f"{name}: {line}", file=sys.stderr)
            return 0 if all(said == "passed" for _, said, _ in rows) else 1
        if args.cmd == "chosen-gate":
            files = chosen(args.run, args.stage)
            only = waited_for(args.run) if args.stage == "first" else None
            if args.job is not None:
                if args.stage != "then" or args.job not in jobs_of(args.run):
                    raise ValueError(f"{args.run} has no job {args.job!r}")
                files = jobs_of(args.run)[args.job]
            problems = chosen_problems(files, args.dir, args.commit, only=only)
            ci_shard.tell_not_run(ci_shard.not_made())
            for problem in problems:
                print(problem, file=sys.stderr)
            if not problems:
                said = f"{args.run} {args.stage} {args.job or ''}".strip()
                print(f"{said}: every case passed at {args.commit}")
            return 1 if problems else 0
        if args.cmd == "case-shards":
            numbers, count = case_shards(args.level)
            print(f"expect={' '.join(map(str, numbers))}")
            print(f"count={count}")
            return 0
        if args.cmd == "plan":
            held, left_out = plan(args.level)
            for lane, files in held.items():
                print(f"{args.level} {lane}: {len(files)} files", file=sys.stderr)
                print(f"{args.level} {lane}: {recorded_times(lane, files)}",
                      file=sys.stderr)  # fmt: skip
            for name in unnamed_scenarios():
                print(f"FINDING: a scenario still to be named: {name}",
                      file=sys.stderr)  # fmt: skip
            for line in ci_shard.not_made():
                print(f"NOT RUN {line}", file=sys.stderr)
            for name in left_out:
                print(f"not in a level run (own job of the full run): {name}",
                      file=sys.stderr)  # fmt: skip
            rows = matrix(args.level)
            if not rows:
                raise ValueError(f"{args.level} holds no file")
            print(f"matrix={json.dumps(rows, separators=(',', ':'))}")
            return 0
        if args.cmd == "files":
            parts = shards(args.lane, plan(args.level)[0].get(args.lane, []))
            if len(parts) != args.of or not 1 <= args.shard <= args.of:
                raise ValueError(f"{args.lane} has {len(parts)} shards")
            print("\n".join(parts[args.shard - 1]))
            return 0
        problems = gate(args.level, args.dir, args.commit)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(f"{args.level}: every planned file ran in a report of {args.commit}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
