# Forwarding: address rules and destinations

The module can receive mail for domains that have no mailboxes and forward
each message to a verified external inbox (a Gmail, Outlook or any other
address). It decides during the SMTP session whether an address exists and
where it goes, rejects unknown addresses before the message is accepted,
and rewrites the forwarded copy so it keeps passing SPF, DKIM and DMARC at
the receiving provider. A rule can forward to up to ten inboxes. Nothing is
stored, unless a rule asks for it (see [inbound-api.md](inbound-api.md)).

Example: `hello@example.org`, `sales-kenya@example.org` and every address
starting with `sales-` go to `owner@gmail.com`; any other address of
`example.org` gets `550 5.1.1`.

Related guides:

- [Managed forwarding scans](managed-forwarding-scans.md): opt-in spam
  scanning with Rspamd and optional required ClamAV inspection.
- [inbound-api.md](inbound-api.md): rules that store messages, send them to
  an application as signed webhook events, or hand DMARC reports to
  ns8-parsedmarc; the HTTPS API of the integrations;
- [masked-addresses.md](masked-addresses.md): addresses that hide the real
  inbox from the senders, with replies through the masked address;
- [parsedmarc.md](parsedmarc.md): DMARC and TLS reports with ns8-parsedmarc;
- [inbound-routing.md](inbound-routing.md): the design.

The administrator pages are **Forwarding** (settings), **Addresses**
(rules), **Destinations**, **Inbound messages** and **Webhooks**.

## How a message flows

```
sender's server ──SMTP──> this MTA (MX of example.org)
  RCPT TO hello@example.org
    rule found, destination verified ........ 250
    rule found, destination not confirmed ... 450 4.2.1 (sender retries)
    no rule, disabled, expired, reject ...... 550 5.1.1
  DATA
    SPF, DKIM, ARC checked, DMARC evaluated
    DMARC fails and the domain says p=reject,
    no ARC pass, untrusted client ........... 550 5.7.1
    loop detected ........................... 554 5.4.6
    otherwise: 250, then
      envelope recipient  -> owner@gmail.com
      envelope sender     -> SRS0=...@fwd.example.net
      Authentication-Results and X-NS8-Forwarded headers added
      ARC seal (when forward_arc_domain is set)
this MTA ──SMTP──> gmail.com
```

**Why the sender is rewritten.** Gmail checks SPF against the envelope
sender. If the MTA kept `alice@shop.example` as sender, the shop's SPF
record would not list this MTA's IP and SPF would fail. The forwarded copy
is therefore sent from an address of the SRS domain (Sender Rewriting
Scheme), which this MTA's IP is authorised for:

    SRS0=<hash>=<day>=shop.example=alice@fwd.example.net

- `<hash>`: the first 6 base32 characters of an HMAC-SHA256 of the day and
  the original address, with the key in `state/secrets/srs_key`. Only this
  MTA can produce a valid address, so it cannot be used to relay bounces
  to arbitrary addresses.
- `<day>`: the day number, 2 base32 characters. Addresses older than 21
  days are refused.

If the receiving provider bounces the message, the bounce goes to the SRS
address. The MTA checks the hash and the age, decodes the original sender
and relays the bounce to `alice@shop.example`. A forged or expired SRS
address gets `550 5.1.1`, so the MTA does not send backscatter.

A message with a null envelope sender (a bounce or delivery report sent to
an alias) is forwarded from `mailer-daemon@<srs_domain>`.

**Why the headers and body are not changed.** The original DKIM signature
covers the headers and body, so it stays valid only if they are left as
they are. The MTA only prepends headers (`Authentication-Results`,
`X-NS8-Forwarded`, the ARC set), which DKIM signatures do not cover. DMARC
then passes at the receiver through the original DKIM signature, aligned
with the `From` domain.

**ARC.** When the original message has no DKIM signature, DMARC can only
pass through SPF, which forwarding breaks. The ARC seal (Authenticated
Received Chain) records the authentication results seen by this MTA and
signs them with a key of `forward_arc_domain`. Providers that trust the
sealer can use them instead of their own checks. The seal reuses the DKIM
key of that sending domain (local or in OpenBao); no extra DNS record is
needed beyond its DKIM record.

**DMARC enforcement.** A message whose `From` domain publishes
`p=reject`, and which passes neither SPF nor DKIM with alignment, is
rejected at the end of DATA, unless it carries a passing ARC chain or comes
from a trusted client (loopback when trusted, `relay_networks`, the
cluster). Alignment is relaxed (the domains are equal, or one is a
subdomain of the other); the policy is read from `_dmarc.<domain>` or its
parent domain. `p=none` and `p=quarantine` are recorded in the
`Authentication-Results` header and the message is forwarded.

**Loops.** A message with more `Received` headers than
`forward_max_received` (default 25), or an `X-NS8-Forwarded` header with
this MTA's hostname, is refused with `554 5.4.6`. Destinations cannot be
addresses of domains this MTA handles itself.

## Setting up

### 1. DNS

For the alias domain (`example.org`):

```
example.org.           MX  10 mx.example.net.
```

`mx.example.net` is the `hostname` of this module, with port 25 reachable
from the internet (`inbound_enabled`).

For the SRS domain (`fwd.example.net`), a domain or subdomain used only
for rewritten senders:

```
fwd.example.net.       MX  10 mx.example.net.
fwd.example.net.       TXT "v=spf1 ip4:203.0.113.10 -all"
```

The MX brings bounces back to this MTA; the SPF record authorises its
sending IPs (list each IP of [sending-ips.md](sending-ips.md), or use the
`spf_include` of the module). The SRS domain must not be the bounce domain
and cannot have rules of its own.

Optionally, for the ARC seal, pick a sending domain that already has a
DKIM key and its TXT record published
([domains-and-dkim.md](domains-and-dkim.md)).

### 2. Module settings

```
api-cli run module/kumomta1/configure-module --data '{
  "inbound_enabled": true,
  "srs_domain": "fwd.example.net",
  "forward_arc_domain": "example.net",
  "forward_max_received": 25
}'
```

| Setting | Meaning |
|---|---|
| `srs_domain` | domain of the rewritten senders; empty turns forwarding off (refused with `forward_rules_exist` while forward rules exist). The first time it is set, the SRS key is generated |
| `forward_arc_domain` | optional sending domain whose DKIM key seals forwarded messages with ARC; empty: no seal |
| `forward_max_received` | 5 to 100, the `Received` headers allowed before a message is treated as a loop |

The confirmation link of the destinations is served on the API host name,
so set `api_host` too ([api.md](api.md)). Its path
`/api/v1/confirm-destination/` is reachable from anywhere, even when
`api_allowlist` limits the rest of the API, because the owners of the
destinations open it from their own devices.

### 3. Add and confirm a destination

```
api-cli run module/kumomta1/add-destination --data '{"address": "owner@gmail.com"}'
```

```json
{"id": "d3f2a1b4c5d6", "address": "owner@gmail.com", "status": "pending",
 "owner": "", "created": "2026-12-03T10:00:00Z", "verified_at": "",
 "rules": [], "confirmation_sent": true}
```

The MTA sends `owner@gmail.com` a message from `postmaster@<srs_domain>`
with a link, valid for 24 hours:

    https://mta-api.example.net/api/v1/confirm-destination/<token>

Opening the link shows a page with a **Confirm** button; only pressing it
confirms the destination. Mail scanners that open every link in a message
therefore cannot confirm a destination by themselves. The token is random,
used once, stored only as a SHA-256 hash, and replaced from the access log
by `<token>`. The endpoint accepts 30 requests per minute per client.

Without `api_host`, `confirmation_sent` is `false`. An administrator who
has checked the address another way can confirm it directly:

```
api-cli run module/kumomta1/confirm-destination --data '{"id": "d3f2a1b4c5d6"}'
```

A new link (the old one stops working):

```
api-cli run module/kumomta1/resend-destination-confirmation --data '{"id": "d3f2a1b4c5d6"}'
```

### 4. Add rules

```
api-cli run module/kumomta1/add-inbound-rule --data '{
  "domain": "example.org", "match": "exact", "local_part": "hello",
  "action": "forward", "destinations": ["d3f2a1b4c5d6"], "label": "Website contact"
}'
```

```json
{"id": "r9a8b7c6d5e4", "domain": "example.org", "match": "exact",
 "local_part": "hello", "action": "forward", "enabled": true,
 "expires_at": "", "label": "Website contact", "owner": "", "tenant": "",
 "created": "2026-12-03T10:05:00Z", "address": "hello@example.org",
 "state": "active",
 "destinations": [{"id": "d3f2a1b4c5d6", "address": "owner@gmail.com", "status": "verified"}]}
```

A rule can be added before its destination is confirmed: its `state` is
`unverified` and its address answers `450 4.2.1`, so senders retry and the
mail arrives once the destination is confirmed (most servers retry for
several days).

More examples:

```
# Every address starting with sales-
api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "example.org", "match": "prefix",
  "local_part": "sales-", "action": "forward", "destinations": ["d3f2a1b4c5d6"]}'

# Every other address of the domain
api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "example.org", "match": "catch_all",
  "action": "forward", "destinations": ["d3f2a1b4c5d6"]}'

# An event address that stops working after the event
api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "example.org", "local_part": "expo2026",
  "action": "forward", "destinations": ["d3f2a1b4c5d6"], "expires_at": "2026-12-31T23:59:59Z"}'

# Refuse an address explicitly, or accept and discard it
api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "example.org", "local_part": "old", "action": "reject"}'
api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "example.org", "local_part": "noreply", "action": "drop"}'

# Disable, or change the destination
api-cli run module/kumomta1/update-inbound-rule --data '{"id": "r9a8b7c6d5e4", "enabled": false}'
api-cli run module/kumomta1/update-inbound-rule --data '{"id": "r9a8b7c6d5e4", "destinations": ["d0a1b2c3d4e5"]}'

api-cli run module/kumomta1/list-inbound-rules --data '{}'
api-cli run module/kumomta1/remove-inbound-rule --data '{"id": "r9a8b7c6d5e4"}'
```

A change applies within seconds, without restarting kumod.

## Rules

| Field | Meaning |
|---|---|
| `domain` | the alias domain; not the SRS or bounce domain |
| `match` | `exact` (default), `prefix`, `suffix` or `catch_all` |
| `local_part` | the local part, prefix or suffix, lowercase; empty for `catch_all` |
| `action` | `forward`, `relay`, `reject`, `drop`, `store`, `webhook` or `parsedmarc` |
| `destinations` | for `forward`: 1 to 10 destination ids |
| `max_messages` | optional; after this many messages the address answers 550 (state `limit_reached`); 0 for no limit |
| `reply_through` | `forward` only: masked address ([masked-addresses.md](masked-addresses.md)) |
| `webhook_id` | `webhook` only: the endpoint that receives the events ([inbound-api.md](inbound-api.md)) |
| `enabled` | `false`: the address answers 550 |
| `expires_at` | optional UTC time (`2026-12-31T23:59:59Z`); after it the address answers 550 |
| `label` | free text, up to 128 characters |
| `tenant` | optional tenant, written to the log records with the rule id |
| `owner` | optional integration name; the rule can then use only that integration's destinations |

Actions:

| Action | Result |
|---|---|
| `forward` | one copy to each verified destination, as described above |
| `relay` | delivered to the domain's internal host from `inbound_routes`, with the `Authentication-Results` header added; the domain must be in `inbound_routes` |
| `reject` | `550 5.1.1` at RCPT, as for an unknown address |
| `drop` | accepted (`250`) and discarded |
| `store` | kept in the inbound store, readable on the Inbound messages page and through the API |
| `webhook` | stored, and posted as a signed `inbound.received` event to the rule's webhook endpoint |
| `parsedmarc` | stored, and handed to the ns8-parsedmarc instance of `parsedmarc_module` |

**Several destinations.** Before kumod splits the transaction, the policy
replaces the recipient of a forward rule with its verified destinations;
each copy is then forwarded on its own. Destinations still pending are
skipped. When several aliases of one transaction reach the same inbox, it
gets one copy.

**Counters.** Every accepted message is counted per rule (`message_count`,
`last_message_at` in `list-inbound-rules`). With `max_messages`, the message
that reaches the limit is the last one accepted: the rule turns to
`limit_reached` and its address answers `550`. Enabling the rule again or
changing `max_messages` reopens it.

Matching order for a recipient `user@domain`:

1. an `exact` rule for `user`;
2. with plus addressing (`user+tag`), the `exact` rule for `user`;
3. the longest matching `prefix`;
4. the longest matching `suffix`;
5. the `catch_all` rule.

A recipient of a domain with rules that matches none of them is rejected
with `550 5.1.1`. This also holds when every rule of the domain is
disabled or expired: the domain is never relayed elsewhere. Domains of
`inbound_routes` without rules keep their behaviour (the whole domain is
relayed to its internal host).

States returned by `list-inbound-rules`: `active`, `disabled`,
`limit_reached`, `expired`, `unverified` (a forward rule with no confirmed
destination yet).

**Spam check.** With `inbound_spam_check` and the Rspamd worker of
`rspamd_url` ([submission-guardrails.md](submission-guardrails.md)), every
message to a rule domain is scanned once, at the end of DATA:

| Rspamd action | Result |
|---|---|
| `reject` | `550 5.7.1` |
| `soft reject`, `greylist` | `451 4.7.1`, the sender retries |
| `add header`, `rewrite subject` | `X-Spam: Yes` and `X-Spam-Score` added; never forwarded (`550`), kept by `store` and `webhook` rules with `spam` set |
| no answer | `451 4.7.1` |

## Destinations

| Field | Meaning |
|---|---|
| `address` | the external address; not an address of a domain this MTA handles |
| `status` | `pending` or `verified` |
| `owner` | optional integration name |
| `rules` | ids of the rules forwarding to it |

A destination used by a rule cannot be removed (`destination_in_use`):
remove or change its rules first.

## Actions

| Action | Role | Input | Output |
|---|---|---|---|
| `list-inbound-rules` | reader | `{"owner"}` optional | `{"rules", "srs_domain", "forwarding_enabled", "reply_domain", "reply_through_enabled"}` |
| `add-inbound-rule` | admin | rule fields | the rule |
| `update-inbound-rule` | admin | `{"id"}` and the fields to change (not `owner`) | the rule |
| `remove-inbound-rule` | admin | `{"id"}` | `{"id", "removed": true}` |
| `list-destinations` | reader | `{"owner"}` optional | `{"destinations", "confirmation_link_available"}` |
| `add-destination` | admin | `{"address", "owner"}` | the destination and `confirmation_sent` |
| `resend-destination-confirmation` | admin | `{"id"}` | the destination and `confirmation_sent` |
| `confirm-destination` | admin | `{"id"}` | the destination |
| `remove-destination` | admin | `{"id"}` | `{"id", "removed": true}` |

`get-configuration` returns `srs_domain`, `forward_arc_domain`,
`forward_max_received`, the settings of the other guides and
`inbound_summary` (`rules`, `destinations`, `pending_destinations`,
`webhooks`, `stored_messages`). The list actions never return tokens or token
hashes; they do return the destination addresses, which readers of the
module can see.

Validation errors (exit code 3, `validation-failed`):

| Error | Cause |
|---|---|
| `srs_domain_required` | a `forward` rule while `srs_domain` is empty |
| `invalid_domain`, `invalid_local_part`, `invalid_match`, `invalid_action`, `invalid_label`, `invalid_tenant`, `invalid_expires_at` | malformed field |
| `reserved_domain` | the rule's domain is the SRS or bounce domain |
| `rule_exists` | same domain, match and local part as another rule |
| `invalid_destinations` | a `forward` rule without 1 to 10 destinations |
| `invalid_max_messages` | `max_messages` out of 0 to 1000000 |
| `reply_domain_required`, `alias_domain_not_sending` | masked address without `reply_domain`, or whose domain is not a sending domain |
| `webhook_not_found` | unknown webhook endpoint, or one of another owner |
| `parsedmarc_module_required` | a `parsedmarc` rule without `parsedmarc_module` (administrator rules only) |
| `destination_not_found` | unknown destination, or one of another owner |
| `inbound_route_required` | a `relay` rule for a domain missing from `inbound_routes` |
| `integration_not_found` | unknown `owner` |
| `rule_not_found` | unknown rule id |
| `invalid_address`, `destination_exists`, `local_destination` | bad, duplicate or local destination address |
| `destination_in_use` | removing a destination that rules use |
| `api_host_required` | resending a confirmation without `api_host` |
| `forward_rules_exist` | clearing `srs_domain` while forward rules exist |

## Logs and backup

Each accepted message carries the rule id in the `inbound_rule` meta of
its log records (`srs` for a reversed bounce), and the rule's `tenant` in
the `tenant` meta, so both reach the webhook events
([webhooks.md](webhooks.md)).

The rules and destinations are in `state/settings.json`, the SRS key in
`state/secrets/srs_key`; both are in the backup. Restoring the key keeps
the bounces of messages forwarded before the restore deliverable.

## Limits of this release

- The spam check needs an Rspamd worker of your own (`rspamd_url`); the
  module does not bundle one. Without it, spam sent to an alias is
  forwarded, which can harm the reputation of the sending IPs: prefer
  `exact` and `prefix` rules over `catch_all`, and use `max_messages` or
  disable aliases that attract spam.
- In a cluster, each instance has its own rules: point the MX of an alias
  domain at one instance, or add the same rules to each.
