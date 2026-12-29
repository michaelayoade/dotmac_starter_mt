#!/usr/bin/env python
# script-kind: one-time ends=2027-03-31 owner=starter-platform
"""Move stored ``ui_branding`` settings into brand profiles.

The reference app composes `dotmac-brand-profiles` as its brand source, so the
kernel no longer reads the ``ui_branding`` setting. This step carries each
tenant's stored name, tagline and colours into its brand profile.

Usage (database URLs come from the environment, as for the app):
    python scripts/move_ui_branding_to_brand_profiles.py
    python scripts/move_ui_branding_to_brand_profiles.py --apply --person NAME

Without ``--apply`` nothing is written. Every tenant is planned before any is
written, and one refusal stops the whole run (exit 2): a value that cannot be
carried (``logo_url``, a platform-wide value, a tenant whose brand profile
already says something else) needs a person to settle it on the brand page and
remove it from the stored setting. The stored setting is never changed here, so
retiring the profile and re-composing the old source brings the old look back.
Values are not printed; only tenant ids and key names are.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotmac_brand_profiles.pages import (
    PRIMARY_PROFILE_CODE,
    TENANT_LEVEL,
    current_state,
)
from dotmac_brand_profiles.service import (
    ProfileFields,
    UpsertTenantProfileCommand,
    upsert_tenant_profile,
)
from dotmac_kernel.settings_models import DomainSetting, SettingDomain
from sqlalchemy import select
from sqlalchemy.orm import Session

#: Stored key -> brand profile field. `logo_url` has no equivalent (a profile
#: holds an uploaded file). Any other key never reached a page before either.
CARRIED = {
    "name": "display_name",
    "tagline": "tagline",
    "primary_color": "primary_hex",
    "accent_color": "accent_hex",
}
UNCARRIABLE = ("logo_url",)
_HEX = frozenset("0123456789abcdefABCDEF")


@dataclass(frozen=True)
class Move:
    tenant_id: UUID | None
    fields: Mapping[str, str] = field(default_factory=dict)
    refusal: str | None = None
    done: bool = False


def _wanted(value: object) -> dict[str, str]:
    """What the kernel used to render from a stored value, and nothing else."""
    if not isinstance(value, dict):
        return {}
    wanted: dict[str, str] = {}
    for key in (*CARRIED, *UNCARRIABLE):
        raw = value.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = raw.strip()
        if key.endswith("_color") and not (
            len(text) == 7 and text[0] == "#" and set(text[1:]) <= _HEX
        ):
            continue  # an unreadable colour was never rendered
        wanted[CARRIED.get(key, key)] = text
    return wanted


def stored_values(db: Session, tenant_id: UUID | None) -> list[object]:
    """The active stored ``ui_branding`` rows of one scope (None: platform)."""
    owner = (
        DomainSetting.tenant_id.is_(None)
        if tenant_id is None
        else DomainSetting.tenant_id == tenant_id
    )
    return list(
        db.scalars(
            select(DomainSetting.value_json).where(
                owner,
                DomainSetting.domain == SettingDomain.branding.value,
                DomainSetting.key == "ui_branding",
                DomainSetting.is_active.is_(True),
            )
        )
    )


def plan(db: Session, tenant_id: UUID | None, *, default_name: str) -> Move | None:
    """What this scope needs; None when nothing stored would be lost."""
    rows = stored_values(db, tenant_id)
    if not rows:
        return None
    if len(rows) > 1:
        return Move(tenant_id, refusal="more than one stored ui_branding row")
    wanted = _wanted(rows[0])
    if not wanted:
        return None
    if tenant_id is None:
        return Move(
            None,
            refusal="platform-wide values are set ("
            + ", ".join(sorted(wanted))
            + "); set them as the product or platform brand",
        )
    lost = [key for key in UNCARRIABLE if key in wanted]
    if lost:
        return Move(
            tenant_id,
            refusal=f"{', '.join(lost)} cannot be carried: upload the picture on "
            "the brand page, then remove the key from the stored setting",
        )
    if len(wanted.get("display_name", "")) > 160:
        return Move(tenant_id, refusal="name is longer than 160 characters")
    if len(wanted.get("tagline", "")) > 255:
        return Move(tenant_id, refusal="tagline is longer than 255 characters")
    state = current_state(db, tenant_id)
    if state.profile_id is None:
        return Move(tenant_id, {"display_name": default_name, **wanted})
    differs = sorted(
        key
        for key, value in wanted.items()
        if str(state.values.get(key) or "").casefold() != value.casefold()
    )
    if differs or state.status != "active":
        return Move(
            tenant_id,
            refusal="a brand profile already exists and "
            + (f"differs in {', '.join(differs)}" if differs else "is not active"),
        )
    return Move(tenant_id, wanted, done=True)


def apply(db: Session, move: Move, *, person: str) -> None:
    """Create the tenant's brand profile from a planned move; flushes only."""
    if move.tenant_id is None or move.refusal or move.done:
        raise ValueError("only a planned, unrefused move can be applied")
    upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=f"ui-branding-move:{move.tenant_id}",
            tenant_id=move.tenant_id,
            scope_type=TENANT_LEVEL,
            profile_code=PRIMARY_PROFILE_CODE,
            fields=ProfileFields(**move.fields),
            saved_by=person,
            activate_on_create=True,
            reason="carried over from the stored ui_branding setting",
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write the profiles")
    parser.add_argument("--person", default="", help="who is making this change")
    args = parser.parse_args(argv)
    if args.apply and not args.person.strip():
        parser.error("--apply needs --person")

    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    from app.assembly import assembly

    default_name = assembly.branding.defaults().display_name
    runtime = resolve_database_runtime()
    moves: list[Move] = []
    with runtime.platform_session() as db:
        tenant_ids = list(db.scalars(select(Tenant.id).order_by(Tenant.id)))
        platform = plan(db, None, default_name=default_name)
    if platform is not None:
        moves.append(platform)
    for tenant_id in tenant_ids:
        with runtime.tenant_session(tenant_id) as db:
            move = plan(db, tenant_id, default_name=default_name)
        if move is not None:
            moves.append(move)

    for move in moves:
        scope = move.tenant_id or "platform"
        if move.refusal:
            print(f"REFUSED {scope}: {move.refusal}")
        elif move.done:
            print(f"already moved {scope}")
        else:
            print(f"to move {scope}: {', '.join(sorted(move.fields))}")
    if any(move.refusal for move in moves):
        print("nothing was written")
        return 2
    pending = [move for move in moves if not move.done]
    if not args.apply:
        print(f"dry run: {len(pending)} to move; nothing was written")
        return 0
    for move in pending:
        with runtime.tenant_session(move.tenant_id) as db:
            apply(db, move, person=args.person.strip())
    print(f"moved {len(pending)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
