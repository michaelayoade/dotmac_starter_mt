""" "Close all held", pressed on PostgreSQL: its preview is worked out in a
read-only savepoint, where no row can be locked, and again at the press. All data
is made up."""

from __future__ import annotations

import inspect
import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel import audit_actions, setting_domains
from dotmac_kernel.action_preview import PreviewAsked, asking, calculated
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PartyType
from dotmac_kernel.permissions import PermissionCatalogue, install_permissions
from dotmac_kernel.web_surfaces import STAFF
from dotmac_staff_workspace import manifest
from dotmac_staff_workspace.staff_feed import actions
from dotmac_staff_workspace.staff_feed.records import StaffOffer

from tests import test_integration_isolation as isolation
from tests.test_durable_timers_isolation import _make_tenant, _tenant_session

_STAFF_WORKSPACE = isolation.REPO_ROOT / (
    "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/migrations/versions"
)


@pytest.fixture(scope="module")
def migrated_scratch():
    """The integration module's database with this module's tables too."""
    before = isolation.INTEGRATION_VERSIONS
    isolation.INTEGRATION_VERSIONS = f"{before} {_STAFF_WORKSPACE}"
    try:
        yield from inspect.unwrap(isolation.migrated_scratch)()
    finally:
        isolation.INTEGRATION_VERSIONS = before


def test_close_all_held_is_previewed_and_pressed(
    kept_catalogues: None, migrated_scratch, monkeypatch
) -> None:
    admin_url, app_url = migrated_scratch
    modules = (manifest.module,)
    for state, registry in (
        (audit_actions, audit_actions.AuditActionRegistry),
        (setting_domains, setting_domains.SettingDomainRegistry),
    ):
        monkeypatch.setattr(state, "_active_registry", registry.from_manifests(modules))
    install_permissions(PermissionCatalogue.from_manifests(modules))
    tenant_id = _make_tenant(admin_url)
    now = datetime.now(UTC)

    with _tenant_session(app_url, tenant_id) as db:
        presser, leaver = (
            Party(tenant_id=tenant_id, party_type=PartyType.person, display_name=name)
            for name in ("Ada Obi", "Bola Ade")
        )
        db.add_all([presser, leaver])
        db.flush()
        offer = StaffOffer(
            tenant_id=tenant_id,
            installation_id=uuid.uuid4(),
            other_id="7",
            name=leaver.display_name,
            standing="left",
            period=date(2020, 1, 1),
            last_day=date(2020, 1, 31),
            sent_version=1,
            user_party_id=leaver.id,
            held_at=now,
        )
        db.add(offer)
        db.commit()
        offer_id, presser_id = offer.id, presser.id

    def press(seal: str) -> None:
        """One press by the kernel's preview road, the real functions both."""
        with _tenant_session(app_url, tenant_id) as db:
            ctx = ListContext(
                db,
                tenant_id,
                SimpleNamespace(display_name="Ada Obi"),
                str(presser_id),
                now,
                frozenset(),
                audience=STAFF,
            )
            with (
                asking(seal),
                calculated(
                    ctx,
                    "close_all_held",
                    str(offer_id),
                    {},
                    actions._close_all_works,
                ),
            ):
                actions.close_all_held(ctx, offer_id, {})
            db.commit()

    with pytest.raises(PreviewAsked) as shown:
        press("")
    assert shown.value.preview.worked.rows == (("Bola Ade", "Access ends"),)
    press(shown.value.preview.seal)

    with _tenant_session(app_url, tenant_id) as db:
        done = db.get(StaffOffer, offer_id)
        assert done.held_at is None and done.acted_for
