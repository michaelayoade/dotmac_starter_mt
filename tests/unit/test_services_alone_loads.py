"""Services by itself: its keys point into customers' tables, so loading it
declares them."""

from __future__ import annotations

import subprocess
import sys
import textwrap


def test_its_tables_and_mappers_set_up_with_nothing_loaded_before() -> None:
    # in a process of its own: here customers is imported already
    code = textwrap.dedent(
        """
        import dotmac_services.models
        from dotmac_kernel.models import Base
        from sqlalchemy.orm import configure_mappers

        configure_mappers()
        for table in list(Base.metadata.tables.values()):
            for key in table.foreign_keys:
                key.column
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603
