"""Every installed connector can be set up from the connection page
(``scripts/connector_forms.py``). Written from the rules, not run."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_connector_webhook.plugin import PLUGIN as WEBHOOK

from scripts import connector_forms

EVERY, UNJUDGED = connector_forms.plugins(Path(__file__).resolve().parents[2])


def test_every_connector_of_the_tree_was_loaded() -> None:
    assert EVERY and UNJUDGED == []


@pytest.mark.parametrize("plugin", EVERY, ids=[p.manifest.connector_key for p in EVERY])
def test_its_example_can_be_saved_and_it_can_be_tested(plugin: Any) -> None:
    assert connector_forms.faults(plugin) == []


def test_a_range_nothing_names_a_port_for_is_a_finding() -> None:
    silent = SimpleNamespace(
        manifest=WEBHOOK.manifest, modes=WEBHOOK.modes, check_capabilities=("x",)
    )

    (finding,) = connector_forms.faults(silent)

    assert "allowed range" in finding
