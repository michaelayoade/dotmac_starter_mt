"""The ERP's ``alembic.ini``, worked out from its modules.

``python -m app.erp.migrations`` writes it after a change of ``blocks``. Alembic
and Starter's checks read the file, so it stands in the repository; the
application compares it when it loads and refuses one that says something else.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Final

from dotmac_kernel.modules import AnyManifest, ModuleManifest

INI: Final = Path(__file__).with_name("alembic.ini")
_ROOT: Final = Path(__file__).resolve().parents[2]

_HEAD: Final = """\
# Made by `python -m app.erp.migrations` from app/erp/blocks.py: change that.
# The kernel's lineage and those of the ERP's modules. The same env.py as the
# other applications, told which assembly it composes.
[alembic]
script_location = %(here)s/../../alembic
prepend_sys_path = %(here)s/../..
dotmac_assembly = app.erp.assembly
file_template = %%(year)d%%(month).2d%%(day).2d_%%(rev)s_%%(slug)s
path_separator = space
timezone = UTC
"""


class MigrationListError(RuntimeError):
    """The version folders and the modules do not fit each other."""


def _folder(package: str) -> str:
    folder = f"packages/{package.replace('_', '-')}/src/{package}/migrations/versions"
    if not (_ROOT / folder).is_dir():
        raise MigrationListError(f"{package} has tables and no folder {folder}")
    return folder


def version_folders(modules: Iterable[AnyManifest]) -> tuple[str, ...]:
    """The kernel's version folder and that of each module with a lineage."""
    return (
        _folder("dotmac_kernel"),
        *(
            _folder(module.job_package or f"dotmac_{module.code}")
            for module in modules
            if isinstance(module, ModuleManifest) and module.migration_branch
        ),
    )


def ini_text(modules: Iterable[AnyManifest]) -> str:
    # one line, as in the other applications: what reads it splits on spaces
    folders = " ".join(f"%(here)s/../../{one}" for one in version_folders(modules))
    return f"{_HEAD}version_locations = {folders}\n"


def require_written(modules: Iterable[AnyManifest]) -> Path:
    """The ini, when it names exactly the version folders of ``modules``."""
    if INI.read_text("utf-8") != ini_text(modules):
        raise MigrationListError(
            f"{INI.name} does not follow from app/erp/blocks.py: run "
            "python -m app.erp.migrations"
        )
    return INI


def main() -> None:
    from app.erp.blocks import BLOCKS
    from app.erp.composition import modules_of

    INI.write_text(ini_text(modules_of(BLOCKS)), "utf-8")


if __name__ == "__main__":  # pragma: no cover - a developer's command
    main()


__all__ = [
    "INI",
    "MigrationListError",
    "ini_text",
    "require_written",
    "version_folders",
]
