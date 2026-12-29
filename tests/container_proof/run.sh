#!/usr/bin/env bash
# script-kind: developer-check
# Real containers and users. Needs Docker and the package index.
set -euo pipefail
cd "$(dirname "$0")/../../"
pytest="${PYTEST:-poetry run pytest}"
DOTMAC_CONTAINER_PROOF=1 $pytest tests/test_app_keys_container.py -rs "$@"
