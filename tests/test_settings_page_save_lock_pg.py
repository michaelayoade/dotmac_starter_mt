"""One save at a time per tenant and page (PostgreSQL, two sessions).

Two people open the same page, both press Save. The first holds the page's
transaction lock; the second waits, then re-reads the version under the lock and
is answered as "changed by a colleague", writing nothing (before the lock, both
succeeded and one change was lost, and two first-time saves crashed on the
unique key).
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from dotmac_kernel.models import Party, PartyPerson, PartyType
from dotmac_kernel.settings_models import DomainSettingHistory
from dotmac_kernel.settings_pages import SettingsPageRegistry
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_settings_admin import module as settings_admin_module
from dotmac_settings_admin import service, workspace
from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

PAGE_CODE = "settings.regional"


def _page():
    registry = SettingsPageRegistry.from_manifests((settings_admin_module,))
    return registry, next(p for p in registry.pages() if p.code == PAGE_CODE)


@pytest.fixture
def person(app_client, admin_session: Session, tenant_a, monkeypatch):
    monkeypatch.setattr(
        workspace,
        "authorize_party",
        stand_in(workspace.authorize_party, lambda *a, **k: True),
    )
    party = Party(
        tenant_id=tenant_a.id,
        party_type=PartyType.person,
        display_name="First Saver",
        email="saver@page-lock.example.test",
    )
    admin_session.add(party)
    admin_session.flush()
    admin_session.add(PartyPerson(party_id=party.id, first_name="F", last_name="S"))
    admin_session.commit()
    yield party
    admin_session.rollback()
    admin_session.execute(
        delete(DomainSettingHistory).where(
            DomainSettingHistory.tenant_id == tenant_a.id
        )
    )
    admin_session.commit()


def _save(session: Session, tenant_id, party_id, version: str, zone: str):
    registry, page = _page()
    tenant = SimpleNamespace(id=tenant_id)
    token = workspace.field_token("display", "timezone")
    return workspace.save_page(
        session,
        tenant,
        SimpleNamespace(id=party_id),
        registry,
        page,
        workspace.Words(None, session, tenant_id),
        {"version": version, "reason": "race", f"v_{token}": zone},
        service.Actor(party_id=party_id),
        True,
    )


def test_the_second_of_two_simultaneous_saves_waits_then_is_told_a_colleague_changed_it(
    admin_engine, admin_session, tenant_a, person
):
    _registry, page = _page()
    opened = workspace.version_of(admin_session, tenant_a.id, page)  # both open this
    first = _save(admin_session, tenant_a.id, person.id, opened, "Europe/London")
    assert first.saved  # holds the lock, uncommitted

    box: dict[str, object] = {}

    def second() -> None:
        s = sessionmaker(bind=admin_engine, autoflush=False)()
        try:
            box["value"] = _save(s, tenant_a.id, person.id, opened, "Asia/Tokyo")
            s.commit()
        except BaseException as exc:
            box["error"] = exc
            s.rollback()
        finally:
            s.close()

    thread = threading.Thread(target=second)
    thread.start()
    thread.join(timeout=1.5)
    assert thread.is_alive(), "the second save must wait for the first's lock"

    admin_session.commit()
    thread.join(timeout=15)
    assert not thread.is_alive() and "error" not in box, box
    outcome = box["value"]
    assert outcome.stale and not outcome.saved
    assert outcome.stale_by == "First Saver"

    admin_session.expire_all()
    rows = admin_session.scalars(
        select(DomainSettingHistory).where(
            DomainSettingHistory.tenant_id == tenant_a.id,
            DomainSettingHistory.key == "timezone",
        )
    ).all()
    assert len(rows) == 1 and rows[0].value_after.strip('"') == "Europe/London"


def test_an_api_write_holds_the_page_lock_so_an_open_page_cannot_overwrite_it(
    admin_engine, admin_session, tenant_a, person
):
    """The same lock on every road: an API write that has not yet committed makes
    the page save wait, and the page is then answered as changed (never silently
    overwriting what the API wrote)."""
    _registry, page = _page()
    workspace.bind(_registry)
    try:
        opened = workspace.version_of(admin_session, tenant_a.id, page)
        service.write_setting(
            admin_session,
            tenant_a.id,
            actor=service.Actor(party_id=person.id),
            domain="display",
            key="timezone",
            value="Europe/London",
            reason="api",
            may_approve=True,
        )  # holds the page lock, uncommitted
        box: dict[str, object] = {}

        def page_save() -> None:
            s = sessionmaker(bind=admin_engine, autoflush=False)()
            try:
                box["value"] = _save(s, tenant_a.id, person.id, opened, "Asia/Tokyo")
                s.commit()
            except BaseException as exc:
                box["error"] = exc
                s.rollback()
            finally:
                s.close()

        thread = threading.Thread(target=page_save)
        thread.start()
        thread.join(timeout=1.5)
        assert thread.is_alive(), "the page save must wait for the API write's lock"
        admin_session.commit()
        thread.join(timeout=15)
        assert "error" not in box, box
        assert box["value"].stale and not box["value"].saved
    finally:
        workspace.bind(None)
