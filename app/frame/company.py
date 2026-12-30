"""The company block, for an application that needs its people and places. Not in
``blocks``: an application without it, as Books, doesn't load its packages."""

from __future__ import annotations

from typing import Final

import dotmac_numbering.manifest
import dotmac_party.manifest
from dotmac_kernel.calendar_web import calendar_module
from dotmac_kernel.places_web import places_modules

from app.frame.application import Block

COMPANY: Final = Block(
    "company",
    modules=(
        dotmac_party.manifest.module,
        dotmac_numbering.manifest.module,
        # the screens of the kernel's own tables
        *places_modules(),
        calendar_module(),
    ),
)

__all__ = ["COMPANY"]
