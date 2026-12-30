"""What Dotmac Books holds: a business keeps its own books, without any other
application, connection or mail server.

After a change of the list: ``python -m app.frame.migrations app.books``.
First start, on the server: as the ERP's (``app.erp.application``), with
``--assembly app.books.assembly:assembly``. The first administrator is the owner.
"""

from __future__ import annotations

from typing import Final

from dotmac_accounting.manifest import module as accounting
from dotmac_numbering.manifest import module as numbering

from app.frame.application import Application, Block
from app.frame.blocks import BASE

LEDGER: Final = Block(
    "the books",
    modules=(
        # Accounting asks for it: every journal has a number
        numbering,
        # the form with the cashbook takes this line once it is there
        accounting,
    ),
    roles=("accountant", "head_of_finance"),
)

APPLICATION: Final = Application(
    package="app.books",
    name="dotmac_books",
    title="Dotmac Books",
    blocks=(BASE, LEDGER),
    backup_line="books-primary-c90cc24c",
)

__all__ = ["APPLICATION"]
