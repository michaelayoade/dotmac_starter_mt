"""An application's ``alembic.ini``, worked out from its modules.

``python -m app.frame.migrations app.erp`` writes it after a change of the list.
Alembic and Starter's checks read the file, so it stands in the repository; the
application compares it when it loads and refuses one that says something else.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from dotmac_kernel.modules import AnyManifest, ModuleManifest

from app.frame.application import ROOT, Application, application_of

_HEAD: Final = """\
# Made by `python -m app.frame.migrations {package}` from its application.py:
# change that. The kernel's lineage and those of the application's modules. The
# same env.py for every application, told which assembly it composes.
[alembic]
script_location = %(here)s/../../alembic
prepend_sys_path = %(here)s/../..
dotmac_assembly = {package}.assembly
file_template = %%(year)d%%(month).2d%%(day).2d_%%(rev)s_%%(slug)s
path_separator = space
timezone = UTC
"""


class MigrationListError(RuntimeError):
    """The version folders and the modules do not fit each other."""


def ini_of(application: Application) -> Path:
    return application.folder / "alembic.ini"


def _folder(package: str) -> str:
    folder = f"packages/{package.replace('_', '-')}/src/{package}/migrations/versions"
    if not (ROOT / folder).is_dir():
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


def ini_text(application: Application) -> str:
    # one line: what reads it splits on spaces
    folders = " ".join(
        f"%(here)s/../../{one}" for one in version_folders(application.modules())
    )
    head = _HEAD.format(package=application.package)
    return f"{head}version_locations = {folders}\n"


def require_written(application: Application) -> Path:
    """The ini, when it names exactly the version folders of the list."""
    ini = ini_of(application)
    if not ini.is_file() or ini.read_text("utf-8") != ini_text(application):
        raise MigrationListError(
            f"{application.package}: alembic.ini does not follow from its list: run "
            f"python -m app.frame.migrations {application.package}"
        )
    return ini


def main(argv: list[str]) -> None:
    for package in argv:
        application = application_of(package)
        ini_of(application).write_text(ini_text(application), "utf-8")


if __name__ == "__main__":  # pragma: no cover - a developer's command
    main(sys.argv[1:])


__all__ = [
    "MigrationListError",
    "ini_of",
    "ini_text",
    "require_written",
    "version_folders",
]
