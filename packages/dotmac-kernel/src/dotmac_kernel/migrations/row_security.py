"""A migration step that reads or moves every organisation's rows at once.

Row security is forced on tenant tables: run by a role that doesn't pass it, such
a step finds nothing and says nothing. Call `require_every_organisation` before
it; it stops the upgrade in words instead.
"""

from __future__ import annotations

import re
from typing import Final

from alembic import op

_STEP: Final = re.compile(r"[a-z0-9_ ]+")


def role_check(step: str) -> str:
    """The check as a statement inside a PL/pgSQL block; it works offline too."""
    if not _STEP.fullmatch(step):
        raise ValueError("a migration step is named in plain words")
    return f"""
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user
                 AND (rolsuper OR rolbypassrls)) THEN
    RAISE EXCEPTION '{step}: this role does not see every organisation';
  END IF;
"""  # noqa: S608


def require_every_organisation(step: str) -> None:
    op.execute(f"DO $sees$\nBEGIN{role_check(step)}END\n$sees$")


__all__ = ["require_every_organisation", "role_check"]
