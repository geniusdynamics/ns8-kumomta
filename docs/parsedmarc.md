# DMARC and TLS reports with ns8-parsedmarc

[ns8-parsedmarc](https://github.com/geniusdynamics/ns8-parsedmarc) stores
DMARC aggregate, DMARC failure and SMTP TLS reports in OpenSearch and shows
them per tenant. This module can receive those reports itself and hand
them over, without a reports mailbox, and keep the customer domains in the
matching parsedmarc tenants.

Reports show whether receivers see the mail of this MTA's domains as SPF,
DKIM and DMARC aligned (including answers through masked addresses), and,
with TLS-RPT, whether they reach this MTA over TLS. Forwarded mail is
reported to the original sender's domain, not here.

## 1. Report addresses in the DNS records

| Setting | Effect on the records suggested for each sending domain (Domains page) |
|---|---|
| `dmarc_reports_address` | `_dmarc.<domain> TXT "v=DMARC1; p=none; rua=mailto:<address>"` instead of `dmarc@<domain>` |
| `tls_reports_address` | adds `_smtp._tls.<domain> TXT "v=TLSRPTv1; rua=mailto:<address>"`, checked by `validate-domain` (`tls_rpt`, recommended) |

When the reports address is on another domain, receivers send the reports
only if that domain allows it. The records list the authorization record
`<domain>._report._dmarc.<reports domain> TXT "v=DMARC1"`; one wildcard
record covers every customer domain:

```
*._report._dmarc.reports.example.net.  TXT "v=DMARC1"
```

## 2. Receiving the reports

1. `reports.example.net`: MX to this MTA.
2. On ns8-parsedmarc, nothing to configure. Its `import-reports` action has
   the role `reportimporter`, which this module requests
   (`parsedmarc@any:reportimporter`).
3. Here, set `parsedmarc_module` (Forwarding page, a list of the
   ns8-parsedmarc instances of the cluster from `list-parsedmarc-modules`),
   then add one rule per report address:

   ```
   api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "reports.example.net",
     "local_part": "dmarc", "action": "parsedmarc"}'
   api-cli run module/kumomta1/add-inbound-rule --data '{"domain": "reports.example.net",
     "local_part": "tls", "action": "parsedmarc"}'
   ```

Each report is stored here (retention `inbound_retention_days`) and a
delivery is queued; the delivery worker calls `import-reports` of
ns8-parsedmarc with the raw message, retries on failure (for about two
days, see [inbound-api.md](inbound-api.md)), and records the result
(**Webhooks** page, deliveries with target `parsedmarc`). DMARC
`p=reject` of the reporting domain is not enforced on these rules.

Without this module in the path, the same result needs a mailbox (ns8-mail)
read by ns8-parsedmarc over IMAP: route the report address to it with a
`relay` rule instead.

## 3. Tenant domains

When sending domains, address rule domains or their tenant labels change,
this module raises `kumomta-domains-changed`:

```json
{"module_id": "kumomta1", "parsedmarc_module": "parsedmarc1",
 "domains": [{"domain": "customer.example", "tenant": "Customer-Acme", "sending": true, "inbound": false}]}
```

ns8-parsedmarc acts on it when `parsedmarc_module` names it: the domains of
a tenant label go to its existing tenant of the same name, compared in
lowercase letters and digits (`Customer-Acme` matches `customeracme`).
Tenants are not created automatically, domains listed by hand are not
moved, and domains it added are removed again when they go away here. The
event is raised only when the list changes (`state/.domains-hash`).

## Privacy

DMARC failure reports can contain message headers and samples. For alias
domains that only forward, do not request them (`ruf`), or turn
`save_failure` off or `strip_attachment_payloads` on in ns8-parsedmarc.
