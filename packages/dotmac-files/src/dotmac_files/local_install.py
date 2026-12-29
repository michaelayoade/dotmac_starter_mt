"""Files kept in one directory of the application's own machine, said in one call.

Nothing is installed by itself: an application that keeps its files elsewhere
calls `install_storage` with its own provider instead.
"""

from __future__ import annotations

from pathlib import Path

from dotmac_files import cleanup
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_files.restored import name_restored_copy


def install_local_storage(directory: str, *, restored_copy: str = "") -> None:
    """Keep the files in ``directory``. ``restored_copy``: where a restored copy
    of it is mounted, only while files are being put back from it.

    The same directory said again (two applications read in one process) does
    nothing; another one is refused, as by `install_storage`."""
    wanted = LocalDiskStorageProvider(Path(directory).resolve())
    held = cleanup._PROVIDERS.get(wanted.code)  # what this process has
    if not (isinstance(held, LocalDiskStorageProvider) and held._root == wanted._root):
        cleanup.install_storage(wanted)
    if restored_copy:
        name_restored_copy("local_disk", Path(restored_copy), beside=Path(directory))


__all__ = ["install_local_storage"]
