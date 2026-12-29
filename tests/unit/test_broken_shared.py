"""Actions that always ended in an error, each gone through without a database.
Stand-ins are the real classes where a name or a signature was the fault.
Written new, not run."""

from __future__ import annotations

import io
import uuid
from dataclasses import fields
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_customers import deletion, name_change
from dotmac_expenses import web as expenses_web
from dotmac_files import restored
from dotmac_files.contracts import FileState, Found, StoredObjectRef
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_forms import public as forms_public
from dotmac_imports import pages
from dotmac_imports.contracts import ImportMode, ImportRunView
from dotmac_kernel import account_notices, action_preview, channels
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import SourceColumn
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_reporting import exports, figures, kept
from dotmac_reporting import web as reporting_web
from dotmac_reporting.datasets import Viewer
from dotmac_sales import intake

TENANT, PERSON = uuid.uuid4(), uuid.uuid4()
NOW = datetime(2026, 1, 5, tzinfo=UTC)
CONNECTED = channels.Channel("email", "E-mail", address=channels.EMAIL)


def _nothing(*args: Any, **kwargs: Any) -> None:
    return None


def test_a_preview_names_the_fields_it_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    table = sa.Table(
        "zz_things",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tenant_id", sa.Uuid),
        sa.Column("name", sa.String),
        schema="mod_zz",
    )
    data = SimpleNamespace(columns=(SourceColumn("name", label="Name"),))
    monkeypatch.setattr(action_preview, "dataset_for", lambda ctx, code: data)
    monkeypatch.setattr(action_preview, "_ids_seen", lambda *a: ())
    monkeypatch.setattr(action_preview, "record_shown", _nothing)
    monkeypatch.setattr(action_preview, "retired_said", lambda *a: a[-1])
    row = SimpleNamespace(name="One")
    found = SimpleNamespace(one_or_none=lambda: row)
    ctx: Any = SimpleNamespace(
        db=SimpleNamespace(execute=lambda query: found),
        tenant_id=TENANT,
        actor_id=str(PERSON),
        audience=action_preview.STAFF,
        can=lambda right: True,
    )
    kind: Any = SimpleNamespace(
        read="zz.thing.read", code="thing", name="Thing", title="name"
    )
    line = SimpleNamespace(action="changed", entity_id=str(uuid.uuid4()))
    shown = action_preview._shown(
        ctx,
        (kind, SimpleNamespace(__table__=table)),  # type: ignore[arg-type]
        line,
        [{"field": "name", "old": "Two", "new": "One"}],
    )
    assert shown is not None
    assert shown.fields == (("Name", "Two", "One"),)


def test_a_dated_report_shows_and_says_where_to_keep_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    days = (date(2026, 1, 1), date(2026, 1, 31))
    shape = figures.ReportShape("zz.data")
    dataset: Any = SimpleNamespace(
        code="zz.data", dated=True, export_permission=None, filters=()
    )
    asked = reporting_web._Asked(
        "report:zz", "A report", dataset, shape, shape, None, days, None
    )
    result = SimpleNamespace(
        columns=(), rows=(), total_columns=(), totals=(), period_end=None
    )
    drawn: dict[str, Any] = {}
    for owner, name, stand_in in (
        (reporting_web, "_period", lambda caller, params: (days, None)),
        (reporting_web, "_asked", lambda caller, params: asked),
        (reporting_web, "_controls", lambda caller, dataset, shape: {}),
        (reporting_web, "_table", _nothing),
        (reporting_web, "surface_path", lambda request, name: f"/{name}"),
        (reporting_web, "render", lambda request, name, context: drawn.update(context)),
        (figures, "copies", lambda db, **k: ()),
        (figures, "run_report", lambda db, **k: result),
        (figures, "may_close", lambda viewer, dataset, shape: False),
        (exports, "my_exports", lambda db, **k: ()),
        (kept, "may_keep", lambda viewer, ref, dataset, shape: True),
        (kept, "places", lambda db, tenant_id, viewer, first, last: ("here",)),
    ):
        monkeypatch.setattr(owner, name, stand_in)
    caller = reporting_web._Caller(
        None,  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        SimpleNamespace(id=TENANT),  # type: ignore[arg-type]
        Viewer(PERSON, lambda right: False, action_preview.STAFF),
        {},
    )
    reporting_web._report_page(caller, {"ref": "report:zz"})
    assert drawn["keep_places"] == ("here",)


class _Stop(Exception):
    pass


def test_an_export_is_checked_in_the_audience_it_was_asked_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[str] = []

    def check(context: Any, dataset: Any, **kwargs: Any) -> None:
        said.append(context.audience)
        raise _Stop

    asked = SimpleNamespace(datasets=(), layout=None, fields=(), filters={}, parts=())
    for name, stand_in in (
        ("require_account", _nothing),
        ("_permitted", lambda *a: SimpleNamespace(code="zz.data")),
        ("require_staff", _nothing),
        ("_ports", object),
        ("_asked", lambda *a, **k: asked),
        ("check_dataset_export", check),
    ):
        monkeypatch.setattr(exports, name, stand_in)
    viewer = Viewer(PERSON, lambda right: True, action_preview.STAFF)
    with pytest.raises(_Stop):
        exports.request_export(
            object(),  # type: ignore[arg-type]
            scope=TenantScope(TENANT),
            viewer=viewer,
            dataset_code="zz.data",
            file_format=next(iter(exports.ExportFormat)),
            now=NOW,
        )
    assert said == [action_preview.STAFF]


def test_an_approver_opens_a_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    line = uuid.uuid4()
    road = SimpleNamespace(staff_take=lambda ctx, kind, record, file: ctx.audience)
    claim = SimpleNamespace(lines=(SimpleNamespace(id=line),))
    monkeypatch.setattr(expenses_web, "_waiting", _nothing)
    monkeypatch.setattr(expenses_web, "_claim", lambda db, **k: claim)
    monkeypatch.setattr(expenses_web, "record_files_road", lambda: road)
    taken: Any = expenses_web.claim_receipt(
        uuid.uuid4(),
        line,
        uuid.uuid4(),
        None,  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        SimpleNamespace(id=TENANT),  # type: ignore[arg-type]
        SimpleNamespace(id=PERSON),  # type: ignore[arg-type]
    )
    assert taken == action_preview.STAFF


def test_a_notice_reaches_the_held_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    def held(db: Any, tenant_id: Any, party_id: Any, code: str) -> list[channels.Held]:
        return [channels.Held("a@example.test")] if code == "email" else []

    monkeypatch.setattr(channels, "person_addresses", held)
    monkeypatch.setattr(account_notices, "_phone_channel", lambda *a: "")
    monkeypatch.setattr(account_notices, "resolve", lambda *a, **k: 30)
    monkeypatch.setattr(account_notices, "_gone", lambda *a: ())
    db: Any = SimpleNamespace(get=_nothing, scalars=lambda query: ())
    found = account_notices._known(db, TENANT, PERSON)
    assert found == [("email", "a@example.test")]


@pytest.mark.parametrize(
    ("module", "values"),
    [(deletion, {}), (name_change, {"new_name": "Another name"})],
)
def test_a_customers_request_tells_the_staff(
    monkeypatch: pytest.MonkeyPatch, module: Any, values: dict[str, str]
) -> None:
    staff = SignedInPerson(
        id=PERSON,
        tenant_id=TENANT,
        display_name="Staff",
        email=None,
        audience=action_preview.STAFF,
        permissions=frozenset(),
    )
    told: dict[str, Any] = {}
    monkeypatch.setattr(module, "holders", lambda db, tenant_id, code: (staff,))
    monkeypatch.setattr(module, "raise_notice", lambda *a, **k: told.update(k))
    account = SimpleNamespace(
        id=uuid.uuid4(), tenant_id=TENANT, status="active", display_name="A name"
    )
    db = SimpleNamespace(
        get=lambda *a, **k: account, scalar=_nothing, add=_nothing, flush=_nothing
    )
    ctx: Any = SimpleNamespace(db=db, tenant_id=TENANT, actor_id=str(PERSON), now=NOW)
    module._ask(ctx, uuid.uuid4(), values | {"customer_id": account.id})
    assert told["audiences"] == {"staff": [PERSON]}


def test_a_missing_file_is_written_back(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[str] = []

    class Disk(LocalDiskStorageProvider):
        def put(
            self,
            key: str,
            content: Any,
            *,
            content_type: str,
            size_bytes: int,
            checksum_sha256: str,
        ) -> None:
            written.append(content_type)

    file_id = uuid.uuid4()
    scope = TenantScope(TENANT)
    target = StoredObjectRef(
        file_id,
        scope,
        "local",
        f"tenants/{TENANT}/files/{file_id}",
        FileState.MISSING,
        "a.pdf",
        1,
        "application/pdf",
        "0" * 64,
    )
    seen = iter((Found.MISSING, Found.GOOD))
    for name, stand_in in (
        ("reconciliation_target", lambda db, **k: target),
        ("restored_copy", lambda code: object()),
        ("installed_provider", lambda code: Disk.__new__(Disk)),
        ("_read_copy", lambda copy, target: io.BytesIO(b"a")),
        ("examine_object", lambda provider, **k: next(seen)),
        ("record_check", _nothing),
    ):
        monkeypatch.setattr(restored, name, stand_in)
    row = SimpleNamespace(state=FileState.MISSING, deleted_at=None)
    db: Any = SimpleNamespace(scalar=lambda query: row)
    assert restored.put_back(db, scope, file_id) == Found.GOOD
    assert written == ["application/pdf"]


def test_a_public_form_names_the_channel_it_asks_a_yes_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = (SimpleNamespace(channel=CONNECTED),)
    monkeypatch.setattr(channels, "connections_known", lambda: True)
    monkeypatch.setattr(channels, "offered", lambda db, tenant_id, purpose: offered)
    opening: Any = SimpleNamespace(tenant_id=TENANT, consent_text="Yes, write.")
    target: Any = SimpleNamespace(yes_per_channel=lambda db, tenant_id, channel: True)
    asked: Any = SimpleNamespace(questions=(SimpleNamespace(key="email"),))
    boxes = forms_public._yes_boxes(object(), opening, target, (asked,))  # type: ignore[arg-type]
    assert boxes == [("email", "By E-mail: Yes, write.")]


def test_the_channels_offered_for_an_enquiry_are_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = (SimpleNamespace(channel=CONNECTED),)
    monkeypatch.setattr(channels, "offered", lambda db, tenant_id, purpose: offered)
    ctx: Any = SimpleNamespace(db=object(), tenant_id=TENANT)
    assert intake._offer_channels(ctx) == [("email", "E-mail")]


def test_using_a_matching_keeps_the_row_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = {item.name: None for item in fields(ImportRunView)}
    said |= {
        "id": uuid.uuid4(),
        "kind": "zz.things",
        "status": "failed",
        "dry_run": False,
        "mode": ImportMode.ALL_OR_NOTHING.value,
        "source_file_id": uuid.uuid4(),
        "source_checksum_sha256": "0" * 64,
        "source_delimiter": ",",
        "sheet": "",
        "heading_row": 1,
    }
    run = ImportRunView(**said)  # type: ignore[arg-type]
    found = SimpleNamespace(
        run=run,
        kind=SimpleNamespace(code="zz.things"),
        headings=("Name",),
        ask_apostrophe=False,
    )
    given: dict[str, Any] = {}

    def create(db: Any, caller: Any, **kwargs: Any) -> Any:
        given.update(kwargs)
        return SimpleNamespace(id=uuid.uuid4())

    for name, stand_in in (
        ("columns", lambda at, run_id: found),
        ("_missing", lambda kind, mapping: False),
        ("create_dry_run", create),
        ("remember", _nothing),
        ("_start", _nothing),
    ):
        monkeypatch.setattr(pages, name, stand_in)
    places = [["Sheet1", 2]]
    stored = SimpleNamespace(row_places=places)
    at: Any = SimpleNamespace(
        db=SimpleNamespace(get=lambda model, key: stored),
        tenant_id=TENANT,
        caller=SimpleNamespace(person_id=PERSON),
    )
    pages.match(at, run.id, pairs={"Name": "name"}, apostrophe="")
    assert given["row_places"] == places
