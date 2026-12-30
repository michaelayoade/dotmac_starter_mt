# dotmac-connector-snmp

Reads a device over SNMP v3 (or v2c where a device has nothing better). There is
no code in it that writes. Only addresses inside the connection's network
targets are asked, over UDP.

Uses `pysnmp` (LeXtudio, BSD-2-Clause; 7.1.38 released 18 December 2026).
