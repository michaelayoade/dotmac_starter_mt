"""The charts a new company may start with."""

from __future__ import annotations

from dotmac_accounting.starting_charts import CHARTS


def test_each_chart_names_every_code_once() -> None:
    for _, categories in CHARTS.values():
        codes = [code for said in categories for code, _ in said.accounts]
        assert len(codes) == len(set(codes))
        assert len({said.code for said in categories}) == len(categories)
