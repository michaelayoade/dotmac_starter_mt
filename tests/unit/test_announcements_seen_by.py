"""D-1857: the reader takes who reads an announcement. Built, never sent;
written, not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_kernel.dataset_query import _check_sql
from dotmac_learning.announcements import seen_by


def test_who_reads_it_asks_no_star() -> None:
    _check_sql("learning.announcements", "a condition", seen_by(uuid4()))
