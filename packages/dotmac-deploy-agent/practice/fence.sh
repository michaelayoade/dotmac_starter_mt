#!/bin/sh
# script-kind: developer-check
# On the practice server, after installing: nothing goes out except to itself
# and its containers. The control plane and the registry are on its own loopback,
# carried in by the tunnel. This is the practice machine's rule, not a server's.
set -eu
cat >/etc/dotmac-practice.nft <<'NFT'
table inet practice
delete table inet practice
table inet practice {
  chain output {
    type filter hook output priority 0; policy drop;
    oifname "lo" accept
    oifname "docker0" accept
    oifname "br-*" accept
    oifname "veth*" accept
    ct state established,related accept
    udp sport 68 udp dport 67 accept
  }
  chain forward {
    type filter hook forward priority 0; policy accept;
    iifname { "docker0", "br-*" } oifname != { "docker0", "br-*" } drop
  }
}
NFT
cat >/etc/systemd/system/dotmac-practice-fence.service <<'UNIT'
[Unit]
Description=Practice machine: no way out
Before=docker.service dotmac-deploy-agent.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/dotmac-practice.nft

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now dotmac-practice-fence.service
