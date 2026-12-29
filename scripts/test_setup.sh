#!/bin/bash
# script-kind: developer-check
# Installs what the unit suite needs on a developer machine (downloading the
# locked packages), then names what an installer cannot bring. Exits 1 while anything is missing; refuses in CI,
# which installs for itself.
set -euo pipefail
cd "$(dirname "$0")/.."

for name in CI GITHUB_ACTIONS GITHUB_RUN_ID; do
    if [ -n "${!name:-}" ]; then
        echo "refused: $name is set; a CI run installs for itself" >&2
        exit 2
    fi
done

poetry install

missing=0
lack() {
    echo "missing: $1" >&2
    missing=1
}
poetry run python -c "import weasyprint" >/dev/null 2>&1 ||
    lack "Pango, for the document rendering tests (or run them in a Linux image)"
PATH=/usr/bin:/bin command -v sha256sum >/dev/null ||
    lack "sha256sum in /usr/bin or /bin, for the job enrolment read-back"
[ -x /usr/bin/docker ] ||
    lack "/usr/bin/docker, for the derived compose asset test"
exit "$missing"
