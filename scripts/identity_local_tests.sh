#!/bin/bash
# script-kind: developer-check
# The tests that need databases only CI makes (and the PDF file that needs
# Pango), on a PostgreSQL container of this run's own: the same tests and
# assertions as the hosted job. NOT hosted evidence.
#
#   identity_local_tests.sh [--at HASH] [--result FILE | pytest arguments]
#
# --at runs the files of that commit, from a throwaway clone of this checkout.
# --result writes the JUnit file, marked with the commit, for
# `test_compare.py`, where it is one more shard of the new run. A result is all the files' tests: no
# pytest argument goes with it.
# TESTS_IMAGE (with TESTS_VENV, a .venv built for that image) runs the Python
# inside that image, on the database container's own network; otherwise
# `poetry run` on this machine. Exit 1: a failure, or a file that was not run.
set -euo pipefail
# git here never fetches what this partial clone lacks (D-1369)
export GIT_NO_LAZY_FETCH=1
here="$(cd "$(dirname "$0")" && pwd)"
start="$PWD"
cd "$here/.."

for name in CI GITHUB_ACTIONS GITHUB_RUN_ID; do
    if [ -n "${!name:-}" ]; then
        echo "refused: $name is set; a CI run uses the hosted job" >&2
        exit 2
    fi
done

container="starter-identity-local-$$"
clone=""
cleanup() {
    docker rm -f "$container" "$container-tests" >/dev/null 2>&1 || true
    if [ -n "$clone" ]; then rm -rf "$clone"; fi
}
trap cleanup EXIT

if [ "${1:-}" = "--at" ]; then
    commit="$(git rev-parse --verify "${2:?--at needs a commit}^{commit}")"
    shift 2
    clone="$(mktemp -d "${TMPDIR:-/tmp}/identity-at.XXXXXXXX")"
    git clone -q --shared --no-checkout . "$clone"
    git -C "$clone" checkout -q "$commit"
    if [ ! -f "$clone/tests/identity_run.py" ]; then
        echo "refused: $commit has no declared local mode (tests/identity_run.py)" >&2
        exit 2
    fi
    cd "$clone"
    echo "files of commit $commit"
fi
tree="$PWD"

result=""
if [ "${1:-}" = "--result" ]; then
    result="${2:?--result needs a file}"
    case "$result" in /*) ;; *) result="$start/$result" ;; esac
    shift 2
    if [ -n "$(git status --porcelain --untracked-files=all)" ]; then
        echo "refused: a marked result needs a clean tree or --at" >&2
        exit 2
    fi
    # an older result must not outlive a run that is refused
    rm -f "$result"
    if [ $# -gt 0 ] || [ -n "${PYTEST_ADDOPTS:-}${PYTEST_PLUGINS:-}" ]; then
        echo "refused: --result takes no pytest argument (nor PYTEST_ADDOPTS or" \
            "PYTEST_PLUGINS): a result is every test of the files" >&2
        exit 2
    fi
    set -- --junitxml=.identity-result.xml
fi
# what is tested is what is here now; it is checked again before the mark
tested="$(git rev-parse HEAD)"

docker run -d --name "$container" -p 127.0.0.1:0:5432 \
    --cpus 1 --memory 2g \
    -e PGDATA=/pgdata -e POSTGRES_HOST_AUTH_METHOD=trust \
    -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=starter_test \
    -v "$tree/scripts/dev-db-init.sh:/docker-entrypoint-initdb.d/init.sh:ro" \
    postgres:16 >/dev/null

# The init script runs on a server without TCP, so this answers only after it.
ready=""
for _ in $(seq 1 120); do
    if docker exec "$container" psql -h 127.0.0.1 -U postgres -d starter_test \
        -qc 'select 1' >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
[ -n "$ready" ] || { echo "the database did not start" >&2; exit 1; }
if [ -n "${TESTS_IMAGE:-}" ]; then
    port=5432
    root=/w
else
    port="$(docker port "$container" 5432/tcp | head -1 | sed 's/.*://')"
    root="$tree"
fi

export DOTMAC_IDENTITY_LOCAL_RUN=1 COMPOSE_PROJECT_NAME=starter-identity-local
export TEST_DB_PORT="$port" TEST_DB_NAME=starter_test
base="postgresql+psycopg://"
export TEST_DATABASE_URL="${base}app_user:app_user@localhost:$port/starter_test"
export TEST_PLATFORM_DATABASE_URL="${base}platform_api:platform_api@localhost:$port/starter_test"
export TEST_MIGRATION_DATABASE_URL="${base}postgres:postgres@localhost:$port/starter_test"

for kind in reference graph installed; do
    upper="$(echo "$kind" | tr '[:lower:]' '[:upper:]')"
    database="starter_identity_${kind}_local"
    docker exec "$container" createdb -U postgres --template=template0 \
        --owner=app_admin "$database"
    export "IDENTITY_${upper}_DB_NAME=$database"
    export "IDENTITY_${upper}_DATABASE_URL=${base}app_admin@localhost:$port/$database"
done

# This tree's own packages, never another checkout's editable install.
path="$root"
for source in packages/*/src; do path="$path:$root/$source"; done

run() {
    if [ -z "${TESTS_IMAGE:-}" ]; then
        PYTHONPATH="$path" poetry run python "$@"
        return
    fi
    local names
    names="$(env | sed -nE 's/^((TEST|IDENTITY|DOTMAC|COMPOSE)_[A-Z_]*|MIGRATION_DATABASE_URL|DATABASE_URL)=.*/-e \1/p')"
    # shellcheck disable=SC2086  # one -e NAME per variable
    docker run --rm --name "$container-tests" --network "container:$container" \
        --cpus 1 --memory 3g -u "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$tree:/w" -v "${TESTS_VENV:?TESTS_IMAGE needs TESTS_VENV}:/w/.venv:ro" \
        -w /w -e PYTHONPATH="$path" -e PYTHONDONTWRITEBYTECODE=1 $names \
        "$TESTS_IMAGE" /w/.venv/bin/python "$@"
}

MIGRATION_DATABASE_URL="$TEST_MIGRATION_DATABASE_URL" \
    DATABASE_URL="$TEST_MIGRATION_DATABASE_URL" run -m alembic upgrade heads
MIGRATION_DATABASE_URL="$IDENTITY_REFERENCE_DATABASE_URL" \
    DATABASE_URL="$IDENTITY_REFERENCE_DATABASE_URL" run -m alembic upgrade heads

files=()
not_run=()
wanted() {
    if [ -f "$2" ]; then files+=("$2"); else not_run+=("$1: not in this commit: $2"); fi
}
for name in identity_provisioning platform_session_provenance identity_storage \
    identity_history_composed_graph credential_tenant_key identity_history \
    identity_history_verification; do
    wanted "not run" "tests/test_$name.py"
done
pdf=tests/test_document_issue_files_e2e.py
if run -c 'import weasyprint' >/dev/null 2>&1; then
    wanted "not run" "$pdf"
else
    not_run+=("not run: needs Pango: $pdf")
fi

status=0
run -m pytest -o addopts= -p no:cacheprovider -q -rfEs "${files[@]}" "$@" || status=$?
if [ -n "$result" ]; then
    # the three files the run itself writes, by exact path, are not changes to
    # what was tested
    changed="$(git status --porcelain --untracked-files=all -- . \
        ':(exclude,top,literal).identity-result.xml' \
        ':(exclude,top,literal)identity-membership-cleanup.json' \
        ':(exclude,top,literal)identity-reference-catalog.json')"
    if [ "$(git rev-parse HEAD)" != "$tested" ] || [ -n "$changed" ]; then
        rm -f "$tree/.identity-result.xml"
        echo "refused: the commit or the tree changed during the run; no result" >&2
        exit 2
    fi
    python3 -I - "$tree/.identity-result.xml" "$result" "$tested" <<'PY'
import sys
import xml.etree.ElementTree as ET

source, target, commit = sys.argv[1:]
report = ET.parse(source)
for suite in report.getroot().iter("testsuite"):
    properties = suite.find("properties")
    if properties is None:
        properties = ET.Element("properties")
        suite.insert(0, properties)
    ET.SubElement(properties, "property", name="commit", value=commit)
report.write(target)
PY
    rm -f "$tree/.identity-result.xml"
fi
if [ "${#not_run[@]}" -gt 0 ]; then
    printf '%s\n' "${not_run[@]}"
    [ "$status" -ne 0 ] || status=1
fi
exit "$status"
