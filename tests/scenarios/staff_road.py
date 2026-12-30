"""One process of the staff application (`app.staff`), walked by its own pages.

    python -m tests.scenarios.staff_road <make|road|restarted|elsewhere> <state.json>

``own_change`` (after ``make``) is the second person for a setting change.

``make_invoicing`` and ``invoicing`` are the same application with invoicing
added (``staff_invoicing``).

Run by ``test_staff_application``, in a process of its own: what an application
declares is global to a process. It must import neither ``app.example`` nor
``tests.scenarios.browser``. What a server's operator types is called as typed;
everything else is a page and a button.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import sys
import time
from argparse import Namespace
from contextlib import redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import UUID

from dotmac_kernel import second_factor as factor
from dotmac_kernel import settings_crypto as sc
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from tests.scenarios.browser_forms import forms_of, led_to, pressed
from tests.scenarios.said_steps import say, say_request

LOGIN = "/admin/login"
USERS = "/admin/lists/access_admin.users"
RIGHTS = "/admin/lists/access_admin.role_rights"
HELD = "/admin/lists/access_admin.roles_held"
BRAND = "/admin/settings/brand/organisation"
SECOND_PERSON = "/admin/settings/page/settings.approval"
PROPOSALS = "/admin/settings/proposals"
HISTORY = "/admin/history"
NO_SERIES = "No record here takes numbers."
CUSTOMERS = "/admin/lists/customers.list"
KEYS = "/admin/lists/access_admin.api_keys"
# the pages; the addresses above are those of the lists' actions
USERS_PAGE = "/admin/access"
CUSTOMERS_PAGE = "/admin/customers"
API_USERS = "/access-admin/users"
SERIES = "/admin/lists/numbering.series"
SLUG = "acme"
ADMIN = "ada@example.test"
CLERK = "clerk@example.test"
OUTSIDER = "sam@example.test"
LEAVER = "lee@example.test"
PASSWORD = "made-up staff road password 1"


def hold_both_halves() -> None:
    """This process does the worker's part too, so it holds the private half."""
    said = json.loads(os.environ["STAFF_ROAD_KEY"])
    sc.install_app_keys(
        [
            sc.AppKey(
                key_id=said["key_id"],
                active=True,
                settings_key=said["settings_key"],
                outside_public=base64.b64decode(said["outside_public"]),
                outside_private=base64.b64decode(said["outside_private"]),
            )
        ]
    )


def first_administrator(assembly: str = "app.staff.assembly:assembly") -> str:
    """The server's command on an empty database: the password link it prints."""
    from dotmac_staff_workspace.signin import first_administrator as command

    hold_both_halves()
    printed = StringIO()
    with redirect_stdout(printed):
        code = command.main(
            [
                SLUG,
                "--organisation-name",
                "Made-up Company",
                "--email",
                ADMIN,
                "--first-name",
                "Ada",
                "--last-name",
                "Admin",
                "--assembly",
                assembly,
                "--apply",
            ]
        )
    assert code == 0, printed.getvalue()
    return printed.getvalue().split("#", 1)[1].split()[0]


class Installation:
    """The application on this process's database."""

    def __init__(self, state: dict[str, Any], app: Any = None) -> None:
        from dotmac_kernel.config import settings

        if app is None:
            from app.staff.main import app

        self.app, self.state = app, state
        # entered, so that the start's own checks run; main leaves it
        self.running = TestClient(app, raise_server_exceptions=True)
        self.running.__enter__()
        hold_both_halves()  # the start installed the web's half alone
        self.host = f"https://{SLUG}.{settings.platform_root_domain}"
        self.engine = create_engine(os.environ["DATABASE_URL"])
        self._organisation: UUID | None = None

    def browser(self, cookies: dict[str, str] | None = None) -> TestClient:
        client = TestClient(
            self.app,
            base_url=self.host,
            follow_redirects=False,
            raise_server_exceptions=False,
        )
        client.cookies.update(cookies or {})
        client.event_hooks = {"request": [say_request]}
        return client

    # -- reading, for ids and for what is left behind ------------------------

    def read(self, statement: Any) -> list[Any]:
        from dotmac_kernel.models import Tenant
        from dotmac_kernel.testing.commands import tenant_session

        with tenant_session(self.engine, self.organisation()) as db:
            assert db.get(Tenant, self.organisation()) is not None
            return list(db.execute(statement).all())

    def organisation(self) -> UUID:
        from dotmac_kernel.models import Tenant
        from sqlalchemy.orm import Session

        if self._organisation is None:
            platform = create_engine(os.environ["PLATFORM_DATABASE_URL"])
            with Session(platform) as db:
                self._organisation = db.scalars(select(Tenant.id)).one()
            platform.dispose()
        return self._organisation

    def person(self, email: str) -> list[UUID]:
        from dotmac_kernel.models import Party

        return [
            row[0]
            for row in self.read(
                select(Party.id).where(func.lower(Party.email) == email)
            )
        ]

    def role(self, slug: str) -> UUID:
        from dotmac_kernel.models import Role

        ((found,),) = self.read(select(Role.id).where(Role.slug == slug))
        return found

    def grants(self, person: UUID) -> set[UUID]:
        from dotmac_kernel.models import PartyRoleGrant

        return {
            row[0]
            for row in self.read(
                select(PartyRoleGrant.role_id).where(PartyRoleGrant.party_id == person)
            )
        }

    def server(self, command: str, email: str) -> str:
        from dotmac_kernel.models import Tenant
        from dotmac_kernel.testing.commands import tenant_session
        from dotmac_staff_workspace.signin import server_commands

        say(f"server: {command}")
        args = Namespace(command=command, email=email, apply=True)
        with tenant_session(self.engine, self.organisation()) as db:
            tenant = db.get(Tenant, self.organisation())
            return server_commands.run(db, tenant, args)

    # -- the second step ----------------------------------------------------

    def code(self, email: str) -> str:
        """This person's next code; one code works once."""
        secret, last = self.state["seconds"][email]
        step = max(factor.current_step(datetime.now(UTC)), last + 1)
        while factor.current_step(datetime.now(UTC)) < step - 1:
            time.sleep(1)
        self.state["seconds"][email] = [secret, step]
        return factor.totp_code(secret, step)

    # -- pages --------------------------------------------------------------

    def send(
        self,
        client: TestClient,
        page: Any,
        action: str,
        /,
        *,
        pressing: str = "",
        **fields: object,
    ) -> Any:
        address, data, files = pressed(
            page.text, str(page.url), action, fields, pressing
        )
        return client.post(address, data=data, files=files or None)

    def open(self, client: TestClient, path: str) -> Any:
        page = client.get(path)
        assert page.status_code == 200, (path, page.status_code)
        return page

    def press(
        self,
        client: TestClient,
        path: str,
        /,
        own: str = "",
        **fields: object,
    ) -> Any:
        """A list action's own form page, filled and pressed; with ``own`` the
        person's code, as the page asks it."""
        if own:
            fields["own_code"] = self.code(own)
        page = self.open(client, path)
        return self.send(client, page, posts_to(page, path), **fields)

    def first_sign_in(self, email: str, link: str) -> TestClient:
        """The password by the link, then the second step where it is asked."""
        client = self.browser()
        chosen = self.send(
            client,
            self.open(client, f"{LOGIN}?choose=1"),
            LOGIN,
            link=link,
            password=PASSWORD,
            confirm=PASSWORD,
        )
        assert chosen.status_code == 303, "no password was chosen"
        asked = self.send(
            client,
            self.open(client, LOGIN),
            LOGIN,
            username=email,
            password=PASSWORD,
        )
        if asked.status_code == 303:
            return client
        assert 'name="enrolment_code"' in asked.text, "not signed in"
        # until the second step is set up the API says what to do
        refused = client.post(
            "/auth/login", json={"email": email, "password": PASSWORD}
        )
        assert refused.status_code == 403, refused.status_code
        assert refused.json()["detail"] == "second_step_enrolment_required"
        shown = re.search(r"<code>([^<]+)</code>", asked.text)
        assert shown, "no key for the authenticator"
        secret = html.unescape(shown.group(1)).replace(" ", "")
        given = self.server("enrolment-code", email).rsplit(": ", 1)[1]
        step = factor.current_step(datetime.now(UTC))
        done = self.send(
            client,
            asked,
            LOGIN,
            code=factor.totp_code(secret, step),
            enrolment_code=given,
        )
        assert "Recovery codes" in done.text, "the second step was not set up"
        self.state["seconds"][email] = [secret, step]
        self.state["recovery"][email] = re.findall(
            r"<li><code>([^<]+)</code>", done.text
        )
        return client

    def mailed_link(self, email: str) -> str:
        """The link to choose a password, from the message queued for them."""
        from dotmac_kernel.delivery_dispatch import load_dispatch
        from dotmac_kernel.delivery_models import CommunicationDispatch
        from dotmac_kernel.testing.commands import tenant_session

        organisation = self.organisation()
        with tenant_session(self.engine, organisation) as db:
            sent = db.scalars(
                select(CommunicationDispatch.dispatch_id).where(
                    CommunicationDispatch.address == email
                )
            ).all()
            found = [
                link
                for one in sent
                for link in re.findall(
                    r"\?choose=1#(\S+)",
                    load_dispatch(db, organisation, one).message.text or "",
                )
            ]
        assert len(found) == 1, "not one link to choose a password was queued"
        return str(found[0])

    def asked_for_the_step(self, email: str) -> tuple[TestClient, Any]:
        client = self.browser()
        asked = self.send(
            client,
            self.open(client, LOGIN),
            LOGIN,
            username=email,
            password=PASSWORD,
        )
        return client, asked

    def legal_name(self) -> str | None:
        from dotmac_brand_profiles.pages import TENANT_LEVEL
        from dotmac_brand_profiles.service import legal_values
        from dotmac_kernel.testing.commands import tenant_session

        with tenant_session(self.engine, self.organisation()) as db:
            found = legal_values(
                db, tenant_id=self.organisation(), scope_type=TENANT_LEVEL
            )
            return None if found is None else found.legal_name


def company_details(
    here: Installation, client: TestClient, name: str, publish: bool
) -> str:
    """A draft of the company's details; its address, put in force or not."""
    record = f"/admin/settings/brand/of/{here.organisation()}"
    saved = here.send(
        client,
        here.open(client, BRAND),
        f"{record}/versions",
        display_name=name,
        legal_name=name,
        legal_address="1 Made-up Road",
        tax_number="TAX-000",
        reason="Moving in",
    )
    number = re.search(r"Saved version (\d+) as a draft", saved.text)
    assert number, "the draft was not saved"
    one = f"{record}/versions/{number.group(1)}"
    if publish:
        here.send(client, here.open(client, f"{one}/confirm"), f"{one}/publish")
    return one


def new_user(here: Installation, admin: TestClient, email: str, first: str) -> Any:
    return here.press(
        admin,
        f"{USERS}/form/new_user",
        own=ADMIN,
        address=email,
        given_name=first,
        family_name="Clerk",
    )


def road(here: Installation, link: str) -> None:
    state = here.state
    admin = here.first_sign_in(ADMIN, link)
    me = here.person(ADMIN)[0]

    # the standard pack, shown and applied
    pack = "/admin/access/role-pack"
    applied = here.send(
        admin,
        here.open(admin, pack),
        pack,
        pressing="Apply",
        own_code=here.code(ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"

    company_details(here, admin, "Made-up Company", publish=True)
    assert here.legal_name() == "Made-up Company"

    # no record kind of this application takes numbers: the page says so
    assert NO_SERIES in here.open(admin, "/admin/numbering").text

    # a needed field missing: nothing is made
    page = here.open(admin, f"{USERS}/form/new_user")
    action = posts_to(page, f"{USERS}/form/new_user")
    half = admin.post(
        action,
        data={
            "csrf_token": csrf(admin),
            "address": CLERK,
            "given_name": "",
            "family_name": "Clerk",
            "own_code": here.code(ADMIN),
        },
    )
    assert half.status_code != 303, half.status_code
    assert not here.person(CLERK), "a person without a first name was made"

    # an interrupted save leaves nothing half
    from dotmac_staff_workspace.access import service

    whole = service.give_staff

    def broken(*_args: object, **_more: object) -> None:
        raise RuntimeError("interrupted")

    service.give_staff = broken
    try:
        stopped = new_user(here, admin, CLERK, "Cleo")
    finally:
        service.give_staff = whole
    assert stopped.status_code != 303, "the interrupted save said it was saved"
    assert not here.person(CLERK), "an interrupted save left a person"

    assert new_user(here, admin, CLERK, "Cleo").status_code == 303
    (clerk_id,) = here.person(CLERK)

    role = here.role("receivables_clerk")
    given = here.press(
        admin, f"{USERS}/form/give_role/{clerk_id}", own=ADMIN, role=str(role)
    )
    assert given.status_code == 303, "the role was not given"

    # the clerk's pack role holds no right of this application's own pages:
    # the administrator gives them on the role's page
    for right in (
        "brand_profiles.read",
        "brand_profiles.manage",
        "audit_history.read",
        "audit_history.export",
        # who may give roles and keep accounts, without being full administrator
        "access_admin.users.read",
        "access_admin.users.manage",
        "access_admin.grants.manage",
    ):
        done = here.press(admin, f"{RIGHTS}/form/give/{role}:{right}", own=ADMIN)
        assert done.status_code == 303, f"{right} was not given"

    invited = here.server("password-link", CLERK).split("#", 1)[1]
    clerk = here.first_sign_in(CLERK, invited)

    # who may give roles but isn't a full administrator gives none to himself
    held = here.grants(clerk_id)
    other = str(here.role("auditor"))
    said = here.press(
        clerk, f"{USERS}/form/give_role/{clerk_id}", own=CLERK, role=other
    )
    assert said.status_code != 303, "a role was given to oneself"
    assert "You cannot grant a role to your own account" in said.text
    assert here.grants(clerk_id) == held
    # the full administrator may, and it is recorded
    mine = here.grants(me)
    taken_on = here.press(admin, f"{USERS}/form/give_role/{me}", own=ADMIN, role=other)
    assert taken_on.status_code == 303, "the full administrator was refused"
    assert here.grants(me) == mine | {here.role("auditor")}

    # the last super administrator can't be ended: not by himself, not by another
    for client, sentence in (
        (admin, "You cannot deactivate your own account"),
        (clerk, "Only a Super administrator may do this to one."),
    ):
        ended = here.press(client, f"{USERS}/form/deactivate/{me}")
        assert ended.status_code != 303, "the last super administrator was ended"
        assert sentence in ended.text
    assert admin.get(BRAND).status_code == 200

    # somebody who will leave, invited by a link that works once
    assert new_user(here, admin, LEAVER, "Lee").status_code == 303
    (lee_id,) = here.person(LEAVER)
    given = here.press(
        admin, f"{USERS}/form/give_role/{lee_id}", own=ADMIN, role=str(role)
    )
    assert given.status_code == 303, "the role was not given"
    sent = here.press(admin, f"{USERS}/form/send_invitation/{lee_id}", own=ADMIN)
    assert sent.status_code == 303, "no invitation was sent"
    invitation = here.mailed_link(LEAVER)
    lee = here.first_sign_in(LEAVER, invitation)
    second = here.browser()
    again = here.send(
        second,
        here.open(second, f"{LOGIN}?choose=1"),
        LOGIN,
        link=invitation,
        password=f"{PASSWORD} again",
        confirm=f"{PASSWORD} again",
    )
    assert again.status_code != 303, "an invitation link was used twice"
    assert "This link no longer works" in again.text
    key = made_key(here, lee, LEAVER)

    # an allowed press, and a refused one
    draft = company_details(here, clerk, "Clerk's Draft Name", publish=False)
    refused = clerk.post(
        f"{draft}/publish",
        data={"confirm": "yes", "csrf_token": csrf(clerk)},
    )
    assert refused.status_code == 403, refused.status_code
    # for the missing right, not for the form's token
    assert refused.headers["X-Error-Code"] != "csrf_failed"
    assert here.legal_name() == "Made-up Company"

    # somebody of the company who was given nothing
    assert new_user(here, admin, OUTSIDER, "Sam").status_code == 303
    outsider = here.first_sign_in(
        OUTSIDER, here.server("password-link", OUTSIDER).split("#", 1)[1]
    )
    for page in (BRAND, USERS_PAGE, HISTORY, f"{HISTORY}/export"):
        assert outsider.get(page).status_code == 403, page

    # the file: the right is asked again at the download
    assert clerk.get(f"{HISTORY}/export").status_code == 200
    taken = here.press(admin, f"{RIGHTS}/form/take/{role}:audit_history.export")
    assert taken.status_code == 303, "the right was not taken"
    assert clerk.get(f"{HISTORY}/export").status_code == 403

    # the role is revoked: the session that is still open loses the right
    assert clerk.get(BRAND).status_code == 200
    revoked = here.press(admin, f"{HELD}/form/take_role/{clerk_id}:{role}")
    assert revoked.status_code == 303, "the role was not taken away"
    assert clerk.get(BRAND).status_code == 403

    # who did what, and when: the person, the action, on whom
    narrowed = f"{HISTORY}?action=access_admin.grant.add&record_id={clerk_id}"
    rows = re.findall(r"<tr\b.*?</tr>", here.open(admin, narrowed).text, re.DOTALL)
    assert any("Role given" in row and "Ada Admin" in row for row in rows), rows
    from dotmac_kernel.audit import AuditEvent

    given_by_admin = here.read(
        select(AuditEvent.action).where(
            AuditEvent.actor_party_id == me,
            AuditEvent.action == "access_admin.grant.add",
            AuditEvent.entity_id == str(clerk_id),
        )
    )
    assert given_by_admin, "the role given is not kept as the administrator's"

    # recovery, once: a new second step, the old sessions dead, the new one used
    spare = state["recovery"][ADMIN][0]
    client, asked = here.asked_for_the_step(ADMIN)
    recovered = here.send(client, asked, LOGIN, code=spare)
    assert recovered.status_code == 200, recovered.status_code
    shown = re.search(r"<code>([^<]+)</code>", recovered.text)
    assert shown, "no new key for the authenticator"
    secret = html.unescape(shown.group(1)).replace(" ", "")
    step = factor.current_step(datetime.now(UTC))
    done = here.send(client, recovered, LOGIN, code=factor.totp_code(secret, step))
    assert "Recovery codes" in done.text, "the second step was not set up again"
    state["seconds"][ADMIN] = [secret, step]
    state["recovery"][ADMIN] = re.findall(r"<li><code>([^<]+)</code>", done.text)
    assert admin.get(BRAND).status_code in (302, 303), "an old session still works"
    assert client.get(BRAND).status_code == 200
    again, asked = here.asked_for_the_step(ADMIN)
    refused = here.send(again, asked, LOGIN, code=spare)
    assert "That code was not accepted" in refused.text, "a spent code was taken"

    token = here.browser().post(
        "/auth/login",
        json={"email": ADMIN, "password": PASSWORD, "code": here.code(ADMIN)},
    )
    assert token.status_code == 200, token.status_code
    state["token"] = token.json()["access_token"]
    state["spent"] = spare
    state["key"] = key
    state["cookies"] = {
        "admin": dict(client.cookies),
        "clerk": dict(clerk.cookies),
        "lee": dict(lee.cookies),
    }
    state["clerk"] = str(clerk_id)
    state["lee"] = str(lee_id)


def made_key(
    here: Installation,
    client: TestClient,
    email: str,
    right: str = "access_admin.users.read",
) -> str:
    """This person's own API key with this one right, shown once; one that may
    read the users is tried."""
    path = f"{KEYS}/form/make_key"
    page = here.open(client, path)
    boxes = {box.name: box for form in forms_of(page.text) for box in form.boxes}
    (number,) = [
        name.rsplit("-", 1)[1]
        for name, box in boxes.items()
        if name.startswith("pickv-rights-") and box.value == right
    ]
    tick = f"pick-rights-{number}"
    made = here.send(
        client,
        page,
        posts_to(page, path),
        name="Made-up key",
        days="30",
        own_code=here.code(email),
        **{tick: boxes[tick].value},
    )
    assert made.status_code == 200, made.status_code
    shown = re.search(r"data-once><code>([^<]+)</code>", made.text)
    assert shown, "the key was not shown"
    key = html.unescape(shown.group(1))
    if right == "access_admin.users.read":
        used = here.browser().get(API_USERS, headers={"X-Api-Key": key})
        assert used.status_code == 200, used.status_code
    return key


def restarted(here: Installation) -> None:
    """A new process on the same database: what was so stays so."""
    cookies = here.state["cookies"]
    admin = here.browser(cookies["admin"])
    clerk = here.browser(cookies["clerk"])
    lee = here.browser(cookies["lee"])
    key = {"X-Api-Key": here.state["key"]}
    assert here.legal_name() == "Made-up Company"
    assert admin.get(BRAND).status_code == 200
    assert clerk.get(BRAND).status_code == 403
    client, asked = here.asked_for_the_step(ADMIN)
    refused = here.send(client, asked, LOGIN, code=here.state["spent"])
    assert "That code was not accepted" in refused.text, "a spent code was taken"

    # a leaver: the open session and the API key are refused at the next request
    assert lee.get(USERS_PAGE).status_code == 200
    assert here.browser().get(API_USERS, headers=key).status_code == 200
    left = here.press(admin, f"{USERS}/form/leaver_revoke/{here.state['lee']}")
    assert left.status_code == 303, "the leaver's access was not revoked"
    assert lee.get(USERS_PAGE).status_code in (302, 303)
    assert here.browser().get(API_USERS, headers=key).status_code == 401

    # a session that is left open ends when the person is deactivated
    gone = here.press(admin, f"{USERS}/form/deactivate/{here.state['clerk']}")
    assert gone.status_code == 303, "the clerk was not deactivated"
    assert clerk.get(BRAND).status_code in (302, 303)
    client, signed = here.asked_for_the_step(CLERK)
    assert signed.status_code != 303, "a deactivated person signed in"
    assert "Invalid e-mail or password" in signed.text
    assert client.get(BRAND).status_code in (302, 303), "a session was made"


def elsewhere(here: Installation) -> None:
    """Another installation of the same application, a second company: it serves
    its own administrator, and the first one's sessions are nothing there."""
    admin = here.first_sign_in(ADMIN, here.state["link"])
    assert admin.get(BRAND).status_code == 200
    for cookies in here.state["cookies"].values():
        refused = here.browser(cookies).get(BRAND)
        assert refused.status_code in (302, 303), refused.status_code
        assert LOGIN in refused.headers["location"]
    token = {"Authorization": f"Bearer {here.state['token']}"}
    assert here.browser().get("/auth/me", headers=token).status_code == 401
    assert not here.person(CLERK)


def invoicing(here: Installation, link: str) -> None:
    """Billing and customers added: the number series becomes useful, and the
    clerk's customer. The standard Receivables clerk makes the billing account,
    the invoice and the receipt and only reads customers; the administrator adds
    that one right on the role's page, and takes it away again."""
    admin = here.first_sign_in(ADMIN, link)
    pack = "/admin/access/role-pack"
    applied = here.send(
        admin,
        here.open(admin, pack),
        pack,
        pressing="Apply",
        own_code=here.code(ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"

    # the composed module's series, before its first number
    listed = here.open(admin, "/admin/numbering").text
    assert "Customer number" in listed and NO_SERIES not in listed
    series = "customers.account_number"
    for action, values in (
        (
            "format",
            {
                # the parts are joined by the separator, "-"
                "prefix": "CU",
                "separator": "-",
                "min_digits": "4",
                "include_year": "true",
                "year_digits": "4",
                "reset_policy": "yearly",
            },
        ),
        ("advance", {"next_value": "100", "reason": "Goes on from the old list"}),
    ):
        path = f"{SERIES}/form/{action}/{series}"
        done = here.press(admin, path, **values)
        if done.status_code == 200:  # what it comes to is shown before it saves
            done = here.send(admin, done, posts_to(done, path))
        assert done.status_code == 303, (action, done.status_code)

    assert new_user(here, admin, CLERK, "Cleo").status_code == 303
    (clerk_id,) = here.person(CLERK)
    role = here.role("receivables_clerk")
    # with billing here it holds a right held by nobody: a reason is asked
    give = f"{USERS}/form/give_role/{clerk_id}"
    unsaid = here.press(admin, give, own=ADMIN, role=str(role))
    assert unsaid.status_code != 303, "the role was given without a reason"
    assert role not in here.grants(clerk_id)
    given = here.press(
        admin, give, own=ADMIN, role=str(role), reason="Sends the invoices"
    )
    assert given.status_code == 303, "the role was not given"
    clerk = here.first_sign_in(
        CLERK, here.server("password-link", CLERK).split("#", 1)[1]
    )

    # the number series stay the administrator's
    for action in ("format", "advance"):
        path = f"{SERIES}/form/{action}/{series}"
        assert clerk.get(path).status_code == 404, action

    # the role alone: the invoice and the billing account, but no customer
    for code in ("billing.invoice_draft", "billing.account"):
        assert clerk.get(f"/admin/lists/{code}/form/create").status_code == 200, code
    new = f"{CUSTOMERS}/form/create"
    assert new not in here.open(clerk, CUSTOMERS_PAGE).text, "offered without"
    assert clerk.get(new).status_code == 404
    # a complete request: the administrator's form, sent as the clerk
    customer = {
        "kind": "company",
        "category": "business",
        "name": "Made-up Customer Ltd",
    }
    page = here.open(admin, new)
    address, data, files = pressed(
        page.text,
        str(page.url),
        posts_to(page, new),
        {**customer, "name": "Early Ltd"},
    )
    data["csrf_token"] = csrf(clerk)
    refused = clerk.post(address, data=data, files=files or None)
    assert refused.status_code == 404, refused.status_code
    assert "Early Ltd" not in here.open(admin, CUSTOMERS_PAGE).text

    right = f"{role}:customers.manage"
    done = here.press(admin, f"{RIGHTS}/form/give/{right}", own=ADMIN)
    assert done.status_code == 303, "the right was not given"
    assert new in here.open(clerk, CUSTOMERS_PAGE).text, "not offered with it"
    made = here.press(clerk, new, **customer)
    assert made.status_code == 303, "the customer was not made"
    year = datetime.now(UTC).year
    held = here.open(clerk, CUSTOMERS_PAGE).text
    assert f"CU-{year}-0100" in held, "the number is not the series'"

    # a form left open: the right taken away, its press is refused
    open_form = here.open(clerk, new)
    taken = here.press(admin, f"{RIGHTS}/form/take/{right}")
    assert taken.status_code == 303, "the right was not taken"
    late = here.send(
        clerk, open_form, posts_to(open_form, new), **{**customer, "name": "Late Ltd"}
    )
    assert late.status_code == 404, late.status_code
    assert "Late Ltd" not in here.open(clerk, CUSTOMERS_PAGE).text


def second_person_on(here: Installation) -> bool:
    from dotmac_kernel.testing.commands import tenant_session
    from dotmac_settings_admin.service import maker_checker_enabled

    with tenant_session(here.engine, here.organisation()) as db:
        return maker_checker_enabled(db, here.organisation())


def own_change(here: Installation, link: str) -> None:
    """Nobody approves a change they asked for: not with the right to approve,
    not as Super administrator. Somebody else does."""
    from dotmac_settings_admin.workspace import field_token

    admin = here.first_sign_in(ADMIN, link)
    pack = "/admin/access/role-pack"
    applied = here.send(
        admin,
        here.open(admin, pack),
        pack,
        pressing="Apply",
        own_code=here.code(ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"
    box = "v_" + field_token("settings_admin", "maker_checker")

    def set_second_person(client: TestClient, value: str, why: str) -> Any:
        page = here.open(client, SECOND_PERSON)
        return here.send(client, page, SECOND_PERSON, **{box: value, "reason": why})

    on = set_second_person(admin, "on", "Two people from now on")
    assert on.status_code == 303 and second_person_on(here), "not switched on"

    # a clerk who may change settings and may not approve
    assert new_user(here, admin, CLERK, "Cleo").status_code == 303
    (clerk_id,) = here.person(CLERK)
    role = here.role("receivables_clerk")
    given = here.press(
        admin, f"{USERS}/form/give_role/{clerk_id}", own=ADMIN, role=str(role)
    )
    assert given.status_code == 303, "the role was not given"
    for right in ("settings_admin.read", "settings_admin.manage"):
        done = here.press(admin, f"{RIGHTS}/form/give/{role}:{right}", own=ADMIN)
        assert done.status_code == 303, f"{right} was not given"
    clerk = here.first_sign_in(
        CLERK, here.server("password-link", CLERK).split("#", 1)[1]
    )
    asked = set_second_person(clerk, "", "One person is enough")
    assert asked.status_code == 303 and "saved=2" in asked.headers["location"]
    assert second_person_on(here), "a proposal was applied"
    offered = here.open(admin, PROPOSALS)
    leading = {led_to(str(offered.url), f.action) for f in forms_of(offered.text)}
    (approve,) = {
        one
        for one in leading
        if one.startswith(f"{PROPOSALS}/") and one.endswith("/approve")
    }

    def own_press_refused() -> None:
        said = here.send(
            clerk, here.open(clerk, PROPOSALS), approve, reason="It is right"
        )
        assert said.status_code != 303, "a person approved their own change"
        assert "A proposal must be approved by a different person." in said.text
        assert second_person_on(here), "the refused change was applied"

    # with the right to approve
    done = here.press(
        admin, f"{RIGHTS}/form/give/{role}:settings_admin.approve", own=ADMIN
    )
    assert done.status_code == 303, "the right to approve was not given"
    own_press_refused()

    # and as Super administrator: the rule is the same for everybody
    super_role = here.role("super_administrator")
    named = here.press(
        admin,
        f"{USERS}/form/give_role/{clerk_id}",
        own=ADMIN,
        role=str(super_role),
        reason="Made up",
    )
    assert named.status_code == 303, "the Super administrator was not named"
    assert super_role in here.grants(clerk_id)
    own_press_refused()

    # somebody else approves the same proposal
    approved = here.send(admin, here.open(admin, PROPOSALS), approve, reason="Agreed")
    assert approved.status_code == 303, "another person was refused"
    assert not second_person_on(here)


def posts_to(page: Any, path: str) -> str:
    """Where the page's form for ``path`` posts, with its one-time key."""
    found = {
        led_to(str(page.url), form.action)
        for form in forms_of(page.text)
        if form.method == "post" and form.action.split("?")[0].endswith(path)
    }
    assert len(found) == 1, (path, sorted(found))
    return found.pop()


def csrf(client: TestClient) -> str:
    return next(v for k, v in client.cookies.items() if k.endswith("csrf_token"))


def main(phase: str, path: str) -> None:
    file = Path(path)
    state = (
        json.loads(file.read_text())
        if file.exists()
        else {"seconds": {}, "recovery": {}}
    )
    if phase == "make":
        state["link"] = first_administrator()
    elif phase == "make_invoicing":
        state["link"] = first_administrator("tests.scenarios.staff_invoicing:assembly")
    else:
        app = None
        if phase == "invoicing":
            from tests.scenarios import staff_invoicing

            app = staff_invoicing.main()
        here = Installation(state, app)
        walk = {"restarted": restarted, "elsewhere": elsewhere}.get(phase)
        try:
            if phase == "invoicing":
                invoicing(here, state["link"])
            elif phase == "own_change":
                own_change(here, state["link"])
            elif walk is None:
                road(here, state["link"])
            else:
                walk(here)
        finally:
            here.running.__exit__(None, None, None)
        if walk is not None:
            return
    file.write_text(json.dumps(state))


if __name__ == "__main__":
    main(*sys.argv[1:])
