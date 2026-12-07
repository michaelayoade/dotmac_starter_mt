"""AB8-A / AB8-P: read-only prestate and the pre-spend execution-plan digest check.

The refusal rows assert nothing is minted, recorded or run. (AB8-P runs after the
release inputs are installed, as the design orders it, so the host lease has been
taken and is released unmutated; no secret_id, no `executed.record`, no Foundation
run.) Documentation values only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from dotmac_deploy_agent import cli
from dotmac_deploy_agent.config import AgentConfig
from dotmac_deploy_agent.prestate import attended_observe, parse_prestate
from dotmac_deploy_agent.refusal import Refusal

from tests.unit.deploy_agent_support import (
    Rig,
    assert_nothing_spent,
    make_materials,
    make_rig,
    stage_release_drop,
)

DIGEST_A = "sha256:" + "a" * 64
PRESTATE = {"roles": [{"image_digest": DIGEST_A, "role": "app"}]}


def run(rig: Rig) -> tuple[str, str | None]:
    result = rig.launcher.run_once()
    return result.outcome, result.reason


def no_secret_no_record_no_run(rig: Rig) -> None:
    """Review H1/(e): AB8-P runs BEFORE the lease, so a refusal is the full gate:
    zero lease, transfer, mint, record, run and nothing in `deploy_dir`."""
    assert_nothing_spent(rig)
    assert not (rig.config.deploy_run_dir / "prestate.json").exists()
    assert not (rig.config.deploy_run_dir / "candidate-product.toml").exists()
    assert rig.cp.lease_log == []  # not even a standing or a release call


def planned(rig: Rig) -> Rig:
    rig.cp.materials = make_materials()
    assert rig.foundation is not None
    rig.foundation.prestate = PRESTATE
    return rig


def test_a_matching_digest_lets_the_cycle_run_and_foundation_is_asked_read_only(
    tmp_path: Path,
) -> None:
    rig = planned(make_rig(tmp_path))
    assert run(rig) == ("completed", None)
    assert rig.foundation is not None
    verbs = [
        next(a for a in argv if a in ("observe-prestate", "execution-plan"))
        for argv, _ in rig.foundation.calls
    ]
    assert verbs == ["observe-prestate", "execution-plan"]
    observe_argv, observe_env = rig.foundation.calls[0]
    plan_argv, plan_env = rig.foundation.calls[1]
    # review H1b: planned from the verified candidate held PRIVATELY in the run dir
    private = str(rig.config.deploy_run_dir / "candidate-product.toml")
    assert observe_argv[1:3] == ("-f", private)
    assert plan_argv[1:3] == ("-f", private)
    assert "--provider" in observe_argv and "dotmac-control-plane" in observe_argv
    assert plan_argv[plan_argv.index("--target") + 1] == rig.config.target_ref
    assert plan_argv[plan_argv.index("--operation") + 1] == "deploy"
    assert plan_argv[plan_argv.index("--format") + 1] == "digest"
    for argv in (observe_argv, plan_argv):  # read-only: no execute, no authorization
        assert "--execute" not in argv and "--authorization" not in argv
    for env in (observe_env, plan_env):
        assert not {k for k in env if k.startswith(("PG", "DATABASE"))}
        assert env["DOTMAC_DEPLOY_TARGET_REF"] == rig.config.target_ref
    assert rig.cp.observations[-1]["details"]["execution_plan_digest"] == (
        rig.foundation.digest
    )
    assert not (rig.config.deploy_run_dir / "prestate.json").exists()


def test_the_plan_is_checked_over_the_verified_candidate_held_privately(
    tmp_path: Path,
) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    assert run(rig)[0] == "completed"
    candidate = rig.foundation.descriptors[0]
    assert candidate is not None
    assert "127.0.0.1:5000/org/app@" in candidate  # derived: planned, not release ref
    assert "registry.example.invalid" not in candidate
    assert rig.foundation.descriptors[1] == candidate
    assert not (rig.config.deploy_run_dir / "candidate-product.toml").exists()


def test_a_deterministic_drift_is_not_repeated_on_every_poll(tmp_path: Path) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    rig.foundation.digest = "sha256:" + "9" * 64
    assert run(rig) == ("refused", "execution_plan_drift")
    calls = len(rig.foundation.calls)
    assert calls == 2
    for _ in range(3):  # CP re-serves the same dispatch on every poll
        assert run(rig) == ("refused", "execution_plan_drift")
    assert len(rig.foundation.calls) == calls  # Foundation never ran again
    assert rig.cp.lease_log == []
    assert len(rig.cp.observations) == 1  # one refused observation, not four
    assert_nothing_spent(rig)


def test_the_prestate_file_handed_to_the_plan_renders_what_was_observed(
    tmp_path: Path,
) -> None:
    rig = planned(make_rig(tmp_path))
    seen: list[dict[str, object]] = []
    assert rig.foundation is not None
    original = rig.foundation.run

    def spy(argv, *, env, timeout):  # type: ignore[no-untyped-def]
        if "execution-plan" in argv:
            seen.append(
                json.loads(Path(argv[argv.index("--prestate") + 1]).read_text())
            )
        return original(argv, env=env, timeout=timeout)

    rig.foundation.run = spy  # type: ignore[method-assign]
    assert run(rig)[0] == "completed"
    assert seen == [PRESTATE]


def test_a_stale_prestate_is_refused_before_any_mint_or_record(tmp_path: Path) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    rig.foundation.digest = "sha256:" + "9" * 64  # the host moved (e.g. S-1d)
    assert run(rig) == ("refused", "execution_plan_drift")
    no_secret_no_record_no_run(rig)


@pytest.mark.parametrize(
    "bad", ["", "not a digest", "sha256:" + "A" * 64, "sha256:" + "4" * 63, "4" * 64]
)
def test_a_malformed_digest_from_foundation_is_a_drift(
    tmp_path: Path, bad: str
) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    rig.foundation.digest = bad
    assert run(rig) == ("refused", "execution_plan_drift")
    no_secret_no_record_no_run(rig)


@pytest.mark.parametrize(
    "garbage",
    [
        b"",
        b"not json",
        b"[]",
        json.dumps({"roles": [], "extra": 1}).encode(),
        json.dumps({"roles": "x"}).encode(),
        json.dumps({"roles": [{"role": "app"}]}).encode(),
        json.dumps({"roles": [{"role": "App!", "image_digest": DIGEST_A}]}).encode(),
        json.dumps({"roles": [{"role": "app", "image_digest": "latest"}]}).encode(),
        json.dumps(  # unsorted
            {
                "roles": [
                    {"role": "web", "image_digest": DIGEST_A},
                    {"role": "app", "image_digest": DIGEST_A},
                ]
            }
        ).encode(),
        json.dumps(  # duplicate role
            {
                "roles": [
                    {"role": "app", "image_digest": DIGEST_A},
                    {"role": "app", "image_digest": DIGEST_A},
                ]
            }
        ).encode(),
    ],
)
def test_a_prestate_that_is_not_foundations_document_is_unavailable(
    tmp_path: Path, garbage: bytes
) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    rig.foundation.raw["observe-prestate"] = garbage
    assert run(rig) == ("refused", "prestate_unavailable")
    no_secret_no_record_no_run(rig)


@pytest.mark.parametrize("verb", ["observe-prestate", "execution-plan"])
def test_a_failing_foundation_command_is_unavailable(tmp_path: Path, verb: str) -> None:
    rig = planned(make_rig(tmp_path))
    assert rig.foundation is not None
    rig.foundation.raw[verb] = b""
    rig.foundation.exit_code = 1
    assert run(rig) == ("refused", "prestate_unavailable")
    no_secret_no_record_no_run(rig)


def test_the_control_plan_digest_is_the_signed_statements_not_cps(
    tmp_path: Path,
) -> None:
    """A different digest in the SIGNED statement is what the check compares to."""
    rig = make_rig(tmp_path)
    five = {"execution_plan_digest": "sha256:" + "5" * 64}
    rig.cp.materials = make_materials(statement=five, authorization_fields=five)
    assert rig.foundation is not None
    assert run(rig) == ("refused", "execution_plan_drift")  # the double renders 4s
    rig.foundation.digest = "sha256:" + "5" * 64
    rig.cp.materials = make_materials(
        statement=five, authorization_fields=five, dispatch_id="dispatch-2"
    )
    assert run(rig) == ("completed", None)


def test_a_run_job_dispatch_has_no_plan_digest_check(tmp_path: Path) -> None:
    from tests.unit.test_deploy_agent_jobs import job_rig

    rig = job_rig(tmp_path)
    assert rig.foundation is not None
    assert rig.launcher.run_once().outcome == "completed"
    assert rig.foundation.calls == []


# -- AB8-A: the attended read-only subcommand ---------------------------------


def stage_bound(rig: Rig) -> str:
    document = make_materials()
    stage_release_drop(rig.config, document)
    binding = document["plan_snapshot"]["deploy_binding"]  # type: ignore[index]
    return str(binding["product_toml_sha256"]).removeprefix("sha256:")


def test_observe_prestate_reads_the_bound_toml_by_sha_and_prints_the_document(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path, stage_release=False)
    sha = stage_bound(rig)
    assert rig.foundation is not None
    rig.foundation.prestate = PRESTATE
    prestate = attended_observe(
        rig.config, rig.foundation, product_toml_sha256=sha, environ=rig.environ
    )
    assert prestate.as_document() == PRESTATE
    argv, env = rig.foundation.calls[0]
    assert argv[1:3] == (
        "-f",
        str(rig.config.run_dir / "release" / f"product-{sha}.toml"),
    )
    assert argv[3] == "observe-prestate"
    # M1: pop-key only, never the unit's whole credentials directory
    assert rig.foundation.credential_listings == [["pop-key"]]
    assert env["CREDENTIALS_DIRECTORY"] != rig.environ["CREDENTIALS_DIRECTORY"]
    assert not (rig.config.run_dir / "prestate-credentials").exists()
    # read-only: nothing leased, minted, recorded or installed
    assert rig.cp.lease_log == [] and rig.bao.paths == []
    assert not (rig.config.deploy_dir / "deploy").exists()


def test_observe_prestate_refuses_a_missing_or_altered_bound_toml(
    tmp_path: Path,
) -> None:
    rig = make_rig(tmp_path, stage_release=False)
    assert rig.foundation is not None
    with pytest.raises(Refusal) as missing:
        attended_observe(
            rig.config,
            rig.foundation,
            product_toml_sha256="a" * 64,
            environ=rig.environ,
        )
    assert missing.value.code == "release_input_missing"
    sha = stage_bound(rig)
    path = rig.config.run_dir / "release" / f"product-{sha}.toml"
    path.chmod(0o600)
    path.write_text("edited = true\n")
    path.chmod(0o400)
    with pytest.raises(Refusal) as altered:
        attended_observe(
            rig.config, rig.foundation, product_toml_sha256=sha, environ=rig.environ
        )
    assert altered.value.code == "release_input_mismatch"
    with pytest.raises(Refusal):  # not a sha256 at all
        attended_observe(
            rig.config, rig.foundation, product_toml_sha256="../x", environ=rig.environ
        )
    assert rig.foundation.calls == []


def test_the_subcommand_checks_the_instance_and_prints_only_the_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = make_rig(tmp_path, stage_release=False)
    sha = stage_bound(rig)
    assert rig.foundation is not None
    rig.foundation.prestate = PRESTATE
    monkeypatch.setattr(AgentConfig, "load", classmethod(lambda cls, path: rig.config))
    base = ["--config", "/etc/example/agent.toml", "--product-toml-sha256", sha]
    ok = cli.prestate_main(
        [*base, "--instance", rig.config.product],
        runner=rig.foundation,
        environ=rig.environ,
    )
    assert ok == 0
    assert json.loads(capsys.readouterr().out) == PRESTATE
    wrong = cli.prestate_main(
        [*base, "--instance", "other"], runner=rig.foundation, environ=rig.environ
    )
    assert wrong == 2 and capsys.readouterr().out == ""
    assert len(rig.foundation.calls) == 1


def test_the_subcommand_refuses_a_db_environment(tmp_path: Path) -> None:
    rig = make_rig(tmp_path, stage_release=False)
    assert rig.foundation is not None
    code = cli.prestate_main(
        ["--config", "/x", "--instance", "erp", "--product-toml-sha256", "a" * 64],
        runner=rig.foundation,
        environ={"DATABASE_URL": "postgresql://example.invalid/x"},
    )
    assert code == 2 and rig.foundation.calls == []


def test_parse_prestate_accepts_foundations_exact_document() -> None:
    assert parse_prestate(json.dumps(PRESTATE).encode()).roles == (("app", DIGEST_A),)
    assert parse_prestate(b'{"roles": []}').roles == ()


def test_the_agent_prestate_document_is_foundations() -> None:
    pytest.importorskip("dotmac_deployment_foundation")
    from dotmac_deployment_foundation.execution_plan import HostPrestateV1

    foundation = HostPrestateV1(roles=(("app", DIGEST_A), ("web", DIGEST_A)))
    parsed = parse_prestate(json.dumps(foundation.as_document()).encode())
    assert parsed.as_document() == foundation.as_document()
    assert HostPrestateV1.from_document(parsed.as_document()) == foundation


def test_foundation_is_run_with_the_foundation_argv_executable(tmp_path: Path) -> None:
    rig = planned(make_rig(tmp_path))
    assert run(rig)[0] == "completed"
    assert rig.foundation is not None
    assert all(
        argv[0] == rig.config.foundation_argv[0] for argv, _ in rig.foundation.calls
    )
    assert os.path.isabs(rig.foundation.calls[0][0][0])


def test_the_descriptor_digest_does_not_depend_on_the_file_path(tmp_path: Path) -> None:
    """Review H1b [I]: AB8-P renders from a private copy, so the plan digest must not
    depend on where Foundation read the descriptor from (`cmd_execution_plan` states
    `descriptor_digest` from `spec.to_canonical_document()`, not from the path)."""
    pytest.importorskip("dotmac_deployment_foundation")
    from dotmac_deployment_foundation.spec import ProductDeploymentSpec

    source = Path(__file__).resolve().parents[1] / (
        "fixtures/foundation_live_instance/goldens/v1/descriptor.toml"
    )
    first, second = (
        tmp_path / "a" / "deploy" / "product.toml",
        tmp_path / "candidate.toml",
    )
    for target in (first, second):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    digests = {
        str(ProductDeploymentSpec.load(path).to_canonical_document().sha256_digest())
        for path in (first, second)
    }
    assert len(digests) == 1
