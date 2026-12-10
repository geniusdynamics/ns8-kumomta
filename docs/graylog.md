# Sending KumoMTA logs to Graylog

This module does not run a Graylog server. It can feed one in several ways, and
the choice belongs to the deployment. Graylog itself is external (or the
`ns8-graylog` module, which is a collector, on another node).

## 1. Kafka event streaming (recommended for a Graylog pipeline)

The module already streams events to `ns8-nats` and `ns8-kafka`
(`events_nats` / `events_kafka`, the `list-nats-modules` / `list-kafka-modules`
actions, and the `service-*-changed` event handlers). When Graylog is meant to
index the mail events:

- Keep the module streaming to **Kafka**.
- Point a Graylog **Kafka input** (Raw/Plaintext or GELF Kafka) at the Kafka
  bootstrap servers and the `kumomta.*` topics, with a dedicated read-only
  consumer group.
- Do not build a "push to Graylog" engine inside `ns8-kafka`: Kafka is a pull
  broker, and Graylog's Kafka transport already handles offsets, backpressure
  and restarts.
- `ns8-kafka` should publish its listener metadata (internal WireGuard
  address and external address) and issue a scoped consumer credential, so
  Graylog can discover and subscribe without the admin credentials.
- Kafka tiering to SeaweedFS is cold storage: Graylog cannot query segments
  already aged out; restore them only for compliance or forensics.

## 2. NATS only

Graylog has no native NATS input in core (the community plugin is legacy and
unmaintained). If the module streams only to NATS, bridge it to Kafka (or to
GELF HTTP) instead of expecting Graylog to consume NATS directly.

## 3. The NS8 cluster syslog forwarder

Every NS8 module writes its container logs to the cluster journal. Under
*Settings -> System Logs* in the cluster admin, the syslog forwarder can ship
all of them to an external syslog endpoint (TCP or UDP, RFC 3164 or 5424).
Point it at a Graylog **Syslog input**. This needs no per-module setting and
covers every installed module, at the cost of less structure than the Kafka
events.

## 4. A direct GELF HTTP log hook (optional, policy-level)

KumoMTA can define a log hook in Lua that POSTs to Graylog's GELF HTTP input
(`http://<graylog>:12201/gelf`). This is a policy change, not an NS8 setting:

- the hook lives in the rendered policy (`imageroot/templates/init.lua` by
  default);
- read the URL and any token from a 0600 file under `state/secrets`, never
  from the environment or the command line;
- keep a disk-backed retry (KumoMTA's spooled queue) so a Graylog outage does
  not block mail delivery;
- this module does not implement it: use Kafka (1) or syslog (3) unless you
  need Graylog's GELF extractors on the raw mail events.

## 5. What parsedmarc and checkdmarc do

- `ns8-parsedmarc` parses DMARC/TLS-RPT reports and can forward them to
  Graylog (GELF) or syslog natively. It is not a log shipper for KumoMTA's
  mail logs.
- `checkdmarc` validates SPF/DMARC/BIMI/MTA-STS/DNSSEC records and prints JSON
  or CSV: it is a checker, not a log collector.

## Metrics

Prometheus metrics are separate from logs: `imageroot/bin/export-metrics`
feeds the NS8 metrics stack, and the optional metrics route serves
`/metrics` through Traefik (see the README).
