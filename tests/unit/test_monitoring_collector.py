"""The collector's file and the central rules, and what never leaves."""

from __future__ import annotations

import pytest
from dotmac_deployment_foundation.errors import SpecError
from dotmac_deployment_foundation.monitoring_collector import (
    Scraped,
    central_rules,
    collector_config,
)


def test_the_collector_keeps_only_listed_names_and_holds_no_secret() -> None:
    text = collector_config("srv1", [Scraped("app", "shop", "web:8000")])
    assert 'action = "keep"' in text and "app_health_lines" in text
    assert ".+" not in text and "PRIVATE KEY" not in text


def test_an_extra_name_cannot_be_a_pattern() -> None:
    with pytest.raises(SpecError):
        collector_config("srv1", [Scraped("app", "shop", "web:8000")], [".+"])


def test_every_expected_app_is_missed_when_silent() -> None:
    text = central_rules(["shop", "books"])
    assert text.count("AppNotHeardFrom") == 2 and "HealthReadingTooOld" in text
