#!/usr/bin/env bash
# The connector against a real RouterOS (CHR, free licence, no account) in
# Docker. Everything it creates has this prefix and is removed afterwards.
#   CHR_WORK=<directory for the image> PYTEST="python -m pytest" run.sh
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
work="${CHR_WORK:?a directory for the image and its disk}"
prefix="${CHR_PREFIX:-chr-test}"
version="${CHR_VERSION:-7.24.8}"
base_port="${CHR_BASE_PORT:-28000}"
pytest="${PYTEST:-python -m pytest}"
image="${prefix}-qemu:1"
name="${prefix}-router"

image_file="chr-${version}-arm64.img"
if [ ! -f "$work/$image_file" ]; then
  curl -sS --max-time 600 -o "$work/chr.zip" \
    "https://download.mikrotik.com/routeros/${version}/${image_file}.zip"
  unzip -o -q "$work/chr.zip" -d "$work"
fi
cp "$work/$image_file" "$work/disk.img" # a clean router every run
docker build -q -t "$image" "$here" >/dev/null

cleanup() { docker rm -f -v "$name" >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup

publish=()
forward=""
for pair in 8728:728 8729:729 80:80 443:443 22:22; do
  inside="${pair%%:*}"
  outside=$((base_port + ${pair##*:}))
  publish+=(-p "127.0.0.1:${outside}:${inside}")
  forward="${forward},hostfwd=tcp::${inside}-:${inside}"
done
docker run -d --name "$name" -v "$work:/chr" "${publish[@]}" "$image" \
  qemu-system-aarch64 -machine virt -cpu cortex-a72 -smp 2 -m 512 -display none \
  -bios /usr/share/qemu-efi-aarch64/QEMU_EFI.fd \
  -drive file=/chr/disk.img,format=raw,if=none,id=d0 -device virtio-blk-pci,drive=d0 \
  -netdev "user,id=n0${forward}" -device virtio-net-pci,netdev=n0,romfile= >/dev/null

CHR_BASE_PORT="$base_port" $pytest "$here/../test_real_router.py" "$@"
