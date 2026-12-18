# WHMCS provisioning connector

Dotmac Integrator loads this ingress-only connector through its connector
entry point. It accepts the signed WHMCS provisioning outcome used by Sub
#3978 and emits the same `sales.whmcs_provisioning.receive.v1` capability
without a provider-specific route in a core app.

- The sender POSTs JSON with client, service and product IDs, a
  `succeeded` or `failed` outcome, and a timezone-aware occurrence time.
- `X-Dotmac-Delivery` carries the stable delivery ID.
  `X-Dotmac-Signature` is `sha256=` followed by the hex HMAC-SHA256 of
  the UTF-8 delivery ID, a period, and the exact body bytes.
- The installation references `webhook_signing_secret`. The connector
  performs no network calls and owns no database or provisioning policy.
  Integrator commits and deduplicates the normalized observation before
  acknowledging the sender.

Publish and pin this package before binding it in the Integrator deployment.
Bind the capability to the Starter-side consumer, verify replay and failure
recovery in staging, then switch the WHMCS sender to Integrator. Retire the
direct Sub callback when that switch is proven.
