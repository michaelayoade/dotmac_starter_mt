"""TDD for the custom fields API (Task 10): definitions CRUD + values
round-trip under `/custom-fields`.

App-builder pattern from `tests/unit/test_settings_api.py` (bare `FastAPI()`
+ `register_error_handlers`, `get_db`/`require_user_auth` overridden via
`app.dependency_overrides`, a thin middleware standing in for
`TenantResolverMiddleware`). RLS doesn't exist on SQLite — tenancy
correctness is the job of `tests/test_custom_fields_isolation.py`'s Postgres
canaries (this file's e2e canary included).
"""

from __future__ import annotations

from collections.abc import Generator

import pytest
from dotmac_kernel.deps import get_db, require_user_auth
from dotmac_kernel.entitlements import TenantEntitlementGrant
from dotmac_kernel.errors import register_error_handlers
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    RoleRight,
    Tenant,
)

# Import for the side effect: registers custom_fields/max_per_entity with the
# core settings resolver (create_field resolves the per-entity limit via it).
from dotmac_settings_admin import specs as _settings_spec  # noqa: F401
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.features.custom_fields.router import person_router
from app.features.custom_fields.router import router as custom_fields_router


@pytest.fixture()
def admin_person(db: Session, tenant_row: Tenant) -> Party:
    party = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Admin User",
        email="admin@acme.test",
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Admin", last_name="User"))
    role = Role(tenant_id=tenant_row.id, slug="admin", name="Admin")
    db.add(role)
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant_row.id, party_id=party.id, role_id=role.id))
    db.flush()
    return party


@pytest.fixture()
def app_client(db: Session, tenant_row: Tenant, admin_person: Party) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(custom_fields_router)
    app.include_router(person_router)

    @app.middleware("http")
    async def _inject_tenant(request: Request, call_next):
        request.state.tenant = tenant_row
        return await call_next(request)

    def _override_get_db() -> Generator[Session, None, None]:
        yield db

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[require_user_auth] = lambda: admin_person

    return TestClient(app)


def _values_etag(client: TestClient, party_id) -> str:
    return client.get(f"/custom-fields/party/{party_id}/values").headers["ETag"]


def _create_payload(**overrides) -> dict:
    payload = {
        "entity_type": "party",
        "field_code": "eye_color",
        "field_name": "Eye color",
        "field_type": "TEXT",
    }
    payload.update(overrides)
    return payload


def _create(client: TestClient, **overrides) -> dict:
    resp = client.post("/custom-fields/definitions", json=_create_payload(**overrides))
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# POST /custom-fields/definitions
# ---------------------------------------------------------------------------


def test_create_definition_returns_201_with_full_shape(app_client: TestClient) -> None:
    resp = app_client.post(
        "/custom-fields/definitions",
        json=_create_payload(
            field_type="SELECT",
            field_options={
                "options": [
                    {"value": "brown", "label": "Brown"},
                    {"value": "blue", "label": "Blue"},
                ]
            },
        ),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["entity_type"] == "party"
    assert body["field_code"] == "eye_color"
    assert body["field_type"] == "SELECT"
    assert body["is_active"] is True
    assert "id" in body and "tenant_id" in body


def test_create_definition_duplicate_code_is_conflict(app_client: TestClient) -> None:
    _create(app_client)
    resp = app_client.post("/custom-fields/definitions", json=_create_payload())
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


def test_create_definition_unknown_entity_type_is_bad_request(
    app_client: TestClient,
) -> None:
    resp = app_client.post(
        "/custom-fields/definitions", json=_create_payload(entity_type="widget")
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "bad_request"
    assert "app/features/custom_fields/registry.py" in body["message"]


def test_create_definition_limit_reached_is_bad_request(
    app_client: TestClient, db: Session, tenant_row: Tenant
) -> None:
    """`custom_fields/max_per_entity` (Task 5 setting) — set to 1 directly via
    the resolver (the settings router isn't mounted on this bare app), then
    prove the second create for the same entity_type 400s."""
    from dotmac_kernel import settings_resolver as sr
    from dotmac_kernel.settings_models import SettingDomain

    sr.upsert_by_key(
        db, SettingDomain.custom_fields, "max_per_entity", 1, tenant_id=tenant_row.id
    )
    db.flush()

    _create(app_client, field_code="field_one")

    resp = app_client.post(
        "/custom-fields/definitions", json=_create_payload(field_code="field_two")
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "bad_request"
    assert "limit reached" in body["message"]


# ---------------------------------------------------------------------------
# GET /custom-fields/definitions (list, entity_type required)
# ---------------------------------------------------------------------------


def test_list_definitions_requires_entity_type_query_param(
    app_client: TestClient,
) -> None:
    resp = app_client.get("/custom-fields/definitions")
    assert resp.status_code == 422


def test_list_definitions_filters_by_entity_type(app_client: TestClient) -> None:
    _create(app_client)
    resp = app_client.get("/custom-fields/definitions", params={"entity_type": "party"})
    assert resp.status_code == 200
    codes = [d["field_code"] for d in resp.json()]
    assert codes == ["eye_color"]


def test_list_definitions_paginates(app_client: TestClient) -> None:
    _create(app_client, field_code="field_a")
    _create(app_client, field_code="field_b")
    _create(app_client, field_code="field_c")

    resp = app_client.get(
        "/custom-fields/definitions",
        params={"entity_type": "party", "limit": 2, "offset": 1},
    )
    assert resp.status_code == 200
    assert len(resp.json()) == 2


def test_list_definitions_limit_out_of_bounds_is_422(app_client: TestClient) -> None:
    resp = app_client.get(
        "/custom-fields/definitions", params={"entity_type": "party", "limit": 999}
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# GET /custom-fields/definitions/{id}
# ---------------------------------------------------------------------------


def test_get_definition_returns_it(app_client: TestClient) -> None:
    created = _create(app_client)
    resp = app_client.get(f"/custom-fields/definitions/{created['id']}")
    assert resp.status_code == 200
    assert resp.json()["id"] == created["id"]


def test_get_definition_missing_is_404(app_client: TestClient) -> None:
    resp = app_client.get(
        "/custom-fields/definitions/00000000-0000-0000-0000-000000000000",
        headers={"If-Match": "none"},
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


# ---------------------------------------------------------------------------
# PATCH /custom-fields/definitions/{id} — exclude_unset behavior
# ---------------------------------------------------------------------------


def test_patch_only_updates_fields_explicitly_set(app_client: TestClient) -> None:
    created = _create(app_client, help_text="original help")

    resp = app_client.patch(
        f"/custom-fields/definitions/{created['id']}",
        headers={"If-Match": created["etag"]},
        json={"field_name": "Renamed"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["field_name"] == "Renamed"
    # help_text was NOT in the PATCH body -> must be untouched, not reset to
    # null (proves the router builds updates via model_dump(exclude_unset=True)
    # rather than a full model_dump that would send every unset field as None).
    assert body["help_text"] == "original help"


def test_patch_cannot_change_entity_type_or_field_code(app_client: TestClient) -> None:
    """`CustomFieldUpdate` has no `entity_type`/`field_code` fields at all —
    sending them is silently ignored by pydantic (extra fields dropped), not
    merely blocked at the service layer."""
    created = _create(app_client)

    resp = app_client.patch(
        f"/custom-fields/definitions/{created['id']}",
        headers={"If-Match": created["etag"]},
        json={"entity_type": "other", "field_code": "renamed", "field_name": "X"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["entity_type"] == "party"
    assert body["field_code"] == "eye_color"
    assert body["field_name"] == "X"


def test_patch_missing_is_404(app_client: TestClient) -> None:
    resp = app_client.patch(
        "/custom-fields/definitions/00000000-0000-0000-0000-000000000000",
        headers={"If-Match": "none"},
        json={"field_name": "X"},
    )
    assert resp.status_code == 404


def test_patch_explicit_null_for_non_nullable_field_is_bad_request(
    app_client: TestClient,
) -> None:
    """`is_required` backs a NOT NULL column (models.py) but `CustomFieldUpdate`
    types it as `bool | None = None` so `exclude_unset` can distinguish "not
    sent" from "sent". An explicit `null` must be rejected at the router
    boundary before it ever reaches `setattr`/`db.flush()` — letting it
    through means SQLAlchemy dies with a masked 500 IntegrityError instead of
    a clean 400."""
    created = _create(app_client)

    resp = app_client.patch(
        f"/custom-fields/definitions/{created['id']}",
        headers={"If-Match": created["etag"]},
        json={"is_required": None},
    )
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["code"] == "bad_request"
    assert "cannot be null" in body["message"]


def test_patch_explicit_null_for_nullable_field_clears_it(
    app_client: TestClient,
) -> None:
    """`help_text` is a genuinely nullable column — explicit `null` must
    still be accepted and clear the field (this is the behavior the
    non-nullable-field guard must NOT break)."""
    created = _create(app_client, help_text="original help")

    resp = app_client.patch(
        f"/custom-fields/definitions/{created['id']}",
        headers={"If-Match": created["etag"]},
        json={"help_text": None},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["help_text"] is None


# ---------------------------------------------------------------------------
# DELETE /custom-fields/definitions/{id} — soft deactivate
# ---------------------------------------------------------------------------


def test_delete_definition_returns_204_and_soft_deactivates(
    app_client: TestClient,
) -> None:
    created = _create(app_client)

    resp = app_client.delete(
        f"/custom-fields/definitions/{created['id']}",
        headers={"If-Match": created["etag"]},
    )
    assert resp.status_code == 204
    assert resp.content == b""

    # Still fetchable directly (soft delete) but excluded from the active list.
    get_resp = app_client.get(f"/custom-fields/definitions/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json()["is_active"] is False

    list_resp = app_client.get(
        "/custom-fields/definitions", params={"entity_type": "party"}
    )
    assert list_resp.json() == []


def test_delete_definition_missing_is_404(app_client: TestClient) -> None:
    resp = app_client.delete(
        "/custom-fields/definitions/00000000-0000-0000-0000-000000000000",
        headers={"If-Match": "none"},
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# GET / PUT .../values
# ---------------------------------------------------------------------------


def test_get_values_missing_entity_is_404(app_client: TestClient) -> None:
    resp = app_client.get(
        "/custom-fields/party/00000000-0000-0000-0000-000000000000/values"
    )
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


def test_values_round_trip(app_client: TestClient, party_row: Party) -> None:
    _create(
        app_client,
        field_type="SELECT",
        field_options={
            "options": [
                {"value": "brown", "label": "Brown"},
                {"value": "blue", "label": "Blue"},
            ]
        },
    )

    empty = app_client.get(f"/custom-fields/party/{party_row.id}/values")
    assert empty.status_code == 200
    assert empty.json() == {}

    put_resp = app_client.put(
        f"/custom-fields/party/{party_row.id}/values",
        headers={"If-Match": _values_etag(app_client, party_row.id)},
        json={"eye_color": "brown"},
    )
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json() == {"eye_color": "brown"}

    get_resp = app_client.get(f"/custom-fields/party/{party_row.id}/values")
    assert get_resp.status_code == 200
    assert get_resp.json() == {"eye_color": "brown"}


def test_put_values_unknown_field_code_is_bad_request(
    app_client: TestClient, party_row: Party
) -> None:
    resp = app_client.put(
        f"/custom-fields/party/{party_row.id}/values",
        headers={"If-Match": _values_etag(app_client, party_row.id)},
        json={"never_defined": "x"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "bad_request"
    assert "Unknown custom field" in body["message"]


def test_put_values_invalid_select_option_is_bad_request(
    app_client: TestClient, party_row: Party
) -> None:
    _create(
        app_client,
        field_type="SELECT",
        field_options={
            "options": [
                {"value": "brown", "label": "Brown"},
                {"value": "blue", "label": "Blue"},
            ]
        },
    )

    resp = app_client.put(
        f"/custom-fields/party/{party_row.id}/values",
        headers={"If-Match": _values_etag(app_client, party_row.id)},
        json={"eye_color": "green"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "bad_request"


def test_put_values_missing_entity_is_404(app_client: TestClient) -> None:
    resp = app_client.put(
        "/custom-fields/party/00000000-0000-0000-0000-000000000000/values",
        headers={"If-Match": "none"},
        json={},
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Guard: no admin role -> 403
# ---------------------------------------------------------------------------


def test_non_admin_person_is_forbidden(
    app_client: TestClient, db: Session, tenant_row: Tenant
) -> None:
    non_admin = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Member User",
        email="member@acme.test",
    )
    db.add(non_admin)
    db.flush()
    db.add(PartyPerson(party_id=non_admin.id, first_name="Member", last_name="User"))
    db.flush()
    app_client.app.dependency_overrides[require_user_auth] = lambda: non_admin

    resp = app_client.get("/custom-fields/definitions", params={"entity_type": "party"})
    assert resp.status_code == 403


def test_without_the_licence_what_is_there_is_still_read(
    app_client: TestClient, db: Session, tenant_row: Tenant
) -> None:
    grant = db.scalar(
        select(TenantEntitlementGrant).where(
            TenantEntitlementGrant.tenant_id == tenant_row.id,
            TenantEntitlementGrant.capability_code == "custom_fields.use",
        )
    )
    assert grant is not None
    grant.granted = False
    db.flush()

    said = {"entity_type": "party"}
    assert app_client.get("/custom-fields/definitions", params=said).status_code == 200
    made = app_client.post("/custom-fields/definitions", json=_create_payload())
    assert made.status_code == 403


def test_outdated_definition_and_value_writes_are_refused(
    app_client: TestClient, db: Session, tenant_row: Tenant, admin_person: Party
) -> None:
    created = _create(app_client)
    url = f"/custom-fields/definitions/{created['id']}"
    stale = {"If-Match": "2000-01-01T00:00:00+00:00"}
    late = app_client.patch(url, json={"field_name": "X"}, headers=stale)
    assert late.status_code == 409 and late.json()["code"] == "record_changed"
    assert app_client.delete(url, headers=stale).status_code == 409
    values = f"/custom-fields/party/{admin_person.id}/values"
    late = app_client.put(values, json={"eye_color": "brown"}, headers=stale)
    assert late.status_code == 409, late.text


def test_the_field_designer_right_alone_reaches_no_persons_values(
    app_client: TestClient, db: Session, tenant_row: Tenant, admin_person: Party
) -> None:
    designer = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Designer",
        email="designer@acme.test",
    )
    db.add(designer)
    db.flush()
    role = Role(tenant_id=tenant_row.id, slug="designer", name="Designer")
    db.add(role)
    db.flush()
    db.add(
        RoleRight(tenant_id=tenant_row.id, role_id=role.id, code="custom_fields.manage")
    )
    db.add(
        PartyRoleGrant(tenant_id=tenant_row.id, party_id=designer.id, role_id=role.id)
    )
    db.flush()
    app_client.app.dependency_overrides[require_user_auth] = lambda: designer

    values = f"/custom-fields/party/{admin_person.id}/values"
    assert app_client.get(values).status_code == 403
    written = app_client.put(values, json={}, headers={"If-Match": "none"})
    assert written.status_code == 403
    assert app_client.get("/custom-fields/definitions?entity_type=party").is_success
