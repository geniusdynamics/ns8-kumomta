# Deliverability monitoring (design)

**Status: proposal.** This document plans what the module itself should
monitor and automate about its reputation at the mailbox providers,
Microsoft first, and what stays documentation for administrators and for
the customer portal. The building blocks, sources and libraries are in
[deliverability-toolkit.md](deliverability-toolkit.md); this document
picks among them.

## What exists today

- Bounce classification of every delivery attempt (`bounce_classification`
  in the log records and webhooks), out-of-band bounces and ARF complaints
  logged as `OOB` and `Feedback` records on the bounce domain
  ([integration.md](integration.md)).
- Traffic shaping automation (TSA) reacting to SMTP responses, shared
  across a cluster ([cluster.md](cluster.md)).
- DNS checks of the sending domains (SPF, DKIM, DMARC, return path,
  TLS-RPT) and report addresses for ns8-parsedmarc
  ([domains-and-dkim.md](domains-and-dkim.md), [parsedmarc.md](parsedmarc.md)).
- Prometheus metrics of kumod, published to the cluster metrics module.

Missing: the providers' own view of this MTA (SNDS, JMRP, Postmaster),
blocklist checks of its IPs and domains, provider-specific bounce rules, a
compliance view, and alerts tying them together.

## Microsoft

Microsoft offers three things to a sending platform: SNDS data per IP,
JMRP complaints per message, and SMTP response codes. All three describe
this module's IPs and traffic, so they belong in the module.

### M1. SNDS data, pulled daily (implement)

**Connection.** A new **Reputation** page (or a section of the IP page) with
two ways to connect, the first recommended:

1. **Microsoft sign-in (REST API).**
   - `get-snds-authorization` returns an authorization URL for the SNDS
     public client (authorization code with PKCE, `consumers` tenant,
     `http://localhost` redirect) and keeps the PKCE verifier and `state`
     for 10 minutes in `state/secrets` (0600).
   - The administrator opens it, signs in with the Microsoft account that
     has SNDS access to the IPs, and pastes the address of the page the
     browser lands on (`http://localhost/?code=...&state=...`) into the
     form: `complete-snds-authorization` checks `state`, exchanges the code
     and stores the tokens in `state/secrets/snds_token` (0600).
   - The daily job refreshes the token before each pull; the refresh token
     rolls, so the connection lasts while the job runs. On `invalid_grant`
     the status becomes `reauthorization_required` and an alert fires.
2. **Automated Data Access link (fallback).** The administrator pastes the
   two links from the SNDS portal (`snds_data_url`, `snds_status_url`, the
   key is a secret). The module records when they were saved, warns from
   day 23 and alerts at day 28 that they must be renewed (Microsoft expires
   them after 30 days and then answers 404, the same as "no data").

**Pull.** A systemd timer at 11:30 UTC (after Microsoft's aggregation),
plus a manual "refresh now":

- `GET /api/report/data/{date}` for each of the last 3 days (late data),
  and `GET /api/report/status/ip`;
- parse the headerless CSV defensively: positional columns, tolerate extra
  or missing trailing columns (Microsoft announced a new data model), keep
  the raw line, never turn a missing trap-hit column into 0;
- store rows in `state/monitor/monitor.db` (SQLite): per IP and day,
  activity window, RCPT, DATA, recipients, filter result, complaint range,
  status (`Blocked`, `Bot`, `Junked`), fetched time; 400 days of history
  (Microsoft keeps 90).

**Views and exports.**

- Action `list-snds-data` (reader: no secrets) and HTTPS API
  `GET /api/v1/reputation/snds?ip=&from=&to=` (scope `reputation`, new):
  per IP and day, plus the latest status.
- Metrics for the cluster metrics module:
  `kumomta_snds_filter{ip}` (0 green, 1 yellow, 2 red),
  `kumomta_snds_complaint_level{ip}` (0 < 0.1 %, 1 0.1–1 %, 2 > 1 %),
  `kumomta_snds_recipients{ip}`, `kumomta_snds_blocked{ip}`,
  `kumomta_snds_last_success_timestamp`, `kumomta_snds_key_age_days`.

**Checks and alerts.**

| Condition | Severity |
|---|---|
| IP status `Blocked` or `Junked` | critical |
| filter `RED` | critical |
| filter `YELLOW` two days in a row | warning |
| complaint range `0.1% - 1%` | warning; `> 1%` critical |
| failed RCPT (RCPT − recipients) > 10 % of RCPT | warning (stale lists) |
| a sending IP (from `sending_ips`) that sent to Microsoft yesterday, absent from SNDS | warning: not registered, or below ~100 messages |
| no successful pull for 48 hours, `reauthorization_required`, link older than 28 days | warning |

**Actions on red.** Optional, off by default: when an IP turns red or
blocked, take it out of the default pool for Microsoft destinations (a
`SetConfig` override for the outlook.com/hotmail.com egress paths) until it
is green again, and say so in the alert.

### M2. JMRP complaints (implement)

- **Intake.** The bounce domain already logs ARF reports (`log_arf`). The
  JMRP enrollment points to `fbl@<bounce_domain>`; nothing else to receive.
- **Correlation.** JMRP reports since 2026 carry the original headers
  without body and with addresses redacted. Add, on every message of an
  integration, a signed opaque header `X-NS8-Ref: <base32 of an HMAC-sealed
  (tenant, campaign, message ref, recipient hash)>` and include it in the
  DKIM signed headers. The `Feedback` log record handler decodes it and
  emits a `complaint` webhook event with tenant, campaign, `x_message_ref`
  and the recipient hash, so the portal suppresses the right contact without
  the address ever appearing in the report.
- **Metrics.** `kumomta_complaints_total{provider="microsoft",tenant}`
  and the complaint rate per tenant (complaints ÷ deliveries to Microsoft
  domains, 7 days), alert over 0.1 % and 0.3 %.
- **Checks.** A sending IP not covered by the SNDS access (M1) cannot be
  enrolled in JMRP: the M1 "absent from SNDS" warning covers it.

### M3. Microsoft response codes (implement)

- A `microsoft.toml` bounce rules file, loaded before `iana.toml`, with the
  codes of [deliverability-toolkit.md](deliverability-toolkit.md#106-delisting-and-microsoft-codes):
  `S3140`/`S3150` and `SC-00x` as `SpamBlock`, `RP-00x` and `4.7.650` as
  rate limits, `5.7.515` as `AuthFailure`, `DY-00x` as `PolicyRelated`.
- TSA rules for the Microsoft consumer MX (`outlook-com.olc.protection.outlook.com`
  rollup): on `S3150` suspend the egress source for that destination for 2
  hours (threshold 3 per hour); on `RP-001`/`4.7.650` reduce the connection
  limit; never retry a 5xx (Microsoft's policy).
- An event `reputation.block` in the webhook stream with the code, IP and
  the Sender Support link, so the portal can show "Microsoft is blocking IP
  x, request delisting here".

### M4. High-volume sender compliance (implement)

From the log records: per From domain, daily deliveries to Microsoft
consumer domains. For domains over 5,000 per day, check daily that SPF
passes for the return path, DKIM signs with an aligned `d=`, and DMARC is
published with an aligned policy (the domain checks of this module already
compute it). Alert before Microsoft does with `550 5.7.515`.

### M5. SNDS prerequisites (document, check)

- **Registration** of the IPs or the ASN in SNDS is done once by a person
  (Microsoft sends a link to `postmaster@`/`abuse@` the reverse DNS domain
  or to the RDAP contacts). The module checks that the reverse DNS domain of
  each sending IP has an MX (so `postmaster@` can receive the link) and links
  to the SNDS Request Access page.
- **Delisting** (Sender Support form for Outlook.com, `sender.office.com`
  for Microsoft 365) needs a person and a case: documented, linked from the
  alerts, not automated.

## Gmail

### G1. Postmaster Tools v2, pulled daily (implement, platform domains)

- **Connection.** Google does not allow service accounts here. The
  administrator creates an OAuth client of type *Desktop app* in a Google
  Cloud project, **publishes** it (testing apps get 7-day tokens), and saves
  its client id and secret (secret in `state/secrets`). Then the same
  paste-back sign-in as SNDS, with scope `postmaster.traffic.readonly`.
- **Domains.** Every domain listed by `GET /v2/domains` for that account
  that is also a sending domain of this module.
- **Pull.** Daily: `domainStats:batchQuery` for the last 3 days (spam rate,
  SPF/DKIM/DMARC pass rates, outbound TLS, delivery errors by type and
  reason, feedback loop spam rates) and `complianceStatus`.
- **Views, metrics, alerts.** Action `list-gmail-postmaster` and API
  `GET /api/v1/reputation/gmail?domain=`; metrics
  `kumomta_gmail_spam_rate{domain}`, `kumomta_gmail_auth_rate{domain,type}`,
  `kumomta_gmail_delivery_error_rate{domain,type,reason}`,
  `kumomta_gmail_compliance{domain,requirement}`; alerts on spam rate
  > 0.1 % (warning) and > 0.3 % (critical), any requirement `NEEDS_WORK`,
  rejects with `low_ip_reputation`, `low_domain_reputation` or `ip_in_rbls`.
- **Feedback-ID.** Add `Feedback-ID: <campaign>:<tenant>:<integration>:ns8`
  to integration traffic (signed), so Postmaster reports spam rates per
  tenant and campaign.

### G2. Customer domains (portal)

Customer-owned domains need the customer's consent: either the customer
adds the platform's monitoring Google account as `READER` of the domain in
Postmaster Tools (then G1 covers it), or the portal runs its own OAuth
consent per customer. Documented for the portal.

## Blocklists and DNS health (implement)

- **Blocklists** every 30 minutes for each sending IP and each sending,
  DKIM, bounce and reply domain: Spamhaus (with a DQS key setting
  `spamhaus_dqs_key`, a secret; without it the public zones through the
  node's own resolver, never a public resolver), Barracuda, SpamCop,
  UCEPROTECT L1, PSBL, Mailspike, Abusix (optional key), DBL/ZRD, URIBL,
  SURBL. Error codes (127.255.255.x, URIBL 127.0.0.1) are reported as check
  errors, never as listings. A listing counts after two checks.
- **Sender Score** once a day per IP (DNS, within the anonymous quota).
- **DNS health** daily: forward-confirmed reverse DNS of every egress IP,
  STARTTLS of the MX of the sending domains, the domain checks that exist
  today plus SPF lookup counts and DKIM key sizes.
- Views: `list-blocklist-status` (reader), `GET /api/v1/reputation/blocklists`;
  metrics `kumomta_dnsbl_listed{target,list}`; alerts by list weight
  ([toolkit section 7](deliverability-toolkit.md#7-ip-blocklist-monitoring)).
- On a critical listing of an IP: optional automatic removal from its pool
  (same mechanism as M1).

## Alerts

- Metrics-based alerts: alert rules published to the cluster metrics module
  (as ns8-parsedmarc does), routed by Alertmanager.
- Event-based alerts: `reputation.*` events in the existing webhook stream
  (`reputation.block`, `reputation.listed`, `reputation.delisted`,
  `reputation.snds_changed`, `reputation.gmail_compliance`,
  `reputation.connection_lost`), signed and retried like the other webhooks,
  with a `tenant` when the event concerns one (complaints, a domain).
- The portal routes events to its customers; the module never mails
  customers directly.

## Not in the module: document for the portal

| Feature | Why not in the MTA | What to document |
|---|---|---|
| Inbox placement tests | needs seed accounts and their OAuth tokens, per-customer tests | seed setup per provider, polling via Gmail API/Graph/IMAP, ToS limits ([toolkit 4](deliverability-toolkit.md#4-inbox-placement-tests)) |
| Address validation | lists and signup forms are the portal's | pipeline, libraries, callout rules ([toolkit 15](deliverability-toolkit.md#15-address-validation)) |
| Pre-send inspection | content is the portal's | Rspamd score via the module's worker, HTML and accessibility linting ([toolkit 16](deliverability-toolkit.md#16-pre-send-inspection)) |
| Health score per customer | the portal owns customers and lists | formula over the module's webhook events ([toolkit 6](deliverability-toolkit.md#6-sender-health-score)) |
| Spam trap risk | needs list sources and engagement data | hygiene rules, optional commercial feed ([toolkit 5](deliverability-toolkit.md#5-spam-traps)) |
| Yahoo Sender Hub (CFL, Insights) | per-DKIM-domain enrollment by the domain owner; Insights has no API | enrollment steps, FBL address of the module (ARF intake already works) |
| Customer Gmail Postmaster domains | needs customer consent | G2 |
| Validity UFBL, Mail.ru, Yandex FBLs | per-domain enrollment, paid or unverified APIs | enrollment steps; ARF intake already works |
| Talos, Proofpoint reputation | web lookups only, no API | links in the alert texts |
| Delisting requests | a person files a case | per-list procedures and links ([toolkit 7](deliverability-toolkit.md#7-ip-blocklist-monitoring), [10.6](deliverability-toolkit.md#106-delisting-and-microsoft-codes)) |

## Phases

| Phase | Content |
|---|---|
| 1 | Microsoft bounce rules and TSA rules (M3), blocklists and DNS health, `reputation.*` events, metrics and alert rules |
| 2 | SNDS connection, pull, views, alerts (M1); JMRP correlation header and complaint events (M2); high-volume compliance (M4) |
| 3 | Gmail Postmaster v2 (G1), `Feedback-ID`; HTTPS API `/api/v1/reputation/*` for the portal |
| 4 | Automatic pool removal on red/blocked/listed IPs (opt-in) |

## Open questions

- The SNDS REST API is undocumented and uses Microsoft's own client id:
  keep the link fallback, and watch for an official registration model.
- New SNDS column layout: confirm with a real export before parsing beyond
  the first eight columns.
- Spamhaus licensing for a commercial platform: a paid DQS subscription, or
  each operator's own free key within its terms.
