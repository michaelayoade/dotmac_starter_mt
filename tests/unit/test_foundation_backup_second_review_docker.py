"""The second review's restore findings, through the command line alone.

All data is made up; every container is removed by its own name.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import pytest
from dotmac_deployment_foundation import cli

from tests.unit import test_foundation_backup_review_docker as review
from tests.unit.test_foundation_dataset_backup_docker import (
    IMAGE,
    REQUIRED,
    _docker,
    _psql,
    _start,
    _usable,
)

pytestmark = [
    pytest.mark.skipif(
        not REQUIRED and not _usable(),
        reason=f"run docker_images/run.sh: needs {IMAGE}",
    ),
    pytest.mark.usefixtures("signing"),
]
Shop = review.Shop
shop = review.shop

SECOND = """
CREATE ROLE radius LOGIN;
CREATE DATABASE radius OWNER radius;
\\c radius
CREATE TABLE public.checks (id int);
INSERT INTO public.checks VALUES (1), (2);
"""


@pytest.fixture
def new() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _two(shop_: Shop, container: str) -> None:
    head = (
        f'[backup]\nname = "{shop_.product}"\n'
    )  # fmt: skip
    body = "".join(
        f'[[backup.datasets]]\ncode = "{code}"\nkind = "postgres"\n'
        "retention_days = 7\nkeep_last = 3\n[backup.datasets.server]\n"
        f'container = "{container}"\ndatabase = "{database}"\n'
        f'not_empty = ["{table}"]\n'
        for code, database, table in (
            ("primary", "shop", "public.people"),
            ("radius", "radius", "public.checks"),
        )
    )
    (shop_.tmp / "backup.toml").write_text(head + body)


def _cli(shop_: Shop, command: str, *extra: str) -> int:
    try:
        return cli.main(
            [
                "--descriptor",
                str(shop_.tmp / "backup.toml"),
                command,
                "--environment",
                "test",
                "--root",
                str(shop_.tmp / "runs"),
                "--docker-bin",
                review.DOCKER,
                "--execute",
                *extra,
            ]  # fmt: skip
        )
    except SystemExit as refused:
        return int(refused.code or 0)


def _value(container: str, database: str, sql: str) -> str:
    done = _docker(
        "exec", container, "psql", "-U", "postgres", "-d", database, "-Atc", sql
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _two_runs(shop_: Shop) -> None:
    _psql(shop_.container, SECOND)
    _two(shop_, shop_.container)
    for code in ("primary", "radius"):
        assert _cli(shop_, "backup-run", "--dataset", code, "--reserve-mb", "1") == 0


def test_n1_every_database_of_a_server_is_restored_in_one_run(
    shop: Shop, new: str
) -> None:
    _two_runs(shop)
    _two(shop, new)

    assert _cli(shop, "backup-restore", "--secrets-dir", str(shop.tmp / "s")) == 0

    assert _value(new, "shop", "SELECT count(*) FROM public.people") == "3000"
    assert _value(new, "radius", "SELECT count(*) FROM public.checks") == "2"
    assert (shop.tmp / "s" / "radius").stat().st_mode & 0o777 == 0o600


def test_n1_one_database_joins_a_server_that_holds_another(
    shop: Shop, new: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _two_runs(shop)
    _two(shop, new)
    one = ("backup-restore", "--secrets-dir", str(shop.tmp / "s"), "--dataset")

    assert _cli(shop, *one, "primary") == 0
    assert _cli(shop, *one, "radius") == 0
    assert _value(new, "radius", "SELECT count(*) FROM public.checks") == "2"

    # The same database, now filled, is refused and left alone.
    capsys.readouterr()
    assert _cli(shop, *one, "radius") != 0
    assert "not empty" in "".join(capsys.readouterr())


def test_n3_a_held_run_is_passed_over_and_used_only_by_name_with_a_reason(
    shop: Shop, new: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert shop.run() == 0
    _psql(shop.container, "\\c shop\nDELETE FROM public.people WHERE id > 1;")
    assert shop.run() != 0
    held = sorted(shop.folder.glob("*.dmbackup.json"))[-1].name

    capsys.readouterr()
    assert shop.rehearse() == 0
    assert "not taken" in capsys.readouterr().out
    assert cli.main(shop.arguments("backup-rehearse", "--run", held)) != 0
    assert (
        cli.main(
            shop.arguments("backup-rehearse", "--run", held, "--accept-held", "checked")
        )
        != 0
    )
    record = json.loads(
        (shop.folder / held.replace(".dmbackup.json", ".rehearsal.json")).read_text()
    )
    assert record["outcome"] == "held" and record["held_reason"] == "checked"

    source, shop.container = shop.container, new
    shop.describe()
    shop.container = source
    restore = ("backup-restore", "--secrets-dir", str(shop.tmp / "s"))
    assert cli.main(shop.arguments(*restore)) == 0
    assert _value(new, "shop", "SELECT count(*) FROM public.people") == "3000"


@pytest.mark.parametrize(
    "value",
    [
        "INSERT INTO public.notes (body) VALUES ('gAAAA' || repeat('b', 90));",
        "ALTER TABLE public.notes ADD codes text[]; INSERT INTO public.notes (codes)"
        " VALUES (ARRAY['x', 'gAAAA' || repeat('b', 90)]);",
        "INSERT INTO public.notes (extra) VALUES "
        "(jsonb_build_array('gAAAA' || repeat('b', 90)));",
    ],
    ids=["bare", "in a text list", "in a JSON list"],
)
def test_n4_a_bare_encrypted_value_is_found_and_reported(
    shop: Shop, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _psql(shop.container, f"\\c shop\n{value}")
    shop.run()
    capsys.readouterr()

    assert shop.rehearse() != 0
    assert "does not declare" in "".join(capsys.readouterr())


def test_s1_an_emptied_work_queue_is_not_a_hold(shop: Shop) -> None:
    _psql(
        shop.container,
        "\\c shop\nCREATE TABLE public.queue AS SELECT generate_series(1, 1500) i;",
    )
    assert shop.run() == 0
    _psql(shop.container, "\\c shop\nDELETE FROM public.queue;")

    assert shop.run() == 0
