"""Exports kept where the application keeps its files: what reporting needs
before an application can start. No storage is chosen for it: where none is
said, nothing is installed and the start refuses in words (``needs_port``). An
application gives other ports by installing them first."""

from __future__ import annotations

from dotmac_files import StorageNotInstalled, application_storage
from dotmac_kernel.modules import ModuleManifest

from dotmac_reporting.exports import export_ports_installed
from dotmac_reporting.platform import install_platform_exports

# Where the application keeps its files. Loading this never refuses: a list of
# modules with no application around it is checked too.
if not export_ports_installed():
    try:
        install_platform_exports(application_storage())
    except StorageNotInstalled:
        pass

module = ModuleManifest(
    code="reporting_files",
    version="0.1.0",
    joins=("reporting", "files"),
    effects=("none",),
)

__all__ = ["module"]
