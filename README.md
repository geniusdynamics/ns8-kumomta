# ns8-kumomta

[KumoMTA](https://docs.kumomta.com/) for [NethServer 8](https://github.com/NethServer/ns8-core):
a high performance outbound and inbound mail transfer agent, relay and
smarthost. KumoMTA has no web interface of its own: the NS8 module UI is
its administration interface.

- SMTP listeners: inbound (MX, port 25) and submission (STARTTLS + SMTP
  AUTH, port 587), both optional and on configurable ports
- relaying for trusted networks, authenticated clients and, optionally,
  the whole cluster (NS8 smarthost provider)
- sending domains with DKIM signing, key generation and the DNS TXT record
  to publish
- inbound routes: domains accepted from anyone and relayed to an internal
  server
- optional upstream smarthost with authentication
- traffic shaping per destination, over the KumoMTA default rules
- optional webhook of the delivery log records, with an HMAC-SHA256
  signature
- **sending platforms**: integration credentials separate from the admin
  user, HTTPS injection API (`/api/inject/v1`) and domain management API
  (`/api/v1/domains`) through Traefik, customer domains with DKIM keys,
  DNS records and validation, tenants and campaigns, bounce
  classification, return path and feedback-loop domain
- optional **OpenBao / Vault** key sources for the secrets, with a copy
  back to local storage before turning it off
- optional **sink mode** for testing: accept and discard all outbound mail
- live views: queue summary, top destinations, delivery statistics, recent
  bounces and deliveries
- optional Prometheus metrics route through Traefik, behind authentication
- **sending IPs** with overall and per-provider limits per IP (per minute,
  hour, day, connections), from KumoMTA's egress sources and named
  throttles
- optional **multi-node cluster**: shared throttles and connection limits
  in a Valkey or Redis store (ns8-valkey, or your own, Redis Cluster
  included), and the traffic shaping automation daemon (tsa-daemon) fed
  by every instance; local throttles with a warning when the store is
  down

## Documentation

Start with the deployment guides:

- [docs/architecture.md](docs/architecture.md): how KumoMTA connects to
  ns8-valkey, ns8-openbao, ns8-nats, ns8-kafka, ns8-seaweedfs, ns8-idp,
  ns8-parsedmarc, ns8-dnshelper and Traefik: diagrams of the mail, event,
  archive and secrets flows, deployment profiles, networks, authorizations
- [docs/security.md](docs/security.md): trust boundaries, credential
  lifecycle per link, network exposure, dashboard SSO, known weaknesses,
  hardening checklist
- [docs/operations.md](docs/operations.md): install order, setup recipes
  per profile, upgrades, backup and restore order, monitoring, routine tasks
- [docs/dependencies.md](docs/dependencies.md): startup sequence and what
  happens when each companion module is down or fails
- [docs/shared-mail-scanners.md](docs/shared-mail-scanners.md): existing
  Rspamd integration and proposed standalone Rspamd and ClamAV provider contracts

Configure [submission guardrails](docs/submission-guardrails.md) for customer
traffic and review the [sending platform responsibilities](docs/platform-responsibilities.md).

Feature reference:

- [docs/integration.md](docs/integration.md): integrating a sending
  platform: SMTP or HTTP injection, credentials, tenants and campaigns
- [docs/domains-and-dkim.md](docs/domains-and-dkim.md): sending domains,
  DKIM, DNS records, validation and status
- [docs/dns-automation.md](docs/dns-automation.md): DNS records written at
  the DNS host through ns8-dnshelper by this module and the rest of the mail
  stack (mailcow, Carbonio, Postal, parsedmarc), ns8-dnsapi for a client
  portal, ACME DNS-01
- [docs/webhooks.md](docs/webhooks.md): event types, payload, signature
- [docs/events.md](docs/events.md): event streaming of the log records to
  ns8-nats (JetStream) and ns8-kafka: modes, subjects and topic, credentials,
  back-pressure, sample consumers
- [docs/api.md](docs/api.md): reference of the HTTPS API and the actions,
  with curl examples
- [docs/sink-mode.md](docs/sink-mode.md): sink mode for testing
- [docs/openbao.md](docs/openbao.md): OpenBao/Vault secrets, turning OpenBao off
- [docs/cluster.md](docs/cluster.md): multi-node cluster, shared throttle
  store, traffic shaping automation, DKIM keys, failure modes
- [docs/sending-ips.md](docs/sending-ips.md): sending IPs, overall and
  per-provider limits per IP
- [docs/forwarding.md](docs/forwarding.md): forwarding mail of domains
  without mailboxes to verified external inboxes: address rules, SRS,
  DMARC, ARC, confirmation links
- [docs/inbound-api.md](docs/inbound-api.md): rules that store messages or
  post them to an application as signed webhook events; the HTTPS API for
  addresses, destinations, messages and webhooks
- [docs/masked-addresses.md](docs/masked-addresses.md): masked addresses
  that hide the real inbox, with replies through the masked address
- [docs/parsedmarc.md](docs/parsedmarc.md): DMARC and TLS reports handed to
  ns8-parsedmarc, report addresses in the DNS records, tenant domain sync
- [docs/deliverability-monitoring.md](docs/deliverability-monitoring.md):
  design of the reputation monitoring of the module (Microsoft SNDS and
  JMRP, Gmail Postmaster, blocklists, alerts)
- [docs/deliverability-toolkit.md](docs/deliverability-toolkit.md): how to
  build a full deliverability suite feature by feature: sources, programs,
  tools, libraries, automation, and what belongs in the customer portal
- [docs/inbound-routing.md](docs/inbound-routing.md): design of inbound
  routing, and its implementation status

## Install

    add-module ghcr.io/geniusdynamics/kumomta:latest 1

The output returns the instance name, for example `kumomta1`.

## Configure

Every `configure-module` field is optional: a missing field keeps its
current value, so each UI page sends only its own fields. The first call
needs `hostname`.

```
api-cli run configure-module --agent module/kumomta1 --data - <<EOF
{
  "hostname": "mx.example.org",
  "lets_encrypt": false,
  "inbound_enabled": true,
  "inbound_port": 25,
  "submission_enabled": true,
  "submission_port": 587,
  "relay_networks": ["192.168.1.0/24"],
  "cluster_relay": true,
  "smtp_users": [{"username": "app1", "password": "Secret,1234"}],
  "domains": [{"domain": "example.org", "selector": "kumo1"}],
  "inbound_routes": [{"domain": "example.org", "host": "10.5.4.1", "port": 25}],
  "smarthost_enabled": false,
  "shaping": [{"domain": "gmail.com", "connection_limit": 5, "max_message_rate": "100/min"}],
  "retry_interval": "20m",
  "max_age": "5d"
}
EOF
```

See `imageroot/actions/configure-module/validate-input.json` for every
field. Secrets (`smtp_users[].password`, `smarthost_password`,
`webhook_token`, `webhook_signing_secret`, `vault_token`,
`metrics_password`, `integrations[].password`) are write only:
`get-configuration` returns `*_set` markers instead, and SMTP user
passwords are kept as salted SHA-256 hashes.

Integration settings: `integrations`, `api_host`, `api_allowlist`,
`require_verified_domains`, `spf_include`, `bounce_domain`,
`webhook_signing_secret` (see [docs/api.md](docs/api.md)).

Forwarding settings: `srs_domain`, `forward_arc_domain`,
`forward_max_received` (see [docs/forwarding.md](docs/forwarding.md)),
`reply_domain` ([docs/masked-addresses.md](docs/masked-addresses.md)),
`inbound_retention_days`, `inbound_max_attachment_mb`, `inbound_spam_check`
([docs/inbound-api.md](docs/inbound-api.md)), `dmarc_reports_address`,
`tls_reports_address`, `parsedmarc_module`
([docs/parsedmarc.md](docs/parsedmarc.md)).
Event streaming settings: `events_mode` (`off`, `nimble`, `ultimate`),
`events_nats`, `events_nats_types`, `events_nats_max_age_hours`,
`events_kafka`, `events_kafka_mode` (`bridged`, `direct`),
`events_kafka_topic`, `events_kafka_retention_hours`
(see [docs/events.md](docs/events.md)).
The rules and destinations are not `configure-module` fields: they have
their own actions.

Other actions:

| Action | Role | Purpose |
|---|---|---|
| `get-configuration` | reader | settings, DKIM TXT records, no secrets |
| `get-queue-status` | reader | totals, scheduled messages by domain, delivery counters by destination |
| `list-recent-events` | reader | recent bounces, deferrals, expirations and deliveries from the logs |
| `list-openbao-servers` | reader | OpenBao instances published in the cluster |
| `get-openbao-client-status` | reader | provisioned OpenBao client: approval status, effective backend, token times (no token) |
| `request-openbao-access` | admin | ask the ns8-openbao instance for access (and the cluster group); provisions at once when approved |
| `generate-dkim-key` | admin | generate or rotate a DKIM key, or move a local key to OpenBao |
| `list-domains` | reader | sending domains, owner, DNS status, records to publish |
| `add-domain` | admin | add a sending domain (optionally owned by an integration), generate or import its DKIM key |
| `validate-domain` | admin | check the DNS of one or all sending domains: pending, verified, failed |
| `remove-domain` | admin | remove a sending domain and its local key |
| `list-openbao-only-secrets` | reader | secrets that exist only in OpenBao, and whether the token reads them (no values) |
| `copy-openbao-to-local` | admin | copy those secrets to local 0600 files before turning OpenBao off |
| `set-peer-access` | admin | grant or revoke an installed peer's access to this instance's DKIM keys and cluster settings |
| `reveal-dkim-key` | clusterpeer with source approval | DKIM key of a configured domain and selector |
| `reveal-cluster-settings` | clusterpeer with source approval | cluster store settings, including the password of a manual store |
| `list-inbound-rules` | reader | forwarding rules of the alias domains, with their state |
| `add-inbound-rule` | admin | add an address rule: exact, prefix, suffix or catch-all; forward, relay, reject or drop |
| `update-inbound-rule` | admin | change, enable or disable a rule |
| `remove-inbound-rule` | admin | remove a rule |
| `list-destinations` | reader | forwarding destinations and their confirmation status |
| `add-destination` | admin | add an external address and send its confirmation link |
| `resend-destination-confirmation` | admin | send a new confirmation link |
| `confirm-destination` | admin | confirm a destination without the link |
| `remove-destination` | admin | remove a destination no rule uses |
| `list-inbound-webhooks` | reader | inbound webhook endpoints, without their secrets |
| `add-inbound-webhook` | admin | add an endpoint; returns its signing secret once |
| `update-inbound-webhook` | admin | change an endpoint, rotate its secret |
| `remove-inbound-webhook` | admin | remove an endpoint no rule uses |
| `list-inbound-webhook-deliveries` | reader | webhook and ns8-parsedmarc deliveries with their status |
| `replay-inbound-webhook-delivery` | admin | send a delivery again |
| `query-inbound-messages` | admin | stored inbound messages |
| `fetch-inbound-message` | admin | a stored message, parsed |
| `delete-inbound-message` | admin | delete a stored message |
| `list-parsedmarc-modules` | reader | ns8-parsedmarc instances of the cluster |
| `list-nats-modules`, `list-kafka-modules` | reader | ns8-nats and ns8-kafka instances of the event streaming |

`configure-module` returns `{"warnings": [...]}`: `cluster_degraded` while
a clustered instance uses local throttles, `sink_mode_enabled`
while sink mode is on, `openbao_items_unavailable` (with the item names)
when OpenBao is turned off while secrets exist only there,
`events_grant_failed`, `events_grant_invalid`, `events_provider_not_found`
or `events_kafka_mechanism_unsupported` (with the instance) when the event
streaming credentials could not be granted, `openbao_client_pending`,
`openbao_client_dropped` or `openbao_migration_incomplete` for the
provisioned OpenBao client ([docs/openbao.md](docs/openbao.md)).

## Design

### Rootless, with the network of the host

The module is rootless, like ns8-mail. NS8 sets
`net.ipv4.ip_unprivileged_port_start=23`, so the module user binds 25, 465
and 587 itself. kumod runs with `--network=host`: it sees the real client
addresses, which relaying decisions and logs need, with neither pasta nor a
slirp4netns port handler involved. Nothing requires root: kumod runs as the
`kumod` user of the image, mapped to the module user with
`--userns=keep-id:uid=999,gid=999`, so it reads the 0600 secrets of the
state directory and owns its spool.

The KumoMTA HTTP API listens on `127.0.0.1:${TCP_PORT}` only. Its ACL
(`acl.toml`) replaces the product default: no address is trusted, every
request needs HTTP basic authentication. The module actions use their own
credentials (0600, `state/secrets/api.env`).

### Ports and other mail modules

The listener ports are configurable and the inbound listener is optional,
so KumoMTA can run as an outbound-only relay on a non-standard submission
port next to another MTA. `configure-module` refuses a port that another
NS8 mail module of the node uses (ns8-mail, ns8-mailcow, ns8-postal,
another kumomta), or that another service holds. The enabled ports are
opened with `add-public-service` (`node:fwadm`).

Port 465 (implicit TLS, SMTPS) is not offered yet. KumoMTA added it on
2026-10-16 (commit `7ac08291`, "smtp_server: Add implicit TLS listener
mode", issues #199 and #200): `kumo.start_esmtp_listener` takes
`tls_mode = 'ImplicitTls'` (and `kumo.make_egress_path` the same option for
outbound SMTPS). The reference pages carry `since('dev')` and the entry is
in `docs/changelog/main.md`, the unreleased changelog: the newest stable
release, `2026.09.29-b90d8bc1`, predates it, and ghcr.io has no newer dated
tag, only the floating `main`/`dev`/`latest` and per-commit `sha-*`
images. The module does not run development builds, so the Settings page
shows the 465 listener as a disabled option until a stable release brings
`tls_mode`; then the listener needs the pin upgrade, a third optional
listener in `INIT.listeners` with `tls_mode`, its firewall port and the
same port conflict check as 25 and 587.

### Sending platforms

An integration credential (Integrations page, `integrations` of
`configure-module`) is a user name and a password with scopes: `inject`
(HTTP injection), `smtp` (SMTP AUTH) and `domains` (domain API), an
optional tenant and sending rate. Its salted SHA-256 hash is in
`state/secrets/integrations.*` (0600); kumod checks it in
`http_server_validate_auth_basic` and `smtp_server_auth_plain`, and the
rendered `acl.toml` grants it `/api/inject` only. The `ns8-admin` user of
the module stays on the loopback.

With `api_host`, `configure-module` publishes two Traefik routes on that
host name, HTTPS only: `/api/inject` to kumod and `/api/v1` to
`kumomta-api.service`, a small Python daemon on the second TCP port of the
module (127.0.0.1) that serves the domain API with the same credentials.
The daemon, the domain actions and `configure-module` share the settings
under a file lock; a change re-renders the policy and bumps the
configuration epoch.

Messages of an integration must come `From:` a sending domain of the MTA,
owned by it or by the administrator, and verified (DKIM and SPF found in
the DNS) while `require_verified_domains` is on. `X-Tenant` and
`X-Campaign` set the KumoMTA tenant and campaign (per-customer queues), a
tenant bound to the credential wins, a multi-tenant credential may name
only tenants within its `tenant_prefix`, and `max_message_rate` throttles
the tenant (each tenant of a multi-tenant credential). `max_domains` caps
the domains a credential adds through the API (0, the default, for no
limit). The log records and the webhook carry `meta.tenant`,
`meta.campaign` and the per-recipient injection `metadata` (`meta.extra`),
with the IANA `bounce_classification`. With `bounce_domain`, the inbound
listener accepts mail for it and for `bounces.<sending domain>` and logs
DSNs and ARF reports as `OOB` and `Feedback` records instead of relaying
them. See [docs/integration.md](docs/integration.md).

### Configuration and reload

`configure-module` stores the settings in `state/settings.json` (no
secrets) and renders the KumoMTA policy in `state/kumomta`, mounted on
`/opt/kumomta/etc/policy`:

| File | Content |
|---|---|
| `init.lua` | the policy: listeners, HTTP API, ACL, SMTP AUTH, relaying, DKIM signing, queues, egress paths, webhook; generated `INIT` and `KEYS` tables |
| `acl.toml` | HTTP API access control |
| `listener_domains.toml` | inbound domains (`relay_to`), format of `policy-extras.listener_domains` |
| `relay_hosts.toml` | trusted networks |
| `sources.toml` | egress source and pool, format of `policy-extras.sources` |
| `dkim_data.toml` | DKIM signing data, format of `policy-extras.dkim_sign` (plus `vault_key`) |
| `queues.toml` | retention, inbound routes, smarthost |
| `shaping.toml` | per-destination limits, merged over the KumoMTA `shaping.toml` |
| `webhook.toml` | webhook URL, token and signature flags |
| `platform.toml` | domain policy of the integrations, bounce and feedback domains |

The data files are read through `kumo.memoize` with
`invalidate_with_epoch`. After a change the module bumps the KumoMTA
configuration epoch (`POST /api/admin/bump-config-epoch`): the new settings
apply to the next sessions and queues. Changes to the `init` settings,
the OpenBao environment or the [sending IP pool](docs/sending-ips.md)
restart kumod. The module tracks these settings in a hash. The unit reports
ready once the HTTP API responds and the SMTP listeners return a 220 banner.

### TLS

Like ns8-mail: the certificate of the host name comes from Traefik
(`traefik@node:fulladm`) through the core `get-certificate` helper into
`state/tls`, with a self-signed certificate until Traefik has one. With
`lets_encrypt` the module requests it with `set-certificate`; the
`certificate-changed` event replaces the files and KumoMTA re-reads them.

### OpenBao / Vault

The OpenBao page turns on KumoMTA key sources from a KV v2 store, OpenBao
or Vault, with a pasted token or a token provisioned by an ns8-openbao
instance (`vault_auth` `provisioned`). The pasted `VAULT_ADDR` and
`VAULT_TOKEN` are stored in `state/openbao.env` (0600); the provisioned
token in `state/openbao-client/` (0600, not backed up). The pair in effect
is written to `state/openbao-kumod.env` (0600) and loaded by
`kumomta.service` with `EnvironmentFile=-%S/state/openbao-kumod.env`; the
tokens are never written in the policy nor returned by `get-configuration`
(`vault_token_set` instead).
With OpenBao on, the policy renders vault blocks (`vault_mount`,
`vault_path`, optional `vault_key`) for:

- DKIM private keys: `<path>/dkim/<domain>/<selector>`
- the smarthost password: `<path>/smarthost`
- the webhook bearer token: `<path>/webhook`

When the UI receives a new secret it writes it to OpenBao itself (the
token then needs write access to the path); `generate-dkim-key` generates a
key in OpenBao or moves the local one there, so the private key leaves the
volume. With OpenBao off, the same secrets are local 0600 files. The
module's own credentials (HTTP API, SMTP AUTH hashes, metrics password)
stay local: the module must keep working when OpenBao is unreachable.

Turning OpenBao off leaves the secrets that exist only in OpenBao behind:
`list-openbao-only-secrets` (reader, names and paths only) lists them, and
the UI shows them in a warning before saving. It offers to copy them back
to local 0600 files first with `copy-openbao-to-local`, when the token can
still read them, or to turn OpenBao off anyway. `configure-module` returns
an `openbao_items_unavailable` warning with the same list. See
[docs/openbao.md](docs/openbao.md).

[geniusdynamics/ns8-openbao](https://github.com/geniusdynamics/ns8-openbao)
publishes `module/<id>/srv/http/openbao` when its "Cluster network API"
is enabled. The OpenBao page offers two choices: "OpenBao of this
cluster" (a list of those instances, the first one by default) and
"Other OpenBao or Vault" (any URL). An openbao instance of the cluster
without that API is named on the page with the setting to turn on, since
it cannot be reached from the other nodes until then.

### Cluster smarthost

The core "Email notifications" settings (`cluster/get-smarthost`) list the
modules publishing `module/<id>/srv/tcp/submission`, and configure the
chosen one with its host, port 25, no TLS and no authentication. With
`cluster_relay` the module publishes that key with the VPN address of the
node and trusts the cluster network for relaying. This works only with the
inbound listener on port 25; in outbound-only mode or on another port the
key is removed, since the core would configure a port nobody listens on.
Other applications can use the same address, or a submission user.

The cluster relay is on by default. The "Offer as smarthost to the
cluster" toggle of the Settings page (`"cluster_relay": false`) turns it
off: the cluster network leaves `relay_hosts.toml` and the
`srv/tcp/submission` key is deleted, so `cluster/get-smarthost` no longer
lists the module and unauthenticated mail from the cluster addresses can
only reach the inbound domains.

### Loopback trust

Clients connecting from the loopback of the node (`127.0.0.0/8`, `::1`)
relay without SMTP AUTH by default, like the trusted networks: other
services of the host can send through the MTA. The "Trust the loopback"
toggle of the Settings page (`"trust_loopback": false`) removes the
loopback from `relay_hosts.toml`; those clients then need a submission
user or an integration credential to relay, and can still deliver to the
inbound domains. The module's own HTTP API user is not affected.

### Sink mode (testing)

`"sink_enabled": true` (Settings, "Sink mode (testing)", off by default)
makes KumoMTA accept every message and discard it instead of delivering
it, like the KumoMTA
[smart-sink example](https://github.com/KumoCorp/kumomta/tree/main/examples/smart-sink-docker):
every scheduled queue gets a `custom_lua` delivery protocol that logs a
`Delivery` record. A recipient local part containing `tempfail` or
`permfail` simulates a deferral or a bounce. While it is on, the UI shows
a warning banner on every page and `get-configuration` returns a
`sink_mode_enabled` warning. See [docs/sink-mode.md](docs/sink-mode.md).

### Prometheus metrics

With `metrics_host` (Settings, "Prometheus metrics"), `configure-module`
publishes `https://<metrics_host>/metrics` (and `/metrics.json`) through
Traefik. kumod requires the HTTP basic credentials of the `metrics` user
(`metrics_password`, at least 12 characters). kumod answers 401 without a
`WWW-Authenticate` challenge, so the route adds one: a browser asks for
the user and password instead of showing `<Unauthenticated> ... not
permitted GET`. The Status page links to the URL.

`metrics_public` (on by default, "Allow access from the internet") keeps
the route reachable from anywhere. Off, the route is limited to private
networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`,
`100.64.0.0/10`, `fc00::/7`, loopback), the cluster network and
`metrics_allowlist`. With it on, a non-empty `metrics_allowlist` limits
the route to those networks. The password is required in every case.

The same metrics reach the NS8 metrics stack without any scrape target:
`imageroot/bin/export-metrics`, run every five minutes by
`refresh-module-metrics.timer`, reads `http://127.0.0.1:${TCP_PORT}/metrics`
with the `metrics` credentials from `state/secrets/metrics_password` and
prints the Prometheus text for `node_exporter`. It drops the metric families
whose names the node reserves (`node_`, `ns8_`, `go_`, `process_`), and prints
nothing when no metrics password is set. See
[docs/graylog.md](docs/graylog.md) for the log-shipping side.

### Zone health (dnshelper)

When `ns8-dnshelper` is installed, the module watches the MX, SPF, DKIM and
DMARC records of its sending domains and reads dnshelper's scheduled health
checks (`watch-records`, `get-zone-health`). The last known status is kept in
`state/zone-health.json` and returned by `get-configuration` as
`zone_health`: per zone `ok`, `warning`, `failed` or `unknown`, plus the node
DNS state (`unknown` is not a failure: nothing was checked yet, or the node
cannot reach DNS).

The `dnshelper-zone-health-changed` event refreshes it, and a `failed` or
`warning` zone is logged as a warning in the journal. Nothing is stopped
automatically: use the status to alert and decide, for example stop sending
for a domain whose MX or DKIM records are dead. Check it with:

```bash
runagent -m kumomta1 dnshelper-health status
```

### Live views

`get-queue-status` reads `/metrics.json` of the local API.
`list-recent-events` decodes the closed KumoMTA log segments (a segment
closes every minute) with the `tailer` tool of the image. Log segments are
kept 7 days (`kumomta-logs-cleanup.timer`).

### Event streaming

The log records can also go to the message brokers of the cluster: NATS
JetStream through ns8-nats (`nimble`, real-time triggers) and Kafka through
ns8-kafka (`ultimate`, long-term retention and analytics, archived to
ns8-seaweedfs by ns8-kafka). Each sink is a log hook of `init.lua` with its
own spooled queue (`ns8_nats.log_hook`, `ns8_kafka.log_hook`): a broker
outage keeps the records queued and retried, never blocks mail, and the
local disk logs stay on. The module gets its own client credentials from the
provider's `grant-client` action (`nats@any:natsclient`,
`kafka@any:kafkaclient`), keeps them in 0600 files or OpenBao, and revokes
them when they are no longer used. See [docs/events.md](docs/events.md).

### Backup

`state-include.conf` covers `settings.json`, `secrets/`, `openbao.env`,
`dkim/` (the integration credentials are under `secrets/`), the rendered
policy and the `kumomta-spool` volume. The spool uses the KumoMTA
`LocalDisk` backend (one file per message, no database to flush), so it
is copied as is; a message written during the backup may be missing from
it. Stop kumod first when an exact copy of the queue is needed. Restore
and clone call `configure-module` with every setting and `lets_encrypt`
off.

### Image

`ghcr.io/kumocorp/kumomta`, pinned to the newest stable release. KumoMTA
publishes dated stable releases (`2026.09.29-b90d8bc1`) matching its
GitHub releases; `latest`, `main` and `dev` are floating and are not used.
`renovate.json` compares these tags with a regex versioning. The module
ships no Redis: a cluster uses an external store (ns8-valkey or your own),
and tsa-daemon comes from the same KumoMTA image.

### Multi-node cluster

Optional, off by default. Every instance is a peer: a shared Valkey or
Redis store makes throttles and connection limits global, and each
instance can run tsa-daemon (`kumomta-tsa.service`, third TCP port, on the
cluster VPN address). Peers publish `module/<id>/srv/tcp/kumomta-cluster`
(no secrets) and the `kumomta-cluster-changed` event; ns8-valkey
credentials come from its `grant-client` action (`valkey@any:valkeyclient`),
a joining instance copies the settings of a peer after the source
administrator grants access on the Cluster page. A health check
falls back to local throttles, with a warning, when the store does not
answer. See [docs/cluster.md](docs/cluster.md).

### Companion modules

Every companion module is optional and none of them is needed for mail to
flow: the store falls back to local throttles, event records stay spooled
for 3 days, OpenBao secrets are read on use. The whole picture, with the
startup sequence and the failure behaviour of each dependency, is in
[docs/architecture.md](docs/architecture.md) and
[docs/dependencies.md](docs/dependencies.md).

## Uninstall

    remove-module --no-preserve kumomta1

## Testing

Test the module using the `test-module.sh` script:

    ./test-module.sh <NODE_ADDR> ghcr.io/geniusdynamics/kumomta:latest

The tests are made using [Robot Framework](https://robotframework.org/)

Unit and policy tests run without an NS8 node (Python 3.11+, Docker for the
policy tests, which start the pinned KumoMTA image):

    pip install cryptography jsonschema dnspython
    python3 -m unittest discover -s tests -p 'test_*.py' -v

The "Unit and policy tests" workflow runs them on every push.
