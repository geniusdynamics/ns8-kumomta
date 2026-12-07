# Security model of a KumoMTA deployment

This page describes the trust boundaries of KumoMTA on NethServer 8 and its
companion modules, how every credential is issued, stored, rotated and
removed, what is exposed on which network, the known weaknesses, and a
hardening checklist. The component map is in
[architecture.md](architecture.md).

## Trust boundaries

```mermaid
flowchart LR
  subgraph public["Public network (untrusted)"]
    smtp["SMTP clients<br/>and recipient MX"]
    web["HTTPS clients:<br/>platforms, Prometheus,<br/>dashboard users"]
  end
  subgraph node["NS8 node"]
    traefik["Traefik"]
    subgraph kumo["ns8-kumomta (module user, rootless)"]
      kumod["kumod"]
      api["kumomta-api<br/>127.0.0.1"]
      files[("state/ 0600:<br/>secrets, dkim, tls")]
    end
  end
  subgraph vpn["Cluster VPN (WireGuard, trusted zone)"]
    providers["ns8-valkey, ns8-nats,<br/>ns8-kafka, ns8-seaweedfs,<br/>ns8-openbao (vpn_api)"]
    peers["kumomta peers,<br/>tsa-daemons"]
    redis["NS8 cluster Redis<br/>(tasks, records, events)"]
  end
  smtp <-->|"25 / 587"| kumod
  web -->|"443"| traefik
  traefik --> kumod
  traefik --> api
  kumod <--> providers
  kumod <--> peers
  kumo <--> redis
```

| Boundary | Who is trusted | Enforced by |
|---|---|---|
| Public to kumod (SMTP) | nobody by default; relay only for trusted networks, loopback (`trust_loopback`), the cluster network (`cluster_relay`), SMTP AUTH users and integration credentials | kumod policy (`relay_hosts.toml`, `smtp_server_auth_plain`), submission guardrails |
| Public to the HTTPS routes | integration credentials (scopes), the `metrics` user | kumod `http_server_validate_auth_basic`, `acl.toml` (no trusted host), `kumomta-api`, Traefik IP allowlists |
| Cluster VPN to the companion services | each consumer module with its own user | per-client users and ACLs of the providers; the VPN itself (any host on it can open a connection) |
| Cluster VPN to tsa-daemon | the VPN addresses of the kumomta peers of the same store | source address only: tsa-daemon has no authentication ([cluster.md](cluster.md#security)) |
| Module to module (agent tasks) | modules holding a declared role | NS8 authorizations (`org.nethserver.authorizations`), plus approval gates (OpenBao approval, dnshelper access rules, `set-peer-access`) |
| Cluster administrators | full control | NS8: they can read task outputs and run every action |

### Threat model

| Threat | Mitigation | Residual risk |
|---|---|---|
| Open relay abuse from the internet | relaying needs a trusted network, AUTH or an integration credential; the inbound listener accepts only inbound domains otherwise | a leaked SMTP or integration password; use per-integration rates and [submission guardrails](submission-guardrails.md) |
| Stolen integration credential | scopes (`inject`, `smtp`, `domains`...), tenant binding, `max_message_rate`, `api_allowlist`, verified sending domains | until the credential is changed |
| Another module of the cluster reading KumoMTA's queues or keys | rootless module user, 0600 files; the kumod API on loopback with basic auth | root on the node |
| A rogue or compromised module on the VPN | per-client users on every provider; `natsclient`, `kafkaclient`, `s3client`, `valkeyclient` granted only to modules whose image declares them | any image can declare a role (OpenBao adds an approval; the others do not); NATS `_INBOX.>` is shared (below) |
| Traffic sniffing between nodes | WireGuard encrypts the cluster VPN | none of the VPN-only listeners use TLS: a host on the VPN, or root on a node, sees clear text |
| Secrets leaked through Redis, argv, logs or reader actions | passwords only in task outputs of guarded actions, stored in 0600 files; reader actions return `*_set` markers | NS8 keeps task outputs in Redis for a while, readable by cluster administrators (OpenBao avoids this with response wrapping) |
| Theft of a backup | Restic repositories are encrypted; the provisioned OpenBao token is never backed up | the backup holds 0600 secrets (DKIM keys unless in OpenBao, smarthost password, SRS key, client passwords) |
| Dashboard takeover | dashboards off by default, never without OIDC login | without `oidc_allowed_groups` every user of the realm gets full access |

## Credential lifecycle

| Link | Issued by | Stored by KumoMTA | Rotated | Revoked / cleaned up |
|---|---|---|---|---|
| ns8-valkey client (`ns8c-<module id>`) | `grant-client` of the chosen ns8-valkey, no input | `state/secrets/cluster_redis_password` (0600); user and `cluster_id` in `state/cluster/store.json` | every call rotates; KumoMTA calls it only without credentials, on another instance, or when the store refuses them (`Authentication` error), then restarts kumod | `revoke-client` when leaving the store and on `destroy-module`; ns8-valkey drops the user on `module-removed` |
| Manual Redis store password | the administrator | 0600 file, or OpenBao `<path>/cluster_redis` (shared by the peers using the same path or the same OpenBao group) | by saving a new `cluster_redis_password` | `cluster_redis_password_clear` |
| ns8-nats client (user = module ID) | `grant-client` with `publish` and `stream` | `state/secrets/events_nats_password` (0600) or OpenBao `<path>/events_nats` | first use, another instance, other parameters (stream retention), provider record moved, clone or restore, password missing, OpenBao backend changed | `revoke-client` when switching instance, turning the sink off and on `destroy-module`; ns8-nats drops it on `module-removed` |
| ns8-kafka client (`ns8c-<module id>`, direct mode) | `grant-client` with `topics` and `produce` | `state/secrets/events_kafka_password` (0600) or OpenBao `<path>/events_kafka` | as NATS; each grant also restarts the Kafka broker (PLAIN users are read at start) | `revoke-client` when switching instance, back to bridged, sink off, `destroy-module`; ns8-kafka drops it on `module-removed` |
| OpenBao pasted token | the OpenBao administrator | `state/openbao.env` (0600, backed up) | by pasting a new token | turning OpenBao off removes the file |
| OpenBao provisioned token | `provision-client` of ns8-openbao, response-wrapped (120 s, single use, `creation_path` checked) | `state/openbao-client/token` and `*.group-token` (0600, directory 0700), never backed up nor cloned | renewed every 8 hours (period 24 h), new token at ~25 days (explicit max TTL 30 days) or after a 403; the old one is revoked once the new one is stored | dropped when provisioning is disabled or the approval revoked (fallback to the pasted token, then local files); ns8-openbao revokes on `module-removed` |
| Peer access to cluster settings and DKIM keys | `set-peer-access` on the source | grants in `state/peer-access/` (not cloned) | | `set-peer-access` `allowed: false`; already copied keys and passwords stay with the peer: rotate them when retiring a peer |
| kumod HTTP API (`ns8-admin`), metrics user, SMTP users, integrations, SRS key, internal token | generated or set locally | 0600 files under `state/secrets` (SMTP and integration passwords as salted SHA-256) | by saving new values | never in OpenBao: the module must work while OpenBao is down |

Bridge and archiver credentials belong to ns8-kafka: it asks ns8-nats
(`consumer: true`) and ns8-seaweedfs (`access: readwrite`) and keeps them in
its `state/secrets.env` (0600). The dashboards' OIDC client secrets
(`register-client` of ns8-idp, or entered by hand) stay in the provider
modules' 0600 files.

### What the providers keep

| Provider | Server-side form of the client secret |
|---|---|
| ns8-valkey | SHA-256 in the Valkey ACL; the clear password is not kept |
| ns8-nats | bcrypt hash in the rendered server config |
| ns8-kafka | salted SCRAM keys in the KRaft metadata, **plus the clear password** in `state/plain-users.env` (0600) for SASL/PLAIN |
| ns8-seaweedfs | clear secret key in `state/clients.json` (0600): SigV4 needs it |
| ns8-openbao | token accessors in `state/client-access.json` (0600), never tokens |

### Rotation in practice

There is no "rotate now" action for the event streaming credentials. A new
grant happens when the module has a reason (table above). To force one:

- change a grant parameter and save (for example `events_nats_max_age_hours`
  or `events_kafka_retention_hours`), or switch the sink to another instance
  and back, or turn the sink off and on again (a mode change restarts kumod);
- after a clone or a restore the new instance always gets its own
  credentials.

Revoking a client on the provider side (an administrator running
`revoke-client` with `client_id` on ns8-nats or ns8-kafka) is **not
detected** by KumoMTA: the event sinks have no authentication failure
handling, unlike the Valkey store. The records stay spooled and are retried
until a new grant is triggered as above, or until they expire after 3 days.

Valkey: revoke the client on ns8-valkey; the next health check sees the
authentication failure, asks for a new password and restarts kumod.

OpenBao: provisioned tokens rotate by themselves; revoking the approval in
ns8-openbao makes the module fall back at its next timer run.

## Network exposure

| Port | Module | Bound to | Reachable from |
|---|---|---|---|
| `inbound_port` (25), `submission_port` (587) | kumomta | all addresses (host network) | public, opened with `add-public-service` |
| 443, `api_host` | kumomta via Traefik | Traefik | public; `api_allowlist` restricts `/api/inject` and `/api/v1`, except the confirmation and alias links meant for recipients |
| 443, `metrics_host` | kumomta via Traefik | Traefik | public by default (`metrics_public`), or private networks, the cluster network and `metrics_allowlist`; password always required |
| `TCP_PORT` (kumod API), second port (`kumomta-api`) | kumomta | `127.0.0.1` | node only |
| third port (tsa-daemon) | kumomta | `127.0.0.1`, or the node VPN address when clustered | VPN peers of the same store (source address check) |
| Valkey client ports | ns8-valkey | VPN address and loopback | cluster VPN |
| `TCP_PORTS[0]` (client) | ns8-nats | VPN address and loopback | cluster VPN; monitoring (8222) and dashboard on loopback |
| client port | ns8-kafka | VPN address | cluster VPN; dashboard on loopback |
| S3 and Iceberg ports | ns8-seaweedfs | VPN address and loopback | cluster VPN; optional public S3 through Traefik (`s3_host`) |
| OpenBao API | ns8-openbao | Traefik (public host name) unless `public_access` is off; `vpn_api` on the VPN address | public and/or cluster VPN |
| Keycloak | ns8-idp | loopback, routed by Traefik | public host name |

The only ports a KumoMTA deployment opens on the public interface are the
SMTP listeners and Traefik's 80/443. Everything else listens on loopback or
on the cluster VPN.

## Single sign-on for the dashboards

None of the dashboards is needed to run mail. Each is off by default and
never exposed without a login:

| Dashboard | Module | Login | Connects to the service as |
|---|---|---|---|
| NUI | ns8-nats | oauth2-proxy, OIDC | `ns8dashboard` (full access to NATS) |
| Kafbat UI | ns8-kafka | native OIDC (redirect `/login/oauth2/code/ns8`) | the module admin (super user) |
| weed admin | ns8-seaweedfs | oauth2-proxy (the OSS dashboard has no OIDC of its own) | the dashboard runs without a password on the pod loopback |

With `oidc_provider` set to an ns8-idp instance, the module binds the chosen
user domain (`cluster:accountconsumer`) and registers its client with
`register-client` (`idp@any:clientadm`); it registers again on
`service-oidc-changed`. With `manual`, any OIDC provider works (ns8-keycloak,
goauthentik, zitadel). ns8-idp is pre-1.0: pin its version and follow its
release notes.

**Always set `oidc_allowed_groups`** when the realm serves other users: without
it every account of the provider gets full control of the broker or the
storage (READMEs of ns8-nats, ns8-kafka, ns8-seaweedfs). The group check needs a
`groups` claim in the token.

KumoMTA has no dashboard of its own: its UI is the NS8 module page, protected
by the NS8 administrator login.

## Known weaknesses

These are accepted trade-offs, documented by the modules themselves:

1. **SASL/PLAIN for Kafka direct mode.** The librdkafka bundled with the
   KumoMTA image supports only PLAIN, without TLS. The password crosses the
   network in clear inside the SASL_PLAINTEXT connection, protected only by
   the WireGuard VPN, and ns8-kafka must keep the clear password
   (`plain-users.env`). Bridged mode avoids it: KumoMTA then holds no Kafka
   credential, and the bridge uses SCRAM-SHA-512 inside the ns8-kafka pod.
2. **Shared `_INBOX.>` in NATS.** Every NATS client gets subscribe on
   `_INBOX.>` because KumoMTA cannot set a custom inbox prefix, so a client
   could read replies (JetStream acks) meant for another client. Grant
   `natsclient` only to trusted modules.
3. **No TLS on VPN-only listeners.** Valkey, NATS, Kafka, SeaweedFS S3 and the
   OpenBao cluster network API are plain text; the VPN encrypts traffic
   between nodes, but traffic on the same node and anything on the VPN is
   not encrypted by the service.
4. **tsa-daemon has no authentication**: access by source address
   (the VPN addresses of the peers), see [cluster.md](cluster.md#security).
5. **Task outputs.** `grant-client` returns the password in its task output,
   which NS8 keeps in Redis for a while, readable by cluster administrators.
   Only ns8-openbao uses response wrapping. (The exact retention of these
   outputs was **not verified**; [cluster.md](cluster.md#security) states
   eight hours for the `reveal-*` results.)
6. **Encrypted archives need the OpenBao backup.** If SeaweedFS objects are
   encrypted with an OpenBao transit key (an optional feature being added in
   parallel, not on the current ns8-seaweedfs branch), the archive is
   unreadable without the OpenBao data and its unseal or recovery keys. The
   same holds for DKIM keys kept only in OpenBao: back up ns8-openbao with the
   same care as the mail data, and keep the unseal keys outside the cluster.
7. **Shared peers keep what they received.** Revoking `set-peer-access` stops
   future reads only.
8. **Any image can declare a client role** of ns8-valkey, ns8-nats, ns8-kafka
   and ns8-seaweedfs; only ns8-openbao adds an administrator approval. Review
   the authorizations of every module you install from a third-party
   repository.

## Hardening checklist

SMTP and APIs:

- [ ] Keep `trust_loopback` and `cluster_relay` on only if local services and
      cluster modules must relay without authentication.
- [ ] Use integration credentials with the narrowest scopes, a tenant, a
      `max_message_rate`, and `require_verified_domains` on.
- [ ] Set `api_allowlist` to the platforms' addresses.
- [ ] Turn `metrics_public` off or set `metrics_allowlist`; use a long
      `metrics_password`.
- [ ] Turn on `lets_encrypt` so SMTP STARTTLS uses a trusted certificate.

Secrets:

- [ ] Prefer OpenBao client provisioning (`vault_auth` `provisioned`) over a
      pasted token; with a cluster, approve the KumoMTA group so peers share
      DKIM keys through `ns8-kv/groups/...`.
- [ ] Enable `vpn_api` and turn `public_access` off on ns8-openbao when only
      cluster modules use it.
- [ ] Choose the OpenBao unseal mode deliberately: `manual` protects stolen
      disks but leaves OpenBao sealed after every reboot (see
      [dependencies.md](dependencies.md#openbao)).
- [ ] Keep the module's own credentials local (the module does this by
      design) and back up ns8-openbao.

Brokers and storage:

- [ ] Use bridged mode unless direct mode is needed.
- [ ] Grant `natsclient`, `kafkaclient` and `s3client` only to trusted
      modules (check `list-clients` on each provider).
- [ ] Give analytics tools their own read-only keys (ns8-seaweedfs
      `access: read`, Kafka `consume` only), never the module credentials.
- [ ] Keep the public S3 route (`s3_host`) off unless external tools need it.

Dashboards:

- [ ] Leave dashboards off unless used; when on, set `oidc_allowed_groups`
      and use Let's Encrypt.

Cluster:

- [ ] Grant `set-peer-access` only to instances of the same mail organization,
      and rotate the store password and DKIM keys when retiring a peer.
- [ ] Keep every node's VPN address stable; review the trusted zone.

Monitoring and backups:

- [ ] Watch the warnings of `get-configuration` (`cluster_degraded`,
      `tsa_unreachable`, `events_*`, `openbao_*`) and the spool free space
      (see [operations.md](operations.md#monitoring)).
- [ ] Encrypt and protect the backup repositories: they contain 0600
      secrets.
