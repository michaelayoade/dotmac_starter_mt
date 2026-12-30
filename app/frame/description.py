"""What the image of an application says of it, for the server that installs it:

    python -m app.frame.description app.erp --into FOLDER

``product.toml``: the description all applications share
(``deploy/application.toml``) with this one's name, folder and backup line, and the
private key's folder only where its job runner opens stored passwords, for
``dotmac-deploy image-facts``. ``connectors.txt``: the folders of the connectors
to install, one on each line.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from string import Template
from typing import Final

from dotmac_durable_timers.run import opens_passwords

from app.frame.application import ROOT, Application, application_of

SHARED: Final = ROOT / "deploy" / "application.toml"
#: What may stand in a quoted text of the description without changing it.
_PLAIN: Final = re.compile(r"[a-z][a-z0-9_./-]*")
#: The part of the shared text for a job runner that opens stored passwords.
_PASSWORDS: Final = re.compile(
    r"^# <with-stored-passwords>\n(.*?)^# </with-stored-passwords>\n", re.M | re.S
)


class DescriptionError(RuntimeError):
    """This application has no image, or can't be described."""


def description_of(application: Application) -> str:
    words = {
        "package": application.package,
        "folder": application.package.replace(".", "/"),
        "name": application.name,
        "backup_line": application.backup_line,
    }
    if wrong := [word for word, said in words.items() if not _PLAIN.fullmatch(said)]:
        raise DescriptionError(f"{application.package}: say its {', '.join(wrong)}")
    kept = r"\1" if opens_passwords(application.modules()) else ""
    text, found = _PASSWORDS.subn(kept, SHARED.read_text("utf-8"))
    if found != 1:
        raise DescriptionError(f"{SHARED.name}: the part for stored passwords is gone")
    return Template(text).substitute(words)


def connector_folders(application: Application) -> tuple[str, ...]:
    folders = tuple(f"./packages/{one}" for one in application.connectors)
    if gone := [one for one in folders if not (ROOT / one).is_dir()]:
        raise DescriptionError(f"{application.package}: no {', '.join(gone)}")
    return folders


def write(application: Application, into: Path) -> None:
    text, folders = description_of(application), connector_folders(application)
    into.mkdir(parents=True)
    (into / "product.toml").write_text(text, "utf-8")
    (into / "connectors.txt").write_text("".join(f"{x}\n" for x in folders), "utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("application")
    parser.add_argument("--into", type=Path, required=True)
    said = parser.parse_args(argv)
    write(application_of(said.application), said.into)


if __name__ == "__main__":  # pragma: no cover - a command of the image's build
    main()


__all__ = ["DescriptionError", "connector_folders", "description_of", "write"]
