"""The shards of one run are joined into one result, or not at all (D-1949)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dotmac_kernel.testing.case_results import (
    joined,
    main,
    scenario_outcomes,
    skipped_tests,
)


def _shard(folder: Path, number: int, outcome: str, **said: str) -> Path:
    held = {"commit": "abc", "run": "7-1", "used": [], **said}
    held["results"] = [
        {
            "id": "a",
            "case": "a:1",
            "kind": "general",
            "property": "G1",
            "outcome": outcome,
            "commit": held["commit"],
        }
    ]
    path = folder / f"case-results-{number}.json"
    path.write_text(json.dumps(held))
    return path


def test_a_passed_case_is_passed(tmp_path: Path) -> None:
    said = joined([_shard(tmp_path, 1, "passed")], commit="abc", run="7-1")
    assert said["passed"] == ["a"]


@pytest.mark.parametrize(
    "first, second",
    [("failed", "passed"), ("passed", "failed"), ("no record", "failed")],
)
def test_one_failure_keeps_an_id_failed(
    tmp_path: Path, first: str, second: str
) -> None:
    paths = [_shard(tmp_path, 1, first), _shard(tmp_path, 2, second)]
    said = joined(paths, commit="abc", run="7-1")
    assert said["failed"] == ["a"]
    assert said["passed"] == []


def test_no_record_is_never_passed(tmp_path: Path) -> None:
    said = joined([_shard(tmp_path, 1, "no record")], commit="abc", run="7-1")
    assert said["passed"] == []
    assert said["no_record"] == ["a"]


@pytest.mark.parametrize(
    "said, why",
    [
        ({"commit": "other"}, "another commit"),
        ({"commit": ""}, "changed tree"),
        ({"run": "7-2"}, "another run"),
    ],
)
def test_nothing_else_is_joined(tmp_path: Path, said: dict[str, str], why: str) -> None:
    with pytest.raises(ValueError, match=why):
        joined([_shard(tmp_path, 1, "passed", **said)], commit="abc", run="7-1")


@pytest.mark.parametrize(
    "text, why",
    [
        ("", "cut off"),
        ('{"commit": "abc", "resu', "cut off"),
        ('{"commit": "abc", "run": "7-1", "used": [], "results": []}', "no result"),
        ("[]", "no result"),
    ],
)
def test_a_file_that_only_exists_is_refused(
    tmp_path: Path, text: str, why: str
) -> None:
    path = tmp_path / "case-results-1.json"
    path.write_text(text)
    with pytest.raises(ValueError, match=why):
        joined([path], commit="abc", run="7-1")


@pytest.mark.parametrize(
    "text, why",
    [
        ("<testsuites><testsuite>", "cut off"),
        (
            '<testsuites><testsuite><properties><property name="commit" '
            'value="abc"/></properties></testsuite></testsuites>',
            "no test ran",
        ),
    ],
)
def test_a_lane_that_ended_early_is_refused(
    tmp_path: Path, text: str, why: str
) -> None:
    (tmp_path / "j.xml").write_text(text)
    with pytest.raises(ValueError, match=why):
        skipped_tests([tmp_path / "j.xml"], commit="abc")


def test_a_skipped_test_is_listed_with_its_reason(tmp_path: Path) -> None:
    report = _junit(tmp_path / "j.xml", "abc")
    report.write_text(
        report.read_text().replace("<skipped/>", '<skipped message="no maker"/>')
    )
    assert skipped_tests([report], commit="abc") == {
        "tests/scenarios/test_x.py::test_p[b]": "no maker"
    }


def test_a_missing_shard_is_an_error(tmp_path: Path) -> None:
    paths = [_shard(tmp_path, 1, "passed"), tmp_path / "case-results-2.json"]
    with pytest.raises(ValueError, match="missing"):
        joined(paths, commit="abc", run="7-1")
    with pytest.raises(ValueError, match="no result file"):
        joined([], commit="abc", run="7-1")


def _junit(path: Path, commit: str) -> Path:
    cases = "".join(
        f'<testcase classname="tests.scenarios.test_x" name="{name}">{inner}'
        "</testcase>"
        for name, inner in (
            ("test_ok", ""),
            ("test_bad", "<failure/>"),
            ("test_p[a]", ""),
            ("test_p[b]", "<skipped/>"),
        )
    )
    path.write_text(
        "<testsuites><testsuite><properties>"
        f'<property name="commit" value="{commit}"/></properties>'
        f"{cases}</testsuite></testsuites>"
    )
    return path


def test_a_scenario_with_a_skipped_case_is_not_passed(tmp_path: Path) -> None:
    (tmp_path / "tests/scenarios").mkdir(parents=True)
    (tmp_path / "tests/scenarios/test_x.py").write_text("")
    report = _junit(tmp_path / "j.xml", "abc")
    assert scenario_outcomes([report], commit="abc", root=tmp_path) == (
        ["tests/scenarios/test_x.py::test_ok"],
        ["tests/scenarios/test_x.py::test_bad"],
    )


def test_an_unmarked_or_missing_junit_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not marked"):
        scenario_outcomes(
            [_junit(tmp_path / "j.xml", "other")], commit="abc", root=tmp_path
        )
    with pytest.raises(ValueError, match="missing"):
        scenario_outcomes([tmp_path / "k.xml"], commit="abc", root=tmp_path)


def test_an_error_after_the_record_leaves_nothing_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shard(tmp_path, 1, "passed")
    (tmp_path / "j.xml").write_text(
        '<testsuites><testsuite><properties><property name="commit" value="abc"/>'
        '</properties><testcase classname="tests.test_every_kind" '
        'name="test_every_relationship[a]"><error/></testcase></testsuite></testsuites>'
    )
    monkeypatch.chdir(tmp_path)
    words = "--commit abc --run 7-1 --expect 1 --dir . --junit j.xml --out out.json"
    assert main(words.split()) == 0
    said = json.loads((tmp_path / "out.json").read_text())
    assert (said["passed"], said["failed"]) == ([], ["a"])
