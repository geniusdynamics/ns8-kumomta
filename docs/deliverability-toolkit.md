# Deliverability toolkit: building a reputation and inbox-readiness suite

This guide describes, feature by feature, how to build the monitoring and
optimization side of a commercial email platform on top of this module:
domain and IP registration, DMARC reports, inbox placement tests, spam
trap signals, a sender health score, IP and domain blocklist monitoring,
Gmail and Microsoft reputation data, alerts, address validation and
pre-send inspection.

For each feature it names the data sources, the portals and programs to
enroll in, the open-source tools and libraries, the standards, the
requirements and limits, how to automate it on an unattended server, and
where it belongs:

- **MTA** (this module): data only the sending server has, or that it must
  act on (bounces, traffic shaping, blocklists of its own IPs, reputation
  feeds of its IPs);
- **portal**: the customer-facing platform of a sending business (a
  separate application on the HTTPS API of this module): anything per
  customer, per campaign or per contact list, and anything that needs a
  customer's own accounts or consent.

What this module implements, and the plan for the rest, is in
[deliverability-monitoring.md](deliverability-monitoring.md).

Sources marked *(vendor)* are commercial vendors cited only as references
for a data source, a format or a technique; everything else is a standard,
an official program of a mailbox provider, or open-source software. Facts
were checked in December 2026; mailbox provider programs change often, so
re-check the linked pages before relying on a detail.

## Contents

1. [Architecture](#1-architecture)
2. [Domains and IPs under monitoring](#2-domains-and-ips-under-monitoring)
3. [DMARC and TLS reports](#3-dmarc-and-tls-reports)
4. [Inbox placement tests](#4-inbox-placement-tests)
5. [Spam traps](#5-spam-traps)
6. [Sender health score](#6-sender-health-score)
7. [IP blocklist monitoring](#7-ip-blocklist-monitoring)
8. [Domain and content blocklist monitoring](#8-domain-and-content-blocklist-monitoring)
9. [Gmail: Postmaster Tools](#9-gmail-postmaster-tools)
10. [Microsoft: SNDS and JMRP](#10-microsoft-snds-and-jmrp)
11. [Yahoo, AOL and other providers](#11-yahoo-aol-and-other-providers)
12. [Bounce classification and provider error codes](#12-bounce-classification-and-provider-error-codes)
13. [Sender requirements compliance](#13-sender-requirements-compliance)
14. [Alerts](#14-alerts)
15. [Address validation](#15-address-validation)
16. [Pre-send inspection](#16-pre-send-inspection)
17. [Summary: what goes where](#17-summary-what-goes-where)
18. [References](#18-references)

---

## 1. Architecture

```
                   ┌───────────────────────── portal (separate application) ──────────────┐
                   │ customers, campaigns, contact lists, validation, inspection, seed     │
                   │ tests, customer dashboards and alerts, customer-owned provider data   │
                   └──────────────┬──────────────────────────────────────────┬────────────┘
                     HTTPS API (integration credentials)          webhooks (signed events)
                   ┌──────────────┴──────────────────────────────────────────┴────────────┐
                   │ ns8-kumomta                                                           │
                   │  kumod: delivery, bounce classification, FBL/OOB, TSA shaping         │
                   │  kumomta-api: domains, inbound store, webhooks                        │
                   │  monitor (planned): blocklists, SNDS, Postmaster, DNS health, alerts  │
                   └──────┬──────────────────────┬───────────────────────┬────────────────┘
                     log records          Prometheus metrics       DMARC/TLS reports
                   ┌──────┴──────┐       ┌───────┴───────┐       ┌───────┴────────┐
                   │ OpenSearch  │       │ ns8-metrics   │       │ ns8-parsedmarc │
                   │ / logs      │       │ Prometheus,   │       │ OpenSearch,    │
                   │             │       │ Grafana,      │       │ Dashboards     │
                   │             │       │ Alertmanager  │       │                │
                   └─────────────┘       └───────────────┘       └────────────────┘
```

Principles:

- **One time series store per kind of data.** Metrics (counts, rates,
  scores) go to Prometheus through the cluster metrics module; per-message
  records stay in the KumoMTA logs and the webhook stream; DMARC and TLS
  reports go to ns8-parsedmarc.
- **Pull external feeds once, centrally.** Mailbox-provider data
  (Postmaster, SNDS) and blocklist checks are pulled by one scheduled job
  per instance, cached, and exposed through the API, so the portal never
  queries providers per page view.
- **Daily data is daily.** Provider feeds lag about one day; alerting on
  them more often than daily only repeats the same value.
- **Act at the MTA, explain in the portal.** Traffic shaping (suspend a
  provider, slow down a tenant) happens in kumod, from SMTP responses in
  real time. The portal shows why.

## 2. Domains and IPs under monitoring

**What it is.** The list of sending domains and IPs whose reputation is
watched, with proof that the user controls them.

**Already in this module.** Sending domains with DKIM keys and DNS checks
(`add-domain`, `validate-domain`, `POST /api/v1/domains`): SPF, DKIM, DMARC,
return path, TLS-RPT, with a `pending`/`verified`/`failed` status
([domains-and-dkim.md](domains-and-dkim.md)). Sending IPs with their limits
(`sending_ips`, [sending-ips.md](sending-ips.md)).

**Ownership proof.** A domain is proven by the DNS records the module asks
for (the DKIM selector record is unique per domain). For portals that let
customers add domains for monitoring only (not sending), use a dedicated
TXT token: `_ns8-verify.<domain> TXT "ns8-verification=<random>"`,
checked with dnspython. IPs need no proof inside the platform (they are
configured by the administrator), but the provider programs have their own
(SNDS: section 10).

**Data model to replicate.** Domain: name, owner (integration), tenant,
verification status and time, enabled services (blocklist, Postmaster,
DMARC, traps), TXT token. IP: address, pool, description, state, current
listings.

| | |
|---|---|
| Libraries | [dnspython](https://pypi.org/project/dnspython/) (ISC) |
| Where | MTA for sending domains and IPs; portal for monitoring-only domains |

## 3. DMARC and TLS reports

**What it is.** Aggregate (RUA) reports from receivers: per source IP,
volume, SPF/DKIM results and alignment, policy applied. Failure (RUF)
reports: per message samples (rarely sent now). SMTP TLS reports: TLS
negotiation failures towards your MX.

**Standards.** DMARC is now RFC 9989 (core), RFC 9990 (aggregate reports)
and RFC 9991 (failure reports), published May 2026; they obsolete RFC 7489
and remove the `pct`, `rf` and `ri` tags, and replace the Public Suffix
List with a DNS tree walk to find the organizational domain. TLS reporting
is RFC 8460, MTA-STS RFC 8461.

**How to build it here.**

1. Report addresses in the DNS records this module suggests
   (`dmarc_reports_address`, `tls_reports_address`), with the external
   destination authorization record `*._report._dmarc.<reports domain>`.
2. Address rules with the `parsedmarc` action on the reports domain:
   reports go straight to ns8-parsedmarc ([parsedmarc.md](parsedmarc.md)).
3. ns8-parsedmarc parses them (parsedmarc library), stores them in
   OpenSearch, and shows them per tenant; the domain sync keeps customer
   domains in their tenants.
4. Drill-down like source → host → IP is a query on the aggregate index
   (`source_ip_address`, `source_reverse_dns`, `source_base_domain`).

| Tool | Role | License |
|---|---|---|
| [parsedmarc](https://github.com/domainaware/parsedmarc) | parse RUA, RUF, TLS-RPT; IMAP, Graph, Gmail inputs; OpenSearch, Splunk, Kafka, S3, webhook outputs | Apache-2.0 |
| [checkdmarc](https://github.com/domainaware/checkdmarc) | validate the published DMARC, SPF, BIMI, MTA-STS, TLS-RPT records | Apache-2.0 |
| [dmarc-metrics-exporter](https://pypi.org/project/dmarc-metrics-exporter/) | DMARC reports as Prometheus metrics, if no OpenSearch | MIT |

**Where.** Intake in the MTA (this module receives the reports), storage
and dashboards in ns8-parsedmarc; customer views in the portal (each
customer sees its tenant).

**Pitfalls.** Many receivers stopped sending RUF; reports arrive about a
day late and only describe mail that claims the domain; forwarded mail is
reported to the original sender's domain.

## 4. Inbox placement tests

**What it is.** A test message sent to seed mailboxes at the main
providers; each seed reports where the message landed (inbox, spam,
Promotions or other tabs), with the authentication results, spam-filter
headers and delivery delay seen by that provider.

**How it works.**

1. Keep 3 to 10 seed mailboxes per provider: Gmail, Outlook.com,
   Yahoo, AOL, GMX/Web.de, iCloud, and regional providers of your market.
   Create them by hand: Gmail's program policies forbid creating accounts
   by automated means and automating the web interface.
2. A test is a message sent through this MTA, from the real sending IP or
   pool and with the real From domain, to all seeds, with a unique token
   (header and Message-ID).
3. A poller reads each seed through the provider's official API and
   records the folder:
   - **Gmail API**: `users.messages.list` with `q=rfc822msgid:<id>`, then
     `labelIds`: `INBOX`, `SPAM`, `CATEGORY_PROMOTIONS`, `CATEGORY_SOCIAL`,
     `CATEGORY_UPDATES`, `CATEGORY_FORUMS`, `CATEGORY_PERSONAL`;
   - **Microsoft Graph** for Outlook.com (basic authentication for IMAP
     was retired in September 2024): `parentFolderId` → `inbox` or
     `junkemail`; the `X-MS-Exchange-Organization-SCL` / `BCL` headers and
     `X-Forefront-Antispam-Report` give the spam and bulk confidence levels;
   - **IMAP with app passwords** for Yahoo and AOL (folders `INBOX` and
     `Bulk`), GMX and others.
4. Store per seed: provider, folder, received time, delivery delay,
   `Authentication-Results` (SPF, DKIM, DMARC), the provider's spam headers;
   per test: placement percentages per provider, weighted by the provider's
   share of the customer's list if known.
5. Add a content analysis of the same message: a Rspamd or SpamAssassin
   score with the rules that fired (section 16).

| Component | License / price |
|---|---|
| [Gmail API](https://developers.google.com/workspace/gmail/api/guides/labels) | free; OAuth per seed account |
| [Microsoft Graph mail API](https://learn.microsoft.com/graph/api/resources/message) | free; OAuth per seed account |
| Python: `google-api-python-client`, `msal`, `imapclient` | Apache-2.0 / MIT / BSD |
| Commercial seed panels *(vendor)*: [GlockApps](https://glockapps.com/), [Validity Everest](https://www.validity.com/) | paid; real-user panel data only from panel vendors |

No maintained open-source seed-testing project was found: build the poller
(a few hundred lines) or license a panel.

**Where.** Portal. The MTA only sends the test (an integration credential
with its own tenant, for example `seedtest`, so test traffic is visible in
the logs and excluded from customer statistics).

**Pitfalls.** Seeds have no engagement history and do not represent real
recipients; Gmail personalizes tabs per recipient; one test is a sample,
not a measurement. Present results as a diagnostic, never as a guaranteed
inbox rate.

## 5. Spam traps

**What it is.** Hits on addresses that only spammers mail: **pristine**
(never belonged to anyone, found only by scraping), **recycled** (abandoned
addresses turned into traps after 12 months or more of rejection),
**typo** (misspelled domains). Commercial suites also count **harvested**
addresses (published only to be scraped).

**Data sources.** Trap operators do not publish trap addresses, and trap
hit data is sold, not shared:

| Source | Signal | Access |
|---|---|---|
| Spamhaus SBL/CSS listings | listings largely driven by traps | free to check (section 7) |
| UCEPROTECT L1 | listing after trap hits | free to check |
| Abusix, Invaluement, Mailspike *(vendor)* | trap networks behind their lists | listings free or cheap; direct feeds commercial |
| Validity Everest *(vendor)* | hits per trap type and trap age | commercial |
| Microsoft SNDS | **trap hit columns removed in July 2026** (section 10) | free |

**What you can build without a feed.** A trap-risk score from signals the
MTA has: hard-bounce rate per list import or campaign, share of addresses
at typo domains (section 15), addresses never opened or clicked for 12+
months still mailed (portal data), listings on trap-driven lists.

**Prevention to automate (portal).** Confirmed opt-in; real-time syntax,
MX and typo checks at signup; immediate suppression of hard bounces (the
`bounce_classification` of the log records); a sunset policy (stop mailing
after 6 to 12 months without engagement); no re-mailing of old lists
without re-permission; segmentation by source so a listing can be traced.
The [M3AAWG Spamtrap Operations BCP](https://m3aawg.org/sites/default/files/m3aawg-spamtrap-operations-bcp-2016-08.pdf)
describes how trap networks work.

**Pitfall.** No list cleaner removes all traps; never probe addresses with
SMTP callouts to "find" traps (probing gets the probing IP listed).

## 6. Sender health score

**What it is.** One 0–100 number per account, domain, IP or tenant that
summarizes bounce, complaint, trap and failure rates, with the rates
themselves.

**Inputs this module has.** The log records: `Delivery`, `Bounce` (with
`bounce_classification`), `TransientFailure`, `Expiration`, `Feedback`
(ARF complaints from FBLs), `OOB`; per tenant, campaign, sending domain and
egress IP. Provider data adds complaint rate (Postmaster, SNDS) and
listings.

**A transparent formula.** Rates over a sliding 7-day window, with weights
that reflect provider thresholds:

| Rate | Definition | Healthy | Penalty starts | Maximum penalty at |
|---|---|---|---|---|
| hard bounce | `InvalidRecipient`+`BadDomain` bounces / attempts | < 0.5 % | 2 % | 10 % |
| complaint | FBL complaints / delivered (and Postmaster spam rate) | < 0.1 % | 0.1 % | 0.3 % |
| trap signal | listings on trap-driven lists | none | any | SBL/CSS |
| full mailbox | `QuotaIssues` bounces / attempts | < 1 % | 2 % | 10 % |
| policy failure | `SpamBlock`, `PolicyRelated`, `AuthFailure` bounces / attempts | < 0.5 % | 1 % | 5 % |

Score = 100 − Σ weight × clamp((rate − start) / (max − start), 0, 1), with
weights such as 35 complaint, 25 hard bounce, 20 policy, 10 trap, 10 full
mailbox. Publish the formula: a score customers cannot explain is a score
they ignore.

**How to build it.** A log hook consumer (KumoMTA `log_hooks.lua`, already
used here for the webhook) aggregates counters per key and minute into a
small store (SQLite or ClickHouse), or the Prometheus exporter computes the
rates with recording rules. Group by account, domain, IP, tenant, day.

**Where.** Counters in the MTA (it has the records); score and history in
the portal (or in Grafana for administrators).

## 7. IP blocklist monitoring

**What it is.** Regular checks of every sending IP against the blocklists
that receivers actually use, with listing history (first seen, last seen),
delisting links and alerts.

**How a check works.** Reverse the IP octets and query the A record under
the list zone (`4.3.2.1.zen.spamhaus.org`); NXDOMAIN means not listed, an
answer in 127.0.0.0/8 is a listing code, and some codes are errors.

**Which lists.** Weight by real use:

| List | Zone | Use | Access and terms | Delisting |
|---|---|---|---|---|
| Spamhaus ZEN (SBL, CSS, XBL, PBL) | `zen.spamhaus.org`, DQS `<key>.zen.dq.spamhaus.net` | very wide | public mirrors free for non-commercial low volume, and refuse public resolvers; free DQS key for low volume; commercial subscription for commercial filtering | [check.spamhaus.org](https://check.spamhaus.org/) |
| Barracuda BRBL | `b.barracudacentral.org` | wide in corporate gateways | free, resolver must be registered | [removal form](https://barracudacentral.org/rbl/removal-request) |
| SpamCop | `bl.spamcop.net` | medium | free | automatic after 24 h without reports |
| Abusix Mail Intelligence | per-key zones | growing | free up to 5,000 queries/day *(vendor)* | portal |
| UCEPROTECT L1 / L2 / L3 | `dnsbl-1/2/3.uceprotect.net` | low (L2/L3 list whole ranges) | free | L1 expires; L2/L3 need the provider |
| PSBL, Mailspike, SpamRATS | various | low to medium | free | web forms |
| Invaluement ivmSIP *(vendor)* | subscription | some ISPs | subscription | web |
| Microsoft / Outlook.com | not queryable | very wide | — | Sender Support (section 10) |

**Spamhaus return codes.** 127.0.0.2 SBL, 127.0.0.3 CSS, 127.0.0.4 XBL,
127.0.0.9 DROP, 127.0.0.10/11 PBL. **Errors, never listings**:
127.255.255.252 (typo in zone), 127.255.255.254 (query through a public
resolver, or from generic rDNS), 127.255.255.255 (too many queries),
127.255.255.250/251 (DQS key disabled or misused)
([Spamhaus zones](https://docs.spamhaus.com/datasets/docs/source/10-data-type-documentation/datasets/040-zones.html),
[return codes](https://www.spamhaus.org/resource-hub/dnsbl/using-our-public-mirrors-check-your-return-codes-now/)).

**Automation.**

- A local recursive resolver (Unbound) on a host with real forward and
  reverse DNS; never forward to 8.8.8.8 or 1.1.1.1 (Spamhaus answers
  127.255.255.254 to those).
- A free Spamhaus DQS key: works through any resolver, and the module's
  own IPs a few times a day is very low volume.
- Every 15 to 60 minutes; a listing counts after two consecutive checks.
- Severity: page on Spamhaus SBL/CSS, Barracuda, Microsoft blocks; warn on
  others; inform on PBL for IPs that do not send.
- Discard answers outside 127.0.0.0/8 (a resolver rewriting NXDOMAIN).

| Library | License |
|---|---|
| [pydnsbl](https://pypi.org/project/pydnsbl/) (async multi-list checker) | MIT |
| [dnspython](https://pypi.org/project/dnspython/) (own checker, recommended: full control of codes) | ISC |

**Where.** MTA: it knows its IPs and acts on listings (move traffic to
another pool, pause a tenant).

## 8. Domain and content blocklist monitoring

**What it is.** The same for domains: sending domains, DKIM `d=` domains,
return path domains, link and tracking domains, and for content
identifiers (email addresses, URLs, hashes) on hash blocklists.

| List | Zone | Notes |
|---|---|---|
| Spamhaus DBL | `<domain>.dbl.spamhaus.org` / DQS | 127.0.1.2 spam, .4 phishing, .5 malware, .6 botnet C&C; 127.0.1.102–106 abused legitimate domain (score body URLs only) |
| Spamhaus ZRD | `<domain>.zrd.spamhaus.org` | 127.0.2.2–24: domain first seen 0–24 hours ago |
| Spamhaus HBL | DQS hash zones | hashes of email addresses, file contents, URLs, crypto wallets: lets you check whether a reply-to or contact address is listed |
| URIBL | `multi.uribl.com` | answers 127.0.0.1 when it refuses your resolver |
| SURBL | `multi.surbl.org` | free for most, paid feeds |

**How to build it.** The checker of section 7 with domain zones (never send
IPs to DBL: it answers "listed" for them). For HBL, compute the hash of the
normalized identifier exactly as the Spamhaus HBL documentation specifies
for each type (it differs per type), and query it under the HBL zone with a
DQS key.
Limit the number of monitored entities per domain to keep queries low.

**Where.** MTA for its own domains; portal for customer link domains and
contact addresses (it knows the content).

## 9. Gmail: Postmaster Tools

*See the [research notes](#91-postmaster-tools-details) below.*

## 10. Microsoft: SNDS and JMRP

*See the [research notes](#101-snds-and-jmrp-details) below.*

## 11. Yahoo, AOL and other providers

*See [section 11 details](#111-yahoo-aol-and-other-provider-details).*

## 12. Bounce classification and provider error codes

**Already in this module.** kumod classifies every bounce with the IANA
rules (`bounce_classification` in the log records and webhooks), logs
out-of-band bounces (`OOB`) and ARF complaints (`Feedback`) on the bounce
domain ([integration.md](integration.md)), and the traffic shaping
automation (TSA) reacts to SMTP responses in real time
([cluster.md](cluster.md)).

**What to add.** A rules file loaded before `iana.toml` with provider
codes, in classes that suppression and alerting treat differently:

| Provider | Code | Meaning | Class | Action |
|---|---|---|---|---|
| Gmail | 5.7.26 / 4.7.26 | unauthenticated (DMARC) | AuthFailure | fix DNS, alert |
| Gmail | 5.7.27, 5.7.30 / 4.7.27, 4.7.30 | SPF / DKIM fail | AuthFailure | alert |
| Gmail | 5.7.25 / 4.7.23 | no PTR | PolicyRelated | alert admin |
| Gmail | 5.7.29 / 4.7.29 | not over TLS | PolicyRelated | alert admin |
| Gmail | 4.7.28 / 5.7.28 | unusual rate | SpamBlock | TSA: slow down |
| Gmail | 4.7.0 / 5.7.1 (reputation text) | low reputation | SpamBlock | TSA: suspend campaign |
| Gmail | 4.7.32 / 5.7.32, 4.7.40 / 5.7.40 | From not aligned / no DMARC | AuthFailure | alert |
| Microsoft | 550 5.7.515 | domain below required authentication | AuthFailure | alert |
| Microsoft | 550 5.7.1 S3140 / S3150 | IP or network on block list | SpamBlock | TSA: suspend, delist request |
| Microsoft | 451 4.7.650 (S775) | rate limited for IP reputation | SpamBlock | TSA: slow down |
| Yahoo | TS01–TS04, TSS04 | temporary deferrals (reputation, complaints) | SpamBlock | TSA: suspend for hours |
| Yahoo | PH01 and other PH codes | policy or content block | PolicyRelated | alert |

**Never suppress a recipient on a reputation or policy code**: the problem
is the sender. Sources: [Gmail SMTP errors](https://knowledge.workspace.google.com/admin/support/troubleshooting/gmail-smtp-errors-and-codes),
[Yahoo SMTP error codes](https://senders.yahooinc.com/smtp-error-codes/),
[Microsoft high-volume sender requirements](https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730),
[KumoMTA bounce classifier](https://docs.kumomta.com/reference/kumo/configure_bounce_classifier),
[KumoMTA traffic shaping automation](https://docs.kumomta.com/userguide/trafficshaping/automation/).

Other parsers, for the portal: [flufl.bounce](https://pypi.org/project/flufl.bounce/)
(Apache-2.0), Sisimai (Perl/Ruby), the Rust [mail-auth](https://docs.rs/mail-auth)
crate (ARF, DMARC and TLS-RPT parsing).

**Where.** MTA (classification, shaping); portal (suppression lists per
customer and list).

## 13. Sender requirements compliance

**What it is.** A per-domain checklist of what Gmail, Yahoo and Microsoft
require from bulk senders, with a pass/fail status, like the compliance
view Gmail now shows in Postmaster Tools.

| Requirement | Gmail | Yahoo | Microsoft (Outlook.com) |
|---|---|---|---|
| Bulk threshold | ~5,000/day to Gmail; bulk status is permanent | "bulk" | > 5,000/day |
| SPF and DKIM | bulk: both | bulk: both | both |
| DMARC | bulk: `p=none` or stronger, aligned | same | same |
| PTR / forward-confirmed reverse DNS | required | required, not generic | recommended |
| TLS | required | — | — |
| Spam rate | < 0.3 %, aim < 0.1 % | < 0.3 % | hygiene |
| One-click unsubscribe | RFC 8058 + visible link | RFC 8058 recommended, honor within 2 days | working unsubscribe |
| RFC 5322 format | required | required | — |
| Enforcement | since Feb. 2024; rejections since Nov. 2025 | — | Junk since 5 May 2025; `550 5.7.515` rejections announced |

**Checks to automate.**

- Daily, per sending domain: checkdmarc (SPF ≤ 10 lookups and ≤ 2 void
  lookups, DMARC present and aligned policy, DKIM key ≥ 1024 bits, BIMI
  and MTA-STS if published), forward-confirmed reverse DNS of every egress
  IP (PTR → name → A/AAAA back to the IP), STARTTLS of the MX.
- Per message (this module already enforces it for guarded tenants):
  `List-Unsubscribe` with an HTTPS URI and `List-Unsubscribe-Post:
  List-Unsubscribe=One-Click` present and covered by the DKIM signature
  ([submission-guardrails.md](submission-guardrails.md)).
- Daily, per customer (portal): a synthetic POST to the unsubscribe
  endpoint (2xx, no redirect, no cookie), unsubscribe processing under 48
  hours.
- From the Postmaster Tools compliance status (section 9).

**Where.** MTA for DNS, PTR, TLS and signing; portal for unsubscribe
endpoints and processing times.

## 14. Alerts

**What it is.** Event types (a new listing, a reputation drop, a spam rate
over threshold, a provider suspending traffic, a DNS record broken, a
webhook endpoint failing) delivered to channels (email, webhook, Slack or
Teams), each with test buttons, signed webhooks and retry rules.

**How to build it.**

- Metrics-based alerts (rates, scores, listings exported as gauges):
  Prometheus rules and Alertmanager in the cluster metrics module, or
  Grafana alerting. Alertmanager already routes to email, webhooks, Slack,
  Microsoft Teams and others.
- Event-based alerts (a listing appeared, a TSA suspension, a domain
  failed validation): emit them as events in the existing webhook stream,
  signed like the delivery webhook (`X-KumoMTA-Signature`,
  [webhooks.md](webhooks.md)), with the same retry and back-off as the
  inbound webhooks ([inbound-api.md](inbound-api.md)): after the last
  attempt, disable the endpoint and record when.
- Endpoint validation: a GET (or a signed `ping` event) must return 200
  before an endpoint is saved.
- Per customer alert routing (which customer is told about which domain)
  belongs to the portal; the MTA sends to one controlled endpoint.

| Component | License |
|---|---|
| Prometheus + [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/) | Apache-2.0 |
| Grafana alerting | AGPL-3.0 |
| Slack incoming webhooks / OAuth apps; Microsoft Teams workflows | provider terms |

## 15. Address validation

**What it is.** Checking an address before mailing it: syntax, domain and
MX, disposable domain, role account, typo suggestion, optionally an SMTP
callout and catch-all detection; a verdict (`deliverable`, `risky`,
`undeliverable`, `unknown`) and a risk score.

**Pipeline.**

1. Syntax: RFC 5322, and RFC 6531 for internationalized addresses.
2. Domain: MX, or A as fallback; reject a null MX (RFC 7505).
3. Disposable: match the domain and its parents against a list.
4. Role account (admin@, info@, sales@): flag, do not reject.
5. Typo: "did you mean gmail.com?".
6. Optional SMTP callout (RCPT TO without DATA) and catch-all detection
   (RCPT of a random local part).
7. History: the MTA's own bounce history for that address or domain is the
   most reliable signal; expose it through the portal.

| Tool | Role | License |
|---|---|---|
| [email-validator](https://pypi.org/project/email-validator/) (Python) | syntax RFC 5322/6531, MX | Unlicense |
| [AfterShip email-verifier](https://github.com/AfterShip/email-verifier) (Go) | syntax, MX, disposable, role, free provider, typo; SMTP off by default | MIT |
| [check-if-email-exists](https://github.com/reacherhq/check-if-email-exists) (Rust, HTTP backend) | full pipeline including SMTP and catch-all | MIT from 0.11.9 (AGPL before): check the LICENSE of the tag you deploy |
| [disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains) | disposable domain list | CC0-1.0 |
| [@zootools/email-spell-checker](https://www.npmjs.com/package/@zootools/email-spell-checker) | typo suggestion in the browser | MIT |

**Constraints.** SMTP callouts look like dictionary attacks: never run them
from the sending IPs of this module (probing gets IPs listed), use a
separate IP, rate-limited per destination MX; they are useless on catch-all
domains and unreliable at large providers. Confirmed opt-in remains the
only proof of consent.

**Where.** Portal (it owns the lists and signup forms); the MTA supplies
the bounce history.

## 16. Pre-send inspection

**What it is.** Checks of a message before a campaign: HTML and CSS support
across clients, accessibility, links (reachable, not on DBL/URIBL/SURBL),
images, size (Gmail clips HTML around 102 KB), a spam score with the rules
that fired, and previews in real clients, light and dark.

| Tool | Role | License |
|---|---|---|
| [Rspamd](https://rspamd.com/) (`rspamc`, HTTP `/checkv2`) | spam score with symbols; the same worker as the submission guardrails | Apache-2.0 |
| [Apache SpamAssassin](https://spamassassin.apache.org/) (`spamc -R`) | spam score with rule descriptions | Apache-2.0 |
| [caniemail data](https://www.caniemail.com/) + [doiuse-email](https://www.npmjs.com/package/@jsx-email/doiuse-email) | CSS/HTML support per client | open data / MIT |
| [Mailpit](https://mailpit.axllent.org/docs/usage/html-check/) | capture SMTP, HTML compatibility, link and spam checks | MIT |
| [html-validate](https://www.npmjs.com/package/html-validate), axe-core | HTML and accessibility linting | MIT / MPL-2.0 |
| [MJML](https://mjml.io/), [Maizzle](https://maizzle.com/), juice, email-comb | building and inlining responsive email | MIT |
| Headless Chromium (Playwright) with `prefers-color-scheme: dark` | approximate previews | Apache-2.0 |
| Litmus, Email on Acid *(vendor)* | screenshots in real clients, including Outlook for Windows | commercial |

There is no open-source equivalent of real-client screenshots: headless
rendering approximates WebKit clients, not Outlook's Word engine.

**Where.** Portal; the spam score can use the module's Rspamd worker.

## 17. Summary: what goes where

| Feature | MTA (this module) | Portal | External service |
|---|---|---|---|
| Domains and IPs | sending domains, DNS checks, IPs | monitoring-only domains | — |
| DMARC / TLS reports | intake, report addresses in records | customer views | ns8-parsedmarc |
| Inbox placement | sends the test | seeds, poller, results | provider APIs, optional panel |
| Spam traps | listings, bounce signals | risk score, hygiene | commercial trap feed (optional) |
| Health score | counters from log records | score and history | — |
| IP blocklists | checks, alerts, shaping | display | DNSBLs (Spamhaus DQS key) |
| Domain / content blocklists | own domains | link domains, contacts | DBL, URIBL, SURBL, HBL |
| Gmail Postmaster | pull for platform domains | customer-owned domains | Google API |
| Microsoft SNDS / JMRP | pull for its IPs, JMRP intake | display | Microsoft portal and API |
| Yahoo / others | CFL intake (ARF) | display | provider programs |
| Bounces and error codes | classification, TSA | suppression lists | — |
| Compliance | DNS, PTR, TLS, signed headers | unsubscribe endpoints | Postmaster compliance |
| Alerts | metrics, events, signed webhooks | per-customer routing | Alertmanager, chat apps |
| Validation | bounce history | the validator | — |
| Inspection | Rspamd score | the inspector, previews | optional preview vendor |

## 18. References

Standards: [RFC 5321](https://www.rfc-editor.org/rfc/rfc5321),
[RFC 5322](https://www.rfc-editor.org/rfc/rfc5322),
[RFC 5965 (ARF)](https://www.rfc-editor.org/rfc/rfc5965),
[RFC 6376 (DKIM)](https://www.rfc-editor.org/rfc/rfc6376),
[RFC 6449 (FBL operations)](https://www.rfc-editor.org/rfc/rfc6449),
[RFC 7208 (SPF)](https://www.rfc-editor.org/rfc/rfc7208),
[RFC 7505 (null MX)](https://www.rfc-editor.org/rfc/rfc7505),
[RFC 8058 (one-click unsubscribe)](https://www.rfc-editor.org/rfc/rfc8058),
[RFC 8460 (TLS-RPT)](https://www.rfc-editor.org/rfc/rfc8460),
[RFC 8461 (MTA-STS)](https://www.rfc-editor.org/rfc/rfc8461),
[RFC 8617 (ARC)](https://www.rfc-editor.org/rfc/rfc8617),
[RFC 9477 (CFBL)](https://www.rfc-editor.org/rfc/rfc9477),
[RFC 9989/9990/9991 (DMARC)](https://datatracker.ietf.org/doc/rfc9989/).

Programs: [Gmail sender guidelines](https://support.google.com/a/answer/81126),
[Gmail sender FAQ](https://support.google.com/mail/answer/14229414),
[Yahoo sender best practices](https://senders.yahooinc.com/best-practices/),
[Microsoft Outlook high-volume sender requirements](https://techcommunity.microsoft.com/blog/microsoftdefenderforoffice365blog/strengthening-email-ecosystem-outlook%E2%80%99s-new-requirements-for-high%E2%80%90volume-senders/4399730),
[M3AAWG best practices](https://www.m3aawg.org/published-documents).

KumoMTA: [bounce classifier](https://docs.kumomta.com/reference/kumo/configure_bounce_classifier),
[feedback loops](https://docs.kumomta.com/userguide/configuration/fbl/),
[log hooks](https://docs.kumomta.com/userguide/performance/loghooks/),
[traffic shaping automation](https://docs.kumomta.com/userguide/trafficshaping/automation/),
[metrics](https://docs.kumomta.com/reference/http/metrics).

Reference for the feature inventory of commercial deliverability APIs
*(vendor)*: [Mailgun Optimize API reference](https://documentation.mailgun.com/docs/inboxready/api-reference/api-overview)
(domains, DMARC, inbox placement, spam traps, health score, IP and domain
blocklists, Postmaster, SNDS, alerts).
