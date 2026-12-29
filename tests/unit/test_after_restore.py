"""After a restore, what reaches outside waits and sign-ins end (D-1558, D-1582).

A "restored" database is one whose recorded mark is another database's; on
SQLite every database's own mark is the dialect's name.
"""

from __future__ import annotations

import base64
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel import app_keys as ak
from dotmac_kernel import models
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import column, create_engine, insert, select, update
from sqlalchemy.orm import Session

TENANT, PARTY = uuid.uuid4(), uuid.uuid4()
_BACKUP = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
_ELSEWHERE = "1234:5678:9"


@pytest.fixture(autouse=True)
def _keys(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv(ak.DIR_ENV_VAR, str(tmp_path / "keys"))
    monkeypatch.setenv(ak.NAME_ENV_VAR, "testapp")
    monkeypatch.setenv(ak.DATABASE_ENV_VAR, f"sqlite:///{tmp_path / 'app.db'}")
    monkeypatch.delenv(ak.WEB_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(ak.WORKER_FILE_ENV_VAR, raising=False)


@pytest.fixture
def db(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    ak.key_checks.create(engine)
    for model in (
        DomainSetting,
        PlatformAuditEvent,
        models.AuthSession,
        models.OneTimeLink,
    ):
        model.__table__.create(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def live(db):
    """A session on a database whose key is recorded: nothing waits until a
    case pauses it."""
    ak.create()
    CommunicationDispatch.__table__.create(db)
    with Session(db) as session:
        yield session


def _session(db) -> uuid.UUID:
    row_id = uuid.uuid4()
    with db.begin() as connection:
        connection.execute(
            insert(models.AuthSession.__table__).values(
                id=row_id,
                tenant_id=TENANT,
                party_id=PARTY,
                token_hash=uuid.uuid4().hex,
                expires_at=_BACKUP + timedelta(days=30),
            )
        )
    return row_id


def _link(db, *, used_at: datetime | None = None) -> uuid.UUID:
    row_id = uuid.uuid4()
    with db.begin() as connection:
        connection.execute(
            insert(models.OneTimeLink.__table__).values(
                id=row_id,
                tenant_id=TENANT,
                party_id=PARTY,
                purpose="invite",
                token_hash=uuid.uuid4().hex,
                stamp="s",
                expires_at=_BACKUP + timedelta(days=30),
                used_at=used_at,
            )
        )
    return row_id


def _row(db, model, row_id):
    table = model.__table__
    with db.connect() as connection:
        return connection.execute(select(table).where(table.c.id == row_id)).one()


def _set_mark(db, mark: str) -> None:
    with db.begin() as connection:
        connection.execute(update(ak.key_checks).values(database_mark=mark))


def _mark(db) -> str:
    with db.connect() as connection:
        return connection.execute(select(ak.key_checks.c.database_mark)).scalar_one()


def _paused(db) -> ak.Pause | None:
    with db.connect() as connection:
        return ak.pause_of(connection)


def _ended(db, row_id) -> bool:
    return _row(db, models.AuthSession, row_id).revoked_at is not None


def test_pause_with_the_backups_time_says_both_times_and_ends_sign_ins(db) -> None:
    ak.create()
    session, unused = _session(db), _link(db)
    used = _link(db, used_at=_BACKUP)
    ak.pause(_BACKUP)
    held = _paused(db)
    assert held is not None and held.at is not None and held.backup_at == _BACKUP
    assert len(_mark(db)) <= 64 and _mark(db).startswith("paused:")
    assert _ended(db, session)
    # an unused link is superseded, never marked as used (that proves an address)
    assert _row(db, models.OneTimeLink, unused).used_at is None
    assert _row(db, models.OneTimeLink, unused).superseded_at is not None
    assert _row(db, models.OneTimeLink, used).superseded_at is None


def test_pause_without_a_backup_ends_no_sign_in(db) -> None:
    ak.create()
    session = _session(db)
    ak.pause()
    assert _paused(db) is not None and not _ended(db, session)


def test_the_same_pause_again_keeps_its_times_and_later_sessions(db) -> None:
    ak.create()
    ak.pause(_BACKUP)
    first = _mark(db)
    later = _session(db)
    ak.pause(_BACKUP)
    ak.pause()
    assert _mark(db) == first and not _ended(db, later)


def test_another_backup_pauses_anew(db) -> None:
    ak.create()
    ak.pause(_BACKUP)
    later = _session(db)
    ak.pause(_BACKUP + timedelta(hours=1))
    assert _paused(db).backup_at == _BACKUP + timedelta(hours=1)
    assert _ended(db, later)


@pytest.mark.parametrize("mark", ["paused", _ELSEWHERE])
def test_ensure_leaves_a_pause_and_pauses_a_database_put_back_by_hand(
    db, mark: str
) -> None:
    ak.create()
    session = _session(db)
    _set_mark(db, mark)
    ak.ensure()
    if mark == _ELSEWHERE:
        assert _paused(db).at is not None and _paused(db).backup_at is None
        assert _ended(db, session)
    else:
        assert _mark(db) == mark and not _ended(db, session)


def test_ensure_pauses_before_it_refuses_a_missing_main_key(db) -> None:
    ak.create()
    session = _session(db)
    _set_mark(db, _ELSEWHERE)
    (ak.key_dir() / "main.key").unlink()
    with pytest.raises(ak.AppKeyError, match="records a key"):
        ak.ensure()
    assert _paused(db) is not None and _ended(db, session)


def test_adopting_a_database_ends_its_sign_ins(db) -> None:
    ak.create()
    session = _session(db)
    with db.begin() as connection:  # a backup from before the first key
        connection.execute(ak.key_checks.delete())
    ak.create(adopt="testapp")
    assert _paused(db).at is not None and _ended(db, session)


def _lose_the_key() -> None:
    for path in ak.key_dir().rglob("*.key*"):
        path.unlink()


@pytest.mark.parametrize("restored", [True, False])
def test_reset_lost_ends_sign_ins_only_on_a_restored_database(
    db, restored: bool
) -> None:
    ak.create()
    session = _session(db)
    if restored:
        _set_mark(db, _ELSEWHERE)
    _lose_the_key()
    ak.reset_lost(str(db.url.database), apply=True, confirm_app="testapp")
    assert _paused(db) is not None
    assert _ended(db, session) is restored


def test_a_copy_is_neither_paused_nor_lifted(db) -> None:
    ak.create()
    _set_mark(db, "copy")
    ak.pause(_BACKUP)
    ak.ensure()
    ak.rotate()
    assert _mark(db) == "copy"
    _lose_the_key()
    ak.reset_lost(str(db.url.database), apply=True, confirm_app="testapp")
    assert _mark(db) == "copy"


def test_the_command_takes_the_time_with_its_zone_only() -> None:
    parsed = ak._parser().parse_args(["pause", "--backup-time", "20261227T100000Z"])
    assert parsed.backup_time == _BACKUP
    with pytest.raises(SystemExit):
        ak._parser().parse_args(["pause", "--backup-time", "2026-12-27T10:00:00"])


# -- confirm-restore ------------------------------------------------------------


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch):
    """Only the hooks a case names; one made row on the road it names."""
    monkeypatch.setattr(ak, "_restore_hooks", [])
    monkeypatch.setattr(ak, "_mark_hooks", [])
    monkeypatch.setattr(ak, "_link_end_hooks", [])
    seen: list[ak.Restore] = []

    def waiting(*roads: str) -> list[ak.Restore]:
        def hook(connection, restore: ak.Restore) -> int:
            seen.append(restore)
            for road in roads:
                restore.count(road, since=1)
            return 0

        ak.register_restore_hook(hook)
        return seen

    return waiting


def _confirm(db, **said) -> ak.Confirmation:
    said.setdefault("pause", _paused(db).token if _paused(db) else None)
    said.setdefault("access_checked", True)
    said.setdefault("apply", True)
    return ak.confirm_restore(**said)


def _lines(db) -> list:
    table = PlatformAuditEvent.__table__
    with db.connect() as connection:
        return connection.execute(
            select(table).where(table.c.action == "app_key.restore_confirmed")
        ).all()


@pytest.mark.parametrize("apply", [True, False])
def test_nothing_paused_and_no_mark_to_confirm_is_refused(db, hooks, apply) -> None:
    ak.create()
    seen = hooks("mail")
    session = _session(db)
    with pytest.raises(ak.AppKeyError, match="nothing to confirm"):
        _confirm(db, apply=apply)
    assert not seen and not _ended(db, session)


def test_a_second_confirm_ends_nothing(db, hooks) -> None:
    ak.create()
    hooks()
    ak.pause(_BACKUP)
    token = _paused(db).token
    _confirm(db)
    session = _session(db)
    with pytest.raises(ak.AppKeyError, match="nothing to confirm"):
        _confirm(db, pause=token)
    assert not _ended(db, session)


def test_where_only_the_restore_mark_differs_access_is_still_asked(db, hooks) -> None:
    ak.create()
    seen = hooks("mail")
    ak.register_mark_hook(lambda connection: 1)
    with pytest.raises(ak.AppKeyError, match="--access-checked"):
        _confirm(db, access_checked=False)
    found = _confirm(db)
    assert (found.paused, found.restore_marks) == (False, 1) and not seen


def test_another_pauses_time_and_an_unpaused_restore_are_refused(db, hooks) -> None:
    ak.create()
    hooks()
    _set_mark(db, _ELSEWHERE)
    with pytest.raises(ak.AppKeyError, match="pause --backup-time"):
        _confirm(db)
    ak.pause(_BACKUP)
    with pytest.raises(ak.AppKeyError, match="this pause's time"):
        _confirm(db, pause="20260101T000000Z")
    with pytest.raises(ak.AppKeyError, match="--access-checked"):
        _confirm(db, access_checked=False)
    assert _paused(db) is not None


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ((), "answer --send or --dont-send for mail"),
        ((("mail", True), ("mail", False)), "answered twice"),
        ((("mail", True), ("pigeon", True)), "is not a road"),
    ],
)
def test_every_road_with_new_rows_needs_one_answer(db, hooks, answers, said) -> None:
    ak.create()
    hooks("mail")
    ak.pause(_BACKUP)
    mark = _mark(db)
    with pytest.raises(ak.AppKeyError, match=said):
        _confirm(db, answers=answers)
    assert _mark(db) == mark and not _lines(db)


def test_an_answer_nobody_needed_is_taken_and_the_line_is_written(db, hooks) -> None:
    ak.create()
    seen = hooks("mail")
    ak.pause(_BACKUP)
    answers = (("mail", False), ("files", True))
    dry = _confirm(db, answers=answers, apply=False)
    assert dry.roads == {"mail": (0, 1)} and not _lines(db)
    _confirm(db, answers=answers)
    assert "mail" in seen[-1].dont_send and _paused(db) is None
    (line,) = _lines(db)
    assert line.details["roads"]["mail"]["answer"] == "dont_send"
    assert line.details["backup_time"].startswith("2026-12-27T10:00")
    assert line.details["server_account"]


def test_a_module_that_is_not_loaded_refuses_until_it_is_named(db, hooks) -> None:
    ak.create()
    hooks()
    ak.pause(_BACKUP)
    with db.connect() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS mod_gone")
        connection.exec_driver_sql("CREATE TABLE mod_gone.things (id int)")
        with pytest.raises(ak.AppKeyError, match=r"mod_gone.*--without-module"):
            ak._require_modules(connection, ())
        ak._require_modules(connection, ("mod_gone",))
        with pytest.raises(ak.AppKeyError, match="mod_other"):
            ak._require_modules(connection, ("mod_gone", "mod_other"))


def test_a_copy_is_never_confirmed(db, hooks) -> None:
    ak.create()
    hooks()
    _set_mark(db, "copy")
    with pytest.raises(ak.AppKeyError, match="test copy. It stays shut"):
        ak.confirm_restore()


def test_rows_of_the_pauses_own_second_count_as_old() -> None:
    at = _BACKUP + timedelta(seconds=1)
    restore = ak.Restore(at, frozenset())
    with pytest.raises(ValueError, match="not a road"):
        restore.count("pigeon")
    assert str(restore.is_old(column("made_at"))) == "made_at < :made_at_1"


# -- detach-copy -------------------------------------------------------------


def _leave_only_the_database() -> None:
    for path in ak.key_dir().rglob("*"):
        if path.is_file():
            path.unlink()


@pytest.fixture
def test_server(monkeypatch: pytest.MonkeyPatch) -> None:
    from dotmac_kernel import config

    monkeypatch.setattr(config, "resolve_production", lambda *a, **k: False)


@pytest.mark.parametrize("disk_copy", [True, False])
def test_detach_is_refused_where_it_says_production(
    db, monkeypatch: pytest.MonkeyPatch, disk_copy: bool
) -> None:
    from dotmac_kernel import config

    ak.create()
    _set_mark(db, _ELSEWHERE)
    _leave_only_the_database()
    monkeypatch.setattr(config, "resolve_production", lambda *a, **k: True)
    with pytest.raises(ak.AppKeyError, match="production"):
        ak.detach_copy(str(db.url.database), apply=True, disk_copy=disk_copy)
    assert _mark(db) == _ELSEWHERE


def test_a_detached_copy_stays_shut_and_its_sign_ins_end(
    db, hooks, test_server
) -> None:
    ak.create()
    session = _session(db)
    _set_mark(db, _ELSEWHERE)
    _leave_only_the_database()
    ak.detach_copy(str(db.url.database), apply=True)
    assert _mark(db) == "copy" and _ended(db, session)
    with db.connect() as connection:
        assert ak.outside_paused(connection) is True
    with pytest.raises(ak.AppKeyError, match="stays shut"):
        ak.confirm_restore()


def test_a_restored_live_database_is_no_proven_copy(db, test_server) -> None:
    """With times in the mark the old comparison with "paused" passed it."""
    ak.create()
    ak.pause(_BACKUP)
    _leave_only_the_database()
    with pytest.raises(ak.AppKeyError, match="--disk-copy"):
        ak.detach_copy(str(db.url.database), apply=True)


def test_an_interrupted_detach_is_run_again(
    db, hooks, test_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    ak.create()
    _set_mark(db, _ELSEWHERE)
    _leave_only_the_database()
    real = ak._record

    def stop(*args, **kwargs):
        raise OSError("stopped")

    monkeypatch.setattr(ak, "_record", stop)
    with pytest.raises(OSError, match="stopped"):
        ak.detach_copy(str(db.url.database), apply=True)
    assert _mark(db) == _ELSEWHERE  # nothing was saved
    monkeypatch.setattr(ak, "_record", real)
    ak.detach_copy(str(db.url.database), apply=True)
    assert _mark(db) == "copy"


def test_the_erased_numbers_are_saved_with_the_copy(
    db, hooks, test_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_kernel.audit import AuditEvent

    ak.create()
    AuditEvent.__table__.create(db)
    with db.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE lines (id TEXT, tenant_id TEXT, "
            "account_secret_sealed TEXT NOT NULL)"
        )
        connection.exec_driver_sql(
            "INSERT INTO lines VALUES (?, ?, ?)",
            (str(uuid.uuid4()), str(TENANT), "enc:old:held"),
        )
    monkeypatch.setattr(ak, "_copy_erasers", {("main.lines", "account_secret_sealed")})
    _set_mark(db, _ELSEWHERE)
    _leave_only_the_database()
    ak.detach_copy(str(db.url.database), apply=True)
    with db.connect() as connection:  # another connection: only what was saved
        held = connection.exec_driver_sql(
            "SELECT account_secret_sealed FROM lines"
        ).scalar_one()
    assert held != "enc:old:held"


# -- modules' own links and grants ---------------------------------------------


def test_each_module_with_links_or_grants_has_told_the_kernel() -> None:
    from dotmac_inbox import restored as inbox
    from dotmac_remote_access import restored as remote
    from dotmac_support_access import restored as support
    from dotmac_surveys import restored as surveys
    from dotmac_ticketing import restored as ticketing

    for hook in (
        inbox.end_visitor_codes,
        remote.end_open_grants,
        support.end_active_grants,
        surveys.end_invitation_links,
        ticketing.end_confirmation_links,
    ):
        assert hook in ak._link_end_hooks


@pytest.mark.parametrize("before", [None, _BACKUP])
def test_a_confirmation_link_from_before_opens_nothing(before) -> None:
    from dotmac_ticketing import restored as ticketing

    table = ticketing.TicketConfirmation.__table__
    connection = create_engine("sqlite://").connect()
    connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {table.schema}")
    connection.exec_driver_sql(
        f"CREATE TABLE {table.schema}.{table.name} "
        "(asked_at TEXT, token_digest TEXT, updated_at TEXT)"
    )
    connection.exec_driver_sql(
        f"INSERT INTO {table.schema}.{table.name} (asked_at, token_digest) VALUES "
        "('2026-12-01 00:00:00', 'a'), ('2026-12-30 00:00:00', 'b')"
    )
    ended = ticketing.end_confirmation_links(connection, before)
    assert ended == (2 if before is None else 1)


@pytest.mark.parametrize("made_after", [False, True])
def test_a_grant_open_in_the_restored_data_ends(made_after: bool) -> None:
    from dotmac_remote_access import restored as remote

    table = remote.RemoteAccessGrant.__table__
    connection = create_engine("sqlite://").connect()
    connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {table.schema}")
    table.create(connection)
    made = _BACKUP + timedelta(days=1 if made_after else -1)
    connection.execute(
        insert(table).values(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            request_id=uuid.uuid4(),
            target_ref="device:1",
            scopes=[],
            status="open",
            admitted_at=made,
            expires_at=_BACKUP + timedelta(days=30),
        )
    )
    assert remote.end_open_grants(connection, _BACKUP) == int(not made_after)
    status = connection.execute(select(table.c.status)).scalar_one()
    assert status == ("open" if made_after else "not_confirmed_closed")


# -- what goes outside waits ----------------------------------------------------


def test_nothing_is_admitted_outside_while_paused(live) -> None:
    from dotmac_integration import admission

    assert admission.admit_outside(live).admitted
    ak.pause(_BACKUP)
    refused = admission.admit_outside(live)
    assert (refused.admitted, refused.reason) == (False, "outside_paused")
    assert "outside_paused" in admission.ADMISSION_REASONS
    # before anything about the connection, so none is marked for it
    assert admission.admit_installation(live, None).reason == "outside_paused"


def test_a_poll_is_not_prepared_while_paused(live) -> None:
    from dotmac_integration import polling

    ak.pause(_BACKUP)
    with pytest.raises(polling.PollUnavailable, match=r"paused until"):
        polling.prepare_poll(live, checkpoint_id=uuid.uuid4(), registry=None)


#: Tasks that send to, change or fetch from outside. `receive` is inside work.
_REACHING = {
    "dotmac_integration.manifest": {
        "poll",
        "send",
        "value_check",
        "provision",
        "feed_file",
    },
    "dotmac_money_flows.provider_money": {
        "provider_payment",
        "ask_again",
        "book_report",
    },
}


@pytest.mark.parametrize("name", sorted(_REACHING))
def test_the_tasks_that_reach_outside_say_so(name: str) -> None:
    import importlib

    module = importlib.import_module(name).module
    declared = {task.code for task in module.tasks if task.reaches_outside}
    assert _REACHING[name] <= declared
    assert "receive" not in declared


def test_the_connection_test_says_it_reaches_outside() -> None:
    from dotmac_integration import screens

    assert screens.CONNECTION_TEST.reaches_outside


def test_no_new_road_calls_a_connector_without_the_question() -> None:
    """Each of these reaches a connector through an admission (`admit_outside`,
    or `prepare_*` which asks it). A new file here says which it uses."""
    root = Path(__file__).resolve().parents[2] / "packages"
    found = {
        path.relative_to(root).as_posix()
        for path in root.glob("*/src/**/*.py")
        if "running_in_task()" in path.read_text()
    }
    integration = "dotmac-integration/src/dotmac_integration"
    assert found == {
        "dotmac-assets/src/dotmac_assets/tracking.py",
        f"{integration}/device_carrier.py",
        f"{integration}/engine_context.py",
        f"{integration}/media.py",
        f"{integration}/tasks.py",
    }


def test_a_hold_for_the_pause_is_never_counted() -> None:
    from dotmac_kernel.delivery import DEFERRED_OUTSIDE_PAUSED
    from dotmac_kernel.messaging import relay

    said = []

    class Db:
        def execute(self, statement, values):
            said.append((str(statement), values))

    out = relay.record_deferral(
        Db(),
        event_id=uuid.uuid4(),
        worker_id="w",
        attempts=0,
        deferrals=300,
        reason=DEFERRED_OUTSIDE_PAUSED,
    )
    assert (out.deferrals, out.dead_lettered) == (300, False)
    assert "'pending'" in said[0][0]


class _Gone:
    """A provider whose objects are outside."""

    reaches_outside = True


def test_files_outside_are_not_deleted_while_paused(live, monkeypatch) -> None:
    from dotmac_files import cleanup

    monkeypatch.setattr(cleanup, "_PROVIDERS", {"s3": _Gone(), "local": object()})
    assert cleanup._held_outside(live) == set()
    ak.pause(_BACKUP)
    assert cleanup._held_outside(live) == {"s3"}


# A case for PostgreSQL, not written for SQLite: `outside_paused` answers as
# `app_user`, `platform_api` and the outbox dispatcher's login, and a run of a
# task that reaches outside is held past its `expires_at` and runs once after
# the confirm (durable timers `start_run`).


# -- stops for non-payment and payment pages -----------------------------------


def test_nobody_is_told_of_a_stop_while_paused(live, monkeypatch) -> None:
    """Restored, with the payment made since the backup not yet read back."""
    from dotmac_money_flows import charging_switch
    from dotmac_money_flows import service_stops_link as link

    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases

    sent: list[object] = []
    kept: list[object] = []
    monkeypatch.setattr(
        link, "reaches_real_people", stand_in(link.reaches_real_people, lambda *a: None)
    )
    monkeypatch.setattr(
        link, "send", stand_in(link.send, lambda *a, **k: sent.append(k))
    )

    class Mark:
        told, stops_on, seen_at, created_at = False, None, None, None

    monkeypatch.setattr(
        link, "_mark", stand_in(link._mark, lambda *a: kept.append(a) or Mark())
    )
    ak.pause(_BACKUP)
    link.on_unpaid(
        SimpleNamespace(db=live, tenant_id=TENANT), service_reference="service:1"
    )
    assert sent == [] and len(kept) == 1


def test_a_page_made_before_is_not_given_back_while_paused(live, monkeypatch) -> None:
    from dotmac_integration import payments

    delivery = SimpleNamespace(
        tenant_id=TENANT,
        event_type=payments.PAYMENT_EVENT,
        state="delivered",
        result_json={"checkout_url": "https://pay.example.test/1"},
    )
    monkeypatch.setattr(live, "get", lambda *a, **k: delivery)
    ak.pause(_BACKUP)
    said = payments.payment_started(live, tenant_id=TENANT, delivery_id=uuid.uuid4())
    assert said == {"state": "waiting", "checkout_url": ""}


def test_an_outsider_starting_a_payment_is_not_told_why(live) -> None:
    from dotmac_money_flows import pay_link

    ak.pause(_BACKUP)
    with pytest.raises(pay_link.LinkRefused) as refused:
        pay_link._ask_payer(
            live,
            TENANT,
            account_id=uuid.uuid4(),
            target="t",
            amount=None,
            pays_document=False,
            address="a@example.test",
            theirs=(),
        )
    assert "restore" not in str(refused.value.args).lower()


# -- what is seen ---------------------------------------------------------------


def test_staff_get_one_line_while_paused(live) -> None:
    from dotmac_kernel import web_deps

    assert web_deps._outside_line(live) == ""
    ak.pause(_BACKUP)
    assert web_deps._outside_line(live) == (
        "Restored from a backup: messages and network changes wait."
    )


def test_only_the_staff_layouts_show_the_line() -> None:
    root = Path(__file__).resolve().parents[2] / "packages"
    showing = {
        path.name
        for path in root.glob("*/src/**/*.html")
        if "outside_line" in path.read_text()
    }
    assert showing == {"shell.html", "admin.html"}


def test_app_health_says_what_a_restored_database_waits_for(live) -> None:
    from dotmac_kernel import app_health

    context = app_health.HealthContext(None, live, TENANT)
    assert [line.state for line in app_health._after_restore(context)] == ["working"]
    ak.pause(_BACKUP)
    lines = {line.name: line for line in app_health._after_restore(context)}
    assert lines.pop("mail").value == "none"
    assert {line.state for line in lines.values()} == {"not_working"}
    assert lines["data of"].value == "2026-12-27 10:00 UTC"
    assert "Payments since" in lines["payments"].value
    assert "Users" in lines["access"].value and "Keys" in lines["access"].value
    assert "look at the device" in lines["remote access"].value
    assert "taken back" in lines["access"].value
    assert "statement before making a new one" in lines["bank files"].value


@pytest.mark.parametrize("press", ["make", "finish", "take"])
def test_no_file_for_the_bank_while_paused(press: str, monkeypatch) -> None:
    from dotmac_banking import bankfile
    from dotmac_kernel.exceptions import ConflictError

    monkeypatch.setattr(bankfile, "outside_paused", lambda db: True)
    monkeypatch.setattr(bankfile, "_source", lambda kind: None)
    monkeypatch.setattr(bankfile, "_ask_right", lambda ctx, source: None)
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    presses = {
        "make": lambda: bankfile.make_bank_file(
            ctx, uuid.uuid4(), [("made_up", uuid.uuid4())], key=None
        ),
        "finish": lambda: bankfile.finish_bank_file(ctx, uuid.uuid4(), key=None),
        "take": lambda: bankfile.take_bank_file(
            None,
            scope=None,
            viewer=None,
            file_id=uuid.uuid4(),
            code="made_up",
            version=1,
            reason="",
            now=_BACKUP,
            snapshot=lambda: None,
            may=lambda right: True,
        ),
    }
    with pytest.raises(ConflictError, match="paused until this database"):
        presses[press]()


def test_the_dry_run_says_bank_files_since_the_backup_are_not_known() -> None:
    said: list[str] = []
    found = ak.Confirmation(True, "t", _BACKUP, _BACKUP, {}, 0, 0)
    args = SimpleNamespace(apply=False, load=[], without_module=[])
    ak._say_confirmation(found, args, said.append)
    assert (
        "Files for the bank taken since 2026-12-27 10:00 UTC aren't known here: "
        "compare with the bank's statement before making a new one." in said
    )


def test_lists_for_other_applications_stay_closed_while_paused(live) -> None:
    from dotmac_integration import copying

    ak.pause(_BACKUP)
    assert copying.restore_state(live, TENANT)[1]


# -- network orders from before the pause --------------------------------------


def _netctrl(model) -> object:
    connection = create_engine("sqlite://").connect()
    table = model.__table__
    connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {table.schema}")
    table.create(connection)
    return connection


def _restore(dont_send: bool = False) -> ak.Restore:
    return ak.Restore(_BACKUP, frozenset({"network"} if dont_send else ()))


@pytest.mark.parametrize("dont_send", [False, True])
def test_a_move_of_logins_from_before_stops(dont_send: bool) -> None:
    from dotmac_network_control import restored
    from dotmac_network_control.models import LoginMove, LoginMoveState

    for days, stops in ((-1, True), (1, dont_send)):
        connection = _netctrl(LoginMove)
        table = LoginMove.__table__
        connection.execute(
            insert(table).values(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                to_connection="new",
                state=LoginMoveState.MOVING,
                started_by="x",
                started_at=_BACKUP + timedelta(days=days),
            )
        )
        restored.unfinished_moves(connection, _restore(dont_send))
        state = connection.execute(select(table.c.state)).scalar_one()
        assert state == (LoginMoveState.STOPPED if stops else LoginMoveState.MOVING)


def test_the_network_jobs_wait_while_paused(live) -> None:
    from contextlib import contextmanager

    from dotmac_network_control import call_ins, tasks

    @contextmanager
    def transaction():
        yield live

    sessions = SimpleNamespace(transaction=transaction)
    context = SimpleNamespace(tenant_id=TENANT)
    ak.pause(_BACKUP)
    tasks_carrier = tasks._CARRIER[:]
    tasks._CARRIER[:] = [SimpleNamespace(bring=None)]
    try:
        for job in (
            tasks.device_run,
            tasks.find_new_devices,
            tasks.take_configurations,
            call_ins.read_call_ins,
        ):
            assert job(sessions, None, context).detail == "outside_paused"
    finally:
        tasks._CARRIER[:] = tasks_carrier


# For PostgreSQL or a composed assembly, not written: an APPROVED change and an
# automatic reset from before the pause, confirmed with `--send network`, end as
# NOT_SENT and "to look at" and the next device run sends neither; a group with
# such a change stops.


# -- a mandatory secret column on a test copy ----------------------------------


def test_banking_says_its_line_numbers_are_erased_not_emptied() -> None:
    from dotmac_banking import restored  # noqa: F401

    found = ("mod_banking.bank_file_lines", "account_secret_sealed")
    assert found in ak._copy_erasers


def test_emptying_leaves_an_erasers_column_alone() -> None:
    from dotmac_kernel import record_secrets

    connection = create_engine("sqlite://").connect()
    connection.exec_driver_sql(
        "CREATE TABLE lines (id TEXT, tenant_id TEXT, "
        "account_secret_sealed TEXT NOT NULL, amount INT)"
    )
    connection.exec_driver_sql("INSERT INTO lines VALUES ('a','b','enc:x:y',5)")
    found = ("main.lines", "account_secret_sealed")
    assert record_secrets.empty_secrets(connection, None, skip=[found]) == []
    assert record_secrets.secret_rows(connection, *found) == 1


# For PostgreSQL, not written: `detach-copy --apply` on a copy with a bank file
# line leaves it holding "erased" under the copy's key, every other column as
# before; the dry run writes nothing; production is refused before any of it.


def test_no_stored_page_is_answered_to_a_list_while_paused(live) -> None:
    from dotmac_payments import desk

    ak.pause(_BACKUP)
    assert desk.shown_pages(live, TENANT, [uuid.uuid4()]) == {}
    assert "checkout_url" in desk.models.PaymentAsk.__kind__.shown[0].private


def test_app_health_counts_what_waits_before_and_since(live, monkeypatch) -> None:
    from dotmac_kernel import app_health

    context = app_health.HealthContext(None, live, TENANT)
    mail = (
        "mail",
        CommunicationDispatch.created_at,
        (CommunicationDispatch.tenant_id == TENANT,),
    )
    assert app_health.waiting_after_restore(context, (mail,))[0].value == (
        "nothing waits"
    )
    ak.pause(_BACKUP)
    assert app_health.waiting_after_restore(context, (mail,))[0].value == "none"


def test_the_lists_are_linked_by_each_modules_own_section() -> None:
    from dotmac_integration import health
    from dotmac_network_control import restore_health

    assert health.AFTER_RESTORE.page == "staff:list"
    assert restore_health.AFTER_RESTORE.page.endswith("device_change_list")


# -- what goes on, and what still runs out -------------------------------------


def test_a_superseded_link_still_proves_no_address(live, monkeypatch) -> None:
    from dotmac_kernel import account_notices, address_confirmation, second_factor

    monkeypatch.setattr(
        account_notices,
        "sign_in_changed_at",
        stand_in(account_notices.sign_in_changed_at, lambda *a: None),
    )
    monkeypatch.setattr(address_confirmation, "held", lambda *a: [])
    _link(live.get_bind())
    ak.pause(_BACKUP)
    proved = second_factor._address_proved(live, TENANT, PARTY, "a@example.test")
    assert proved is False


def test_a_waiting_checks_number_is_erased_during_the_pause(live) -> None:
    from dotmac_integration import checks

    connection = live.connection()
    table = checks.TenantValueCheck.__table__
    if table.schema:
        connection.exec_driver_sql(f"ATTACH DATABASE ':memory:' AS {table.schema}")
    connection.exec_driver_sql(
        f"CREATE TABLE {table.fullname} (tenant_id CHAR(32), status TEXT, "
        "code TEXT, asked_at TIMESTAMP, answered_at TIMESTAMP, sealed_value TEXT)"
    )
    connection.execute(
        insert(table).values(
            tenant_id=TENANT,
            status=checks.WAITING,
            asked_at=datetime.now(UTC) - timedelta(hours=2),
            sealed_value="held",
        )
    )
    ak.pause(_BACKUP)
    assert checks.expire_waiting(live, TENANT) == 1
    assert live.scalar(select(table.c.sealed_value)) is None


def test_the_road_that_takes_calls_in_never_asks_whether_it_may_go_out() -> None:
    root = Path(__file__).resolve().parents[2] / "packages/dotmac-integration/src"
    for name in ("ingress.py", "callbacks.py"):
        said = (root / "dotmac_integration" / name).read_text()
        assert "admit_installation(" not in said and "outside_paused" not in said


# -- a link given before the restore is refused until the confirm ends it ------


def test_the_question_draws_the_line_the_confirm_draws(live) -> None:
    before, after = _BACKUP, datetime.now(UTC) + timedelta(minutes=5)
    assert not ak.given_before_restore(live, before)  # nothing waits
    ak.pause(_BACKUP)
    assert ak.given_before_restore(live, before)
    assert ak.given_before_restore(live, None)
    assert not ak.given_before_restore(live, after)  # made since: it works
    _set_mark(live.get_bind(), _ELSEWHERE)  # no pause can be read
    assert ak.given_before_restore(live, after)


def test_a_copys_links_are_not_asked_about(live) -> None:
    _set_mark(live.get_bind(), ak._COPY)
    assert not ak.given_before_restore(live, _BACKUP)


def test_an_old_web_chat_code_is_refused_while_paused(live, monkeypatch) -> None:
    from dotmac_inbox.webchat import codes

    monkeypatch.setattr(
        codes, "_takes_none", stand_in(codes._takes_none, lambda *a: False)
    )
    monkeypatch.setattr(
        codes.settings, "chosen", stand_in(codes.settings.chosen, lambda *a: 10)
    )
    ak.pause(_BACKUP)
    chat = SimpleNamespace(
        code_digest="d",
        code_until=_BACKUP + timedelta(minutes=10),
        code_tries=0,
        seen_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    call = SimpleNamespace(tenant_id=TENANT, now=datetime.now(UTC))
    assert codes.confirm(live, call, chat, None, "123456") is None
    assert chat.code_tries == 0


def test_an_old_ticket_link_is_refused_while_paused(live, monkeypatch) -> None:
    from dotmac_kernel.exceptions import ForbiddenError, NotFoundError
    from dotmac_ticketing import confirmation

    row = SimpleNamespace(
        asked_at=_BACKUP, token_digest=confirmation._digest("t"), state="asked"
    )
    monkeypatch.setattr(confirmation, "_lock_ticket", lambda *a: None)
    ak.pause(_BACKUP)
    found = iter([uuid.uuid4(), row])
    monkeypatch.setattr(live, "scalar", lambda *a, **k: next(found))
    with pytest.raises(NotFoundError):
        confirmation.open_link(live, scope=SimpleNamespace(tenant_id=TENANT), token="t")
    with pytest.raises(ForbiddenError):
        confirmation._answerer(
            live, None, None, None, uuid.uuid4(), "link", "t", row, _BACKUP
        )


@pytest.mark.parametrize("road", ["survey", "rating"])
def test_an_old_survey_link_is_refused_while_paused(live, monkeypatch, road) -> None:
    from dotmac_surveys import ratings, service

    # a survey link never carries `asked_at`
    asked = _BACKUP if road == "rating" else None
    row = SimpleNamespace(asked_at=asked, created_at=_BACKUP, status="pending")
    ak.pause(_BACKUP)
    monkeypatch.setattr(live, "scalar", lambda *a, **k: row)
    if road == "rating":
        assert ratings._locked_by_token(live, TENANT, "t") is None
    else:
        with pytest.raises(service.InvitationUnavailable):
            service.open_invitation(
                live, tenant_id=TENANT, token="t", at=datetime.now(UTC)
            )


def test_an_old_server_code_is_refused_while_paused(live, monkeypatch) -> None:
    from dotmac_deployment_control import enrolment

    row = SimpleNamespace(expires_at=datetime.now(UTC) + timedelta(minutes=5))
    ak.pause()  # no backup time: the pause has one of its own
    found = SimpleNamespace(scalar_one_or_none=lambda: row)
    monkeypatch.setattr(live, "execute", lambda *a, **k: found)
    with pytest.raises(enrolment.DeploymentControlError):
        enrolment.present_key(live, "c", base64.b64encode(bytes(32)).decode())


#: Every module whose ``restored.py`` ends something of its own after a restore:
#: where its link is taken in, or None for a grant nobody takes in by a link.
_ENDS_ITS_OWN = {
    "dotmac-deployment-control": ("enrolment.py",),
    "dotmac-inbox": ("webchat/codes.py",),
    "dotmac-surveys": ("service.py", "ratings.py"),
    "dotmac-ticketing": ("confirmation.py",),
    "dotmac-remote-access": None,
    "dotmac-support-access": None,
}


def test_every_module_link_asks_whether_it_came_back_with_a_restore() -> None:
    root = Path(__file__).resolve().parents[2] / "packages"
    registered = {
        path.parts[-4]: path.parent
        for path in root.glob("*/src/*/restored.py")
        if "register_link_end_hook(" in path.read_text()
    }
    assert set(registered) == set(_ENDS_ITS_OWN)
    for package, taken_in in _ENDS_ITS_OWN.items():
        for name in taken_in or ():
            said = (registered[package] / name).read_text()
            assert "given_before_restore(db, " in said, f"{package}: {name}"


@pytest.mark.parametrize("job", ["chase_overdue", "follow_arrangements"])
def test_no_chasing_and_no_arrangement_ends_while_paused(job, monkeypatch) -> None:
    """Nothing but the question itself is asked of the database (D-1629)."""
    from contextlib import nullcontext

    from dotmac_collections import billing_link, chasing_job

    home = chasing_job if job == "chase_overdue" else billing_link
    monkeypatch.setattr(home, "outside_paused", lambda db: True)
    monkeypatch.setattr(home, "running_job", lambda: "job")
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    context = SimpleNamespace(tenant_id=TENANT, scheduled_for=_BACKUP)
    done = getattr(home, job)(sessions, None, context)
    assert (done.detail, done.counters) == ("outside_paused", {})


@pytest.mark.parametrize(("name", "said"), [("my-app", "my_app"), ("a1", "a1")])
def test_the_application_is_named_in_the_audits_own_words(
    name: str, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_kernel import source_applications

    monkeypatch.setenv(ak.NAME_ENV_VAR, name)
    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    ak._say_which_application()
    assert source_applications.host_application_or_none() == said


def test_the_installations_own_name_goes_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-2546: one name for all of an installation's programs."""
    from dotmac_kernel import source_applications
    from dotmac_kernel.config import settings

    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    monkeypatch.setattr(settings, "source_application", "made_up_erp")
    ak._say_which_application()
    assert source_applications.host_application_or_none() == "made_up_erp"


def test_a_loaded_composition_names_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-2546: `--load` of the app's composition gives the web start's name."""
    from dotmac_kernel import source_applications
    from dotmac_kernel.assembly import ProductAssemblySpec

    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    composed = ProductAssemblySpec(name="made-up company", modules=())
    ak._name_of_composition(SimpleNamespace(assembly=composed))
    ak._say_which_application()
    assert source_applications.host_application_or_none() == "made_up_company"
    ak._name_of_composition(SimpleNamespace(assembly="no composition"))
    assert source_applications.host_application_or_none() == "made_up_company"
    # of two that are loaded the last one names it
    last = ProductAssemblySpec(name="made-up other", modules=())
    ak._name_of_composition(SimpleNamespace(assembly=last))
    ak._say_which_application()
    assert source_applications.host_application_or_none() == "made_up_other"


def test_a_bad_configured_name_is_refused_in_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import source_applications
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.config import settings

    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    monkeypatch.setattr(settings, "source_application", "Not A Name")
    composed = ProductAssemblySpec(name="made-up company", modules=())
    ak._name_of_composition(SimpleNamespace(assembly=composed))  # not here yet
    with pytest.raises(ak.AppKeyError, match="SOURCE_APPLICATION") as refused:
        ak._say_which_application()
    assert "Not A Name" not in str(refused.value)
    assert source_applications.host_application_or_none() is None


def test_mail_ended_after_a_restore_is_written_for_a_name_with_a_dash(
    live: Session, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-2544: the line was given the short name as it is typed, which the
    history refuses when it holds a dash: nothing of the confirm was saved."""
    from dotmac_kernel import source_applications
    from dotmac_kernel.audit import AuditEvent

    AuditEvent.__table__.create(db)
    waiting = uuid.uuid4()
    live.execute(
        insert(CommunicationDispatch.__table__).values(
            dispatch_id=waiting,
            tenant_id=TENANT,
            idempotency_key="one",
            channel="email",
            category="account.access",
            address="ada@example.com",
            text_body="a made-up message",
            content_fingerprint="f",
            template_provenance="kernel:test",
            status="pending",
        )
    )
    live.commit()
    monkeypatch.setenv(ak.NAME_ENV_VAR, "made-up")
    monkeypatch.setattr(source_applications, "_host_application", None)
    monkeypatch.setattr(source_applications, "_active_registry", None)
    ak._say_which_application()
    with db.begin() as connection:
        assert ak._end_waiting_mail(connection, "database restored") == 1
    with Session(db) as after:
        line = after.scalars(select(AuditEvent)).one()
        assert (line.source_application, line.entity_id) == ("made_up", str(waiting))
        ended = after.scalars(select(CommunicationDispatch.status)).all()
        assert ended == ["dead"]


@pytest.mark.parametrize("name", ["1app", "a"])
def test_a_name_the_audit_cannot_take_is_refused_in_words(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_kernel import source_applications

    monkeypatch.setenv(ak.NAME_ENV_VAR, name)
    monkeypatch.setattr(source_applications, "_host_application", None)
    with pytest.raises(ak.AppKeyError, match="named in the audit"):
        ak._say_which_application()


def _settled(db) -> list:
    table = PlatformAuditEvent.__table__
    with db.connect() as connection:
        return connection.execute(
            select(table).where(table.c.action == "app_key.restore_settled")
        ).all()


def _new_server(db, hooks, tmp_path: Path) -> tuple[str, Path]:
    """Paused, with no restore mark beside the database yet."""
    ak.create()
    hooks()
    ak.pause(_BACKUP)
    mark = tmp_path / "keys" / "web" / "restore.mark"
    mark.unlink(missing_ok=True)
    return _paused(db).token, mark


def test_a_commit_that_fails_leaves_no_restore_mark(
    db, hooks, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.engine import Connection

    token, mark = _new_server(db, hooks, tmp_path)

    def failing(connection) -> None:
        raise RuntimeError("commit failed")

    with monkeypatch.context() as broken:
        broken.setattr(Connection, "commit", failing)
        with pytest.raises(RuntimeError, match="commit failed"):
            _confirm(db, pause=token)
    assert not mark.exists() and _paused(db).token == token and not _lines(db)


def test_a_restore_mark_that_cannot_be_written_leaves_it_paused(
    db, hooks, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, mark = _new_server(db, hooks, tmp_path)

    def failing(directory: Path, *, new: bool) -> None:
        raise OSError("read-only")

    with monkeypatch.context() as broken:
        broken.setattr(ak, "_write_restore_mark", failing)
        with pytest.raises(ak.AppKeyError, match="stays paused"):
            _confirm(db, pause=token)
    assert _paused(db).token == token and not _lines(db)
    first = _settled(db)
    assert [line.details["lifted"] for line in first] == [False]
    assert first[0].details["pause_time"] == token
    assert set(first[0].details) >= {"roads", "backup_time", "server_account"}
    _confirm(db, pause=token)  # the same command again
    assert mark.exists() and _paused(db) is None
    assert [line.details["lifted"] for line in _lines(db)] == [True]
    # a real restore saves twice on every run: one line each (D-2415)
    again = _settled(db)
    assert [line.details["lifted"] for line in again] == [False, False]
    assert first[0].id in {line.id for line in again}


@pytest.mark.parametrize("road", ["ensure", "pause"])
def test_a_pause_of_another_database_is_begun_anew(db, hooks, road: str) -> None:
    """A backup made during a pause, put back by hand (D-1624)."""
    ak.create()
    hooks()
    ak.pause(_BACKUP)
    ours = _paused(db).database
    _set_mark(db, _mark(db).replace(ours, "0" * len(ours)))
    session = _session(db)
    with pytest.raises(ak.AppKeyError, match="put back and not paused"):
        ak.confirm_restore()
    with Session(db) as read:
        assert ak.given_before_restore(read, datetime.now(UTC) + timedelta(days=1))
    ak.ensure() if road == "ensure" else ak.pause()
    assert _paused(db).database == ours and _paused(db).backup_at is None
    assert _ended(db, session)
    assert ak.confirm_restore().paused


def test_shared_keys_that_wait_are_counted(monkeypatch) -> None:
    from dotmac_network_control import restore_health

    asked: list = []
    monkeypatch.setattr(
        restore_health,
        "waiting_after_restore",
        lambda context, roads: asked.extend(name for name, _, _ in roads) or [],
    )
    restore_health._waiting(SimpleNamespace(tenant_id=TENANT))
    assert "shared keys" in asked


def test_a_chat_code_is_dated_by_the_longest_a_code_works(monkeypatch) -> None:
    """Not by today's setting, which can be lowered after a restore."""
    from dotmac_inbox.webchat import codes

    asked: list = []
    monkeypatch.setattr(
        codes, "_takes_none", stand_in(codes._takes_none, lambda *a: False)
    )
    monkeypatch.setattr(
        codes.settings, "chosen", stand_in(codes.settings.chosen, lambda *a: 5)
    )
    monkeypatch.setattr(
        codes, "given_before_restore", lambda db, at: asked.append(at) or True
    )
    until = _BACKUP + timedelta(minutes=30)
    chat = SimpleNamespace(code_digest="d", code_until=until, code_tries=0)
    call = SimpleNamespace(tenant_id=TENANT, now=_BACKUP)
    assert codes.confirm(None, call, chat, None, "000000") is None
    assert asked == [_BACKUP]


@pytest.mark.parametrize("moment", ["between the saves", "before the lift"])
def test_a_pause_begun_meanwhile_is_not_lifted(
    db, hooks, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """A second restore, paused while the first is being confirmed."""
    later = _BACKUP + timedelta(hours=1)
    token, mark = _new_server(db, hooks, tmp_path)
    if moment == "between the saves":
        real = ak._write_restore_mark

        def writing(directory: Path, *, new: bool) -> None:
            ak.pause(later)
            real(directory, new=new)

        monkeypatch.setattr(ak, "_write_restore_mark", writing)
    else:  # after both saves, just before the pause is lifted

        def pausing(connection) -> int:
            ak.pause(later)
            return 0

        ak.register_mark_hook(pausing)
    with pytest.raises(ak.AppKeyError, match="that is not this pause"):
        _confirm(db, pause=token)
    assert _paused(db).backup_at == later and not _lines(db)
