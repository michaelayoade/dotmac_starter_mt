"""Every commit the E3 operator-job baseline names must be an ancestor of HEAD.

The release gate (`recheck_e3` in `scripts/foundation_publication_gate.py`)
runs `git merge-base --is-ancestor <base_commit> <source_sha>` and refuses with
`gate2_e3.base_not_ancestor` otherwise. Main is squash-only, so a commit taken
from a retired integration branch is not an ancestor of main and would make
every release refuse. This guard catches that in CI instead of at publication.

Ancestry needs history. On a shallow checkout a negative answer is not
trustworthy (the history is cut), so there the test only accepts a positive
answer and otherwise skips with the reason; the `unit` job checks out with
`fetch-depth: 0` and is where this runs for real.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BASELINE = json.loads(
    (Path(__file__).parent / "foundation_operator_job_baseline.json").read_text(
        encoding="utf-8"
    )
)
SHA = re.compile(r"[0-9a-f]{40}")


def _commit_references(node: object, path: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}/{key}"
            if key == "base_commit":
                found[here] = value
            else:
                found.update(_commit_references(value, here))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.update(_commit_references(value, f"{path}[{index}]"))
    return found


REFERENCES = _commit_references(BASELINE)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_baseline_names_the_top_level_and_nested_commits() -> None:
    assert "/base_commit" in REFERENCES
    assert "/deploy_interrupt/base_commit" in REFERENCES
    assert "/recovery_destroy/base_commit" in REFERENCES
    for where, value in REFERENCES.items():
        assert isinstance(value, str) and SHA.fullmatch(value), where


@pytest.mark.parametrize("where", sorted(REFERENCES))
def test_every_baseline_commit_is_an_ancestor_of_head(where: str) -> None:
    commit = REFERENCES[where]
    inside = _git("rev-parse", "--is-inside-work-tree")
    if inside.returncode != 0:
        pytest.skip("not a git checkout; ancestry cannot be decided")
    shallow = _git("rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    answer = _git("merge-base", "--is-ancestor", commit, "HEAD")
    if answer.returncode == 0:
        return
    if shallow:
        pytest.skip(
            f"shallow checkout: cannot decide whether {commit} is an ancestor "
            "of HEAD (needs fetch-depth: 0)"
        )
    pytest.fail(
        f"E3 baseline {where} = {commit} is not an ancestor of HEAD "
        f"(git merge-base --is-ancestor rc={answer.returncode}). The release "
        "gate would refuse with gate2_e3.base_not_ancestor. Re-point it to a "
        "main commit with an identical Foundation source tree; main is "
        "squash-only, so integration-branch commits are never ancestors."
    )
