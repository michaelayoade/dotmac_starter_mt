"""``python -m app.erp.start COMMAND ...``: every program of the ERP goes through
here. A server starts only on a database at this version, whose modules are all
listed or marked off (``dotmac_kernel.migrations.start_check``).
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
from app.erp.migrations import INI


def main(argv: list[str]) -> None:
    setup_logging()
    from app.erp.assembly import assembly

    def scripts() -> ScriptDirectory:
        install_prerequisite_bindings(assembly.prerequisite_bindings)
        install_module_plane_selections(assembly.module_planes)
        return ScriptDirectory.from_config(Config(str(INI)))

    run(
        argv,
        url=settings.database_url,
        load_scripts=scripts,
        upgrade_command=f"alembic -c {INI} upgrade heads",
        # Every listed module: one that is switched off is still the ERP's.
        modules=ModuleRegistry(assembly.modules).codes(),
    )


if __name__ == "__main__":  # pragma: no cover - process entry point
    main(sys.argv[1:])
