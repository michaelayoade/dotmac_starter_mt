"""R1 on PostgreSQL: two people under the derived version, one double click of a
limited action, and what the shared routes show. Needs ``TEST_DATABASE_URL``."""

from __future__ import annotations

import dataclasses
import html
import re
import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
from dotmac_kernel import dataset_query
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.dataset_query import THIS_ORGANISATION, QueryRefused
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import CommandSaved, run_action
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.lists import (
    ACTION_REASON_REQUIRED,
    HELP_ACTION_LIMIT,
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FieldErrors,
    ListContext,
    ListSpec,
    RecordChanged,
    derived_version,
)
from dotmac_kernel.messaging.handlers import EventHandlerRegistry
from dotmac_kernel.messaging.relay_process import purge_expired_records, purge_list_keys
from dotmac_kernel.middleware.observability import ObservabilityMiddleware
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.web_surfaces import LocalizedText as T
from fastapi.testclient import TestClient
from sqlalchemy import Uuid, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from tests import test_outbox_relay_process_pg as relay
from tests import test_staff_workspace_lists_pg as staff
from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_staff_workspace_lists_pg import TOKEN, env  # noqa: F401

SECRET = "password=hunter2"


class _Base(DeclarativeBase):
    pass


class Thing(_Base):
    __tablename__ = "kind_probe"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str]


class Reader:
    def records(self, ctx, ids):
        found = ctx.db.execute(
            text("SELECT id::text, name FROM kind_probe WHERE id::text = ANY(:i)"),
            {"i": list(ids)},
        ).mappings()
        return {r["id"]: dict(r) for r in found}

    def page(self, ctx, query):
        return []

    def count(self, ctx, query):
        return 0

    def ids(self, ctx, query, *, limit):
        return []

    def rows(self, ctx, query, *, limit):
        return []


def _rename(name):
    def command(ctx, record_id, values, expected_version):
        ctx.db.execute(
            text("UPDATE kind_probe SET name = :n WHERE id::text = :i"),
            {"n": name, "i": record_id},
        )

    return command


def _spec(*actions: ActionSpec) -> ListSpec:
    return ListSpec(
        code="kind.list",
        title=T("k.t", "Kinds"),
        route="kinds",
        read="probe.read",
        columns="kind.list",
        reader=Reader(),
        version=derived_version(
            Thing,
            kind="kind",
            key=Thing.id,
            organisation=Thing.tenant_id,
            fields=(Thing.name,),
        ),
        actions=actions,
    )


def _change(code, name, how=ActionKind.CHANGE):
    return ActionSpec(
        code,
        T("k.a", "Change"),
        "probe.close",
        _rename(name),
        how=how,
        confirm=None if how is ActionKind.HELP else T("k.c", "Renames it."),
    )


@pytest.fixture
def thing(admin_session: Session, tenant_a, kept_catalogues: None):
    # the audit line needs the registry an app would have installed
    install_audit_actions(AuditActionRegistry.from_manifests([]))
    admin_session.execute(
        text("CREATE TABLE kind_probe (id uuid PRIMARY KEY, tenant_id uuid, name text)")
    )
    record_id = str(uuid.uuid4())
    admin_session.execute(
        text("INSERT INTO kind_probe VALUES (:i, :t, 'first')"),
        {"i": record_id, "t": tenant_a.id},
    )
    admin_session.commit()
    yield record_id
    admin_session.rollback()
    admin_session.execute(text("DROP TABLE IF EXISTS kind_probe"))
    admin_session.commit()


def _ctx(session: Session, tenant_id) -> ListContext:
    return ListContext(
        db=session,
        tenant_id=tenant_id,
        actor="alice",
        actor_id="alice",
        now=datetime.now(UTC),
        permissions=frozenset({"probe.read", "probe.close"}),
        audience="staff",
    )


def _race(admin_session, tenant, spec, code, record_id, keys):
    """Send one form from two sessions, the second while the first is unsaved."""
    bind = admin_session.get_bind()
    first, second = Session(bind), Session(bind)
    outcome: dict[str, object] = {}
    seen = spec.version.read(_ctx(first, tenant.id), record_id)
    first.rollback()

    def send_second() -> None:
        try:
            outcome["second"] = run_action(
                _ctx(second, tenant.id), spec, code, record_id, {}, seen, key=keys[1]
            )
            second.commit()
        except Exception as exc:  # the test reports it
            outcome["error"] = exc

    try:
        outcome["first"] = run_action(
            _ctx(first, tenant.id), spec, code, record_id, {}, seen, key=keys[0]
        )
        worker = threading.Thread(target=send_second)
        worker.start()
        time.sleep(1.0)
        assert worker.is_alive(), "the second send did not wait: the race is not real"
        first.commit()
        worker.join(timeout=20)
        assert not worker.is_alive()
    finally:
        first.close()
        second.close()
    admin_session.rollback()
    return outcome


def test_two_people_saving_the_second_is_told_it_changed(
    admin_session: Session, tenant_a, thing
) -> None:
    spec = _spec(_change("go", "second-wins?"))
    outcome = _race(admin_session, tenant_a, spec, "go", thing, ("form-a", "form-b"))
    assert isinstance(outcome.get("error"), RecordChanged)
    lines = admin_session.execute(
        text("SELECT count(*) FROM audit_events WHERE action = 'list.action'")
    ).scalar_one()
    assert lines == 1


def test_a_double_click_of_a_limited_action_runs_and_counts_once(
    admin_session: Session, tenant_a, thing
) -> None:
    spec = _spec(_change("go", "sent", ActionKind.HELP))
    outcome = _race(admin_session, tenant_a, spec, "go", thing, ("one", "one"))
    assert "error" not in outcome, outcome.get("error")
    assert outcome["second"].replayed is True  # type: ignore[attr-defined]
    lines = admin_session.execute(
        text("SELECT count(*) FROM audit_events WHERE action = 'list.action'")
    ).scalar_one()
    assert lines == 1


def test_two_runs_at_once_cannot_both_be_the_last_one_allowed(
    admin_session: Session, tenant_a, thing
) -> None:
    upsert_by_key(
        admin_session,
        HELP_ACTION_LIMIT.domain,
        HELP_ACTION_LIMIT.key,
        1,
        tenant_id=tenant_a.id,
    )
    admin_session.commit()
    spec = _spec(_change("go", "sent", ActionKind.HELP))
    outcome = _race(admin_session, tenant_a, spec, "go", thing, ("one", "two"))
    assert isinstance(outcome.get("error"), ActionRefused), outcome
    lines = admin_session.execute(
        text("SELECT count(*) FROM audit_events WHERE action = 'list.action'")
    ).scalar_one()
    assert lines == 1


def _ends(how):
    def command(ctx, record_id, values, expected_version):
        ctx.db.execute(
            text("UPDATE kind_probe SET name = 'saved' WHERE id::text = :i"),
            {"i": record_id},
        )
        if how == "session":
            ctx.db.commit()
        elif how == "connection":
            ctx.db.connection().commit()
        else:
            ctx.db.execute(text(how))

    return command


@pytest.mark.parametrize("how", ["session", "connection", "COMMIT", "end"])
def test_a_command_that_commits_saves_nothing(
    admin_session: Session, tenant_a, thing, how
) -> None:
    spec = _spec(ActionSpec("go", T("k.a", "Go"), "probe.close", _ends(how)))
    session = Session(admin_session.get_bind())
    try:
        ctx = _ctx(session, tenant_a.id)
        seen = spec.version.read(ctx, thing)
        with pytest.raises(CommandSaved) as refused:
            run_action(ctx, spec, "go", thing, {}, seen, key="k")
        assert "never commits" in str(refused.value.__context__ or refused.value)
        session.rollback()
    finally:
        session.close()
    admin_session.rollback()
    name = admin_session.execute(text("SELECT name FROM kind_probe")).scalar_one()
    assert name == "first"


# -- the shared routes --------------------------------------------------------


def _breaks(ctx, record_id, values, expected_version):
    raise RuntimeError(f"cannot write {SECRET}")


def _refuses(ctx, record_id, values, expected_version):
    raise ActionRefused(f"cannot write {SECRET}")


def _field_text(ctx, record_id, values, expected_version):
    raise FieldErrors({"note": f"bad value {SECRET}"})


def _database_error(ctx, record_id, values, expected_version):
    ctx.db.execute(text("SELECT CAST(:v AS integer)"), {"v": SECRET})


def _domain_error(ctx, record_id, values, expected_version):
    raise ConflictError(f"duplicate {SECRET}")


def _route_action(code, how, command, **kw):
    if how is not None:
        kw.setdefault("confirm", T(f"probe.k.{code}", f"Effect of {code}."))
    return ActionSpec(
        code,
        T(f"probe.a.{code}", code.title()),
        "probe.close",
        command,
        how=how,
        **kw,
    )


ROUTE_ACTIONS = (
    _route_action("breaks", ActionKind.CHANGE, _breaks),
    _route_action("refuses", ActionKind.CHANGE, _refuses),
    _route_action("tidy", ActionKind.CHANGE, staff._close),
    _route_action(
        "wipe_text", None, _refuses, confirm=T("probe.k.wt", "W."), bulk=True
    ),
    _route_action("plain_refuses", None, _refuses),
    _route_action("plain_database", None, _database_error),
    _route_action("plain_domain", None, _domain_error),
    _route_action(
        "plain_fields",
        None,
        _field_text,
        fields=(ActionField("note", T("probe.f.note", "Note")),),
    ),
    _route_action(
        "wipe",
        ActionKind.HARD,
        staff._close,
        tone="negative",
        counted=T("probe.k.n", "Wipes {n} lines."),
        counts=lambda ctx, record: {"n": 7},
        bulk=True,
    ),
)


@pytest.fixture
def kinds(request, monkeypatch: pytest.MonkeyPatch):
    probe = dataclasses.replace(
        staff.PROBE,
        lists=(
            dataclasses.replace(staff.SPEC, reader=staff.READER, actions=ROUTE_ACTIONS),
        ),
    )
    monkeypatch.setattr(staff, "PROBE", probe)
    monkeypatch.setattr(staff, "MODULES", [probe, staff.ws_manifest.module])
    environment = request.getfixturevalue("env")
    environment.app.add_middleware(ObservabilityMiddleware)
    return environment


def _client(environment, who="supervisor") -> TestClient:
    client = environment.client(who)
    client._transport.raise_server_exceptions = False
    return client


def _url(kind: str, record_id: str, version=1, key="k-1") -> str:
    return f"/lists/probe.list/{kind}/{record_id}?version={version}&key={key}"


def _post(client, url, token, **data):
    return client.post(url, data={"csrf_token": token, **data})


def _state(environment, record_id):
    return tuple(
        environment.sql(
            "SELECT state, version FROM list_probe WHERE id::text = :i", i=record_id
        )[0]
    )


def test_an_unexpected_error_shows_a_reference_and_never_its_text(kinds) -> None:
    record = kinds.rows["a"][4]
    client = _client(kinds)
    token = kinds.token(client)
    response = client.post(
        _url("actions/breaks", record),
        data={"csrf_token": token},
        headers={"accept": "text/html"},
    )
    assert response.status_code == 500
    assert "hunter2" not in response.text and "RuntimeError" not in response.text
    assert re.search(r"Reference ID: [0-9a-f-]{32,36}", response.text)


def test_a_refusal_shows_the_declared_word_not_the_text(kinds) -> None:
    record = kinds.rows["a"][4]
    client = _client(kinds)
    token = kinds.token(client)
    response = _post(client, _url("actions/refuses", record), token)
    assert response.status_code == 409
    assert "hunter2" not in response.text and "This is not allowed" in response.text


@pytest.mark.parametrize(
    ("action", "status"),
    [("plain_refuses", 409), ("plain_database", 500), ("plain_domain", 500)],
)
def test_no_action_draws_text_that_was_not_declared(kinds, action, status) -> None:
    record = kinds.rows["a"][4]
    client = _client(kinds)
    token = kinds.token(client)
    for address in (f"actions/{action}", f"form/{action}"):
        response = client.post(
            _url(address, record, key=address),
            data={"csrf_token": token},
            headers={"accept": "text/html"},
        )
        assert response.status_code == status, response.text
        assert "hunter2" not in response.text
        if status == 500:
            assert "Reference ID: " in response.text


def test_a_field_refusal_built_from_text_is_not_drawn(kinds) -> None:
    record = kinds.rows["a"][4]
    client = _client(kinds)
    token = kinds.token(client)
    response = _post(client, _url("form/plain_fields", record), token, note="x")
    assert response.status_code == 400
    assert "hunter2" not in response.text and "This is not allowed" in response.text


def test_bulk_draws_no_undeclared_reason(kinds) -> None:
    record = kinds.rows["a"][4]
    client = _client(kinds)
    token = kinds.token(client)
    preview = _post(
        client,
        "/lists/probe.list/bulk/preview",
        token,
        code="wipe_text",
        ids=[record],
    )
    signed = re.search(r'name="token" value="([^"]+)"', preview.text).group(1)
    run = client.post(
        "/lists/probe.list/bulk/run", data={"csrf_token": token, "token": signed}
    )
    assert run.status_code == 200
    assert "hunter2" not in run.text
    assert "This is not available." in run.text


def _posts_to(page) -> str:
    """Where the drawn form posts: the address carries what was shown."""
    action = re.search(r'<form[^>]*action="([^"]*/actions/[^"]+)"', page.text)
    return html.unescape(action.group(1))


def test_a_hard_action_shows_counts_and_asks_a_reason_on_show_and_on_run(
    kinds,
) -> None:
    record = kinds.rows["a"][4]
    supervisor = _client(kinds)
    page = supervisor.get(_url("actions/wipe", record))
    assert page.status_code == 200
    assert "Wipes 7 lines." in page.text and 'name="reason"' in page.text
    token = TOKEN.search(page.text).group(1)
    # the page posts the counts it showed; without them it is previewed again
    blind = _post(supervisor, _url("actions/wipe", record), token, reason="old")
    assert blind.status_code == 409 and "Wipes 7 lines." in blind.text
    shown = _posts_to(page)
    empty = _post(supervisor, shown, token)
    assert empty.status_code == 400 and "This is required" in empty.text
    assert _state(kinds, record) == ("open", 1)
    done = _post(supervisor, shown, token, reason="old")
    assert done.status_code == 303
    assert _state(kinds, record) == ("closed", 2)
    assert kinds.sql(
        "SELECT details->>'reason' FROM audit_events WHERE action = 'list.action'"
    ) == [("old",)]
    # the right, on showing and again on running
    agent = _client(kinds, "agent")
    other = kinds.rows["a"][6]
    agent_token = kinds.token(agent)
    assert agent.get(_url("actions/wipe", other)).status_code == 404
    assert agent.get(_url("form/wipe", other)).status_code == 404
    for kind in ("actions/wipe", "form/wipe"):
        assert (
            _post(agent, _url(kind, other), agent_token, reason="x").status_code == 404
        )
    assert _state(kinds, other) == ("open", 1)


def test_ones_own_account_stays_refused_on_the_form_address(kinds) -> None:
    mine = str(kinds.staff["supervisor"][1])
    kinds.sql(
        "INSERT INTO list_probe (id, tenant_id, name) VALUES (:i, :t, 'me')",
        i=mine,
        t=str(kinds.tenants["a"]),
    )
    supervisor = _client(kinds)
    token = kinds.token(supervisor)
    for kind in ("actions/wipe", "form/wipe"):
        assert supervisor.get(_url(kind, mine)).status_code == 409
        sent = _post(supervisor, _url(kind, mine), token, reason="x")
        assert sent.status_code == 409
    assert _state(kinds, mine) == ("open", 1)


def test_bulk_of_a_hard_action_asks_the_reason_before_the_preview(kinds) -> None:
    a = kinds.rows["a"]
    supervisor = _client(kinds)
    token = kinds.token(supervisor)
    url = "/lists/probe.list/bulk/preview"
    asked = _post(supervisor, url, token, code="wipe", ids=[a[4], a[6]])
    assert asked.status_code == 200 and 'name="reason"' in asked.text
    preview = _post(supervisor, url, token, code="wipe", ids=[a[4], a[6]], reason="old")
    assert preview.status_code == 200
    assert _state(kinds, a[4]) == ("open", 1)
    signed = re.search(r'name="token" value="([^"]+)"', preview.text).group(1)
    run = supervisor.post(
        "/lists/probe.list/bulk/run", data={"csrf_token": token, "token": signed}
    )
    assert run.status_code == 200
    assert _state(kinds, a[4]) == ("closed", 2)


def test_a_change_asks_its_reason_when_the_tenant_says(kinds) -> None:
    record = kinds.rows["a"][4]
    supervisor = _client(kinds)
    assert 'name="reason"' not in supervisor.get(_url("actions/tidy", record)).text
    with Session(kinds.admin.get_bind()) as session:
        upsert_by_key(
            session,
            ACTION_REASON_REQUIRED.domain,
            ACTION_REASON_REQUIRED.key,
            True,
            tenant_id=kinds.tenants["a"],
        )
        session.commit()
    page = supervisor.get(_url("actions/tidy", record))
    assert 'name="reason"' in page.text and "Effect of tidy." in page.text
    token = TOKEN.search(page.text).group(1)
    assert _post(supervisor, _url("actions/tidy", record), token).status_code == 400
    done = _post(supervisor, _url("actions/tidy", record), token, reason="why")
    assert done.status_code == 303


def test_an_unexpected_error_outside_the_runner_shows_the_number_in_the_log(
    kinds, monkeypatch
) -> None:
    from dotmac_kernel import errors
    from dotmac_kernel.logging import request_id_var
    from dotmac_staff_workspace import list_ops

    def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    logged: list[str | None] = []
    monkeypatch.setattr(list_ops, "open_list", broken)
    monkeypatch.setattr(
        errors.logger,
        "exception",
        lambda *a, **k: logged.append(request_id_var.get()),
    )
    response = _client(kinds).get(
        _url("actions/wipe", kinds.rows["a"][4]), headers={"accept": "text/html"}
    )
    assert response.status_code == 500 and SECRET not in response.text
    reference = re.search(r"Reference ID: ([0-9a-f-]{36})", response.text).group(1)
    assert logged == [reference]


def _once(admin_session: Session, tenant, record_id):
    """One single action and one bulk action, each leaving its repeat mark."""
    one = _change("go", "single")
    many = dataclasses.replace(_change("all", "bulk"), bulk=True)
    spec = _spec(one, many)
    session = Session(admin_session.get_bind())
    try:
        ctx = _ctx(session, tenant.id)
        seen = spec.version.read(ctx, record_id)
        run_action(ctx, spec, "go", record_id, {}, seen, key="once")
        session.commit()
        ctx = _ctx(session, tenant.id)
        secret = b"k" * 32
        preview = preview_bulk(ctx, spec, "all", [record_id], key=secret)
        run_bulk(ctx, spec, preview.token, key=secret)
        session.commit()
    finally:
        session.close()
    admin_session.rollback()


def _marks(admin_session: Session) -> dict[str, bool]:
    found = admin_session.execute(
        text(
            "SELECT scope, expires_at IS NOT NULL FROM idempotency_records "
            "WHERE scope IN ('list.action', 'list.bulk', 'kept.scope')"
        )
    ).all()
    admin_session.rollback()
    return dict(found)


runtime, cleanup = relay.runtime, relay.cleanup


def test_the_relay_removes_the_marks_of_both_roads_once_they_end(
    admin_session: Session,
    tenant_a,
    thing,
    runtime,
    cleanup,
) -> None:
    _once(admin_session, tenant_a, thing)
    assert _marks(admin_session) == {"list.action": True, "list.bulk": True}
    admin_session.execute(
        text(
            "INSERT INTO idempotency_records "
            "SELECT (jsonb_populate_record(r, jsonb_build_object('id', "
            "gen_random_uuid(), 'scope', 'kept.scope'))).* "
            "FROM idempotency_records r WHERE scope = 'list.action'"
        )
    )
    admin_session.commit()
    stop = threading.Event()
    registry = EventHandlerRegistry()

    purge_expired_records(runtime, registry, stop=stop)
    assert len(_marks(admin_session)) == 3, "a mark that has not ended was removed"

    admin_session.execute(
        text("UPDATE idempotency_records SET expires_at = now() - interval '1 day'")
    )
    admin_session.commit()
    # an app without a relay calls it from its own schedule
    purge_list_keys(runtime)
    assert set(_marks(admin_session)) == {"kept.scope"}


class Single(_Base):
    """A table with no column saying whose a row is."""

    __tablename__ = "kind_single"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    name: Mapped[str]


def _single_version(organisation=THIS_ORGANISATION, model=Single):
    return derived_version(
        model,
        kind="kind",
        key=model.id,
        organisation=organisation,
        fields=(model.name,),
    )


def test_the_version_of_one_organisations_table_is_read_for_that_one_only(
    admin_session: Session, tenant_a, thing, monkeypatch
) -> None:
    admin_session.execute(
        text("CREATE TABLE kind_single (id uuid PRIMARY KEY, name text)")
    )
    admin_session.execute(
        text("INSERT INTO kind_single VALUES (:i, 'only')"), {"i": thing}
    )
    try:
        monkeypatch.setattr(dataset_query, "_served", tenant_a.id)
        version = _single_version()
        assert version.read(_ctx(admin_session, tenant_a.id), thing)
        for organisation in (uuid.uuid4(), None):
            ctx = _ctx(admin_session, organisation)
            with pytest.raises(QueryRefused):
                version.read(ctx, thing)
        monkeypatch.setattr(dataset_query, "_served", None)
        with pytest.raises(QueryRefused):
            version.read(_ctx(admin_session, tenant_a.id), thing)
    finally:
        admin_session.rollback()


def test_no_organisation_never_matches_a_record_without_one(
    admin_session: Session, tenant_a, thing
) -> None:
    admin_session.execute(text("UPDATE kind_probe SET tenant_id = NULL"))
    version = _single_version(Thing.tenant_id, Thing)
    with pytest.raises(QueryRefused):
        version.read(_ctx(admin_session, None), thing)
    admin_session.rollback()


def test_a_table_with_an_organisation_column_must_declare_it() -> None:
    with pytest.raises(ValueError):
        _single_version(model=Thing)
