"""Finding tickets that are probably the same request.

Scores the tenant's open tickets (open or waiting) against what someone is about
to write, with the weights and thresholds from the tenant's settings. Ported
from the scoring of Sub's support tickets, with its customer, account, lead and
base-station fields generalised to link kinds and its ticket type to the
category (location comes from the address, not from a field).
Reads only; writes nothing and tells no one.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_ticketing import categories, links
from dotmac_ticketing.contracts import (
    DuplicateMatch,
    DuplicateProbe,
    LinkRef,
    TicketSettings,
)
from dotmac_ticketing.lifecycle import LifecycleClass, Status
from dotmac_ticketing.models import TenantTicket, TicketLinkRow
from dotmac_ticketing.ports import TicketingPorts
from dotmac_ticketing.settings import read_settings

_WORKING = tuple(
    s.value
    for s in Status
    if s.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING)
)


def _words(value: str | None) -> str:
    text = re.sub(r"[^a-z0-9\s]+", " ", (value or "").lower())
    return re.sub(r"\s+", " ", text).strip()


def similarity(left: str | None, right: str | None) -> float:
    """The larger of the shared-word share and the character-sequence ratio."""
    a, b = _words(left), _words(right)
    if not a or not b:
        return 0.0
    ta, tb = set(a.split()), set(b.split())
    return max(len(ta & tb) / max(len(ta | tb), 1), SequenceMatcher(None, a, b).ratio())


def _key(link: LinkRef) -> tuple[str, str]:
    value = str(link.ref_id) if link.ref_id is not None else _words(link.ref_text)
    return link.kind, value


def find_duplicates(
    db: Session,
    *,
    scope: TenantScope,
    probe: DuplicateProbe,
    ports: TicketingPorts | None = None,
    settings: TicketSettings | None = None,
) -> tuple[DuplicateMatch, ...]:
    cfg = settings or read_settings(db, scope=scope)
    w = cfg.duplicate_weights
    weight_of = dict(w.links)
    tenant = scope.tenant_id
    title, text = probe.title or "", probe.description or ""
    if not probe.links and not probe.category_code and not (title or text):
        return ()
    probe_keys = {_key(x) for x in probe.links}
    probe_kinds: dict[str, set[str]] = {}
    for kind, value in probe_keys:
        probe_kinds.setdefault(kind, set()).add(value)

    base = select(TenantTicket).where(
        TenantTicket.tenant_id == tenant, TenantTicket.status.in_(_WORKING)
    )
    if probe.exclude_ticket_id is not None:
        base = base.where(TenantTicket.id != probe.exclude_ticket_id)
    pool: dict[UUID, TenantTicket] = {}
    shared = [x for x in probe.links if x.ref_id is not None or x.ref_text]
    if shared:
        clauses = [
            (TicketLinkRow.kind == x.kind)
            & (
                TicketLinkRow.ref_id == x.ref_id
                if x.ref_id is not None
                else TicketLinkRow.ref_text == x.ref_text
            )
            for x in shared
        ]
        sharing = (
            select(TicketLinkRow.ticket_id)
            .where(TicketLinkRow.tenant_id == tenant, or_(*clauses))
            .scalar_subquery()
        )
        for t in db.scalars(
            base.where(TenantTicket.id.in_(sharing))
            .order_by(TenantTicket.created_at.desc())
            .limit(cfg.duplicate_candidates)
        ):
            pool[t.id] = t
    # The application's own links cannot be searched from here, so the latest
    # open tickets are always looked at too (and scored on all their links).
    for t in db.scalars(
        base.order_by(TenantTicket.created_at.desc()).limit(cfg.duplicate_candidates)
    ):
        pool.setdefault(t.id, t)
    if not pool:
        return ()
    held = links.links_of(db, scope=scope, ticket_ids=list(pool), ports=ports)
    codes = categories.codes_of(db, scope, [t.category_id for t in pool.values()])
    incoming_tags = {x.strip().lower() for x in probe.tags if x and x.strip()}
    want_code = (probe.category_code or "").strip().lower()

    scored: list[tuple[int, list[str], TenantTicket]] = []
    for ticket in pool.values():
        reasons: list[str] = []
        score = 0
        have: dict[str, set[str]] = {}
        for ref in held.get(ticket.id, ()):
            kind, value = _key(ref)
            have.setdefault(kind, set()).add(value)
        ruled_out = False
        matched_kinds: list[str] = []
        for kind, values in probe_kinds.items():
            theirs = have.get(kind)
            if kind in w.exclusive and theirs:
                if not values & theirs:
                    ruled_out = True
                    break
            if theirs and values & theirs:
                matched_kinds.append(kind)
        if ruled_out:
            continue
        title_sim = similarity(title, ticket.title)
        text_sim = similarity(text, ticket.description)
        for kind in matched_kinds:
            if kind in w.similar_required and title_sim < 0.40 and text_sim < 0.40:
                ruled_out = True
                break
            score += weight_of.get(kind, 0)
            reasons.append(f"same {kind}")
        if ruled_out:
            continue
        if title_sim >= 0.75:
            score += w.title_exact
            reasons.append("very similar title")
        elif title_sim >= 0.40:
            score += w.title_similar
            reasons.append("similar title")
        if text_sim >= 0.70:
            score += w.text_exact
            reasons.append("very similar description")
        elif text_sim >= 0.40:
            score += w.text_similar
            reasons.append("similar description")
        same_category = bool(want_code) and codes.get(ticket.category_id) == want_code  # type: ignore[arg-type]
        if same_category:
            score += w.category
            reasons.append("same category")
        theirs_tags = {
            str(x).strip().lower() for x in ticket.tags or [] if str(x).strip()
        }
        overlap = incoming_tags & theirs_tags
        if overlap:
            score += min(w.shared_tag_max, w.shared_tag * len(overlap))
            reasons.append("matching tags")
        score += w.active
        reasons.append("ticket is still active")
        weighted_match = [k for k in matched_kinds if weight_of.get(k, 0) > 0]
        if weighted_match and score < cfg.duplicate_warn:
            score = cfg.duplicate_warn
            reasons.append(f"same {weighted_match[0]} already has an active ticket")
        if not have:  # no links at all: only a strong issue match counts
            strong = (
                (same_category and (title_sim >= 0.40 or text_sim >= 0.40))
                or title_sim >= 0.75
                or text_sim >= 0.70
            )
            if not strong:
                continue
            score = max(score, cfg.duplicate_warn)
            reasons.append("unlinked active ticket has a similar issue")
        if score < cfg.duplicate_warn:
            continue
        scored.append((score, reasons, ticket))
    scored.sort(key=lambda x: (x[0], x[2].created_at), reverse=True)
    return tuple(
        DuplicateMatch(
            ticket_id=ticket.id,
            score=min(score, 100),
            reasons=tuple(reasons),
            likely=score >= cfg.duplicate_likely,
        )
        for score, reasons, ticket in scored[: cfg.duplicate_shown]
    )
