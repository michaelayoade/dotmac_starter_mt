"""What this control plane hands the deployment pages: its list of versions.
Everything else is entered on the Setup page."""

from __future__ import annotations

from dotmac_deployment_control.host import install_deploy_host
from dotmac_deployment_control.stored import stored_host
from dotmac_release_catalog.versions import Versions


def install() -> None:
    install_deploy_host(stored_host(Versions()))
