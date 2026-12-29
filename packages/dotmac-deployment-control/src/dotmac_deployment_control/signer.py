"""The one program that signs orders. It runs apart, as ``signer``: only it can
read the signing folder that opens the order key.

The web app stores an approved order with who approved it and when. The signer
checks that approval again and signs; the web app hands the server what was
signed. The key is made here, once, and never shown.

What the check cannot do: whoever can write the database can write an approval
that passes it. The limit of orders an hour, set where the signer is started,
bounds that.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Final

from dotmac_kernel import app_keys
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.settings_resolver import resolve, upsert_by_key
from dotmac_kernel.signing_key import SealedSigningKey, approver_problem
from sqlalchemy.orm import Session

from dotmac_deployment_control import service, settings
from dotmac_deployment_control.agent import ORDER_DOMAIN
from dotmac_deployment_control.host import Releases
from dotmac_deployment_control.ports import SECOND_STEP_ACTIONS

_LOG = logging.getLogger("dotmac.deployment_signer")
ORDER_KEY: Final = SealedSigningKey(
    "deployment.order_key", settings.ORDER_KEY, settings.ORDER_PUBLIC_KEY
)


def ensure_order_key(db: Session) -> bool:
    return ORDER_KEY.ensure(db)


def refusal(
    db: Session, order: service.ApprovedOrder, releases: Releases
) -> str | None:
    """Why this approval is not one, or None."""
    if problem := approver_problem(db, order.ordered_by):
        return problem
    if (
        order.second_person
        and order.order.operation in SECOND_STEP_ACTIONS
        and order.requested_by in (None, order.ordered_by)
    ):
        return "it needs a second person"
    image = order.order.image
    if image and image not in {row.image for row in releases.listed(db)}:
        return "its version is not listed"
    return None


def sign_waiting(db: Session, releases: Releases, *, per_hour: int) -> int:
    """Sign what is approved and unsigned; returns how many were signed."""
    waiting = service.unsigned_orders(db)
    if not waiting:
        return 0
    key = ORDER_KEY.load(db)
    left = per_hour - service.signed_since(db, datetime.now(UTC) - timedelta(hours=1))
    signed = 0
    for found in waiting:
        why = refusal(db, found, releases)
        if why is not None:
            service.refuse_unsigned(db, found.id, why)
            continue
        if signed >= left:
            _LOG.error("more than %d orders in an hour: the rest wait", per_hour)
            break
        payload = json.dumps(found.order.as_mapping()).encode()
        service.record_signature(
            db,
            found.id,
            base64.b64encode(payload).decode(),
            base64.b64encode(key.sign(ORDER_DOMAIN + payload)).decode(),
        )
        signed += 1
    return signed


def tell_signed(db: Session, tell: Callable[[service.SignedSummary], None]) -> None:
    """Tell operators about what was signed in the last day. `tell` sends each
    order once however often it is called, so a failed one goes next time."""
    for summary in service.signed_summaries(db, datetime.now(UTC) - timedelta(days=1)):
        tell(summary)


def leave_sign(db: Session) -> None:
    """At most once a minute: the health page reads how old it is."""
    now = datetime.now(UTC)
    seen = resolve(db, settings.SIGNER_SEEN, tenant_id=None)
    if seen and now - datetime.fromisoformat(seen) < timedelta(minutes=1):
        return
    upsert_by_key(
        db,
        settings.SIGNER_SEEN.domain,
        settings.SIGNER_SEEN.key,
        now.isoformat(),
        tenant_id=None,
    )


def run(
    releases: Releases,
    *,
    tell: Callable[[service.SignedSummary], None],
    per_hour: int,
    every_seconds: int,
    once: bool = False,
    also: Callable[[], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """The signer process. The app's registries are installed by the caller."""
    runtime = resolve_database_runtime()
    with runtime.platform_session() as db:
        app_keys.start_check("signer", db, required=True)
        if ensure_order_key(db):
            _LOG.warning("made the order key")
    while True:
        try:
            with runtime.platform_session() as db:
                leave_sign(db)
                sign_waiting(db, releases, per_hour=per_hour)
            if also is not None:
                also()
            # After the signing is saved: telling never undoes it.
            with runtime.platform_session() as db:
                tell_signed(db, tell)
        except Exception:
            _LOG.exception("could not sign")
            if once:
                raise
        if once:
            return
        sleep(every_seconds)


__all__ = ["ensure_order_key", "refusal", "run", "sign_waiting"]
