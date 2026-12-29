# ruff: noqa: E501
"""Ticket screens and field API on the real composed app and real PostgreSQL.

Real: app composition, tenant host, cookie and bearer sign-in, CSRF, permission
guards, row security, audit and outbox. Faked: the product's customer side
(`FakeSubjects`) and the shared UI macros (`SHIMS`), see the support module.
"""

from __future__ import annotations

import html
import re
import uuid
from collections.abc import Iterator
from html.parser import HTMLParser
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import actions, service
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.screens import views
from dotmac_ui.previews import PreviewViewer
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.conftest import provision_owner
from tests.test_admin_portal_e2e import PASSWORD
from tests.test_ticketing_screens_support import (
    FakeSubjects,
    install_fake_ports,
    party_id,
    remove_ports,
    seed_ticket,
    shimmed_macros,
)

READ_KEYS = {
    "id", "number", "title", "description", "status", "status_reason", "priority",
    "channel", "assigned_to_id", "assigned_to_name", "requested_by_id",
    "opened_by_id", "due_at", "resolved_at", "closed_at", "tags", "version",
    "created_at", "updated_at", "customer", "next_statuses",
}  # fmt: skip


@pytest.fixture(autouse=True)
def _ui() -> Iterator[None]:
    with shimmed_macros():
        yield


@pytest.fixture
def subjects() -> Iterator[FakeSubjects]:
    fake = FakeSubjects()
    install_fake_ports(fake)
    yield fake
    remove_ports()


def _client(tenant) -> TestClient:
    from app.main import app

    c = TestClient(app, follow_redirects=False)
    c.headers.update({"Host": f"{tenant.slug}.localhost"})
    return c


def _staff(admin_session: Session, tenant, email: str, role: str) -> UUID:
    provision_owner(admin_session, tenant, email, role_slug=role)
    return party_id(admin_session, tenant, email)


def _bearer(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _row(admin_session: Session, sql: str, **params):
    admin_session.rollback()
    return admin_session.execute(text(sql), params).all()


def _ticket_row(admin_session: Session, ticket_id) -> tuple:
    return _row(
        admin_session,
        "SELECT version, title, status, assigned_to_id FROM mod_tkt.tickets WHERE id = :i",
        i=str(ticket_id),
    )[0]


def _trail(admin_session: Session, tenant):
    audit = _row(
        admin_session,
        "SELECT action, details::text FROM audit_events WHERE tenant_id = :t "
        "AND action LIKE 'ticketing.%' ORDER BY created_at, id",
        t=str(tenant.id),
    )
    events = _row(
        admin_session,
        "SELECT event_type, payload::text, status FROM outbox_events WHERE tenant_id = :t "
        "ORDER BY created_at, id",
        t=str(tenant.id),
    )
    return audit, events


# ── the whole staff flow, with its audit and events ────────────────────────


# ── stale saves keep the typed text ────────────────────────────────────────


# ── permissions, CSRF, tenants ─────────────────────────────────────────────


# ── list: counts, filters, customer ────────────────────────────────────────


# ── JSON API for the field app ─────────────────────────────────────────────


def test_api_requires_sign_in_and_permission(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "api-admin@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "API guarded")
    _staff(admin_session, tenant_a, "viewer@a.example.com", "viewer")
    c = _client(tenant_a)
    assert c.get("/api/v1/tickets").status_code == 401
    v = _bearer(c, "viewer@a.example.com")
    assert c.get("/api/v1/tickets", headers=v).status_code == 403
    assert c.get(f"/api/v1/tickets/{t.id}", headers=v).status_code == 403
    assert c.get(f"/api/v1/tickets/{t.id}/comments", headers=v).status_code == 403
    k = {"Idempotency-Key": "k1"}
    assert (
        c.post(
            f"/api/v1/tickets/{t.id}/comments", headers={**v, **k}, json={"body": "x"}
        ).status_code
        == 403
    )
    assert (
        c.post(
            f"/api/v1/tickets/{t.id}/transition",
            headers=v,
            json={"status": "open", "expected_version": 1},
        ).status_code
        == 403
    )
    assert _ticket_row(admin_session, t.id)[0] == 1


def test_api_shapes_idempotency_internal_notes_and_stale(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "shape-admin@a.example.com", "admin")
    agent_email = "shape-agent@a.example.com"
    agent = _staff(admin_session, tenant_a, agent_email, "agent")
    cust = uuid.uuid4()
    subjects.add(tenant_a.id, cust, "Shape Customer")
    t = seed_ticket(admin_session, tenant_a, by, "Shaped", subject_id=cust)
    actions.assign(
        admin_session,
        scope=TenantScope(tenant_a.id),
        actor=TicketActor.staff(by),
        holds=lambda _: True,
        ticket_id=t.id,
        expected_version=1,
        assignee_id=agent,
    )
    admin_session.commit()
    c = _client(tenant_a)
    h = _bearer(c, agent_email)

    mine = c.get("/api/v1/tickets", params={"assigned": "me"}, headers=h).json()
    assert (
        set(mine) == {"items", "page", "per_page", "total", "pages"}
        and mine["total"] == 1
    )
    item = mine["items"][0]
    assert set(item) == READ_KEYS
    assert item["customer"] == {
        "kind": "customer",
        "id": str(cust),
        "label": "Shape Customer",
    }
    assert (
        item["assigned_to_id"] == str(agent)
        and item["version"] == 2
        and item["status"] == "new"
    )
    assert "resolved" in item["next_statuses"] and "merged" not in item["next_statuses"]
    assert (
        c.get("/api/v1/tickets", params={"assigned": "none"}, headers=h).json()["total"]
        == 0
    )
    one = c.get(f"/api/v1/tickets/{t.id}", headers=h)
    assert one.status_code == 200 and set(one.json()) == READ_KEYS

    url = f"/api/v1/tickets/{t.id}/comments"
    first = c.post(
        url, headers={**h, "Idempotency-Key": "c1"}, json={"body": "public reply"}
    )
    assert first.status_code == 201 and set(first.json()) == {"comment", "replayed"}
    assert first.json()["replayed"] is False
    assert set(first.json()["comment"]) == {
        "id",
        "ticket_id",
        "body",
        "is_internal",
        "author_id",
        "author_name",
        "author_kind",
        "created_at",
    }
    again = c.post(
        url, headers={**h, "Idempotency-Key": "c1"}, json={"body": "public reply"}
    )
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["comment"]["id"] == first.json()["comment"]["id"]
    assert (
        c.post(
            url, headers={**h, "Idempotency-Key": "c1"}, json={"body": "different"}
        ).status_code
        == 409
    )
    assert c.post(url, headers=h, json={"body": "no key"}).status_code == 422
    note = c.post(
        url,
        headers={**h, "Idempotency-Key": "c2"},
        json={"body": "INTERNAL-ONLY", "is_internal": True},
    )
    assert note.status_code == 201 and note.json()["comment"]["is_internal"] is True

    for params in ({}, {"include_internal": "false"}):
        got = c.get(url, params=params, headers=h)
        assert got.status_code == 200 and "INTERNAL-ONLY" not in got.text
        assert [i["body"] for i in got.json()["items"]] == ["public reply"]
    with_notes = c.get(url, params={"include_internal": "true"}, headers=h).json()[
        "items"
    ]
    assert [(i["body"], i["is_internal"]) for i in with_notes] == [
        ("public reply", False),
        ("INTERNAL-ONLY", True),
    ]
    assert set(c.get(url, headers=h).json()) == {"items"}

    stale = c.post(
        f"/api/v1/tickets/{t.id}/transition",
        headers=h,
        json={"status": "open", "expected_version": 1},
    )
    assert stale.status_code == 409
    moved = c.post(
        f"/api/v1/tickets/{t.id}/transition",
        headers=h,
        json={"status": "open", "expected_version": 2},
    )
    assert (
        moved.status_code == 200
        and moved.json()["status"] == "open"
        and moved.json()["version"] == 3
    )
    bad = c.post(
        f"/api/v1/tickets/{t.id}/transition",
        headers=h,
        json={"status": "new", "expected_version": 3},
    )
    assert bad.status_code == 400
    assert (
        c.post(
            f"/api/v1/tickets/{t.id}/transition",
            headers=h,
            json={"status": "nope", "expected_version": 3},
        ).status_code
        == 400
    )
    cancel = c.post(
        f"/api/v1/tickets/{t.id}/transition",
        headers=h,
        json={"status": "cancelled", "expected_version": 3},
    )
    assert cancel.status_code == 403  # an agent may not cancel
    audit, events = _trail(admin_session, tenant_a)
    assert "ticketing.ticket.transition" in [a[0] for a in audit]
    assert "INTERNAL-ONLY" not in " ".join(a[1] for a in audit) + " ".join(
        e[1] for e in events
    )


def test_internal_notes_never_reach_a_reader_who_does_not_ask(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "note-admin@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Notes")
    scope = TenantScope(tenant_a.id)
    for i, internal in enumerate((False, True, True, False)):
        actions.reply(
            admin_session,
            proof=None,
            scope=scope,
            actor=TicketActor.staff(by),
            holds=lambda _: True,
            ticket_id=t.id,
            body=f"b{i}",
            is_internal=internal,
            key=f"k{i}",
        )
    admin_session.commit()
    visible = service.list_comments(
        admin_session, scope=scope, ticket_id=t.id, include_internal=False
    )
    assert [c.body for c in visible] == ["b0", "b3"] and not any(
        c.is_internal for c in visible
    )
    assert (
        len(actions.comments_for(admin_session, scope, t.id, include_internal=True))
        == 4
    )


# ── quick view and search ──────────────────────────────────────────────────


def test_quick_view_and_search_helpers_show_only_what_may_be_seen(
    admin_session: Session, tenant_a, tenant_b, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "qv-admin@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Quick look")
    scope = TenantScope(tenant_a.id)
    allow = PreviewViewer(str(by), lambda code: True)
    deny = PreviewViewer(str(by), lambda code: False)
    got = views.load_ticket_preview(admin_session, scope, str(t.id), allow)
    assert (
        got is not None
        and got.ref.label == f"{t.number} {t.title}"
        and got.status.label == "New"
    )
    assert views.load_ticket_preview(admin_session, scope, str(t.id), deny) is None
    assert views.load_ticket_preview(admin_session, scope, "not-an-id", allow) is None
    assert (
        views.load_ticket_preview(admin_session, scope, str(uuid.uuid4()), allow)
        is None
    )
    assert (
        views.load_ticket_preview(
            admin_session, TenantScope(tenant_b.id), str(t.id), allow
        )
        is None
    )
    hits = views.search_tickets(admin_session, scope, t.number)
    assert [h[0].label for h in hits] == [t.number]
    assert views.search_tickets(admin_session, TenantScope(tenant_b.id), t.number) == []
    assert views.search_tickets(admin_session, scope, "q") == []


# ── no script, no style in what is sent ────────────────────────────────────


def test_the_ticket_preview_date_is_in_the_tenants_zone_and_format(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    from datetime import UTC, datetime

    from dotmac_kernel.settings_models import (
        DomainSetting,
        SettingDomain,
        SettingValueType,
    )

    for key, value in (("timezone", "Africa/Lagos"), ("date_format", "%d/%m/%Y")):
        admin_session.add(
            DomainSetting(
                tenant_id=tenant_a.id,
                domain=SettingDomain.display,
                key=key,
                value_type=SettingValueType.string,
                value_text=value,
            )
        )
    by = _staff(admin_session, tenant_a, "date-admin@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Dated")
    t.created_at = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)
    admin_session.flush()
    got = views.load_ticket_preview(
        admin_session,
        TenantScope(tenant_a.id),
        str(t.id),
        PreviewViewer(str(by), lambda _: True),
    )
    created = {f.label: f for f in got.facts}["Created"]
    assert created.value.value == "02/01/2026" and created.format == "text"


def test_ticket_preview_has_no_open_row_beside_the_status_badge(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "preview-open@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Preview open")
    facts = views.load_ticket_preview(
        admin_session,
        TenantScope(tenant_a.id),
        str(t.id),
        PreviewViewer(str(by), lambda _: True),
    ).facts
    assert [f.label for f in facts] == [
        "Priority",
        "Assigned to",
        "Customer",
        "Created",
    ]


class _Unnamed(HTMLParser):
    """Visible controls with no text, aria-label, title or label[for]."""

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[dict] = []
        self.labels: set[str] = set()
        self.found: list[dict] = []
        self.open_label: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "label" and a.get("for"):
            self.labels.add(a["for"])
        control = tag in ("button", "select", "textarea", "summary") or (
            tag == "input" and a.get("type") != "hidden"
        )
        if control or (tag == "a" and "href" in a):
            self.stack.append({"tag": tag, "a": a, "text": ""})
        if tag == "label":
            self.stack.append({"tag": "label", "a": a, "text": "", "wrap": True})

    def handle_data(self, data):
        for item in self.stack:
            item["text"] += data.strip()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                item = self.stack.pop(i)
                a = item["a"]
                named = (
                    item["text"]
                    or a.get("aria-label")
                    or a.get("title")
                    or a.get("aria-labelledby")
                    or (
                        a.get("value")
                        and tag == "input"
                        and a.get("type") in ("submit", "button")
                    )
                )
                if tag not in ("label",) and not named:
                    self.found.append(item)
                break


def test_the_ticket_preview_heading_has_number_and_subject(
    admin_session: Session, tenant_a, subjects: FakeSubjects
) -> None:
    by = _staff(admin_session, tenant_a, "head@a.example.com", "admin")
    t = seed_ticket(admin_session, tenant_a, by, "Router down")
    got = views.load_ticket_preview(
        admin_session,
        TenantScope(tenant_a.id),
        str(t.id),
        PreviewViewer(str(by), lambda _: True),
    )
    assert got is not None and got.ref.label == f"{t.number} Router down"


# ── the Ticket record: one page from the declaration ───────────────────────


def _visible_text(html_text: str) -> str:
    own = html_text.split("<main", 1)[-1].split("</main>", 1)[0]
    return html.unescape(re.sub(r"<[^>]*>", " ", own))


UUID_TEXT = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)


def test_a_command_refuses_a_missing_visibility() -> None:
    import inspect

    sig = inspect.signature(actions.reply)
    assert sig.parameters["is_internal"].default is inspect.Parameter.empty
