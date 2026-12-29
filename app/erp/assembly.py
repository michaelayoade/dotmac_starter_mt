"""The assembly of ``app.erp.application``, as servers and checks load it."""

from __future__ import annotations

from app.erp.application import APPLICATION
from app.frame.composition import assembly_of

assembly = assembly_of(APPLICATION)

__all__ = ["assembly"]
