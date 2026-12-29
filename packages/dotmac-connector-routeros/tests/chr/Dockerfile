# Runs the RouterOS CHR image under emulation. The image itself is MikroTik's
# (free licence, no account); run.sh downloads it, nothing of it is in Git.
FROM debian:bookworm-slim
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends qemu-system-arm qemu-efi-aarch64 \
 && rm -rf /var/lib/apt/lists/*
