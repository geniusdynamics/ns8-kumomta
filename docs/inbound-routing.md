# Inbound routing, forwarding and masked addresses (design)

**Status: implemented, with the differences listed in
[Implementation status](#implementation-status).** Administrator guides:
[forwarding.md](forwarding.md), [inbound-api.md](inbound-api.md),
[masked-addresses.md](masked-addresses.md), [parsedmarc.md](parsedmarc.md).
The sections below are the design as it was proposed against release
1.3.0; where the implementation differs, the guides are authoritative.

## Goals

Three use cases, sharing one data model:

1. **Forwarding without mailboxes.** The domain's MX record points to this
   MTA. Mail to an address of that domain (one address such as
   `hello@example.org`, a pattern such as every address starting with
   `sales-`, or a catch-all for every address) is accepted, checked, and
   sent on to a verified external inbox (Gmail, Outlook, any provider).
   Nothing is stored and no mailbox exists: the MTA only decides, during
   the SMTP session, whether the address exists and where it goes, and
   rejects unknown addresses with `550` before the message is accepted.
   The forwarded copy keeps passing SPF, DKIM and DMARC at the receiver
   (see [Forwarding](#forwarding)).
2. **Inbound email API.** Mail to an address is turned into data for an
   application instead of being forwarded: the application receives a
   signed HTTPS request (webhook) with the parsed message as JSON
   (sender, subject, text and HTML bodies, headers, authentication
   results, attachment list), and can fetch the stored message, its raw
   MIME and its attachments through the HTTPS API during a retention
   period. A support desk, a ticketing system, an automated assistant or
   an order system can then process incoming mail without running an IMAP
   client. Replies go out through the existing injection API.
3. **Masked and throwaway addresses** for end users: one address per
   shop, site or event, forwarded to the user's real inbox, which is never
   disclosed. Addresses can expire, be disabled from a link in each
   forwarded message, and be answered from the real inbox through a reply
   address that keeps the real address hidden.

Plus an integration with
[ns8-parsedmarc](https://github.com/geniusdynamics/ns8-parsedmarc) for
DMARC and SMTP TLS reporting of the domains this MTA handles.

## Non-goals

- Mailboxes, IMAP or POP: that is ns8-mail. This module routes and
  forwards; the only storage is the retention store of the inbound API.
- Approval workflows for automated senders (send policies, budgets,
  human sign-off), conversation states, contacts and other CRM features:
  those belong in an application built on the inbound API, not in the
  MTA.
- A self-service portal for end users inside the module UI: the NS8 UI is
  for administrators. The portal is a separate application (see
  [End-user portal](#end-user-portal)).

## What the module does today

- Inbound listener on port 25 (`inbound_enabled`, `inbound_port`). Mail
  from untrusted clients is accepted only for the domains of
  `inbound_routes`, each relayed as a whole to one internal host
  (`listener_domains.toml` with `relay_to`, and `route` in `queues.toml`).
- `bounce_domain` and `bounces.<sending domain>`: DSNs and ARF reports are
  logged as `OOB` and `Feedback` records instead of being relayed.
- Webhook of the delivery log records with an HMAC-SHA256 signature
  ([webhooks.md](webhooks.md)).
- Integration credentials with scopes (`inject`, `smtp`, `domains`),
  tenants, the HTTPS API on `api_host` served by `kumomta-api.service`,
  domain validation and DNS records ([api.md](api.md),
  [domains-and-dkim.md](domains-and-dkim.md)).
- DKIM keys local or in OpenBao, an optional Valkey/Redis cluster store.

Missing for the goals above: rules per address, forwarding to external
inboxes, sender rewriting, authentication checks on inbound mail, spam
and virus filtering, delivery of inbound mail to a webhook, and storage.

## KumoMTA building blocks

All of these are in the KumoMTA reference manual:

| Need | KumoMTA |
|---|---|
| Reject unknown recipients during the SMTP session | [`smtp_server_rcpt_to`](https://docs.kumomta.com/reference/events/smtp_server_rcpt_to/) event |
| Rewrite the envelope | [`msg:set_recipient`](https://docs.kumomta.com/reference/message/set_recipient/), [`msg:set_sender`](https://docs.kumomta.com/reference/message/set_sender/), [`msg:recipient_list`](https://docs.kumomta.com/reference/message/recipient_list/) |
| Check SPF | [`kumo.spf.check_host`](https://docs.kumomta.com/reference/kumo.spf/check_host/) |
| Check DKIM and ARC | [`msg:dkim_verify`](https://docs.kumomta.com/reference/message/dkim_verify/), [`msg:arc_verify`](https://docs.kumomta.com/reference/message/arc_verify/) |
| Record the results | [`msg:add_authentication_results`](https://docs.kumomta.com/reference/message/add_authentication_results/) |
| Seal forwarded mail | [`msg:arc_seal`](https://docs.kumomta.com/reference/message/arc_seal/) |
| Parse MIME, edit headers | [`msg:parse_mime`](https://docs.kumomta.com/reference/message/parse_mime/), [`kumo.mimepart`](https://docs.kumomta.com/reference/kumo.mimepart/), [`msg:prepend_header`](https://docs.kumomta.com/reference/message/prepend_header/), [`msg:remove_all_named_headers`](https://docs.kumomta.com/reference/message/remove_all_named_headers/) |
| Look up rules | [`sqlite`](https://docs.kumomta.com/reference/sqlite/), [`redis`](https://docs.kumomta.com/reference/redis/) modules |
| DNS for DMARC | [`kumo.dns.lookup_txt`](https://docs.kumomta.com/reference/kumo.dns/lookup_txt/) |
| HTTP calls, HMAC | [`kumo.http`](https://docs.kumomta.com/reference/kumo.http/), [`kumo.digest`](https://docs.kumomta.com/reference/kumo.digest/) (the webhook already uses both) |

Not provided by KumoMTA, to build in the policy or next to it:

- **DMARC evaluation**: no helper function. It is computed in Lua from the
  SPF and DKIM results, the `From:` domain and the `_dmarc` TXT record.
- **Spam and virus filtering**: none built in. A scanner (rspamd, with
  ClamAV for viruses) runs as a container of the module and is called over
  HTTP from the policy.
- **SRS** (Sender Rewriting Scheme): implemented in Lua with
  `kumo.digest`.

Check each function against the pinned KumoMTA release when implementing:
the reference manual also documents unreleased features.

## Design

### Address rules

One table of rules, used by the three use cases.

| Field | Meaning |
|---|---|
| `id` | rule identifier |
| `domain` | inbound domain (must be a configured inbound domain) |
| `match` | `exact` (local part), `catch_all`, `prefix`, `suffix` |
| `local_part` | the local part, prefix or suffix; empty for `catch_all` |
| `action` | `forward`, `webhook`, `store`, `relay`, `reject`, `drop` |
| `destinations` | for `forward`: verified destination ids |
| `owner` | `admin`, or an integration name |
| `tenant` | optional tenant, for quotas, logs and webhooks |
| `label` | free text, for example the shop or event of a masked address |
| `enabled` | off: the address answers 550 |
| `expires_at` | optional; after it the address answers 550 |
| `max_messages` | optional; the address disables itself after this many messages |
| `counters` | messages accepted, forwarded, rejected; last message time |

Matching order: `exact`, then the longest `prefix` or `suffix`, then
`catch_all`. Plus addressing (`user+tag@`) is matched on `user` unless an
exact rule for `user+tag` exists. A recipient of an inbound domain with no
matching rule is rejected; a domain of `inbound_routes` with no rules keeps
today's behaviour (relay of the whole domain).

**Storage (proposal; phase 1 keeps the rules in `settings.json`, see
[Implementation status](#implementation-status)).** The rules live in SQLite, `state/inbound/rules.db`, written
only by `kumomta-api` and the module actions under the settings lock
already shared by `configure-module`, the domain actions and the API
daemon. The policy reads it with the `sqlite` module through
`kumo.memoize` with a short TTL (a few seconds), so a change applies
without a reload. In a cluster, the rules are mirrored to the Valkey or
Redis store so every instance sees them; SQLite stays the source of truth
of the instance that owns the API. The file is in the backup.

Counters are not written per message from the policy: they come from the
log records, aggregated by `kumomta-api`, so a database write never slows
down the SMTP session.

### Destinations

A forwarding destination is an external address that must be **verified**
before any rule can use it: otherwise the MTA is an open forwarder.

1. A destination is added (UI, action or API): status `pending`.
2. The module sends a message with a link to
   `https://<api_host>/api/v1/confirm-destination/<token>` (random token,
   valid 24 hours). The link opens a page with a button: only the POST of
   that button confirms, so a mail scanner that follows links cannot
   confirm a destination by itself.
3. Opening the link sets the destination `verified`. Removing it disables
   the rules that forward to it.

A destination belongs to an owner, like the rules: an integration sees and
uses only its own destinations.

### Receiving

1. `get_listener_domain`: inbound domains with rules are accepted from
   anyone (without `relay_to` for untrusted clients); trusted clients keep
   relaying as today.
2. `smtp_server_rcpt_to`: the rule of the recipient is looked up. No rule,
   a disabled or expired one: `550 5.1.1`. The rule store unreadable:
   `451 4.3.0`, so the sender retries rather than mail being accepted
   without a decision. Per-rule and per-sender rate limits apply here too.
3. `smtp_server_message_received`:
   - SPF, DKIM and ARC checks, the DMARC evaluation, and one
     `Authentication-Results` header with the hostname of the MTA;
   - the spam and virus scan;
   - the action of the rule (below). The rule id, owner and tenant go in
     the message metadata, so the log records and webhooks carry them.

A message that fails DMARC with `p=reject`, and has no valid ARC chain
from a trusted forwarder, is rejected at the end of DATA.

### Spam and virus filtering

A scanner container in the module pod, rspamd with ClamAV, pinned to
verified version tags in `org.nethserver.images`. The policy posts the
message to the scanner's HTTP API on the loopback and acts on the score:

| Score | Action |
|---|---|
| below `spam_add_header_score` | deliver |
| between the two | deliver with `X-Spam: Yes`; never forwarded, only stored or sent to a webhook |
| over `spam_reject_score`, or a virus | reject at the end of DATA |

Not implemented yet (see [Implementation status](#implementation-status)).
The scanner is meant to be mandatory for `forward` rules: forwarding spam to Gmail or
Outlook damages the reputation of the sending IPs, and then legitimate
forwarded mail is blocked too. If the scanner does not answer, the message
gets `451` instead of being forwarded unscanned.

### Forwarding

For each verified destination of the rule:

- the envelope recipient becomes the destination (`msg:set_recipient`);
- the envelope sender is rewritten with SRS (below), so SPF passes for the
  forwarding domain;
- the original headers and body are kept, so the original DKIM signature
  stays valid;
- the message is sealed with ARC (`msg:arc_seal`), with a key of the
  forwarding domain from the DKIM key store (local or OpenBao), so the
  receiver can trust the authentication results of this MTA;
- loop protection: a message that already carries this MTA's ARC seal, or
  more than a set number of `Received` headers, is not forwarded again;
- per-destination limits (messages per hour), so one busy address cannot
  flood a personal inbox.

**SRS.** The new envelope sender is

    SRS0=<hash>=<timestamp>=<original domain>=<original local part>@<srs_domain>

`<hash>` is a truncated HMAC-SHA256 (`kumo.digest`) of the timestamp and
the original address, with a key in `state/secrets` (or OpenBao).
`srs_domain` is a domain of this MTA with an SPF record authorising it and
an MX pointing to it. A bounce to an `SRS0=` address is checked (hash, age
under a set number of days), decoded, and relayed to the original sender
with a null envelope sender; an invalid address is rejected, which
prevents backscatter through forged bounces.

### Inbound API: webhook and storage

Rules with `action` `webhook` or `store` deliver to a scheduled queue with
a `custom_lua` protocol, like the sink and webhook queues of
[init.lua](../imageroot/templates/init.lua). Its `send` posts the raw
message to `kumomta-api` on the loopback. A non-2xx answer is a temporary
failure, so the spool keeps and retries the message.

`kumomta-api` then:

- stores the raw message (`.eml`), the attachments and the parsed message
  (Python `email` package) under `state/inbound/messages/`, with an index
  in SQLite;
- for `webhook` rules, posts an `inbound.received` event to the URL of the
  owner, signed with the scheme of the delivery webhook
  (`X-KumoMTA-Signature: t=...,v1=...`, [webhooks.md](webhooks.md)), with
  retries and back-off, a delivery history and a replay;
- deletes messages older than `inbound_retention_days`.

Webhook payload (`data`): `message_id`, `rule_id`, `tenant`, `from`, `to`,
`subject`, `date`, `text`, `html`, `text_reply_only` (without the quoted
history), `headers`, `authentication` (SPF, DKIM, DMARC, ARC results),
`spam_score`, and `attachments` (id, file name, content type, size;
bytes through the API). Inbound content is untrusted, and documented as
such for receivers that feed it to automated systems.

Size limits: the listener's maximum message size applies; attachments
above `inbound_max_attachment_mb` are listed but not stored.

### Masked addresses and reply-through

A masked address is a `forward` rule with an owner, a `label`, and usually
`expires_at` or `max_messages`, created from a random local part
(`amazon.k7q2@alias.example`) or a chosen one.

When a message is forwarded through a masked address:

- a header and a short footer name the address and its label, with a
  signed link to disable the address and one to block the sender
  (`https://<api_host>/v1/a/<token>`);
- `Reply-To` is replaced with a **reply address**
  `r.<token>@<reply_domain>`. The token maps to the pair (masked address,
  original sender) in a `reverse_aliases` table.

When the user answers from the real inbox to the reply address, the
message is accepted only if:

- the envelope sender and `From:` are the verified destination of that
  masked address, and
- SPF or DKIM passes and aligns with the domain of that verified
  destination, for example `gmail.com` (so a forged message from someone
  else is refused).

Then the policy removes the headers that disclose the real inbox
(`Received` from the user's provider, `X-Google-*` and similar, the
original `DKIM-Signature`), sets `From:` to the masked address, the
envelope recipient to the original sender, DKIM-signs with the alias
domain, and sends it. The other party only ever sees the masked address.
This is how SimpleLogin and addy.io work.

### End-user portal

End users need to create, label, disable and delete their own addresses
and destinations. That is a small web application, preferably its own NS8
module, which:

- signs users in with OIDC (ns8-authentik or ns8-zitadel) or the NS8 user
  domain;
- calls the HTTPS API of this module with one integration credential,
  using the user as tenant, within the quotas of that credential;
- offers address generation, labels, expiry, statistics, disable and
  block, and later a browser extension.

### HTTPS API

New endpoints under `/api/v1` of `api_host`, with new integration scopes
`inbound`, `aliases` and `messages`. As today, a credential sees only what
it owns.

| Method and path | Scope | Purpose |
|---|---|---|
| `GET/POST /inbound/domains`, `GET/DELETE /inbound/domains/<domain>` | `inbound` | inbound domains, MX check and records to publish |
| `GET/POST /addresses`, `GET/PATCH/DELETE /addresses/<id>` | `aliases` | address rules; `POST` with `"generate": true` creates a random local part |
| `GET/POST /destinations`, `DELETE /destinations/<id>` | `aliases` | destinations; `POST` sends the verification message |
| `GET /messages`, `GET /messages/<id>` | `messages` | stored messages, parsed |
| `GET /messages/<id>/raw`, `GET /messages/<id>/attachments/<n>` | `messages` | raw MIME, attachment bytes |
| `DELETE /messages/<id>` | `messages` | delete a stored message |
| `GET/POST /webhooks`, `PATCH/DELETE /webhooks/<id>` | `inbound` | webhook endpoints of the owner |
| `GET /webhooks/<id>/deliveries`, `POST /webhooks/deliveries/<id>/replay` | `inbound` | delivery history, replay |

New credential limits next to `max_domains`: `max_addresses`,
`max_destinations`, `max_inbound_per_day`.

### NS8 actions, settings and UI

- Actions: `list-inbound-rules` (reader, no secrets), `add-inbound-rule`,
  `update-inbound-rule`, `remove-inbound-rule`, `list-destinations`,
  `add-destination`, `remove-destination`, `list-inbound-messages`.
- `configure-module` settings: `srs_domain`, `reply_domain`,
  `forwarding_arc_domain`, `spam_filter_enabled`, `spam_add_header_score`,
  `spam_reject_score`, `inbound_retention_days`,
  `inbound_max_attachment_mb`, `dmarc_reports_address`,
  `tls_reports_address`.
- UI: an **Inbound** page (domains, MX status, catch-all), **Addresses**
  (rules, filters by owner and tenant, counters), **Destinations** (with
  the verification status), and inbound events on the existing live views
  (accepted, rejected with the reason, forwarded, stored, webhook
  delivered or failing).

## Integration with ns8-parsedmarc

ns8-parsedmarc reads DMARC aggregate, DMARC failure and SMTP TLS reports
from a mailbox or from files, stores them in OpenSearch, and shows them
per tenant in OpenSearch Dashboards and Grafana, with metrics and alerts in
the cluster metrics module. It does not take part in the mail flow, and
it cannot be used for decisions on inbound mail: reports arrive about a
day after the mail they describe, and only cover mail claiming the domains
that publish them. Inbound checks stay in this module.

What it brings:

- the proof that receivers see the mail of this MTA's domains as SPF,
  DKIM and DMARC aligned, including replies sent through masked addresses
  (signed with the alias domain). Forwarded mail is reported to the
  original sender's domain, not to ours: forwarding is monitored with this
  module's own log records;
- the TLS health of this MTA as an MX, through SMTP TLS reports
  (`_smtp._tls.<domain>`);
- per-customer DMARC dashboards: ns8-parsedmarc tenants map to the
  tenants of this module.

Proposed integration, most useful first:

1. **Report intake through this MTA.** `dmarc_reports_address` and
   `tls_reports_address` are address rules with a `parsedmarc` action:
   the message is delivered to a small HTTP intake added to
   ns8-parsedmarc, which parses it with the parsedmarc library. No
   reports mailbox and no IMAP password. Works today without code: route
   the reports address to an ns8-mail mailbox read by ns8-parsedmarc.
2. **Domain sync.** When an inbound or sending domain is added or removed,
   this module raises a `kumomta-domains-changed` event with the domain
   and tenant. ns8-parsedmarc handles it (as it handles
   `smarthost-changed`) and adds the domain to the tenant of the same
   name, so new customer domains are monitored at once.
3. **DNS records.** `domain_records` in `kumomta_ns8.py` writes today
   `rua=mailto:dmarc@<domain>`. With `dmarc_reports_address` set, the
   DMARC record uses it, the records also include
   `_smtp._tls.<domain> TXT "v=TLSRPTv1; rua=mailto:<tls_reports_address>"`,
   and the documentation names the record receivers check before sending
   reports for a domain to an address of another domain:
   `*._report._dmarc.<reports domain> TXT "v=DMARC1"` (one wildcard record
   on our reports domain covers every customer domain).
4. **One overview.** This module publishes delivery and bounce metrics to
   the cluster metrics module, as ns8-parsedmarc already does, so the
   cluster Grafana shows delivery next to DMARC pass rates per domain and
   tenant.

**Privacy.** DMARC failure reports can contain headers and samples of
messages. For alias domains, do not request them (`ruf`), or keep
`save_failure` off or `strip_attachment_payloads` on in ns8-parsedmarc.

## Operations, abuse and privacy

- **Reputation.** Forwarding needs dedicated sending IPs with a clean
  reputation, a PTR record matching the hostname, and outbound port 25.
  Forwarding shares the reputation of the sending platform; consider a
  separate egress pool ([sending-ips.md](sending-ips.md)).
- **Abuse.** A public alias service attracts sign-up fraud and spam
  relaying: verified destinations, quotas per credential and per user,
  rate limits per address and per destination, and an abuse contact.
- **Personal data.** Stored messages and logs are personal data: a
  retention limit, deletion through the API, and the legal basis under the
  GDPR or the Kenyan Data Protection Act 2019.
- **Customer domains.** Inbound for a domain owned by a customer requires
  proof of ownership: a TXT token plus the MX record, checked by an
  extension of `validate-domain`.

## Phases

| Phase | Content | Done when |
|---|---|---|
| 1. Forwarding | rules (exact, pattern, catch-all), verified destinations, SPF/DKIM/ARC/DMARC checks, spam and virus scanner, SRS with bounce reversal, ARC seal, rejection of unknown recipients, actions, Inbound/Addresses/Destinations pages | a message to a rule reaches a Gmail destination with SPF via SRS, DKIM intact and ARC pass; an unknown address gets 550; spam is not forwarded |
| 2. Inbound API | `store` and `webhook` actions, storage with retention, signed webhooks with retries and replay, messages API, new scopes and limits | a message to a `webhook` rule produces one signed event and its raw MIME and attachments are retrievable |
| 3. Masked addresses | generated addresses, expiry and message limits, disable and block links, reverse aliases and reply-through, end-user portal (separate module) | a reply from the real inbox reaches the shop from the masked address, with no trace of the real address in the delivered message |
| 4. parsedmarc | report intake, domain sync event, DNS records with reports and TLS-RPT addresses, delivery metrics | a new customer domain appears in its ns8-parsedmarc tenant without manual steps, and its reports are ingested through this MTA |

## Implementation status

| Item | Status |
|---|---|
| Rules `exact`, `prefix`, `suffix`, `catch_all`, plus addressing | done |
| Actions `forward`, `relay`, `reject`, `drop`, `store`, `webhook`, `parsedmarc` | done |
| Unknown, disabled, expired addresses and addresses over `max_messages` refused at RCPT (`550 5.1.1`) | done |
| Verified destinations, confirmation link (GET shows a page, POST confirms) | done |
| Up to 10 destinations per rule (fan-out in `smtp_server_data`, one copy per inbox) | done |
| SRS rewrite, bounce reversal, refusal of forged or expired SRS addresses | done |
| SPF, DKIM, ARC checks, DMARC evaluation, `Authentication-Results`, `p=reject` enforced | done |
| ARC seal with the DKIM key of `forward_arc_domain` | done |
| Loop protection (`Received` count, `X-NS8-Forwarded`) | done |
| Spam check | done with an external Rspamd worker (`rspamd_url`, `inbound_spam_check`); no bundled scanner or ClamAV container |
| Inbound store, retention, attachment limit | done (SQLite index + raw messages in `state/inbound`) |
| Signed webhooks, retries with back-off, delivery history, replay | done (endpoint objects with their own secret) |
| HTTPS API: addresses, destinations, messages, webhooks; scopes and quotas | done (`/api/v1/inbound/domains` not implemented: integrations add domains with `/api/v1/domains`) |
| Masked addresses: generated addresses, expiry, message limit, one-click disable, reverse aliases, reply-through | done (disable link in `List-Unsubscribe` instead of a body footer; no "block this sender" link) |
| ns8-parsedmarc: report intake, domain sync event, report addresses in the DNS records | done (`import-reports` action and `kumomta-domains-changed` handler in ns8-parsedmarc) |
| Delivery metrics for the cluster metrics module | not done |
| UI: Forwarding, Addresses, Destinations, Inbound messages, Webhooks pages | done |
| Cluster mirror of the rules | not done: each instance holds its own rules |
| End-user portal | not part of this module (built on the HTTPS API) |

**Storage, as implemented.** The rules, destinations and webhook endpoints
are in `state/settings.json`, edited only by their actions, the HTTPS API
and the links, under the settings lock, never by `configure-module`. Each
change renders `inbound_rules.toml`, read by the policy through
`kumo.memoize` with the configuration epoch, so a change applies without
restarting kumod. The inbound store (`state/inbound`) keeps what changes per
message: stored messages, deliveries, counters and reverse aliases. Only
SHA-256 hashes of the confirmation tokens are kept; the disable links are
HMAC-signed rule ids.

**Tests.** `tests/test_inbound.py` and `tests/test_inbound_api.py` cover the
Python code and the HTTPS API; `tests/test_inbound_policy.py` and
`tests/test_inbound_features.py` run the rendered policy on the pinned
KumoMTA image (`tests/kumod_bench.py`), with kumomta-api, and send real SMTP
transactions: forwarding, fan-out, rejections, SRS, DMARC, loops, storage,
webhooks with retries, parsedmarc hand-off, message limits, masked
forwarding and replies, disable links. Both groups run in the "Unit and
policy tests" workflow; `tests/kumomta.robot` checks the actions on an NS8
node.

## Open questions

- Rules in SQLite with a Valkey mirror in a cluster, or Valkey only when
  clustered?
- Webhook signature: the existing `X-KumoMTA-Signature` scheme, or
  Standard Webhooks headers for receivers that already support them?
- The scanner container in this module, or a separate module shared with
  other mail modules?
- The end-user portal: a new module, or part of an existing application?
- Quotas per tenant, per credential, or both?
