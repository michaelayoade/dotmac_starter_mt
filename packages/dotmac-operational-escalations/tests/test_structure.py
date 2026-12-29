"""Static rules over the package's own source."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "dotmac_operational_escalations"


def text_of(name: str) -> str:
    return (SRC / name).read_text()


def test_commands_never_commit_roll_back_or_connect():
    for path in SRC.glob("*.py"):
        body = path.read_text()
        for banned in (".commit(", ".rollback(", "create_engine", "sessionmaker", " text("):
            assert banned not in body, (path.name, banned)


def test_no_regulator_word_and_no_address_literals():
    word = re.compile("|".join(("n" + "cc", "regul" + "ator")), re.I)
    ip = re.compile(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")
    for path in SRC.rglob("*.py"):
        body = path.read_text()
        assert not word.search(body), path.name
        assert not ip.search(body), path.name


def test_no_module_import_of_another_module():
    """A module reaches another only through a port the application installs
    (the thin-adapter and composition rules in docs/adr: modules compose by
    ports and synchronised data, never by importing each other)."""
    for path in SRC.rglob("*.py"):
        for line in path.read_text().splitlines():
            if line.startswith(("import dotmac_", "from dotmac_")):
                assert line.split()[1].split(".")[0] in {"dotmac_kernel", "dotmac_operational_escalations"}, (path.name, line)


def test_new_tables_carry_tenant_isolation_in_the_migration():
    body = (SRC / "migrations" / "versions" / "oe_0002_event_surface.py").read_text()
    assert "FORCE ROW LEVEL SECURITY" in body and "tenant_isolation" in body
    assert "DELETE" not in body.split("GRANT")[1].split(";")[0] if "GRANT" in body else True


def test_models_hold_only_neutral_references():
    from dotmac_operational_escalations.models import TENANT_TABLES, metadata_table

    assert len(TENANT_TABLES) == 6
    forbidden = {"owner_person_id", "watcher_person_id", "room_link_id", "room_provider", "message_body", "recipient_address", "delivery_status"}
    for name in TENANT_TABLES:
        assert not forbidden & {c.name for c in metadata_table(name).c}, name
