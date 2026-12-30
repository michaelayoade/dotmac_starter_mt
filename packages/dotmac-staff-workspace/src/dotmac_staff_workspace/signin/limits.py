"""The per-account attempt limit, one count for every way of signing in.

The sign-in page and `POST /auth/login` both ask here, with the same keys, so
changing from one to the other gives no extra attempts. Counted before the
account is looked up and whether or not it exists, so no answer says whether it
does.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from dotmac_kernel import known_browser
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    account_attempt_succeeded,
    account_attempt_wait,
    account_wide_over_limit,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.signin_limits import account_numbers
from fastapi import Request
from sqlalchemy.orm import Session

from dotmac_staff_workspace.signin import service


class Verdict(StrEnum):
    GO_ON = "go_on"
    #: This account from this address: try again after `wait` seconds.
    WAIT = "wait"
    #: A stranger over the account's budget from all addresses: answer exactly as
    #: for a wrong password, so the limit is not visible.
    REFUSE = "refuse"
    #: The attempt cannot be counted, so it may not be made.
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class Attempt:
    verdict: Verdict
    #: The account as counted (what a known-browser cookie is issued for).
    account: str
    wait: int = 0


def count_attempt(
    request: Request, db: Session, tenant: Tenant, username: str
) -> Attempt:
    """Count one sign-in attempt and say what may happen next."""
    account = normalize_email(username)[:320]
    scope = str(tenant.id)
    try:
        tries, seconds = account_numbers(db, tenant.id)
        wait = account_attempt_wait(request, account, tries=tries, seconds=seconds)
        if wait:
            return Attempt(Verdict.WAIT, account, wait)
        if account_wide_over_limit(
            request, known_browser.account_name(scope, account)
        ) and not known_browser.admitted_over_the_wide_limit(
            request,
            scope=scope,
            account=account,
            stamp=service.browser_stamp(db, tenant, username),
        ):
            return Attempt(Verdict.REFUSE, account)
    except AccountAttemptUnavailable:
        return Attempt(Verdict.UNAVAILABLE, account)
    return Attempt(Verdict.GO_ON, account)


def passed(request: Request, attempt: Attempt) -> None:
    """The password was right."""
    account_attempt_succeeded(request, attempt.account)


__all__ = ["Attempt", "Verdict", "count_attempt", "passed"]
