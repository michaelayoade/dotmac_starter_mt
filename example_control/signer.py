"""``python -m example_control.signer``: the process that signs orders. Start it
as an ordinary user with only the signing and web key folders mounted.

``--reseal`` moves keys sealed the old way (under the app key) under the signing
key and ends; that one run also needs the worker's folder."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from dotmac_deployment_control import signer
from dotmac_kernel import app_keys
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_licensing import signer as licences
from dotmac_licensing.host import licensing_host
from dotmac_release_catalog.versions import Versions

from example_control.notices import tell_operators


def main(argv: Sequence[str]) -> None:
    parser = argparse.ArgumentParser(prog="order signer")
    parser.add_argument("--per-hour", type=int, default=30)
    parser.add_argument("--every-seconds", type=int, default=5)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reseal", action="store_true")
    args = parser.parse_args(argv)
    # Building the app installs the settings, audit and licensing declarations.
    import example_control.main  # noqa: F401

    grants = licensing_host().grants
    assert grants is not None
    runtime = resolve_database_runtime()

    def sign_licences() -> None:
        with runtime.platform_session() as db:
            licences.sign_waiting(db, grants, per_hour=args.per_hour)

    if args.reseal:
        with runtime.platform_session() as db:
            app_keys.start_check("reseal", db, required=True)
            for key in (signer.ORDER_KEY, licences.LICENCE_KEY):
                moved = key.reseal(db)
                print(f"{key.purpose}: {'sealed again' if moved else 'nothing to do'}")
        return
    with runtime.platform_session() as db:
        app_keys.start_check("signer", db, required=True)
        licences.LICENCE_KEY.ensure(db)
    signer.run(
        Versions(),
        tell=tell_operators,
        per_hour=args.per_hour,
        every_seconds=args.every_seconds,
        once=args.once,
        also=sign_licences,
    )


if __name__ == "__main__":  # pragma: no cover - process entry point
    main(sys.argv[1:])
