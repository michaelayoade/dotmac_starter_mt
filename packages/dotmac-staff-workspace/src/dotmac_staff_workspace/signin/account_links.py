"""A one-time link, made and handed to the messages road in one transaction.

The message is queued with `create_dispatch`; the app's relay and integrator
send it. The link's value is in the address fragment, so no web server logs it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel import given_up, one_time_links
from dotmac_kernel.config import settings
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.security import hash_token
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import Request
from sqlalchemy.orm import Session

CATEGORY = "account.access"

SUBJECTS = {
    one_time_links.INVITATION: LocalizedText(
        "staff_auth.mail.invitation", "Your account: choose a password"
    ),
    one_time_links.PASSWORD_RESET: LocalizedText(
        "staff_auth.mail.password_reset", "Choose a new password"
    ),
}


#: For the given-up list: what makes a new one (the button is on the page of
#: the person, under Access).
given_up.new_link_by(
    "staff_workspace:account_link",
    LocalizedText(
        "staff_workspace.given_up.again.account_link",
        "No: send a new link from the person's page under Access",
    ),
)


def login_url(request: Request, login_path: str) -> str:
    """The sign-in page's full address on the organisation's own host (the host
    that resolved the organisation); https wherever it is production."""
    url = str(request.base_url).rstrip("/") + login_path
    if settings.is_production and url.startswith("http://"):
        url = "https://" + url.removeprefix("http://")
    return url


def send(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    address: str,
    purpose: str,
    sign_in_url: str,
    requested_by: UUID | None,
) -> None:
    link = one_time_links.issue(
        db,
        tenant_id=tenant_id,
        party_id=party_id,
        purpose=purpose,
        requested_by=requested_by,
    )
    subject = SUBJECTS[purpose].default
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=f"account-link:{hash_token(link)[:32]}",
        on_conflict="return_existing",
        channel="email",
        category=CATEGORY,
        address=address,
        subject=subject,
        text=f"{subject}\n\n{sign_in_url}?choose=1#{{secret}}\n",
        secret=link,
        template_provenance="staff_workspace:account_link",
        # sealed; replaced by "link sent" once finished (D-313)
        secret_until=datetime.now(UTC)
        + one_time_links.lifetime(db, tenant_id, purpose),
    )
