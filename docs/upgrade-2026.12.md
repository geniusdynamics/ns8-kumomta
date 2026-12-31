# KumoMTA 2026.12.14 upgrade

This pin covers both `kumod` and `tsa-daemon`. The
[upstream release notes](https://docs.kumomta.com/changelog/2026.12.14-73ab3827/)
cover additional changes. The GHCR image is available for Linux amd64 and
arm64.

- **Queue:** Back up the instance before upgrading. Stop kumod first if
  you need an exact copy of the queued messages. The module explicitly
  retains both `LocalDisk` spools at their existing paths. The new runtime
  logs a deprecation message for each spool but still opens it. A later
  spool migration will need its own plan; changing `kind` in place does
  not convert existing data.
- **DNS and TLS:** The module uses the default Hickory resolver and does
  not enable DANE. For a custom policy that enables DANE per path, also
  configure DNSSEC validation and call `kumo.dns.set_dane_enabled(true)`
  during `init`; the new release defers those paths without the global
  flag. Unbound is deprecated. A failed inbound STARTTLS handshake now
  closes the connection; a destination's MTA-STS or DANE policy cannot
  lower the configured TLS posture.
- **Retry and shaping:** Zero retry intervals are no longer accepted by
  kumod. If an older installation saved a zero retry interval, the module
  now loads it as its `20m` default so the existing queue can start. New
  requests to set a zero retry interval are rejected. Integer arguments
  reject fractions. In custom provider-block
  shaping automation, `SetConfig` now targets the MX site; use
  `SetDomainConfig` for the triggering domain or `SetProviderConfig`
  for the entire provider. The module does not generate those automations.
- **HTTP injection and monitoring:** The injection endpoint now returns
  HTTP `503` when its concurrent-request limit is reached. Retry those
  requests with backoff; monitor `httpinject_requests_in_flight` and
  `httpinject_requests_rejected_total`. Site names in metrics and `kcli`
  can change when MX hostname branches differ. Review dashboards, alerts
  and automation that match exact site names. The NS8 metrics target and
  authentication stay the same.
