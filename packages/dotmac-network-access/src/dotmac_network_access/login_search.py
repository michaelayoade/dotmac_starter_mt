"""Which services a login belongs to: what a search that starts with a login
asks here. Reading only."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_access.models import AccessLogin

#: A shorter part of a login would list half the network.
SHORTEST = 3


def services_by_login(
    db: Session, tenant_id: UUID, words: str, limit: int
) -> dict[UUID, str]:
    """The services whose login starts with ``words``, each with the login;
    nothing for fewer than ``SHORTEST`` letters, at most ``limit`` logins read.

    Asks no right: the caller asks ``READ`` before it calls this
    (``dotmac_customers.found_by.found`` does, for the customer search)."""
    if len(words) < SHORTEST:
        return {}
    logins: dict[UUID, str] = {}
    for service_ref, name in db.execute(
        select(AccessLogin.service_ref, AccessLogin.username)
        .where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.username.istartswith(words, autoescape=True),
        )
        .order_by(AccessLogin.username)
        .limit(limit)
    ):
        try:
            logins[UUID(service_ref)] = name
        except ValueError:
            continue
    return logins
