"""The change history in an app with its own people: no identity tables."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime

import dotmac_ui
import pytest
import sqlalchemy as sa
from dotmac_kernel import web_deps
from dotmac_kernel.attach import attach_modules
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.config import settings
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import get_db
from dotmac_kernel.history_rights import HistoryReader
from dotmac_kernel.lists import STAFF
from dotmac_kernel.middleware.tenant import TenantResolverMiddleware
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyRoleGrantHistory,
    PartyType,
    PortalAccess,
    Role,
)
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import DomainSetting, SettingDomain
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_settings_admin.history import (
    _LIST,
    READ,
    READ_GONE,
    HistorySourceError,
    changes_text,
    clear_history_sources,
    module,
    read_page,
    register_history_source,
)
from fastapi.testclient import TestClient
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.pool import StaticPool

from tests.process_catalogues import restored_process_catalogues
from tests.unit.test_attach_modules import TENANT, host, spec


class _Base(DeclarativeBase):
    pass


@audited(record=False, private=("pay",))
class _Staff(_Base):
    __tablename__ = "history_probe_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(sa.String(40))
    pay: Mapped[int] = mapped_column()


_OLD = sa.Table(
    "audit_trail",
    sa.MetaData(),
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("tenant_id", sa.Uuid()),
    sa.Column("occurred_at", sa.DateTime(timezone=True)),
    sa.Column("actor", sa.String),
    sa.Column("action", sa.String),
    sa.Column("record_type", sa.String),
    sa.Column("record_id", sa.String),
    sa.Column("old_values", sa.JSON),
    sa.Column("new_values", sa.JSON),
)


class _Source:
    cookie_names = frozenset({"app_session"})
    permissions = frozenset({READ, READ_GONE})

    def identify(self, request, *, tenant, surface, audiences):
        if not request.cookies.get("app_session"):
            return None
        return SignedInPerson(
            id=uuid.UUID(int=1),
            tenant_id=TENANT.id,
            display_name="Ada",
            email=None,
            audience="staff",
            permissions=self.permissions,
        )

    def sign_in_url(self, request, *, audiences):
        return "/login"


def _event(tenant: uuid.UUID, day: int, who: str, record: str) -> AuditEvent:
    return AuditEvent(
        tenant_id=tenant,
        actor_type="user",
        actor_id="p",
        actor_label=who,
        action="record.changed",
        entity_type="history_probe_staff",
        entity_id=record,
        occurred_at=datetime(2026, 1, day, 12, tzinfo=UTC),
        details={
            "changes": [
                {"field": "name", "old": "Bo", "new": f"Bo {day}"},
                # Stored before the column was declared private.
                {"field": "pay", "old": 111111, "new": 222222},
            ]
        },
    )


#: Taken before the fixtures replace it, for the test that needs the real one.
_REAL_DISPLAY = web_deps.get_request_display


@pytest.fixture
def engine() -> sa.Engine:
    engine = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    AuditEvent.__table__.create(engine)
    DomainSetting.__table__.create(engine)
    _OLD.create(engine)
    with Session(engine) as db:
        db.add(_event(TENANT.id, 5, "Cara", "7"))
        db.add(_event(uuid.uuid4(), 5, "Elsewhere", "7"))
        for number, tenant, who, table in (
            (1, TENANT.id, "Dayo", "history_probe_staff"),
            (2, uuid.uuid4(), "Elsewhere", "history_probe_staff"),
            (3, TENANT.id, "Efe", "nobody_declares"),
        ):
            db.execute(
                _OLD.insert().values(
                    id=number,
                    tenant_id=tenant,
                    occurred_at=datetime(2025, 1, number, tzinfo=UTC),
                    actor=who,
                    action="UPDATE",
                    record_type=table,
                    record_id="7",
                    old_values={"name": "Al", "pay": 333333, "same": 1},
                    new_values={"name": "Bo", "pay": 444444, "same": 1},
                )
            )
        db.commit()
    return engine


@pytest.fixture(autouse=True)
def _setup(monkeypatch) -> Iterator[None]:
    monkeypatch.setattr(web_deps, "get_request_branding", lambda *a: None)
    monkeypatch.setattr(web_deps, "get_request_display", lambda *a: None)
    monkeypatch.setattr(TenantResolverMiddleware, "_resolve", lambda *a: TENANT)
    monkeypatch.setattr(settings, "csrf_secret", "a-test-form-token-secret-" * 2)
    register_history_source("ERP", _OLD)
    with restored_process_catalogues():
        yield
    clear_history_sources()


def _client(tmp_path, engine, source=None, words=()) -> TestClient:
    app = host()
    modules = attach_modules(
        app,
        spec(
            tmp_path,
            module=replace(module, words=(*module.words, *words)),
            person_source=source or _Source(),
            packaged_template_dirs=(dotmac_ui.template_dir(),),
        ),
    )

    def database():
        with Session(engine) as db:
            yield db

    modules.dependency_overrides[get_db] = database
    client = TestClient(app, follow_redirects=False)
    client.cookies.set("app_session", "s")
    return client


def test_own_and_older_entries_in_one_redacted_list(tmp_path, engine) -> None:
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    client = _client(tmp_path, engine)
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    page = client.get("/modules/admin/history")
    assert page.status_code == 200, page.text
    text = page.text
    assert "APP FRAME" in text
    assert "Cara" in text and "Dayo" in text and "Efe" in text
    assert "Elsewhere" not in text
    assert "ERP" in text
    for secret in ("111111", "222222", "333333", "444444"):
        assert secret not in text
    assert "name: Bo → Bo 5" in text and "name: Al → Bo" in text
    assert "same" not in text.split("</thead>")[1]
    # A table nothing declares shows no value at all.
    assert "name: •••" in text

    only = client.get("/modules/admin/history?source=ERP&who=Dayo").text
    assert "Dayo" in only and "Efe" not in only and "Cara" not in only
    dated = client.get("/modules/admin/history?from=2026-01-01").text
    assert "Cara" in dated and "Dayo" not in dated


_WORDS = (
    LocalizedText("audit.history_probe_staff", "Staff member"),
    LocalizedText("audit.history_probe_staff.name", "Full name"),
    LocalizedText("audit.history_probe_staff.pay", "Salary"),
    LocalizedText("audit.update", "Updated"),
)


def test_declared_words_are_shown_and_codes_where_there_are_none(
    tmp_path, engine
) -> None:
    client = _client(tmp_path, engine, words=_WORDS)
    (tmp_path / "shell.html").write_text("{% block admin_content %}{% endblock %}")
    text = client.get("/modules/admin/history").text.split("</thead>")[1]
    for word in ("Changed", "Staff member", "Full name: Bo → Bo 5", "Salary: •••"):
        assert word in text
    assert "Updated" in text and "Full name: Al → Bo" in text
    for code in ("record.changed", "history_probe_staff", "UPDATE"):
        assert code not in text
    # Nothing names this table: its codes stay, and its values stay hidden.
    assert "nobody_declares" in text and "name: •••" in text

    one = client.get("/modules/admin/history/ERP/1").text
    assert "Staff member" in one and "Full name: Al → Bo" in one
    # A filter takes the word a person sees, and the code an old link carries.
    for typed in ("changed", "record.changed"):
        found = client.get("/modules/admin/history", params={"action": typed}).text
        assert "Cara" in found and "Dayo" not in found
    found = client.get("/modules/admin/history?record_type=Staff+member").text
    assert "Cara" in found and "Dayo" in found and "Efe" not in found


def test_a_renamed_word_is_the_one_shown(tmp_path, engine) -> None:
    with Session(engine) as db:
        db.add(
            DomainSetting(
                tenant_id=TENANT.id,
                domain="wording",
                key="audit_history.words",
                value_type="json",
                value_json={"audit.record.changed": "Edited"},
                is_active=True,
            )
        )
        db.commit()
    client = _client(tmp_path, engine)
    (tmp_path / "shell.html").write_text("{% block admin_content %}{% endblock %}")
    text = client.get("/modules/admin/history").text.split("</thead>")[1]
    assert "Edited" in text and "Changed" not in text


def test_times_are_shown_as_the_organisation_displays_them(
    tmp_path, engine, monkeypatch
) -> None:
    monkeypatch.setattr(web_deps, "get_request_display", _REAL_DISPLAY)
    with Session(engine) as db:
        for key, value in (
            ("timezone", "America/New_York"),
            ("datetime_format", "%d %b %Y %H:%M"),
        ):
            db.add(
                DomainSetting(
                    tenant_id=TENANT.id,
                    domain=SettingDomain.display,
                    key=key,
                    value_type=SettingValueType.string,
                    value_text=value,
                )
            )
        db.commit()
    client = _client(tmp_path, engine)
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    # The older entry of 1 January 2025 00:00 UTC.
    assert "31 Dec 2024 19:00" in client.get("/modules/admin/history").text


def test_an_entry_shows_its_records_history_from_every_source(tmp_path, engine) -> None:
    client = _client(tmp_path, engine)
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    page = client.get("/modules/admin/history/ERP/1")
    assert page.status_code == 200, page.text
    assert "Dayo" in page.text and "Cara" in page.text
    assert "333333" not in page.text and "222222" not in page.text
    assert client.get("/modules/admin/history/ERP/2").status_code == 404
    assert client.get("/modules/admin/history/nothing/1").status_code == 404


def test_a_super_administrator_reads_no_secret(tmp_path, engine, monkeypatch) -> None:
    from dotmac_kernel import history_rights
    from dotmac_settings_admin import history

    monkeypatch.setattr(
        history_rights, "_is_super", stand_in(history_rights._is_super, lambda *a: True)
    )
    real = history.history_reader

    def as_super(db, tenant, person):
        reader = real(db, tenant, person)
        reader.everything, reader.hidden = True, {}
        return reader

    monkeypatch.setattr(history, "history_reader", as_super)
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    page = _client(tmp_path, engine).get("/modules/admin/history")
    assert page.status_code == 200, page.text
    for secret in ("111111", "222222", "333333", "444444"):
        assert secret not in page.text


def test_a_type_nothing_defines_needs_the_right_for_it(tmp_path, engine) -> None:
    (tmp_path / "shell.html").write_text(
        "APP FRAME {% block admin_content %}{% endblock %}"
    )
    source = _Source()
    source.permissions = frozenset({READ})
    client = _client(tmp_path, engine, source)
    page = client.get("/modules/admin/history")
    assert page.status_code == 200, page.text
    assert "Cara" not in page.text and "Dayo" not in page.text
    assert client.get("/modules/admin/history/ERP/1").status_code == 404


def test_without_the_right_or_a_person_there_is_no_history(tmp_path, engine) -> None:
    source = _Source()
    source.permissions = frozenset()
    client = _client(tmp_path, engine, source)
    assert client.get("/modules/admin/history").status_code == 403
    client.cookies.clear()
    assert client.get("/modules/admin/history").status_code == 302


def test_a_source_is_checked_and_registered_once() -> None:
    with pytest.raises(HistorySourceError, match="columns"):
        register_history_source("other", sa.table("t", sa.column("id")))
    with pytest.raises(HistorySourceError, match="already"):
        register_history_source("ERP", sa.table("t", *map(sa.column, _OLD.c.keys())))


def test_only_field_entries_and_one_line_records_are_shown() -> None:
    assert changes_text("things", {"note": "free text"}) == ""
    assert (
        changes_text(
            "things",
            {"count": 3, "columns": ["a"], "condition": "things.b = ?"},
        )
        == "3 x a (things.b = ?)"
    )


def test_a_sensitive_name_nothing_declares_is_not_shown() -> None:
    details = {"changes": [{"field": "password", "new": "hunter2"}]}
    assert changes_text("nobody_declares", details) == "password: •••"


def test_a_module_names_every_action_and_field_it_writes() -> None:
    from dotmac_customers.manifest import module as customers
    from dotmac_kernel.audit_actions import AuditActionRegistry
    from dotmac_numbering import web
    from dotmac_numbering.manifest import module as numbering

    for manifest in (numbering, customers):
        named = {text.message_id for text in manifest.words}
        assert {f"audit.{code}" for code in manifest.audit_actions} <= named
    fields = {*web.FIELD_LABELS, "next_number", "reason"}
    named = {text.message_id for text in numbering.words}
    assert {f"audit.{web.ENTITY}.{field}" for field in fields} <= named
    # The kernel has no manifest: the history module names its actions, and the
    # one record type of the kernel.
    kernel = AuditActionRegistry.from_manifests(())
    own = {text.message_id for text in module.words if text.message_id[:6] == "audit."}
    own.remove("audit.party")
    assert own and all(kernel.is_declared(i.removeprefix("audit.")) for i in own)


def test_who_is_named_when_read_and_a_key_or_the_system_stays_one() -> None:
    """D-2315: old lines too, somebody who left, a key, the system."""
    engine = sa.create_engine("sqlite://")
    AuditEvent.__table__.create(engine)
    DomainSetting.__table__.create(engine)
    Party.__table__.create(engine)
    # asked who reads: this one has no grant, so is no super administrator
    Role.__table__.create(engine)
    PartyRoleGrant.__table__.create(engine)
    PartyRoleGrantHistory.__table__.create(engine)
    PortalAccess.__table__.create(engine)
    left = uuid.uuid4()
    with Session(engine) as db:
        db.add(
            Party(
                id=left,
                tenant_id=TENANT.id,
                party_type=PartyType.person,
                display_name="Lee Gone",
                is_active=False,
            )
        )
        # she left: her Staff role has ended
        db.add(
            PartyRoleGrantHistory(
                tenant_id=TENANT.id,
                grant_id=uuid.uuid4(),
                party_id=left,
                role_id=uuid.uuid4(),
                role_slug="staff",
                role_name="Staff",
                given_at=datetime(2025, 1, 1, tzinfo=UTC),
                ended_at=datetime(2025, 12, 1, tzinfo=UTC),
                job="leaving",
            )
        )
        for day, kind, ident in (
            (1, "user", str(left)),  # an old line: no actor_party_id
            (2, "api_key", "k-1"),
            (3, "system", "nightly"),
        ):
            line = _event(TENANT.id, day, "", "7")
            line.actor_type, line.actor_id, line.actor_label = kind, ident, None
            db.add(line)
        db.commit()
        reader = HistoryReader(
            db,
            TENANT.id,
            Viewer(uuid.uuid4(), lambda code: True, STAFF, db=db),
            sees_gone=True,
            roles_kept=True,
        )
        rows, _ = read_page(db, TENANT.id, _LIST.query_from_params([]), reader=reader)
        assert [row.who for row in rows] == ["nightly", "API key k-1", "Lee Gone"]
        for asked in ([("who", "Lee Gone")], [("search", "lee")]):
            found, total = read_page(
                db, TENANT.id, _LIST.query_from_params(asked), reader=reader
            )
            assert total == 1 and found[0].who == "Lee Gone", asked

        # a customer of the same name is told apart, on the page and by the id
        customer = uuid.uuid4()
        db.add(
            Party(
                id=customer,
                tenant_id=TENANT.id,
                party_type=PartyType.person,
                display_name="Lee Gone",
            )
        )
        db.add(
            PortalAccess(
                tenant_id=TENANT.id,
                party_id=customer,
                audience="customer",
                email="lee@example.com",
            )
        )
        line = _event(TENANT.id, 4, "", "7")
        line.actor_type, line.actor_id, line.actor_label = "user", str(customer), None
        db.add(line)
        db.commit()
        for asked in ([("who", "lee gone")], [("search", "lee")]):
            found, total = read_page(
                db, TENANT.id, _LIST.query_from_params(asked), reader=reader
            )
            assert total == 2, asked
            assert [(row.who, row.kept) for row in found] == [
                ("Lee Gone, customer", str(customer)),
                ("Lee Gone", str(left)),
            ], asked
