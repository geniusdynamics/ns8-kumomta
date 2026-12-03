# Masked addresses

A masked address gives each shop, site or event its own address, forwarded
to the user's real inbox, which the other party never sees. The user can
answer from the real inbox, and the answer leaves from the masked address.
An address can expire, stop after a number of messages, or be disabled from
a link in every forwarded message.

Example: `amazon.k7q2m9@shop.example` forwards to `me@gmail.com`. Amazon
writes to it; Gmail shows the message from `"Amazon - orders at amazon.com"
<7xk2...@reply.example>`. The user answers that message; Amazon receives
the answer from `amazon.k7q2m9@shop.example`, with no trace of
`me@gmail.com`.

## Setting up

1. Forwarding works ([forwarding.md](forwarding.md)): `srs_domain` set,
   destinations confirmed.
2. The domain of the masked addresses (`shop.example`) is a **sending
   domain** with its DKIM key published (Domains page): the answers leave
   from it and are signed with its key. Its MX points to this MTA, and its
   SPF authorizes this MTA.
3. A **reply domain** (`reply.example`): a sending domain with its DKIM key,
   its MX to this MTA, used only for reverse aliases. Set it as
   `reply_domain` (Forwarding page). It cannot have rules of its own, nor
   be the SRS or bounce domain.

   ```
   reply.example.        MX  10 mx.example.net.
   reply.example.        TXT "v=spf1 ip4:203.0.113.10 -all"
   kumo1._domainkey.reply.example.  TXT "v=DKIM1; k=rsa; p=..."
   ```

4. Create forward rules with `reply_through` on, on the Addresses page or:

   ```
   api-cli run module/kumomta1/add-inbound-rule --data '{
     "domain": "shop.example", "local_part": "amazon", "generate": true,
     "action": "forward", "destinations": ["d3f2a1b4c5d6"],
     "reply_through": true, "label": "Amazon", "max_messages": 200,
     "expires_at": "2027-12-31T23:59:59Z"}'
   ```

   `generate` adds six random characters to the prefix
   (`amazon.k7q2m9`), so addresses cannot be guessed from one another.

## Forward direction

For each forwarded copy of a masked address:

| Header | Change |
|---|---|
| `From` | `"<name> - <user> at <domain>" <token@reply_domain>`: the original sender, readable, but at the reverse alias |
| `Reply-To`, `Sender` | removed: the answer must go to the reverse alias |
| `DKIM-Signature`, `ARC-*`, `Authentication-Results` of earlier hops | removed (no longer valid once `From` changes) |
| `X-NS8-Alias` | the masked address |
| `List-Unsubscribe` | `<https://<api_host>/api/v1/alias/<token>>` with `List-Unsubscribe-Post: List-Unsubscribe=One-Click`; when the message has its own `List-Unsubscribe` (a newsletter), it is kept and the link goes in `X-NS8-Alias-Disable` |

The copy is then signed with the DKIM key of the reply domain, its envelope
sender is rewritten with SRS, and it is sealed with ARC. DMARC passes at
the receiving provider for the reply domain. The authentication results of
the original message are checked before the rewrite: DMARC `p=reject` of
the original sender is still enforced.

**Reverse aliases.** The token (16 random characters) maps to the pair
(masked address, contact) in the inbound store. The contact is the
`Reply-To` address of the original message, or its `From` address. The same
contact always gets the same token, so a conversation stays in one thread.

## Reply direction

A message to `<token>@<reply_domain>`:

1. RCPT: an unknown token, or a masked address that is disabled, expired or
   over its limit, answers `550 5.1.1`.
2. DATA: accepted only when
   - the envelope sender **and** the `From` address are verified
     destinations of the masked address, and
   - SPF passes, or a DKIM signature passes for the domain of that `From`
     address. A message forged with the user's address from another server
     fails here (`550 5.7.1`).
3. Rewrite: `Received`, `Return-Path`, `Sender`, `Reply-To`, `Cc`, `Bcc`,
   every `X-` header (`X-Google-*`, `X-Gm-*`, ...), signatures and
   authentication results are removed; `Message-ID` is replaced;
   `From: <masked address>`, `To: <contact>`. The body is not changed: what
   the user quotes stays in it.
4. The message is signed with the DKIM key of the masked address's domain,
   its envelope sender is the masked address in SRS form (bounces return to
   it, then to the user), and it goes to the contact.

## Disabling

- **One click**: the mail client's unsubscribe button (RFC 8058 POST) or the
  page behind the link (GET shows a page, only its button disables, so
  link scanners do nothing) disables the masked address. The token is the
  rule id with an HMAC; nothing is stored for it.
- `max_messages`: the address turns to `limit_reached` after that many
  messages.
- `expires_at`: after that time the address answers `550`.
- From the Addresses page or `update-inbound-rule`: `{"id": ..., "enabled": false}`.

The route of the link path, like the destination confirmation, is reachable
from anywhere even with `api_allowlist`.

## Limits

- The user answers one contact at a time: `Cc` recipients of an answer are
  removed.
- A forwarded masked message is re-signed, so the receiving provider judges
  it by the reputation of the reply domain and of this MTA, not by the
  original sender's.
- Attachments and bodies pass unchanged in both directions.
- The end-user portal (users creating their own addresses) is an
  application of its own, built on the HTTPS API with a credential of scope
  `aliases` ([inbound-api.md](inbound-api.md)).
