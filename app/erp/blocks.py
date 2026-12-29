"""What the ERP holds, block by block. This is the one place a block is added.

A block is one entry of ``BLOCKS``: its modules, each in the form this
application wants, and the roles of the rights pack that work with it. The rest
follows from the modules: their version folders (``migrations``), the company's
own tables (``assembly``), and the links that start by themselves when both of
their modules are listed (never listed here).

After a change: ``python -m app.erp.migrations`` writes ``alembic.ini`` again.
The application does not load with an ini that names other folders than this.

A module leaves the list only after ``python -m dotmac_kernel.removal`` ran with
the version that still has it; otherwise the upgrade and the start refuse.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from dotmac_kernel.modules import ModuleManifest
from dotmac_people.manifest import module as people
from dotmac_people.party_people import module as people_party
from dotmac_people.people_leaver import module as staff_people
from dotmac_template_studio.manifest import module as template_studio


@dataclass(frozen=True, slots=True)
class Block:
    """What one milestone brings."""

    name: str
    modules: tuple[ModuleManifest, ...]
    #: Codes of the standard rights pack. Nobody is given one here: an
    #: administrator does that on the page Rights pack.
    roles: tuple[str, ...] = ()


#: What every milestone needs comes first: the staff application's own list
#: (``app.staff.assembly``), added by ``app.erp.assembly``.
BLOCKS: Final[tuple[Block, ...]] = (
    Block(
        "company and staff",
        # Template Studio makes the notices: without it none is made.
        modules=(people, people_party, staff_people, template_studio),
        roles=("staff", "admin", "auditor", "hr_officer", "hr_manager", "team_lead"),
    ),
)


def added(blocks: Iterable[Block] = BLOCKS) -> tuple[ModuleManifest, ...]:
    """The modules of ``blocks``, in their order."""
    return tuple(module for block in blocks for module in block.modules)


__all__ = ["BLOCKS", "Block", "added"]
