#!/usr/bin/env bash
# GenieACS + MongoDB + two simulated devices in Docker, then the tests.
# Device 000000 stays up; device 000001 registers and is then stopped (offline).
# Every container and the network carry one prefix and are removed afterwards.
#
#   ./run.sh [pytest arguments]
#
# ACS_PREFIX, ACS_PORT, ACS_CWMP_PORT, ACS_FS_PORT, ACS_SIM_PORT and PYTEST
# (command) are overridable.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
p="${ACS_PREFIX:-acs-test}"
port="${ACS_PORT:-17557}"
cwmp_port="${ACS_CWMP_PORT:-17547}"
fs_port="${ACS_FS_PORT:-17567}"
sim_port="${ACS_SIM_PORT:-17577}"
server_image="${p}-genieacs:1.2.13"
sim_image="${p}-sim:0.9.0"
mongo_image="${ACS_MONGO_IMAGE:-mongo:4.4}"
names=("${p}-sim0" "${p}-sim1" "${p}-cwmp" "${p}-fs" "${p}-nbi" "${p}-mongo")

cleanup() {
  docker rm -f -v "${names[@]}" >/dev/null 2>&1 || true
  docker network rm "${p}-net" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

docker build -q -t "$server_image" -f "$here/genieacs.Dockerfile" "$here"
docker build -q --platform linux/amd64 -t "$sim_image" -f "$here/sim.Dockerfile" "$here"
docker network create "${p}-net" >/dev/null
docker run -d --name "${p}-mongo" --network "${p}-net" "$mongo_image" --quiet >/dev/null
env_db="GENIEACS_MONGODB_CONNECTION_URL=mongodb://${p}-mongo:27017/genieacs"
docker run -d --name "${p}-nbi" --network "${p}-net" -p "127.0.0.1:${port}:7557" \
  -e "$env_db" "$server_image" genieacs-nbi >/dev/null
# Short waits, so that a lost link and the server's own repeats show in a test.
docker run -d --name "${p}-cwmp" --network "${p}-net" -p "127.0.0.1:${cwmp_port}:7547" \
  -e "$env_db" -e GENIEACS_RETRY_DELAY=5 -e GENIEACS_SESSION_TIMEOUT=8 \
  "$server_image" genieacs-cwmp >/dev/null
docker run -d --name "${p}-fs" --network "${p}-net" -p "127.0.0.1:${fs_port}:7567" \
  -e "$env_db" "$server_image" genieacs-fs >/dev/null

for i in 0 1; do
  docker run -d --platform linux/amd64 --name "${p}-sim${i}" --network "${p}-net" \
    -p "127.0.0.1:$((sim_port + i)):7567" \
    -e "CR_HOST=${p}-sim${i}" -e INFORM_SECONDS=3600 "$sim_image" \
    genieacs-sim -u "http://${p}-cwmp:7547/" -s "$i" >/dev/null
done

url="http://127.0.0.1:${port}"
for _ in $(seq 1 120); do
  count=$(curl -sf "$url/devices?projection=_id" | grep -c '"_id"' || true)
  [ "$count" = "2" ] && break
  sleep 2
done
[ "${count:-0}" = "2" ] || { echo "devices did not register" >&2; exit 1; }
# Read each device's data model once, as a server in service has.
for i in 0 1; do
  curl -sf -X POST "$url/devices/202BC1-BM632w-00000${i}/tasks?connection_request&timeout=10000" \
    -d '{"name":"refreshObject","objectName":"InternetGatewayDevice"}' >/dev/null
done
docker stop "${p}-sim1" >/dev/null

ACS_TEST_URL="$url" ACS_TEST_SIM="http://127.0.0.1:${sim_port}" \
  ACS_TEST_FS_PORT="$fs_port" ACS_TEST_CWMP_PORT="$cwmp_port" ${PYTEST:-python -m pytest} "$here/.." "$@"
