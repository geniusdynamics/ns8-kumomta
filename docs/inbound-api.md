# Inbound email API: stored messages and webhooks

Besides forwarding ([forwarding.md](forwarding.md)), an address rule can
turn incoming mail into data for an application:

| Action | What happens to the message |
|---|---|
| `store` | kept in the inbound store; read on the **Inbound messages** page or through the HTTPS API |
| `webhook` | stored, then posted as a signed JSON event to a webhook endpoint |
| `parsedmarc` | stored, then handed to ns8-parsedmarc ([parsedmarc.md](parsedmarc.md)) |

Uses: a support desk or ticketing system that receives `support@`, an order
system that reads `orders@`, an automated assistant that answers mail. The
application needs no IMAP client and no mailbox: it receives an HTTPS
request for each message, and replies through the injection API
([integration.md](integration.md)).

## Flow

```
sender ──SMTP──> kumod (MX of the domain)
  RCPT: the rule exists ............................ 250 (else 550)
  DATA: SPF, DKIM, ARC, DMARC checked; Authentication-Results added;
        optional Rspamd check; DMARC p=reject enforced (not for parsedmarc)
        accepted: 250, the message goes to the ns8_inbound queue
kumod ──HTTP (loopback)──> kumomta-api /internal/inbound
        raw message saved, index row written; for webhook and parsedmarc
        rules, a delivery is queued
kumomta-api delivery worker ──HTTPS──> webhook endpoint  (signed, retried)
                            ──task───> ns8-parsedmarc import-reports
```

- The `ns8_inbound` queue is a normal KumoMTA queue: when kumomta-api does
  not answer, the message stays in the spool and is retried every minute
  (up to 20 minutes apart), until `max_age`. Mail is never lost because the
  application is down.
- The webhook is sent by kumomta-api, not by kumod, so a slow or failing
  endpoint never holds the SMTP session.
- The stored message is the raw message as received, with the
  `Authentication-Results` header of this MTA on top.

## Storage

| | |
|---|---|
| Raw messages | `state/inbound/messages/<id>.eml`, 0600 |
| Index, deliveries, counters, reverse aliases | `state/inbound/inbound.db` (SQLite, WAL) |
| Retention | `inbound_retention_days` (default 30): older messages and their finished deliveries are deleted hourly |
| Attachments | listed in full; served only up to `inbound_max_attachment_mb` (default 10) |
| Backup | `state/inbound` is in the backup |

Settings (`configure-module`, **Forwarding** page): `inbound_retention_days`
(1 to 365), `inbound_max_attachment_mb` (1 to 50), `inbound_spam_check`.

## Webhook endpoints

An endpoint is an HTTPS URL with its own signing secret, created on the
**Webhooks** page or with `add-inbound-webhook`. The secret is returned
once (`whsec_...`) and kept in `state/secrets/inbound_webhook_<id>` (0600);
`rotate_secret` replaces it.

A rule with `"action": "webhook", "webhook_id": "<id>"` sends every
message it accepts to that endpoint.

### Request

```
POST <url>
Content-Type: application/json
User-Agent: ns8-kumomta-inbound
X-KumoMTA-Signature: t=1764720000,v1=6c0b...e2
```

```json
{
  "id": "e5a1c3...",
  "type": "inbound.received",
  "created": "2026-12-03T10:00:00Z",
  "data": {
    "message_id": "m3f9b...",
    "received_at": "2026-12-03T10:00:00Z",
    "rule_id": "r1a2b3c4d5e6f",
    "action": "webhook",
    "owner": "",
    "tenant": "",
    "mail_from": "alice@shop.example",
    "rcpt_to": "support@example.org",
    "from": "alice@shop.example",
    "to": ["support@example.org"],
    "cc": [],
    "reply_to": "",
    "subject": "Order 42",
    "date": "Thu, 03 Dec 2026 10:00:00 +0000",
    "message_id_header": "<abc@shop.example>",
    "text": "Hello,\n\nWhere is my order?\n\nOn Monday you wrote:\n> ...",
    "text_reply_only": "Hello,\n\nWhere is my order?",
    "html": "<p>Hello,</p>...",
    "authentication": "mx.example.net; spf=pass ...; dkim=pass ...; dmarc=pass ...",
    "spam": "",
    "size": 2048,
    "attachments": [
      {"index": 0, "filename": "invoice.pdf", "content_type": "application/pdf", "size": 34211, "stored": true}
    ],
    "headers": [["From", "Alice <alice@shop.example>"], ["Subject", "Order 42"]]
  }
}
```

- `text_reply_only`: the text without the quoted history of a reply (lines
  from the first `On ... wrote:` or `>` on), for applications that only
  need the new part.
- `spam`: `yes` when the Rspamd check flagged the message.
- Attachment bytes are not in the event: fetch them through the API.
- **The content is untrusted.** Treat every field as data written by
  anyone on the internet: escape the HTML before displaying it, and never
  let text from a message steer an automated system without checks.

### Signature

`v1` is the lowercase hex HMAC-SHA256 of `<t>.<raw body>` with the secret,
the same scheme as the delivery webhook ([webhooks.md](webhooks.md), with
verification examples). Verify it on the raw body before parsing, and
refuse a `t` older than a few minutes.

### Retries and replay

A `2xx` answer delivers the event. Anything else (or no answer within 15
seconds) is retried after 1, 5 and 15 minutes, then 1, 3, 6, 12 and 24
hours; after the last attempt the delivery is `failed`. Each delivery keeps
its status, attempts, last HTTP code and error: **Webhooks** page,
`list-inbound-webhook-deliveries`, or `GET /api/v1/webhooks/<id>/deliveries`.
A replay (`replay-inbound-webhook-delivery`, the **Replay** button or
`POST /api/v1/webhooks/deliveries/<id>/replay`) sends it again at once.
Make the receiver idempotent: an event can arrive twice, and its `id`
identifies it.

## HTTPS API of the integrations

On the API host name (`api_host`), with the HTTP basic credentials of an
integration ([api.md](api.md)). Each group needs a scope of the
credential, and an integration sees only what it owns.

| Method and path | Scope | Purpose |
|---|---|---|
| `GET /api/v1/addresses` | `aliases` | the integration's address rules, with counters |
| `POST /api/v1/addresses` | `aliases` | add a rule (fields of [forwarding.md](forwarding.md#rules); `"generate": true` for a random local part) |
| `GET/PATCH/DELETE /api/v1/addresses/<id>` | `aliases` | read, change, remove a rule |
| `GET /api/v1/destinations` | `aliases` | forwarding destinations |
| `POST /api/v1/destinations` | `aliases` | add a destination; the confirmation message is sent |
| `GET/DELETE /api/v1/destinations/<id>`, `POST /api/v1/destinations/<id>/resend` | `aliases` | read, remove, resend the confirmation |
| `GET /api/v1/messages?rule_id=&limit=&before=` | `messages` | stored messages, newest first (`before`: a message id, for paging) |
| `GET/DELETE /api/v1/messages/<id>` | `messages` | parsed message, delete |
| `GET /api/v1/messages/<id>/raw` | `messages` | raw message (`message/rfc822`) |
| `GET /api/v1/messages/<id>/attachments/<index>` | `messages` | attachment bytes, always as a download |
| `GET/POST /api/v1/webhooks`, `PATCH/DELETE /api/v1/webhooks/<id>` | `inbound` | webhook endpoints |
| `GET /api/v1/webhooks/<id>/deliveries` | `inbound` | delivery history |
| `POST /api/v1/webhooks/deliveries/<id>/replay` | `inbound` | replay a delivery |

Rules of an integration:

- addresses only on domains the integration owns as sending domains
  (`POST /api/v1/domains`, scope `domains`); `403 domain_not_allowed`
  otherwise, and on domains where other owners have rules;
- quotas of the credential: `max_addresses`, `max_destinations` (0 for no
  limit), `403 address_quota` / `destination_quota` when reached;
- the tenant of the rules follows the credential, like for the sending
  domains (`422 invalid_tenant`);
- `parsedmarc` rules are for the administrator only.

Example:

```
API=https://mta-api.example.net
curl -u platform1:$SECRET -X POST $API/api/v1/webhooks \
  -H 'Content-Type: application/json' -d '{"url": "https://desk.example.org/hooks/mail"}'
curl -u platform1:$SECRET -X POST $API/api/v1/addresses \
  -H 'Content-Type: application/json' \
  -d '{"domain": "customer.example", "local_part": "support", "action": "webhook", "webhook_id": "w1a2b3c4d5e6f"}'
curl -u platform1:$SECRET "$API/api/v1/messages?limit=20"
```

Status codes: `400` bad JSON, `401` credential, `403` scope, quota or
domain, `404` not found (or someone else's), `409` exists or in use, `413`
too large, `422` invalid field (`error` names it), `429` rate limit.

## NS8 actions

| Action | Role | Input | Output |
|---|---|---|---|
| `list-inbound-webhooks` | reader | `{"owner"}` optional | `{"webhooks"}`, never the secret |
| `add-inbound-webhook` | admin | `{"url", "owner", "description"}` | the endpoint and its `secret` |
| `update-inbound-webhook` | admin | `{"id", "url", "description", "enabled", "rotate_secret"}` | the endpoint (+ `secret` when rotated) |
| `remove-inbound-webhook` | admin | `{"id"}` | `{"id", "removed": true}`; `webhook_in_use` while rules use it |
| `list-inbound-webhook-deliveries` | reader | `{"webhook_id", "owner", "target", "limit"}` | `{"deliveries"}`, no message content |
| `replay-inbound-webhook-delivery` | admin | `{"id"}` | the delivery |
| `query-inbound-messages` | admin | `{"rule_id", "owner", "limit", "before"}` | `{"messages", "total"}` |
| `fetch-inbound-message` | admin | `{"id"}` | the parsed message |
| `delete-inbound-message` | admin | `{"id"}` | `{"id", "removed": true}` |

The message actions are not `list-` or `get-` actions on purpose: subjects
and addresses are personal data, so readers of the module cannot run them.

## Internal endpoints

kumod reaches kumomta-api on the loopback, on paths Traefik does not route,
with the token of `state/secrets/internal_token` (generated at the first
configuration). Requests through a proxy (with `X-Forwarded-For`) are
refused.

| Path | Used for |
|---|---|
| `POST /internal/inbound` | store a message of a store, webhook or parsedmarc rule |
| `POST /internal/hit` | count a message of a rule, enforce `max_messages`, return the reverse alias of a masked address |
| `GET /internal/reverse/<token>` | the reverse alias of a reply ([masked-addresses.md](masked-addresses.md)) |
