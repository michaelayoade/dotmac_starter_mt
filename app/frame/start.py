"""``python -m app.frame.start app.erp COMMAND ...``: every program of an
application goes through here. A server starts only on a database at this
version, whose modules are all listed or marked off, and whose keys were made
for this application (``dotmac_kernel.migrations.start_check``).
"""

from __future__ import annotations

import sys

from dotmac_kernel.config import settings
from dotmac_kernel.logging import setup_logging
from dotmac_kernel.migrations.start_check import run
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.planes import install_module_plane_selections
from dotmac_kernel.prerequisites import install_prerequisite_bindings

from alembic.config import Config
from alembic.script import ScriptDirectory
from app.frame.application import assembly_in


def main(argv: list[str]) -> None:
    setup_logging()
    package, *command = argv
    assembly = assembly_in(package)
    ini = str(assembly.migration_config)

    def scripts() -> ScriptDirectory:
        install_prerequisite_bindings(assembly.prerequisite_bindings)
        install_module_plane_selections(assembly.module_planes)
        return ScriptDirectory.from_config(Config(ini))

    run(
        command,
        url=settings.database_url,
        load_scripts=scripts,
        upgrade_command=f"alembic -c {ini} upgrade heads",
        # Every listed module: one that is switched off is still the application's.
        modules=ModuleRegistry(assembly.modules).codes(),
        application=assembly.name,
    )


if __name__ == "__main__":  # pragma: no cover - process entry point
    main(sys.argv[1:])
