#!/usr/bin/env bash
# script-kind: developer-check
# The tests that need Docker images the CI runner does not hold.
set -euo pipefail
cd "$(dirname "$0")/../../../"
pytest="${PYTEST:-poetry run pytest}"
# the images the files ask for, read from where the tests name them
for image in postgres:16 mongo:4.4; do docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"; done
printf 'FROM alpine\nRUN apk add --no-cache openssh-server python3\n' |
  docker build -q -t "${DOTMAC_SSHD_IMAGE:-dmbk-test-sshd:local}" - >/dev/null
# `age` and the registry and cosign images are not fetched here: REQUIRE makes a
# missing one a failure that names itself
DOTMAC_REQUIRE_DOCKER=1 $pytest tests/unit/test_*docker*.py -rs "$@"
