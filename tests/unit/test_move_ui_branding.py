"""The stored ``ui_branding`` value is carried into brand profiles or refused."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_brand_profiles.pages import current_state
from dotmac_kernel.models import Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing import create_test_engine
from sqlalchemy.orm import Session

from scripts.move_ui_branding_to_brand_profiles import apply, plan

TENANT = uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_test_engine()
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="brand", name="Brand"))
        session.commit()
        yield session
    engine.dispose()


def _store(db: Session, value: object, tenant_id: uuid.UUID | None = TENANT) -> None:
    db.add(
        DomainSetting(
            tenant_id=tenant_id,
            domain="branding",
            key="ui_branding",
            value_type="json",
            value_json=value,
        )
    )
    db.flush()


def test_nothing_stored_or_only_never_rendered_keys_needs_nothing(db: Session) -> None:
    assert plan(db, TENANT, default_name="Starter") is None
    _store(db, {"app_url": "https://example.org", "primary_color": "blue"})
    assert plan(db, TENANT, default_name="Starter") is None


def test_a_stored_brand_is_planned_then_moved_once(db: Session) -> None:
    _store(db, {"name": "Acme", "tagline": "Hi", "primary_color": "#112233"})
    move = plan(db, TENANT, default_name="Starter")
    assert move is not None and move.refusal is None and not move.done
    assert current_state(db, TENANT).profile_id is None, "planning writes nothing"
    apply(db, move, person="operator")
    state = current_state(db, TENANT)
    assert state.status == "active"
    assert state.values["display_name"] == "Acme"
    assert state.values["tagline"] == "Hi"
    assert state.values["primary_hex"].casefold() == "#112233"
    again = plan(db, TENANT, default_name="Starter")
    assert again is not None and again.done


def test_an_unnamed_brand_takes_the_product_name(db: Session) -> None:
    _store(db, {"accent_color": "#445566"})
    move = plan(db, TENANT, default_name="Starter")
    assert move is not None
    assert move.fields["display_name"] == "Starter"


def test_a_logo_address_is_refused(db: Session) -> None:
    _store(db, {"name": "Acme", "logo_url": "https://example.org/logo.png"})
    move = plan(db, TENANT, default_name="Starter")
    assert move is not None and move.refusal and "logo_url" in move.refusal
    with pytest.raises(ValueError):
        apply(db, move, person="operator")


def test_a_differing_profile_is_never_overwritten(db: Session) -> None:
    _store(db, {"name": "Acme"})
    move = plan(db, TENANT, default_name="Starter")
    assert move is not None
    apply(db, move, person="operator")
    db.query(DomainSetting).one().value_json = {"name": "Other"}
    db.flush()
    after = plan(db, TENANT, default_name="Starter")
    assert after is not None and after.refusal and "display_name" in after.refusal
    assert current_state(db, TENANT).values["display_name"] == "Acme"


def test_a_platform_wide_value_is_refused(db: Session) -> None:
    _store(db, {"name": "Acme"}, tenant_id=None)
    move = plan(db, None, default_name="Starter")
    assert move is not None and move.refusal
