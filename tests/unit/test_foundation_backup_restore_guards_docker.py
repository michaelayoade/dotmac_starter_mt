"""A restore never goes back to the server its run came from, never changes a
role that another product's server already holds, never overwrites a secret
file, and counts more than tables and functions as content."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from dotmac_deployment_foundation import cli
from dotmac_deployment_foundation import dataset_backup as capture

from tests.unit import test_foundation_backup_review_docker as review

pytestmark = review.pytestmark
_docker, _psql, _start = review._docker, review._psql, review._start

SEED = """
CREATE ROLE shop_owner NOLOGIN;
CREATE ROLE web LOGIN;
GRANT shop_owner TO web;
\\c shop
CREATE TABLE public.people (id int PRIMARY KEY);
INSERT INTO public.people SELECT generate_series(1, 3000);
"""


@pytest.fixture
def shop(tmp_path: Path) -> Iterator[review.Shop]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        _psql(name, "CREATE DATABASE shop;\n" + SEED)
        made = review.Shop(tmp_path, name)
        assert made.run() == 0
        yield made
    finally:
        _docker("rm", "-f", "-v", name)


@pytest.fixture
def new() -> Iterator[str]:
    name = f"dmbk-test-{uuid.uuid4().hex[:12]}"
    try:
        _start(name)
        yield name
    finally:
        _docker("rm", "-f", "-v", name)


def _value(container: str, sql: str, database: str = "postgres") -> str:
    done = _docker(
        "exec", container, "psql", "-U", "postgres", "-d", database, "-Atc", sql
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _restore(shop: review.Shop, container: str) -> int:
    source, shop.container = shop.container, container
    shop.describe()
    shop.container = source
    arguments = shop.arguments("backup-restore", "--secrets-dir", str(shop.tmp / "s"))
    try:
        return cli.main(arguments)
    except SystemExit as refused:
        return int(refused.code or 0)


def _databases(container: str) -> str:
    return _value(container, "SELECT datname FROM pg_database WHERE NOT datistemplate")


def test_the_server_the_run_came_from_is_refused(
    shop: review.Shop, capsys: pytest.CaptureFixture[str]
) -> None:
    _psql(shop.container, "DROP DATABASE shop;")

    assert _restore(shop, shop.container) != 0

    assert "the run was taken from" in "".join(capsys.readouterr())
    assert _databases(shop.container) == "postgres"
    assert not (shop.tmp / "s").exists()


@pytest.mark.parametrize(
    "content",
    [
        "SELECT lo_from_bytea(0, 'kept');",
        "CREATE TYPE mood AS ENUM ('calm');",
        "CREATE SCHEMA other;",
        "CREATE PUBLICATION everything FOR ALL TABLES;",
    ],
    ids=["large object", "type", "schema", "publication"],
)
def test_a_database_with_no_table_is_still_not_empty(
    shop: review.Shop, new: str, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    _psql(new, f"CREATE DATABASE shop;\n\\c shop\n{content}")

    assert _restore(shop, new) != 0

    assert "not empty" in "".join(capsys.readouterr())
    assert _value(new, "SELECT count(*) FROM pg_roles WHERE rolname = 'web'") == "0"


@pytest.mark.parametrize(
    ("there", "says"),
    [
        ("CREATE ROLE web LOGIN;", "a member of 'shop_owner'"),
        (
            "CREATE ROLE shop_owner NOLOGIN; CREATE ROLE web LOGIN;"
            " GRANT shop_owner TO web;",
            "without a password",
        ),
        ("CREATE ROLE shop_owner NOLOGIN;", "a member of 'shop_owner'"),
        (
            "CREATE ROLE shop_owner NOLOGIN; CREATE ROLE web LOGIN PASSWORD 'x';"
            " GRANT shop_owner TO web;",
            "not made by a restore",
        ),
    ],
    ids=[
        "gains a membership",
        "gains a password",
        "a new role joins theirs",
        "already holds both",
    ],
)
def test_a_role_beside_another_product_is_not_changed(
    shop: review.Shop,
    new: str,
    capsys: pytest.CaptureFixture[str],
    there: str,
    says: str,
) -> None:
    _psql(new, f"CREATE DATABASE other_product;\n{there}")
    state = (
        "SELECT coalesce(string_agg(concat_ws(':', r.rolname, r.rolpassword, "
        "pg_has_role(r.oid, 'pg_monitor', 'member'), (SELECT string_agg("
        "g.rolname, ',') FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
        "WHERE m.member = r.oid)), ';' ORDER BY r.rolname), '') FROM pg_authid r "
        "WHERE r.rolname IN ('web', 'shop_owner')"
    )
    before = _value(new, state)

    assert _restore(shop, new) != 0

    assert says in "".join(capsys.readouterr())
    assert _value(new, state) == before
    assert "shop" not in _databases(new).split()
    assert not (shop.tmp / "s").exists()


def test_a_secret_file_that_is_there_is_not_overwritten(
    shop: review.Shop, new: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (shop.tmp / "s").mkdir()
    (shop.tmp / "s" / "web").write_text("in use")

    assert _restore(shop, new) != 0

    assert "not overwritten" in "".join(capsys.readouterr())
    assert (shop.tmp / "s" / "web").read_text() == "in use"
    assert _value(new, "SELECT count(*) FROM pg_roles WHERE rolname = 'web'") == "0"
    assert "shop" not in _databases(new).split()


def test_a_second_run_in_the_same_second_takes_the_next_name(
    shop: review.Shop,
) -> None:
    first = next(shop.folder.glob("*.dmbackup.json")).name
    code = first.rsplit("_", 2)[0]
    now = int(time.time())
    for second in range(now, now + 30):  # whatever second the run starts in
        stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime(second))
        (shop.folder / f"{code}_{stamp}.taken").touch()

    assert shop.run() == 0

    assert len(list(shop.folder.glob("*.dmbackup.json"))) == 2


def _stop_at_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    run = capture.Docker.run

    def stopping(self, argv, *, what, **kwargs):  # type: ignore[no-untyped-def]
        if what == "restoring the database":
            raise capture._ToolFailed(what, 1)
        return run(self, argv, what=what, **kwargs)

    monkeypatch.setattr(capture.Docker, "run", stopping)


def test_a_restore_that_stopped_among_the_roles_can_be_repeated(
    shop: review.Shop, new: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = capture.without_own_role

    def broken(packed, admin):  # type: ignore[no-untyped-def]
        for line in lines(packed, admin):
            yield line
            if line.startswith("CREATE ROLE"):
                yield "SELECT 1/0;\n"

    with monkeypatch.context() as patch:
        patch.setattr(capture, "without_own_role", broken)
        assert _restore(shop, new) != 0

    assert _restore(shop, new) == 0


def test_a_role_with_a_comment_stays_ours_through_repeats(
    shop: review.Shop, new: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _psql(shop.container, "COMMENT ON ROLE web IS 'the web app';")
    assert shop.run() == 0

    for _ in range(2):
        with monkeypatch.context() as patch:
            _stop_at_the_database(patch)
            assert _restore(shop, new) != 0
    assert _restore(shop, new) == 0

    said = _value(
        new,
        "SELECT shobj_description(oid, 'pg_authid') FROM pg_roles "
        "WHERE rolname = 'web'",
    )
    assert said.startswith("the web app\n") and said.count("dotmac-restore:") == 1


def test_a_repeat_beside_another_product_knows_its_own_roles(
    shop: review.Shop, new: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _psql(new, "CREATE DATABASE other_product;")
    with monkeypatch.context() as patch:
        _stop_at_the_database(patch)
        assert _restore(shop, new) != 0

    assert _restore(shop, new) == 0


@pytest.mark.parametrize("ending", ["", ":1", ":{source}0"])
def test_a_mark_somebody_wrote_by_hand_is_not_accepted(
    shop: review.Shop, new: str, capsys: pytest.CaptureFixture[str], ending: str
) -> None:
    """The mark names the product, the environment and the server backed up."""
    source = _value(shop.container, "SELECT system_identifier FROM pg_control_system()")
    [first] = list(shop.folder.glob("*.dmbackup.json"))[:1]
    record = json.loads(first.read_text())
    mark = f"dotmac-restore:{record['product']}:{record['environment']}"
    _psql(
        new,
        "CREATE ROLE shop_owner NOLOGIN; CREATE ROLE web LOGIN PASSWORD 'x';"
        " GRANT shop_owner TO web;"
        + "".join(
            f"COMMENT ON ROLE {role} IS '{mark}{ending.format(source=source)}';"
            for role in ("web", "shop_owner")
        ),
    )

    assert _restore(shop, new) != 0

    assert "not made by a restore" in "".join(capsys.readouterr())
