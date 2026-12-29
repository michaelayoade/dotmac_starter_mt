"""File layouts on PostgreSQL as the application's login: versions that cannot
change, preview before publish, both rights, the file, and the pages."""

from __future__ import annotations

import hashlib
import html
import io
import re
import threading
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel import contributions, setting_domains
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    FileFeed,
    FileKind,
    SourceColumn,
    SourceFilter,
    Use,
    Viewer,
)
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_reporting import access, exports, layouts
from dotmac_reporting.datasets import find_dataset
from dotmac_reporting.errors import (
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_settings_admin.manifest import module as settings_admin
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests import test_reporting_screens_pg as screens
from tests.test_durable_timers_isolation import _make_tenant, _tenant_session
from tests.test_reporting_screens_pg import BY_AREA, ROOT, _get

# The screens' fixtures: the real surface mount, sign-in and the online login.
urls, world = screens.urls, screens.world

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)


def _spec(**more) -> dict:
    return {
        "data": "orders.book",
        "file_type": "csv",
        "columns": [
            {"heading": "Area", "sources": [{"field": "area"}]},
            {"heading": "Amount", "sources": [{"field": "amount"}], "decimals": 2},
            {"heading": "No", "sources": [{"line": True}]},
        ],
        **more,
    }


class _Desk:
    """The service as one request of one person would use it."""

    def __init__(self, world, *rights) -> None:
        self.world = world
        self.scope = TenantScope(world["tenant"])
        self.viewer = Viewer(
            world["person"],
            set(rights or (layouts.MANAGE,)).__contains__,
            "staff",
        )

    def __call__(self, function, **kwargs):
        with _tenant_session(self.world["url"], self.world["tenant"]) as db:
            try:
                return function(db, scope=self.scope, viewer=self.viewer, **kwargs)
            finally:
                db.commit()  # a refusal's audit line is kept

    def publish(self, code="orders.plain", spec=None, name=""):
        self(layouts.save_draft, code=code, name=name or code, spec=spec or _spec())
        _, seen = self(layouts.preview, code=code)
        return self(layouts.publish, code=code, previewed=seen, now=NOW)

    def make(self, code="orders.plain", version=1, **kwargs):
        return self(
            layouts.make_file,
            code=code,
            version=version,
            dataset_code="orders.book",
            snapshot=lambda: exports._ports().snapshot(self.scope.tenant_id),
            now=NOW,
            **kwargs,
        )


MAKER = ("orders.read", "orders.export")


def test_only_a_previewed_draft_is_published(world) -> None:
    desk = _Desk(world)
    desk(layouts.save_draft, code="orders.plain", name="Plain", spec=_spec())
    with pytest.raises(ReportingConflict, match="preview"):
        desk(layouts.publish, code="orders.plain", previewed="0" * 64, now=NOW)
    made, seen = desk(layouts.preview, code="orders.plain")
    assert made.lines == (("Area", "Amount", "No"), ("north", "1.00", "1"))
    # Saving again starts the preview over.
    desk(layouts.save_draft, code="orders.plain", name="Plain", spec=_spec())
    with pytest.raises(ReportingConflict):
        desk(layouts.publish, code="orders.plain", previewed=seen, now=NOW)
    assert desk.publish().version == 1
    with pytest.raises(ReportingRefused, match="nothing has changed"):
        desk.publish()


def test_a_published_version_cannot_be_changed(world) -> None:
    _Desk(world).publish()
    for statement in (
        "UPDATE mod_reporting.file_layout_versions SET version = 9",
        "DELETE FROM mod_reporting.file_layout_versions",
    ):
        with _tenant_session(world["url"], world["tenant"]) as db:
            with pytest.raises(DBAPIError, match="permission denied"):
                db.execute(text(statement))


def test_making_layouts_and_making_files_are_separate_rights(world) -> None:
    _Desk(world).publish()
    with pytest.raises(ReportingRefused, match="may not change"):
        _Desk(world, *MAKER)(
            layouts.save_draft, code="orders.other", name="x", spec=_spec()
        )
    manager = _Desk(world, layouts.MANAGE)
    assert manager(layouts.offered) == []
    # A missing right is the gate's refusal, with its audit line.
    with pytest.raises(ExportRefused):
        manager.make()
    with pytest.raises(ExportRefused):  # read without export
        _Desk(world, "orders.read").make()


def test_the_file_and_its_refusals(world) -> None:
    _Desk(world).publish()
    maker = _Desk(world, *MAKER)
    made = maker.make()
    assert made.result.body.decode().splitlines() == [
        "Area,Amount,No",
        "north,10.50,1",
        "south,4.00,2",
    ]
    assert made.result.layout == "orders.plain" and made.result.layout_version == 1
    # No layout chosen is a refusal: there is none to fall back on.
    with pytest.raises(ReportingRefused, match="choose a layout"):
        maker.make(code="")
    with pytest.raises(ReportingNotFound):
        maker.make(code="orders.zenith")
    with pytest.raises(ReportingConflict, match="changed"):
        maker.make(version=2)
    world["reader"].rows[0]["amount"] = Decimal("10.505")
    with pytest.raises(ExportRefused, match="row 1, column 2: more than 2"):
        maker.make()
    with _tenant_session(world["url"], world["tenant"]) as db:
        refused = db.execute(
            text(
                "SELECT details ->> 'refused' FROM public.audit_events "
                "WHERE action = 'list.export' ORDER BY occurred_at DESC LIMIT 1"
            )
        ).scalar()
    assert refused == "content"


def test_a_change_is_confirmed_once_per_person(world) -> None:
    desk = _Desk(world)
    desk.publish()
    maker = _Desk(world, *MAKER)
    assert not maker(layouts.needs_seen, code="orders.plain")
    desk.publish(spec=_spec(heading=False))
    assert maker(layouts.needs_seen, code="orders.plain")
    with pytest.raises(ReportingRefused, match="confirm"):
        maker.make(version=2)
    maker(layouts.confirm_seen, code="orders.plain", version=2, now=NOW)
    assert maker.make(version=2).result.row_count == 2


def test_a_load_twice_changes_nothing_and_never_overwrites_the_page(world) -> None:
    desk = _Desk(world)
    load = {"code": "orders.tool", "name": "Tool", "now": NOW}
    assert desk(layouts.load_layout, spec=_spec(), **load).version == 1
    assert desk(layouts.load_layout, spec=_spec(), **load).version == 1
    assert desk(layouts.load_layout, spec=_spec(heading=False), **load).version == 2
    desk.publish(code="orders.tool", spec=_spec(sheet_name="Mine"))
    after = desk(layouts.load_layout, spec=_spec(), **load)
    assert after.version == 3 and after.draft["sheet_name"] == "Mine"


def test_reports_count_days_of_the_apps_zone(world, monkeypatch) -> None:
    monkeypatch.setattr(
        setting_domains,
        "_active_registry",
        setting_domains.SettingDomainRegistry.from_manifests([settings_admin]),
    )
    with _tenant_session(world["url"], world["tenant"]) as db:
        upsert_by_key(
            db,
            SettingDomain.display,
            "timezone",
            "Africa/Lagos",
            tenant_id=world["tenant"],
        )
        db.commit()
    reader, zones = world["reader"], []
    counted = reader.count
    reader.count = lambda db, scope, query: (
        zones.append(str(query.zone)) or counted(db, scope, query)
    )
    _get(world, f"{BY_AREA}&from=2026-01-01&to=2026-01-31")
    assert zones == ["Africa/Lagos"]
    token = re.search(r'name="csrf_token" value="([^"]+)"', _get(world, BY_AREA))
    world["client"].post(
        f"{ROOT}/export",
        data={
            "csrf_token": token[1],
            "ref": "report:orders.by_area",
            "format": "csv",
            "from": "2026-01-01",
            "to": "2026-01-31",
        },
        follow_redirects=False,
    )
    assert zones and set(zones) == {"Africa/Lagos"} and len(zones) > 2


def test_the_pages_from_new_layout_to_file(world) -> None:
    world["held"].add(layouts.MANAGE)
    assert "No layout yet" in _get(world, f"{ROOT}/layouts")
    edit = _get(world, f"{ROOT}/layouts/edit?data=orders.book")
    token = re.search(r'name="csrf_token" value="([^"]+)"', edit)[1]
    form = {
        "csrf_token": token,
        "data": "orders.book",
        "code": "orders.page",
        "name": "From the page",
        "file_type": "csv",
        "heading": "true",
        "col-0-name": "Area",
        "col-0-choice": "area",
        "col-1-name": "Amount",
        "col-1-choice": "amount",
        "col-1-decimals": "2",
        "col-2-name": "",
        "col-2-choice": "",
        "preview": "true",
    }
    client = world["client"]
    shown = client.post(f"{ROOT}/layouts/save", data=form)
    assert shown.status_code == 200, shown.text
    assert "north" in shown.text and "1.00" in shown.text
    previewed = re.search(r'name="previewed" value="([0-9a-f]{64})"', shown.text)[1]
    done = client.post(
        f"{ROOT}/layouts/publish",
        data={"csrf_token": token, "code": "orders.page", "previewed": previewed},
        follow_redirects=False,
    )
    assert done.status_code == 303, done.text
    assert "First version" in _get(world, f"{ROOT}/layouts/history?code=orders.page")
    assert "Make a file" in _get(world, ROOT)
    assert "From the page" in _get(world, f"{ROOT}/files")
    assert "Version 1" in _get(world, f"{ROOT}/files/make?code=orders.page")
    asked = {
        "csrf_token": token,
        "code": "orders.page",
        "version": "1",
        "data": "orders.book",
    }
    shown = client.post(f"{ROOT}/files/make", data={**asked, "shown": ""})
    assert "content-disposition" not in shown.headers
    assert "Lines: 2" in shown.text and "Total Amount NGN: 14.50" in shown.text
    carried = html.unescape(re.search(r'name="shown" value="([^"]+)"', shown.text)[1])
    first = world["reader"].rows[0]
    first["amount"] = Decimal("11")
    changed = client.post(f"{ROOT}/files/make", data={**asked, "shown": carried})
    assert "changed since" in changed.text
    first["amount"] = Decimal("10.50")
    file = client.post(f"{ROOT}/files/make", data={**asked, "shown": carried})
    assert file.status_code == 200, file.text
    assert file.headers["content-disposition"].startswith("attachment")
    assert file.text.splitlines()[:2] == ["Area,Amount", "north,10.50"]
    world["held"].discard("orders.export")
    assert "Make a file" not in _get(world, ROOT)
    world["held"].discard(layouts.MANAGE)
    assert client.get(f"{ROOT}/layouts").status_code == 403


# -- a second data object: a right per field, private fields, a file kind -------

PAY_ROWS = [
    {
        "id": "1",
        "account": "0001234567",
        "amount": Decimal("1500.5"),
        "bank": "057",
        "payee": "=1+1",
        "note": "n",
        "phone": "0800",
    }
]


class _PayReader:
    def __init__(self) -> None:
        self.rows = [dict(row) for row in PAY_ROWS]

    def count(self, db, scope, query) -> int:
        return len(self.rows)

    def page(self, db, scope, query) -> DatasetPage:
        return DatasetPage([{k: r[k] for k in query.columns} for r in self.rows])


PAY_FIELDS = (
    SourceColumn("id", example="1"),
    SourceColumn("account", label="Account", example="0000000000"),
    SourceColumn("amount", ColumnType.MONEY, "Amount", example=Decimal("1")),
    SourceColumn("bank", label="Bank", example="000"),
    SourceColumn("payee", label="Payee", example="A Person"),
    SourceColumn("note", label="Note", permission="pay.note", example="x"),
    SourceColumn("phone", label="Phone", private=True, example="0"),
)
BANK = FileKind(
    "bank_payments",
    (
        SourceColumn("payee_account", example="0000000000"),
        SourceColumn("amount", ColumnType.MONEY, example=Decimal("1")),
        SourceColumn("bank_code", example="000"),
    ),
    exact=("payee_account", "amount", "bank_code"),
)
FEED = FileFeed(
    "bank_payments",
    "pay.payments",
    {"payee_account": "account", "amount": "amount", "bank_code": "bank"},
)
PAYER = ("pay.read", "pay.export")


@pytest.fixture
def pay(world, monkeypatch) -> _PayReader:
    reader = _PayReader()
    dataset = Dataset(
        "pay.payments",
        "Payments",
        PAY_FIELDS,
        "pay.read",
        reader,
        (
            SourceFilter("phone", reads=("phone",)),
            SourceFilter("note", reads=("note",)),
            # Named like no field, reading one kept by a right, and an open one.
            SourceFilter("contact", reads=("note",), recorded=True),
            SourceFilter("who", reads=("payee",), recorded=True),
        ),
        export_permission="pay.export",
        key="id",
        order=("id",),
    )
    monkeypatch.setattr(contributions, "_datasets", (*contributions._datasets, dataset))
    monkeypatch.setattr(contributions, "_feeds", ((BANK, FEED),))
    return reader


def _columns(*names) -> list[dict]:
    return [{"heading": n, "sources": [{"field": n}]} for n in names]


def _pay_spec(*names, data="pay.payments", **more) -> dict:
    return {"data": data, "file_type": "csv", "columns": _columns(*names), **more}


def _take_pay(world, code, *rights, version=1, **kwargs):
    return _Desk(world, *(rights or PAYER))(
        layouts.make_file,
        code=code,
        version=version,
        dataset_code="pay.payments",
        snapshot=lambda: exports._ports().snapshot(world["tenant"]),
        now=NOW,
        **kwargs,
    )


def _last_audit(world) -> dict:
    with _tenant_session(world["url"], world["tenant"]) as db:
        return db.execute(
            text(
                "SELECT details FROM public.audit_events WHERE action = 'list.export' "
                "ORDER BY occurred_at DESC LIMIT 1"
            )
        ).scalar_one()


@pytest.mark.parametrize(
    "rights",
    [PAYER, ("pay.export", "pay.note"), ("pay.read", "pay.note")],
    ids=["field right missing", "export without read", "read without export"],
)
def test_each_missing_right_refuses_with_an_audit_line(world, pay, rights) -> None:
    _Desk(world).publish("pay.noted", _pay_spec("id", "note"))
    with pytest.raises(ExportRefused):
        _take_pay(world, "pay.noted", *rights)
    assert _last_audit(world)["refused"] == "permission"
    made = _take_pay(world, "pay.noted", *PAYER, "pay.note")
    assert made.result.row_count == 1


def test_a_file_kind_from_layout_to_file(world, pay) -> None:
    desk = _Desk(world)
    with pytest.raises(ReportingRefused, match="Bank code needs its own column"):
        desk(
            layouts.save_draft,
            code="pay.bank",
            name="Bank",
            spec=_pay_spec("payee_account", "amount", data="bank_payments"),
        )
    spec = _pay_spec("payee_account", "amount", "bank_code", data="bank_payments")
    spec["columns"][1]["decimals"] = 2
    assert desk.publish("pay.bank", spec).version == 1
    made = _take_pay(world, "pay.bank")
    assert made.result.body.decode().splitlines() == [
        "payee_account,amount,bank_code",
        "0001234567,1500.50,057",
    ]
    line = _last_audit(world)
    assert (line["layout"], line["layout_version"]) == ("pay.bank", 1)
    assert line["file_kind"] == "bank_payments"
    assert line["file_sha256"] == hashlib.sha256(made.result.body).hexdigest()
    assert made.result.totals == (("amount", "", Decimal("1500.5")),)
    token = layouts.shown_token(made.result)
    pay.rows[0]["amount"] = Decimal("1600")
    with pytest.raises(ExportRefused, match="changed since"):
        _take_pay(world, "pay.bank", expected=layouts.read_token(token))
    assert _last_audit(world)["refused"] == "changed"
    pay.rows[0]["account"] = ""
    with pytest.raises(ExportRefused, match="nothing to write"):
        _take_pay(world, "pay.bank")


def test_text_kept_by_excel_is_read_back_and_protects_no_other(world, pay) -> None:
    spec = _pay_spec("account", "payee")
    spec["columns"][0]["excel_text"] = True
    _Desk(world).publish("pay.kept", spec)
    made = _take_pay(world, "pay.kept")
    assert made.result.body.decode().splitlines()[1] == '"=""0001234567""",\'=1+1'
    pay.rows[0]["account"] = "12-4"
    with pytest.raises(ExportRefused, match="only digits"):
        _take_pay(world, "pay.kept")


def test_formulas_stay_protected_and_an_empty_file_warns(world, pay) -> None:
    _Desk(world).publish("pay.who", _pay_spec("payee", "phone"))
    made = _take_pay(world, "pay.who")
    assert made.result.body.decode().splitlines()[1] == "'=1+1,0800"
    assert made.warnings == ()
    pay.rows.clear()
    assert _take_pay(world, "pay.who").warnings == ("the file holds no record",)
    with pytest.raises(ReportingRefused, match="private"):
        _Desk(world)(
            layouts.save_draft,
            code="pay.fixed",
            name="Fixed",
            spec=_pay_spec("id", filters={"phone": "0800"}),
        )


def test_an_unpublished_layout_makes_nothing(world, pay) -> None:
    _Desk(world)(
        layouts.save_draft, code="pay.new", name="New", spec=_pay_spec("payee")
    )
    with pytest.raises(ReportingRefused, match="not published"):
        _take_pay(world, "pay.new")


def test_another_organisation_sees_no_layout(world, urls) -> None:
    _Desk(world).publish()
    admin_url, _ = urls
    other = _make_tenant(admin_url)
    with _tenant_session(world["url"], other) as db:
        person = Party(
            tenant_id=other, party_type=PartyType.person, display_name="Other"
        )
        db.add(person)
        db.commit()
        theirs = {"world": world, "scope": TenantScope(other), "id": person.id}
    viewer = Viewer(theirs["id"], {layouts.MANAGE, *MAKER}.__contains__, "staff")
    with _tenant_session(world["url"], other) as db:
        kw = {"scope": theirs["scope"], "viewer": viewer}
        assert layouts.list_layouts(db, **kw) == []
        assert layouts.offered(db, **kw) == []
        with pytest.raises(ReportingNotFound):
            layouts.get_layout(db, code="orders.plain", **kw)


def test_two_people_publishing_at_once_make_one_version(world) -> None:
    desk = _Desk(world)
    desk(layouts.save_draft, code="orders.plain", name="Plain", spec=_spec())
    _, seen = desk(layouts.preview, code="orders.plain")
    outcome: list[object] = []

    def second() -> None:
        try:
            outcome.append(
                desk(layouts.publish, code="orders.plain", previewed=seen, now=NOW)
            )
        except ReportingRefused as refused:
            outcome.append(refused)

    with _tenant_session(world["url"], world["tenant"]) as db:
        layouts.publish(
            db,
            scope=desk.scope,
            viewer=desk.viewer,
            code="orders.plain",
            previewed=seen,
            now=NOW,
        )
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(1)
        assert thread.is_alive()  # it waits for the first one's lock
        db.commit()
    thread.join(20)
    assert "nothing has changed" in str(outcome[0])


def test_the_owner_of_the_table_cannot_change_a_version_either(world, urls) -> None:
    _Desk(world).publish()
    admin = create_engine(urls[0])
    for statement in (
        "UPDATE mod_reporting.file_layout_versions SET version = 9",
        "DELETE FROM mod_reporting.file_layout_versions",
    ):
        with pytest.raises(DBAPIError, match="cannot be changed"):
            with admin.begin() as connection:
                connection.execute(
                    text("SELECT set_config('app.current_tenant', :t, true)"),
                    {"t": str(world["tenant"])},
                )
                connection.execute(text(statement))
    admin.dispose()


def test_a_refusal_stands_at_its_column_and_keeps_what_was_typed(world) -> None:
    world["held"].add(layouts.MANAGE)
    edit = _get(world, f"{ROOT}/layouts/edit?data=orders.book")
    token = re.search(r'name="csrf_token" value="([^"]+)"', edit)[1]
    form = {
        "csrf_token": token,
        "data": "orders.book",
        "code": "orders.typed",
        "name": "Typed",
        "file_type": "csv",
        "col-0-name": "Area",
        "col-0-choice": "area",
        "col-1-name": "Amount kept",
        "col-1-choice": "amount",
        "col-1-decimals": "two",
    }
    shown = world["client"].post(f"{ROOT}/layouts/save", data=form).text
    assert "Amount kept" in shown and 'value="two"' in shown
    assert shown.index('name="col-0-name"') < shown.index('id="problem"')
    assert shown.index('id="problem"') < shown.index('name="col-1-name"')
    assert "File layout" in shown


# -- repairs after review ------------------------------------------------------


def _page(world, path: str) -> str:
    return html.unescape(_get(world, f"{ROOT}/{path}"))


def test_the_change_is_shown_from_what_the_person_confirmed(world) -> None:
    desk = _Desk(world)
    desk.publish()
    fixed = _spec()
    fixed["columns"].append({"heading": "Ref", "sources": [{"text": "9999999999"}]})
    desk.publish(spec=fixed)
    desk.publish(spec={**fixed, "filename": "renamed"})
    world["held"].add("orders.export")
    # Nothing confirmed: everything since the first version.
    shown = _page(world, "files/make?code=orders.plain")
    assert "9999999999" in shown and "renamed" in shown
    # Confirmed version 2: only what came after it.
    with _tenant_session(world["url"], world["tenant"]) as db:
        row = db.execute(text("SELECT id FROM mod_reporting.file_layouts")).scalar()
        db.execute(
            text(
                "INSERT INTO mod_reporting.file_layout_seen "
                "(id, tenant_id, layout_id, version, person_id, seen_at) "
                "VALUES (gen_random_uuid(), :t, :l, 2, :p, now())"
            ),
            {"t": world["tenant"], "l": row, "p": world["person"]},
        )
        db.commit()
    shown = _page(world, "files/make?code=orders.plain")
    assert "9999999999" not in shown and "renamed" in shown


def test_a_name_belongs_to_a_version_and_to_one_layout(world) -> None:
    desk = _Desk(world)
    desk.publish("orders.bank", name="Bank file")
    # A draft renames nothing that is live.
    desk(layouts.save_draft, code="orders.bank", name="Old bank", spec=_spec())
    assert [v.name for v in desk(layouts.list_layouts)] == ["Bank file"]
    with pytest.raises(ReportingRefused, match="another layout"):
        desk.publish("orders.other", name="  bank   FILE ")
    # The new name is part of the change that is confirmed.
    _, seen = desk(layouts.preview, code="orders.bank")
    assert (
        desk(layouts.publish, code="orders.bank", previewed=seen, now=NOW).version == 2
    )
    assert [v.name for v in desk(layouts.offered) or desk(layouts.list_layouts)]
    newest, first = desk(layouts.history, code="orders.bank")
    assert (first.spec["name"], newest.spec["name"]) == ("Bank file", "Old bank")
    # The old name is free again, and the pages say which data each is for.
    desk.publish("orders.other", name="Bank file")
    world["held"].add("orders.export")
    assert "Orders" in _page(world, "files")
    assert "For: Orders" in _page(world, "files/make?code=orders.bank")


def test_a_version_cannot_be_truncated(world, urls) -> None:
    _Desk(world).publish()
    admin = create_engine(urls[0])
    for statement in (
        "TRUNCATE mod_reporting.file_layout_versions",
        "TRUNCATE mod_reporting.file_layouts CASCADE",
    ):
        with pytest.raises(DBAPIError, match="cannot be changed"):
            with admin.begin() as connection:
                connection.execute(text(statement))
    admin.dispose()


def test_every_refusal_to_make_a_file_leaves_a_line(world) -> None:
    desk = _Desk(world)
    desk.publish()
    maker = _Desk(world, *MAKER)
    for code, version, why in (
        ("orders.plain", 9, "changed"),
        ("orders.zenith", 1, "layout"),
        ("", 1, "layout"),
    ):
        with pytest.raises(ReportingRefused):
            maker.make(code=code, version=version)
        line = _last_audit(world)
        assert (line["refused"], line.get("layout", "")) == (why, code)
    desk.publish(spec=_spec(heading=False))
    with pytest.raises(ReportingRefused, match="confirm"):
        maker.make(version=2)
    line = _last_audit(world)
    assert (line["refused"], line["layout_version"]) == ("unconfirmed", 2)


def test_the_page_keeps_the_line_of_an_unknown_layout(world) -> None:
    token = re.search(
        r'name="csrf_token" value="([^"]+)"',
        _get(world, f"{ROOT}/layouts/edit?data=orders.book")
        if world["held"].add(layouts.MANAGE) is None
        else "",
    )[1]
    answer = world["client"].post(
        f"{ROOT}/files/make",
        data={
            "csrf_token": token,
            "code": "orders.gone",
            "version": "1",
            "data": "orders.book",
        },
    )
    assert answer.status_code == 404
    assert _last_audit(world)["layout"] == "orders.gone"


def test_other_content_with_the_same_count_and_total_makes_no_file(world, pay) -> None:
    spec = _pay_spec("payee_account", "amount", "bank_code", data="bank_payments")
    spec["columns"][1]["decimals"] = 2
    spec["file_type"] = "xlsx"
    _Desk(world).publish("pay.bank", spec)
    token = layouts.shown_token(_take_pay(world, "pay.bank").result)
    carried = layouts.read_token(token)
    assert _take_pay(world, "pay.bank", expected=carried).result.row_count == 1
    pay.rows[0]["account"] = "7654321000"
    with pytest.raises(ExportRefused, match="changed since"):
        _take_pay(world, "pay.bank", expected=carried)
    assert _last_audit(world)["refused"] == "changed"


def test_two_saves_of_one_new_code_are_refused_not_an_error(world, monkeypatch) -> None:
    desk = _Desk(world)
    desk(layouts.save_draft, code="orders.twice", name="Twice", spec=_spec())
    real = layouts._row
    monkeypatch.setattr(layouts, "_row", lambda *a, **k: None)  # the other request
    with pytest.raises(ReportingRefused, match="a layout of that code exists"):
        desk(layouts.save_draft, code="orders.twice", name="Twice", spec=_spec())
    monkeypatch.setattr(layouts, "_row", real)


@pytest.mark.parametrize("field", ["col-0-zeros", "col-0-decimals"])
def test_a_digit_that_is_no_number_is_an_error_at_its_column(world, field) -> None:
    world["held"].add(layouts.MANAGE)
    edit = _get(world, f"{ROOT}/layouts/edit?data=orders.book")
    token = re.search(r'name="csrf_token" value="([^"]+)"', edit)[1]
    answer = world["client"].post(
        f"{ROOT}/layouts/save",
        data={
            "csrf_token": token,
            "data": "orders.book",
            "code": "orders.sq",
            "name": "Sq",
            "file_type": "csv",
            "col-0-name": "Amount",
            "col-0-choice": "amount",
            field: "\u00b2",
        },
    )
    assert answer.status_code == 200
    assert 'id="problem"' in answer.text and "column 1" in answer.text
    assert 'value="\u00b2"' in html.unescape(answer.text)


def test_history_hides_a_fixed_filter_the_reader_may_not_see(world, pay) -> None:
    desk = _Desk(world, layouts.MANAGE)
    desk.publish("pay.note", _pay_spec("id"))
    desk.publish("pay.note", _pay_spec("id", filters={"note": "secretword"}))
    world["held"].update(PAYER)
    assert "secretword" not in _page(world, "layouts/history?code=pay.note")
    world["held"].add("pay.note")
    assert "secretword" in _page(world, "layouts/history?code=pay.note")


# -- the page and the bank file ------------------------------------------------

#: The template's headings, as the file description of today's maker has them.
ZENITH = (
    (
        "reference",
        "text",
        "TRANSACTION REFERENCE NUMBER (MANDATORY FIELD) This is a unique reference "
        "created by the payer and used to identify a payment. Must not contain "
        "commas semi-colon apostrophe or space. Text format. Alpha-numeric(max. 30 "
        "characters)",
    ),
    (
        "name",
        "text",
        "BENEFICIARY NAME (MANDATORY FIELD) Text format. Alpha-numeric(max. 100 "
        "characters)",
    ),
    (
        "amount",
        "two_decimals_red",
        "PAYMENT AMOUNT (MANDATORY FIELD) Number format with 2 decimal digits. Must "
        "not contain commas semi-colon apostrophe or spaces",
    ),
    (
        "due",
        "date_or_text",
        "PAYMENT DUE DATE (MANDATORY FIELD) This is the effective date of payment. "
        "Format is DD/MM/YYYY (max. 10 characters)",
    ),
    (
        "code",
        "text",
        "BENEFICIARY CODE (MANDATORY FIELD) Unique code assigned by Payer to the "
        "beneficiary. Used on Corporate I-Bank to search for payments made to the "
        "beneficiary. Alphanumeric e.g. staff number. RC no. or name (max. 35 "
        "characters)",
    ),
    (
        "account",
        "text",
        "BENEFICIARY ACCOUNT NUMBER (MANDATORY FIELD) Numeric (10 digits)",
    ),
    (
        "sort_code",
        "text",
        "BENEFICIARY BANK SORT CODE (MANDATORY FIELD) This is used to represent "
        "Beneficiary Bank Name and Payment routing method. Leave blank for Zenith "
        "beneficiaries or use 057. Use first 3-digits for Instant transfer via "
        "InterSwitch. Use 9-digits for non-instant transfer via NEFT",
    ),
    (
        "debit",
        "text",
        "DEBIT ACCOUNT NUMBER (MANDATORY FIELD) This is the account number to debit. "
        "Number format (max. 10 digits)",
    ),
)
_TYPES = {"amount": ColumnType.MONEY, "due": ColumnType.DATE}
_MADE_UP = {
    "reference": "REF001",
    "name": "Ada Example",
    "amount": Decimal("1500.5"),
    "due": date(2026, 3, 2),
    "code": "STAFF-1",
    "account": "0000000001",
    "sort_code": "057",
    "debit": "0000000002",
}


@pytest.fixture
def bank_runs(world, monkeypatch) -> None:
    fields = tuple(
        SourceColumn(
            name,
            _TYPES.get(name, ColumnType.TEXT),
            name.replace("_", " "),
            example=_MADE_UP[name],
            private=False,
        )
        for name, _, _ in ZENITH
    )
    reader = _PayReader()
    reader.rows = [{"id": "1", **_MADE_UP}]
    dataset = Dataset(
        "pay.runs",
        "Runs",
        (SourceColumn("id", example="1"), *fields),
        "pay.read",
        reader,
        export_permission="pay.export",
        key="id",
        order=("id",),
    )
    kind = FileKind(
        "bank_upload",
        fields,
        exact=("reference", "amount", "account", "sort_code", "debit"),
    )
    feed = FileFeed("bank_upload", "pay.runs", {n: n for n, _, _ in ZENITH})
    monkeypatch.setattr(contributions, "_datasets", (*contributions._datasets, dataset))
    monkeypatch.setattr(contributions, "_feeds", ((kind, feed),))


def _token(world, data: str) -> str:
    world["held"].add(layouts.MANAGE)
    edit = _get(world, f"{ROOT}/layouts/edit?data={data}")
    return re.search(r'name="csrf_token" value="([^"]+)"', edit)[1]


def _save(world, data: str, fields: dict, **more) -> str:
    form = {
        "csrf_token": _token(world, data),
        "data": data,
        "code": "bank.one",
        "name": "Bank one",
        "file_type": "xlsx",
        "heading": "true",
        **fields,
        **more,
    }
    if more.get("existing") and "seen" not in more:
        held = _Desk(world)(layouts.get_layout, code="bank.one")
        form["seen"] = layouts.draft_stamp(held.draft)
    answer = world["client"].post(f"{ROOT}/layouts/save", data=form)
    assert answer.status_code == 200, answer.text
    return answer.text


def test_the_whole_bank_file_is_made_on_the_page(world, bank_runs) -> None:
    world["held"].update(PAYER)
    columns = {}
    for n, (field, shown, heading) in enumerate(ZENITH):
        columns |= {
            f"col-{n}-name": heading,
            f"col-{n}-choice": field,
            f"col-{n}-excel_format": shown,
        }
    columns["col-2-decimals"] = "2"
    page = _save(world, "bank_upload", columns, preview="true")
    previewed = re.search(r'name="previewed" value="([0-9a-f]{64})"', page)
    assert previewed, re.findall(r'role="alert">([^<]+)', page)
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
    done = world["client"].post(
        f"{ROOT}/layouts/publish",
        data={"csrf_token": token, "code": "bank.one", "previewed": previewed[1]},
        follow_redirects=False,
    )
    assert done.status_code == 303, done.text
    asked = {"csrf_token": token, "code": "bank.one", "version": "1"}
    asked["data"] = "pay.runs"
    shown = world["client"].post(f"{ROOT}/files/make", data={**asked, "shown": ""})
    carried = html.unescape(re.search(r'name="shown" value="([^"]+)"', shown.text)[1])
    file = world["client"].post(f"{ROOT}/files/make", data={**asked, "shown": carried})
    with zipfile.ZipFile(io.BytesIO(file.content)) as book:
        sheet = html.unescape(book.read("xl/worksheets/sheet1.xml").decode())
        styles = html.unescape(book.read("xl/styles.xml").decode())
    for _, _, heading in ZENITH:
        assert heading in sheet
    assert "0000000001" in sheet
    assert "0.00;[Red]0.00" in styles and "dd/mm/yyyy;@" in styles


def _marked(page: str, name: str) -> bool:
    """The message stands at the field ``name`` and the page jumps to it."""
    at = page.find('id="problem"')
    control = page.find(f'id="f-{name}"', at)
    return 0 <= at < control < at + 600 and f'id="f-{name}-error"' in page


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("name", {"name": " "}),
        ("delimiter", {"file_type": "csv", "delimiter": "0"}),
        ("above", {"above": "{area}"}),
        ("f.", {}),
    ],
    ids=["name", "separator", "lines above", "filter"],
)
def test_a_wrong_entry_is_marked_at_its_field(world, name, fields) -> None:
    if name == "f.":
        name += find_dataset("orders.book").filters[0].name
        fields = {name: "x" * 201}
    column = {"col-0-name": "Area", "col-0-choice": "area"}
    page = _save(world, "orders.book", column, **fields)
    assert _marked(page, name), re.findall(r'role="alert">([^<]+)', page)


def test_what_does_not_fit_the_choice_is_not_stored(world) -> None:
    stale = {
        "col-0-name": "Area",
        "col-0-choice": "area",
        "col-0-decimals": "2",
        "col-0-date": "compact",
        "col-0-width": "20",
        "col-0-excel_format": "text",
    }
    _save(world, "orders.book", stale, file_type="csv", sheet_name="Old")
    draft = _Desk(world)(layouts.get_layout, code="bank.one").draft
    assert draft["sheet_name"] == "Sheet1"
    assert set(draft["columns"][0]) == {"heading", "sources"}
    stale = {"col-0-name": "Area", "col-0-choice": "area", "col-0-excel_text": "true"}
    _save(world, "orders.book", stale, existing="true", delimiter=";")
    draft = _Desk(world)(layouts.get_layout, code="bank.one").draft
    assert draft["delimiter"] == "," and "excel_text" not in draft["columns"][0]


def test_an_older_editor_does_not_overwrite_a_newer_draft(world) -> None:
    columns = {"col-0-name": "Area", "col-0-choice": "area"}
    _save(world, "orders.book", columns)
    first = _Desk(world)(layouts.get_layout, code="bank.one").draft
    older = layouts.draft_stamp(first)
    _save(world, "orders.book", columns, existing="true", name="Newer")

    told = _save(
        world, "orders.book", columns, existing="true", seen=older, name="Older"
    )

    assert "changed since it was read" in told
    assert _Desk(world)(layouts.get_layout, code="bank.one").draft["name"] == "Newer"


def test_a_column_is_compact_and_opens_only_with_a_refusal(world) -> None:
    opened = '<details class="dmui-disclosure dmui-disclosure--column" open'
    columns = {
        "col-0-name": "Area",
        "col-0-choice": "area",
        "col-1-name": "Amount",
        "col-1-choice": "amount",
        "col-1-decimals": "2",
        "col-1-empty": "no",
    }
    page = _save(world, "orders.book", columns)
    assert "col-0-place" not in page and "2 decimals, required" in page
    assert opened not in page
    page = _save(
        world, "orders.book", columns, existing="true", **{"col-1-zeros": "99"}
    )
    assert page.count(opened) == 1
    assert "data-repeat-add" in page and "data-repeat-remove" in page
    assert "<noscript>" in page


@pytest.mark.parametrize(
    ("data", "first", "second", "option", "value"),
    [
        ("orders.book", "amount", "area", "col-0-decimals", "2"),
        ("bank_upload", "due", "name", "col-0-date", "compact"),
    ],
    ids=["decimals", "date pattern"],
)
def test_an_option_the_page_still_shows_is_never_dropped_silently(
    world, bank_runs, data, first, second, option, value
) -> None:
    column = {
        "col-0-name": "First",
        "col-0-choice": first,
        "col-0-fallback": second,
        option: value,
    }
    page = _save(world, data, column)
    at = page.find('id="problem"')
    assert 0 <= at < page.find('name="col-0-name"', at), "no message at the column"
    said = {"col-0-decimals": "numbers and amounts", "col-0-date": "is for dates"}
    assert said[option] in page[at : at + 300]


def test_a_filter_asks_the_right_of_every_field_it_reads(world, pay) -> None:
    holder = _Desk(world, layouts.MANAGE, "pay.note")
    holder.publish("pay.contact", _pay_spec("id", filters={"contact": "x"}))
    with pytest.raises(ExportRefused):
        _take_pay(world, "pay.contact", *PAYER)
    assert _last_audit(world)["refused"] == "permission"
    made = _take_pay(world, "pay.contact", *PAYER, "pay.note")
    assert made.result.row_count == 1
    holder.publish("pay.who", _pay_spec("id", filters={"who": "x"}))
    assert _take_pay(world, "pay.who", *PAYER).result.row_count == 1


def test_a_filter_the_reader_may_not_use_is_neither_offered_nor_told(
    world, pay
) -> None:
    holder = _Desk(world, layouts.MANAGE, "pay.note")
    holder.publish("pay.contact", _pay_spec("id"))
    holder.publish("pay.contact", _pay_spec("id", filters={"contact": "Quill"}))
    world["held"].add(layouts.MANAGE)
    edit = _page(world, "layouts/edit?data=pay.payments")
    assert 'name="f.who"' in edit and 'name="f.contact"' not in edit
    assert "Quill" not in _page(world, "layouts/edit?code=pay.contact")
    assert "Quill" not in _page(world, "layouts/history?code=pay.contact")
    world["held"].add("pay.note")
    assert "Quill" in _page(world, "layouts/history?code=pay.contact")


def test_saving_keeps_a_fixed_filter_the_saver_is_not_shown(world, pay) -> None:
    holder = _Desk(world, layouts.MANAGE, "pay.note")
    holder.publish("pay.contact", _pay_spec("id", filters={"contact": "x"}))
    saved = _Desk(world)(
        layouts.save_draft, code="pay.contact", name="n", spec=_pay_spec("id")
    )
    assert saved.draft["filters"] == {"contact": "x"}
    # One who is shown it may remove it.
    saved = holder(
        layouts.save_draft, code="pay.contact", name="n", spec=_pay_spec("id")
    )
    assert saved.draft["filters"] == {}


def test_a_queued_export_keeps_the_layout_version_asked_for(world, monkeypatch) -> None:
    # The runner is not composed here; the handler is called below.
    monkeypatch.setattr(exports, "enqueue_task", lambda db, **_kwargs: None)
    desk = _Desk(world)
    desk.publish()
    maker = _Desk(world, *MAKER)
    ports = exports._ports()
    monkeypatch.setattr(
        access, "signed_in_viewer", lambda _db, _scope, _who, _as: maker.viewer
    )
    exports.install_export_ports(replace(ports, background=True))
    with _tenant_session(world["url"], world["tenant"]) as db:
        upsert_by_key(
            db,
            exports.INLINE_ROWS.domain,
            exports.INLINE_ROWS.key,
            0,
            tenant_id=world["tenant"],
        )
        db.commit()
    view = maker(
        exports.request_export,
        dataset_code="orders.book",
        file_format=exports.ExportFormat.CSV,
        now=NOW,
        layout="orders.plain",
        version=1,
    )
    assert view.state == exports.ExportState.WAITING
    desk.publish(spec=_spec(heading=False))
    with _tenant_session(world["url"], world["tenant"]) as db:
        exports.run_export(
            db, exports.ExportArgs(export_id=view.id), SimpleNamespace(started_at=NOW)
        )
        db.commit()
    target = maker(exports.open_export, export_id=view.id, now=NOW)
    body = exports.read_export(scope=maker.scope, target=target).content.decode()
    assert body.splitlines()[0] == "Area,Amount,No"


def test_a_layout_of_a_field_that_lost_its_mark_is_refused(world, monkeypatch) -> None:
    desk = _Desk(world)
    desk.publish()
    data = find_dataset("orders.book")
    world["reader"].enforces_uses = True
    columns = tuple(
        replace(c, uses=Use.LIST if c.name == "amount" else Use.FILE)
        for c in data.columns
    )
    again = replace(data, columns=columns)
    monkeypatch.setattr(
        contributions,
        "_datasets",
        tuple(again if d.code == data.code else d for d in contributions._datasets),
    )
    with pytest.raises(ExportRefused, match="'amount' is not marked for files"):
        _Desk(world, *MAKER).make()


def test_a_layout_file_is_not_made_for_one_who_is_not_staff(world) -> None:
    _Desk(world).publish()
    maker = _Desk(world, *MAKER)
    maker.viewer = replace(maker.viewer, audience="customer")
    with pytest.raises(ReportingRefused, match="own people"):
        maker.make()


def _by_person(monkeypatch, reader, right: str) -> None:
    """Somebody who does not hold ``right`` sees the first row only."""
    count, page = type(reader).count, type(reader).page

    def first_only(db, scope, query):
        found = page(reader, db, scope, query)
        if query.viewer.holds(right):
            return found
        return replace(found, rows=list(found.rows)[:1])

    def counted(db, scope, query):
        found = count(reader, db, scope, query)
        return found if query.viewer.holds(right) else min(1, found)

    monkeypatch.setattr(reader, "page", first_only)
    monkeypatch.setattr(reader, "count", counted)


def test_a_layout_file_holds_what_its_maker_sees_with_see_all(
    world, monkeypatch
) -> None:
    _Desk(world).publish()
    _by_person(monkeypatch, world["reader"], "orders.all")
    assert _Desk(world, *MAKER, "orders.all").make().result.row_count == 2
    assert _Desk(world, *MAKER).make().result.row_count == 1


def test_a_bank_file_holds_what_its_maker_sees_and_is_refused_else(
    world, pay, monkeypatch
) -> None:
    _Desk(world).publish(code="pay.bank", spec=_pay_spec("account", "amount"))
    data = find_dataset("pay.payments")
    again = replace(data, sees_all="orders.all")
    monkeypatch.setattr(
        contributions,
        "_datasets",
        tuple(again if d.code == data.code else d for d in contributions._datasets),
    )
    pay.rows.append({**pay.rows[0], "id": "99", "account": "0000000099"})
    every = _take_pay(world, "pay.bank").result.row_count
    assert every > 1
    _by_person(monkeypatch, pay, "orders.all")
    made = _take_pay(world, "pay.bank", *PAYER, "orders.all")
    assert made.result.row_count == every
    _by_person(monkeypatch, pay, "pay.unnamed")
    with pytest.raises(ReportingRefused, match="what you see"):
        _take_pay(world, "pay.bank", *PAYER, "orders.all", "pay.unnamed")
