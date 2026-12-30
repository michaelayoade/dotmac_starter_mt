#!/usr/bin/env bash
# script-kind: developer-check
# The long measures, on a machine of one's own. Needs TEST_*_DATABASE_URL.
set -euo pipefail
cd "$(dirname "$0")/../../../"
pytest="${PYTEST:-poetry run pytest}"
DOTMAC_MEASURES=1 $pytest tests/scenarios/test_usage_measures.py -s -rs "$@"
