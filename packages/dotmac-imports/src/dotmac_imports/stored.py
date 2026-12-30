"""Reading stored rows again, in one place.

A reload replaces what the session holds with what is stored. The Kernel's
sessions write nothing by themselves, so a change still waiting would be lost,
also one of a caller's own: a kind may call the engine from its check while a
run is being saved. Every reload therefore writes the waiting changes first.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Executable
from sqlalchemy.engine import Result
from sqlalchemy.orm import Session


def read_again(db: Session, statement: Executable) -> Result[Any]:
    """`statement`, whose rows replace those the session holds."""
    db.flush()
    return db.execute(statement, execution_options={"populate_existing": True})


def reload(db: Session, instance: object, **options: Any) -> None:
    """`Session.refresh`, after writing what is waiting."""
    db.flush()
    db.refresh(instance, **options)


__all__ = ["read_again", "reload"]
