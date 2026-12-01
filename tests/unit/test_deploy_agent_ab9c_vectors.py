"""AB9-C vector replay, gated (WP10a sweep s2.2).

Control a19's `target_api_v3.json` was not available when the agent slice was built.
`AB9C_VECTORS_PATH` is therefore None and the replay runs against the clearly marked
PLACEHOLDER fixture. The moment someone sets the real path,
`test_the_placeholder_vectors_must_not_outlive_the_real_ones` FAILS LOUDLY until the
placeholder is deleted, so a stand-in can never pass for the contract.
"""

from __future__ import annotations

import json
from pathlib import Path

from dotmac_deploy_agent import authorization_inputs
from dotmac_deploy_agent.dispatch import read_identity
from dotmac_deploy_agent.materials import parse_materials
from dotmac_deploy_agent.refusal import Refusal
from dotmac_deploy_agent.wire import parse_stamp

from tests.unit.deploy_agent_support import Keys, make_config

#: Set to Control a19's vendored `target_api_v3.json` once it exists.
AB9C_VECTORS_PATH: Path | None = None

PLACEHOLDER = (
    Path(__file__).resolve().parents[1]
    / "fixtures/ab9c_placeholder/target_api_v3_PLACEHOLDER.json"
)


def vectors_path() -> Path:
    return AB9C_VECTORS_PATH if AB9C_VECTORS_PATH is not None else PLACEHOLDER


def test_the_placeholder_vectors_must_not_outlive_the_real_ones() -> None:
    if AB9C_VECTORS_PATH is None:
        document = json.loads(PLACEHOLDER.read_text())
        assert "PLACEHOLDER" in document, "the stand-in must say what it is"
        return
    assert not PLACEHOLDER.exists(), (
        "REAL AB9-C VECTORS ARE NOW CONFIGURED: delete "
        "tests/fixtures/ab9c_placeholder/ and review the replay below against the "
        "real file (the placeholder was written against the design, not by Control)"
    )


def test_the_vector_replay(tmp_path: Path) -> None:
    document = json.loads(vectors_path().read_text())
    assert (
        "PLACEHOLDER" in document
    ), "a real vector file has a different layout: extend this replay deliberately"
    config = make_config(tmp_path, Keys())
    (tmp_path / "identities").mkdir(exist_ok=True)
    Path(dict(config.bindings_env)["DISPATCH_VERIFICATION_IDENTITY"]).write_text(
        json.dumps(document["identities"]["dispatch"])
    )
    Path(dict(config.bindings_env)["AUTHORIZATION_VERIFICATION_IDENTITY"]).write_text(
        json.dumps(document["identities"]["authorization"])
    )
    now = parse_stamp(document["now"])
    assert document["cases"], "an empty vector set proves nothing"
    for case in document["cases"]:
        materials_document = case["materials"]
        try:
            materials = parse_materials(
                materials_document,
                config,
                identity=read_identity(
                    config.dispatch_identity_path, owner_uid=__import__("os").geteuid()
                ),
                store_now=now,
            )
            authorization_inputs.prepare(
                config, materials, store_now=now, root_uid=__import__("os").geteuid()
            )
        except Refusal as refusal:
            assert refusal.code == case["expect"], case["name"]
        else:
            assert case["expect"] == "accept", case["name"]
