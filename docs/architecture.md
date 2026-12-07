# Architecture: KumoMTA and its companion modules

This page is the map of a KumoMTA deployment on NethServer 8: which modules
take part, what each one does, how mail, events, archives and secrets move
between them, on which network, and with which NS8 authorization. Every
companion module is optional: a single ns8-kumomta instance with nothing
else installed is a complete MTA.

Related pages:

- [security.md](security.md): trust boundaries, credentials, exposure,
  hardening checklist
- [operations.md](operations.md): install order, setup recipes per profile,
  upgrades, backup and restore, routine tasks
- [dependencies.md](dependencies.md): startup sequence and what happens when
  each dependency fails
- feature pages: [cluster.md](cluster.md), [events.md](events.md),
  [openbao.md](openbao.md), [parsedmarc.md](parsedmarc.md),
  [dns-automation.md](dns-automation.md), [webhooks.md](webhooks.md)

## Components

| Component | Module | Role in a KumoMTA deployment | Required |
|---|---|---|---|
| KumoMTA | ns8-kumomta (this module) | kumod (SMTP in and out, HTTP injection, spool, log records), `kumomta-api` (domain and inbound API of the integrations), optional `tsa-daemon` | yes |
| Shared throttle store | [ns8-valkey](https://github.com/geniusdynamics/ns8-valkey), or any Redis/Valkey | global throttles and connection limits of a multi-node cluster | multi-node only |
| Secrets store | [ns8-openbao](https://github.com/geniusdynamics/ns8-openbao), or any Vault KV v2 | DKIM private keys, smarthost password, webhook token, manual store password, event streaming passwords | no |
| Real-time events | [ns8-nats](https://github.com/geniusdynamics/ns8-nats) | NATS JetStream stream of the log records (`nimble`, and `ultimate`) | for event streaming |
| Event firehose | [ns8-kafka](https://github.com/geniusdynamics/ns8-kafka) | Kafka topic of every log record; runs the **bridge** (NATS to Kafka) and the **archiver** (Kafka to S3), both Redpanda Connect | `ultimate` only |
| Archive | [ns8-seaweedfs](https://github.com/geniusdynamics/ns8-seaweedfs) | S3 bucket of the archived log records, `jsonl.zst` objects | optional in `ultimate` |
| DMARC and TLS reports | [ns8-parsedmarc](https://github.com/geniusdynamics/ns8-parsedmarc) | receives the reports KumoMTA accepts for its `parsedmarc` rules, keeps the tenant domains | no |
| DNS records | [ns8-dnshelper](https://github.com/danb35/ns8-dnshelper) (community) | writes DKIM, SPF, DMARC, TLS-RPT and return path records at the DNS host | no |
| Single sign-on | [ns8-idp](https://github.com/NethServer/ns8-idp) (Keycloak, pre-1.0) | OIDC login of the dashboards of ns8-nats, ns8-kafka and ns8-seaweedfs | no |
| HTTP routing, certificates | Traefik (NS8 core, one per node) | TLS certificate of the SMTP host name, HTTPS routes of the APIs and the metrics | yes (core) |
| Cluster VPN | NS8 core (WireGuard) | every module-to-module connection between nodes; the VPN is in the `trusted` firewall zone | multi-node, or brokers on another node |

ns8-kumomta itself contains (`imageroot/systemd/user/`):

| Unit | What | Listens on |
|---|---|---|
| `kumomta.service` | kumod, `--network=host`, rootless | SMTP ports (default 25 and 587) on all addresses; HTTP API on `127.0.0.1:${TCP_PORT}` |
| `kumomta-api.service` | domain management and inbound API (Python) | `127.0.0.1`, second TCP port |
| `kumomta-tsa.service` | tsa-daemon (optional) | third TCP port, on `127.0.0.1` standalone or on the node VPN address when clustered |
| `kumomta-cluster-check.timer` | throttle store health check, every minute | clustered instances only |
| `kumomta-openbao-client.timer` | OpenBao token provisioning and renewal, hourly | `vault_auth` `provisioned` only |
| `dns-records.timer` | DNS publication through ns8-dnshelper, every 15 minutes | always enabled; a no-op while `dns_publish` is off |
| `kumomta-logs-cleanup.timer` | removes log segments older than 7 days | |

## Top-level view

```mermaid
flowchart LR
  internet(("Internet<br/>MX of recipients,<br/>senders, apps"))
  subgraph node1["NS8 node"]
    traefik["Traefik<br/>(core)"]
    subgraph kumo["ns8-kumomta"]
      kumod["kumod<br/>SMTP + spool"]
      api["kumomta-api"]
      tsa["tsa-daemon<br/>(optional)"]
    end
  end
  subgraph companions["Companion modules (any node, over the cluster VPN)"]
    valkey["ns8-valkey<br/>throttle store"]
    openbao["ns8-openbao<br/>secrets"]
    nats["ns8-nats<br/>JetStream"]
    kafka["ns8-kafka<br/>broker + bridge + archiver"]
    s3["ns8-seaweedfs<br/>S3 archive"]
  end
  subgraph tasks["Reached through NS8 agent tasks"]
    parsedmarc["ns8-parsedmarc"]
    dnshelper["ns8-dnshelper"]
  end
  idp["ns8-idp<br/>Keycloak SSO"]

  internet <-->|"SMTP 25 / 587"| kumod
  internet -->|"HTTPS: inject, domain API, metrics"| traefik
  traefik --> kumod
  traefik --> api
  kumod <-->|"throttles"| valkey
  kumod -->|"KeySource reads"| openbao
  kumod -->|"log records"| nats
  kumod -.->|"direct mode"| kafka
  nats -->|"bridge"| kafka
  kafka -->|"archiver"| s3
  api -->|"import-reports"| parsedmarc
  kumo -->|"apply-changes"| dnshelper
  kumod <--> tsa
  nats -.->|"dashboard login"| idp
  kafka -.->|"dashboard login"| idp
  s3 -.->|"dashboard login"| idp
```

Solid arrows carry data; dotted arrows are optional paths. SeaweedFS never
talks to KumoMTA: only ns8-kafka writes to it.

## Mail flow

```mermaid
flowchart TB
  subgraph in["Reception"]
    mx["Internet senders<br/>SMTP 25 (inbound_port)"]
    sub["Apps and users<br/>SMTP 587 + AUTH (submission_port)"]
    inj["Sending platforms<br/>HTTPS /api/inject through Traefik"]
    cl["Other NS8 modules<br/>port 25 from the cluster network (cluster_relay)"]
  end
  kumod["kumod<br/>relaying rules, integration policy,<br/>submission guardrails"]
  dkim["DKIM signing<br/>key: local 0600 file or OpenBao"]
  spool[("kumomta-spool<br/>LocalDisk, per node")]
  shape["Traffic shaping + throttles<br/>local, or shared in Valkey"]
  out["Recipient MX, inbound route<br/>or smarthost"]
  rules["Inbound address rules<br/>forward, relay, reject, drop"]
  store["kumomta-api inbound store<br/>store / webhook / parsedmarc rules"]
  logs["Log record per event"]

  mx --> kumod
  sub --> kumod
  inj --> kumod
  cl --> kumod
  kumod --> rules
  rules --> store
  kumod --> dkim --> spool --> shape --> out
  kumod --> logs
```

- Relaying is decided per connection: trusted networks, the loopback
  (`trust_loopback`), the cluster network (`cluster_relay`), SMTP AUTH users
  and integration credentials (README, *Cluster smarthost*, *Loopback trust*).
- DKIM keys are read through a KumoMTA KeySource: a 0600 file under
  `state/dkim`, or a vault block when OpenBao is on
  (`templates/init.lua`, `dkim_sign`).
- Throttles and connection limits are local, or shared in the cluster store
  when the instance is clustered and the store answers
  (`configure_redis_throttles` in the `init` event).
- Every reception, delivery attempt, bounce, deferral, expiration, feedback
  report and rejection produces a log record: see the next section.

## Log record and event flow

Each record goes to the local log files (always, kept 7 days) and to every
enabled sink. Each sink is a KumoMTA log hook with **its own spooled queue**
(`ns8_webhook.log_hook`, `ns8_nats.log_hook`, `ns8_kafka.log_hook`), separate
from the mail queues; tsa-daemon receives the records through the shaping
helper (`setup_with_automation`).

```mermaid
flowchart LR
  rec["kumod log record"] --> local[("/var/log/kumomta<br/>kumomta-logs volume")]
  rec --> wh["ns8_webhook hook<br/>(webhook_enabled)"] --> app["HTTPS endpoint<br/>HMAC signature"]
  rec --> tsa["tsa-daemon(s)<br/>(tsa_enabled)"]
  rec --> nh["ns8_nats hook<br/>(nimble, ultimate)"] --> nats["ns8-nats<br/>stream KUMOMTA_ID"]
  rec --> kh["ns8_kafka hook<br/>(ultimate + direct)"] --> kafka["ns8-kafka<br/>topic events_kafka_topic"]
```

### The three event modes

```mermaid
flowchart TB
  subgraph nimble["nimble"]
    k1["kumod"] -->|"JetStream publish, await ack<br/>user + password"| n1["ns8-nats<br/>KUMOMTA_ID, every type<br/>(or events_nats_types)"]
  end
  subgraph direct["ultimate + direct"]
    k2["kumod"] -->|"real-time types only<br/>Bounce, TransientFailure,<br/>Feedback, Rejection"| n2["ns8-nats"]
    k2 -->|"every record, batches of 100<br/>SASL/PLAIN, lz4"| ka2["ns8-kafka topic"]
  end
  subgraph bridged["ultimate + bridged (default)"]
    k3["kumod"] -->|"every type"| n3["ns8-nats<br/>KUMOMTA_ID"]
    n3 -->|"Redpanda Connect bridge in ns8-kafka<br/>durable JetStream consumer"| ka3["ns8-kafka topic"]
  end
```

| | nimble | ultimate, direct | ultimate, bridged |
|---|---|---|---|
| Records to NATS | every type, or `events_nats_types` | `events_nats_types`, default `Bounce`, `TransientFailure`, `Feedback`, `Rejection` | every type (forced: the bridge needs the full stream) |
| Records to Kafka | none | every record, produced by kumod | every record, copied by the bridge |
| Kafka credentials held by KumoMTA | none | yes (`grant-client` of ns8-kafka) | none |
| Kafka SASL mechanism | | PLAIN only (the librdkafka of the KumoMTA image has no SCRAM, no TLS, no zstd) | the bridge uses SCRAM-SHA-512 inside the ns8-kafka pod |
| Who sets the topic | | kumomta: `events_kafka_topic`, `events_kafka_retention_hours` | the bridge settings of ns8-kafka |

Source: `imageroot/pypkg/kumomta_events.py` (`nats_types`, `kafka_wanted`,
`SUPPORTED_KAFKA_MECHANISMS`), `templates/init.lua` (hooks `ns8_nats`,
`ns8_kafka`), ns8-kafka README (*Bridge*). Validation refuses `direct` while
the ns8-kafka service record does not list `PLAIN` in `sasl_mechanism`
(`kafka_mechanism_unsupported`), so bridged is the default.

One bridge of ns8-kafka reads **one** JetStream stream (`bridge.stream`), and
ns8-nats requires a stream for consumer permissions (`stream_required`). With
several KumoMTA instances, each with its own stream `KUMOMTA_<ID>`, bridged
mode covers one instance per ns8-kafka bridge; use direct mode for the others
(they can all produce to the same topic). Reading several streams with one
bridge is **not verified** and not offered by the current ns8-kafka settings.

### Archive to SeaweedFS

```mermaid
flowchart LR
  topic["Kafka topic<br/>(kumomta.logs)"] -->|"consumer group ID-archive<br/>user ns8-archive, READ"| arch["archiver<br/>Redpanda Connect in ns8-kafka"]
  arch -->|"batch: 50000 records or 5 min<br/>per partition, zstd JSON lines"| bucket["ns8-seaweedfs bucket<br/>TOPIC/year=/month=/day=/hour=/UUID.jsonl.zst"]
  bucket -->|"read-only key"| query["DuckDB, ClickHouse,<br/>Spark, Trino"]
```

Offsets are committed after the object is written, so the archive is at
least once (ns8-kafka README, *Archive*). The archiver gets its S3 key from
the `grant-client` action of ns8-seaweedfs (`{"bucket": ..., "access":
"readwrite"}`). An optional OpenBao transit key for SeaweedFS object
encryption (KMS) is being developed in parallel and is **not on the current
ns8-seaweedfs branch**: treat it as upcoming.

### Delivery guarantees in one place

| Hop | Guarantee | Retry and bound | Source |
|---|---|---|---|
| kumod to NATS | at least once; JetStream drops a retry within the 2-minute duplicate window (`Nats-Msg-Id`) | 1 min, back-off to 5 min, for 3 days, then the record expires (still in the local logs) | `init.lua` `queue_config`, ns8-nats `duplicate_window` |
| kumod to Kafka (direct) | at least once, batches of 100 retried as a whole | same 3 days | `init.lua` |
| NATS to Kafka (bridge) | at least once (ack after produce) | records wait in the stream for `events_nats_max_age_hours` (default 168 h), `discard: old` | ns8-kafka `bridge_files`, ns8-nats stream config |
| Kafka to S3 (archiver) | at least once (commit after write) | records wait in the topic for its retention (default 720 h for the KumoMTA topic) | ns8-kafka *Archive* |
| kumod to webhook | at least once, HMAC signature | 1 min back-off to 20 min until the default queue retention | [webhooks.md](webhooks.md) |
| inbound store to ns8-parsedmarc | recorded per delivery, replayable | back-off 1 min to 24 h, 9 attempts, about 46 hours | `kumomta_inbound.py` `BACKOFF` |

## Secrets flow

Two patterns are used, both keeping secrets out of the cluster Redis keys,
the module environment, argv, the policy files and the logs.

**Provider-issued client credentials** (`grant-client`): Valkey, NATS,
Kafka, and, for ns8-kafka, SeaweedFS. The consumer module calls a guarded
action of the provider, receives a fresh password in the task output, and
stores it in a 0600 file (or, for KumoMTA's event passwords, in OpenBao when
it is the secret backend).

```mermaid
sequenceDiagram
  autonumber
  participant K as ns8-kumomta agent
  participant R as NS8 API / task queue
  participant P as provider (ns8-nats, ns8-kafka, ns8-valkey)
  participant F as state/secrets (0600) or OpenBao
  participant D as kumod
  K->>R: grant-client (role natsclient / kafkaclient / valkeyclient)
  R->>P: task, caller = module/kumomtaN
  P->>P: create or update the user, rotate the password,<br/>stream / topic / ACLs
  P-->>K: username, password, servers (task output)
  K->>F: write the password
  K->>K: state/events.json or cluster/store.json (no secret)
  K->>D: render KEYS (KeySource path), epoch bump or restart
  D->>F: kumo.secrets.load at connect time
```

**Response-wrapped tokens** (ns8-openbao client provisioning, `vault_auth`
`provisioned`): the task output holds only single-use wrapping tokens valid
120 seconds; the module checks `creation_path` with `sys/wrapping/lookup`,
unwraps, and stores the token in `state/openbao-client/token` (0600).

```mermaid
sequenceDiagram
  autonumber
  participant K as ns8-kumomta (timer, hourly)
  participant O as ns8-openbao module
  participant B as OpenBao API (VPN or public)
  participant D as kumod
  K->>O: provision-client (role secretsclient)
  O->>O: approval bound to module ID + MODULE_UUID?
  O->>B: auth/token/create/ns8-client (wrap TTL 120 s)
  O-->>K: address, wrapped_token, kv_prefix (task output)
  K->>B: sys/wrapping/lookup (creation_path check)
  K->>B: sys/wrapping/unwrap
  K->>K: state/openbao-client/token (0600), openbao-kumod.env (0600)
  K->>D: restart: VAULT_ADDR / VAULT_TOKEN changed
  loop every 8 h
    K->>B: auth/token/renew-self
  end
  Note over K,B: new token after ~25 days or a 403<br/>dropped when approval is revoked: fallback to the pasted token, then local files
```

Where each secret lives is listed in [openbao.md](openbao.md) and
[security.md](security.md#credential-lifecycle).

## Deployment profiles

| Profile | Modules | What you get |
|---|---|---|
| **Standalone** | ns8-kumomta | MTA, DKIM, integrations, webhook; local throttles; local 0600 secrets |
| **Standalone + services** | ns8-kumomta, optionally ns8-openbao, ns8-dnshelper, ns8-parsedmarc | secrets out of the module volume, DNS records written automatically, DMARC/TLS reports without a mailbox |
| **Nimble** | ns8-kumomta, ns8-nats (+ optional ns8-idp for the NUI dashboard) | real-time triggers from the JetStream stream (suppression, alerting, CRM updates) |
| **Ultimate** | ns8-kumomta, ns8-nats, ns8-kafka, optionally ns8-seaweedfs and ns8-idp | the triggers plus the complete stream in Kafka for analytics, archived to S3 |
| **Multi-node** | ns8-kumomta on each node, ns8-valkey (3+ members for failover) or your own Redis, optionally ns8-openbao (shared group for DKIM keys) | global throttles and connection limits, shared traffic shaping automation, several MX |

Profiles combine: a multi-node cluster can run nimble or ultimate; each
instance has its own stream and its own grants. Setup steps for each profile
are in [operations.md](operations.md#setup-recipes).

## Networks

| Link | Transport | Network | Port | Encryption |
|---|---|---|---|---|
| Senders, recipients to kumod | SMTP | public | `inbound_port` (25), `submission_port` (587), opened with `add-public-service` | STARTTLS (certificate from Traefik) |
| Platforms to the injection and domain API | HTTPS | public, through Traefik (`api_host`, optional `api_allowlist`) | 443 | TLS at Traefik, then `127.0.0.1` |
| Prometheus to `/metrics` | HTTPS | public by default (`metrics_public`), or private networks + allowlist | 443 | TLS at Traefik, basic auth at kumod |
| Cluster modules to kumod (smarthost) | SMTP | cluster VPN address of the node, published in `srv/tcp/submission` | `inbound_port` (must be 25) | none (VPN) |
| kumod to tsa-daemon of peers | HTTP | cluster VPN, trusted zone | third TCP port | none (VPN); access by source address |
| kumod to ns8-valkey | RESP | cluster VPN or loopback | Valkey client port | none (VPN), ACL user per client |
| kumod to ns8-nats | NATS | cluster VPN or loopback | `TCP_PORTS[0]` of ns8-nats | none (VPN), user + password |
| kumod to ns8-kafka (direct) | Kafka SASL_PLAINTEXT | cluster VPN | client port of ns8-kafka | none (VPN), SASL/PLAIN |
| ns8-kafka bridge to ns8-nats | NATS | cluster VPN | ns8-nats client port | none (VPN) |
| ns8-kafka archiver to ns8-seaweedfs | S3 (HTTP, path style) | cluster VPN | S3 port of ns8-seaweedfs | none (VPN), SigV4 |
| kumomta to ns8-openbao | HTTP(S) | cluster network API (`vpn_api`, plain HTTP on the VPN) or the public host name through Traefik | third port of ns8-openbao, or 443 | VPN, or TLS |
| kumomta to ns8-parsedmarc, ns8-dnshelper, Traefik, peers | NS8 agent tasks | cluster Redis on the leader, over the VPN | | VPN |
| Dashboards (NUI, Kafbat, weed admin) | HTTPS | public host names through Traefik | 443 | TLS, OIDC login |
| Dashboards to ns8-idp | HTTPS (OIDC) | the public host name of ns8-idp | 443 | TLS |

Every broker and store port of the companion modules is published on the
node cluster VPN address (and loopback), never on the public interface: the
VPN is WireGuard and is in the `trusted` firewall zone (READMEs of ns8-valkey,
ns8-nats, ns8-kafka, ns8-seaweedfs). The kumod HTTP API and `kumomta-api`
listen on `127.0.0.1` only.

## Authorizations

Every module-to-module call is an NS8 agent task, authorized by a role the
calling image declares in `org.nethserver.authorizations` and the provider
defines in its `create-module` step. Without the label the call is refused.

| Caller | Label | Provider role defined in | Actions |
|---|---|---|---|
| ns8-kumomta | `traefik@node:fulladm` | ns8-traefik | `set-route`, `delete-route`, certificates (`get-certificate` helper, `set-certificate`) |
| ns8-kumomta | `node:fwadm,portsadm` | NS8 node | `add-public-service` for the SMTP ports; allocate the tsa-daemon port of an upgraded install |
| ns8-kumomta | `kumomta@any:clusterpeer` | ns8-kumomta `create-module/20cluster_role`, `update-module.d/05cluster` | `reveal-cluster-settings`, `reveal-dkim-key`, also gated by `set-peer-access` |
| ns8-kumomta | `valkey@any:valkeyclient` | ns8-valkey `create-module` | `grant-client`, `revoke-client` |
| ns8-kumomta | `openbao@any:secretsclient` | ns8-openbao `create-module/30client_role` | `provision-client`, `request-client-access`, `get-client-status` |
| ns8-kumomta | `parsedmarc@any:reportimporter` | ns8-parsedmarc `create-module/10grants` | `import-reports` |
| ns8-kumomta | `nats@any:natsclient` | ns8-nats `create-module/20roles` | `grant-client`, `revoke-client` |
| ns8-kumomta | `kafka@any:kafkaclient` | ns8-kafka `create-module/20roles` | `grant-client`, `revoke-client` |
| ns8-kumomta | `dnshelper@cluster:dnswriter` | ns8-dnshelper | `has-zone`, `get-records`, `apply-changes` (plus a per-module access rule in dnshelper) |
| ns8-kafka | `nats@any:natsclient`, `seaweedfs@any:s3client` | ns8-nats, ns8-seaweedfs | bridge and archiver credentials |
| ns8-nats, ns8-kafka, ns8-seaweedfs, ns8-openbao | `idp@any:clientadm`, `cluster:accountconsumer` | ns8-idp `create-module/30grants` | `register-client` in the realm of a bound user domain |
| ns8-nats, ns8-kafka, ns8-seaweedfs | `traefik@node:routeadm` | ns8-traefik | dashboard and public S3 routes |
| ns8-valkey | `valkey@any:valkeypeer` | ns8-valkey | `admit-member`, `reconcile-cluster` between Valkey members |

Notes:

- Read actions (`get-*`, `list-*`) are open to every module through the
  builtin `reader` role, so none of them returns a secret (for example
  `list-clients` of the providers, `get-configuration` of ns8-kumomta).
- The roles are only the first gate: ns8-openbao also requires the OpenBao
  administrator to approve each module (bound to its `MODULE_UUID`), dnshelper
  requires an access rule per module, and `reveal-*` require the source
  administrator's `set-peer-access` grant.
- The provider identifies the caller from the task (`AGENT_TASK_USER`); a
  module cannot ask for another module's credentials. Only cluster
  administrators may pass an explicit `client_id`.
- The dnshelper action names come from `pypkg/maildns.py`; the ns8-dnshelper
  source was not available when this page was written (**not verified**
  against dnshelper itself).

## Service discovery and events

| Service record (`module/<id>/srv/...`) | Published by | Read by | Change event handled by ns8-kumomta |
|---|---|---|---|
| `tcp/valkey` | ns8-valkey | kumomta (Cluster page, store resolution) | `valkey-changed`, `module-removed` |
| `tcp/nats` | ns8-nats | kumomta, ns8-kafka bridge | `service-nats-changed`, `nats-changed`, `module-removed` |
| `tcp/kafka` | ns8-kafka | kumomta | `service-kafka-changed`, `kafka-changed`, `module-removed` |
| `tcp/s3` | ns8-seaweedfs | ns8-kafka archiver | (ns8-kafka: `service-s3-changed`) |
| `http/openbao` | ns8-openbao with `vpn_api` | kumomta (`list-openbao-servers`) | none: the timer handles token changes |
| `http/oidc` | ns8-idp | dashboards of the providers | (providers: `service-oidc-changed`) |
| `tcp/kumomta-cluster` | each clustered kumomta | the other peers | `kumomta-cluster-changed`, `module-removed` |
| `tcp/submission` | kumomta with `cluster_relay` | NS8 core "Email notifications", other modules | |

ns8-kumomta also raises `kumomta-domains-changed` for ns8-parsedmarc
([parsedmarc.md](parsedmarc.md#3-tenant-domains)).
