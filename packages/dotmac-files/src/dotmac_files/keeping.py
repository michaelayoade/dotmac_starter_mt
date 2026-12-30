"""The page "Keeping times of files": how long each kind of file that no record
uses is kept. Every time starts at 0, which is always. The clean-up job does the
removing, only where "delete the bytes" is on too, and never what a legal hold
covers or the recycle bin has."""

from __future__ import annotations

from dotmac_kernel.keeping_times import times_list
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_files.uses import keeping_specs

TIMES_LIST, TIMES_COLUMNS = times_list(
    "files.keeping_times",
    LocalizedText("files.times.title", "Keeping times of files"),
    "file_keeping_times",
    keeping_specs,
)

__all__ = ["TIMES_COLUMNS", "TIMES_LIST"]
