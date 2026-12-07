# Operations guide

How to install, configure, upgrade, back up, monitor and maintain KumoMTA
with its companion modules. Read [architecture.md](architecture.md) for the
component map, [security.md](security.md) for credentials and exposure, and
[dependencies.md](dependencies.md) for what happens when a module is down.

Commands use `api-cli` on the leader node. The module IDs in the examples
(`kumomta1`, `nats1`, `kafka1`, `seaweedfs1`, `valkey1`, `openbao1`, `idp1`,
`parsedmarc1`) are the ones `add-module` returns on your cluster.

## Install and configure order

Every companion module is optional and KumoMTA tolerates any of them being
absent or down, so the order is about **avoiding rework**, not about
startup dependencies.

```mermaid
flowchart TB
  core["0. NS8 cluster: nodes joined (cluster VPN),<br/>DNS names, Let's Encrypt reachable"]
  openbao["1. ns8-openbao (optional):<br/>initialize, unseal, vpn_api,<br/>client provisioning"]
  idp["1. ns8-idp (optional):<br/>host name, user domain"]
  valkey["2. ns8-valkey (multi-node):<br/>standalone, or a 3-member cluster"]
  kumo["3. ns8-kumomta on each node:<br/>host name, listeners, domains,<br/>OpenBao, cluster store"]
  dns["4. ns8-dnshelper (optional):<br/>zone + access rule per kumomta"]
  pdm["4. ns8-parsedmarc (optional)"]
  nats["5. ns8-nats"]
  ev["6. kumomta: events_mode nimble/ultimate<br/>(creates and owns KUMOMTA_ID)"]
  s3["7. ns8-seaweedfs (optional)"]
  kafka["8. ns8-kafka: broker, then bridge<br/>and archive"]
  core --> openbao --> kumo
  core --> idp
  core --> valkey --> kumo
  kumo --> dns
  kumo --> pdm
  kumo --> nats --> ev --> kafka
  s3 --> kafka
  idp -.->|"dashboards"| nats
  idp -.->|"dashboards"| kafka
  idp -.->|"dashboards"| s3
```

Why this order:

1. **ns8-openbao before KumoMTA** if you want DKIM keys in OpenBao from the
   start: keys generated while OpenBao is on are written there directly, and
   no copy is left on the module volume. Moving later works too
   (`generate-dkim-key` moves a local key), but the old key stays in earlier
   backups.
2. **ns8-valkey before the cluster**: the *Cluster* page lists the Valkey
   instances; choose the final Valkey mode (standalone or 3+ members) first,
   since a restored or replaced Valkey has a new module ID that each
   KumoMTA instance must be pointed to.
3. **dnshelper after KumoMTA**: its access rule names the module
   (`module/kumomtaN`).
4. **KumoMTA event streaming before the ns8-kafka bridge.** A JetStream
   stream belongs to the first client that creates it; another client naming
   it cannot change its subjects or limits (ns8-nats `grant-client`). If the
   bridge is configured first, it owns `KUMOMTA_<ID>` and
   `events_nats_max_age_hours` of KumoMTA is silently not applied.
5. **ns8-seaweedfs before the archive**, since the archive settings name the
   S3 instance and bucket.
6. **ns8-idp any time before turning a dashboard on.**

## Setup recipes

### Standalone

```bash
add-module ghcr.io/geniusdynamics/kumomta:latest 1
api-cli run module/kumomta1/configure-module --data '{
  "hostname": "mx.example.org", "lets_encrypt": true,
  "inbound_enabled": true, "inbound_port": 25,
  "submission_enabled": true, "submission_port": 587,
  "domains": [{"domain": "example.org", "selector": "kumo1"}]
}'
api-cli run module/kumomta1/get-configuration     # DKIM TXT record to publish, warnings
```

Then publish the DNS records shown on the *Domains* page (or with
dnshelper, below) and run `validate-domain`. Sending platforms: see
[integration.md](integration.md).

### OpenBao for the secrets (provisioned token)

On ns8-openbao (initialized and unsealed, see its documentation):

```bash
api-cli run module/openbao1/configure-module --data '{"vpn_api": true, "client_provisioning": true}'
runagent -m openbao1 openbao-client-provisioner create      # asks for an OpenBao admin token, never stored
```

On KumoMTA:

```bash
api-cli run module/kumomta1/configure-module --data '{
  "vault_enabled": true, "vault_auth": "provisioned", "vault_provider": "openbao1"}'
api-cli run module/kumomta1/get-openbao-client-status        # status: pending
```

Approve it on ns8-openbao (*Client modules* page, or
`api-cli run module/openbao1/set-client-access --data '{"module_id": "kumomta1", "allowed": true}'`;
add `"groups": [...]` for a cluster, see below). Within an hour the
`kumomta-openbao-client.timer` provisions the token and restarts kumod;
`request-openbao-access` does it at once once approved. Check
`vault_effective` in `get-openbao-client-status`: `provisioned`.

A pasted token instead: `"vault_auth": "token"` with `vault_address`,
`vault_token`, `vault_mount`, `vault_path` ([openbao.md](openbao.md)).

### DNS records with dnshelper

Install ns8-dnshelper, add the zone, then an access rule for
`module/kumomta1` with the names `@`, `*._domainkey`, `_dmarc`, `_smtp._tls`,
`bounces` and the types `TXT`, `CNAME`. Then:

```bash
api-cli run module/kumomta1/configure-module --data '{"dns_publish": true}'
api-cli run module/kumomta1/publish-dns-records --data '{"dry_run": true}'   # preview
api-cli run module/kumomta1/publish-dns-records --data '{}'
```

Details: [dns-automation.md](dns-automation.md).

### DMARC and TLS reports with ns8-parsedmarc

Point the MX of the report domain to KumoMTA, then set `parsedmarc_module`,
`dmarc_reports_address`, `tls_reports_address` and add one `parsedmarc` rule
per report address ([parsedmarc.md](parsedmarc.md)).

### Nimble (real-time events)

```bash
add-module ghcr.io/geniusdynamics/nats:latest 1
api-cli run module/nats1/configure-module --data '{}'
api-cli run module/kumomta1/list-nats-modules
api-cli run module/kumomta1/configure-module --data '{
  "events_mode": "nimble", "events_nats": "nats1",
  "events_nats_types": [], "events_nats_max_age_hours": 168}'
```

Check the *Event streaming* page or `get-configuration` → `events_status.nats`
(`ready: true`, `stream: KUMOMTA_KUMOMTA1`). Consumers use their own NATS
users, never KumoMTA's ([events.md](events.md#sample-consumers)).

### Ultimate, bridged (default)

After nimble works:

```bash
add-module ghcr.io/geniusdynamics/seaweedfs:latest 1        # optional archive
api-cli run module/seaweedfs1/configure-module --data '{}'
add-module ghcr.io/geniusdynamics/kafka:latest 1
api-cli run module/kafka1/configure-module --data '{}'
api-cli run module/kumomta1/configure-module --data '{
  "events_mode": "ultimate", "events_nats": "nats1",
  "events_kafka": "kafka1", "events_kafka_mode": "bridged"}'
api-cli run module/kafka1/configure-module --data '{
  "bridge": {"enabled": true, "nats_module": "nats1",
             "subjects": ["kumomta.kumomta1.>"], "stream": "KUMOMTA_KUMOMTA1",
             "topic": "kumomta.logs", "partitions": 3, "retention_hours": 720},
  "archive": {"enabled": true, "s3_module": "seaweedfs1",
              "bucket": "kumomta-logs", "topics": ["kumomta.logs"]}}'
```

In bridged mode every record type goes to NATS (the bridge needs them all);
`events_kafka_topic` and `events_kafka_retention_hours` are not used. Size
`events_nats_max_age_hours` for the longest Kafka outage you want to ride
out. One bridge reads one KumoMTA stream: for more instances see
[architecture.md](architecture.md#the-three-event-modes).

### Ultimate, direct

Needs an ns8-kafka release whose service record lists `PLAIN` in
`sasl_mechanism` (validation answers `kafka_mechanism_unsupported` otherwise):

```bash
api-cli run module/kumomta1/configure-module --data '{
  "events_mode": "ultimate", "events_nats": "nats1",
  "events_nats_types": ["Bounce", "TransientFailure", "Feedback", "Rejection"],
  "events_kafka": "kafka1", "events_kafka_mode": "direct",
  "events_kafka_topic": "kumomta.logs", "events_kafka_retention_hours": 720}'
```

The grant restarts the Kafka broker once (about 15 seconds). Turn the
ns8-kafka bridge off for this instance (it would copy the NATS subset a
second time), and keep the archive.

### Multi-node cluster

1. Valkey with failover: install ns8-valkey on three nodes and run
   `{"role": "initial"}` on the first, `{"role": "join", "cluster_id": "valkey1"}`
   on the others (ns8-valkey README). One standalone Valkey works too, without
   failover.
2. Install and configure ns8-kumomta on each node (host name, listeners,
   users, domains).
3. First instance:
   `{"cluster_store": "valkey", "cluster_valkey": "valkey1", "tsa_enabled": true}`.
4. Joining instances: on the first one,
   `set-peer-access --data '{"peer": "kumomta2", "allowed": true}'`; on the
   joining one, `{"cluster_join": "kumomta1"}` (or the store settings typed
   in). Turn `tsa_enabled` on for at least two instances so automation
   survives a node loss.
5. DKIM keys: with OpenBao, approve the KumoMTA group on ns8-openbao (the
   group ID is `kumomta-<store>-peers`, shown as `group` by
   `get-openbao-client-status`; the module asks for it), so peers share keys
   under `ns8-kv/groups/<group>`. Without OpenBao, use **Import key** from
   the source ([cluster.md](cluster.md#dkim-keys-in-a-cluster)).
6. Spread inbound mail: several MX records or a load balancer.
7. Event streaming: configure each instance; each has its own stream
   `KUMOMTA_<ID>` and its own credentials.

### Dashboards with SSO

On ns8-idp: set its host name and have a user domain. Then on each
provider:

```bash
api-cli run module/nats1/configure-module --data '{"dashboard": true, "ui_host": "nats.example.org",
  "lets_encrypt": true, "oidc_provider": "idp1", "oidc_domain": "ad.example.org",
  "oidc_allowed_groups": ["mta-admins"]}'
api-cli run module/kafka1/configure-module --data '{"ui_enabled": true, "ui_host": "kafka.example.org",
  "ui_lets_encrypt": true, "oidc_provider": "idp1", "oidc_domain": "ad.example.org",
  "oidc_allowed_groups": ["mta-admins"]}'
api-cli run module/seaweedfs1/configure-module --data '{"admin_ui": true, "ui_host": "s3admin.example.org",
  "ui_lets_encrypt": true, "oidc_provider": "idp1", "oidc_domain": "ad.example.org",
  "oidc_allowed_groups": ["mta-admins"]}'
```

The groups need a `groups` claim in the token. With another OIDC provider use
`"oidc_provider": "manual"` and its issuer, client ID and secret.

## Upgrades

KumoMTA (`update-module.d/`): `05cluster` defines the `clusterpeer` role,
`06events` adds the event settings with streaming **off**, `10render`
renders the policy of the new image, `20restart` restarts kumod and
`kumomta-api` and re-applies the cluster units. The spool is kept; SMTP
clients retry during the restart. New authorizations come with the new image
labels at update time.

Recommendations:

- One node at a time in a multi-node cluster: with several MX the other
  nodes take the mail while one restarts.
- Companion modules can be upgraded at any time: KumoMTA spools records for
  3 days and falls back to local throttles. Prefer quiet hours for
  ns8-valkey (a store outage longer than two health checks, about two
  minutes, restarts kumod on every peer twice: to local throttles and back)
  and ns8-openbao (with manual unseal it stays sealed after the restart).
- Before switching to direct mode, upgrade ns8-kafka to a release that
  accepts SASL/PLAIN.
- The KumoMTA image is pinned to a dated stable release; Renovate proposes
  updates ([README](../README.md#image)).

## Backup and restore

### What each module backs up

| Module | In the backup | Not in the backup |
|---|---|---|
| ns8-kumomta | `settings.json`, `secrets/` (0600), `openbao.env` (pasted token), `dkim/` (only public keys when OpenBao holds them), rendered policy, `inbound/` store, `kumomta-spool` | the provisioned OpenBao token, peer access grants, `events.json` (credentials are granted again), the local logs |
| ns8-openbao | its storage and settings (see its documentation; seal key file with `auto` unseal) | the unseal keys of `manual` mode: keep them outside the cluster |
| ns8-valkey | `dump.rdb`, `users.acl` | nothing KumoMTA needs: throttle keys are short-lived |
| ns8-nats | server secrets, client users (bcrypt), stream configurations | **JetStream messages** |
| ns8-kafka | secrets, PLAIN users, client registry, KRaft metadata (topics, SCRAM users, ACLs) | **message data** and consumer offsets |
| ns8-seaweedfs | every object (`seaweedfs-data`), filer metadata snapshot | objects written during the backup window |
| ns8-parsedmarc, ns8-idp | their own data (see their documentation) | |

NS8 restores a module as a **new instance with a new module ID**. That
changes names other modules refer to.

### Restore order

```mermaid
flowchart LR
  o["1. ns8-openbao<br/>restore, unseal"] --> k["4. ns8-kumomta"]
  v["2. ns8-valkey<br/>(or a new one)"] --> k
  n["3. ns8-nats"] --> k
  s["3. ns8-seaweedfs"] --> ka["5. ns8-kafka"]
  n --> ka
  k --> ka
```

1. **ns8-openbao first** when it holds DKIM keys or other KumoMTA secrets:
   until it is restored and unsealed, KumoMTA refuses integration mail with
   451 or sends unsigned mail ([dependencies.md](dependencies.md#openbao)).
2. **ns8-valkey**: a restored Valkey is a standalone server with a new ID;
   installing a fresh one is equivalent for KumoMTA. Point each KumoMTA
   instance to it (`cluster_valkey`); until then they run with local
   throttles.
3. **ns8-nats and ns8-seaweedfs**: the restored instances keep their client
   users and keys, but under a new module ID: reconfigure their clients
   (`events_nats` of KumoMTA, `nats_module` and `s3_module` of ns8-kafka).
   NATS streams come back empty.
4. **ns8-kumomta**: restore and clone call `configure-module` with every
   setting (Let's Encrypt off). The new instance always asks its providers for
   its own credentials (Valkey, NATS, Kafka); providers that are not there yet
   only produce warnings. Then:
   - turn Let's Encrypt on again once DNS points to the node;
   - re-approve the new module ID on ns8-openbao in provisioned mode (and
     its cluster group). The provisioned key path is
     `ns8-kv/modules/<module id>`, so **keys stored under the old module ID
     are not read by the new instance**: keys shared through an approved
     group (`ns8-kv/groups/...`) or a pasted-token path are. Copy the old
     module's keys to the new path with an OpenBao administrator token, or
     use a group. (Derived from the code: `vault_view`, `migrate_vault_secrets`;
     **not verified** on a live restore.)
   - review peer access grants on the cluster page (they are not restored);
   - the subjects and stream change with the module ID
     (`kumomta.<new id>.>`, `KUMOMTA_<NEW ID>`): update the ns8-kafka bridge
     and every NATS consumer.
5. **ns8-kafka**: topics, users and ACLs come back, partitions empty; its
   pipelines ask for new credentials. The archive restarts from the
   beginning of the new data.

The spool restore brings back the queued messages; a message written during
the backup may be missing ([README](../README.md#backup)). Stop kumod before
the backup when an exact copy of the queue is needed.

## Monitoring

| Module | Status | What to watch |
|---|---|---|
| ns8-kumomta | `get-configuration` | `warnings` (`cluster_degraded`, `tsa_unreachable`, `sink_mode_enabled`, `events_*`, `openbao_*`), `cluster_status`, `events_status` |
| | `get-queue-status` | `totals` (scheduled, deferred, bounced), `totals.spool_free_percent`, `event_sinks[]` (`queued`, `deferred`, `failed`) |
| | `list-recent-events` | bounces, deferrals, expirations of the last minutes |
| | `get-openbao-client-status` | `status`, `vault_effective` (`provisioned`, `token` or `local`), `client.renewed_at` |
| | `list-openbao-only-secrets` | secrets that would be lost without OpenBao |
| | `list-domains`, `validate-domain` | DNS status and the dnshelper publication state |
| | `list-inbound-webhook-deliveries` | webhook and ns8-parsedmarc deliveries (`failed`) |
| | Prometheus `/metrics` | `queued_count_by_provider`, `total_messages_transfail_by_provider`, disk free figures |
| | journal | `runagent -m kumomta1 journalctl --user -u kumomta.service` (also `kumomta-cluster-check`, `kumomta-openbao-client`, `dns-records`) |
| ns8-valkey | `get-cluster-status` | members, failover state |
| ns8-nats | `get-server-status`, `list-clients` | JetStream usage, stream sizes, connections |
| ns8-kafka | `get-kafka-status`, `list-topics`, `list-clients` | broker, bridge and archive state; consumer group lag with `kafka-consumer-groups.sh` (ns8-kafka README, *Debug*) |
| ns8-seaweedfs | `get-s3-status`, `list-buckets` | health, disk, read-only volumes, bucket size |
| ns8-openbao | `get-openbao-status`, `list-clients`, metrics | sealed state, pending client approvals, revocations pending |
| ns8-parsedmarc, ns8-idp | `get-configuration` | |
| ns8-dnshelper | its *Records* page and audit log | records per module |

Alert on: `spool_free_percent` low, `event_sinks[].queued` growing for more
than a few minutes, `cluster_degraded`, OpenBao sealed, the archive consumer
lag approaching the topic retention, SeaweedFS read-only volumes.

## Routine tasks

### Rotating credentials

| Credential | How |
|---|---|
| Valkey client | `revoke-client` on ns8-valkey (as administrator, with `client_id`); the next health check asks for a new one and restarts kumod |
| NATS / Kafka clients of KumoMTA | no dedicated action: change a grant parameter (`events_nats_max_age_hours`, `events_kafka_retention_hours`) or toggle the sink; see [security.md](security.md#rotation-in-practice) |
| OpenBao token | provisioned: automatic (8 h renewal, new token ~25 days); pasted: save a new `vault_token` |
| Manual store password | change it on the store, then save `cluster_redis_password` on each instance (or once in the shared OpenBao path) |
| DKIM key | `generate-dkim-key` (standalone); in a cluster, prepare a new selector ([cluster.md](cluster.md#dkim-keys-in-a-cluster)) |
| Integration, SMTP user, metrics, smarthost, webhook | save new values in the UI or `configure-module` |
| Dashboard OIDC secret | manual provider: enter the new secret. With ns8-idp the provider modules call `register-client` without `rotate_secret`, so they keep the current secret: rotate it in Keycloak, then save the dashboard settings again (**not verified** end to end) |

### Adding a node

1. Join the node to the cluster; check its VPN address.
2. If Valkey runs in cluster mode, optionally add a member on the new node.
3. Install ns8-kumomta, configure it, then join the store
   (`set-peer-access` on a peer, `cluster_join` on the new one) and choose
   whether it is a TSA host (a change of designation restarts kumod once on
   every peer).
4. DKIM: approve its OpenBao group membership, or import the keys.
5. Event streaming: configure it; in bridged mode it needs its own bridge
   (one stream per bridge), or use direct mode.
6. Add it to the MX records or the load balancer.

### Removing a module safely

| Module | Before `remove-module` |
|---|---|
| ns8-kumomta | stop injections to it, let the queue drain (*Queue* page) or move its spool; `destroy-module` revokes its Valkey, NATS and Kafka clients and deletes its routes and cluster record |
| ns8-openbao | `list-openbao-only-secrets` and `copy-openbao-to-local` on every KumoMTA instance, then turn OpenBao off there |
| ns8-valkey | move the KumoMTA instances to another store, or accept local throttles (`module-removed` switches to another member of the same Valkey cluster, else to local throttles at once) |
| ns8-nats | switch KumoMTA to another instance or turn streaming off; the ns8-kafka bridge turns itself off |
| ns8-kafka | set KumoMTA to `nimble` (or bridged without Kafka); KumoMTA forgets its Kafka credentials on `module-removed` |
| ns8-seaweedfs | export the archive if needed; the ns8-kafka archive turns itself off |
| ns8-idp | switch the dashboards to `manual` or turn them off |
| ns8-parsedmarc | change the `parsedmarc` rules to `relay` or `store` |
| ns8-dnshelper | nothing: records stay at the DNS host; KumoMTA shows `dnshelper_missing` while `dns_publish` is on |

Every provider also revokes the removed client's credentials on
`module-removed`.
