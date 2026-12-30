# Shared Rspamd and ClamAV scanners

**Status: proposed V1 contract for the standalone modules.** KumoMTA already
calls one external Rspamd URL. A standalone Rspamd provider can serve that
same URL to several MTAs and, if configured, require a ClamAV result before
returning a verdict. Installing either provider must not change the policy
of an existing MTA. This page does not add scanners to the KumoMTA image.

## What works today

- [Submission guardrails](submission-guardrails.md#scan-with-rspamd) POST the
  message bytes to `rspamd_url` with `Content-Type: application/octet-stream`
  and an optional `Password` header. This applies to submissions under a
  tenant policy, before DKIM signing; it is not a global outbound filter.
- With `inbound_spam_check`, [inbound rule domains](forwarding.md#rules)
  use the same URL and secret, adding `From`, repeated `Rcpt`, `Helo`,
  `Hostname` and, when available, `IP` as HTTP headers. Ordinary relay
  routes do not thereby acquire a scanner. The
  [Lua policy](../imageroot/templates/init.lua) gives outbound requests **3
  seconds** and inbound requests **20 seconds**. There is no provider pool,
  automatic discovery, direct ClamAV client or mandatory scan of all mail.
- A manually configured external HTTP(S) URL continues to work as before;
  omit `rspamd_password` to keep its value or use `rspamd_password_clear`
  to remove it. `get-configuration` exposes `rspamd_password_set`. The
  [validator](../imageroot/actions/configure-module/01validate) disallows URL
  credentials, query strings and fragments. A managed endpoint must use
   HTTPS and a per-consumer password even though legacy external URLs are
   less restrictive. Current KumoMTA uses the default HTTP client redirect
   behavior; configure the final gateway URL and ensure the gateway never
   returns redirects.

NethServer's [mail-rspamd](https://github.com/NethServer/ns8-mail/tree/f946c08aae885938631dd8dd4775d8ee0df938a7/rspamd)
and [mail-clamav](https://github.com/NethServer/ns8-mail/tree/f946c08aae885938631dd8dd4775d8ee0df938a7/clamav)
are components of one mail module. Postfix uses a [milter](https://github.com/NethServer/ns8-mail/blob/f946c08aae885938631dd8dd4775d8ee0df938a7/postfix/usr/local/lib/templates/main.cf);
[Bayes uses persistent Redis](https://github.com/NethServer/ns8-mail/blob/f946c08aae885938631dd8dd4775d8ee0df938a7/rspamd/etc/rspamd/local.d/classifier-bayes.conf)
while [general Redis traffic is volatile](https://github.com/NethServer/ns8-mail/blob/f946c08aae885938631dd8dd4775d8ee0df938a7/rspamd/etc/rspamd/local.d/redis.conf).
Its [AV template](https://github.com/NethServer/ns8-mail/blob/f946c08aae885938631dd8dd4775d8ee0df938a7/rspamd/usr/local/templates/antivirus.conf.j2)
enables antivirus when a ClamAV endpoint is set,
scans the whole message and can skip large inputs. Its [clamd configuration](https://github.com/NethServer/ns8-mail/blob/f946c08aae885938631dd8dd4775d8ee0df938a7/clamav/etc/clamav/clamd.conf)
uses a Unix socket and TCP **loopback** port 11330. Those are not shared
provider ports or credentials. The standalone repositories are
[ns8-rspamd](https://github.com/geniusdynamics/ns8-rspamd) and
[ns8-clamav](https://github.com/geniusdynamics/ns8-clamav); a repository
name alone does not establish that an installed version implements V1.

## V1: who connects to whom

```text
kumomta1 ─┐                Rspamd provider              ClamAV provider
          ├── HTTPS ──► scan-only /checkv2 ── HTTPS ──► /v1/scan ── Unix socket ──► clamd
kumomta2 ─┘                     │             if AV required                         ▲
                                └── private normal worker ── private Redis           │
                                                                            FreshClam updates DB
```

An operator gives each KumoMTA instance the **full** managed `/checkv2`
URL and its own `rspamd_password` using the existing settings. There is
still one selected URL per MTA. For example, two MTAs can use `rspamd1`
and a third can use `rspamd2`; both providers may select the same `clamav1`
and a second `clamav2` as standby. All can live on one node or on different
nodes of the same cluster. No component needs to share a host directory,
network namespace or fixed host port with another module.

Each provider reserves one NS8 TCP port per instance. Publish **only** its
authenticated gateway on the node's WireGuard address; use that same private
address on the same node. Do not open a public firewall service or Traefik
route. Bind raw workers/controller/Redis/clamd only to a private pod network
or permission-restricted Unix socket. Host loopback alone is not isolation
from other modules on the host. WireGuard authenticates nodes, not modules.
Give each provider a distinct DNS name pointing to its mesh IP. Issue a
server certificate with that exact DNS subject alternative name (SAN),
serve the intermediate chain, and use the DNS name for the HTTPS URL and
TLS server name. An operator can use a publicly trusted CA with DNS-based
validation for a domain they control; the scan service still listens only
on the mesh. Alternatively, distribute the operator CA root out of band to
the actual HTTPS client's trust store. For KumoMTA, use a CA the running
image already trusts or provision and verify the image's trust store:
`rspamd_url` and `rspamd_password` do not install a CA. Never bootstrap
trust from the service record. Check chain, hostname and expiry from the
consumer container before enabling the link; keep verification enabled.
Renew the leaf under the same trusted root and name before expiry. For
root rollover, install the new root first, switch the server chain, then
retire the old root. A different name requires operator approval.

### Discovery and permission to scan

Use [NS8 service records](https://nethserver.github.io/ns8-core/modules/service_providers/)
for addresses, not credentials. The following names and fields are part
of this proposal (Redis hash values are strings):

| Provider service key | Required fields beyond `module_uuid`, `node`, `host`, `port` |
|---|---|
| `module/<id>/srv/tcp/rspamd-scan` | `version=1`, `scheme=https`, `tls_name`, `path=/checkv2`, `auth=password-header`, `max_bytes`, `av_mode=off\|required` |
| `module/<id>/srv/tcp/clamav-scan` | `version=1`, `scheme=https`, `tls_name`, `path=/v1/scan`, `auth=bearer`, `max_bytes` |

`host` is the current node VPN IP; `tls_name` is the DNS SAN resolving to
that IP. `max_bytes` is the largest raw request body accepted, in bytes.
Rspamd advertises the effective limit across its gateway, worker and all
configured mandatory AV providers. Discover candidates with
`agent.list_service_providers(rdb, "clamav-scan", "tcp")` (likewise for
`rspamd-scan`) over the cluster's authenticated Redis connection. Only
the provider's authorized publisher writes its own record. Persist the
operator's chosen provider **UUID and TLS name** per binding, separately
from discovery. Match the module ID/UUID and node to cluster inventory,
verify `host` against that node's VPN address, require DNS to resolve to
the validated address, and require the exact scheme, version, path and
auth mode before connecting. Enforce the validated destination at connect
time; do not send a credential or message on a mismatched record, TLS
failure or redirect. Current KumoMTA consumes only the operator-verified
URL and password, not these records.
Atomically replace or delete the hash on configure/move/remove, then emit
`service-rspamd-scan-changed` or `service-clamav-scan-changed` with
`{key,module_id,module_uuid}`. Rspamd re-reads its selected AV records on
startup, on matching events and after missed events. Current KumoMTA
needs an operator to change the URL if the endpoint moves.

A concrete V1 binding needs no secret-returning `get-*` action:

1. An administrator generates a fresh 32-byte random secret per
   provider/consumer pair. The wire token is its unpadded base64url text.
   `authorize-scan-consumer` accepts `consumer_module_id`,
   `consumer_module_uuid` and `token_sha256` (lowercase hex SHA-256 of
   the ASCII wire token). The provider verifies the ID/UUID with cluster
   inventory and stores only the verifier. The administrator installs
   the token in the consumer's write-only secret setting for that UUID.
2. Restrict `authorize-scan-consumer` and `revoke-scan-consumer` to
   administrators; a module cannot grant itself rights by submitting a
   module ID. An identical grant is idempotent. Replacing the verifier for
   the same UUID rotates the key; the old token stops working immediately.
   Revoke takes `consumer_module_uuid`, removes the verifier before returning
   and succeeds if already absent. Test rotation with two consumers; do not
   change the other binding. Interrupted rotation may defer mail; it cannot
   cause unauthenticated scans. Compare verifiers in constant time.
3. Use the token only on its provider/consumer binding; it proves possession
   of that grant, not the runtime identity of the sending module. Revocation
   applies to new requests (including on reused connections); a scan already
   admitted may finish. Store consumer tokens and server keys in private
   files (0600) or a secret store. Never publish them in service records,
   discovery events, command lines, read actions, URLs or logs. Use a
   protected write-only input or a privileged local secret import if the
   task channel cannot keep inputs out of history and diagnostics.
   Reader/status output can show linked UUIDs, timestamps and whether a
   credential is set.

### The two scan endpoints

| Link | Request | Result |
|---|---|---|
| KumoMTA → Rspamd | `POST /checkv2`, `Password: <token>`, `application/octet-stream`, full RFC 5322 message. Envelope headers are optional; preserve repeated `Rcpt`. Allowlist only the envelope headers listed above; do not forward `Password` or caller-supplied scan settings to the worker. | `200 application/json`, with a validated `action`, numeric `score` and `is_skipped:false`. Return a non-200 on incomplete scans or invalid worker responses. No redirects. |
| Rspamd → ClamAV | `POST /v1/scan`, `Authorization: Bearer <token>`, `application/octet-stream`, the same whole message. No filenames, paths, URLs or SMTP credentials. | `200 application/json` with `{"verdict":"clean"}` or `{"verdict":"infected"}`. No other value means success. `413` exceeds the input limit; `422` means content could not be fully inspected under the configured policy; `429` busy; `503` scanner/database unavailable. |

Both endpoints authenticate before reading/forwarding the body, reject missing
or revoked credentials with `401`, and expose no controller, training, file
scan, reload or administration operations. Reject other paths and methods,
including queries; reject duplicate credential headers. `Password` is
gateway authentication: the [upstream protocol](https://docs.rspamd.com/developers/protocol/)
documents that header for controller commands, not per-binding authorization
on a normal worker's `/checkv2`. Never route this endpoint to a controller.
Accept only uncompressed message bodies in V1; bound the actual bytes read,
even without a trustworthy `Content-Length`. Do not keep messages after the
request. Stream or use bounded per-request storage; cap concurrency, queue
length, wait time and response size.

The **ClamAV gateway is new**, not an HTTP API in clamd. [ClamD's documented
protocol](https://github.com/Cisco-Talos/clamav-documentation/blob/main/src/manual/Usage/ClamdProtocol.md) has no
native authentication or TLS. Use `LocalSocket` in the provider, no
`TCPSocket`; only the gateway and local maintenance processes can access
the socket. Send `zINSTREAM` and NUL, followed by chunks prefixed with
four-byte big-endian lengths, then a zero-length chunk. Read a complete
NUL-terminated result. `stream: OK` means no detection within the configured
scan policy; a malware `FOUND` means infected. Classify limit and encryption
heuristics (for example `Heuristics.Limits.Exceeded*` and
`Heuristics.Encrypted.*`) before treating any other `FOUND` as infected.
Map an input quota error to `413`, a known inspection limit or encrypted
content to `422`, and a daemon `ERROR`, truncated/unrecognized reply or
timeout to `503` unless a specific limit is positively identified. The
gateway constructs the command itself; it never proxies a
caller-selected clamd command or uses a shared filesystem.

The **Rspamd gateway** enforces `av_mode`. With `off`, call only the private
Rspamd normal worker. With `required`, call the selected ClamAV service
first: clean → submit to the worker; infected → return `action:"reject"`,
`score:0`, `is_skipped:false` (`action`, not score, is authoritative);
incomplete/unavailable → non-200, normally `503`. Then apply the
[Rspamd HTTP protocol](https://docs.rspamd.com/developers/protocol/):
accept only a complete result with explicit `is_skipped:false`, a finite
numeric score and an action from the table below. For example,
`{"action":"no action","score":0,"is_skipped":false}`. A timeout or
unsupported action (including a custom action) must not become `no action`.
There is no opportunistic “try AV, deliver anyway” mode. Do not scan a second time
in the worker. The upstream [antivirus module](https://docs.rspamd.com/modules/antivirus/)
and its [ClamAV client](https://github.com/rspamd/rspamd/blob/5ff9d95a7090b7ecadb948aa0911eaf7d076a12d/lualib/lua_scanners/clamav.lua)
speak native `INSTREAM` over a socket, **not** HTTPS to `/v1/scan`; setting
`servers` to the gateway URL would not implement this contract.

### Verdicts, timeouts and limits

| Result seen by KumoMTA | Tenant-policy submission | Inbound rule-domain scan |
|---|---|---|
| `no action` (or `accept`) | Continue | Continue |
| `reject` (including confirmed malware) | `550` | `550` before delivery |
| `soft reject` or `greylist` | `451` | `451` |
| `add header` or `rewrite subject` | `451`; keep content intact | Mark spam; refuse forwarding, retain spam flag for store/webhook |
| No valid verdict: timeout, auth error, non-200, skipped scan | `451`; HTTP injection reports failure per recipient | `451` |

The managed gateway must reject malformed JSON, missing fields and unknown
actions itself: today's inbound Lua handler does not reject every unknown or
missing action in an otherwise valid JSON object. A valid spam/malware
rejection is final; never ask another server for a more favourable verdict.

Each Rspamd instance may use one or an ordered list of equivalent ClamAV
UUIDs using equivalent raw limits, inspection policy and signature freshness
rules, with a distinct credential per link. Try at most one standby for a
connection failure/timeout, `429` or `503`, within **one overall deadline**,
never restarting the timer per hop. Skip temporarily unhealthy endpoints, probe
with backoff, and resume the preferred provider on recovery. Do not retry
oversize, uninspectable content, identity mismatches or invalid credentials.
Budget both AV attempts **and** the spam scan beneath KumoMTA's
3-second outbound deadline (for example, a 2.5-second gateway budget).
If they do not fit, return a temporary failure. Loss of every mandatory
scanner defers affected mail; unrelated flows continue. For Rspamd failure,
V1 KumoMTA defers until recovery or the operator switches **both URL and
credential** to an equivalent provider. Multiple instances are not automatic
HA or a shared training database.

Set the accepted MTA message size at or below the smallest gateway/worker
limit whenever all accepted sizes must be scannable. Example test profile:
10 MiB raw message (`max_bytes=10485760`) at both gateways, `StreamMaxLength`
and `MaxFileSize` at least that large. Bound expansion separately with
`MaxScanSize`, `MaxRecursion`, `MaxFiles` and `MaxScanTime`; enable `ScanMail`,
`ScanArchive`, heuristic alerts and `AlertEncrypted`. The
[upstream clamd settings](https://github.com/Cisco-Talos/clamav/blob/206f853cdf80c99733fdf8ba46894461f97ac3d1/etc/clamd.conf.sample)
document `AlertExceedsMax` for `MaxFileSize`, `MaxScanSize` and `MaxRecursion`,
not for every internal limit. A complete HTTP body and `stream: OK` alone
do not prove every MIME part or archive entry was inspected. Define the
supported inspection profile and qualify pinned versions with boundary
fixtures. If the engine silently skips a case required by that profile,
the gateway must reliably detect and refuse it or the provider cannot
serve that required profile. An MTA with its
own explicit SMTP size policy may reject oversize at admission. Otherwise a
scanner refusal is a deferral, never a clean pass. A permanent size mismatch
needs operator correction; retrying unchanged will not fix it.

### Operations and acceptance

| Owner | State, readiness and recovery |
|---|---|
| Rspamd | One private Redis/Valkey per provider for persistent Bayes data; keep caches volatile. All MTAs using the same provider share its policy/learning, so use separate instances for separate trust domains. Workers in different providers train independently. Do not use NS8 control Redis or Kumo's throttle store. Back up a consistent database snapshot and operator rules/maps; restore before serving. Scan credentials never grant learning rights. See [upstream Redis configuration](https://docs.rspamd.com/configuration/redis/). |
| ClamAV | Keep the signature database in a dedicated volume across restarts. Use [FreshClam](https://docs.clamav.net/manual/Usage/SignatureManagement.html), reload and verify the **loaded** DB version/date. A usable DB plus a probe scan is required for readiness; `PING` alone is insufficient. Expose a stale warning (example: 24 h) and configured hard age (example: 72 h); missing DB or hard age exceeded means `503`. Back up local signatures/config; rebuild downloadable official DBs on restore before declaring ready. |
| Both | Install with no public listeners or grants. Configure idempotently; validate before atomically activating policy, TLS and bindings. Update one instance at a time, retaining caps and policy; drain before stopping. Back up intended links, policy and protected TLS material via NS8 state include/dump hooks; exclude temp messages and caches. Restore with grants disabled until reauthorized so old backups cannot revive revoked tokens. A clone gets new identity, keys, grants and port. Never inherit live access. Remove discovery and grants on destroy; show linked consumers before planned removal. A lost provider must remain an unavailable dependency, not silently disable scanning. |

Provider Settings show mesh endpoint, certificate status, scan limit,
authorized consumers and revoke/rotate controls. Rspamd also shows AV off
or required, selected UUID order and the last successful provider; ClamAV
shows loaded definitions and update errors. KumoMTA configuration remains
the existing URL/password in V1. Use NS8
[export-metrics](https://nethserver.github.io/ns8-core/modules/metrics/)
and redacted journald diagnostics: ready, scans by verdict, incomplete
reason (bounded enum), duration, queue saturation, failover count and loaded
signature age. Do not use message IDs, subjects, addresses, bodies, filenames
or tokens as labels or in ordinary logs.

**Release tests** (acceptance criteria, not tests passed by this document):

1. In an NS8 VM install two instances of each type; connect two KumoMTAs to
   one provider, then place an Rspamd/ClamAV pair on separate nodes. Verify
   unique ports, advertised UUIDs, certificate trust from the actual pods
   and authenticated scan success. Reject untrusted, wrong-name and expired
   certificates. Check that the AV client rejects a wrong UUID/address in
   discovery and refuses redirects, and that neither gateway issues
   redirects. Test that public interfaces, raw worker, controller, Redis
   and clamd are inaccessible from other modules.
2. No token, wrong token, another provider's token and a revoked token:
   scan denied. Rotate one link, repeat the request with the old and new
   token, and confirm another consumer stays connected. Inspect service
   records, event payloads, read actions, logs and task history for secrets.
3. Through real worker/clamd: clean mail passes, a benign spam-test fixture
   follows configured spam policy, an [EICAR test attachment](https://www.eicar.org/download-anti-malware-testfile/)
   yields `550`,
   and a skipped/bad worker reply defers. Repeat on guarded SMTP, HTTP
   injection and inbound forwarding/store; check unrelated routes and the
   original external URL with/without password. Use only synthetic mail
   and inert fixtures in an isolated test cluster; no live malware, real
   addresses or delivery to external recipients.
4. Limit−1, limit, limit+1 bytes; a small fixture that exceeds deliberately
   lowered test expansion limits; encrypted
   archive; truncated daemon reply; full queue; stale/missing DB. Check
   actual engine responses in the pinned image. Mandatory checks that did
   not complete must not return `200 clean` or deliver mail.
5. Stop one AV provider mid-scan; a healthy equivalent standby may answer
   within budget. Stop both, or stop Rspamd: protected SMTP returns `451`
   before acceptance. Verify recovery, deadline and peak queue/memory
   under concurrent requests. With AV explicitly off, spam checks still run.
6. Update, back up, remove, restore on another node, and clone. Verify
   restored Bayes data and maps, definition freshness, rediscovery/rebinding,
   isolated identities and ports, and that a revoked token from before the
   backup never works. Confirm removal leaves no stale service record.

**Delivery order:** qualify the standalone ClamAV listener, local engine and
binding lifecycle; qualify the Rspamd gateway in `off` mode against current
KumoMTA; then enable `required` mode and qualify standby, recovery and
end-to-end failure handling before advertising that mode.

**Later work:** a KumoMTA provider selector, per-provider credentials and
automatic Rspamd failover; tenant-specific AV/learning profiles; a shared
learning backend across equivalent Rspamd instances (with isolated keys,
one backup owner and tested failover); delegated training/controller UI;
additional signature feeds. These are separate changes to qualify, not
prerequisites for a single private V1 scanner.
