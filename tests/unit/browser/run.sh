#!/usr/bin/env bash
# script-kind: developer-check
# The browser checks. Needs node and Playwright with Chromium.
set -euo pipefail
cd "$(dirname "$0")/../../../"
pytest="${PYTEST:-poetry run pytest}"
node -e "require('playwright')"
$pytest tests/unit/test_ui_browser_layout.py -rs "$@"
