#!/usr/bin/env bash
# script-kind: developer-check
# The preview checks, on a filled database.
set -euo pipefail
cd "$(dirname "$0")/../../"
pytest="${PYTEST:-poetry run pytest}"
: "${TEST_DATABASE_URL:?the app login of a filled database}" "${PREVIEW_TENANT_ID:?its company}"
$pytest tests/test_preview_lock_pg.py tests/test_preview_seal_pg.py -rs "$@"
