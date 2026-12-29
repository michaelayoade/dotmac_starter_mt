"""A message to staff arrives on a phone: the device registers when the person
signs in, nothing is pushed until the administrator turns push on for the
notice, and then the department's next notice reaches its members' phones and
nobody else's.

The connector is the real Firebase one; Firebase's answers and the signature
are made up here and nothing is contacted. What the job runner would run is run
here. Written new, not run.

Known stop: D-1387, no staff chat can be told.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
import httpx
import pytest
from dotmac_connector_fcm import plugin as fcm
from dotmac_integration import connector_source, engine_context, messages, tasks
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.planes import deliveries
from dotmac_integration.task_args import SendArgs
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.access import ADMIN, addressed, next_code, own_second_step
from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import SETUP
from tests.scenarios.test_email_delivery import _connect
from tests.scenarios.test_sign_in_pages import LOGIN, _chooses
from tests.test_integration_organisation_pg import _activate, _key

_OFFICER = ("officer", "hr_officer")
_MANAGER = ("hr manager", "hr_manager")
_RULE = "/admin/notices/learning.announcement"
_WORD = "made-up passphrase for the phone walk"
_DEVICE, _OTHER_DEVICE = "made-up-device-of-a-member", "made-up-other-device"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-walk")  # a made-up app key, to seal the passwords
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


class _Firebase:
    """Firebase's side: signs in anybody, takes every message."""

    def __init__(self) -> None:
        self.taken: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == fcm.SIGN_IN_HOST:
            return httpx.Response(200, json={"access_token": "made-up"})
        sent = json.loads(request.content)["message"]
        self.taken.append((sent["token"], sent["notification"]["body"]))
        return httpx.Response(200, json={"name": "projects/made-up/messages/1"})


def _link(cast: Cast, email: str) -> str:
    """The link to choose a password, as the server's own command prints it."""
    return cast.server_command("password-link", email).split("#", 1)[1]


def _registers(cast: Cast, phone: Browser, email: str, at: str) -> None:
    """The person chooses a password, signs in on the phone and lets it take
    push messages."""
    _chooses(phone, _link(cast, email), _WORD)
    signed = phone.client.post("/auth/login", json={"email": email, "password": _WORD})
    assert signed.status_code == 200, signed.status_code
    kept = phone.client.put(
        "/auth/push",
        json={"address": at},
        headers={"Authorization": f"Bearer {signed.json()['access_token']}"},
    )
    assert kept.status_code == 204, kept.status_code


@pytest.mark.journey("E77", "J57")
def test_a_notice_reaches_a_phone(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    member, email = addressed(cast, "member", "staff", held.run)
    _, other_email = addressed(cast, "second member", "staff", held.run)

    def notice(name: str, title: str) -> None:
        with cast.acting(*_MANAGER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "learning_announcement",
                given={
                    "title": title,
                    "body_md": "Made up.",
                    "cohort_id": "",
                    "department": held.ids["department"],
                },
            )

    def pushed() -> list[tuple[UUID, UUID | None]]:
        """(person, queued message) of every push asked for."""
        with cast.staff("setup", SETUP) as ctx:
            return [
                (row.party_id, row.dispatch_id)
                for row in ctx.db.scalars(
                    select(NoticeMessage).where(
                        NoticeMessage.tenant_id == ctx.tenant_id,
                        NoticeMessage.channel == "push",
                    )
                )
            ]

    server = _Firebase()
    registry = ConnectorRegistry(
        (fcm.FcmConnector(transport=httpx.MockTransport(server)),)  # type: ignore[arg-type]
    )

    def installed() -> ConnectorRegistry:
        return registry

    _, admin_email = addressed(cast, *ADMIN, held.run)
    secret = own_second_step(cast, *ADMIN)
    connector_source.install_connector_source(installed)
    try:
        with (
            browsers(cast) as another,
            planted(tasks, "discover", installed),
            planted(connector_source, "discover", installed),
            planted(fcm, "_assertion", lambda email, key: "made-up"),
        ):
            with cast.staff("setup", SETUP) as ctx:
                sender, _ = _connect(
                    ctx,
                    registry,
                    "fcm",
                    fcm.SEND,
                    {"project_id": "made-up-project"},
                    {
                        fcm.SERVICE_ACCOUNT: json.dumps(
                            {"client_email": "a@example.com", "private_key": "none"}
                        )
                    },
                )
                messages.set_used_for(
                    ctx.db,
                    sender,
                    kinds=[],
                    rest=True,
                    actor_party_id=UUID(ctx.actor_id),
                )

            with cast.acting(*_OFFICER) as ctx:
                make(
                    ctx,
                    held,
                    f"{key}:department",
                    "department",
                    "staff_department",
                    given={"code": held.run[:8], "name": f"Field team {held.run[:8]}"},
                )
                make(
                    ctx,
                    held,
                    f"{key}:employee",
                    "employee",
                    "employee",
                    given={
                        "contact": reached_at(ctx, member),
                        "use_them": "on",
                        "joined_on": ctx.now.date().isoformat(),
                        "in_department": held.ids["department"],
                    },
                )

            _registers(cast, another(), email, _DEVICE)
            _registers(cast, another(), other_email, _OTHER_DEVICE)

            notice("before", "Nothing on the phone yet")
            assert pushed() == [], "pushed before anybody turned it on"

            # the administrator turns push on, on the notice's own page
            desk = another()
            _chooses(desk, _link(cast, admin_email), _WORD)
            asks = desk.send(
                desk.open(LOGIN), LOGIN, username=admin_email, password=_WORD
            )
            assert said(asks, "Authenticator or recovery code")
            with cast.staff("setup", SETUP) as ctx:
                code = next_code(secret, ctx)
            assert desk.send(asks, LOGIN, step="1", code=code).status_code == 303
            page = desk.open(_RULE)
            saved = desk.send(
                page,
                _RULE,
                enabled="true",
                channel__screen="true",
                channel__push="true",
                template__push="learning-announcement",
                audience__person="true",
            )
            assert said(saved, "Saved"), saved.status_code

            notice("after", "The office closes early")
            ((told, queued),) = pushed()
            assert told == member and queued is not None

            with cast.staff("setup", SETUP) as ctx:
                messages.hand_over(
                    SimpleNamespace(
                        tenant_id=ctx.tenant_id,
                        payload={"dispatch_id": str(queued)},
                    ),
                    ctx.db,
                )
                sent = deliveries(ctx.tenant_id)
                delivery = ctx.db.scalars(
                    select(sent.id).where(sent.event_type == messages.MESSAGE_EVENT)
                ).one()
            sessions = SimpleNamespace(
                transaction=lambda: tenant_session(cast.engine, cast.organisation)
            )
            with engine_context.running_in_task():
                result = tasks.send(
                    sessions,
                    SendArgs(delivery_id=delivery),
                    SimpleNamespace(tenant_id=cast.organisation),
                )
            assert result["outcome"] == "delivered", result
    finally:
        connector_source.install_connector_source(None)
    assert server.taken == [(_DEVICE, "The office closes early")]
