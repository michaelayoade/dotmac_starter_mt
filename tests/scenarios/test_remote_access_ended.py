"""The network manager gives remote access to a customer's device and ends it:
while the device has not confirmed, it is not shown as ended. Then the
administrator switches the module off on the Modules page: every grant ends in
that press, and the page says it is closing until the device has answered.

Stand-in, for the device only: it keeps what it is told and says "not confirmed"
or confirms as asked; it assumes a real device also ends access at the time it
is given. The device's attachment and the setting that says which values open it
are set up beside the pages. The second walk has an installation of its own with
one company, and the platform administrator's sign-in is replaced there. The
restart that follows a switch-off is not played. Written new, not
run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import module_choice
from dotmac_kernel.config import settings as platform
from dotmac_kernel.deps import get_platform_db
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.platform_auth import require_platform_web_auth
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_control import desired, settings
from dotmac_remote_access.models import RemoteAccessGrant
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from tests.scenarios.browser import browsers
from tests.scenarios.equipment import SENDS, StandIn, run, sending_row
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.test_every_kind import made_database


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def alone() -> Iterator[Cast]:
    """An installation of its own with one company: switching a module off counts
    and ends what is open for the one company of the installation."""
    for database in made_database():
        company = uuid4()
        admin = create_engine(database["super"])
        with admin.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, is_active) "
                    "VALUES (:id, 'alone', 'alone', true)"
                ),
                {"id": company},
            )
        admin.dispose()
        made = Cast(SimpleNamespace(organisation=company), database)
        try:
            yield made
        finally:
            made.close()


PATH = "Device.Made.Up.RemoteAccess"
_MANAGER = ("network manager", "network_manager")


@pytest.mark.journey("J26")
def test_remote_access_is_ended_only_when_confirmed(cast: Cast) -> None:
    held = Held()
    far = StandIn()
    device = _device(cast, held, far)

    first = _given(cast, held, far, device, "first")
    far.says = "not confirmed"
    with cast.acting(*_MANAGER) as ctx:
        act(
            ctx,
            held,
            f"walk:{held.run}:end",
            "first",
            "remote_access_grant",
            "end",
            values={"why": "Done"},
        )
    _round(cast, far)
    assert _state(cast, first) == "not_confirmed_closed", (
        "shown as closed while the device is still open"
    )
    far.says = "as told"
    _round(cast, far, timedelta(days=1))
    assert far.values[PATH] == "0", "never closed by trying again"
    assert _state(cast, first) == "closed"


@pytest.mark.journey("J26")
def test_remote_access_ends_when_the_module_is_switched_off(alone: Cast) -> None:
    held = Held()
    far = StandIn()
    device = _device(alone, held, far)

    second = _given(alone, held, far, device, "second")
    far.says = "not confirmed"
    with browsers(alone), _Administrator(alone) as administrator:
        try:
            before = administrator.send({"remote_access"})
            assert "Access to 1 devices is open and ends with this save" in before
            assert _state(alone, second) == "not_confirmed_closed", (
                "switched off, and the grant waits for the restart"
            )
            page = administrator.page()
            assert "remote_access is off. Still owed:" in page
            assert "Closing: 1 devices have not confirmed" in page
            far.says = "as told"
            _round(alone, far, timedelta(days=1))
            assert _state(alone, second) == "closed"
            assert far.values[PATH] == "0"
            assert "remote_access is off. Still owed:" not in administrator.page()
        finally:
            administrator.send(set())


def _device(cast: Cast, held: Held, far: StandIn) -> str:
    """A device on a connection, with the values that open it, and sending on."""
    device = f"cpe-{held.run[:8]}"
    far.values[PATH] = "0"
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            settings.NETWORK_DOMAIN,
            settings.REMOTE_ACCESS_PARAMETERS.key,
            json.dumps({PATH: {"open": "1", "closed": "0", "type": "xsd:string"}}),
            tenant_id=ctx.tenant_id,
        )
        desired.attach(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_ref=device,
            device_type="acs",
            connection="acs-1",
            remote_ref=f"made-up-{held.run[:8]}",
        )
    _sending_on(cast, held)
    return device


def _given(cast: Cast, held: Held, far: StandIn, device: str, name: str) -> UUID:
    """Asked and given on the pages; the device is told and says it is open."""
    key = f"walk:{held.run}:{name}"
    with cast.acting(*_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:ask",
            f"{name} request",
            "remote_access_request",
            given={"target_ref": device, "need": "A fault", "scope": "manage"},
        )
    with cast.acting(*_MANAGER) as ctx:
        act(
            ctx,
            held,
            f"{key}:give",
            f"{name} request",
            "remote_access_request",
            "give",
            values={"minutes": "60"},
        )
    request = UUID(str(held.ids[f"{name} request"]))
    with cast.acting(*_MANAGER) as ctx:
        grant = ctx.db.scalars(
            select(RemoteAccessGrant.id).where(RemoteAccessGrant.request_id == request)
        ).one()
    held.ids[name] = str(grant)
    assert _state(cast, grant) == "opening", "open before the device said so"
    _round(cast, far)
    assert far.values[PATH] == "1", "given, and the device was not opened"
    assert _state(cast, grant) == "open"
    return grant


def _round(cast: Cast, far: StandIn, later: timedelta = timedelta()) -> None:
    """The device job, then the module's own round."""
    run(cast, far, later)
    cast.run_job("remote_access", "remote_access_expiry", later=later)


def _state(cast: Cast, grant_id: UUID) -> str:
    with cast.acting(*_MANAGER) as ctx:
        row = ctx.db.get(RemoteAccessGrant, grant_id, populate_existing=True)
        return str(row.status)


def _sending_on(cast: Cast, held: Held) -> None:
    with cast.staff("sending", SENDS) as ctx:
        sending_row(ctx, held, f"walk:{held.run}:sending", "sending", "acs-1")
    with cast.staff("sending", SENDS) as ctx:
        act(ctx, held, f"walk:{held.run}:all", "sending", "sending", "send_all")


class _Administrator:
    """The platform administrator on the Modules page."""

    def __init__(self, cast: Cast) -> None:
        self.cast = cast

    def __enter__(self) -> _Administrator:
        from app.example.main import app as web

        with Session(self.cast.admin) as db:
            person = PlatformAdmin(
                email=f"{uuid4().hex}@example.test", password_hash="x", is_active=True
            )
            db.add(person)
            db.commit()
            who = person.id

        def platform_db() -> Iterator[Session]:
            with Session(self.cast.admin) as db:
                yield db
                db.commit()

        self.web, self.before = web, dict(web.dependency_overrides)
        web.dependency_overrides[require_platform_web_auth] = lambda: SimpleNamespace(
            id=who
        )
        web.dependency_overrides[get_platform_db] = platform_db
        self.client = TestClient(
            web, base_url=f"https://{platform.platform_root_domain}"
        )
        return self

    def __exit__(self, *gone: object) -> None:
        self.web.dependency_overrides.clear()
        self.web.dependency_overrides.update(self.before)

    def page(self) -> str:
        answer = self.client.get("/platform/modules")
        assert answer.status_code == 200, answer.status_code
        return answer.text

    def send(self, off: set[str]) -> str:
        """The page sent with ``off`` unticked, and confirmed where it first says
        what that leaves; returns what it said before saving."""
        page = self.page()
        token = re.search(r'name="csrf_token" value="([^"]+)"', page)
        assert token is not None, "no form to send"
        ticked = set(re.findall(r'name="on" value="([a-z0-9_]+)"', page))
        if not off:
            ticked |= {"remote_access"}
        form = {
            "on": sorted(ticked - off),
            "stops": module_choice.STOPS[0],
            "csrf_token": token.group(1),
        }
        answer = self.client.post(
            "/platform/modules", data=form, follow_redirects=False
        )
        said = ""
        if answer.status_code == 200:
            said = answer.text
            seen = re.search(r'name="seen" value="([^"]*)"', said)
            assert seen is not None, "nothing to confirm"
            answer = self.client.post(
                "/platform/modules",
                data=form | {"seen": seen.group(1)},
                follow_redirects=False,
            )
        assert answer.status_code == 303, (answer.status_code, answer.text[:400])
        return said
