"""The assembly of ``app.staff.application``, as servers and checks load it."""

from __future__ import annotations

from app.frame.composition import assembly_of
from app.staff.application import APPLICATION

assembly = assembly_of(APPLICATION)

__all__ = ["assembly"]
