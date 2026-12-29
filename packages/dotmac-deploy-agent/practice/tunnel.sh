#!/bin/sh
# script-kind: developer-check
# The only two things on the Mac the practice server can reach: the stand-in
# control plane (8127) and the practice registry (5055). Runs until stopped.
exec ssh -F "$HOME/.lima/dotmac-practice/ssh.config" -N \
  -o ControlMaster=no -o ControlPath=none -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=5 \
  -R 127.0.0.1:8127:127.0.0.1:8127 -R 127.0.0.1:5055:127.0.0.1:5055 \
  lima-dotmac-practice
