"""Where who sees a parent cannot be established, nothing is shown (D-306)."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.dataset_query import asc, field, query_dataset
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    forget,
    kind,
    link,
    none,
)
from sqlalchemy.orm import Mapped


def _kind(code: str, **more: object):
    more.setdefault("sees", EVERYONE_WITH_THE_RIGHT)
    return kind(
        code,
        code,
        read=f"demo.{code}.read",
        change=f"demo.{code}.change",
        lifecycle=none("made up"),
        **more,  # type: ignore[arg-type]
    )


def test_a_parent_no_data_lists_shows_no_row(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Folder(Record):
        __tablename__ = "closed_folders"
        __kind__ = _kind("closed_folder")
        name: Mapped[str]

    class Paper(Record):
        __tablename__ = "closed_papers"
        __kind__ = _kind("closed_paper", sees=THROUGH_PARENT, parent="folder")
        folder: Mapped[UUID] = link("closed_folder", "Folder")

    try:
        papers = query_dataset(
            code="demo.closed_paper",
            label="Papers",
            permission="demo.closed_paper.read",
            model=Paper,
            organisation=Paper.tenant_id,
            key="id",
            every_reader_sees_all=True,
            fields=(field("id", Paper.id, "Id"),),
            order=(asc("id"),),
        )
        # The folder's data is installed nowhere.
        install_contributions(ContributionRegistry([]))
        asked = DatasetQuery(
            Viewer(uuid4(), lambda code: True, STAFF), ("id",), {}, None, 10
        )
        with caplog.at_level(logging.WARNING):
            found = papers.reader.filtered_query(TenantScope(uuid4()), asked)
        assert "false" in str(found).lower()
        assert "nothing establishes" in caplog.text
    finally:
        forget(Paper)
        forget(Folder)
