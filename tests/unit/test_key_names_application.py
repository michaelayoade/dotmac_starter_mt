"""A key for a connection says which application it is for.

The name is chosen by the maker from this application's own connections and
stored with the key. A list that tells callers apart answers only a key that
names the application, and refuses one that names none.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_connector_app_feed.client import _status_refusal
from dotmac_integration import connections, work_search
from dotmac_kernel import machine_auth, source_applications
from dotmac_kernel.deps import get_db
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    UnauthorizedError,
)
from dotmac_kernel.machine_auth import (
    CONNECTION_KEY_APPLICATION,
    KeyRight,
    MachinePrincipal,
    authenticate_machine,
    hash_machine_key,
)
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.resource_api import (
    UNNAMED_KEY,
    ResourceDeclaration,
    ResourceGoneError,
    ResourceScopes,
    SentFile,
    changes_page,
    publish_router,
    read_sent_file,
    summarize,
)
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import supplier_port, supplier_share
from dotmac_staff_workspace.access import access_lists, people
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import DateTime, Integer, String, Uuid
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
NOW = T0 + timedelta(days=1)
SHARE = "parcels.share"
FILES = "parcels.files"
PLAIN = "parcels.plain"
FIND = "ticketing.ticket.find_share"
DECLARED = {
    SHARE: KeyRight(apart=True, lists=("parcels",)),
    FILES: KeyRight(apart=True, lists=("parcels",)),
    PLAIN: KeyRight(lists=("plain-parcels",)),
}


class _Base(DeclarativeBase):
    pass


class Parcel(_Base):
    __tablename__ = "key_name_parcels"
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid())
    application: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


LIST = ResourceDeclaration(
    name="parcels",
    model=Parcel,
    scopes=ResourceScopes(read=SHARE, file_read=FILES),
    serialize=lambda row: {"id": str(row.id), "application": row.application},
    stamped_by_trigger=True,
    deleted_at_column=None,
    unseen_sessions="horizon_only",
    rows_for=lambda db, who: Parcel.application == who.application,
    left_out=lambda db, who: sa.select(Parcel.id).where(
        Parcel.application != who.application
    ),
    files=lambda db, who, row: (SentFile("f1", "paper.pdf", 1, "0" * 64),),
    file_bytes=lambda db, who, row, file_id: iter((b"x",)),
)
PLAIN_LIST = replace(
    LIST,
    name="plain-parcels",
    scopes=ResourceScopes(read=PLAIN),
    rows_for=None,
    left_out=None,
    files=None,
    file_bytes=None,
)


@pytest.fixture(autouse=True)
def _hashing(monkeypatch) -> None:
    monkeypatch.setattr(
        machine_auth,
        "get_secret",
        lambda name: "made-up-key-hashing-secret",
    )


@pytest.fixture()
def session(db: Session) -> Session:
    _Base.metadata.create_all(db.get_bind())
    return db


def _key(
    db: Session,
    tenant_id: uuid.UUID,
    *scopes: str,
    application: str | None = None,
    source: str = CONNECTION_KEY_APPLICATION,
    **more: Any,
) -> str:
    raw = f"raw-{uuid.uuid4().hex}"
    db.add(
        MachineCredential(
            tenant_id=tenant_id,
            label=raw,
            key_hash=hash_machine_key(raw),
            scopes=list(scopes),
            source_application=source,
            for_application=application,
            **more,
        )
    )
    db.flush()
    return raw


def _who(db: Session, tenant_id: uuid.UUID, *scopes: str, **more: Any) -> Any:
    return authenticate_machine(db, _key(db, tenant_id, *scopes, **more))


def _row(db: Session, tenant_id: uuid.UUID, application: str) -> Parcel:
    row = Parcel(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        application=application,
        updated_at=T0,
    )
    db.add(row)
    db.flush()
    return row


def _sent(db: Session, who: MachinePrincipal, declared: Any = LIST) -> list[str]:
    page = changes_page(db, declared, principal=who, now=NOW)
    return [str(item.id) for item in page.items]


def _summary(db: Session, who: MachinePrincipal) -> Any:
    return summarize(
        db,
        LIST,
        principal=who,
        window_from=T0 - timedelta(days=1),
        window_to=NOW - timedelta(hours=1),
        now=NOW,
    )


def _file(db: Session, who: MachinePrincipal, row: Parcel) -> Any:
    return read_sent_file(db, LIST, principal=who, record_id=str(row.id), file_id="f1")


def test_a_key_is_given_only_the_rows_of_the_application_it_names(
    session: Session,
) -> None:
    tenant = uuid.uuid4()
    erp, crm = _row(session, tenant, "erp"), _row(session, tenant, "crm")

    who = _who(session, tenant, SHARE, FILES, application="erp")

    assert (who.application, who.named) == ("erp", True)
    assert _sent(session, who) == [str(erp.id)]
    assert _summary(session, who).left_out == (str(crm.id),)


def test_the_other_applications_key_gets_neither_row_nor_file(
    session: Session,
) -> None:
    tenant = uuid.uuid4()
    erp = _row(session, tenant, "erp")

    who = _who(session, tenant, SHARE, FILES, application="crm")

    assert _sent(session, who) == []
    with pytest.raises(ResourceGoneError):
        _file(session, who, erp)


def test_nothing_the_caller_says_names_it(session: Session, monkeypatch) -> None:
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    tenant = uuid.uuid4()
    _row(session, tenant, "erp")
    crm = _row(session, tenant, "crm")
    raw = _key(session, tenant, SHARE, FILES, application="crm")
    monkeypatch.setattr(
        "dotmac_kernel.resource_api._FEED_MARK",
        [lambda db, who: ("mark-of-here", False)],
    )
    served = FastAPI()
    served.include_router(
        publish_router(LIST, fields=lambda db, who: frozenset({"id"}))
    )
    served.dependency_overrides[get_db] = lambda: session
    monkeypatch.setattr(
        "dotmac_kernel.resource_api.check_session_tenant", lambda *_: None
    )

    said = TestClient(served).request(
        "GET",
        "/api/v1/parcels/changes?application=erp",
        headers={"X-Api-Key": raw, "X-Dotmac-Application": "erp"},
    )

    assert [item["id"] for item in said.json()["items"]] == [str(crm.id)]


@pytest.mark.parametrize(
    "who",
    [
        {},  # a key for a connection that names none
        {"source": "api-key"},  # a person's key
    ],
)
def test_a_key_that_names_no_application_is_refused_not_answered_empty(
    session: Session, who: dict[str, Any]
) -> None:
    tenant = uuid.uuid4()
    row = _row(session, tenant, "erp")
    key = _who(session, tenant, SHARE, FILES, **who)

    for ask in (
        lambda: _sent(session, key),
        lambda: _summary(session, key),
        lambda: _file(session, key, row),
    ):
        with pytest.raises(ForbiddenError, match=UNNAMED_KEY[:30]):
            ask()


def test_the_reader_takes_the_refusal_as_access_refused_and_keeps_its_place() -> None:
    """The engine stores a cursor only when the read returns: this one raises."""
    refused = _status_refusal(403)
    assert isinstance(refused, Exception)
    assert refused.engine_outcome[1] == "access_refused"


def test_the_database_refuses_a_name_on_a_persons_key(session: Session) -> None:
    with pytest.raises(IntegrityError):
        _key(session, uuid.uuid4(), SHARE, application="erp", source="api-key")


def _make(
    monkeypatch,
    *,
    codes: list[str],
    application: str = "",
    mine: list[str] | None = None,
    connected: dict[str, str] | None = None,
    for_connection: bool = True,
    declared: dict[str, KeyRight] = DECLARED,
) -> str:
    monkeypatch.setattr(people, "resolve", lambda *_, **__: 365)
    monkeypatch.setattr(
        people,
        "grantable_codes",
        stand_in(people.grantable_codes, lambda *_: codes if mine is None else mine),
    )
    monkeypatch.setattr(
        people,
        "held_codes",
        stand_in(people.held_codes, lambda *_: {people.CONNECTION_KEYS}),
    )
    monkeypatch.setattr(people, "key_rights", lambda: declared)
    monkeypatch.setattr(
        people,
        "other_applications",
        stand_in(
            people.other_applications,
            lambda *_: {"erp": ""} if connected is None else connected,
        ),
    )
    return people.make_key(
        None,
        SimpleNamespace(id=uuid.uuid4()),
        SimpleNamespace(id=uuid.uuid4()),
        name="Parcels",
        codes=codes,
        days=30,
        for_connection=for_connection,
        application=application,
    )


@pytest.mark.parametrize(
    ("made", "refusal"),
    [
        ({"codes": [SHARE]}, BadRequestError),  # a share right without a name
        ({"codes": [SHARE], "application": "crm"}, ConflictError),  # not connected
        (
            {
                "codes": [SHARE],
                "application": "erp",
                "connected": {"erp": "two connections name it"},
            },
            ConflictError,
        ),
        ({"codes": ["parcels.read"], "application": "erp"}, BadRequestError),
        ({"codes": [SHARE], "application": "erp", "mine": []}, ConflictError),
        (
            {"codes": [PLAIN], "application": "erp", "for_connection": False},
            BadRequestError,
        ),
    ],
)
def test_making_a_key_refuses(monkeypatch, made, refusal) -> None:
    with pytest.raises(refusal):
        _make(monkeypatch, **made)


def test_with_no_declared_lists_a_connection_gets_nothing(monkeypatch) -> None:
    with pytest.raises(BadRequestError):
        _make(monkeypatch, codes=[PLAIN], declared={})


def _renewing(monkeypatch, *, mine: list[str], connected: dict[str, str]) -> None:
    monkeypatch.setattr(people, "resolve", lambda *_, **__: 7)
    monkeypatch.setattr(
        people, "grantable_codes", stand_in(people.grantable_codes, lambda *_: mine)
    )
    monkeypatch.setattr(
        people,
        "held_codes",
        stand_in(people.held_codes, lambda *_: {people.CONNECTION_KEYS}),
    )
    monkeypatch.setattr(people, "key_rights", lambda: DECLARED)
    monkeypatch.setattr(
        people,
        "other_applications",
        stand_in(people.other_applications, lambda *_: connected),
    )
    monkeypatch.setattr(
        people, "_audit", stand_in(people._audit, lambda *_, **__: None)
    )


def _old(session: Session, tenant: uuid.UUID) -> tuple[str, uuid.UUID]:
    raw = _key(session, tenant, SHARE, application="erp")
    return raw, authenticate_machine(session, raw).credential_id


def test_renewal_keeps_the_name_and_rights_and_both_keys_read_the_same(
    session: Session, monkeypatch
) -> None:
    tenant = uuid.uuid4()
    erp = _row(session, tenant, "erp")
    raw, old = _old(session, tenant)
    _renewing(monkeypatch, mine=[SHARE], connected={"erp": ""})

    new = people.renew_key(
        session, SimpleNamespace(id=tenant), SimpleNamespace(id=uuid.uuid4()), old
    )

    for key in (raw, new):
        who = authenticate_machine(session, key)
        assert (who.application, who.scopes) == ("erp", {SHARE})
        assert _sent(session, who) == [str(erp.id)]


@pytest.mark.parametrize(
    ("mine", "connected"),
    [([], {"erp": ""}), ([SHARE], {})],  # a right lacked; the connection ended
)
def test_renewal_is_refused_and_the_old_key_still_reads_its_rows(
    session: Session, monkeypatch, mine, connected
) -> None:
    tenant = uuid.uuid4()
    erp = _row(session, tenant, "erp")
    raw, old = _old(session, tenant)
    _renewing(monkeypatch, mine=mine, connected=connected)

    with pytest.raises(ConflictError):
        people.renew_key(
            session, SimpleNamespace(id=tenant), SimpleNamespace(id=uuid.uuid4()), old
        )

    assert _sent(session, authenticate_machine(session, raw)) == [str(erp.id)]


@pytest.mark.parametrize("source", [CONNECTION_KEY_APPLICATION, "api-key"])
def test_a_key_that_names_none_is_not_renewed_into_the_same_key(
    session: Session, monkeypatch, source: str
) -> None:
    tenant = uuid.uuid4()
    raw = _key(session, tenant, SHARE, source=source)
    old = session.scalars(
        sa.select(MachineCredential).where(MachineCredential.label == raw)
    ).one()
    _renewing(monkeypatch, mine=[SHARE], connected={"erp": ""})

    with pytest.raises(ConflictError, match="names no application"):
        people.renew_key(
            session,
            SimpleNamespace(id=tenant),
            SimpleNamespace(id=uuid.uuid4()),
            old.id,
        )


def test_a_named_key_outlives_its_maker_and_a_persons_key_does_not(
    session: Session,
) -> None:
    tenant, gone = uuid.uuid4(), uuid.uuid4()
    kept = _key(session, tenant, SHARE, application="erp", made_by_party_id=gone)
    ended = _key(session, tenant, SHARE, source="api-key", made_by_party_id=gone)

    assert authenticate_machine(session, kept).application == "erp"
    with pytest.raises(UnauthorizedError):
        authenticate_machine(session, ended)


@pytest.mark.parametrize(
    "end",
    [{"revoked_at": T0, "is_active": False}, {"expires_at": T0}],
)
def test_a_withdrawn_or_expired_named_key_is_refused_at_once(
    session: Session, end: dict[str, Any]
) -> None:
    raw = _key(session, uuid.uuid4(), SHARE, application="erp", **end)
    with pytest.raises(UnauthorizedError):
        authenticate_machine(session, raw)


def test_an_older_key_reads_a_plain_list_as_before(session: Session) -> None:
    tenant = uuid.uuid4()
    _row(session, tenant, "erp"), _row(session, tenant, "crm")

    who = _who(session, tenant, PLAIN)

    assert (who.application, who.named) == (CONNECTION_KEY_APPLICATION, False)
    assert len(_sent(session, who, PLAIN_LIST)) == 2


def test_one_name_in_two_companies_reads_each_its_own(session: Session) -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    mine = _row(session, first, "erp")
    _row(session, second, "erp")

    who = _who(session, first, SHARE, application="erp")

    assert _sent(session, who) == [str(mine.id)]


def test_the_supplier_list_leaves_out_the_named_applications_own(
    session: Session, monkeypatch
) -> None:
    asked = []
    port = SimpleNamespace(
        reading_from=lambda db, tenant_id, application: asked.append(application) or []
    )
    monkeypatch.setattr(supplier_port, "_INTEGRATOR", [port])
    who = _who(session, uuid.uuid4(), supplier_share.READ_SCOPE, application="erp")

    supplier_share._rows_for(SimpleNamespace(scalar=lambda _: uuid.uuid4()), who)

    assert asked == ["erp"]


def _let_in(monkeypatch, session: Session, raw: str) -> MachinePrincipal:
    monkeypatch.setattr(
        work_search.other_work,
        "findable",
        lambda: {"ticket": SimpleNamespace(right=FIND)},
    )
    request = SimpleNamespace(headers={"X-Api-Key": raw}, state=SimpleNamespace())
    return work_search.require_find_key(request, session)


def test_a_find_key_is_logged_under_its_name_and_holds_nothing_else(
    session: Session, monkeypatch
) -> None:
    tenant = uuid.uuid4()
    alone = _key(session, tenant, FIND, application="erp")
    more = _key(session, tenant, FIND, SHARE, application="erp")

    assert _let_in(monkeypatch, session, alone).application == "erp"
    with pytest.raises(ForbiddenError):
        _let_in(monkeypatch, session, more)


def test_the_names_offered_are_those_of_the_connections(monkeypatch) -> None:
    saved = {
        "one": {"source_application": "erp", "address": "a.test", "port": 443},
        "two": {"source_application": "erp", "address": "A.test", "port": 443},
        "x": {"source_application": "crm", "address": "b.test", "port": 443},
        "y": {"source_application": "crm", "address": "c.test", "port": 443},
        "z": {"source_application": "a" * 65, "address": "d.test", "port": 443},
        "none": {},
    }
    monkeypatch.setattr(connections, "listed", lambda *_: list(saved))
    monkeypatch.setattr(
        connections,
        "current_revision",
        lambda db, one: SimpleNamespace(config_json=saved[one]),
    )

    said = connections.applications(None, uuid.uuid4())

    assert said["erp"] == ""
    assert said["crm"] and said["a" * 65]
    assert set(said) == {"erp", "crm", "a" * 65}


@pytest.mark.parametrize(
    ("application", "connected", "scopes", "shown"),
    [
        ("erp", {"erp": ""}, [SHARE], "erp"),
        ("erp", {}, [SHARE], "erp · No connection"),
        (None, {}, [SHARE], "Names no application"),
    ],
)
def test_the_keys_page_says_whom_a_key_names(
    monkeypatch, application, connected, scopes, shown
) -> None:
    key = SimpleNamespace(
        id=uuid.uuid4(),
        label="Parcels",
        scopes=scopes,
        source_application=CONNECTION_KEY_APPLICATION,
        for_application=application,
        made_by_party_id=None,
        expires_at=None,
        revoked_at=None,
    )
    monkeypatch.setattr(access_lists, "_who", lambda ctx: (SimpleNamespace(id=1), None))
    monkeypatch.setattr(access_lists, "key_rights", lambda: DECLARED)
    monkeypatch.setattr(
        people,
        "connection_keys_in_use",
        stand_in(people.connection_keys_in_use, lambda *_: []),
    )
    monkeypatch.setattr(
        people, "list_keys", stand_in(people.list_keys, lambda *_: [(key, "Ada")])
    )
    monkeypatch.setattr(
        people,
        "other_applications",
        stand_in(people.other_applications, lambda *_: connected),
    )

    (row,) = access_lists.KeysReader()._all(SimpleNamespace(db=None))

    assert row["application"] == shown


def test_a_persons_key_with_a_share_right_is_refused_at_making(monkeypatch) -> None:
    with pytest.raises(BadRequestError, match="For a connection between two apps"):
        _make(monkeypatch, codes=[SHARE], for_connection=False)


def test_composing_installs_the_rights_of_the_published_lists(monkeypatch) -> None:
    from dotmac_kernel.app_factory import _check_list_scopes

    monkeypatch.setattr(machine_auth, "_KEY_RIGHTS", {})
    routers = [
        publish_router(declared, fields=lambda db, who: frozenset())
        for declared in (LIST, PLAIN_LIST)
    ]
    catalogue = SimpleNamespace(spec=lambda code: SimpleNamespace(sensitive=False))

    _check_list_scopes(
        [SimpleNamespace(code="parcels", api_routers=routers)], catalogue
    )

    assert machine_auth.key_rights() == DECLARED


def test_a_module_not_enabled_is_checked_and_offers_no_right(monkeypatch) -> None:
    from dotmac_kernel.app_factory import _check_list_scopes

    monkeypatch.setattr(machine_auth, "_KEY_RIGHTS", {})
    router = publish_router(LIST, fields=lambda db, who: frozenset())
    catalogue = SimpleNamespace(spec=lambda code: SimpleNamespace(sensitive=False))
    off = SimpleNamespace(code="parcels", api_routers=[router])

    _check_list_scopes([off], catalogue, [])

    assert machine_auth.key_rights() == {}
    nothing = SimpleNamespace(spec=lambda code: None)
    with pytest.raises(ValueError, match="no key"):
        _check_list_scopes([off], nothing, [])
