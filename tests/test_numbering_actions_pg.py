"""The number series as a declared list: the format, the next number and a
waiting change are actions; what they protect, on the module's real tables."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel import audit_actions, setting_domains, source_applications
from dotmac_kernel.action_preview import work_out
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import ActionForbidden, ActionNotFound, run_action
from dotmac_kernel.lists import (
    ActionRefused,
    FieldErrors,
    ListContext,
    RecordChanged,
)
from dotmac_kernel.web_surfaces import STAFF
from dotmac_numbering import (
    DeclaredSeries,
    DocumentNumbers,
    NumberingError,
    SeriesConfiguration,
    advance_to_at_least,
    allocate,
    change_format,
    configure_series,
    declare_series,
    declared,
    format_on,
    numbering_findings,
    preview,
    withdraw_format,
)
from dotmac_numbering import admin as series
from dotmac_numbering.lists import LIST
from dotmac_numbering.manifest import module as numbering
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import _make_tenant, _tenant_session
from tests.test_numbering_isolation import scratch  # noqa: F401 - fixture

DAY = date(2026, 3, 4)
FORMAT = "numbering.series.format"
PUBLISH = "numbering.series.publish"
ADVANCE = "numbering.series.advance"
ALL = frozenset({"numbering.series.read", FORMAT, PUBLISH, ADVANCE})

PLAIN = {
    "prefix": "A",
    "suffix": "",
    "separator": "-",
    "min_digits": "6",
    "include_year": "",
    "year_digits": "4",
    "include_month": "",
    "join_year_month": "",
    "reset_policy": "never",
    "starts": "next",
    "effective_from": "",
}


@pytest.fixture
def world(kept_catalogues: None, scratch, monkeypatch):  # noqa: F811
    admin_url, app_url, _ = scratch
    for state, registry in (
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(
            state, "_active_registry", registry.from_manifests((numbering,))
        )
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    monkeypatch.setattr(declared, "_sources", [])
    tenant_id = _make_tenant(admin_url)
    made = SimpleNamespace(day=DAY, tenant=TenantScope(tenant_id), app_url=app_url)

    def session(of=tenant_id):
        return _tenant_session(app_url, of)

    def context(db, *, who="Ada Clerk", held=ALL, of=tenant_id):
        person = uuid.uuid5(uuid.NAMESPACE_OID, who)
        return ListContext(
            db,
            of,
            SimpleNamespace(display_name=who),
            str(person),
            datetime.combine(made.day, datetime.min.time(), UTC) + timedelta(hours=12),
            held,
            audience=STAFF,
        )

    def configure(**kwargs):
        with session() as db:
            configure_series(
                db, scope=made.tenant, configuration=SeriesConfiguration(**kwargs)
            )
            db.commit()

    def take(code, day=DAY, **kwargs) -> str:
        with session() as db:
            number = allocate(
                db,
                scope=made.tenant,
                series_code=code,
                reference_date=day,
                idempotency_key=uuid.uuid4().hex,
                **kwargs,
            ).formatted_number
            db.commit()
            return number

    def row(code, **who):
        with session(who.get("of", tenant_id)) as db:
            return LIST.reader.records(context(db, **who), [code]).get(code)

    def press(action, code, values=None, *, seen=None, **who):
        """One press of an action, as the form sends it. ``seen`` is the version
        the form was opened with; without it, the present one."""
        seen = seen or row(code)["version"]
        with session(who.get("of", tenant_id)) as db:
            run_action(
                context(db, **who),
                LIST,
                action,
                code,
                values or {},
                seen,
                key=uuid.uuid4().hex,
            )
            db.commit()

    def shown(action, code, values=None):
        """What the page shows before the press."""
        with session() as db:
            ctx = context(db)
            found = work_out(ctx, LIST.action(action).works_out, code, values or {})
            return dict(found.rows)

    def rows(sql: str, **params):
        engine = create_engine(admin_url)
        with engine.connect() as conn:
            conn.execute(
                text("SELECT set_config('app.current_tenant', :t, false)"),
                {"t": str(tenant_id)},
            )
            found = conn.execute(text(sql), params).all()
        engine.dispose()
        return found

    def history(code):
        with session() as db:
            return series.history(
                db,
                scope=made.tenant,
                series_code=code,
                page_of=lambda total: (0, total),
            )

    vars(made).update(
        session=session,
        context=context,
        configure=configure,
        take=take,
        row=row,
        press=press,
        shown=shown,
        rows=rows,
        history=history,
        admin_url=admin_url,
    )
    return made


def _declare(world, used=(), **kwargs):
    """What an app declares: a name, its default format and its documents."""
    documents = DocumentNumbers(
        "invoice",
        used_values=lambda _db, _scope, query: [
            value for value in used if value >= query.start
        ][: query.limit],
        numbers=lambda _db, _scope, head: [],
    )
    default = SeriesConfiguration("invoice", prefix="A", **kwargs)
    one = DeclaredSeries("Sales <invoices>", default, documents=documents)
    declare_series(lambda _db, _scope: [one])
    return one


def _listed(world, search="", offset=0):
    query = SimpleNamespace(
        search=search, offset=offset, per_page=25, sort_dir="asc", sort_by="name"
    )
    with world.session() as db:
        return list(LIST.reader.page(world.context(db), query))


def _nothing_was_recorded(world) -> bool:
    return not world.rows("SELECT 1 FROM audit_events WHERE action LIKE 'numbering.%'")


# ── the list ────────────────────────────────────────────────────────────────


def test_the_list_shows_each_series_with_its_next_number_reset_and_last_used(world):
    world.configure(series_code="invoice", prefix="INV", min_digits=4)
    [one] = _listed(world)
    assert (one["next"], one["reset"], one["last_used"]) == ("INV-0001", "Never", None)
    world.take("invoice")
    assert _listed(world)[0]["last_used"] is not None


def test_a_declared_series_shows_before_its_first_number_and_is_found(world):
    _declare(world, used=(1, 2, 3))
    for words in ("", "INVOICES", "A-0000"):
        [one] = _listed(world, words)
        assert (one["name"], one["next"]) == ("Sales <invoices>", "A-000004")
    assert _listed(world, "orders") == []
    assert not world.rows("SELECT 1 FROM mod_numbering.number_series")


def test_the_list_is_paged(world):
    for number in range(30):
        world.configure(series_code=f"s{number:02d}", prefix=f"P{number:02d}")
    assert [len(_listed(world)), len(_listed(world, offset=25))] == [25, 5]
    assert _listed(world, offset=10**20) == []


def test_a_row_leads_to_the_series_page(world):
    assert LIST.row_page == ("detail", "code")
    assert {p.route_name for p in numbering.web_surfaces[0].pages} == {
        "list",
        "detail",
    }


def test_two_sources_may_not_declare_the_same_series(world):
    _declare(world)
    _declare(world)
    with pytest.raises(NumberingError, match="declare the same series"):
        _listed(world)


# ── the format ──────────────────────────────────────────────────────────────


def test_a_format_for_a_series_that_is_only_declared_creates_it(world):
    _declare(world)
    with pytest.raises(FieldErrors):
        world.press("format", "invoice", {**PLAIN, "min_digits": "99"})
    assert not world.rows("SELECT 1 FROM mod_numbering.number_series")
    world.press("format", "invoice", {**PLAIN, "prefix": "INV"})
    assert world.take("invoice") == "INV-000001"


def test_a_format_is_shown_first_then_changed_and_recorded(world):
    world.configure(series_code="invoice", prefix="A")
    new = {**PLAIN, "prefix": "INV"}
    seen = world.shown("format", "invoice", new)
    assert (seen["Current"], seen["New"]) == ("A-000001", "INV-000001")
    assert world.row("invoice")["next"] == "A-000001"  # showing writes nothing
    world.press("format", "invoice", new)
    assert world.take("invoice") == "INV-000001"
    [entry] = world.history("invoice")[0]
    assert (entry.by, entry.change.after.prefix) == ("Ada Clerk", "INV")
    [(details, label)] = world.rows(
        "SELECT details, actor_label FROM audit_events "
        "WHERE action = 'numbering.series.format_changed'"
    )
    assert {"field": "prefix", "old": "A", "new": "INV"} in details["changes"]
    assert label == "Ada Clerk"


def test_a_used_series_changes_from_the_next_number(world):
    world.configure(series_code="invoice", prefix="A")
    assert [world.take("invoice") for _ in range(3)][-1] == "A-000003"
    world.press("format", "invoice", {**PLAIN, "prefix": "B"})
    assert world.take("invoice") == "B-000004"  # the counter goes on
    assert world.take("invoice", day=date(2020, 1, 1)) == "B-000005"


def test_switching_back_and_forth_never_repeats_a_number(world):
    """Yearly and monthly counters start again and can write the same text."""
    world.configure(
        series_code="invoice",
        prefix="A",
        min_digits=1,
        include_year=True,
        include_month=True,
        reset_policy="yearly",
    )
    yearly = {
        **PLAIN,
        "min_digits": "1",
        "include_year": "1",
        "include_month": "1",
        "reset_policy": "yearly",
    }
    given = [world.take("invoice") for _ in range(3)]
    for policy in ("monthly", "yearly", "monthly", "yearly"):
        world.press("format", "invoice", {**yearly, "reset_policy": policy})
        told = world.row("invoice")["next"]
        taken = [world.take("invoice") for _ in range(3)]
        assert taken[0] == told
        given += taken
    assert len(set(given)) == len(given) == 15


def test_a_format_from_a_date_leaves_earlier_documents_alone(world):
    world.configure(series_code="invoice", prefix="A")
    world.take("invoice")
    planned = {**PLAIN, "prefix": "N", "starts": "date"}
    for day in ("", "2026-03-04", "2025-01-01", "soon"):
        with pytest.raises(FieldErrors) as refused:
            world.press("format", "invoice", {**planned, "effective_from": day})
        assert "effective_from" in refused.value.errors
    planned["effective_from"] = "2026-04-01"
    assert world.shown("format", "invoice", planned)["New"] == "N-000002"
    world.press("format", "invoice", planned)

    row = world.row("invoice")
    assert row["planned"] and row["scheduled"] == date(2026, 4, 1)
    with pytest.raises(ActionRefused):  # one change waits at a time
        world.press("format", "invoice", planned)
    assert world.take("invoice", day=date(2026, 3, 31)) == "A-000002"
    assert world.take("invoice", day=date(2026, 4, 1)) == "N-000003"
    assert world.take("invoice", day=date(2026, 3, 30)) == "A-000004"
    world.day = date(2026, 4, 1)
    assert not world.row("invoice")["planned"]


def test_a_waiting_change_is_shown_and_withdrawn(world):
    world.configure(series_code="invoice", prefix="A")
    before = world.row("invoice")["version"]
    with pytest.raises(ActionRefused):
        world.press("withdraw", "invoice")
    planned = {**PLAIN, "prefix": "N", "starts": "date"}
    world.press("format", "invoice", {**planned, "effective_from": "2026-04-01"})
    with pytest.raises(RecordChanged):
        world.press("withdraw", "invoice", seen=before)
    assert world.shown("withdraw", "invoice")["From"]
    world.press("withdraw", "invoice")
    assert world.take("invoice", day=date(2026, 5, 1)) == "A-000001"
    assert world.history("invoice")[0][0].change.withdraws


def test_year_and_month_together_survive_the_form(world):
    world.configure(
        series_code="expense",
        prefix="EXP",
        include_year=True,
        include_month=True,
        join_year_month=True,
        reset_policy="monthly",
        min_digits=4,
    )
    with world.session() as db:
        ctx = world.context(db)
        opened = LIST.action("format").initial(ctx, {"id": "expense"})
    assert (opened["join_year_month"], opened["include_year"]) == ("1", "1")
    world.press("format", "expense", {**opened, "prefix": "EX"})
    assert world.take("expense") == "EX-202603-0001"


def test_the_preview_passes_numbers_that_documents_carry(world):
    _declare(world, used=tuple(range(1, 2501)))
    assert world.shown("format", "invoice", {**PLAIN, "prefix": "B"})["New"] == (
        "B-002501"
    )


@pytest.mark.parametrize(
    ("wrong", "box"),
    [
        ({"reset_policy": "yearly"}, "reset_policy"),
        ({"min_digits": "99"}, "min_digits"),
        ({"min_digits": "x"}, "min_digits"),
        ({"min_digits": "\u0663"}, "min_digits"),
        ({"prefix": "P" * 600}, "prefix"),
        ({"year_digits": "3"}, "year_digits"),
        ({"include_month": "1"}, "include_month"),
    ],
)
def test_an_impossible_format_is_refused_at_its_box(world, wrong, box):
    world.configure(series_code="invoice", prefix="A")
    for road in (world.shown, world.press):
        with pytest.raises((FieldErrors, ActionRefused)) as refused:
            road("format", "invoice", {**PLAIN, **wrong})
        if isinstance(refused.value, FieldErrors):
            assert box in refused.value.errors
    assert world.take("invoice") == "A-000001"
    assert _nothing_was_recorded(world)


def test_a_strict_series_keeps_its_one_format(world):
    from dotmac_numbering import CollisionDomain, create_series

    with world.session() as db:
        create_series(
            db,
            scope=world.tenant,
            configuration=SeriesConfiguration("invoice", prefix="A"),
            domain=CollisionDomain("invoices"),
        )
        db.commit()
    assert world.row("invoice")["fixed"]
    with pytest.raises(ActionRefused):
        world.press("format", "invoice", {**PLAIN, "prefix": "B"})
    with world.session() as db, pytest.raises(DBAPIError, match="has one format"):
        db.execute(
            text(
                "INSERT INTO mod_numbering.series_formats (id, tenant_id, "
                "series_code, revision, prefix, suffix, separator, min_digits, "
                "include_year, year_digits, include_month, join_year_month, "
                "reset_policy, start_value, changed_by, changed_by_name) VALUES "
                "(gen_random_uuid(), :t, 'invoice', 1, 'B', '', '-', 6, 0, 4, 0, "
                "0, 'never', 1, 'x', 'x')"
            ),
            {"t": str(world.tenant.tenant_id)},
        )


def test_findings_read_every_format_of_a_series(world):
    world.configure(series_code="invoice", prefix="A")
    numbers = ["A-000001", "A-000002", "AB-000003", "AB-3", "X-1"]
    documents = DocumentNumbers(
        "invoice",
        used_values=lambda *_args: [],
        numbers=lambda _db, _scope, head: [n for n in numbers if n.startswith(head)],
    )
    world.take("invoice")
    world.press("format", "invoice", {**PLAIN, "prefix": "AB"})
    with world.session() as db:
        found = numbering_findings(db, scope=world.tenant, documents=[documents])
    assert [(one.kind, one.numbers) for one in found] == [("unreadable", ("AB-3",))]


# ── the next number ─────────────────────────────────────────────────────────


def _move(value, reason="imported book", period="*"):
    return {"period_key": period, "next_value": value, "reason": reason}


def test_the_next_number_only_goes_up_with_a_reason_and_an_audit_line(world):
    world.configure(series_code="invoice", prefix="A")
    world.take("invoice")
    for value, reason, box in (
        ("2", "x", "next_value"),
        ("1", "x", "next_value"),
        ("abc", "x", "next_value"),
        ("9" * 30, "x", "next_value"),
        ("50", " ", "reason"),
    ):
        with pytest.raises(FieldErrors) as refused:
            world.press("advance", "invoice", _move(value, reason))
        assert box in refused.value.errors, (value, reason)
    with pytest.raises(FieldErrors):  # the box's own length
        world.press("advance", "invoice", _move("50", "r" * 501))
    assert not world.rows("SELECT 1 FROM mod_numbering.series_repairs")
    assert _nothing_was_recorded(world)

    world.press("advance", "invoice", _move("50"))
    assert world.take("invoice") == "A-000050"
    [(details,)] = world.rows(
        "SELECT details FROM audit_events WHERE action = 'numbering.series.advanced'"
    )
    assert details["changes"] == [
        {"field": "next_number", "old": 2, "new": 50},
        {"field": "reason", "new": "imported book"},
    ]
    [entry] = world.history("invoice")[0]
    assert (entry.by, entry.repair.reason) == ("Ada Clerk", "imported book")


def test_an_unknown_period_is_refused(world):
    world.configure(series_code="invoice", prefix="A")
    with pytest.raises((FieldErrors, ActionRefused)):
        world.press("advance", "invoice", _move("5", period="2026"))


def test_periods_of_an_earlier_reset_are_not_offered(world):
    world.configure(
        series_code="invoice",
        prefix="A",
        include_year=True,
        include_month=True,
        reset_policy="monthly",
    )
    world.take("invoice")

    def offered():
        with world.session() as db:
            field = LIST.action("advance").fields[0]
            found = field.options.for_record(world.context(db), "invoice")
            return [value for value, _ in found(world.context(db))]

    assert offered() == [f"{DAY:%Y-%m}"]
    yearly = {**PLAIN, "prefix": "B", "include_year": "1", "reset_policy": "yearly"}
    world.press("format", "invoice", yearly)
    assert offered() == [f"{DAY:%Y}"]


def test_advancing_says_how_many_numbers_are_skipped(world):
    world.configure(series_code="invoice", prefix="A", start_value=8)
    assert world.shown("advance", "invoice", _move("50"))["Skipped"] == (
        "42 numbers will be skipped"
    )
    assert world.shown("advance", "invoice", _move("9"))["Skipped"] == (
        "1 number will be skipped"
    )


def test_skipped_is_counted_between_the_two_numbers_shown(world):
    _declare(world, used=tuple(range(1, 5001)))  # documents; the counter is at 1
    assert world.shown("advance", "invoice", _move("5002"))["Skipped"] == (
        "1 number will be skipped"
    )
    unchanged = world.shown("advance", "invoice", _move("9"))
    assert unchanged["Current"] == unchanged["New"] == "A-005001"
    assert "Skipped" not in unchanged


def test_a_long_history_and_numbers_passed_over_are_all_kept(world):
    world.configure(series_code="invoice", prefix="A")
    world.take("invoice", is_used=lambda number: number <= "A-000003")
    with world.session() as db:
        for number in range(10, 150):
            advance_to_at_least(
                db,
                scope=world.tenant,
                series_code="invoice",
                period_key="*",
                proven_minimum=number,
                reason=f"step {number:03d}",
                repaired_by="import",
            )
            db.commit()
    entries, total = world.history("invoice")
    assert total == len(entries) == 141


# ── two people ──────────────────────────────────────────────────────────────


def test_the_second_of_two_editors_is_told(world):
    world.configure(series_code="invoice", prefix="A")
    seen = world.row("invoice")["version"]
    world.take("invoice")  # a number given meanwhile is nobody's edit
    world.press("format", "invoice", {**PLAIN, "prefix": "B"}, seen=seen)
    for action, values in (
        ("format", {**PLAIN, "prefix": "C"}),
        ("advance", _move("90")),
    ):
        with pytest.raises(RecordChanged):
            world.press(action, "invoice", values, seen=seen, who="Ben Clerk")
    assert world.take("invoice") == "B-000002"


def test_two_who_save_at_the_same_moment(world):
    world.configure(series_code="invoice", prefix="A")
    seen = world.row("invoice")["version"]
    start, lost, won = threading.Barrier(2), [], []

    def save(prefix, who):
        start.wait()
        try:
            values = {**PLAIN, "prefix": prefix}
            world.press("format", "invoice", values, seen=seen, who=who)
        except RecordChanged:
            lost.append(prefix)
        else:
            won.append(prefix)

    threads = [
        threading.Thread(target=save, args=args)
        for args in (("B", "Ada Clerk"), ("C", "Ben Clerk"))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(won) == len(lost) == 1
    assert world.take("invoice") == f"{won[0]}-000001"


def test_numbers_given_while_the_format_changes_are_all_different(world):
    world.configure(series_code="invoice", prefix="A")
    given, errors, stop = [], [], threading.Event()

    def allocate_on():
        while not stop.is_set():
            try:
                given.append(world.take("invoice"))
            except Exception as error:
                errors.append(error)

    threads = [threading.Thread(target=allocate_on) for _ in range(3)]
    for thread in threads:
        thread.start()
    try:
        for prefix in ("B", "A", "B", "A"):
            world.press("format", "invoice", {**PLAIN, "prefix": prefix})
    finally:
        stop.set()
        for thread in threads:
            thread.join()
    assert not errors and len(given) == len(set(given)) > 0


def test_a_transaction_from_before_the_change_cannot_number_in_the_old_format(world):
    world.configure(series_code="invoice", prefix="A")
    engine = create_engine(world.app_url, isolation_level="REPEATABLE READ")
    with Session(engine) as db:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(world.tenant.tenant_id)},
        )
        db.execute(text("SELECT count(*) FROM mod_numbering.number_series"))
        world.press("format", "invoice", {**PLAIN, "prefix": "B"})
        with pytest.raises(DBAPIError, match="concurrent update"):
            allocate(
                db,
                scope=world.tenant,
                series_code="invoice",
                reference_date=DAY,
                idempotency_key="late",
            )
    engine.dispose()


# ── who may ─────────────────────────────────────────────────────────────────


def test_moving_the_next_number_stays_a_sensitive_right(world):
    """A role holding "everything" does not take it in."""
    [advance] = [p for p in numbering.permissions if p.code == ADVANCE]
    assert advance.sensitive


def test_the_search_finds_the_prefix_and_the_number_shown(world):
    world.configure(series_code="project", prefix="PROJ", start_value=26)
    world.configure(series_code="other", prefix="Z")
    for wanted in ("proj-", "PROJ-0000", "000026"):
        assert [r["id"] for r in _listed(world, wanted)] == ["project"], wanted


def test_each_action_asks_its_own_rights(world):
    world.configure(series_code="invoice", prefix="A")
    read = "numbering.series.read"
    for held, action, values in (
        ({read, ADVANCE}, "format", PLAIN),
        ({read, FORMAT}, "format", PLAIN),  # changing without putting in force
        ({read, PUBLISH}, "format", PLAIN),
        ({read, FORMAT}, "withdraw", {}),
        ({read, FORMAT, PUBLISH}, "advance", _move("9")),
        ({FORMAT, PUBLISH}, "format", PLAIN),  # reading taken away
        ({ADVANCE}, "advance", _move("9")),
    ):
        with pytest.raises(ActionForbidden):
            world.press(action, "invoice", values, held=frozenset(held))
    assert _nothing_was_recorded(world)


def test_another_organisation_sees_and_changes_nothing(world):
    world.configure(series_code="invoice", prefix="A")
    other = _make_tenant(world.admin_url)
    with world.session(other) as db:
        ctx = world.context(db, of=other)
        assert LIST.reader.records(ctx, ["invoice"]) == {}
    # absent to them, however said
    with pytest.raises(ActionNotFound, match=r"^format$"):
        world.press("format", "invoice", PLAIN, of=other, seen="0.0")
    assert world.take("invoice") == "A-000001"


# ── the service ─────────────────────────────────────────────────────────────


def test_the_format_service_refuses_what_the_page_never_sends(world):
    world.configure(series_code="invoice", prefix="A", start_value=7)
    with world.session() as db:
        by = {"on": DAY, "changed_by": "x", "changed_by_name": "X"}
        with pytest.raises(NumberingError, match="No format waits"):
            withdraw_format(db, scope=world.tenant, series_code="invoice", **by)
        before, after = change_format(
            db,
            scope=world.tenant,
            configuration=SeriesConfiguration("invoice", prefix="B", start_value=1),
            **by,
        )
        assert (before.start_value, after.start_value) == (7, 7)
        with pytest.raises(NumberingError, match="frozen"):
            configure_series(
                db,
                scope=world.tenant,
                configuration=SeriesConfiguration("invoice", prefix="C"),
            )
        seen = format_on(
            db, scope=world.tenant, series_code="invoice", reference_date=DAY
        )
        assert seen.prefix == "B"
        shown = preview(
            db, scope=world.tenant, series_code="invoice", reference_date=DAY
        )
        assert shown == "B-000007"
