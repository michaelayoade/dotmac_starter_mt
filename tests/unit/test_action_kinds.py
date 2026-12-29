"""R1: kinds of action, reasons, error words and the derived version."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.audit import AuditEvent, audit_audience, write_audit_event
from dotmac_kernel.idempotency import IdempotencyConflict, IdempotencyRecord
from dotmac_kernel.list_action import (
    ACTION_EVENT,
    CHANGED,
    ActionFailed,
    ActionForbidden,
    ActionTarget,
    CommandSaved,
    CommandWrote,
    CountsChanged,
    run_action,
    run_one,
    run_target,
)
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.lists import (
    ACTION_REASON_REQUIRED,
    ACTION_WORDS,
    HELP_ACTION_LIMIT,
    STAFF,
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FieldErrors,
    ListContext,
    ListSpec,
    ListSpecError,
    RecordChanged,
    VersionSpec,
    asked_fields,
    counted_seal,
    derived_version,
    validate_lists,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.monitoring.logs import RedactingFormatter
from dotmac_kernel.monitoring.settings import MonitoringSettings
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.web_surfaces import LocalizedText, WebPage, WebSurfaceContribution
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from fastapi import APIRouter
from sqlalchemy import Numeric, String, Uuid, event, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

KEY = b"k" * 32
SECRET = "password=hunter2"


def _t(i: str, d: str) -> LocalizedText:
    return LocalizedText(i, d)


class _Probe(DeclarativeBase):
    pass


class Thing(_Probe):
    __tablename__ = "kind_probe"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(String(80))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    seen: Mapped[str] = mapped_column(String(80), default="")


@pytest.fixture
def things(db, tenant_row):
    _Probe.metadata.create_all(db.connection())
    made = [
        Thing(id=uuid.uuid4(), tenant_id=tenant_row.id, name=f"t{n}") for n in (1, 2)
    ]
    db.add_all(made)
    db.flush()
    return [str(t.id) for t in made]


class Reader:
    def records(self, ctx, ids):
        found = ctx.db.scalars(
            select(Thing).where(
                Thing.id.in_([uuid.UUID(i) for i in ids]),
                Thing.tenant_id == ctx.tenant_id,
            )
        )
        return {str(t.id): {"id": str(t.id), "name": t.name} for t in found}

    def page(self, ctx, query):
        return list(self.records(ctx, query).values())

    def count(self, ctx, query):
        return 0

    def ids(self, ctx, query, *, limit):
        return []

    def rows(self, ctx, query, *, limit):
        return []


def _version():
    return derived_version(
        Thing,
        kind="thing",
        key=Thing.id,
        organisation=Thing.tenant_id,
        fields=(Thing.name, Thing.amount),
    )


def _rename(ctx, record_id, values, expected_version):
    ctx.db.get(Thing, uuid.UUID(record_id)).seen += "x"
    ctx.db.flush()


def _spec(*actions: ActionSpec, **kw: Any) -> ListSpec:
    fields: dict[str, Any] = {
        "code": "thing.list",
        "title": _t("l", "Things"),
        "route": "things",
        "read": "thing.read",
        "columns": "thing.list",
        "reader": Reader(),
        "version": _version(),
        "actions": actions,
    }
    fields.update(kw)
    return ListSpec(**fields)


def _action(how: ActionKind | None, command=_rename, code="go", **kw: Any):
    if how in (ActionKind.CHANGE, ActionKind.HARD):
        kw.setdefault("confirm", _t("c", "Changes it."))
    if how is ActionKind.HARD:
        kw.setdefault("counted", _t("n", "Changes {n} things."))
        kw.setdefault("counts", lambda ctx, record: {"n": 1})
    return ActionSpec(
        code, _t("a", "Go"), kw.pop("permission", "thing.act"), command, how=how, **kw
    )


def _nothing(ctx, record_id, values, expected_version):
    return None


def _ctx(db, tenant, perms=("thing.read", "thing.act"), now=None) -> ListContext:
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor="alice",
        actor_id="alice",
        now=now or datetime.now(UTC),
        permissions=frozenset(perms),
        audience=STAFF,
    )


def _version_of(ctx, spec, record_id) -> str:
    return spec.reader.records(ctx, [record_id])[record_id]["version"]


def _counted(ctx, spec, record_id, code="go") -> str | None:
    """What a preview would hand back for a hard action."""
    action = spec.action(code)
    if action.how is not ActionKind.HARD:
        return None
    record = spec.reader.records(ctx, [record_id])[record_id]
    return counted_seal(ctx, code, record_id, action.counts(ctx, record))


def _run(ctx, spec, record_id, values=None, *, key=None, version=None, code="go"):
    return run_action(
        ctx,
        spec,
        code,
        record_id,
        values or {},
        version or _version_of(ctx, spec, record_id),
        key=key or uuid.uuid4().hex,
        counted=_counted(ctx, spec, record_id, code),
    )


def _lines(db) -> list[AuditEvent]:
    return list(
        db.scalars(select(AuditEvent).where(AuditEvent.action == "list.action"))
    )


def _seen(db, record_id) -> str:
    return db.scalar(select(Thing.seen).where(Thing.id == uuid.UUID(record_id)))


def _require_reason(db, tenant) -> None:
    spec = ACTION_REASON_REQUIRED
    upsert_by_key(db, spec.domain, spec.key, True, tenant_id=tenant.id)


# -- declarations -------------------------------------------------------------


@pytest.mark.parametrize(
    ("how", "extra"),
    [
        (ActionKind.LOOK, {"confirm": _t("c", "C")}),
        (ActionKind.LOOK, {"bulk": True, "confirm": _t("c", "C")}),
        (ActionKind.LOOK, {"on": "list"}),
        (ActionKind.HELP, {"confirm": _t("c", "C")}),
        (ActionKind.HELP, {"on": "list"}),
        (ActionKind.CHANGE, {"confirm": None}),
        (ActionKind.HARD, {"confirm": None}),
        (ActionKind.HARD, {"counted": None, "counts": None}),
        (ActionKind.HARD, {"on": "list", "counted": None, "counts": None}),
        (ActionKind.CHANGE, {"fields": (ActionField("reason", _t("r", "R")),)}),
        (ActionKind.SHOW_SECRET, {"confirm": _t("c", "C")}),
        (ActionKind.SHOW_SECRET, {"bulk": True, "confirm": _t("c", "C")}),
        (ActionKind.SHOW_SECRET, {"on": "list"}),
        (ActionKind.SHOW_SECRET, {"initial": lambda c, r: {}}),
    ],
)
def test_a_kind_refuses_a_declaration_that_breaks_its_rules(how, extra) -> None:
    given = {"confirm": _t("c", "C")} if how is ActionKind.CHANGE else {}
    if how is ActionKind.HARD:
        given = {
            "confirm": _t("c", "C"),
            "counted": _t("n", "{n}"),
            "counts": lambda c, r: {"n": 1},
        }
    with pytest.raises(ListSpecError):
        ActionSpec("a", _t("a", "A"), "p", _rename, how=how, **{**given, **extra})


def test_a_change_with_fields_needs_no_confirm_and_a_secret_show_has_no_button() -> (
    None
):
    field = ActionField("name", _t("f", "Name"))
    ActionSpec("a", _t("a", "A"), "p", _rename, how=ActionKind.CHANGE, fields=(field,))
    shown = ActionSpec("a", _t("a", "A"), "p", _rename, how=ActionKind.SHOW_SECRET)
    assert shown.row is False


@pytest.mark.parametrize("permission", ["thing.read", "thing.act"])
def test_showing_a_secret_needs_its_own_right(permission) -> None:
    catalogue = ColumnCatalogueSpec(
        "thing.list",
        (ColumnSpec("name", _t("n", "Name"), sortable=True),),
        default_sort="name",
    )
    manifest = ModuleManifest(
        code="thing",
        version="0.1.0",
        permissions=[
            PermissionSpec("thing.read", "r"),
            PermissionSpec("thing.act", "a"),
        ],
        column_catalogues=(catalogue,),
        web_surfaces=(
            WebSurfaceContribution(
                code="console",
                facet="staff_admin",
                routers=(APIRouter(),),
                supported_ui_contract_versions=frozenset({1}),
                pages=(WebPage("things", _t("p", "P")),),
            ),
        ),
        lists=(
            _spec(
                _action(ActionKind.HELP, code="help"),
                _action(ActionKind.SHOW_SECRET, code="show", permission=permission),
            ),
        ),
    )
    with pytest.raises(ListSpecError, match="own permission"):
        validate_lists(
            [manifest],
            permissions=PermissionCatalogue.from_manifests([manifest]),
            catalogues={"thing.list": ("thing", catalogue)},
        )


# -- rights and refusals ------------------------------------------------------


@pytest.mark.parametrize("how", list(ActionKind))
def test_every_kind_needs_both_rights_when_run(db, tenant_row, things, how) -> None:
    called: list[str] = []
    spec = _spec(_action(how, lambda *a: called.append("x")))
    for perms in (("thing.read",), ("thing.act",)):
        with pytest.raises(ActionForbidden):
            _run(_ctx(db, tenant_row, perms), spec, things[0], version="v")
    assert called == []


def test_showing_a_secret_is_refused_and_no_command_runs(db, tenant_row, things):
    called: list[str] = []
    spec = _spec(_action(ActionKind.SHOW_SECRET, lambda *a: called.append("x")))
    with pytest.raises(ActionRefused) as refused:
        _run(_ctx(db, tenant_row), spec, things[0])
    assert refused.value.word == ACTION_WORDS["unavailable"]
    assert called == [] and _lines(db) == []


# -- recorded, limited, reads only --------------------------------------------


@pytest.mark.parametrize("how", [ActionKind.HELP, ActionKind.CHANGE])
def test_one_line_per_action_and_a_second_send_adds_none(
    db, tenant_row, things, how
) -> None:
    spec = _spec(_action(how))
    ctx = _ctx(db, tenant_row)
    version = _version_of(ctx, spec, things[0])
    for _ in range(2):
        _run(ctx, spec, things[0], key="one-form", version=version)
    (line,) = _lines(db)
    assert (line.entity_type, line.entity_id) == ("thing.list", things[0])
    assert line.details == {"action": "go", "kind": how.value, "audience": STAFF}
    assert line.actor_id == "alice"
    assert _seen(db, things[0]) == "x"


def test_a_look_runs_without_a_version_and_writes_nothing(db, tenant_row, things):
    called: list[str] = []
    spec = _spec(_action(ActionKind.LOOK, lambda *a: called.append("x")))
    _run(_ctx(db, tenant_row), spec, things[0], version="stale")
    assert called == ["x"] and _lines(db) == []


def test_a_look_that_writes_is_refused_and_nothing_stays(db, tenant_row, things):
    spec = _spec(_action(ActionKind.LOOK, _rename))
    with pytest.raises(ActionFailed):
        _run(_ctx(db, tenant_row), spec, things[0])
    db.expire_all()
    assert _seen(db, things[0]) == ""
    assert CommandWrote is not None


def test_help_is_limited_per_person(db, tenant_row, things) -> None:
    upsert_by_key(
        db,
        HELP_ACTION_LIMIT.domain,
        HELP_ACTION_LIMIT.key,
        2,
        tenant_id=tenant_row.id,
    )
    spec = _spec(_action(ActionKind.HELP))
    now = datetime.now(UTC)
    ctx = _ctx(db, tenant_row, now=now)
    _run(ctx, spec, things[0])
    _run(ctx, spec, things[1])
    with pytest.raises(ActionRefused) as refused:
        _run(ctx, spec, things[0])
    assert refused.value.word == ACTION_WORDS["too_often"]
    assert _seen(db, things[0]) == "x" and len(_lines(db)) == 2
    _run(_ctx(db, tenant_row, now=now + timedelta(seconds=61)), spec, things[0])
    assert _seen(db, things[0]) == "xx"


# -- reasons ------------------------------------------------------------------


def test_a_hard_action_needs_a_reason_records_it_and_keeps_it_from_the_command(
    db, tenant_row, things
) -> None:
    got: list[Mapping[str, str]] = []
    spec = _spec(_action(ActionKind.HARD, lambda c, i, v, e: got.append(dict(v))))
    ctx = _ctx(db, tenant_row)
    for values in ({}, {"reason": "  "}):
        with pytest.raises(FieldErrors) as errors:
            _run(ctx, spec, things[0], values)
        assert list(errors.value.errors) == ["reason"]
    assert got == [] and _lines(db) == []
    _run(ctx, spec, things[0], {"reason": "duplicate"})
    assert got == [{}]
    assert _lines(db)[0].details["reason"] == "duplicate"


def test_a_change_asks_a_reason_only_when_the_setting_says(db, tenant_row, things):
    spec = _spec(_action(ActionKind.CHANGE))
    ctx = _ctx(db, tenant_row)
    assert asked_fields(ctx, spec.action("go")) == ()
    with pytest.raises(ActionRefused):  # not asked, so not accepted
        _run(ctx, spec, things[0], {"reason": "r"})
    _require_reason(db, tenant_row)
    assert [f.name for f in asked_fields(ctx, spec.action("go"))] == ["reason"]
    with pytest.raises(FieldErrors):
        _run(ctx, spec, things[0])
    _run(ctx, spec, things[0], {"reason": "r"})
    assert _lines(db)[0].details["reason"] == "r"


def test_an_action_without_a_kind_is_as_it_was(db, tenant_row, things) -> None:
    def refuses(ctx, record_id, values, expected_version):
        raise ActionRefused("plain_reason")

    _require_reason(db, tenant_row)
    ctx = _ctx(db, tenant_row)
    plain = _spec(_action(None))
    _run(ctx, plain, things[0])
    assert asked_fields(ctx, plain.action("go")) == () and _lines(db) == []
    with pytest.raises(ActionRefused) as refused:
        _run(ctx, _spec(_action(None, refuses)), things[0])
    assert refused.value.reason == "plain_reason"  # the screen words it

    def breaks(ctx, record_id, values, expected_version):
        raise RuntimeError("as before")

    with pytest.raises(RuntimeError, match="as before"):
        _run(ctx, _spec(_action(None, breaks)), things[0])


# -- error words --------------------------------------------------------------


def test_a_refusal_reaches_the_person_only_as_a_declared_word(db, tenant_row, things):
    word = _t("thing.refused.closed", "It is closed")

    def raw(ctx, record_id, values, expected_version):
        raise ActionRefused(f"IntegrityError: {SECRET}")

    def declared(ctx, record_id, values, expected_version):
        raise ActionRefused(word)

    ctx = _ctx(db, tenant_row)
    with pytest.raises(ActionRefused) as refused:
        _run(ctx, _spec(_action(ActionKind.CHANGE, raw)), things[0])
    assert refused.value.word == ACTION_WORDS["refused"]
    assert SECRET not in str(refused.value) + refused.value.reason
    with pytest.raises(ActionRefused) as refused:
        spec = _spec(_action(ActionKind.CHANGE, declared, refusals=(word,)))
        _run(ctx, spec, things[0])
    assert refused.value.word == word
    # a word the action did not declare is a reference, never its text
    with pytest.raises(ActionFailed):
        _run(ctx, _spec(_action(ActionKind.CHANGE, declared)), things[0])


def test_an_unexpected_error_is_a_reference_and_a_log_line_without_values(
    db, tenant_row, things, caplog
) -> None:
    def breaks(ctx, record_id, values, expected_version):
        ctx.db.get(Thing, uuid.UUID(record_id)).seen = "half"
        ctx.db.flush()
        raise RuntimeError(f"column {SECRET} is wrong")

    spec = _spec(_action(ActionKind.HARD, breaks))
    with caplog.at_level(logging.ERROR, "dotmac_kernel.list_action"):
        with pytest.raises(ActionFailed) as failed:
            _run(_ctx(db, tenant_row), spec, things[0], {"reason": "my-reason"})
    reference = failed.value.reference
    assert reference and SECRET not in str(failed.value)
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    (record,) = caplog.records
    assert record.request_id == reference
    line = RedactingFormatter(
        MonitoringSettings.load(defaults={"service_name": "t"}), "web"
    ).format(record)
    assert "RuntimeError" in line and reference in line and "breaks" in line
    assert "hunter2" not in line and "my-reason" not in line
    assert _seen(db, things[0]) == "" and _lines(db) == []


def test_bulk_shows_declared_words_and_records_each_record(db, tenant_row, things):
    def command(ctx, record_id, values, expected_version):
        if record_id == things[1]:
            raise ActionRefused(SECRET)
        _rename(ctx, record_id, values, expected_version)

    spec = _spec(_action(ActionKind.HARD, command, bulk=True))
    ctx = _ctx(db, tenant_row)
    with pytest.raises(bulk.BulkFieldsInvalid):
        bulk.preview_bulk(ctx, spec, "go", things, key=KEY)
    preview = bulk.preview_bulk(
        ctx, spec, "go", things, key=KEY, values={"reason": "tidy"}
    )
    result = bulk.run_bulk(ctx, spec, preview.token, key=KEY)
    by_id = {o.id: (o.outcome, o.reason) for o in result.outcomes}
    assert by_id[things[0]] == (bulk.DONE, None)
    assert by_id[things[1]] == (bulk.REFUSED, ACTION_WORDS["refused"].default)
    (line,) = _lines(db)
    assert line.entity_id == things[0] and line.details["reason"] == "tidy"


# -- the runner saves ---------------------------------------------------------


@pytest.mark.parametrize("how", [None, ActionKind.CHANGE, ActionKind.LOOK])
@pytest.mark.parametrize("call", ["commit", "rollback"])
def test_a_command_that_saves_or_undoes_is_refused(
    db, tenant_row, things, how, call
) -> None:
    def command(ctx, record_id, values, expected_version):
        ctx.db.get(Thing, uuid.UUID(record_id))
        getattr(ctx.db, call)()

    spec = _spec(_action(how, command))
    expected = CommandSaved if how is None else ActionFailed
    with pytest.raises(expected):
        _run(_ctx(db, tenant_row), spec, things[0])


def test_a_swallowed_commit_refusal_still_refuses(db, tenant_row, things) -> None:
    def command(ctx, record_id, values, expected_version):
        try:
            ctx.db.commit()
        except Exception:  # noqa: S110 - swallowing is what is tested
            pass

    with pytest.raises(CommandSaved) as refused:
        _run(_ctx(db, tenant_row), _spec(_action(None, command)), things[0])
    assert not isinstance(refused.value, AssertionError)


# -- the derived version ------------------------------------------------------


def test_the_derived_version_follows_the_changeable_fields_only(
    db, tenant_row, things
) -> None:
    spec = _spec(_action(ActionKind.CHANGE))
    ctx = _ctx(db, tenant_row)
    record_id = things[0]
    first = _version_of(ctx, spec, record_id)
    assert first == spec.version.read(ctx, record_id)
    assert first != _version_of(ctx, spec, things[1]) and "t1" not in first
    thing = db.get(Thing, uuid.UUID(record_id))
    thing.seen = "matched"  # not a changeable field
    db.flush()
    assert spec.version.read(ctx, record_id) == first
    thing.amount = Decimal("0.00")  # null and zero differ
    db.flush()
    assert spec.version.read(ctx, record_id) != first


def test_a_stale_form_is_changed_and_nothing_runs(db, tenant_row, things) -> None:
    spec = _spec(_action(ActionKind.CHANGE))
    ctx = _ctx(db, tenant_row)
    seen = _version_of(ctx, spec, things[0])
    db.get(Thing, uuid.UUID(things[0])).name = "colleague"
    db.flush()
    with pytest.raises(RecordChanged):
        _run(ctx, spec, things[0], version=seen)
    assert _seen(db, things[0]) == "" and _lines(db) == []


def test_the_derived_version_is_keyed_and_bound_to_the_tenant(
    db, tenant_row, things, monkeypatch
) -> None:
    from dotmac_kernel.config import settings

    version = _version()
    ctx = _ctx(db, tenant_row)
    first = version.read(ctx, things[0])
    other = replace(ctx, tenant_id=uuid.uuid4(), actor="bob", actor_id="bob")
    assert version.read(other, things[0]) is None
    assert version.many(other, things) == {}
    assert version.read(ctx, "not-an-id") is None
    monkeypatch.setattr(settings, "session_hash_secret", "another-secret")
    assert version.read(ctx, things[0]) != first
    monkeypatch.setattr(settings, "session_hash_secret", "")
    with pytest.raises(ListSpecError):
        version.read(ctx, things[0])


def test_equal_records_and_other_readers_get_other_versions(
    db, tenant_row, things
) -> None:
    for record_id in things:
        db.get(Thing, uuid.UUID(record_id)).name = "same"
    db.flush()
    ctx = _ctx(db, tenant_row)
    version = _version()
    first, second = (version.read(ctx, i) for i in things)
    assert first != second
    bob = replace(ctx, actor="bob", actor_id="bob")
    assert version.read(bob, things[0]) != first
    other_kind = derived_version(
        Thing,
        kind="other",
        key=Thing.id,
        organisation=Thing.tenant_id,
        fields=(Thing.name, Thing.amount),
    )
    assert other_kind.read(ctx, things[0]) != first


def test_a_field_the_person_may_not_change_is_not_read_or_overwritten(
    db, tenant_row, things
) -> None:
    version = derived_version(
        Thing,
        kind="thing",
        key=Thing.id,
        organisation=Thing.tenant_id,
        fields=(Thing.name, Thing.amount),
        state=(Thing.seen,),
        change_rights={"amount": "thing.money"},
    )
    assert version.rights == ("thing.money",)
    spec = _spec(_action(ActionKind.CHANGE, _rename), version=version)
    ctx = _ctx(db, tenant_row)
    seen = _version_of(ctx, spec, things[0])
    statements: list[str] = []
    bind = db.connection()

    def note(conn, cursor, statement, *rest) -> None:
        statements.append(statement)

    event.listen(bind, "before_cursor_execute", note)
    spec.version.many(ctx, things)
    spec.version.read(ctx, things[0])
    event.remove(bind, "before_cursor_execute", note)
    assert statements and not any("amount" in s for s in statements)
    thing = db.get(Thing, uuid.UUID(things[0]))
    thing.amount = Decimal("9.00")  # a colleague with the right
    db.flush()
    _run(ctx, spec, things[0], version=seen)
    db.expire_all()
    assert (thing.amount, thing.seen) == (Decimal("9.00"), "x")
    richer = _ctx(db, tenant_row, ("thing.read", "thing.act", "thing.money"))
    before = version.read(richer, things[0])
    thing.amount = Decimal("10.00")
    db.flush()
    assert version.read(richer, things[0]) != before


def test_a_secret_is_never_part_of_a_version() -> None:
    class Base(DeclarativeBase):
        pass

    class Device(Base):
        __tablename__ = "secret_probe"
        id: Mapped[int] = mapped_column(primary_key=True)
        tenant_id: Mapped[int] = mapped_column()
        wifi_pass: Mapped[str] = mapped_column(String(80))
        api_token: Mapped[str] = mapped_column(String(80))

    for attribute in (Device.wifi_pass, Device.api_token):
        with pytest.raises(ListSpecError, match="secret"):
            derived_version(
                Device,
                kind="device",
                key=Device.id,
                organisation=Device.tenant_id,
                fields=(attribute,),
            )


# -- several rights (all of them) ---------------------------------------------


def test_several_rights_mean_all_of_them(db, tenant_row, things) -> None:
    spec = _spec(_action(None, permission=("thing.act", "thing.money")))
    for perms in (
        ("thing.read", "thing.act"),
        ("thing.read", "thing.money"),
    ):
        ctx = _ctx(db, tenant_row, perms)
        assert not ctx.can(spec.action("go").permission)
        with pytest.raises(ActionForbidden):
            _run(ctx, spec, things[0])
    _run(
        _ctx(db, tenant_row, ("thing.read", "thing.act", "thing.money")),
        spec,
        things[0],
    )
    assert _seen(db, things[0]) == "x"
    with pytest.raises(ListSpecError):
        _action(None, permission=())


# -- the request fingerprint --------------------------------------------------


def test_the_request_fingerprint_is_keyed_and_its_row_expires(
    db, tenant_row, things, monkeypatch
) -> None:
    from dotmac_kernel.config import settings

    field = ActionField("number", _t("f.n", "Number"))
    spec = _spec(_action(None, lambda *a: None, fields=(field,)))
    ctx = _ctx(db, tenant_row)
    version = _version_of(ctx, spec, things[0])
    typed = {"number": "08030000000"}
    _run(ctx, spec, things[0], typed, key="k1", version=version)
    row = db.scalar(select(IdempotencyRecord))
    plain = hashlib.sha256(
        json.dumps(["alice", things[0], typed, version], sort_keys=True).encode()
    ).hexdigest()
    assert row.fingerprint != plain
    assert row.expires_at is not None
    assert row.expires_at.replace(tzinfo=UTC) == ctx.now + timedelta(hours=24)
    with pytest.raises(IdempotencyConflict):  # never answered "saved"
        _run(ctx, spec, things[0], {"number": "other"}, key="k1", version=version)
    monkeypatch.setattr(settings, "session_hash_secret", "another-secret")
    with pytest.raises(IdempotencyConflict):
        _run(ctx, spec, things[0], typed, key="k1", version=version)


def test_a_version_is_written_by_hand_or_derived_never_neither() -> None:
    with pytest.raises(ListSpecError):
        VersionSpec(read=lambda c, i: None)


# -- a target that is no list row ---------------------------------------------


def test_a_target_without_a_record_runs_on_the_same_runner(db, tenant_row) -> None:
    """A settings page: a kind, no record id, a version and a right."""
    stored = {"version": "v1"}
    saved: list[str] = []

    def save(ctx, record_id, values, expected_version):
        saved.append(expected_version)
        stored["version"] = "v2"

    version = VersionSpec(
        read=lambda ctx, record_id: stored["version"], many=lambda ctx, ids: {}
    )

    def target(seen, how=ActionKind.CHANGE):
        return ActionTarget(
            kind="settings.pay",
            record_id=None,
            version=seen,
            right="pay.manage",
            action=ActionSpec(
                "save",
                _t("a.save", "Save"),
                "pay.write",
                save,
                on="list",
                how=how,
            ),
            current=version,
        )

    ctx = _ctx(db, tenant_row, ("pay.manage", "pay.write"))
    for one_right in (("pay.manage",), ("pay.write",)):
        with pytest.raises(ActionForbidden):
            run_target(_ctx(db, tenant_row, one_right), target("v1"), {}, key="k0")
    with pytest.raises(RecordChanged):
        run_target(ctx, target("v0"), {}, key="k1")
    with pytest.raises(ActionRefused):
        run_target(ctx, target(None), {}, key="k2")
    assert saved == []
    assert not run_target(ctx, target("v1"), {}, key="k3").replayed
    assert run_target(ctx, target("v1"), {}, key="k3").replayed
    assert saved == ["v1"]
    line = db.scalars(select(AuditEvent).where(AuditEvent.action == ACTION_EVENT)).one()
    assert (line.entity_type, line.entity_id) == ("settings.pay", None)


# -- audience -----------------------------------------------------------------


@pytest.mark.parametrize("how", [None, ActionKind.CHANGE, ActionKind.LOOK])
def test_only_staff_run_actions_and_a_refused_run_saves_nothing(
    db, tenant_row, things, how
) -> None:
    extra = {} if how is ActionKind.LOOK else {"confirm": _t("c", "C"), "bulk": True}
    spec = _spec(_action(how, **extra))
    staff = _ctx(db, tenant_row)
    version = _version_of(staff, spec, things[0])
    customer = replace(staff, audience="customer")
    assert customer.can("thing.act")  # the right alone is not enough
    with pytest.raises(ActionForbidden):
        _run(customer, spec, things[0], version=version)
    with pytest.raises(ActionForbidden):
        run_one(customer, spec, spec.action("go"), things[0], {}, version)
    assert _seen(db, things[0]) == ""
    assert not _lines(db)


def test_an_audience_is_always_said_and_stands_in_the_audit_line(
    db, tenant_row, things
) -> None:
    with pytest.raises(TypeError):
        ListContext(db, tenant_row.id, "a", "a", datetime.now(UTC))
    spec = _spec(_action(ActionKind.HELP, _nothing))
    _run(_ctx(db, tenant_row), spec, things[0])
    assert _lines(db)[-1].details["audience"] == STAFF


# -- counts are bound to the preview -----------------------------------------


def test_changed_counts_refuse_the_hard_action_and_nothing_is_saved(
    db, tenant_row, things
) -> None:
    held = {"n": 1}
    spec = _spec(
        _action(ActionKind.HARD, _rename, bulk=True, counts=lambda c, r: dict(held))
    )
    ctx = _ctx(db, tenant_row)
    seen = _counted(ctx, spec, things[0])
    preview = preview_bulk(
        ctx, spec, "go", things, key=b"k" * 32, values={"reason": "why"}
    )
    assert preview.counts == {"n": 2}
    held["n"] = 2
    version = _version_of(ctx, spec, things[0])
    for counted in (seen, None, "forged"):
        with pytest.raises(CountsChanged):
            run_action(
                ctx,
                spec,
                "go",
                things[0],
                {"reason": "why"},
                version,
                key=uuid.uuid4().hex,
                counted=counted,
            )
    done = run_bulk(ctx, spec, preview.token, key=b"k" * 32)
    assert {o.outcome for o in done.outcomes} == {CHANGED}
    assert _seen(db, things[0]) == "" and not _lines(db)


# -- every line written while an action runs says the audience ----------------


@pytest.mark.parametrize("how", [None, ActionKind.CHANGE])
def test_a_commands_own_audit_line_carries_the_audience(
    db, tenant_row, things, how
) -> None:
    def command(ctx, record_id, values, expected_version):
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=ctx.actor_id,
            action=ACTION_EVENT,
            entity_type="thing.own",
            details={"note": "mine"},
        )

    spec = _spec(_action(how, command, confirm=_t("c", "C")))
    _run(_ctx(db, tenant_row), spec, things[0])
    own = [line for line in _lines(db) if line.entity_type == "thing.own"]
    assert own[0].details == {"note": "mine", "audience": STAFF}
    assert audit_audience.get() is None  # and nothing outside an action


def test_an_audit_line_written_inside_a_bulk_action_carries_the_audience(
    db, tenant_row, things
) -> None:
    def command(ctx, record_id, values, expected_version):
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="user",
            actor_id=ctx.actor_id,
            action=ACTION_EVENT,
            entity_type="thing.own",
            details={"note": "mine"},
        )

    spec = _spec(_action(ActionKind.CHANGE, command, bulk=True, confirm=_t("c", "C")))
    ctx = _ctx(db, tenant_row)
    preview = bulk.preview_bulk(ctx, spec, "go", things, key=KEY)
    bulk.run_bulk(ctx, spec, preview.token, key=KEY)
    own = [line for line in _lines(db) if line.entity_type == "thing.own"]
    assert len(own) == len(things)
    assert all(line.details == {"note": "mine", "audience": STAFF} for line in own)
    assert audit_audience.get() is None
