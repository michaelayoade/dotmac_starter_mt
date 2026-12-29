"""A command that leaves repeats to its owner starts only where the database
rule it names is there. Not run yet."""

from __future__ import annotations

from dataclasses import replace

import pytest
from dotmac_billing.manifest import module
from dotmac_kernel.modules import ModuleRegistryError


def test_a_rule_that_is_not_there_stops_the_start() -> None:
    name, table, _ = module.repeat_rules[0]
    with pytest.raises(ModuleRegistryError, match="no unique rule"):
        replace(module, repeat_rules=((name, table, "uq_not_there"),))


def test_a_command_is_named_once_and_is_the_module_s_own() -> None:
    rule = module.repeat_rules[0]
    with pytest.raises(ModuleRegistryError, match="at most once"):
        replace(module, repeat_rules=(rule, rule))
    with pytest.raises(ModuleRegistryError, match="at most once"):
        replace(module, repeat_rules=(("billing.unknown", rule[1], rule[2]),))
