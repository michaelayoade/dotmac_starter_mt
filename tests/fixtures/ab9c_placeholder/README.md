# PLACEHOLDER: AB9-C vectors (NOT Control a19's)

`target_api_v3_PLACEHOLDER.json` is **not** a Control contract file. It was written
by the agent builder against the sweep design's envelope contract
(`DESIGN-WP10a`, section 2.2) because Control's a19 `target_api_v3.json` was not
available when the agent slice was built. Its keys are throwaway seeds derived from
fixed strings and authenticate nobody.

Replace it with Control's real vectors:

1. vendor Control a19's `target_api_v3.json` byte-identically into
   `packages/dotmac-deploy-agent/src/dotmac_deploy_agent/contract/` and pin its sha256;
2. set `AB9C_VECTORS_PATH` in `tests/unit/test_deploy_agent_ab9c_vectors.py`;
3. delete this directory.

Step 2 makes `test_the_placeholder_vectors_must_not_outlive_the_real_ones` FAIL on
purpose until step 3 is done.

Regenerate (only while it is still a placeholder):
`PYTHONPATH=packages/dotmac-deploy-agent/src:. python tests/fixtures/ab9c_placeholder/generate.py`.
