"""Which measures a goal may follow: those of the modules that are loaded
(``dotmac_kernel.measures``, contributed to ``reporting.measures``). A goal
keeps the code of its measure and nothing of its meaning.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.measures import Measure, measures
from dotmac_kernel.role_rights import held_codes
from sqlalchemy.orm import Session


def staff_measures() -> dict[str, Measure]:
    return {m.code: m for m in measures() if m.person}


def _for_others(can: Callable[[str], bool]) -> dict[str, Measure]:
    """Those the maker may read for other people: a goal writes the figure where
    its maker and leader see it, so it never gives more than the figure pages."""
    data = {d.code: d for d in installed_datasets()}
    return {
        code: m
        for code, m in staff_measures().items()
        if (held := data.get(m.dataset)) is not None
        and held.sees_all is not None
        and can(held.permission)
        and can(held.sees_all)
    }


def choices(ctx: Any) -> list[tuple[str, str]]:
    return [(code, str(m.label)) for code, m in sorted(_for_others(ctx.can).items())]


def may_follow(ctx: Any, code: str) -> bool:
    return code in _for_others(ctx.can)


def person_may_follow(db: Session, tenant_id: UUID, person: UUID, code: str) -> bool:
    """`may_follow` where only the person is known: inside a command's rule."""
    held = held_codes(db, tenant_id, person)
    return code in _for_others(held.__contains__)


def comes_by_itself(code: str) -> bool:
    return code in staff_measures()


__all__ = ["choices", "comes_by_itself", "may_follow", "staff_measures"]
