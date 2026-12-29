"""SqlAlchemyRadiusDb against a real (SQLite) database."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from dotmac_connector_freeradius.database import SqlAlchemyRadiusDb
from dotmac_connector_freeradius.plugin import _refuse_open_line
from dotmac_connector_freeradius.render import (
    Claim,
    Refused,
    RenderConfig,
    render_projection,
    rows_of,
)

STEP_INPUT = {
    "username": "user@dotmac",
    "desired_state": "enabled",
    "policy_code": "active",
    "attributes": [{"key": "rate_limit", "value": "50M/50M"}],
}


HELD = "held-test-material"

_DDL = (
    "CREATE TABLE radcheck (username TEXT, attribute TEXT, op TEXT, value TEXT)",
    "CREATE TABLE radreply (username TEXT, attribute TEXT, op TEXT, value TEXT)",
    "CREATE TABLE radusergroup (username TEXT, groupname TEXT, priority INTEGER)",
    "CREATE TABLE radacct (radacctid INTEGER PRIMARY KEY, "
    "acctsessionid TEXT NOT NULL, acctuniqueid TEXT NOT NULL UNIQUE, "
    "username TEXT, nasipaddress TEXT NOT NULL, acctstarttime TEXT, "
    "acctupdatetime TEXT, acctstoptime TEXT, acctsessiontime INTEGER, "
    "acctinputoctets INTEGER, acctoutputoctets INTEGER, "
    "acctterminatecause TEXT)",
    "CREATE TABLE radpostauth (id INTEGER, username TEXT, reply TEXT, "
    "authdate TEXT, nasipaddress TEXT)",
    "CREATE TABLE nas (nasname TEXT, shortname TEXT, secret TEXT)",
    "CREATE TABLE dotmac_login_owner (username TEXT PRIMARY KEY, owner TEXT, "
    "login_id TEXT, row_mac TEXT)",
    "INSERT INTO nas VALUES ('10.0.0.1', 'nas-1', 'shared-value')",
    "INSERT INTO radpostauth VALUES (1, 'user@dotmac', "
    "'Access-Accept', '2026-10-27 10:00:00+00:00', '10.0.0.1')",
    "INSERT INTO radacct VALUES (1, 'sess-1', 'u-1', 'user@dotmac', "
    "'10.0.0.1', '2026-10-27 10:00:00.000000', "
    "'2026-10-27 10:00:00.000000', NULL, 0, 0, 0, NULL)",
)


def _db(tmp_path) -> SqlAlchemyRadiusDb:
    engine = sa.create_engine(f"sqlite:///{tmp_path}/radius.db")
    with engine.begin() as connection:
        for statement in _DDL:
            connection.execute(sa.text(statement))
    return SqlAlchemyRadiusDb(engine)


def _claim(**said) -> Claim:
    return Claim(
        login_id="cred-1", key="test-key", connection="c1", unmarked_free=True, **said
    )


def _write(db, rendered, claim=None, names=("user@dotmac",)) -> int:
    return db.apply_projection(
        usernames=list(names),
        rendered=rendered,
        lock_key="k",
        claim=claim or _claim(),
    )


def _rendered(**over):
    step = {**STEP_INPUT, **over}
    held = None if step["desired_state"] != "enabled" else HELD
    return render_projection(step, config=RenderConfig(), cleartext_secret=held)


def _foreign(db, value: str = HELD) -> None:
    """Rows another program wrote: no mark."""
    with db._engine.begin() as connection:
        for table, rows in zip(
            ("radcheck", "radreply", "radusergroup"),
            rows_of(_rendered()),
            strict=True,
        ):
            for row in rows:
                if row.get("attribute") == "Cleartext-Password":
                    row = {**row, "value": value}
                connection.execute(
                    sa.text(
                        f"INSERT INTO {table} ({', '.join(row)}) "
                        f"VALUES ({', '.join(':' + c for c in row)})"
                    ),
                    row,
                )


def test_rows_without_a_mark_are_never_touched(tmp_path) -> None:
    db = _db(tmp_path)
    _foreign(db)
    before = db.read_projection("user@dotmac")
    for rendered in (_rendered(), _rendered(desired_state="suspended")):
        with pytest.raises(Refused, match="not_ours"):
            _write(db, rendered)
    assert db.read_projection("user@dotmac") == before


def test_a_name_nobody_holds_is_taken_only_where_only_starter_writes(tmp_path):
    db = _db(tmp_path)
    shared = Claim(login_id="cred-1", key="test-key", connection="c1")
    with pytest.raises(Refused, match="not_marked"):
        _write(db, _rendered(), shared)
    assert _write(db, _rendered()) > 0
    assert db.read_mark("user@dotmac").login_id == "cred-1"


def test_a_group_row_added_by_another_stops_every_write(tmp_path) -> None:
    db = _db(tmp_path)
    _write(db, _rendered())
    with db._engine.begin() as connection:
        connection.execute(
            sa.text("INSERT INTO radusergroup VALUES ('user@dotmac', 'by-hand', 1)")
        )
    before = db.read_projection("user@dotmac")
    with pytest.raises(Refused, match="changed_by_others"):
        _write(db, _rendered(desired_state="suspended"))
    assert db.read_projection("user@dotmac") == before


def test_taking_over_writes_no_row_and_wants_the_same_password(tmp_path) -> None:
    db = _db(tmp_path)
    _foreign(db, value="another")
    with pytest.raises(Refused, match="password_differs"):
        _write(db, _rendered(), _claim(take_over=True))
    assert db.read_mark("user@dotmac") is None
    with db._engine.begin() as connection:
        connection.execute(sa.text("DELETE FROM radcheck"))
        connection.execute(sa.text("DELETE FROM radreply"))
        connection.execute(sa.text("DELETE FROM radusergroup"))
    _foreign(db)
    before = db.read_projection("user@dotmac")
    assert _write(db, _rendered(), _claim(take_over=True)) == 0
    assert db.read_projection("user@dotmac") == before
    assert _write(db, _rendered(desired_state="suspended")) == 0
    assert db.read_projection("user@dotmac") == ((), (), ())


def test_a_rename_refuses_another_login_s_old_name(tmp_path) -> None:
    db = _db(tmp_path)
    other = Claim(
        login_id="cred-2", key="test-key", connection="c1", unmarked_free=True
    )
    _write(db, _rendered(), other)
    with pytest.raises(Refused, match="another_login"):
        _write(
            db,
            _rendered(username="new@dotmac"),
            names=("new@dotmac", "user@dotmac"),
        )


def test_poll_and_nas_secret(tmp_path) -> None:
    db = _db(tmp_path)
    postauth = db.poll_postauth(after_id=0, limit=10)
    assert [row.reply for row in postauth] == ["Access-Accept"]
    (acct,) = db.changed_accounting(after=None, upto=None, limit=10)
    assert (acct.unique_id, acct.stopped_at) == ("u-1", None)
    assert db.nas_secret(nas_ref="nas-1", nas_address="10.0.0.1") == "shared-value"
    assert db.nas_secret(nas_ref="nope", nas_address="10.9.9.9") is None


def test_a_renamed_login_keeps_our_mark_on_its_old_name(tmp_path) -> None:
    db = _db(tmp_path)
    _write(db, _rendered())
    _write(db, _rendered(username="new@dotmac"), names=("new@dotmac", "user@dotmac"))
    assert db.read_projection("user@dotmac") == ((), (), ())
    assert db.read_mark("user@dotmac").login_id == "cred-1"


def test_a_lost_taking_over_is_recorded_without_comparing_again(tmp_path) -> None:
    db = _db(tmp_path)
    _foreign(db)
    _write(db, _rendered(), _claim(take_over=True))
    wished_since = _rendered(desired_state="suspended")
    assert _write(db, wished_since, _claim(take_over=True)) == 0
    assert db.read_projection("user@dotmac") != ((), (), ())


def test_giving_back_removes_the_marks_and_no_row(tmp_path) -> None:
    db = _db(tmp_path)
    _write(db, _rendered())
    before = db.read_projection("user@dotmac")
    said = dict(username="user@dotmac", lock_key="k")
    with pytest.raises(Refused, match="another_login"):
        db.give_back(login_id="cred-2", **said)
    assert db.give_back(login_id="cred-1", **said) == 1
    assert db.read_mark("user@dotmac") is None
    assert db.read_projection("user@dotmac") == before


@pytest.mark.parametrize("query", ["host=example.net", "hostaddr=192.0.2.9"])
def test_a_host_named_in_the_query_is_not_local(query) -> None:
    with pytest.raises(Refused, match="tls_required"):
        _refuse_open_line(f"postgresql://user@/radius?{query}")


def test_a_second_connection_with_the_same_key_is_refused(tmp_path) -> None:
    db = _db(tmp_path)
    _write(db, _rendered())
    second = Claim(
        login_id="cred-1", key="test-key", connection="c2", unmarked_free=True
    )
    for rendered in (_rendered(), _rendered(desired_state="suspended")):
        with pytest.raises(Refused, match="changed_by_others"):
            _write(db, rendered, second)


def test_a_row_updated_in_place_is_read_again(tmp_path) -> None:
    db = _db(tmp_path)
    (first,) = db.changed_accounting(after=None, upto=None, limit=10)
    seen = (first.updated_at, first.row_id)
    assert db.changed_accounting(after=seen, upto=None, limit=10) == ()
    with db._engine.begin() as connection:
        connection.execute(
            sa.text(
                "UPDATE radacct SET acctstoptime = '2026-10-27 11:00:00.000000', "
                "acctoutputoctets = 7, acctterminatecause = 'NAS-Reboot'"
            )
        )
    (again,) = db.changed_accounting(after=seen, upto=None, limit=10)
    assert (again.output_octets, again.terminate_cause) == (7, "NAS-Reboot")
    assert db.open_accounting(after_id=0, limit=10) == ()
