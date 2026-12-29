"""``python -m app.example.start COMMAND ...``: start a server only on a
database at this code's revisions, whose modules are all loaded or marked off.
"""

from __future__ import annotations

import sys
from pathlib import Path

from dotmac_kernel.config import settings
from dotmac_kernel.logging import setup_logging
from dotmac_kernel.migrations.start_check import run
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.planes import install_module_plane_selections
from dotmac_kernel.prerequisites import install_prerequisite_bindings

from alembic.config import Config
from alembic.script import ScriptDirectory

_INI = Path(__file__).with_name("alembic.ini")


def main(argv: list[str]) -> None:
    setup_logging()
    from app.example.assembly import assembly

    def scripts() -> ScriptDirectory:
        install_prerequisite_bindings(assembly.prerequisite_bindings)
        install_module_plane_selections(assembly.module_planes)
        return ScriptDirectory.from_config(Config(str(_INI)))

    # Every listed module: one that is switched off is still the application's.
    listed = ModuleRegistry(assembly.modules).codes()
    run(
        argv,
        url=settings.database_url,
        load_scripts=scripts,
        upgrade_command=f"alembic -c {_INI} upgrade heads",
        modules=listed,
    )


if __name__ == "__main__":  # pragma: no cover - process entry point
    main(sys.argv[1:])
