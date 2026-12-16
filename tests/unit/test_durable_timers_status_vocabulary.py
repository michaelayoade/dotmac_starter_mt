"""The job outcome vocabulary is exactly the stored outcome set, plus never-run."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from dotmac_durable_timers import jobs
from dotmac_durable_timers.manifest import JOB_OUTCOME_VOCABULARY, module
from dotmac_kernel.status_vocabulary import (
    StatusVocabularyRegistry,
    UndeclaredStatusError,
)

_MIGRATIONS = Path(jobs.__file__).parent / "migrations" / "versions"


def _outcome_constants() -> set[str]:
    return {
        value
        for name, value in vars(jobs).items()
        if name.startswith("OUTCOME_") and isinstance(value, str)
    }


def test_declared_states_are_the_outcome_constants_plus_never_run() -> None:
    declared = {state.code for state in JOB_OUTCOME_VOCABULARY.states}
    assert declared == _outcome_constants() | {"never_run"}
    assert JOB_OUTCOME_VOCABULARY.absent == "never_run"


def test_declared_states_cover_the_check_constraint_values() -> None:
    """Read the CHECK from the migration source; do not touch or edit it."""
    source = (_MIGRATIONS / "dt_0002_job_states.py").read_text(encoding="utf-8")
    block = re.search(r"last_outcome IN \"\s*\"\(([^)]*)\)", source)
    assert block, "the last_outcome CHECK was not found"
    stored = set(re.findall(r"'([a-z_]+)'", block.group(1)))
    declared = {state.code for state in JOB_OUTCOME_VOCABULARY.states}
    assert stored == _outcome_constants()
    assert declared == stored | {"never_run"}


def test_the_module_declares_the_vocabulary() -> None:
    assert JOB_OUTCOME_VOCABULARY in module.status_vocabularies


@pytest.mark.parametrize(
    ("value", "label", "tone"),
    [
        ("ok", "Succeeded", "positive"),
        ("failed", "Failed, will retry", "warning"),
        ("dead_letter", "Stopped after retries", "negative"),
        ("skipped_paused", "Skipped (paused)", "neutral"),
        (None, "Never run", "neutral"),
    ],
)
def test_outcomes_read_as_words_not_stored_codes(
    value: str | None, label: str, tone: str
) -> None:
    registry = StatusVocabularyRegistry([("durable_timers", JOB_OUTCOME_VOCABULARY)])
    result = registry.present("durable_timers.job_outcome", value)
    assert (result.label, result.tone) == (label, tone)


def test_a_stored_value_outside_the_vocabulary_is_refused() -> None:
    registry = StatusVocabularyRegistry([("durable_timers", JOB_OUTCOME_VOCABULARY)])
    with pytest.raises(UndeclaredStatusError):
        registry.present("durable_timers.job_outcome", "exploded")
