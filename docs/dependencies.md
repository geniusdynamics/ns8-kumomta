# Startup sequence and dependency failures

What kumod needs to start, what happens when each companion module is down
at startup or fails while KumoMTA runs, whether mail keeps flowing, how
recovery happens, and which failures can cascade. The component map is in
[architecture.md](architecture.md); routine checks are in
[operations.md](operations.md#monitoring).

Statements marked **not verified** describe behaviour that the module code
does not control or that could not be confirmed from the sources (KumoMTA
internals, other modules' upstream software).

## Summary

**Only the node itself is a hard dependency of mail.** kumod needs its
container image, the module state directory, the `kumomta-spool` and
`kumomta-logs` volumes with free disk space, DNS resolution and the network.
Every companion module is soft: when it is down, kumod still starts, still
accepts and delivers mail, and the feature it provides degrades.

```mermaid
flowchart TB
  subgraph hard["Hard: kumod does not run without them"]
    node["Node: systemd, Podman,<br/>image, state/"]
    disk[("Disk: kumomta-spool,<br/>kumomta-logs")]
    net["DNS resolver,<br/>network"]
  end
  kumod(["kumod"])
  subgraph soft["Soft: a feature degrades, mail keeps flowing"]
    valkey["ns8-valkey<br/>→ local throttles"]
    openbao["ns8-openbao<br/>→ keys in OpenBao unavailable"]
    nats["ns8-nats<br/>→ records spooled 3 days"]
    kafka["ns8-kafka (direct)<br/>→ records spooled 3 days"]
    tsa["peer tsa-daemons<br/>→ automation paused"]
    traefik["Traefik<br/>→ HTTPS APIs down, SMTP up"]
    api["kumomta-api<br/>→ inbound store retried"]
  end
  subgraph none["No effect on kumod"]
    bridge["ns8-kafka bridge"]
    s3["ns8-seaweedfs"]
    idp["ns8-idp"]
    pdm["ns8-parsedmarc"]
    dns["ns8-dnshelper"]
  end
  node --> kumod
  disk --> kumod
  net --> kumod
  kumod -.-> valkey
  kumod -.-> openbao
  kumod -.-> nats
  kumod -.-> kafka
  kumod -.-> tsa
  traefik -.-> kumod
  kumod -.-> api
  nats -.-> bridge
  bridge -.-> kafka
  kafka -.-> s3
```

## Startup sequence of kumomta.service

Source: `imageroot/systemd/user/kumomta.service`, `bin/kumomta-cluster-check`,
`bin/kumomta-wait-ready`, `templates/init.lua`.

```mermaid
sequenceDiagram
  autonumber
  participant S as systemd (module user)
  participant C as kumomta-cluster-check --prestart
  participant V as throttle store
  participant B as OpenBao
  participant K as kumod
  participant N as ns8-nats
  S->>C: ExecStartPre (failure ignored: leading "-")
  alt standalone
    C-->>S: exit at once
  else clustered
    C->>B: read the manual store password (only if kept in OpenBao)
    C->>V: PING with the credentials
    alt store answers
      C->>C: render INIT.redis (shared throttles)
    else store or password unavailable
      C->>C: render local throttles, warning cluster_degraded
    end
  end
  S->>K: podman run kumod (VAULT_ADDR / VAULT_TOKEN from openbao-kumod.env)
  K->>K: pre_init: log hooks of INIT.events (webhook, NATS, Kafka)
  K->>V: init: configure_redis_throttles pings the store (only with INIT.redis)
  K->>K: tsa publish/subscribe, local logs, HTTP API on 127.0.0.1, SMTP listeners
  K->>N: init: NATS connect attempt (pcall: a failure is a log warning)
  S->>K: ExecStartPost kumomta-wait-ready: API liveness + 220 banner on each listener (170 s)
  Note over S,K: Restart=always, RestartSec=10, TimeoutStartSec=300
```

- The pre-start check exists because `configure_redis_throttles` pings the
  store in the `init` event and kumod does not start when it does not answer.
  If the store answered the pre-start check but fails a moment later, kumod
  fails to start, systemd restarts it after 10 seconds, and the next pre-start
  check renders local throttles.
- No other companion module is contacted in `init`, except the NATS connect
  attempt, which is wrapped in `pcall` and never fatal. The Kafka producer is
  built when the first batch is sent. DKIM keys, the smarthost password and
  the webhook token are read through KeySources when used, not at startup.
- `kumomta-api.service` starts after `kumomta.service` and restarts on its
  own (`Restart=always`, 5 seconds).
- `kumomta-tsa.service` (when `tsa_enabled`) starts independently; kumod's
  records for it are queued until it answers.

## Per-dependency behaviour

| Dependency | Hard or soft for kumod | Down when kumod starts | Fails while kumod runs | Mail stops? | Recovery |
|---|---|---|---|---|---|
| **Valkey / Redis store** (clustered only) | soft | pre-start check renders local throttles; warning `cluster_degraded` | kumod cannot get connection leases nor apply throttles: deliveries stall; the health check (every minute) renders local throttles and restarts kumod after **2 failed checks** | delivery stalls ~2 minutes, then continues with local limits; reception continues except during the kumod restart | the check sees the store answer, renders shared throttles and restarts kumod; credentials refused: one new `grant-client`, then local |
| **ns8-nats** (nimble, ultimate) | soft | connect attempt fails with a log warning; records queue in `ns8_nats.log_hook` | publish fails (no ack) → transient failure, retried after 1 min, back-off to 5 min, for **3 days**, then the record expires (still in the local logs) | no: separate queue | automatic drain when NATS answers; JetStream drops retries already stored within 2 minutes |
| **ns8-kafka**, direct mode | soft | nothing happens at start; the producer is built on the first batch | produce fails → the batch of up to 100 records is retried, same 3-day bound | no | automatic drain; duplicates possible (batch retried whole) |
| **ns8-kafka**, bridged mode | none (kumod talks to NATS only) | | | no | the bridge resumes its durable consumer |
| **Bridge** (Redpanda Connect in ns8-kafka) | none | | records accumulate in the NATS stream `KUMOMTA_<ID>`, unacked | no | catches up from its durable consumer, while the records are still in the stream |
| **ns8-seaweedfs** | none (only the archiver writes to it) | | the archiver cannot write, does not commit offsets | no | resumes from the last committed offset, while the records are still in the topic |
| **OpenBao** | soft (see [below](#openbao)) | kumod starts: no vault secret is read in `init`, except the manual store password, which the pre-start check cannot read either and then renders local throttles | secrets kept only in OpenBao cannot be read: DKIM signing, smarthost auth, webhook token, event passwords on reconnect | partly: see below | automatic once OpenBao answers; a provisioned token that expired meanwhile is provisioned again by the timer |
| **ns8-idp** | none | | dashboard logins fail | no | none needed |
| **ns8-parsedmarc** | none | | report deliveries fail; retried with back-off 1 min to 24 h, about 46 hours in total, then marked failed | no (reports stay in the inbound store for `inbound_retention_days`) | automatic retry; `replay-inbound-webhook-delivery` for failed ones |
| **ns8-dnshelper** | none | | `publish-dns-records` records `dnshelper_missing` or an error per domain, journal warning | no | the 15-minute timer republishes when records change, and once a day |
| **Traefik** | none for SMTP (kumod binds its ports on the host network) | | HTTPS injection, domain API, confirmation links and metrics unreachable; no certificate renewal | SMTP no; HTTP injection yes | automatic; `certificate-changed` installs a renewed certificate |
| **Peer tsa-daemon** (clustered) | soft | records for it are queued | records queue and are retried; its shaping overrides are ignored; warning `tsa_unreachable` when no designated host answers | no: shaping limits still apply | automatic |
| **kumomta-api** (inside the module) | soft | | messages of `store`, `webhook` and `parsedmarc` rules wait in kumod's inbound queue (retry 1 to 20 min, up to `max_age`); the domain API answers 502 through Traefik | no | `Restart=always` |
| **NS8 leader / cluster Redis** | none for kumod | | agent tasks fail: grants, dnshelper, parsedmarc deliveries (they use `import-reports` tasks), events from providers are not delivered | no | the callers retry (timers, delivery worker); save the settings again for grants |

### Valkey store in detail

See [cluster.md](cluster.md#failure-modes). While throttles are local,
**N instances can send up to N times the configured rates**: watch the
deferrals of the large mailbox providers during a long store outage, or
lower the per-domain limits temporarily. A store that keeps flapping
restarts kumod at each mode change (only the change from shared to local
waits for two failures).

Valkey's `maxmemory_mb` uses `noeviction`: when it is reached, writes fail
while `PING` still answers, so the health check does not fall back to local
throttles. How KumoMTA behaves when its throttle scripts fail on writes is
**not verified**. Keep `maxmemory_mb` at 0 (no limit) or well above the
throttle key volume (short-lived keys only).

### OpenBao

What OpenBao holds decides what degrades. The module's own credentials (HTTP
API, SMTP users, integrations, metrics, SRS key, internal token) are always
local, by design.

| Secret only in OpenBao | Effect while OpenBao cannot be read |
|---|---|
| DKIM key | messages of integrations (guarded), forwarded copies rewritten for a masked address, and replies through a masked address are **refused with 451 4.7.1** at reception (senders retry); other trusted mail (SMTP users, trusted networks, the admin injection user) is **sent unsigned**, with `ns8: DKIM signing ... failed` in the kumod log, and may fail DMARC (`init.lua`, `dkim_sign`) |
| ARC key of the forwarding (`forward_arc_domain`) | forwarded copies leave without the ARC seal of this hop (`ns8: ARC seal ... failed` in the log) |
| Smarthost password | deliveries through the smarthost fail authentication and are deferred |
| Webhook token | the webhook hook fails (Lua error), records are retried |
| Event passwords | existing broker connections keep working; a new connection (restart, new Lua context) fails and records spool |
| Manual store password | the store cannot be used: local throttles |
| Saving a new secret | `configure-module` fails with `openbao_write_failed` |

How long KumoMTA keeps using a DKIM signer or a KeySource value already loaded
before OpenBao went down is decided by KumoMTA's caches (**not verified**).

**Fallback chain** (`kumomta_ns8.vault_view`, `openbao_client.maintain`): the
provisioned token, else the pasted token, else local files. It reacts to the
*token* being unavailable (provisioning disabled, approval revoked, token
dropped), not to the *server* being unreachable: when OpenBao does not
answer, the stored tokens are kept (`retry`) and there is no automatic switch
to local copies of secrets that exist only in OpenBao. Copy them back first
with `copy-openbao-to-local` if you plan to stop using OpenBao
([openbao.md](openbao.md#turn-it-off)).

Provisioned tokens are periodic (24 h) and renewed every 8 hours. If OpenBao
is unreachable for more than 24 hours the token expires; when OpenBao is back,
the first request gets a 403, the timer provisions a new token (the approval
still applies) and restarts kumod with it.

A sealed OpenBao (manual unseal after a reboot or update) is the same as a
down one. With the `manual` unseal mode, every node reboot of the OpenBao
node needs an operator before DKIM keys kept in OpenBao are usable again;
choose `auto` or `transit` unseal, or keep DKIM keys local, when that is not
acceptable ([ns8-openbao unseal modes](https://github.com/geniusdynamics/ns8-openbao/blob/main/docs/unseal.md)).

Removing the ns8-openbao instance revokes the module's tokens: secrets that
exist only there are lost to KumoMTA. Run `list-openbao-only-secrets` and
`copy-openbao-to-local` before.

### Event sinks: removal and credentials

- A provider instance removed: `module-removed` makes KumoMTA forget its
  credentials and mark the sink `provider_not_found`; records keep spooling
  until another instance is chosen, or expire after 3 days.
- A failed grant is a warning (`events_grant_failed`, `events_grant_invalid`,
  `events_provider_not_found`, `events_kafka_mechanism_unsupported`), never an
  error: the hook answers `451 no NATS credentials yet` (or Kafka) and the
  records wait.
- A client revoked on the provider side is not detected: see
  [security.md](security.md#rotation-in-practice).
- Each ns8-kafka `grant-client` and `revoke-client` restarts the Kafka broker
  (about 15 seconds; the PLAIN users are read at start): turning on direct
  mode briefly interrupts every Kafka client, including the bridge and the
  archiver of that instance.

## Cascading failures

| Chain | Bound | What fills | Monitor | Mitigate |
|---|---|---|---|---|
| Broker down → hook records spooled | 3 days per record (`max_age`), then expiry | `kumomta-spool`, **the same volume as the mail queue**; about 1 KB per record ([events.md](events.md#delivery-guarantees-and-back-pressure)) | `get-queue-status`: `event_sinks[].queued`, `spool_free_percent`; Prometheus `queued_count_by_provider{provider="ns8_nats.log_hook"}` | size the spool for record rate × outage; fix the broker or turn the sink off (records already queued stay until they expire) |
| Spool disk full | none | mail and records share the disk; the local logs (`kumomta-logs`, 7 days) are on the same node disk | `spool_free_percent`, node disk alerts | what KumoMTA does when the spool cannot be written is **not verified**: treat it as a mail outage and keep a margin |
| Logging faster than the spool | `back_pressure` 128000 records in memory per hook | kumod memory, then the logging of new records waits | kumod latency | per [events.md](events.md#delivery-guarantees-and-back-pressure) this happens only when the disk cannot keep up, not when a broker is down |
| Kafka down (bridged) → backlog in JetStream | `events_nats_max_age_hours` (default 168 h); the stream has `max_bytes` 0 and `discard: old` | ns8-nats `nats-data` volume; past the age, the oldest records are dropped **before reaching Kafka** | ns8-nats `get-server-status` (streams), NUI consumer pending | raise `events_nats_max_age_hours` before long maintenance; ns8-nats sets no JetStream storage limit of its own, so the nats-server default applies (**not verified**) |
| Bridge down → same as above | same | same | ns8-kafka `get-kafka-status` | |
| SeaweedFS down → archiver backlog in Kafka | the topic retention (KumoMTA topic default 720 h; ns8-kafka default 168 h) | `kafka-data`; records older than the retention are deleted **unarchived**: a gap in the archive | `kafka-consumer-groups.sh --describe` for the group `<kafka id>-archive` (lag), ns8-seaweedfs `get-s3-status` | keep the retention longer than the longest storage outage you accept |
| SeaweedFS disk below `min_free_space_percent` (5 %) | | volumes become read-only, archiver writes fail | `get-s3-status` (disk and volume figures, read-only volumes) | add disk; a SeaweedFS backup also marks volumes read-only for its duration (writes go to new volumes) |
| Valkey down → local throttles | until the store answers | rates up to N × the limits across N instances | `cluster_degraded` warning | Valkey cluster mode (3+ members) for failover |
| OpenBao sealed → DKIM unavailable | until unsealed | 451 for integration traffic, unsigned mail otherwise | kumod log, `get-openbao-client-status`, OpenBao `vault_core_unsealed` metric | auto/transit unseal, HA, or local DKIM keys |
| dnshelper missing → records not published | | new sending domains stay `pending`; with `require_verified_domains` the integrations cannot send from them | `list-domains` (DNS state) | publish the records by hand |
| Traefik down → no certificate renewal | until the certificate expires | SMTP STARTTLS with an expired certificate | certificate expiry | fix Traefik; the stored copy in `state/tls` keeps working meanwhile |
| Event mode change → kumod restart | one restart | SMTP sessions reconnect; queues stay in the spool | | change modes outside peak hours |

## Mail never waits for optional sinks: why

- Each sink is a log hook with its own queue (`log_hooks:new`), separate from
  the scheduled mail queues; a broker failure is a `kumo.reject(451)` inside
  the hook queue, so only that hook's records are retried.
- The shaping IP limits skip the hook queues (`add_ip_limits` ignores
  `.log_hook`, `.tsa.kumomta` and `.ns8.kumomta` domains).
- A failed grant leaves the hook without credentials: its records wait, the
  mail is untouched (`kumomta_events.reconcile` never raises).
- The local disk logs are always on, whatever the sinks do.

The only paths by which an optional component can slow mail are the shared
spool disk (above), the back-pressure limit, and kumod restarts (event mode
changes, store mode changes, OpenBao token changes).
