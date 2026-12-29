"""The migrations that close road tables name exactly the tables declared road."""

from __future__ import annotations

from importlib import import_module

from dotmac_banking.manifest import module as banking
from dotmac_tax.manifest import module as tax


def _road(module) -> set[str]:
    return {item.table for item in module.money_tables if item.status == "road"}


def test_banking_closes_every_road_table_and_keeps_the_draft_delete() -> None:
    step = import_module("dotmac_banking.migrations.versions.bk_0009_road_triggers")
    assert set(step._TABLES) == _road(banking)
    assert step._DELETED == ("reconciliations",)


def test_tax_closes_its_payments() -> None:
    assert _road(tax) == {"tax_payments"}
